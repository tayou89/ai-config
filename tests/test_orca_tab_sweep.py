"""Tests for scripts/orca-tab-sweep.py: reading Orca's lists, joining panes, and sorting them by what they need."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
SWEEP_SCRIPT = SCRIPTS_DIRECTORY / "orca-tab-sweep.py"
SWEEP_MODULE_NAME = "orca_tab_sweep"
NOW_MILLISECONDS = 10_000_000.0
MINUTE = 60_000
LAPTOP = "laptop-linux"
# The tail of a Claude Code permission dialog as Orca's screen read returned it on 2026-12-08.
CLAUDE_DIALOG_TAIL = [
    "  2. Yes, and don't ask again for this command",
    "  3. No, and tell Claude what to do differently (esc)",
]


def load_sweep() -> ModuleType:
    """Load the tool by path, since its file name is not importable; dataclasses need it in sys.modules first."""
    specification = importlib.util.spec_from_file_location(SWEEP_MODULE_NAME, SWEEP_SCRIPT)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)
        sys.modules[SWEEP_MODULE_NAME] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"Cannot load {SWEEP_SCRIPT}")


sweep_tool = load_sweep()
LOCAL = sweep_tool.LOCAL_ENVIRONMENT


def make_terminal(name: str, preview: str = "", agent_identity: str | None = "claude") -> dict[str, Any]:
    return {
        "handle": f"term_{name}",
        "title": name,
        "tabId": f"tab-{name}",
        "leafId": f"leaf-{name}",
        "worktreeId": f"repo::/w/{name}",
        "worktreePath": f"/w/{name}",
        "preview": preview,
        "lastOutputAt": NOW_MILLISECONDS - 5 * MINUTE,
        "agentIdentity": agent_identity,
    }


def make_agent(name: str, state: str, minutes_ago: int, message: str = "") -> dict[str, Any]:
    return {
        "paneKey": f"tab-{name}:leaf-{name}",
        "title": name,
        "state": state,
        "updatedAt": NOW_MILLISECONDS - minutes_ago * MINUTE,
        "lastAssistantMessage": message,
    }


def make_worktree(name: str, agents: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "worktreeId": f"repo::/w/{name}",
        "displayName": name,
        "repo": "repo",
        "path": f"/w/{name}",
        "isArchived": False,
        "agents": agents or [],
    }


def answer(result: dict[str, Any], returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, json.dumps({"ok": True, "result": result}), "")


class FakeOrca:
    """Answers each orca command from per-environment lists, recording the environments asked."""

    def __init__(
        self,
        lists: dict[str, dict[str, subprocess.CompletedProcess[str]]],
        screens: dict[str, list[str]] | None = None,
    ) -> None:
        self.lists = lists
        self.screens = screens or {}
        self.environments: set[str] = set()

    def __call__(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        environment = command[command.index("--environment") + 1] if "--environment" in command else LOCAL

        self.environments.add(environment)
        if command[1:3] == ["terminal", "read"]:
            handle = command[command.index("--terminal") + 1]
            return answer({"terminal": {"tail": self.screens.get(handle, [])}})
        else:
            key = {"agent": "agents", "terminal": "terminals", "worktree": "worktrees"}[command[1]]
            return self.lists[environment][key]


def make_lists(
    agents: list[dict[str, Any]] | None = None,
    terminals: list[dict[str, Any]] | None = None,
    worktrees: list[dict[str, Any]] | None = None,
) -> dict[str, subprocess.CompletedProcess[str]]:
    return {
        "agents": answer({"agents": agents or []}),
        "terminals": answer({"terminals": terminals or [], "truncated": False}),
        "worktrees": answer({"worktrees": worktrees or [], "hostScope": {"omittedHostIds": []}}),
    }


@contextlib.contextmanager
def run_with(fake: FakeOrca) -> Iterator[None]:
    with mock.patch.object(sweep_tool.subprocess, "run", side_effect=fake), mock.patch.object(
        sweep_tool.time, "time", return_value=NOW_MILLISECONDS / 1000
    ):
        yield


def sweep(fake: FakeOrca, *arguments: str) -> tuple[int, dict[str, Any]]:
    output = io.StringIO()

    with run_with(fake), contextlib.redirect_stdout(output):
        code = sweep_tool.main(["--json", *arguments])
    return code, json.loads(output.getvalue())


def titles(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(str(row.get("title") or row.get("name")) for row in rows)


class SweepTest(unittest.TestCase):
    def test_every_pane_lands_in_one_list_or_is_known_fine(self) -> None:
        names = ["blocked", "dialog", "asked", "asked-words", "asked-first", "idle", "recent", "working"]
        names += ["stale-dialog", "stale", "bare", "unreported"]
        terminals = [make_terminal(name) for name in names if name not in ("dialog", "bare")]
        terminals += [
            make_terminal("dialog", preview="Do you want to proceed? \u276f 1. Yes"),
            make_terminal("bare", agent_identity=None),
        ]
        chat = {**make_agent("chat", "waiting", 2), "paneKey": "chat-pane"}
        agents = [
            make_agent("blocked", "blocked", 1),
            make_agent("dialog", "working", 1),
            make_agent("asked", "done", 5, "끝났습니다.\n이대로 합칠까요?"),
            make_agent("asked-words", "done", 5, "사업자 이름은 계속 답을 기다리고 있습니다.\n그때까지 쉽니다."),
            make_agent("asked-first", "done", 45, "합칠까요?\n근거: 시험 통과\n위험: 없음\n되돌리기: 되돌림\n끝."),
            make_agent("idle", "done", 45, "끝났습니다."),
            make_agent("recent", "done", 3, "끝났습니다."),
            make_agent("working", "working", 2),
            make_agent("stale-dialog", "working", 300),
            make_agent("stale", "working", 300),
        ]
        lists = make_lists(agents, terminals, [make_worktree("asleep", [chat]), *map(make_worktree, names)])
        fake = FakeOrca({LOCAL: lists}, {"term_stale-dialog": CLAUDE_DIALOG_TAIL})

        code, result = sweep(fake)

        self.assertEqual(code, 0)
        self.assertEqual(
            titles(result["needs_person"]),
            ["asked", "asked-first", "asked-words", "blocked", "chat", "dialog", "stale-dialog"],
        )
        self.assertEqual(titles(result["unknown"]), ["stale", "unreported"])
        self.assertEqual(titles(result["idle"]), ["idle"])
        self.assertEqual(titles(result["without_agent"]), ["bare"])
        self.assertEqual(titles(result["without_terminal"]), ["asleep"])

    def test_a_saved_environment_is_read_besides_this_computer(self) -> None:
        fake = FakeOrca({LOCAL: make_lists(), LAPTOP: make_lists()})

        code, _ = sweep(fake, "--environment", LAPTOP)

        self.assertEqual(code, 0)
        self.assertEqual(fake.environments, {LOCAL, LAPTOP})

    def test_a_list_cut_short_or_a_host_left_out_is_a_partial_read(self) -> None:
        lists = make_lists()
        lists["terminals"] = answer({"terminals": [make_terminal("bare", agent_identity=None)], "truncated": True})
        lists["worktrees"] = answer({"worktrees": [], "hostScope": {"omittedHostIds": ["mac"]}})

        code, result = sweep(FakeOrca({LOCAL: lists}))

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertEqual(len(result["unread"]), 2)
        self.assertEqual(titles(result["without_agent"]), ["bare"])

    def test_a_failed_command_names_orca_s_reason_and_keeps_the_other_lists(self) -> None:
        lists = make_lists(agents=[make_agent("blocked", "blocked", 1)], terminals=[make_terminal("blocked")])
        failure = json.dumps({"ok": False, "error": {"message": "environment not found"}})
        lists["worktrees"] = subprocess.CompletedProcess([], 1, failure, "")

        code, result = sweep(FakeOrca({LOCAL: lists}))

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertIn("environment not found", result["unread"][0])
        self.assertEqual(titles(result["needs_person"]), ["blocked"])

    def test_a_row_without_a_pane_is_named_and_skipped_alone(self) -> None:
        lists = make_lists([{"state": "waiting"}, make_agent("blocked", "blocked", 1)], [make_terminal("blocked")])

        code, result = sweep(FakeOrca({LOCAL: lists}))

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertEqual(len(result["unread"]), 1)
        self.assertEqual(titles(result["needs_person"]), ["blocked"])

    def test_a_command_that_does_not_start_is_a_partial_read(self) -> None:
        output = io.StringIO()

        with mock.patch.object(sweep_tool.subprocess, "run", side_effect=OSError("orca not found")):
            with contextlib.redirect_stdout(output):
                code = sweep_tool.main(["--json"])

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertEqual(len(json.loads(output.getvalue())["unread"]), 3)


if __name__ == "__main__":
    unittest.main()
