"""Tests for launch_agents.py: the agent file launchd reads, and loading, replacing, and removing it."""

from __future__ import annotations

import json
import os
import plistlib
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
            self.assertIsNone(launch_agents.find_held_python((python,)))

    def test_a_missing_python_is_refused(self) -> None:
        self.assertIsNone(launch_agents.find_held_python((Path("/nonexistent/python3"),)))


if __name__ == "__main__":
    unittest.main()
