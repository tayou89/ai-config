"""Tests for launch_agents.py: the agent file launchd reads, and loading, replacing, and removing it."""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import load_script

launch_agents = load_script("launch_agents")

FAKE_LAUNCHCTL = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

folder = Path(os.environ["FAKE_LAUNCHCTL_DIR"])
loaded = folder / "loaded"
with (folder / "calls.jsonl").open("a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "print":
    sys.exit(0 if loaded.exists() else 113)
elif sys.argv[1] == "bootstrap":
    loaded.touch()
elif sys.argv[1] == "bootout":
    loaded.unlink()
elif sys.argv[1] == "fail":
    print("refused", file=sys.stderr)
    sys.exit(5)
"""
WEEKLY = launch_agents.CalendarTime(hour=9, minute=0, weekday=1)
DAILY = launch_agents.CalendarTime(hour=12, minute=0)


class LaunchAgentsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._root = Path(directory.name)
        self._agents = self._root / "LaunchAgents"
        command = self._root / "launchctl"

        self.addCleanup(directory.cleanup)
        command.write_text(FAKE_LAUNCHCTL, encoding="utf-8")
        command.chmod(0o755)
        for patch in (
            mock.patch.object(launch_agents, "LAUNCH_AGENTS_DIRECTORY", self._agents),
            mock.patch.object(launch_agents, "LAUNCHCTL_COMMAND", str(command)),
            mock.patch.dict(os.environ, {"FAKE_LAUNCHCTL_DIR": str(self._root)}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_agent_file_runs_the_arguments_at_the_time_and_at_load(self) -> None:
        agent = self._make_agent("vault-weekly", WEEKLY)
        content = plistlib.loads(launch_agents.make_agent_text(agent).encode("utf-8"))

        self.assertEqual(content["Label"], "local.ai-config.vault-weekly")
        self.assertEqual(content["ProgramArguments"], ["/usr/bin/python3", "-E", "job.py"])
        self.assertEqual(content["StartCalendarInterval"], {"Hour": 9, "Minute": 0, "Weekday": 1})
        self.assertIs(content["RunAtLoad"], True)
        self.assertEqual(content["StandardOutPath"], str(agent.log_file))
        self.assertEqual(content["StandardErrorPath"], str(agent.log_file))

    def test_daily_agent_has_no_weekday(self) -> None:
        content = plistlib.loads(launch_agents.make_agent_text(self._make_agent("daily", DAILY)).encode("utf-8"))

        self.assertEqual(content["StartCalendarInterval"], {"Hour": 12, "Minute": 0})

    def test_installing_twice_replaces_the_loaded_agent(self) -> None:
        agent = self._make_agent("daily", DAILY)

        launch_agents.install_agent(agent)
        launch_agents.install_agent(agent)
        self.assertTrue(agent.path.is_file())
        self.assertTrue(agent.log_file.parent.is_dir())
        self.assertTrue(launch_agents.is_agent_loaded("daily"))
        self.assertEqual(
            [call[0] for call in self._read_calls()],
            ["print", "bootstrap", "print", "bootout", "bootstrap", "print"],
        )
        self.assertEqual(self._read_calls()[1], ["bootstrap", f"gui/{os.getuid()}", str(agent.path)])

    def test_removing_unloads_and_keeps_the_file_aside(self) -> None:
        agent = self._make_agent("daily", DAILY)
        kept = self._root / "state" / "disabled.plist"

        launch_agents.install_agent(agent)
        launch_agents.remove_agent("daily", kept)
        self.assertFalse(agent.path.exists())
        self.assertTrue(kept.is_file())
        self.assertFalse(launch_agents.is_agent_loaded("daily"))

    def test_removing_an_agent_never_installed_does_nothing(self) -> None:
        launch_agents.remove_agent("missing", self._root / "kept.plist")
        self.assertFalse((self._root / "kept.plist").exists())

    def test_start_now_kickstarts_the_agent(self) -> None:
        launch_agents.start_agent_now("daily")
        self.assertEqual(self._read_calls(), [["kickstart", f"gui/{os.getuid()}/local.ai-config.daily"]])

    def test_a_refused_command_raises_with_its_message(self) -> None:
        with self.assertRaisesRegex(OSError, "refused"):
            launch_agents.run_launchctl(["fail"])

    def _make_agent(self, name: str, start_time: Any) -> Any:
        arguments = ("/usr/bin/python3", "-E", "job.py")

        return launch_agents.Agent(name, arguments, start_time, self._root / "logs" / f"{name}.log")

    def _read_calls(self) -> list[list[str]]:
        lines = (self._root / "calls.jsonl").read_text(encoding="utf-8").splitlines()

        return [json.loads(line) for line in lines]


class HeldPythonTest(unittest.TestCase):
    def test_a_python_others_can_change_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            python = Path(directory) / "python3"

            python.symlink_to(sys.executable)
            self.assertIsNone(launch_agents.find_held_python(directory).path)

    def test_a_missing_python_is_refused(self) -> None:
        self.assertIsNone(launch_agents.find_held_python("/nonexistent").path)


class PythonChoiceTest(unittest.TestCase):
    """enable records a python3 only the administrator can change, so no session, which writes this account's folders
    without asking, can choose what every later run executes (handed over by the master, 2026-12-08)."""

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._root = Path(os.path.realpath(self._directory.name))

    def _add_python(self, folder: str, exit_code: int, executable: str = "", folders: tuple[str, ...] = ()) -> Path:
        """A stand-in python3 that answers the probe as a Python 3.12 would, after leaving a mark that it ran."""
        python = self._root / folder / "python3"
        answer = {"version": [3, 12], "executable": executable or str(python), "folders": list(folders)}
        mark = self._root / f"{folder}.ran"

        python.parent.mkdir()
        python.write_text(
            f"#!/bin/sh\n: > {shlex.quote(str(mark))}\necho {shlex.quote(json.dumps(answer))}\nexit {exit_code}\n",
            encoding="utf-8",
        )
        python.chmod(0o755)
        return python

    def test_a_python3_this_account_can_change_is_left_out_unrun_for_the_next(self) -> None:
        mine = self._add_python("mine", 0)
        held = self._add_python("held", 0)
        search_path = os.pathsep.join((str(mine.parent), str(held.parent)))

        with mock.patch.object(launch_agents, "_is_held_by_administrator", lambda path: Path(path) == held):
            choice = launch_agents.find_held_python(search_path)
        self.assertEqual(choice.path, str(held))
        self.assertEqual(
            choice.left_out, (f"{mine}: this account can change it, a link it follows, or a folder on the way",)
        )
        self.assertFalse((self._root / "mine.ran").exists())
        self.assertTrue((self._root / "held.ran").exists())

    def test_a_python3_in_this_accounts_folder_is_never_run(self) -> None:
        mine = self._add_python("mine", 0)

        self.assertIsNone(launch_agents.find_held_python(str(mine.parent)).path)
        self.assertFalse((self._root / "mine.ran").exists())

    def test_a_python3_that_does_not_run_a_supported_python_is_left_out(self) -> None:
        old = self._add_python("old", 1)
        held = self._add_python("held", 0)
        search_path = os.pathsep.join((str(old.parent), str(held.parent)))

        with mock.patch.object(launch_agents, "_is_held_by_administrator", lambda path: True):
            choice = launch_agents.find_held_python(search_path)
        self.assertEqual(
            choice, launch_agents.PythonChoice(str(held), (f"{old}: it does not run Python 3.9 or later",))
        )

    def test_a_shim_records_the_interpreter_it_starts(self) -> None:
        real = self._root / "developer" / "python3"
        shim = self._add_python("shim", 0, executable=str(real))

        with mock.patch.object(launch_agents, "_is_held_by_administrator", lambda path: True):
            choice = launch_agents.find_held_python(str(shim.parent))
        self.assertEqual(choice, launch_agents.PythonChoice(str(real), ()))

    def test_a_shim_whose_interpreter_or_code_folder_this_account_can_change_is_left_out(self) -> None:
        site = self._root / "site-packages"
        real = self._root / "developer" / "python3"
        cases = {"interpreter": (str(real), ()), "code folder": ("", (str(site),))}

        for name, (executable, folders) in cases.items():
            with self.subTest(name):
                shim = self._add_python(f"shim-{name.replace(' ', '-')}", 0, executable=executable, folders=folders)

                with mock.patch.object(
                    launch_agents, "_is_held_by_administrator", lambda path: Path(path) not in (real, site)
                ):
                    choice = launch_agents.find_held_python(str(shim.parent))
                self.assertIsNone(choice.path)
                self.assertIn("this account can change that or a folder it loads code from", choice.left_out[0])

    def test_no_choice_when_none_is_held_and_relative_folders_are_not_searched(self) -> None:
        mine = self._add_python("mine", 0)

        with mock.patch.object(launch_agents, "_is_held_by_administrator", lambda path: path != mine):
            choice = launch_agents.find_held_python(os.pathsep.join((str(mine.parent), "", ".", "mine")))
        self.assertIsNone(choice.path)
        self.assertEqual(len(choice.left_out), 1)

    def test_the_walk_counts_every_link_of_a_chain_and_the_folders_it_passes(self) -> None:
        first = self._root / "first"
        middle = self._root / "middle"

        first.mkdir()
        middle.mkdir()
        (first / "python3").symlink_to("../middle/python3")
        (middle / "python3").symlink_to("/bin/sh")
        traversed = launch_agents._list_traversed_paths(first / "python3")

        self.assertIn(first / "python3", traversed)
        self.assertIn(middle, traversed)
        self.assertIn(middle / "python3", traversed)
        self.assertEqual(traversed[0], Path("/"))
        self.assertEqual(os.path.realpath(traversed[-1]), os.path.realpath("/bin/sh"))

    def test_the_walk_stops_where_a_path_does_not_exist_and_a_loop_is_not_held(self) -> None:
        loop = self._root / "loop"

        loop.symlink_to(loop)
        last = launch_agents._list_traversed_paths(self._root / "missing" / "python3")[-1]

        self.assertEqual(os.path.realpath(last), os.path.realpath(self._root))
        self.assertFalse(launch_agents._is_held_by_administrator(loop))
        self.assertFalse(launch_agents._is_held_by_administrator(Path("relative/python3")))

    def test_only_an_administrator_entry_no_one_else_can_write_is_held(self) -> None:
        cases = {
            "root folder": (0o040755, 0, False, True),
            "root folder its group can write": (0o040775, 0, False, False),
            "root folder an access list lets this account write": (0o040755, 0, True, False),
            "folder of another owner": (0o040755, 1000, False, False),
            "root link": (0o120777, 0, True, True),
            "link of another owner": (0o120777, 1000, False, False),
        }

        for name, (mode, owner, writable, held) in cases.items():
            status = os.stat_result((mode, 0, 0, 1, owner, 0, 0, 0, 0, 0))

            with self.subTest(name), mock.patch.object(launch_agents.os, "access", return_value=writable):
                self.assertEqual(launch_agents._is_administrator_only(Path("/x"), status), held)

    def test_the_probe_runs_isolated_without_site_and_reads_this_python(self) -> None:
        completed = subprocess.CompletedProcess(
            [], 0, '{"version": [3, 12], "executable": "/x", "folders": ["/y"]}', ""
        )

        with mock.patch.object(launch_agents.subprocess, "run", return_value=completed) as run:
            details = launch_agents._read_python_details(Path("/usr/bin/python3"))
        self.assertEqual(details, launch_agents._PythonDetails((3, 12), "/x", ("/y",)))
        self.assertEqual(run.call_args.args[0], ["/usr/bin/python3", "-I", "-S", "-c", launch_agents._PYTHON_PROBE])
        self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/bin:/bin"})
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_the_running_python_reports_its_version_and_folders(self) -> None:
        real = launch_agents._read_python_details(Path(sys.executable))

        self.assertIsNotNone(real)
        self.assertGreaterEqual(real.version, (3, 9))
        self.assertIn(sys.base_prefix, real.folders)

    def test_a_run_whose_python_differs_from_the_record_is_not_held(self) -> None:
        details = launch_agents._PythonDetails((3, 12), sys.executable, ())
        state = launch_agents.read_recorded_python_state
        held, changed, unread = (
            launch_agents.PythonState.HELD,
            launch_agents.PythonState.CHANGED,
            launch_agents.PythonState.UNREAD,
        )

        with mock.patch.object(launch_agents, "_read_python_details", return_value=details):
            with mock.patch.object(launch_agents, "_is_held_by_administrator", return_value=True):
                self.assertIs(state(sys.executable), held)
                self.assertIs(state("/usr/bin/other-python3"), changed)
            with mock.patch.object(launch_agents, "_is_held_by_administrator", return_value=False):
                self.assertIs(state(sys.executable), changed)
        with mock.patch.object(launch_agents, "_read_python_details", return_value=None):
            self.assertIs(state(sys.executable), unread)

    def test_a_file_in_this_accounts_folder_or_a_link_kept_there_is_not_held(self) -> None:
        mine = self._add_python("mine", 0)
        link = self._root / "link"

        link.symlink_to("/bin/sh")
        self.assertFalse(launch_agents._is_held_by_administrator(mine))
        self.assertFalse(launch_agents._is_held_by_administrator(link))
        self.assertFalse(launch_agents._is_held_by_administrator(self._root / "missing"))

    @unittest.skipUnless(
        os.getuid() != 0 and os.stat("/bin/sh").st_uid == 0 and os.stat("/bin").st_uid == 0,
        "needs a system /bin/sh and an account other than the administrator's",
    )
    def test_a_system_program_and_the_links_to_it_are_held(self) -> None:
        held = [Path("/bin/sh"), *(path for path in (Path("/usr/bin/python3"),) if path.is_symlink())]

        for path in held:
            with self.subTest(path=path):
                self.assertTrue(launch_agents._is_held_by_administrator(path))


if __name__ == "__main__":
    unittest.main()
