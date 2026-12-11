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
import unittest
from datetime import datetime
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
NO_WAIT = tab_revive._Timing(
    runtime_poll=0,
    runtime_wait_limit=0,
    settle=0,
    launch_gap=0,
    load_wait_limit=0,
    conversation_wait_limit=1,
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
    ) -> int:
        shell = self.add_process("bash", 1, SHELL_PARENT, {})
        environment = {"ORCA_TERMINAL_HANDLE": handle, "ORCA_WORKTREE_ID": f"repo::{worktree}"}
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

    def _start_conversations_on_create(self, *, lose_server: bool = False) -> None:
        """Make the fake orca start a fake Claude for each created tab, as Orca and claude --resume do; with lose_server,
        the Orca server stops answering after the first tab."""
        original = tab_revive._run_orca

        def run_and_start(arguments: list[str], timeout_seconds: float) -> dict[str, Any] | None:
            answer: dict[str, Any] | None = original(arguments, timeout_seconds)

            if answer and arguments[:2] == ["terminal", "create"]:
                self.world.add_tab(shlex.split(arguments[arguments.index("--command") + 1])[-2], handle="term_new")
                if lose_server:
                    (self.world.orca_folder / "reachable").unlink()
            return answer

        patcher = mock.patch.object(tab_revive, "_run_orca", run_and_start)

        patcher.start()
        self.addCleanup(patcher.stop)


if __name__ == "__main__":
    unittest.main()
