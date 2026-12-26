"""Tests for scripts/orca-tab-sweep.py: reading Orca's lists, joining panes, and sorting them by what they need."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))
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


def iso_time(minutes_ago: float) -> str:
    moment = datetime.fromtimestamp((NOW_MILLISECONDS - minutes_ago * MINUTE) / 1000, tz=timezone.utc)

    return moment.isoformat().replace("+00:00", "Z")


def make_error_entry(minutes_ago: float, kind: str = "server_error") -> dict[str, Any]:
    text = "API Error: Connection lost mid-response. The response above may be incomplete."

    return {
        "type": "assistant",
        "isApiErrorMessage": True,
        "error": kind,
        "timestamp": iso_time(minutes_ago),
        "message": {"model": "<synthetic>", "content": [{"type": "text", "text": text}]},
    }


def make_turn_entry(kind: str, minutes_ago: float) -> dict[str, Any]:
    return {"type": kind, "timestamp": iso_time(minutes_ago), "message": {"content": [{"type": "text", "text": "hi"}]}}


class ClaudeWorld:
    """This computer's Claude processes, session files, conversation records, Orca server log, and the sweep's own
    record folder, all under a temporary folder; the real ones are never read or written."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions = root / "sessions"
        self.projects = root / "projects" / "-w"
        self.state = root / "state"
        self.daemon_log = root / "daemon.log"
        self.panes: dict[int, str] = {}
        self.starts: dict[int, str] = {}
        self.process_error: Exception | None = None
        self.sessions.mkdir()
        self.projects.mkdir(parents=True)

    def add(self, process_id: int, name: str, session_id: str, entries: list[dict[str, Any]] | None = None) -> None:
        """A Claude process in the pane of make_terminal(name), running conversation session_id."""
        start = f"Thu Dec 24 01:00:{process_id % 60:02d} 2026"
        record = {"sessionId": session_id, "kind": "interactive", "procStart": start, "startedAt": process_id}

        self.panes[process_id] = f"tab-{name}:leaf-{name}"
        self.starts[process_id] = start
        (self.sessions / f"{process_id}.json").write_text(json.dumps(record), encoding=sweep_tool.ENCODING)
        if entries is not None:
            self.write_record(session_id, entries)

    def remove(self, process_id: int) -> None:
        del self.panes[process_id]

    def write_record(self, session_id: str, entries: list[dict[str, Any]]) -> None:
        text = "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries)

        (self.projects / f"{session_id}.jsonl").write_text(text, encoding=sweep_tool.ENCODING)

    def read_panes(self, _: str) -> dict[int, str]:
        if self.process_error is not None:
            raise self.process_error
        else:
            return dict(self.panes)

    def read_observations(self) -> list[dict[str, Any]]:
        path = self.state / sweep_tool._OBSERVATIONS_FILE

        return (
            [json.loads(line) for line in path.read_text(encoding=sweep_tool.ENCODING).splitlines()]
            if path.exists()
            else []
        )


@contextlib.contextmanager
def claude_world() -> Iterator[ClaudeWorld]:
    with tempfile.TemporaryDirectory() as folder:
        yield ClaudeWorld(Path(folder))


@contextlib.contextmanager
def run_with(fake: FakeOrca, world: ClaudeWorld | None = None, now: float = NOW_MILLISECONDS) -> Iterator[None]:
    with contextlib.ExitStack() as stack:
        place = world or stack.enter_context(claude_world())
        patches = {
            "_SESSIONS_DIRECTORY": place.sessions,
            "_PROJECTS_DIRECTORY": place.projects.parent,
            "_STATE_DIRECTORY": place.state,
            "_DAEMON_LOG": place.daemon_log,
        }

        for name, value in patches.items():
            stack.enter_context(mock.patch.object(sweep_tool, name, value))
        stack.enter_context(mock.patch.object(sweep_tool, "read_process_variable", side_effect=place.read_panes))
        stack.enter_context(
            mock.patch.object(sweep_tool, "_read_process_starts", side_effect=lambda ids: dict(place.starts))
        )
        stack.enter_context(mock.patch.object(sweep_tool.subprocess, "run", side_effect=fake))
        stack.enter_context(mock.patch.object(sweep_tool.time, "time", return_value=now / 1000))
        yield


def sweep(
    fake: FakeOrca,
    *arguments: str,
    world: ClaudeWorld | None = None,
    now: float = NOW_MILLISECONDS,
) -> tuple[int, dict[str, Any]]:
    output = io.StringIO()

    with run_with(fake, world, now), contextlib.redirect_stdout(output):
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

        failing = mock.patch.object(sweep_tool.subprocess, "run", side_effect=OSError("orca not found"))

        with claude_world() as world, run_with(FakeOrca({}), world), failing, contextlib.redirect_stdout(output):
            code = sweep_tool.main(["--json"])
            recorded = world.state.exists()

        self.assertFalse(recorded)

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertEqual(len(json.loads(output.getvalue())["unread"]), 3)


FIRST = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"


def make_tab_lists(names: list[str], states: dict[str, tuple[str, int]] | None = None, pty: str = "") -> dict[str, Any]:
    """Orca lists with one Claude terminal per name; states gives an agent's state and minutes since it changed."""
    chosen = states or {}
    terminals = [{**make_terminal(name), "ptyId": f"{pty}{name}@@pty"} for name in names]
    agents = [make_agent(name, *chosen.get(name, ("done", 45)), "끝났습니다.") for name in names]

    return make_lists(agents, terminals)


class ErrorStopTest(unittest.TestCase):
    def sweep_one(self, entries: list[dict[str, Any]] | None, state: tuple[str, int] = ("done", 45)) -> dict[str, Any]:
        with claude_world() as world:
            world.add(101, "one", FIRST, entries)
            code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one"], {"one": state})}), world=world)

        self.assertEqual(code, 0, result["unread"])
        return result

    def test_a_turn_an_api_error_ended_is_listed_first_and_only_there(self) -> None:
        result = self.sweep_one([make_turn_entry("user", 60), make_error_entry(50)])

        self.assertEqual(titles(result["stopped_by_error"]), ["one"])
        self.assertEqual(result["stopped_by_error"][0]["minutes_since_change"], 50)
        self.assertIn("server_error: API Error: Connection lost", result["stopped_by_error"][0]["detail"])
        self.assertEqual(result["idle"], [])

    def test_claude_code_s_usage_limit_line_is_an_error_stop(self) -> None:
        limit = {
            "type": "system",
            "subtype": "informational",
            "content": "Usage limit reached",
            "timestamp": iso_time(5),
        }

        result = self.sweep_one([make_turn_entry("assistant", 6), limit])

        self.assertEqual(result["stopped_by_error"][0]["detail"], "rate_limit: Usage limit reached")

    def test_a_person_s_line_after_the_error_or_side_lines_decide_as_written(self) -> None:
        side = {**make_turn_entry("user", 1), "isSidechain": True}
        answered = self.sweep_one([make_error_entry(50), make_turn_entry("user", 40)])
        hidden = self.sweep_one([make_error_entry(50), side, {"type": "file-history-snapshot"}])

        self.assertEqual((answered["stopped_by_error"], titles(answered["idle"])), ([], ["one"]))
        self.assertEqual(titles(hidden["stopped_by_error"]), ["one"])

    def test_a_working_agent_that_changed_after_the_error_has_started_a_new_turn(self) -> None:
        result = self.sweep_one([make_error_entry(50)], state=("working", 1))

        self.assertEqual(result["stopped_by_error"], [])

    def test_a_new_conversation_or_a_left_session_file_is_passed_over(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", SECOND, [make_error_entry(5)])
            world.starts[102] = "Mon Dec 1 00:00:00 2026"
            code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)

        self.assertEqual((code, result["stopped_by_error"]), (0, []))

    def test_an_error_line_before_a_line_longer_than_the_tail_is_still_read(self) -> None:
        long_side = {**make_turn_entry("user", 1), "isSidechain": True, "text": "x" * (sweep_tool._TAIL_BYTES + 10)}

        result = self.sweep_one([make_error_entry(50), long_side])

        self.assertEqual(titles(result["stopped_by_error"]), ["one"])

    def test_an_error_that_reads_as_later_than_now_shows_no_minutes(self) -> None:
        result = self.sweep_one([make_error_entry(-30)])

        self.assertIsNone(result["stopped_by_error"][0]["minutes_since_change"])

    def test_the_printed_sweep_shows_stopped_tabs_and_observations_first(self) -> None:
        output = io.StringIO()

        with claude_world() as world:
            world.add(101, "one", FIRST, [make_error_entry(50)])
            world.add(102, "two", FIRST)
            with run_with(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world), contextlib.redirect_stdout(output):
                sweep_tool.main([])
        headings = [line for line in output.getvalue().split("\n") if line and not line.startswith(" ")]

        self.assertTrue(headings[0].startswith("Turn ended by an error"), headings)
        self.assertTrue(headings[1].startswith("Reopened or doubled"), headings)
        self.assertIn("] doubled · one, two · ", output.getvalue())

    def test_a_command_claude_code_answers_itself_after_the_error_keeps_the_tab_listed(self) -> None:
        usage = {
            **make_turn_entry("user", 40),
            "message": {"role": "user", "content": "<command-name>/usage</command-name>"},
        }

        result = self.sweep_one([make_error_entry(50), usage])

        self.assertEqual(titles(result["stopped_by_error"]), ["one"])

    def test_a_line_separator_inside_a_message_does_not_split_its_line(self) -> None:
        error = make_error_entry(50)

        error["message"]["content"][0]["text"] += "\u2028next"

        result = self.sweep_one([error])

        self.assertEqual(titles(result["stopped_by_error"]), ["one"])

    def test_the_conversation_started_last_in_a_pane_decides(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST, [make_error_entry(50)])
            world.add(102, "one", SECOND, [make_turn_entry("assistant", 40)])
            _, inner_working = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)

            world.write_record(SECOND, [make_error_entry(30)])
            _, inner_stopped = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)

        self.assertEqual((inner_working["stopped_by_error"], titles(inner_stopped["stopped_by_error"])), ([], ["one"]))

    def test_a_session_file_that_cannot_be_read_is_a_partial_read(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            (world.sessions / "101.json").write_text("{broken", encoding=sweep_tool.ENCODING)
            code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            recorded = world.state.exists()

        self.assertEqual((code, recorded), (sweep_tool.EXIT_PARTIAL, False))
        self.assertIn("101.json", result["unread"][0])

    def test_a_process_list_that_cannot_be_read_is_a_partial_read_and_records_nothing(self) -> None:
        with claude_world() as world:
            world.process_error = sweep_tool.CommandError("ps failed")
            code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            recorded = world.state.exists()

        self.assertEqual(code, sweep_tool.EXIT_PARTIAL)
        self.assertIn("ps failed", result["unread"][0])
        self.assertFalse(recorded)


class ProcessStartTest(unittest.TestCase):
    def test_starts_are_read_in_utc_and_an_ended_process_is_left_out(self) -> None:
        listing = subprocess.CompletedProcess([], 1, " 101 Thu Dec 24  1:00:41 2026\n", "")

        with mock.patch.object(sweep_tool.subprocess, "run", return_value=listing) as run:
            starts = sweep_tool._read_process_starts([101, 102])

        self.assertEqual(starts, {101: "Thu Dec 24 1:00:41 2026"})
        self.assertEqual(run.call_args.kwargs["env"]["TZ"], "UTC")

    def test_a_listing_that_cannot_run_is_a_command_error(self) -> None:
        failing = mock.patch.object(sweep_tool.subprocess, "run", side_effect=OSError("no ps"))

        with failing, self.assertRaises(sweep_tool.CommandError):
            sweep_tool._read_process_starts([101])

    def test_a_listing_that_fails_with_no_rows_is_a_command_error(self) -> None:
        listing = subprocess.CompletedProcess([], 1, "", "ps: illegal option")

        with (
            mock.patch.object(sweep_tool.subprocess, "run", return_value=listing),
            self.assertRaises(sweep_tool.CommandError),
        ):
            sweep_tool._read_process_starts([101])


class ObservationTest(unittest.TestCase):
    def test_a_conversation_back_after_its_tab_closed_is_noted_with_the_server_s_lines(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"], pty="old-")}), world=world)
            world.remove(101)
            sweep(FakeOrca({LOCAL: make_tab_lists([])}), world=world, now=NOW_MILLISECONDS + MINUTE)
            world.add(103, "one", FIRST)
            lines = [
                {"ts": iso_time(-1.75), "event": "spawn-admission", "declaredIntent": "user-resume"},
                {"ts": iso_time(-1.8), "event": "session-created", "sessionId": "new-one@@pty"},
                {"ts": iso_time(-0.5), "event": "session-exited", "sessionId": "old-one@@pty"},
                {"ts": iso_time(300), "event": "spawn-admission", "declaredIntent": "automatic"},
            ]
            world.daemon_log.write_text(
                "".join(json.dumps(line) + "\n" for line in lines), encoding=sweep_tool.ENCODING
            )
            code, result = sweep(
                FakeOrca({LOCAL: make_tab_lists(["one"], pty="new-")}), world=world, now=NOW_MILLISECONDS + 2 * MINUTE
            )
            observations = world.read_observations()

        self.assertEqual(code, 0)
        self.assertEqual([entry["kind"] for entry in observations], ["reopened"])
        self.assertIsNotNone(observations[0]["missing_since"])
        self.assertEqual(
            [line["event"] for line in observations[0]["orca_server_log"]],
            ["session-exited", "spawn-admission", "session-created"],
        )
        self.assertEqual(observations[0]["orca_server_log"][1]["declaredIntent"], "user-resume")
        self.assertEqual([entry["kind"] for entry in result["reopened_or_doubled"]], ["reopened"])

    def test_a_move_to_a_new_terminal_between_sweeps_is_noted_but_a_resume_in_the_same_terminal_is_not(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", SECOND)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"], pty="old-")}), world=world)
            world.remove(102)
            world.add(104, "two", SECOND)
            moved = make_tab_lists(["one", "two"], pty="old-")
            moved["terminals"] = answer(
                {
                    "terminals": [
                        {**make_terminal("one"), "ptyId": "old-one@@pty"},
                        {**make_terminal("two"), "ptyId": "new-two@@pty"},
                    ]
                }
            )
            code, _ = sweep(FakeOrca({LOCAL: moved}), world=world)
            observations = world.read_observations()

        self.assertEqual(code, 0)
        self.assertEqual([(entry["kind"], entry["conversation"]) for entry in observations], [("reopened", SECOND)])
        self.assertEqual(
            observations[0]["orca_server_log"], [{"problem": observations[0]["orca_server_log"][0]["problem"]}]
        )

    def test_a_conversation_in_two_tabs_is_noted_once_and_shown_each_sweep(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", FIRST)
            results = [sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)[1] for _ in range(3)]
            observations = world.read_observations()

        self.assertEqual([entry["kind"] for entry in observations], ["doubled"])
        self.assertEqual([entry["kind"] for entry in results[2]["reopened_or_doubled"]], ["doubled"])

    def test_a_third_tab_for_a_doubled_conversation_is_a_new_observation(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)
            world.add(103, "three", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two", "three"])}), world=world)
            observations = world.read_observations()

        self.assertEqual([len(entry["instances"]) for entry in observations], [2, 3])

    def test_a_doubled_conversation_past_a_day_is_still_shown_as_doubled_now(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)
            later = NOW_MILLISECONDS + sweep_tool._SHOWN_OBSERVATIONS_MILLISECONDS + MINUTE
            _, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world, now=later)

        self.assertEqual([entry["kind"] for entry in result["reopened_or_doubled"]], ["doubled now"])

    def test_a_resume_in_the_terminal_it_ran_in_is_not_a_reopening(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            world.remove(101)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            world.add(105, "one", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            observations = world.read_observations()

        self.assertEqual(observations, [])

    def test_a_record_entry_without_a_terminal_is_not_taken_for_a_reopening(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.state.mkdir()
            old = {"pane": "tab-one:leaf-one", "handle": "term_one", "pty": "one@@pty", "title": "one", "workspace": ""}
            record = {"instances": [old], "last_seen": NOW_MILLISECONDS, "missing_since": None, "doubled": []}

            (world.state / sweep_tool._CONVERSATIONS_FILE).write_text(
                json.dumps({"conversations": {FIRST: record}}), encoding=sweep_tool.ENCODING
            )
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            observations = world.read_observations()

        self.assertEqual(observations, [])

    def test_a_pane_orca_did_not_list_leaves_its_record_as_it_was(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one"], pty="old-")}), world=world)
            before = (world.state / sweep_tool._CONVERSATIONS_FILE).read_text(encoding=sweep_tool.ENCODING)

            sweep(FakeOrca({LOCAL: make_tab_lists([])}), world=world, now=NOW_MILLISECONDS + MINUTE)
            after = (world.state / sweep_tool._CONVERSATIONS_FILE).read_text(encoding=sweep_tool.ENCODING)

            sweep(FakeOrca({LOCAL: make_tab_lists(["one"], pty="old-")}), world=world)
            observations = world.read_observations()

        self.assertEqual((json.loads(after), observations), (json.loads(before), []))

    def test_a_partial_orca_list_leaves_the_record_as_it_was(self) -> None:
        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", SECOND)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)
            before = (world.state / sweep_tool._CONVERSATIONS_FILE).read_text(encoding=sweep_tool.ENCODING)
            lists = make_tab_lists(["one"])
            lists["terminals"] = answer(
                {"terminals": [{**make_terminal("one"), "ptyId": "one@@pty"}], "truncated": True}
            )
            code, _ = sweep(FakeOrca({LOCAL: lists}), world=world)
            after = (world.state / sweep_tool._CONVERSATIONS_FILE).read_text(encoding=sweep_tool.ENCODING)

        self.assertEqual((code, after), (sweep_tool.EXIT_PARTIAL, before))

    def test_a_damaged_record_is_left_as_it_is_and_named(self) -> None:
        damaged = ["{not json", json.dumps({"conversations": []}), json.dumps({"conversations": {FIRST: "bad"}})]

        for text in damaged:
            with self.subTest(text=text), claude_world() as world:
                world.add(101, "one", FIRST)
                world.state.mkdir()
                records = world.state / sweep_tool._CONVERSATIONS_FILE

                records.write_text(text, encoding=sweep_tool.ENCODING)
                code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
                kept = records.read_text(encoding=sweep_tool.ENCODING)

                self.assertEqual((code, kept), (sweep_tool.EXIT_PARTIAL, text))
                self.assertIn("left as it is", result["unread"][0])

    def test_a_record_another_sweep_holds_is_named_and_skipped(self) -> None:
        short_wait = mock.patch.object(sweep_tool, "_LOCK_WAIT_SECONDS", 0.3)

        with claude_world() as world, short_wait:
            world.add(101, "one", FIRST)
            world.state.mkdir()
            with sweep_tool.hold_file_lock(world.state / sweep_tool._LOCK_FILE, 1, 0.1):
                code, result = sweep(FakeOrca({LOCAL: make_tab_lists(["one"])}), world=world)
            recorded = (world.state / sweep_tool._CONVERSATIONS_FILE).exists()

        self.assertEqual((code, recorded), (sweep_tool.EXIT_PARTIAL, False))
        self.assertIn("another tab sweep", result["unread"][0])

    def test_files_are_private_and_old_conversations_leave_the_record(self) -> None:
        later = NOW_MILLISECONDS + sweep_tool._KEEP_MILLISECONDS + MINUTE

        with claude_world() as world:
            world.add(101, "one", FIRST)
            world.add(102, "two", FIRST)
            sweep(FakeOrca({LOCAL: make_tab_lists(["one", "two"])}), world=world)
            world.remove(101)
            world.remove(102)
            sweep(FakeOrca({LOCAL: make_tab_lists([])}), world=world, now=later)
            records = json.loads((world.state / sweep_tool._CONVERSATIONS_FILE).read_text(encoding=sweep_tool.ENCODING))
            files = [sweep_tool._CONVERSATIONS_FILE, sweep_tool._OBSERVATIONS_FILE, sweep_tool._LOCK_FILE]
            modes = [
                world.state.stat().st_mode & 0o777,
                *((world.state / name).stat().st_mode & 0o777 for name in files),
            ]

        self.assertEqual(records, {"conversations": {}})
        self.assertEqual(modes, [0o700, 0o600, 0o600, 0o600])


if __name__ == "__main__":
    unittest.main()
