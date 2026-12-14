"""Tests for tab-revive.py: which tabs a boot records, and which conversations the next boot reopens, how, and once."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shlex
import stat
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import load_script

tab_revive = load_script("tab-revive")
question_log = load_script("question_log")

OLD_BOOT = "11111111-old"
NEW_BOOT = "22222222-new"
THIRD_BOOT = "33333333-third"
SHELL_PARENT = "/bin/bash\0--rcfile\0/home/ai/.orca/shell-wrappers/abc/shell-ready/bash/rcfile\0"
PLAIN_PARENT = "/bin/bash\0"
ORCA_SERVER = "/home/ai/.orca-remote/runtimes/node/bin/node\0/home/ai/.orca-remote/orcad-0.1.0+98dba0b81eff/orcad.js\0"
WORKTREE = "/work/ai-config/task"
REAL_HANDLE = "term_1cb6df53-f473-43f6-a521-af5f037c280b"
BULLETIN_ENTRY_LIMIT = 300
STARTED_FILE = "started.jsonl"
TERMINALS_FILE = "terminals.json"
MIDDLE_BOOT = "22222222-middle"
SECOND_BOOT = "33333333-second"
FOURTH_BOOT = "44444444-third"
BYPASS = "--dangerously-skip-permissions"
LIMIT_LINE = {
    "type": "system",
    "subtype": "informational",
    "content": "Usage limit reached · set to continue automatically at 5am",
}
REPLY_LINE = {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "네"}]}}
SYNTHETIC_LINE = {"type": "assistant", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "-"}]}}
CANCELLED_LINE = {"type": "system", "content": "Automatic continue cancelled · /rate-limit-options to wait again"}
QUOTED_LIMIT_LINE = {"type": "user", "message": {"content": "Usage limit reached 줄을 찾아 주세요"}}
REVIVE_MARK = "TAB_REVIVE_STARTED=1"
SECONDS_PER_HOUR = 3600
SECONDS_PER_DAY = 86400
MILLISECONDS_PER_SECOND = 1000
NO_WAIT = tab_revive._Timing(
    runtime_poll=0,
    runtime_wait_limit=0,
    settle=0,
    launch_gap=0,
    load_wait_limit=0,
    conversation_wait_limit=1,
    first_limit_wait=0,
    limit_check_wait=0,
)
FAKE_ORCA = """#!{python}
import json, os, sys
from pathlib import Path

folder = Path(os.environ["FAKE_ORCA_DIR"])
arguments = sys.argv[1:]
reachable = (folder / "reachable").exists()
with (folder / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(arguments) + "\\n")
if arguments[:2] == ["status", "--json"] and (folder / "status.json").exists():
    print((folder / "status.json").read_text())
elif arguments[:2] == ["status", "--json"]:
    print(json.dumps({{"ok": True, "result": {{"runtime": {{"reachable": reachable}}}}}}))
elif arguments[:2] == ["terminal", "list"]:
    print((folder / "terminals.json").read_text() if (folder / "terminals.json").exists() else '{{"ok": true, "result": {{"terminals": []}}}}')
elif arguments[:2] == ["terminal", "create"]:
    worktree = arguments[arguments.index("--worktree") + 1]
    command = arguments[arguments.index("--command") + 1]
    if "broken" in worktree or not reachable:
        print(json.dumps({{"ok": False, "error": {{"message": "no such worktree"}}}}))
        sys.exit(1)
    (folder / "started.jsonl").open("a").write(json.dumps({{"worktree": worktree, "command": command}}) + "\\n")
    tab_id = "pty:9" if "hidden" in command else None
    print(json.dumps({{"ok": True, "result": {{"terminal": {{"handle": "term_new", "tabId": tab_id}}}}}}))
"""
FAKE_SYSTEMCTL = """#!{python}
import json, os, sys
from pathlib import Path

with (Path(os.environ["FAKE_ORCA_DIR"]) / "systemctl.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(1 if "disable" in sys.argv else 0)
"""


class World:
    """A fake /proc, Claude session folder, state folder, bulletin, and orca command inside one temporary folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.proc = root / "proc"
        self.sessions = root / "sessions"
        self.projects = root / "projects"
        self.state = root / "state"
        self.orca_folder = root / "orca-state"
        self.bulletin = root / "notes" / "bulletin.md"
        self.next_pid = 100
        for folder in (self.proc / "sys/kernel/random", self.sessions, self.projects / "folder", self.orca_folder):
            folder.mkdir(parents=True)
        (self.proc / "uptime").write_text("600.0 100.0\n")
        self.bulletin.parent.mkdir()
        self.bulletin.write_text("# bulletin\n")
        self.server = self.add_process("MainThread", 1, ORCA_SERVER, {})
        self.set_boot(NEW_BOOT)

    def set_boot(self, boot_id: str) -> None:
        (self.proc / "sys/kernel/random/boot_id").write_text(boot_id + "\n")

    def write_executable(self, name: str, content: str) -> Path:
        path = self.root / name

        path.write_text(content.format(python=sys.executable))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def add_process(self, name: str, parent: int, command: str, environment: dict[str, str]) -> int:
        pid = self.next_pid
        folder = self.proc / str(pid)
        fields_after_name = ["S", str(parent), *["0"] * 17, str(pid * 7)]

        self.next_pid += 1
        folder.mkdir()
        (folder / "comm").write_text(name + "\n")
        (folder / "stat").write_text(f"{pid} ({name}) {' '.join(fields_after_name)}\n")
        (folder / "cmdline").write_text(command)
        (folder / "environ").write_text("".join(f"{key}={value}\0" for key, value in environment.items()))
        return pid

    def add_tab(
        self,
        session_id: str,
        *,
        handle: str,
        worktree: str = WORKTREE,
        cwd: str = "",
        flags: str = "",
        entrypoint: str = "cli",
        written: bool = True,
        environment: dict[str, str] | None = None,
    ) -> int:
        shell = self.add_process("bash", 1, SHELL_PARENT, {})
        environment = {
            "ORCA_TERMINAL_HANDLE": handle,
            "ORCA_WORKTREE_ID": f"repo::{worktree}",
            **(environment or {}),
        }
        command = "\0".join(["claude", *flags.split()]) + "\0"
        pid = self.add_process("claude", shell, command, environment)
        session = {
            "pid": pid,
            "sessionId": session_id,
            "cwd": cwd or worktree,
            "kind": "interactive",
            "entrypoint": entrypoint,
            "procStart": str(pid * 7),
            "name": f"title {session_id}",
        }

        (self.sessions / f"{pid}.json").write_text(json.dumps(session))
        if written:
            (self.projects / "folder" / f"{session_id}.jsonl").write_text("{}\n")
        return pid

    def remove_process(self, pid: int) -> None:
        for entry in (self.proc / str(pid)).iterdir():
            entry.unlink()
        (self.proc / str(pid)).rmdir()

    def read_lines(self, name: str) -> list[Any]:
        path = self.orca_folder / name

        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def transcript_path(self, session_id: str) -> Path:
        return self.projects / "folder" / f"{session_id}.jsonl"

    def read_report(self) -> str:
        reports = sorted((self.bulletin.parent / "tab-revive").glob("*.md"))

        return reports[-1].read_text() if reports else ""


class TabReviveTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self.world = World(Path(directory.name))
        orca = self.world.write_executable("orca", FAKE_ORCA)
        systemctl = self.world.write_executable("systemctl", FAKE_SYSTEMCTL)
        patches = {
            "_PROC_ROOT": self.world.proc,
            "_CLAUDE_SESSIONS_DIRECTORY": self.world.sessions,
            "_CLAUDE_PROJECTS_DIRECTORY": self.world.projects,
            "_STATE_DIRECTORY": self.world.state,
            "_ORCA_COMMAND": str(orca),
            "_SYSTEMCTL_COMMAND": str(systemctl),
            "_BULLETIN_FILE": self.world.bulletin,
            "_SYSTEMD_USER_DIRECTORY": self.world.root / "units",
            "_CONVERSATION_POLL_SECONDS": 0,
            "_USAGE_LIMITS_FILE": self.world.root / "claude-limits.json",
        }

        for name, value in patches.items():
            self.addCleanup(setattr, tab_revive, name, getattr(tab_revive, name))
            setattr(tab_revive, name, value)
        os.environ["FAKE_ORCA_DIR"] = str(self.world.orca_folder)
        self.addCleanup(os.environ.pop, "FAKE_ORCA_DIR")

    def test_record_keeps_only_claude_run_by_an_orca_tab_shell(self) -> None:
        flags = "--permission-mode bypassPermissions --model m0 --model m1 --effort high -- --model m2"
        tab_process_id = self.world.add_tab("tab-session", handle="term_a", flags=flags)
        plain_shell = self.world.add_process("bash", 1, PLAIN_PARENT, {})

        self.world.add_process("claude", tab_process_id, "claude\0-p\0hello\0", {"ORCA_TERMINAL_HANDLE": "term_a"})
        self.world.add_process("claude", plain_shell, "claude\0", {"ORCA_TERMINAL_HANDLE": "term_b"})
        tab_revive._record_tabs()
        snapshot = tab_revive._read_snapshot(tab_revive._snapshot_path(NEW_BOOT))

        self.assertEqual([tab.session_id for tab in snapshot.tabs], ["tab-session"])
        self.assertEqual(
            (snapshot.tabs[0].bypass_permissions, snapshot.tabs[0].model, snapshot.tabs[0].effort),
            (True, "m1", "high"),
        )
        self.assertEqual(snapshot.tabs[0].worktree_path, WORKTREE)

    def test_record_ignores_a_session_file_left_by_an_earlier_process_with_the_same_pid(self) -> None:
        pid = self.world.add_tab("stale", handle="term_a")
        session_file = self.world.sessions / f"{pid}.json"

        session_file.write_text(json.dumps({**json.loads(session_file.read_text()), "procStart": "1"}))
        tab_revive._record_tabs()
        self.assertEqual(tab_revive._read_snapshot(tab_revive._snapshot_path(NEW_BOOT)).tabs, ())

    def test_record_takes_the_title_orca_shows(self) -> None:
        terminals = {"ok": True, "result": {"terminals": [{"handle": "term_a", "title": "설정 관리 마스터"}]}}

        (self.world.orca_folder / TERMINALS_FILE).write_text(json.dumps(terminals))
        self.world.add_tab("s1", handle="term_a")
        tab_revive._record_tabs()
        self.assertEqual(
            tab_revive._read_snapshot(tab_revive._snapshot_path(NEW_BOOT)).tabs[0].title, "설정 관리 마스터"
        )

    def test_record_survives_null_where_objects_are_expected(self) -> None:
        pid = self.world.add_tab("s1", handle="term_a")

        (self.world.orca_folder / TERMINALS_FILE).write_text('{"ok": true, "result": null}')
        self.world.add_tab("s2", handle="term_b")
        (self.world.sessions / f"{pid}.json").write_text("null")
        tab_revive._record_tabs()
        self.assertEqual([tab.session_id for tab in tab_revive._list_snapshots()[0].tabs], ["s2"])

    def test_without_the_orca_server_nothing_starts_the_orca_command(self) -> None:
        self.world.remove_process(self.world.server)
        self.world.add_tab("s1", handle="term_a")
        tab_revive._record_tabs()
        self.assertFalse(tab_revive._wait_for_runtime(NO_WAIT, 0.0))
        self.assertEqual(self.world.read_lines("calls.jsonl"), [])

    def test_a_null_runtime_status_counts_as_not_ready(self) -> None:
        (self.world.orca_folder / "status.json").write_text('{"ok": true, "result": {"runtime": null}}')
        self.assertFalse(tab_revive._is_runtime_ready())

    def test_revive_reopens_each_earlier_tab_once_with_its_arguments_and_notice(self) -> None:
        self.world.set_boot(OLD_BOOT)
        old_process_id = self.world.add_tab(
            "s1", handle=REAL_HANDLE, flags="--dangerously-skip-permissions --effort xhigh"
        )

        tab_revive._record_tabs()
        self.world.remove_process(old_process_id)
        self.world.set_boot(NEW_BOOT)
        self._start_conversations_on_create()
        self.assertEqual(self._revive(), 0)
        started = self.world.read_lines(STARTED_FILE)
        words = shlex.split(started[0]["command"])
        entry = self.world.bulletin.read_text().splitlines()[-1]

        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]["worktree"], f"id:repo::{WORKTREE}")
        self.assertEqual(words[:5], ["claude", "--dangerously-skip-permissions", "--effort", "xhigh", "--resume"])
        self.assertEqual(words[5], "s1")
        self.assertIn(REAL_HANDLE, words[6])
        self.assertFalse(question_log.is_human_text(words[6]))
        self.assertEqual(self._revive(), 0)
        self.assertEqual(len(self.world.read_lines(STARTED_FILE)), 1)
        self.assertIn("1개 다시 열림", entry)
        self.assertIn("~/" if self.world.root.is_relative_to(Path.home()) else str(self.world.root), entry)
        self.assertLessEqual(len(entry), BULLETIN_ENTRY_LIMIT)
        self.assertIn(
            f"| title s1 | 다시 열림 | {REAL_HANDLE} | term_new | s1 | {WORKTREE} |", self.world.read_report()
        )

    def test_revive_skips_running_conversations_and_records_failures(self) -> None:
        self.world.set_boot(OLD_BOOT)
        self.world.add_tab("running", handle="term_r")
        broken = self.world.add_tab("broken", handle="term_b", worktree="/work/broken")

        tab_revive._record_tabs()
        self.world.remove_process(broken)
        self.world.set_boot(NEW_BOOT)
        self.assertEqual(self._revive(), 0)
        results = tab_revive._read_revive_record(NEW_BOOT).results

        self.assertEqual(results["running"].outcome, "already-running")
        self.assertEqual(results["broken"].outcome, "failed")
        self.assertEqual(results["broken"].detail, tab_revive._TERMINAL_NOT_OPENED)
        self.assertIn(
            f"| title broken | 실패: {tab_revive._TERMINAL_NOT_OPENED} | term_b | - |", self.world.read_report()
        )

    def test_revive_does_not_open_a_conversation_a_claude_process_already_has(self) -> None:
        self._record_old_boot("s1")
        self.world.add_process("claude", 1, "claude\0--resume\0s1\0", {})
        self.assertEqual(self._revive(), 0)
        result = tab_revive._read_revive_record(NEW_BOOT).results["s1"]

        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        self.assertEqual((result.outcome, result.detail), ("already-running", tab_revive._RUNNING_OUTSIDE_TABS))

    def test_revive_fails_a_tab_whose_conversation_does_not_start(self) -> None:
        self._record_old_boot("hidden")
        self.assertEqual(self._revive(), 0)
        result = tab_revive._read_revive_record(NEW_BOOT).results["hidden"]

        self.assertEqual(
            (result.detail, result.tab_id, result.in_background), (tab_revive._CONVERSATION_NOT_STARTED, "pty:9", True)
        )
        self.assertIn("실패, 숨은 탭", self.world.read_report())

    def test_masters_open_first(self) -> None:
        terminals = {
            "ok": True,
            "result": {
                "terminals": [{"handle": "term_t", "title": "작업"}, {"handle": "term_m", "title": "또갈래 마스터"}]
            },
        }

        self.world.set_boot(OLD_BOOT)
        (self.world.orca_folder / TERMINALS_FILE).write_text(json.dumps(terminals))
        pids = [self.world.add_tab("task", handle="term_t"), self.world.add_tab("master", handle="term_m")]

        tab_revive._record_tabs()
        for pid in pids:
            self.world.remove_process(pid)
        self.world.set_boot(NEW_BOOT)
        self._start_conversations_on_create()
        self._revive()
        self.assertEqual(
            [shlex.split(line["command"])[-2] for line in self.world.read_lines(STARTED_FILE)], ["master", "task"]
        )

    def test_a_server_lost_mid_revive_leaves_the_rest_for_the_next_boot(self) -> None:
        self._record_old_boot("first", "second")
        self._start_conversations_on_create(lose_server=True)
        self.assertEqual(self._revive(), 1)
        record = tab_revive._read_revive_record(NEW_BOOT)

        tab_revive._record_tabs()
        self.world.set_boot(THIRD_BOOT)
        self.assertEqual(list(record.results), ["first"])
        self.assertIsNone(record.finished_at)
        self.assertIn("1개는 Orca 서버가 도중에 끊겨 못 엶", self.world.bulletin.read_text())
        self.assertEqual(
            [tab.session_id for tab in tab_revive._find_source_snapshot(THIRD_BOOT).tabs], ["first", "second"]
        )

    def test_a_restart_during_the_revive_keeps_failed_and_untried_tabs(self) -> None:
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)

        self._record_old_boot("done", "failed", "left")
        record.results["done"] = tab_revive._TabResult(tab_revive._Outcome.OPENED, 0.0, "term_done")
        record.results["failed"] = tab_revive._TabResult(tab_revive._Outcome.FAILED, 0.0)
        tab_revive._save_revive_record(record)
        tab_revive._record_tabs()
        self.assertEqual(
            [tab.session_id for tab in tab_revive._find_source_snapshot(THIRD_BOOT).tabs], ["failed", "left"]
        )
        record.finished_at = 1.0
        tab_revive._save_revive_record(record)
        tab_revive._record_tabs()
        self.assertEqual([tab.session_id for tab in tab_revive._find_source_snapshot(THIRD_BOOT).tabs], ["left"])

    def test_a_damaged_newer_record_stops_the_revive_instead_of_reopening_an_older_boot(self) -> None:
        self._record_old_boot("old")
        self.world.set_boot(MIDDLE_BOOT)
        tab_revive._record_tabs()
        tab_revive._snapshot_path(MIDDLE_BOOT).write_text("")
        os.utime(tab_revive._snapshot_path(OLD_BOOT), (1.0, 1.0))
        self.world.set_boot(THIRD_BOOT)
        self.assertEqual(self._revive(), 1)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        self.assertIn("직전 부팅의 탭 기록(22222222)을 읽을 수 없어", self.world.bulletin.read_text())

    def test_skip_next_file_reopens_nothing_once(self) -> None:
        self._record_old_boot("s1")
        self.world.state.mkdir(exist_ok=True)
        (self.world.state / tab_revive._SKIP_NEXT_FILE).touch()
        self.assertEqual(self._revive(), 0)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        self.assertFalse((self.world.state / tab_revive._SKIP_NEXT_FILE).exists())
        self.assertEqual(tab_revive._read_revive_record(NEW_BOOT).results["s1"].outcome, "skipped")

    def test_revive_gives_up_when_orca_never_answers_and_keeps_the_tabs(self) -> None:
        self._record_old_boot("s1")
        self.assertEqual(tab_revive._revive_with_lock(NO_WAIT, ""), 1)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        self.assertIsNone(tab_revive._read_revive_record(NEW_BOOT))
        self.assertIn("탭 되살리기 실패: Orca 서버가", self.world.bulletin.read_text())

    def test_dry_run_opens_nothing(self) -> None:
        self._record_old_boot("s1")
        self.assertEqual(tab_revive.main(["revive", "--dry-run"]), 0)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        self.assertFalse(self.world.state.joinpath(tab_revive._LOCK_FILE).exists())

    def test_command_changes_folder_only_when_the_conversation_ran_elsewhere(self) -> None:
        tab = tab_revive._Tab(
            session_id="s1",
            worktree_id="",
            worktree_path=WORKTREE,
            working_directory=f"{WORKTREE}/sub dir",
            terminal_handle="term_x",
            title="",
            bypass_permissions=False,
            model="",
            effort="",
        )
        command = tab_revive._build_claude_command(
            tab, tab_revive._build_boot_notice(tab, datetime(2026, 12, 12, 4, 20))
        )

        self.assertTrue(command.startswith(f"cd -- '{WORKTREE}/sub dir' && claude --resume s1 "))

    def test_install_units_writes_and_enables_the_units_and_uninstalling_twice_works(self) -> None:
        with mock.patch.object(tab_revive.sys, "platform", "linux"):
            tab_revive._install_units()
        calls = self.world.read_lines("systemctl.jsonl")
        installed = sorted(path.name for path in (self.world.root / "units").iterdir())

        self.assertEqual(installed, sorted(tab_revive._UNIT_FILES))
        self.assertIn(["--user", "enable", "--now", "tab-revive-record.timer"], calls)
        self.assertIn(["--user", "enable", "tab-revive.service"], calls)
        self.assertEqual(tab_revive._uninstall_units(), 0)
        self.assertEqual(tab_revive._uninstall_units(), 0)
        self.assertIn(["--user", "disable", "--now", "tab-revive.service"], self.world.read_lines("systemctl.jsonl"))
        self.assertEqual(list((self.world.root / "units").iterdir()), [])

    def test_install_units_writes_nothing_outside_linux(self) -> None:
        with mock.patch.object(tab_revive.sys, "platform", "darwin"):
            exit_code = tab_revive._install_units()

        self.assertEqual(exit_code, 1)
        self.assertFalse((self.world.root / "units").exists())
        self.assertFalse((self.world.root / "systemctl.jsonl").exists())

    def test_record_skips_empty_and_scripted_conversations(self) -> None:
        self.world.add_tab("empty", handle="term_e", written=False)
        self.world.add_tab("scripted", handle="term_s", entrypoint="sdk-cli")
        tab_revive._record_tabs()
        self.assertEqual(tab_revive._read_snapshot(tab_revive._snapshot_path(NEW_BOOT)).tabs, ())

    def test_the_earlier_boot_is_chosen_by_boot_order_even_when_the_clock_stepped_back(self) -> None:
        clock = mock.patch.object(tab_revive.time, "time", return_value=1.0)

        self._record_old_boot("first")
        self.world.set_boot(SECOND_BOOT)
        second = self.world.add_tab("second", handle="term_2")

        with clock:
            tab_revive._record_tabs()
        self.world.remove_process(second)
        self.world.set_boot(FOURTH_BOOT)
        self.assertEqual(tab_revive._find_source_snapshot(FOURTH_BOOT).boot_id, SECOND_BOOT)

    def test_a_tab_that_starts_after_its_wait_counts_as_opened(self) -> None:
        recheck = tab_revive._recheck_failures

        def start_then_recheck(record: Any) -> None:
            self.world.add_tab("slow", handle="term_late")
            recheck(record)

        self._record_old_boot("slow")
        with mock.patch.object(tab_revive, "_recheck_failures", start_then_recheck):
            self._revive()
        result = tab_revive._read_revive_record(NEW_BOOT).results["slow"]

        self.assertEqual((result.outcome, result.terminal_handle, result.late), ("opened", "term_late", True))

    def test_an_unexpected_error_reaches_the_bulletin_on_a_line_of_its_own(self) -> None:
        broken = mock.patch.object(tab_revive, "_wait_for_runtime", side_effect=RuntimeError("boom\nsecond line"))

        self._record_old_boot("s1")
        self.world.bulletin.write_text("# bulletin\n- 2026-12-11 10:00 · an entry without its line end")
        with broken, self.assertRaises(RuntimeError):
            tab_revive._revive_reporting_errors(NO_WAIT, "")
        self.assertTrue(self.world.bulletin.read_text().splitlines()[-1].startswith("- "))
        self.assertIn("오류로 멈춤(RuntimeError: boom second line)", self.world.bulletin.read_text())

    def test_only_the_newest_boots_keep_records(self) -> None:
        for index in range(tab_revive._KEPT_BOOTS + 2):
            self.world.set_boot(f"boot-{index:02d}")
            tab_revive._record_tabs()
        self.assertEqual(len(tab_revive._list_snapshots()), tab_revive._KEPT_BOOTS)
        self.assertEqual(tab_revive._list_snapshots()[0].boot_id, "boot-02")

    def test_reopen_opens_a_tab_closed_earlier_in_this_boot_with_its_options_and_own_notice(self) -> None:
        flags = "--dangerously-skip-permissions --model m1 --effort xhigh"
        process_id = self.world.add_tab("s1", handle=REAL_HANDLE, flags=flags)

        tab_revive._record_tabs()
        self.world.remove_process(process_id)
        tab_revive._record_tabs()
        self._start_conversations_on_create()
        code, output, _ = self._reopen("s1")
        words = shlex.split(self.world.read_lines(STARTED_FILE)[0]["command"])

        self.assertEqual((code, output.strip()), (0, "term_new"))
        self.assertEqual(
            words[:7], ["claude", "--dangerously-skip-permissions", "--model", "m1", "--effort", "xhigh", "--resume"]
        )
        self.assertEqual(words[7], "s1")
        self.assertIn(REAL_HANDLE, words[8])
        self.assertIn("tab-revive.py reopen", words[8])
        self.assertNotIn("다시 켜져", words[8])
        self.assertFalse(question_log.is_human_text(words[8]))
        self.assertEqual(tab_revive._read_catalog()["s1"].tab.terminal_handle, "term_new")

    def test_reopen_finds_the_conversation_by_its_old_handle_and_takes_given_options(self) -> None:
        process_id = self.world.add_tab("s1", handle="term_old", flags="--dangerously-skip-permissions --effort xhigh")

        tab_revive._record_tabs()
        self.world.remove_process(process_id)
        self._start_conversations_on_create()
        code, _, _ = self._reopen("term_old", "--no-bypass", "--effort", "low")
        words = shlex.split(self.world.read_lines(STARTED_FILE)[0]["command"])

        self.assertEqual(code, 0)
        self.assertEqual(words[:5], ["claude", "--effort", "low", "--resume", "s1"])

    def test_reopen_lists_the_conversations_of_a_handle_used_twice_and_opens_none(self) -> None:
        for session_id in ("s1", "s2"):
            process_id = self.world.add_tab(session_id, handle="term_x")

            tab_revive._record_tabs()
            self.world.remove_process(process_id)
        code, _, errors = self._reopen("term_x")

        self.assertEqual(code, tab_revive._REOPEN_NOT_OPENED_EXIT)
        self.assertIn("s1\ns2", errors)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])

    def test_reopen_refuses_at_once_a_conversation_a_session_file_shows_running(self) -> None:
        tab_process_id = self.world.add_tab("s1", handle="term_s1")

        tab_revive._record_tabs()
        self.world.remove_process(tab_process_id)
        picker_process_id = self.world.add_process("claude", 1, "claude\0--continue\0", {})
        session = {"pid": picker_process_id, "sessionId": "s1", "procStart": str(picker_process_id * 7)}

        (self.world.sessions / f"{picker_process_id}.json").write_text(json.dumps(session))
        code, _, errors = self._reopen("s1")

        self.assertEqual(code, tab_revive._REOPEN_RUNNING_EXIT)
        self.assertIn(tab_revive._RUNNING_OUTSIDE_TABS, errors)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])

    def test_reopen_waits_for_no_boot_revive(self) -> None:
        self.world.state.mkdir()
        with (self.world.state / tab_revive._LOCK_FILE).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, _, errors = self._reopen("s1")
        self.assertEqual((code, errors.strip()), (tab_revive._REOPEN_BUSY_EXIT, tab_revive._REOPEN_BUSY))

    def test_reopen_of_an_unrecorded_conversation_needs_every_option(self) -> None:
        (self.world.projects / "folder" / "s9.jsonl").write_text("{}\n")
        self._start_conversations_on_create()
        missing_code, _, errors = self._reopen("s9", "--model", "m1")
        code, _, _ = self._reopen("s9", "--cwd", "/work/x", "--no-bypass", "--model", "m1", "--effort", "high")
        started = self.world.read_lines(STARTED_FILE)

        self.assertEqual(missing_code, tab_revive._REOPEN_NOT_OPENED_EXIT)
        self.assertIn("--cwd, --bypass/--no-bypass, --effort", errors)
        self.assertEqual(code, 0)
        self.assertEqual(started[0]["worktree"], "path:/work/x")
        self.assertEqual(
            shlex.split(started[0]["command"])[:6], ["claude", "--model", "m1", "--effort", "high", "--resume"]
        )

    def test_reopen_without_proc_takes_the_session_file_and_orca_handle_as_the_start(self) -> None:
        (self.world.projects / "folder" / "s9.jsonl").write_text("{}\n")
        original = tab_revive._run_orca

        def run_and_write_session(arguments: list[str], timeout_seconds: float) -> dict[str, Any] | None:
            answer: dict[str, Any] | None = original(arguments, timeout_seconds)
            session = {"pid": os.getpid(), "sessionId": "s9"}

            if answer and arguments[:2] == ["terminal", "create"]:
                (self.world.sessions / "1.json").write_text(json.dumps(session))
            return answer

        with mock.patch.object(tab_revive, "_PROC_ROOT", self.world.root / "no-proc"):
            with mock.patch.object(tab_revive, "_run_orca", run_and_write_session):
                code, output, _ = self._reopen(
                    "s9", "--cwd", "/work/x", "--bypass", "--model", "m1", "--effort", "high"
                )
        self.assertEqual((code, output.strip()), (0, "term_new"))

    def test_the_conversation_list_keeps_closed_tabs_and_drops_ones_older_than_claude_keeps(self) -> None:
        process_id = self.world.add_tab("s1", handle="term_s1")

        with mock.patch.object(tab_revive.time, "time", return_value=1000.0):
            tab_revive._record_tabs()
        self.world.remove_process(process_id)
        with mock.patch.object(tab_revive.time, "time", return_value=1001.0):
            tab_revive._record_tabs()
        self.assertEqual(list(tab_revive._read_catalog()), ["s1"])
        with mock.patch.object(tab_revive.time, "time", return_value=1001.0 + tab_revive._CATALOG_KEPT_SECONDS):
            tab_revive._record_tabs()
        self.assertEqual(tab_revive._read_catalog(), {})

    def test_reopen_by_an_old_handle_takes_the_newest_options_its_conversation_ran_with(self) -> None:
        old_process_id = self.world.add_tab("s1", handle="term_old", flags="--effort xhigh")

        with mock.patch.object(tab_revive, "_read_boot_id", return_value="boot-old"):
            tab_revive._record_tabs()
        self.world.remove_process(old_process_id)
        new_process_id = self.world.add_tab("s1", handle="term_new", flags="--effort low")
        tab_revive._record_tabs()
        self.world.remove_process(new_process_id)
        self._start_conversations_on_create()
        code, _, _ = self._reopen("term_old")
        words = shlex.split(self.world.read_lines(STARTED_FILE)[0]["command"])

        self.assertEqual(code, 0)
        self.assertEqual(words[:3], ["claude", "--effort", "low"])

    def test_a_damaged_conversation_list_is_left_as_it_is(self) -> None:
        catalog = self.world.state / tab_revive._CATALOG_FILE

        catalog.parent.mkdir(parents=True, exist_ok=True)
        catalog.write_text("{damaged")
        self.world.add_tab("s1", handle="term_s1")
        tab_revive._record_tabs()
        self.assertEqual(catalog.read_text(), "{damaged")

    def test_reopen_says_a_missing_transcript_first_and_counts_an_empty_option_as_missing(self) -> None:
        (self.world.projects / "folder" / "s9.jsonl").write_text("{}\n")
        missing_code, _, missing_errors = self._reopen("s8")
        empty_code, _, empty_errors = self._reopen(
            "s9", "--cwd", "/work/x", "--no-bypass", "--model", "", "--effort", "high"
        )

        self.assertEqual(missing_code, tab_revive._REOPEN_NOT_OPENED_EXIT)
        self.assertIn("s8", missing_errors)
        self.assertNotIn("--cwd", missing_errors)
        self.assertEqual(empty_code, tab_revive._REOPEN_NOT_OPENED_EXIT)
        self.assertIn("--model", empty_errors)

    def test_revive_restarts_a_pane_orca_restored_without_the_recorded_bypass(
        self,
    ) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._list_terminals(("term_orca", "tab-1"))
        calls = self._answer_wait_and_close()
        self._start_conversations_on_create()
        self.assertEqual(self._revive(), 0)
        result = tab_revive._read_revive_record(NEW_BOOT).results["s1"]

        self.assertEqual(result.outcome, tab_revive._Outcome.RESTARTED)
        self.assertEqual([call[:2] for call in calls], [["terminal", "wait"], ["terminal", "close"]])
        self.assertIn("--tab", calls[1])
        self.assertIn(BYPASS, self.world.read_lines(STARTED_FILE)[0]["command"])
        self.assertIn("옵션 되살려 다시 엶", self.world.read_report())
        self.assertFalse(
            (self.world.state / "repairing.json").exists()
            and json.loads((self.world.state / "repairing.json").read_text())
        )

    def test_a_restart_closes_only_the_pane_when_its_tab_holds_another(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._list_terminals(("term_orca", "tab-1"), ("term_other", "tab-1"))
        calls = self._answer_wait_and_close()
        self._start_conversations_on_create()
        self._revive()

        self.assertNotIn("--tab", calls[1])

    def test_a_busy_or_unlisted_pane_is_left_running_and_its_options_kept(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._list_terminals(("term_orca", "tab-1"))
        calls = self._answer_wait_and_close(wait_succeeds=False)
        self.assertEqual(self._revive(), 0)
        result = tab_revive._read_revive_record(NEW_BOOT).results["s1"]

        self.assertEqual(
            (result.outcome, result.repair_pending),
            (tab_revive._Outcome.ALREADY_RUNNING, True),
        )
        self.assertIn(tab_revive._TAB_BUSY, result.detail)
        self.assertEqual([call[:2] for call in calls], [["terminal", "wait"]])
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])
        tab_revive._record_tabs()
        self.assertTrue(tab_revive._list_snapshots()[-1].tabs[0].bypass_permissions)

    def test_a_truncated_tab_list_closes_nothing(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        listed = {
            "ok": True,
            "result": {
                "terminals": [{"handle": "term_orca", "tabId": "tab-1"}],
                "truncated": True,
            },
        }
        (self.world.orca_folder / TERMINALS_FILE).write_text(json.dumps(listed))
        calls = self._answer_wait_and_close()
        self._revive()

        self.assertEqual(calls, [])
        self.assertIn(
            tab_revive._TAB_LIST_UNREADABLE,
            tab_revive._read_revive_record(NEW_BOOT).results["s1"].detail,
        )

    def test_a_tab_closed_for_a_restart_that_does_not_open_is_carried_on(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._list_terminals(("term_orca", "tab-1"))
        self._answer_wait_and_close()
        self._revive()
        tab_revive._record_tabs()

        self.assertEqual(
            tab_revive._read_revive_record(NEW_BOOT).results["s1"].outcome,
            tab_revive._Outcome.FAILED,
        )
        self.assertEqual([tab.session_id for tab in tab_revive._list_snapshots()[-1].tabs], ["s1"])
        self.assertTrue(tab_revive._list_snapshots()[-1].tabs[0].bypass_permissions)

    def test_record_writes_what_a_tab_runs_once_no_revive_is_repairing_it(self) -> None:
        self._record_old_boot_with("s1", BYPASS + " --model opus")
        self.world.add_tab("s1", handle="term_orca")
        tab_revive._record_tabs()
        unrepaired_by_nobody = tab_revive._list_snapshots()[-1].tabs[0]

        self._hold_revive_lock()
        tab_revive._record_tabs()
        restored_during_revive = tab_revive._list_snapshots()[-1].tabs[0]

        self.assertEqual(
            (unrepaired_by_nobody.bypass_permissions, unrepaired_by_nobody.model),
            (False, ""),
        )
        self.assertEqual(
            (restored_during_revive.bypass_permissions, restored_during_revive.model),
            (True, "opus"),
        )

    def test_a_tab_closing_itself_is_marked_and_its_old_pane_waking_is_told_once(
        self,
    ) -> None:
        pid = self.world.add_tab("s1", handle="term_a")

        tab_revive._record_tabs()
        self._write_transcript("s1", 'orca terminal close --terminal "$ORCA_TERMINAL_HANDLE"')
        self.world.remove_process(pid)
        tab_revive._record_tabs()
        closed = tab_revive._read_catalog()["s1"]

        self.assertEqual(closed.closed_by, "self")
        self.world.add_tab("s1", handle="term_old")
        tab_revive._record_tabs()
        tab_revive._record_tabs()
        lines = [line for line in self.world.bulletin.read_text().splitlines() if "되살아난 탭" in line]

        self.assertEqual(len(lines), 1)
        self.assertIn("스스로 닫음", lines[0])
        self.assertLessEqual(len(lines[0]), BULLETIN_ENTRY_LIMIT)
        self.assertIsNone(tab_revive._read_catalog()["s1"].closed_at)

    def test_a_close_is_told_from_the_last_turn_only(self) -> None:
        quoted_rule = "closes its own terminal last: orca terminal close --terminal $ORCA_TERMINAL_HANDLE"
        cases = {
            "quoted": [("user", quoted_rule), ("assistant", "git status")],
            "earlier": [
                ("assistant", "orca terminal close --terminal $ORCA_TERMINAL_HANDLE"),
                ("user", "다시"),
                ("assistant", "ls"),
            ],
            "other tab": [
                ("user", "닫아"),
                ("assistant", "orca terminal close --terminal term_other"),
            ],
            "own pane": [
                ("user", "닫아"),
                ("assistant", "orca-ide terminal close --json"),
            ],
        }
        found = {}

        for name, turns in cases.items():
            self._write_turns(name, turns)
            found[name] = tab_revive._detect_closed_by(tab_revive._Tab(name, "", "", "", "term_a", "", False, "", ""))
        self.assertEqual(
            found,
            {
                "quoted": tab_revive._ClosedBy.OTHER,
                "earlier": tab_revive._ClosedBy.OTHER,
                "other tab": tab_revive._ClosedBy.OTHER,
                "own pane": tab_revive._ClosedBy.SELF,
            },
        )

    def test_a_tab_moving_to_another_conversation_or_a_running_revive_marks_no_close(
        self,
    ) -> None:
        pid = self.world.add_tab("s1", handle="term_a")

        tab_revive._record_tabs()
        self.world.remove_process(pid)
        self.world.add_tab("s2", handle="term_a")
        tab_revive._record_tabs()
        self.assertIsNone(tab_revive._read_catalog()["s1"].closed_at)
        self._hold_revive_lock()
        self.world.add_tab("s3", handle="term_c")
        tab_revive._record_tabs()
        self.world.remove_process(self.world.next_pid - 1)
        tab_revive._record_tabs()
        self.assertIsNone(tab_revive._read_catalog()["s3"].closed_at)

    def test_one_conversation_in_two_tabs_is_told_once(self) -> None:
        self.world.add_tab("s1", handle="term_a")
        self.world.add_tab("s1", handle="term_b")
        tab_revive._record_tabs()
        tab_revive._record_tabs()
        lines = [line for line in self.world.bulletin.read_text().splitlines() if "같은 대화 두 탭" in line]

        self.assertEqual(len(lines), 1)
        self.assertLessEqual(len(lines[0]), BULLETIN_ENTRY_LIMIT)

    def test_reopen_repairs_a_running_tab_without_bypass_and_refuses_one_already_right(
        self,
    ) -> None:
        self.world.add_tab("s1", handle="term_a")
        self.world.add_tab("s2", handle="term_b", flags=BYPASS)
        tab_revive._record_tabs()
        self._list_terminals(("term_a", "tab-1"), ("term_b", "tab-2"))
        calls = self._answer_wait_and_close()
        self._start_conversations_on_create()
        refused = self._reopen("s2", "--bypass")
        repaired = self._reopen("s1", "--bypass")

        self.assertEqual(repaired[0], 0)
        self.assertEqual(refused[0], tab_revive._REOPEN_RUNNING_EXIT)
        self.assertEqual([call[:2] for call in calls], [["terminal", "wait"], ["terminal", "close"]])
        self.assertIn(BYPASS, self.world.read_lines(STARTED_FILE)[0]["command"])

    def test_reopen_that_cannot_close_the_running_tab_opens_nothing(self) -> None:
        self.world.add_tab("s1", handle="term_a")
        tab_revive._record_tabs()
        self._list_terminals(("term_a", "tab-1"))
        self._answer_wait_and_close(close_succeeds=False)
        code, _, errors = self._reopen("s1", "--bypass")

        self.assertEqual(code, tab_revive._REOPEN_NOT_OPENED_EXIT)
        self.assertIn(tab_revive._CLOSE_FAILED, errors)
        self.assertEqual(self.world.read_lines(STARTED_FILE), [])

    def test_dry_run_shows_a_tab_it_would_restart(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            tab_revive._show_planned_tabs("")
        self.assertIn(f"Would restart title s1 (term_orca, missing: {BYPASS})", output.getvalue())

    def test_a_list_written_before_closed_marks_still_reads(self) -> None:
        tab = {key: "" for key in tab_revive._TAB_FIELDS} | {
            "session_id": "s1",
            "bypass_permissions": True,
        }
        (self.world.state).mkdir(parents=True, exist_ok=True)
        (self.world.state / "conversations.json").write_text(
            json.dumps({"version": 1, "conversations": {"s1": {**tab, "updated_at": 1.0}}})
        )

        self.assertIsNone(tab_revive._read_catalog()["s1"].closed_at)

    def test_only_a_close_call_of_this_tab_counts_as_closing_itself(self) -> None:
        cases = {
            'rg "orca terminal close" scripts': False,
            "git commit -m 'Fix orca terminal close'": False,
            "orca terminal close --terminal=term_other --json": False,
            "orca terminal close --terminal term_other": False,
            "orca terminal close --terminal=term_me --json": True,
            "echo done; orca terminal close": True,
            'orca-dev terminal close --terminal "$ORCA_TERMINAL_HANDLE"': True,
            "HOME=/tmp orca terminal close --tab": True,
            "cd /work\norca terminal close --terminal term_me": True,
        }
        found = {command: tab_revive._is_self_close(command, "term_me") for command in cases}

        self.assertEqual(found, cases)

    def test_a_reopen_holding_the_lock_keeps_no_recorded_options(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._hold_revive_lock(tab_revive._REOPEN_HOLDER)
        tab_revive._record_tabs()
        self.assertFalse(tab_revive._list_snapshots()[-1].tabs[0].bypass_permissions)

    def test_a_tab_waiting_to_close_for_a_repair_stays_in_the_repair_list(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        wanted = tab_revive._find_source_snapshot(NEW_BOOT).tabs[0]

        self.world.add_tab("s1", handle="term_orca")
        tab_revive._add_repairing(wanted, NEW_BOOT)
        tab_revive._record_tabs()
        self.assertEqual(list(tab_revive._read_repairing_tabs()), ["s1"])
        self.assertTrue(tab_revive._list_snapshots()[-1].tabs[0].bypass_permissions)
        self._end_pane("term_orca")
        self.world.add_tab("s1", handle="term_new", flags=BYPASS)
        tab_revive._record_tabs()
        self.assertEqual(tab_revive._read_repairing_tabs(), {})

    def test_a_tab_closed_for_a_repair_reopens_at_the_next_boot_with_its_options(self) -> None:
        self._record_old_boot_with("s2", "")
        source = tab_revive._find_source_snapshot(NEW_BOOT)
        wanted = tab_revive.replace(source.tabs[0], session_id="s1", bypass_permissions=True)

        tab_revive._add_repairing(wanted, OLD_BOOT)
        pending = {tab.session_id: tab.bypass_permissions for tab in tab_revive._list_pending_tabs(source, None)}

        self.assertEqual(pending, {"s1": True, "s2": False})

    def test_a_damaged_repair_list_does_not_stop_the_record(self) -> None:
        path = self.world.state / tab_revive._REPAIRING_FILE

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"s1": {"tab": None}, "s2": "damaged"}))
        self.assertEqual(tab_revive._record_tabs(), 0)
        self.assertEqual(json.loads(path.read_text()), {})

    def test_a_slow_exit_after_the_close_keeps_the_tab_in_the_repair_list(self) -> None:
        self._record_old_boot_with("s1", BYPASS)
        self.world.add_tab("s1", handle="term_orca")
        self._list_terminals(("term_orca", "tab-1"))
        self._answer_wait_and_close(ends_pane=False)
        timing = tab_revive.replace(NO_WAIT, close_wait_limit=0.1)
        (self.world.orca_folder / "reachable").touch()
        self.assertEqual(tab_revive._revive_with_lock(timing, ""), 0)
        result = tab_revive._read_revive_record(NEW_BOOT).results["s1"]

        self.assertIn(tab_revive._STILL_RUNNING, result.detail)
        self.assertIn("--bypass", result.detail)
        self.assertEqual(list(tab_revive._read_repairing_tabs()), ["s1"])

    def test_the_idle_wait_asks_orca_for_an_ended_turn_within_its_limit(self) -> None:
        calls: list[tuple[list[str], float]] = []
        timing = tab_revive._Timing()

        with mock.patch.object(tab_revive, "_run_orca", lambda arguments, timeout: calls.append((arguments, timeout))):
            tab_revive._wait_for_idle("term_x", timing)
        expected = [
            "terminal",
            "wait",
            "--terminal",
            "term_x",
            "--for",
            "tui-idle",
            "--timeout-ms",
            str(int(timing.idle_wait_limit * 1000)),
            "--json",
        ]

        self.assertEqual(calls, [(expected, timing.idle_wait_limit + 15)])

    def test_notices_stay_short_with_long_titles_and_real_handles(self) -> None:
        tab = tab_revive._Tab(
            session_id="s1",
            worktree_id=f"repo::{WORKTREE}",
            worktree_path=WORKTREE,
            working_directory=WORKTREE,
            terminal_handle=REAL_HANDLE,
            title="긴 제목 " * 30,
            bypass_permissions=False,
            model="",
            effort="",
        )
        handles = [f"{REAL_HANDLE[:-1]}{index}" for index in range(4)]
        lives = [tab_revive._LiveTab(tab_revive.replace(tab, terminal_handle=handle), False, 0) for handle in handles]
        entry = tab_revive._CatalogEntry(tab, 1.0, closed_at=1.0, closed_by="newer-kind")
        notices = [
            tab_revive._build_resurrection_notice(entry, lives[0]),
            tab_revive._build_duplicate_notice(lives, handles),
        ]

        self.assertTrue(
            all(len(notice) <= BULLETIN_ENTRY_LIMIT for notice in notices), [len(notice) for notice in notices]
        )
        self.assertIn(tab_revive._CLOSED_BY_LABELS[tab_revive._ClosedBy.OTHER], notices[0])

    def _record_old_boot_with(self, session_id: str, flags: str) -> None:
        self.world.set_boot(OLD_BOOT)
        pid = self.world.add_tab(session_id, handle=f"term_{session_id}", flags=flags)

        tab_revive._record_tabs()
        self.world.remove_process(pid)
        self.world.set_boot(NEW_BOOT)

    def _list_terminals(self, *panes: tuple[str, str]) -> None:
        terminals = [{"handle": handle, "tabId": tab_id} for handle, tab_id in panes]

        (self.world.orca_folder / TERMINALS_FILE).write_text(
            json.dumps({"ok": True, "result": {"terminals": terminals}})
        )

    def _hold_revive_lock(self, holder: str = tab_revive._REVIVE_HOLDER) -> None:
        lock = self.world.state / tab_revive._LOCK_FILE

        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(holder)
        (self.world.proc / "locks").write_text(f"1: FLOCK  ADVISORY  WRITE 99 00:2f:{lock.stat().st_ino} 0 EOF\n")

    def test_revive_holds_later_notices_once_a_tab_meets_the_usage_limit(self) -> None:
        self._record_old_boot("s1", "s2", "s3")
        self._start_conversations_on_create(replies={"s1": [LIMIT_LINE]})
        self.assertEqual(self._revive(), 0)
        commands = [line["command"] for line in self.world.read_lines(STARTED_FILE)]
        results = tab_revive._read_revive_record(NEW_BOOT).results
        entries = self.world.bulletin.read_text().splitlines()[-2:]
        report = self.world.read_report()

        self.assertIn(tab_revive._REVIVE_TAG, commands[0])
        self.assertTrue(all(shlex.split(command)[0] == REVIVE_MARK for command in commands[1:]), commands)
        self.assertTrue(all(shlex.split(command)[-1] in ("s2", "s3") for command in commands[1:]), commands)
        self.assertEqual(
            [(key, result.stopped_at_limit, result.notice_held) for key, result in results.items()],
            [("s1", True, False), ("s2", False, True), ("s3", False, True)],
        )
        self.assertTrue(tab_revive._find_live_tab("s2").started_by_revive)
        self.assertIn("한도가 풀린 뒤에 각 마스터가", entries[0])
        self.assertIn("한도 메뉴에 멈춤 1개(‹title s1›) · 안내 미룸 2개", entries[1])
        self.assertIn("'기다림'", entries[1])
        self.assertTrue(all(len(entry) <= BULLETIN_ENTRY_LIMIT for entry in entries), [len(entry) for entry in entries])
        self.assertIn("| title s1 | 다시 열림, 한도 메뉴에 멈춤 |", report)
        self.assertIn("| title s2 | 다시 열림, 안내 미룸 |", report)
        self.assertIn("사용량 한도: 한도 메뉴에 멈춤 1개", report)

    def test_revive_holds_every_notice_when_the_usage_panel_read_a_used_up_limit(self) -> None:
        resets_at = time.time() + SECONDS_PER_HOUR
        limits = [
            {"kind": "five_hour", "percentUsed": 100, "resetsAt": _format_utc(resets_at)},
            {"kind": "seven_day", "percentUsed": 40, "resetsAt": _format_utc(resets_at + SECONDS_PER_DAY)},
        ]

        self._write_limits(limits)
        self._record_old_boot("s1", "s2")
        self._start_conversations_on_create()
        self.assertEqual(self._revive(), 0)
        commands = [line["command"] for line in self.world.read_lines(STARTED_FILE)]
        entries = self.world.bulletin.read_text().splitlines()[-2:]
        shown_reset = datetime.fromtimestamp(resets_at).strftime(tab_revive._SHORT_TIME_FORMAT)

        self.assertTrue(all(tab_revive._REVIVE_TAG not in command for command in commands), commands)
        self.assertIn(f"한도가 풀린 뒤({shown_reset})에", entries[0])
        self.assertIn("안내 미룸 2개", entries[1])
        self.assertNotIn("멈춤", entries[1])
        self.assertNotIn("기다림", entries[1])

    def test_dry_run_shows_tabs_opening_without_the_notice_while_the_limit_is_used_up(self) -> None:
        self._write_limits([{"kind": "seven_day", "percentUsed": 100, "resetsAt": _format_utc(time.time() + 600)}])
        self._record_old_boot("s1")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            tab_revive._show_planned_tabs("")
        self.assertIn("usage limit is used up", output.getvalue())
        self.assertNotIn(tab_revive._REVIVE_TAG, output.getvalue())
        self.assertIn(f"{REVIVE_MARK} claude --resume s1", output.getvalue())

    def test_a_tab_repaired_at_boot_that_meets_the_limit_holds_later_notices(self) -> None:
        self.world.set_boot(OLD_BOOT)
        pids = [self.world.add_tab("s1", handle="term_s1", flags=BYPASS), self.world.add_tab("s2", handle="term_s2")]

        tab_revive._record_tabs()
        for pid in pids:
            self.world.remove_process(pid)
        self.world.set_boot(NEW_BOOT)
        self.world.add_tab("s1", handle="term_orca")
        self._append_transcript("s1", [LIMIT_LINE])
        self._list_terminals(("term_orca", "tab-1"))
        self._answer_wait_and_close()
        self._start_conversations_on_create(replies={"s1": [REPLY_LINE, LIMIT_LINE]})
        self.assertEqual(self._revive(), 0)
        results = tab_revive._read_revive_record(NEW_BOOT).results
        commands = [line["command"] for line in self.world.read_lines(STARTED_FILE)]

        self.assertEqual(results["s1"].outcome, tab_revive._Outcome.RESTARTED)
        self.assertTrue(results["s1"].stopped_at_limit)
        self.assertTrue(results["s2"].notice_held)
        self.assertEqual(shlex.split(commands[-1])[0], REVIVE_MARK)

    def test_a_limit_line_counts_only_after_the_offset_and_until_a_reply_or_a_cancel(self) -> None:
        cases = {
            "nothing yet": ([], tab_revive._LimitState.WAITING),
            "limit": ([LIMIT_LINE], tab_revive._LimitState.STOPPED),
            "synthetic note after the limit": ([LIMIT_LINE, SYNTHETIC_LINE], tab_revive._LimitState.STOPPED),
            "reply after the limit": ([LIMIT_LINE, REPLY_LINE], tab_revive._LimitState.ANSWERED),
            "cancel after the limit": ([LIMIT_LINE, CANCELLED_LINE], tab_revive._LimitState.ANSWERED),
            "limit after a reply": ([REPLY_LINE, LIMIT_LINE], tab_revive._LimitState.STOPPED),
            "quoted words": ([QUOTED_LIMIT_LINE], tab_revive._LimitState.WAITING),
        }

        for name, (lines, expected) in cases.items():
            with self.subTest(name):
                self._write_turns("s1", [])
                self._append_transcript("s1", [LIMIT_LINE])
                offset = tab_revive._read_transcript_size("s1")
                self._append_transcript("s1", lines)
                self.assertEqual(tab_revive._read_limit_state("s1", offset), expected)

    def test_limit_reading_takes_the_latest_reset_of_a_used_up_limit_from_the_last_week(self) -> None:
        now = datetime.now(timezone.utc)
        soon = _format_utc(now.timestamp() + SECONDS_PER_HOUR)
        later = _format_utc(now.timestamp() + 2 * SECONDS_PER_HOUR)
        measured_at_milliseconds = now.timestamp() * MILLISECONDS_PER_SECOND
        cases = {
            "five hour used up": (
                [{"percentUsed": 100, "resetsAt": soon}, {"percentUsed": 40, "resetsAt": later}],
                measured_at_milliseconds,
                soon,
            ),
            "both used up": (
                [{"percentUsed": 100, "resetsAt": soon}, {"percentUsed": 100, "resetsAt": later}],
                measured_at_milliseconds,
                later,
            ),
            "one without reset": (
                [{"percentUsed": 100}, {"percentUsed": 100, "resetsAt": soon}],
                measured_at_milliseconds,
                soon,
            ),
            "reset passed": (
                [{"percentUsed": 100, "resetsAt": _format_utc(now.timestamp() - 60)}],
                measured_at_milliseconds,
                None,
            ),
            "six days old": (
                [{"percentUsed": 100, "resetsAt": soon}],
                measured_at_milliseconds - 6 * SECONDS_PER_DAY * MILLISECONDS_PER_SECOND,
                soon,
            ),
        }

        for name, (limits, measured_at, expected) in cases.items():
            with self.subTest(name):
                reading = tab_revive._build_limit_reading({"at": measured_at, "limits": limits}, now)
                resets_at = reading.resets_at if reading is not None else "missing"

                self.assertEqual(resets_at, tab_revive._parse_utc_time(expected) if expected else None)
        for name, content in {
            "eight days old": {
                "at": measured_at_milliseconds - 8 * SECONDS_PER_DAY * MILLISECONDS_PER_SECOND,
                "limits": [],
            },
            "from the future": {
                "at": measured_at_milliseconds + SECONDS_PER_HOUR * MILLISECONDS_PER_SECOND,
                "limits": [],
            },
            "time in seconds": {"at": now.timestamp(), "limits": []},
            "no limits": {"at": measured_at_milliseconds},
        }.items():
            with self.subTest(name):
                self.assertIsNone(tab_revive._build_limit_reading(content, now))
        tab_revive._USAGE_LIMITS_FILE.write_text('{"at": 1')
        self.assertIsNone(tab_revive._read_limit_reading())

    def test_a_revive_going_on_after_a_stop_holds_notices_until_a_later_reading_shows_room(self) -> None:
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)
        stopped_at = time.time() - 60

        record.results["s1"] = tab_revive._TabResult(tab_revive._Outcome.OPENED, stopped_at, stopped_at_limit=True)
        self.assertTrue(tab_revive._decide_notice_hold(record.results.values()).hold_notice)
        self._write_limits([{"percentUsed": 30, "resetsAt": _format_utc(time.time() + 600)}], stopped_at - 30)
        self.assertTrue(tab_revive._decide_notice_hold(record.results.values()).hold_notice)
        self._write_limits([{"percentUsed": 30, "resetsAt": _format_utc(time.time() + 600)}])
        self.assertFalse(tab_revive._decide_notice_hold(record.results.values()).hold_notice)

    def test_a_notice_free_command_puts_the_mark_right_before_claude_and_no_empty_word(self) -> None:
        tab = tab_revive._Tab("s1", "repo::/w", "/w", "/w/sub", "term_1", "t", True, "", "low")
        command = tab_revive._build_claude_command(tab, "")

        self.assertTrue(command.startswith(f"cd -- /w/sub && {REVIVE_MARK} claude "), command)
        self.assertTrue(command.endswith("--resume s1"), command)

    def test_an_old_result_without_the_limit_fields_still_reads(self) -> None:
        result = tab_revive._read_tab_result({"outcome": "opened", "at": 1.0})

        self.assertEqual((result.notice_offset, result.notice_held, result.stopped_at_limit), (None, False, False))

    def test_the_limit_line_stays_within_a_bulletin_entry_with_many_long_titles(self) -> None:
        tabs = tuple(
            tab_revive._Tab(f"s{index}", "", "/w", "/w", f"term_{index}", "가" * 60, False, "", "")
            for index in range(5)
        )
        source = tab_revive._Snapshot(OLD_BOOT, 1, 0.0, tabs)
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)

        for tab in tabs:
            record.results[tab.session_id] = tab_revive._TabResult(
                tab_revive._Outcome.OPENED, 0.0, stopped_at_limit=True, notice_held=True
            )
        summary = tab_revive._build_limit_summary(record, source)
        to_do = "; ".join(tab_revive._list_limit_to_do(record))
        line = tab_revive._LIMIT_LINE.format(
            headline=tab_revive._build_headline(datetime.now()), summary=summary, to_do=to_do
        )

        self.assertIn("외 3개", line)
        self.assertLessEqual(len("- 2026-12-14 02:31 · " + line), BULLETIN_ENTRY_LIMIT)

    def test_a_limit_line_from_an_earlier_night_does_not_hold_notices(self) -> None:
        self._record_old_boot("s1", "s2")
        self._append_transcript("s1", [LIMIT_LINE])
        self._start_conversations_on_create()
        self.assertEqual(self._revive(), 0)
        commands = [line["command"] for line in self.world.read_lines(STARTED_FILE)]
        results = tab_revive._read_revive_record(NEW_BOOT).results

        self.assertTrue(all(tab_revive._REVIVE_TAG in command for command in commands), commands)
        self.assertFalse(any(result.stopped_at_limit or result.notice_held for result in results.values()))
        self.assertIn(tab_revive._FIRST_MESSAGE_TO_DO, self.world.read_report())

    def test_a_revive_going_on_marks_a_stop_its_cut_short_run_missed_before_the_next_notice(self) -> None:
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)

        self._record_old_boot("s1", "s2")
        record.results["s1"] = tab_revive._TabResult(tab_revive._Outcome.OPENED, time.time(), notice_offset=0)
        tab_revive._save_revive_record(record)
        self._append_transcript("s1", [LIMIT_LINE])
        self._start_conversations_on_create()
        self.assertEqual(self._revive(), 0)
        commands = [line["command"] for line in self.world.read_lines(STARTED_FILE)]
        results = tab_revive._read_revive_record(NEW_BOOT).results
        report = self.world.read_report()

        self.assertEqual([shlex.split(command)[-1] for command in commands], ["s2"])
        self.assertNotIn(tab_revive._REVIVE_TAG, commands[0])
        self.assertEqual((results["s1"].stopped_at_limit, results["s2"].notice_held), (True, True))
        self.assertNotIn(tab_revive._FIRST_MESSAGE_TO_DO, report)
        self.assertIn("실패한 탭은 한도가 풀린 뒤에", report)

    def test_the_last_look_marks_a_late_tab_and_waits_only_while_a_notice_is_unanswered(self) -> None:
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)
        hold = tab_revive._NoticeHold(False, None)
        timing = tab_revive.replace(NO_WAIT, limit_check_wait=5)

        record.results["s1"] = tab_revive._TabResult(tab_revive._Outcome.OPENED, time.time(), notice_offset=0)
        self._append_transcript("s1", [LIMIT_LINE])
        with mock.patch.object(tab_revive.time, "sleep") as sleep:
            tab_revive._mark_last_stopped_tabs(record, hold, timing)
            sleep.assert_not_called()
            self.assertEqual((record.results["s1"].stopped_at_limit, hold.hold_notice), (True, True))
            record.results["s2"] = tab_revive._TabResult(tab_revive._Outcome.OPENED, time.time(), notice_offset=0)
            tab_revive._mark_last_stopped_tabs(record, hold, timing)
            sleep.assert_called_once_with(5)
        self.assertEqual((record.results["s1"].stopped_at_limit, hold.hold_notice), (True, True))

    def test_an_answer_after_the_limit_line_clears_the_stop_without_holding_notices(self) -> None:
        record = tab_revive._ReviveRecord(boot_id=NEW_BOOT, source_boot_id=OLD_BOOT, started_at=0.0)
        hold = tab_revive._NoticeHold(False, None)
        result = tab_revive._TabResult(tab_revive._Outcome.OPENED, time.time(), notice_offset=0, stopped_at_limit=True)

        record.results["s1"] = result
        self._append_transcript("s1", [LIMIT_LINE, REPLY_LINE])
        tab_revive._mark_stopped_tabs(record, hold)
        self.assertEqual((record.results["s1"].stopped_at_limit, hold.hold_notice), (False, False))

    def test_a_damaged_limit_reading_neither_stops_the_revive_nor_reads_as_room(self) -> None:
        now = datetime.now(timezone.utc)
        measured_at_milliseconds = now.timestamp() * MILLISECONDS_PER_SECOND
        far_reset = [{"percentUsed": 100, "resetsAt": "9999-12-31T23:00:00Z"}]
        no_reset = [{"percentUsed": 100}]

        tab_revive._USAGE_LIMITS_FILE.write_text('{"at": 1' + "0" * 400 + ', "limits": []}')
        self.assertIsNone(tab_revive._read_limit_reading())
        self.assertEqual(
            tab_revive._build_limit_reading({"at": measured_at_milliseconds, "limits": far_reset}, now),
            tab_revive._LimitReading(measured_at_milliseconds / MILLISECONDS_PER_SECOND, False, None),
        )
        self.assertEqual(
            tab_revive._build_limit_reading({"at": measured_at_milliseconds, "limits": no_reset}, now),
            tab_revive._LimitReading(measured_at_milliseconds / MILLISECONDS_PER_SECOND, True, None),
        )

    def test_a_limit_line_needs_the_informational_kind(self) -> None:
        other_line = {**LIMIT_LINE, "subtype": "local_command", "content": "Context limit reached"}

        self.assertTrue(tab_revive._is_limit_line(LIMIT_LINE))
        self.assertFalse(tab_revive._is_limit_line(other_line))

    def _write_turns(self, session_id: str, turns: list[tuple[str, str]]) -> None:
        lines = [
            {"type": "user", "message": {"content": text}}
            if role == "user"
            else {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": text}}]},
            }
            for role, text in turns
        ]

        (self.world.projects / "folder" / f"{session_id}.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines)
        )

    def _write_transcript(self, session_id: str, command: str) -> None:
        self._write_turns(session_id, [("user", "끝났으면 닫아 주세요"), ("assistant", command)])

    def _answer_wait_and_close(
        self,
        *,
        wait_succeeds: bool = True,
        close_succeeds: bool = True,
        ends_pane: bool = True,
    ) -> list[list[str]]:
        """Answer Orca's wait and close as Orca does, a close ending the Claude that ran in the pane."""
        calls: list[list[str]] = []
        original = tab_revive._run_orca

        def run(arguments: list[str], timeout_seconds: float) -> dict[str, Any] | None:
            is_close = arguments[:2] == ["terminal", "close"]

            if arguments[:2] == ["terminal", "wait"] or is_close:
                calls.append(list(arguments))
            if arguments[:2] == ["terminal", "wait"]:
                return {"ok": True, "result": {}} if wait_succeeds else None
            elif is_close and close_succeeds:
                if ends_pane:
                    self._end_pane(arguments[arguments.index("--terminal") + 1])
                return {"ok": True, "result": {}}
            elif is_close:
                return None
            else:
                return original(arguments, timeout_seconds)

        patcher = mock.patch.object(tab_revive, "_run_orca", run)

        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def _end_pane(self, handle: str) -> None:
        for folder in list(self.world.proc.iterdir()):
            environment = folder / "environ"

            if environment.exists() and f"ORCA_TERMINAL_HANDLE={handle}\0" in environment.read_text():
                self.world.remove_process(int(folder.name))

    def _record_old_boot(self, *session_ids: str) -> list[int]:
        self.world.set_boot(OLD_BOOT)
        pids = [self.world.add_tab(session_id, handle=f"term_{session_id}") for session_id in session_ids]

        tab_revive._record_tabs()
        for pid in pids:
            self.world.remove_process(pid)
        self.world.set_boot(NEW_BOOT)
        return pids

    def _reopen(self, *arguments: str) -> tuple[int, str, str]:
        output = io.StringIO()
        errors = io.StringIO()

        (self.world.orca_folder / "reachable").touch()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = tab_revive.main(["reopen", *arguments])
        return code, output.getvalue(), errors.getvalue()

    def _revive(self) -> int:
        (self.world.orca_folder / "reachable").touch()
        return int(tab_revive._revive_with_lock(NO_WAIT, ""))

    def _start_conversations_on_create(
        self,
        *,
        lose_server: bool = False,
        replies: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        """Make the fake orca start a fake Claude for each created tab, as Orca and claude --resume do, with the
        variables set before claude and the transcript lines its first prompt brings; with lose_server, the Orca server
        stops answering after the first tab."""
        original = tab_revive._run_orca

        def run_and_start(arguments: list[str], timeout_seconds: float) -> dict[str, Any] | None:
            answer: dict[str, Any] | None = original(arguments, timeout_seconds)

            if answer and arguments[:2] == ["terminal", "create"]:
                self._start_conversation(arguments[arguments.index("--command") + 1], (replies or {}))
                if lose_server:
                    (self.world.orca_folder / "reachable").unlink()
            return answer

        patcher = mock.patch.object(tab_revive, "_run_orca", run_and_start)

        patcher.start()
        self.addCleanup(patcher.stop)

    def _start_conversation(self, command: str, replies: dict[str, list[dict[str, Any]]]) -> None:
        words = shlex.split(command)
        start = words.index("&&") + 1 if "&&" in words else 0
        session_id = words[words.index("--resume") + 1]
        environment = dict(word.split("=", 1) for word in words[start : words.index("claude")])
        transcript = self.world.transcript_path(session_id)

        self.world.add_tab(session_id, handle="term_new", written=not transcript.exists(), environment=environment)
        with transcript.open("a") as lines:
            lines.writelines(json.dumps(line) + "\n" for line in replies.get(session_id, []))

    def _write_limits(self, limits: list[dict[str, Any]], measured_at: float | None = None) -> None:
        reading = {
            "at": int((time.time() if measured_at is None else measured_at) * MILLISECONDS_PER_SECOND),
            "limits": limits,
        }

        tab_revive._USAGE_LIMITS_FILE.write_text(json.dumps(reading))

    def _append_transcript(self, session_id: str, lines: list[dict[str, Any]]) -> None:
        with self.world.transcript_path(session_id).open("a") as transcript:
            transcript.writelines(json.dumps(line) + "\n" for line in lines)


def _format_utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


if __name__ == "__main__":
    unittest.main()
