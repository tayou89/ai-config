"""Tests for the start check that picks the computer a new session opens on (work_computer.py)."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"

if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

work_computer = importlib.import_module("work_computer")
Computer = work_computer.Computer
Measurement = work_computer.Measurement
Placement = work_computer.Placement
Reading = work_computer.Reading
RemoteComputer = work_computer.RemoteComputer
Settings = work_computer.Settings
StartRequest = work_computer.StartRequest

GIB = 1024**3
NOW = 1_800_000_000.0
REMOTE = RemoteComputer(label="노트북", ssh_host="laptop-linux", orca_environment="laptop-linux")
MAC_SETTINGS = Settings(this_label="맥", remote=REMOTE)
MAC_VM_STAT = (
    "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
    "Pages free:                                3311.\n"
    "Swapins:                                   310687497.\n"
    "Swapouts:                                  322364955.\n"
)
MAC_BATTERY = (
    "Now drawing from 'AC Power'\n -InternalBattery-0 (id=22544483)\t80%; AC attached; not charging present: true\n"
)
MAC_BATTERY_ONLY = (
    "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=22544483)\t80%; discharging; present: true\n"
)
MAC_THERMAL_QUIET = (
    "Note: No thermal warning level has been recorded\n"
    "Note: No performance warning level has been recorded\n"
    "Note: No CPU power status has been recorded\n"
)
MAC_THERMAL_LIMITED = (
    "CPU Power notify\n\tCPU_Scheduler_Limit \t= 100\n\tCPU_Available_CPUs \t= 10\n\tCPU_Speed_Limit \t= 70\n"
)
MAC_LID_OPEN = '  "AppleClamshellCausesSleep" = Yes\n  "AppleClamshellState" = No\n'
LINUX_PRESSURE = (
    "some avg10=80.92 avg60=83.11 avg300=86.60 total=21816518166\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
)
LINUX_MEMORY = "MemTotal:       32000000 kB\nMemAvailable:   21193492 kB\n"
ROOMY_MAC = Reading(
    system=work_computer.MAC,
    read_at=NOW,
    load=5.84,
    threads=10,
    pressure_level=1,
    swapouts=322364955,
    swapping=False,
    swap_window_seconds=300.0,
    on_power=True,
    lid_open=True,
    thermal_warning=False,
    task_sessions=0,
)
BUSY_LAPTOP = Reading(
    system=work_computer.LINUX,
    read_at=NOW,
    load=50.56,
    threads=12,
    cpu_wait_percent=83.11,
    memory_available_bytes=21193492 * 1024,
)
IDLE_LAPTOP = replace(BUSY_LAPTOP, load=2.0, cpu_wait_percent=4.0)


def decide(this: Reading, remote: Reading | None, settings: Settings = MAC_SETTINGS, pending: int = 0) -> Placement:
    measurement = Measurement(this, remote, "" if remote is not None else "ssh 실패", 0)

    return work_computer.decide(settings, measurement, pending)


class ParseTest(unittest.TestCase):
    """The readers take the outputs seen on the Mac and the laptop on 2026-12-07 16:56."""

    def test_mac_outputs_read_as_their_values(self) -> None:
        self.assertEqual(work_computer.parse_swapouts(MAC_VM_STAT), 322364955)
        self.assertIs(work_computer.parse_power(MAC_BATTERY), True)
        self.assertIs(work_computer.parse_power(MAC_BATTERY_ONLY), False)
        self.assertIs(work_computer.parse_lid(MAC_LID_OPEN), True)
        self.assertIs(work_computer.parse_lid(MAC_LID_OPEN.replace('State" = No', 'State" = Yes')), False)
        self.assertIs(work_computer.parse_thermal_warning(MAC_THERMAL_QUIET), False)
        self.assertIs(work_computer.parse_thermal_warning(MAC_THERMAL_LIMITED), True)
        self.assertEqual(work_computer.parse_pressure_level("2\n"), 2)

    def test_linux_outputs_read_as_their_values(self) -> None:
        self.assertEqual(work_computer.parse_linux_pressure(LINUX_PRESSURE), 83.11)
        self.assertEqual(work_computer.parse_linux_memory(LINUX_MEMORY), 21193492 * 1024)

    def test_missing_outputs_read_as_unknown(self) -> None:
        """A Mac without a lid prints no clamshell state, and a failed command prints nothing."""
        for parse in [
            work_computer.parse_swapouts,
            work_computer.parse_power,
            work_computer.parse_lid,
            work_computer.parse_thermal_warning,
            work_computer.parse_pressure_level,
            work_computer.parse_linux_pressure,
            work_computer.parse_linux_memory,
        ]:
            with self.subTest(parse=parse.__name__):
                self.assertIsNone(parse(""))


class SwapTest(unittest.TestCase):
    def test_swapping_is_judged_only_against_a_reading_one_to_thirty_minutes_old(self) -> None:
        previous = replace(ROOMY_MAC, read_at=NOW - 300, swapouts=100)
        cases = [
            (100, previous, (False, 300.0)),
            (150, previous, (True, 300.0)),
            (150, replace(previous, read_at=NOW - 30), (None, None)),
            (150, replace(previous, read_at=NOW - 3600), (None, None)),
            (150, None, (None, None)),
            (50, previous, (None, None)),
        ]

        for current, earlier, expected in cases:
            with self.subTest(current=current, earlier=earlier):
                self.assertEqual(work_computer.compare_swapouts(current, earlier, NOW), expected)


class DecideTest(unittest.TestCase):
    def test_the_remote_computer_is_picked_while_it_has_room(self) -> None:
        placement = decide(ROOMY_MAC, IDLE_LAPTOP)

        self.assertEqual(placement.computer, Computer.REMOTE)
        self.assertTrue(placement.line.startswith("열 곳: 노트북"))

    def test_the_main_computer_is_picked_when_the_remote_is_short_and_it_has_room(self) -> None:
        placement = decide(ROOMY_MAC, BUSY_LAPTOP)

        self.assertEqual(placement.computer, Computer.THIS)
        self.assertIn("CPU 기다림 83% ≥ 50%", placement.line)

    def test_each_mac_limit_keeps_the_session_on_the_remote(self) -> None:
        limits = {
            "pressure_level": 2,
            "swapping": True,
            "on_power": False,
            "lid_open": False,
            "thermal_warning": True,
            "task_sessions": 1,
        }

        for field, value in limits.items():
            with self.subTest(field=field):
                mac = replace(ROOMY_MAC, **{field: value})

                self.assertEqual(decide(mac, BUSY_LAPTOP).computer, Computer.REMOTE)

    def test_starts_earlier_in_the_line_or_logged_recently_fill_the_tab_limit(self) -> None:
        free = replace(ROOMY_MAC, task_sessions=0)
        cases = [
            (Measurement(free, BUSY_LAPTOP, "", 0), 0, Computer.THIS),
            (Measurement(free, BUSY_LAPTOP, "", 0), 1, Computer.REMOTE),
            (Measurement(free, BUSY_LAPTOP, "", 1), 0, Computer.REMOTE),
            (Measurement(replace(free, task_sessions=None), BUSY_LAPTOP, "", 0), 0, Computer.REMOTE),
        ]

        for measurement, pending, expected in cases:
            with self.subTest(measurement=measurement, pending=pending):
                self.assertEqual(work_computer.decide(MAC_SETTINGS, measurement, pending).computer, expected)

    def test_an_unread_mac_value_counts_as_no_room(self) -> None:
        for field in ["pressure_level", "swapping", "on_power", "lid_open", "thermal_warning", "task_sessions"]:
            with self.subTest(field=field):
                mac = replace(ROOMY_MAC, **{field: None})
                placement = decide(mac, BUSY_LAPTOP)

                self.assertEqual(placement.computer, Computer.REMOTE)
                self.assertIn("모름", placement.line)

    def test_an_unread_remote_value_does_not_count_as_short(self) -> None:
        laptop = replace(IDLE_LAPTOP, cpu_wait_percent=None, version=work_computer.READING_VERSION + 1)
        placement = decide(ROOMY_MAC, laptop)

        self.assertEqual(placement.computer, Computer.REMOTE)
        self.assertIn("CPU 기다림 모름", placement.line)
        self.assertIn("도구 판", placement.line)

    def test_an_unreachable_remote_opens_on_the_main_computer_only_with_room(self) -> None:
        roomy = decide(ROOMY_MAC, None)
        pressed = decide(replace(ROOMY_MAC, pressure_level=2), None)

        self.assertEqual(roomy.computer, Computer.THIS)
        self.assertIsNone(pressed.computer)
        self.assertIn("닿지 않음", pressed.line)

    def test_a_computer_without_a_remote_picks_itself(self) -> None:
        placement = decide(BUSY_LAPTOP, None, Settings())

        self.assertEqual(placement.computer, Computer.THIS)
        self.assertIn("모자람", placement.line)


class TargetTest(unittest.TestCase):
    def test_the_environment_names_the_computer(self) -> None:
        cases = [
            (None, Computer.THIS),
            ("local", Computer.THIS),
            ("laptop-linux", Computer.REMOTE),
            ("other", None),
            ("", None),
        ]

        for environment, expected in cases:
            with self.subTest(environment=environment):
                self.assertEqual(work_computer.find_target(MAC_SETTINGS, environment), expected)


class StartTest(unittest.TestCase):
    """judge_starts with the measurement replaced, logging into a folder of the test's own."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "placements.jsonl"
        self.settings = replace(MAC_SETTINGS, log_file=str(self.log))

    def judge(self, measurement: Measurement, *requests: StartRequest) -> list[work_computer.StartJudgment]:
        with mock.patch.object(work_computer, "measure", return_value=measurement) as measure:
            judgments = work_computer.judge_starts(self.settings, list(requests))

        self.assertLessEqual(measure.call_count, 1)
        return judgments

    def test_a_worktree_aimed_off_the_pick_is_refused_and_logged_as_not_run(self) -> None:
        [judgment] = self.judge(Measurement(ROOMY_MAC, IDLE_LAPTOP, "", 0), StartRequest(Computer.THIS, "", True))
        entries = work_computer.read_log_tail(self.log)

        self.assertTrue(judgment.refuses)
        self.assertEqual(judgment.picked, Computer.REMOTE)
        self.assertEqual([(entry["refused"], entry["ran"]) for entry in entries], [(True, False)])

    def test_a_worktree_aimed_at_a_short_remote_is_refused_when_the_main_computer_has_room(self) -> None:
        [judgment] = self.judge(Measurement(ROOMY_MAC, BUSY_LAPTOP, "", 0), StartRequest(Computer.REMOTE, "", True))

        self.assertTrue(judgment.refuses)
        self.assertEqual(judgment.picked, Computer.THIS)

    def test_a_reason_a_launch_or_a_settings_switch_lets_it_through(self) -> None:
        idle = Measurement(ROOMY_MAC, IDLE_LAPTOP, "", 0)

        self.assertFalse(self.judge(idle, StartRequest(Computer.THIS, "맥에서 앱을 열어야 함", True))[0].refuses)
        self.assertFalse(self.judge(idle, StartRequest(Computer.THIS, "", False))[0].refuses)
        self.settings = replace(self.settings, enforce=False)
        self.assertFalse(self.judge(idle, StartRequest(Computer.THIS, "", True))[0].refuses)

    def test_a_start_the_tool_cannot_place_passes(self) -> None:
        self.assertFalse(
            self.judge(Measurement(ROOMY_MAC, IDLE_LAPTOP, "", 0), StartRequest(None, "", True))[0].refuses
        )

    def test_an_unreachable_remote_lets_remote_starts_through_and_refuses_main_starts_without_room(self) -> None:
        pressed = Measurement(replace(ROOMY_MAC, pressure_level=2), None, "ssh 실패", 0)
        [to_remote] = self.judge(Measurement(ROOMY_MAC, None, "ssh 실패", 0), StartRequest(Computer.REMOTE, "", True))
        [to_main] = self.judge(pressed, StartRequest(Computer.THIS, "", True))

        self.assertFalse(to_remote.refuses)
        self.assertEqual(to_remote.picked, Computer.THIS)
        self.assertTrue(to_main.refuses)
        self.assertIsNone(to_main.picked)

    def test_a_second_start_onto_the_main_computer_in_one_line_finds_no_room(self) -> None:
        start = StartRequest(Computer.THIS, "", True)
        first, second = self.judge(Measurement(ROOMY_MAC, BUSY_LAPTOP, "", 0), start, start)
        entries = work_computer.read_log_tail(self.log)

        self.assertFalse(first.refuses)
        self.assertTrue(second.refuses)
        self.assertEqual([entry["ran"] for entry in entries], [False, False])

    def test_a_retry_toward_the_remote_within_three_minutes_is_not_measured_again(self) -> None:
        self.judge(Measurement(ROOMY_MAC, IDLE_LAPTOP, "", 0), StartRequest(Computer.THIS, "", True))
        with mock.patch.object(work_computer, "measure", side_effect=AssertionError("measured again")):
            [judgment] = work_computer.judge_starts(self.settings, [StartRequest(Computer.REMOTE, "", True)])

        self.assertFalse(judgment.refuses)
        self.assertIn("다시 재지 않음", judgment.line)

    def test_a_measurement_failure_gives_a_line_and_never_refuses(self) -> None:
        with mock.patch.object(work_computer, "measure", side_effect=OSError("no orca")):
            [judgment] = work_computer.judge_starts(self.settings, [StartRequest(Computer.THIS, "", True)])

        self.assertFalse(judgment.refuses)
        self.assertIn("재지 못했습니다", judgment.line)


class LogTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "placements.jsonl"

    def write_entries(self, entries: list[dict[str, object]]) -> None:
        self.log.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")

    def test_only_recent_starts_onto_this_computer_that_ran_count_toward_its_limit(self) -> None:
        start = {"target": "this", "refused": False, "ran": True}
        entries = [
            {**start, "time": NOW - 60},
            {**start, "time": NOW - 900},
            {**start, "time": NOW - 30, "ran": False},
            {**start, "time": NOW - 30, "target": "remote"},
        ]

        self.assertEqual(work_computer._count_recent_main_starts(entries, NOW), 1)

    def test_only_the_end_of_a_long_log_is_read_and_bad_lines_are_skipped(self) -> None:
        old = {"time": NOW - 60, "padding": "x" * 1000}

        self.write_entries([old] * 100)
        with self.log.open("a", encoding="utf-8") as log:
            log.write("{broken\n")
        entries = work_computer.read_log_tail(self.log)

        self.assertLess(len(entries), 100)
        self.assertGreater(len(entries), 0)

    def test_the_previous_reading_is_the_newest_of_this_system_one_to_thirty_minutes_old(self) -> None:
        def entry(system: str, age: float, swapouts: int | None) -> dict[str, object]:
            return {"this": asdict(replace(ROOMY_MAC, system=system, read_at=NOW - age, swapouts=swapouts))}

        entries = [
            entry(sys.platform, 600, 5),
            entry(sys.platform, 300, 7),
            entry("other", 200, 9),
            entry(sys.platform, 100, None),
            entry(sys.platform, 30, 11),
        ]
        previous = work_computer._find_previous_reading(entries, NOW)

        self.assertEqual(previous.swapouts if previous else None, 7)

    def test_a_missing_log_reads_as_empty(self) -> None:
        self.assertEqual(work_computer.read_log_tail(self.log), [])


class TaskSessionTest(unittest.TestCase):
    def test_claude_tabs_in_linked_worktrees_here_are_counted(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            linked = Path(folder) / "linked"
            original = Path(folder) / "original"

            linked.mkdir()
            (linked / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
            (original / ".git").mkdir(parents=True)
            tab = {"agentIdentity": "claude", "executionHostId": "local", "worktreePath": str(linked)}
            terminals = [
                tab,
                {**tab, "worktreePath": str(original)},
                {**tab, "executionHostId": "remote-1"},
                {"executionHostId": "local", "worktreePath": str(linked)},
            ]

            self.assertEqual(work_computer.count_task_sessions(terminals), 1)
            self.assertIsNone(work_computer.count_task_sessions([*terminals, {"agentIdentity": "claude"}]))


class SettingsTest(unittest.TestCase):
    def test_settings_come_from_the_claude_settings_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            values = {"label": "맥", "remote": asdict(REMOTE), "enforce": False, "log": "/x/log.jsonl"}

            (Path(folder) / work_computer.SETTINGS_NAME).write_text(json.dumps(values), encoding="utf-8")
            with mock.patch.dict(os.environ, {work_computer.CONFIG_DIRECTORY_VARIABLE: folder}):
                settings = work_computer.read_settings()

        self.assertEqual(settings, Settings(this_label="맥", remote=REMOTE, enforce=False, log_file="/x/log.jsonl"))

    def test_a_missing_file_measures_only_this_computer_and_a_broken_one_raises(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / work_computer.SETTINGS_NAME

            self.assertEqual(work_computer.read_settings(path), Settings())
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(work_computer.SettingsError):
                work_computer.read_settings(path)


class RemoteTest(unittest.TestCase):
    def test_the_remote_reading_comes_back_from_its_json(self) -> None:
        answer = subprocess.CompletedProcess([], 0, stdout=work_computer.reading_to_json(IDLE_LAPTOP), stderr="")

        with mock.patch.object(work_computer.subprocess, "run", return_value=answer):
            self.assertEqual(work_computer._read_remote(REMOTE), (IDLE_LAPTOP, ""))

    def test_a_failed_ssh_or_a_bad_answer_reads_as_unreachable_with_its_reason(self) -> None:
        refused = subprocess.CompletedProcess(
            [], 255, stdout="", stderr="ssh: connect to host x port 22: Connection refused\n"
        )
        garbled = subprocess.CompletedProcess([], 0, stdout="not json", stderr="")

        for answer, words in [(refused, "Connection refused"), (garbled, "JSONDecodeError")]:
            with self.subTest(words=words), mock.patch.object(work_computer.subprocess, "run", return_value=answer):
                reading, error = work_computer._read_remote(REMOTE)

                self.assertIsNone(reading)
                self.assertIn(words, error)

    def test_a_reading_from_a_newer_tool_keeps_the_fields_this_one_knows(self) -> None:
        values = {**asdict(IDLE_LAPTOP), "new_field": 1}

        self.assertEqual(work_computer.reading_from_mapping(values), IDLE_LAPTOP)

    def test_this_computer_reads_its_own_system_and_cores(self) -> None:
        reading = work_computer.read_this_computer()

        self.assertIn(reading.system, {work_computer.LINUX, sys.platform})
        self.assertEqual(reading.threads, os.cpu_count())
        self.assertLessEqual(abs(reading.read_at - time.time()), 60)


if __name__ == "__main__":
    unittest.main()
