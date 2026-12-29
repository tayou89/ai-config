"""Reproductions of a clock step back between records that separate processes write.

The laptop's clock stepped back (the kernel's "Time jumped backwards",
2026-12-06), and a commit then left handed-over lines out, took another
session's edit as its own, read a record begun late as complete, and read a gap
from before a takeover as the owner's. Each step test runs its earlier steps
here with the clock STEP_SECONDS ahead and its later steps at the real time, so
the later steps come after a step back of that size. The record's numbers are
a second witness beside the times: where the two disagree the commit asks or
refuses instead of deciding by the clock, and records kept before the numbers
are judged by their times, as before.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from test_session_writes_adopt import (
    ADOPTIONS_FILE,
    HANDED_TEXT,
    LATER_LINE,
    OTHER_SESSION,
    PLUGIN_FILE,
    THIRD_SESSION,
    TakeoverFixture,
)
from test_shell_guard import (
    BASE_TEXT,
    BASH_TOOL,
    CREATE_TYPE,
    EDITED_TEXT,
    FOREIGN_LINES_EXIT,
    HEAD_COMMIT_MESSAGE,
    LOG_BASE,
    LOG_FILE,
    MINE_1,
    MINE_2,
    OWN_SESSION,
    PENDING_SUFFIX,
    POST_TOOL_USE,
    PRE_TOOL_USE,
    RECORD_DIRECTORY_NAME,
    RECORD_HOOK,
    TRANSCRIPT_PROJECT,
    USAGE_EXIT,
    WRITE_TOOL,
)
from workflow_world import load_script

folder_owner = load_script("folder_owner")
record_order = load_script("record_order")
session_writes = load_script("session_writes")
STEP_SECONDS = 30.0
TASK_FOLDER = "task"
OWNER_TITLE = "clock step"
EARLY_GAP = "a write before the session took the folder"
LATE_GAP = "a write after the session took the folder"
OLD_GAP = "a write while the session held an earlier claim"
FIRST_CALL = "call-1"
UNRECORDED_CALL = "t0"
SUBAGENT_FOLDER = "agent-1"
CALLS_FILE = "calls"
STARTED_FILE = "started"
STAGING_SUFFIX = ".making"
COUNTER_FILE = "order"
MOMENT_LOCK_FILE = "order.moment.lock"
START_ORDER_FIELD = "start_order"
END_ORDER_FIELD = "end_order"
STARTING_CALLS = 6
ORDER_FIELD = "order"
AFTER_FIELD = "after"
COMMIT_FIELD = "commit"
COMMITS_FILE = "commits.jsonl"
REFUSED_CALL = "call-refused"
LATER_NUMBER = 1_000_000
PAST_COMMIT_SECOND = 1.5
WRITE_SCRIPT = "python3 write.py"
CLAIM_FIELD = "claim"
TIME_FIELD = "time"
CLAIMED_AT_FIELD = "claimedAt"
FOREIGN_LINE = "a line another session's command wrote\n"
UNSEEN_CALL = "call-unseen"
MISSED_CALL = "call-missed"
KIND_FIELD = "kind"
UNKNOWN_KIND = "unknown"
DAY_SECONDS = 24 * 60 * 60
RECORD_LIFETIME_SECONDS = 14 * DAY_SECONDS
GENERATION = "0" * 32
COMMIT_AFTER_NUMBER = 6
UNORDERED_TAKEOVER_TEXT = "the record cannot tell whether the session you took this file over from wrote them"
EDITED_DURING_TEXT = "another session edited this file while you wrote it"
COMMAND_DURING_TEXT = "another session's command was running"
UNORDERED_OWN_TEXT = "cannot be sure of the order of your writes"
UNPLACED_EARLIER_TEXT = "the changes from before it may be yours"
PARALLEL_LINE = "a line my script's command wrote before my first write's snapshot\n"


@contextlib.contextmanager
def clock_ahead(fixture: TakeoverFixture) -> Iterator[None]:
    """The fixture's clock STEP_SECONDS ahead while the block runs here, so what runs after it on that clock, here or
    in the processes the fixture starts, comes after a step back."""
    with mock.patch("time.time", new=lambda: fixture.clock.read_time() + STEP_SECONDS):
        yield


def take_tool_use(fixture: TakeoverFixture) -> str:
    """The id of the fixture's next tool call, counted as its own helpers count them."""
    fixture.tool_uses += 1

    return f"call-{fixture.tool_uses}"


def create_file_ahead(fixture: TakeoverFixture, session: str, path: str, text: str) -> str:
    """Create a file as the Write tool does, its record hook run here with the clock ahead; returns the hook's errors."""
    tool_use = take_tool_use(fixture)
    write_input = {"file_path": str(fixture.repository / path)}
    response = {"type": CREATE_TYPE, "content": text, "structuredPatch": [], "originalFile": None}
    before = fixture.make_hook_payload(session, PRE_TOOL_USE, tool_use, write_input, tool=WRITE_TOOL)
    after = fixture.make_hook_payload(session, POST_TOOL_USE, tool_use, write_input, response, tool=WRITE_TOOL)

    with clock_ahead(fixture):
        errors = fixture.run_record_hook_in_process(before)
        (fixture.repository / path).write_text(text)
        errors += fixture.run_record_hook_in_process(after)
    return errors


def append_ahead(fixture: TakeoverFixture, session: str, path: str, text: str) -> str:
    """Append to a file as a recorded command does, its record hook run here with the clock ahead; returns the hook's
    errors."""
    tool_use = take_tool_use(fixture)
    command = {"command": f"{WRITE_SCRIPT} {path}"}
    before = fixture.make_hook_payload(session, PRE_TOOL_USE, tool_use, command)
    after = fixture.make_hook_payload(session, POST_TOOL_USE, tool_use, command, {})

    with clock_ahead(fixture):
        errors = fixture.run_record_hook_in_process(before)
        fixture.append(path, text)
        errors += fixture.run_record_hook_in_process(after)
    return errors


def start_command_ahead(fixture: TakeoverFixture, session: str) -> tuple[tuple[str, str, dict[str, Any]], str]:
    """Begin a command with its record hook run here with the clock ahead; returns it as the fixture's start_command
    does, with the hook's errors."""
    tool_use = take_tool_use(fixture)
    command = {"command": "python3 long-running.py"}

    with clock_ahead(fixture):
        errors = fixture.run_record_hook_in_process(fixture.make_hook_payload(session, PRE_TOOL_USE, tool_use, command))
    return (session, tool_use, command), errors


def write_first_call(fixture: TakeoverFixture, session: str, call_id: str, moment: float, folder: str = "") -> None:
    """A session transcript, or with folder one of its subagents', whose first call is a Bash call with this id that
    ended at this moment."""
    project = fixture.config_directory / "projects" / TRANSCRIPT_PROJECT
    transcript = project / session / "subagents" / f"{folder}.jsonl" if folder else project / f"{session}.jsonl"
    stamp = datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    use = {
        "type": "assistant",
        "timestamp": stamp,
        "message": {"content": [{"type": "tool_use", "id": call_id, "name": BASH_TOOL}]},
    }
    result = {
        "type": "user",
        "timestamp": stamp,
        "message": {"content": [{"type": "tool_result", "tool_use_id": call_id}]},
    }

    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(json.dumps(use) + "\n" + json.dumps(result) + "\n")


def make_numbered_write(start: int, end: int) -> session_writes.WriteEvent:
    """An own write the counter numbered, in one generation; its times say nothing."""
    start_order = record_order.RecordOrder(GENERATION, start)
    end_order = record_order.RecordOrder(GENERATION, end)

    return session_writes.WriteEvent(
        "/repository",
        LOG_FILE,
        "a",
        "b",
        0.0,
        0.0,
        BASH_TOOL,
        None,
        session_writes.RECORD_FORMAT,
        True,
        start_order,
        end_order,
    )


def make_numbered_moment(number: int) -> session_writes.RecordMoment:
    return session_writes.RecordMoment(0.0, record_order.RecordOrder(GENERATION, number))


def finish_after_first_read(
    fixture: TakeoverFixture, started: tuple[str, str, dict[str, Any]], read: Callable[..., Any], finished: list[str]
) -> Callable[..., Any]:
    """A record read that ends a running call right after the first of the patched reads returns."""

    def read_then_finish(*arguments: Any) -> Any:
        result = read(*arguments)

        if not finished:
            finished.append(read.__name__)
            fixture.finish_command(started)
        return result

    return read_then_finish


def read_record_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def rewrite_record_lines(path: Path, field: str) -> None:
    """Drop a field from every line of a record, as a record kept before that field was."""
    lines = [{key: value for key, value in entry.items() if key != field} for entry in read_record_lines(path)]

    path.write_text("".join(json.dumps(entry) + "\n" for entry in lines))


def get_pending(fixture: TakeoverFixture, session: str, call: str) -> Path:
    return fixture.config_directory / RECORD_DIRECTORY_NAME / session / f"{call}{PENDING_SUFFIX}"


class ClockStepCase(unittest.TestCase):
    """A repository with write records, made anew for each test."""

    fixture: TakeoverFixture

    def setUp(self) -> None:
        self.fixture = TakeoverFixture()
        self.fixture.create()

    def tearDown(self) -> None:
        self.fixture.close()


class TakeoverAfterClockStepTest(ClockStepCase):
    """A takeover after a step back asks about the writes it cannot place, rather than leaving them out."""

    def test_handed_over_write_the_times_put_after_a_step_back_is_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        errors = create_file_ahead(self.fixture, OTHER_SESSION, PLUGIN_FILE, HANDED_TEXT)
        adopted = self.fixture.adopt(OWN_SESSION, OTHER_SESSION, PLUGIN_FILE)
        self.fixture.write(OWN_SESSION, PLUGIN_FILE, LATER_LINE)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, PLUGIN_FILE)
        adoptions = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / ADOPTIONS_FILE

        self.assertEqual(errors, "")
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        self.assertGreater(
            self.fixture.read_events(OTHER_SESSION)[0]["end"], read_record_lines(adoptions)[0][TIME_FIELD]
        )
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(UNORDERED_TAKEOVER_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_chain_of_takeovers_after_a_step_back_is_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.create_file(OTHER_SESSION, PLUGIN_FILE, HANDED_TEXT)
        self.fixture.adopt(THIRD_SESSION, OTHER_SESSION, PLUGIN_FILE)
        errors = append_ahead(self.fixture, THIRD_SESSION, PLUGIN_FILE, LATER_LINE)
        self.fixture.adopt(OWN_SESSION, THIRD_SESSION, PLUGIN_FILE)
        self.fixture.write(OWN_SESSION, PLUGIN_FILE, MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, PLUGIN_FILE)

        self.assertEqual(errors, "")
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_repeated_takeover_on_a_steady_clock_keeps_the_handed_over_lines(self) -> None:
        """Two takeovers from one session lead to the earlier sender's single cutoff along two paths."""
        self.fixture.create_file(THIRD_SESSION, PLUGIN_FILE, HANDED_TEXT)
        self.fixture.adopt(OTHER_SESSION, THIRD_SESSION, PLUGIN_FILE)
        self.fixture.write(OTHER_SESSION, PLUGIN_FILE, MINE_1)
        adopted = [self.fixture.adopt(OWN_SESSION, OTHER_SESSION, PLUGIN_FILE) for _ in range(2)]
        self.fixture.write(OWN_SESSION, PLUGIN_FILE, LATER_LINE)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, PLUGIN_FILE)
        adoptions = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / ADOPTIONS_FILE

        self.assertEqual([process.returncode for process in adopted], [0, 0])
        self.assertEqual(len(read_record_lines(adoptions)), 2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.read_committed(PLUGIN_FILE), HANDED_TEXT + MINE_1 + LATER_LINE)

    def test_takeovers_the_times_and_numbers_order_apart_are_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.create_file(OTHER_SESSION, PLUGIN_FILE, HANDED_TEXT)
        self.fixture.finish_command(self.fixture.start_command(THIRD_SESSION))
        repository = str(self.fixture.repository)

        with mock.patch.dict(os.environ, self.fixture.environment(None)), clock_ahead(self.fixture):
            session_writes.add_adoptions(THIRD_SESSION, repository, [PLUGIN_FILE], OTHER_SESSION)
        self.fixture.write(THIRD_SESSION, PLUGIN_FILE, MINE_2)
        self.fixture.adopt(OWN_SESSION, THIRD_SESSION, PLUGIN_FILE)
        self.fixture.write(OWN_SESSION, PLUGIN_FILE, MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, PLUGIN_FILE)

        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(UNORDERED_TAKEOVER_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_takeover_kept_before_numbers_is_judged_by_its_time(self) -> None:
        self.fixture.create_file(OTHER_SESSION, PLUGIN_FILE, HANDED_TEXT)
        self.fixture.adopt(OWN_SESSION, OTHER_SESSION, PLUGIN_FILE)
        rewrite_record_lines(
            self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / ADOPTIONS_FILE, ORDER_FIELD
        )
        self.fixture.write(OWN_SESSION, PLUGIN_FILE, LATER_LINE)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, PLUGIN_FILE)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.read_committed(PLUGIN_FILE), HANDED_TEXT + LATER_LINE)


class OwnOrderAfterClockStepTest(ClockStepCase):
    """Own writes and other sessions' writes after a step back are asked about where the times and numbers disagree."""

    def test_writes_on_both_sides_of_a_step_back_are_asked(self) -> None:
        errors = append_ahead(self.fixture, OWN_SESSION, LOG_FILE, MINE_1)
        first = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        second = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        events = self.fixture.read_events(OWN_SESSION)

        self.assertEqual(errors, "")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertGreater(events[0]["end"], events[1]["end"])
        self.assertEqual(second.returncode, FOREIGN_LINES_EXIT, second.stdout + second.stderr)
        self.assertIn(UNORDERED_OWN_TEXT, second.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_another_sessions_edit_during_my_command_after_a_step_back_is_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        started, errors = start_command_ahead(self.fixture, OWN_SESSION)
        self.fixture.edit(OTHER_SESSION, LOG_FILE, BASE_TEXT, EDITED_TEXT)
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.finish_command(started)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        own = self.fixture.read_events(OWN_SESSION)[0]

        self.assertEqual(errors, "")
        self.assertGreater(own["start"], own["end"])
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(EDITED_DURING_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_another_sessions_command_the_numbers_show_running_during_my_command_is_asked(self) -> None:
        """Its start lies after my command by the times alone, while my own command's times run forward."""
        head = self.fixture.run_git("rev-parse", "HEAD")
        other, errors = start_command_ahead(self.fixture, OTHER_SESSION)
        own = self.fixture.start_command(OWN_SESSION)
        self.fixture.append(LOG_FILE, FOREIGN_LINE)
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.finish_command(own)
        self.fixture.finish_command(other)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        own_event = self.fixture.read_events(OWN_SESSION)[0]
        other_event = self.fixture.read_events(OTHER_SESSION)[0]

        self.assertEqual(errors, "")
        self.assertLess(own_event["start"], own_event["end"])
        self.assertGreater(other_event["start"], own_event["end"])
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(COMMAND_DURING_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_commit_the_numbers_place_apart_from_its_date_is_asked(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        first = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        head = self.fixture.run_git("rev-parse", "HEAD")
        time.sleep(PAST_COMMIT_SECOND)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        commits = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / COMMITS_FILE
        entry = read_record_lines(commits)[0]
        kept = record_order.parse_order(entry[ORDER_FIELD])
        assert kept is not None
        later = {
            ORDER_FIELD: record_order.dump_order(record_order.RecordOrder(kept.generation, LATER_NUMBER)),
            AFTER_FIELD: record_order.dump_order(record_order.RecordOrder(kept.generation, LATER_NUMBER + 1)),
        }
        commits.write_text(json.dumps({**entry, **later}) + "\n")
        second = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(second.returncode, FOREIGN_LINES_EXIT, second.stdout + second.stderr)
        self.assertIn(UNORDERED_OWN_TEXT, second.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_unnumbered_edit_during_my_command_whose_times_run_backwards_is_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        started, errors = start_command_ahead(self.fixture, OWN_SESSION)
        self.fixture.edit(OTHER_SESSION, LOG_FILE, BASE_TEXT, EDITED_TEXT)
        record = self.fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OTHER_SESSION}.jsonl"
        rewrite_record_lines(record, START_ORDER_FIELD)
        rewrite_record_lines(record, END_ORDER_FIELD)
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.finish_command(started)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(errors, "")
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(UNORDERED_OWN_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_call_whose_start_was_not_recorded_is_kept_as_unknown(self) -> None:
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, UNSEEN_CALL, {"command": WRITE_SCRIPT}, {})
        events = self.fixture.read_events(OWN_SESSION)

        self.assertEqual(
            [(event.get(KIND_FIELD), event[START_ORDER_FIELD]) for event in events], [(UNKNOWN_KIND, None)]
        )
        self.assertIsNotNone(events[0][END_ORDER_FIELD])

    def test_own_writes_kept_before_numbers_and_after_them_follow_their_times(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        record = self.fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OWN_SESSION}.jsonl"
        rewrite_record_lines(record, START_ORDER_FIELD)
        rewrite_record_lines(record, END_ORDER_FIELD)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.read_committed(LOG_FILE), LOG_BASE + MINE_1 + MINE_2)

    def test_own_writes_kept_while_the_counter_cannot_be_taken_follow_their_times(self) -> None:
        (self.fixture.config_directory / RECORD_DIRECTORY_NAME / COUNTER_FILE).mkdir(parents=True)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual([event[START_ORDER_FIELD] for event in self.fixture.read_events(OWN_SESSION)], [None, None])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.read_committed(LOG_FILE), LOG_BASE + MINE_1 + MINE_2)

    def test_own_unknown_write_before_my_first_write_is_asked(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.finish_command(self.fixture.start_command(OWN_SESSION))
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, UNSEEN_CALL, {"command": WRITE_SCRIPT}, {})
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(MINE_1.splitlines()[0], result.stderr)
        self.assertIn(UNPLACED_EARLIER_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_own_call_whose_start_went_unrecorded_before_a_step_back_is_asked(self) -> None:
        """Its end is all the record has of it, and the numbers put that before my first write."""
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.append(LOG_FILE, MINE_1)
        missed = self.fixture.make_hook_payload(OWN_SESSION, POST_TOOL_USE, MISSED_CALL, {"command": WRITE_SCRIPT}, {})

        with clock_ahead(self.fixture):
            errors = self.fixture.run_record_hook_in_process(missed)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_2)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(errors, "")
        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(UNPLACED_EARLIER_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_own_call_with_a_result_leaves_earlier_changes_to_others(self) -> None:
        """A call turned down keeps its pending file, as no end hook runs; its result says it is over, whatever its
        text."""
        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, REFUSED_CALL, {"command": WRITE_SCRIPT})
        write_first_call(self.fixture, OWN_SESSION, REFUSED_CALL, self.fixture.clock.read_time())
        self.fixture.append(LOG_FILE, FOREIGN_LINE)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertTrue(get_pending(self.fixture, OWN_SESSION, REFUSED_CALL).exists())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.read_committed(LOG_FILE), LOG_BASE + MINE_1)

    def test_own_unknown_write_begun_while_my_first_write_ran_is_asked(self) -> None:
        """A command of mine that began after my first write began may have written before that write's snapshot,
        which then holds its lines as earlier ones."""
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        record = self.fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OWN_SESSION}.jsonl"
        first = read_record_lines(record)[0]
        repository = str(self.fixture.repository)

        with mock.patch.dict(os.environ, self.fixture.environment(None)):
            moments = [session_writes.take_record_moment() for _ in range(4)]
            before = session_writes.store_text(repository, LOG_BASE + PARALLEL_LINE)
            after = session_writes.store_text(repository, LOG_BASE + PARALLEL_LINE + MINE_1)
            first_orders = {
                START_ORDER_FIELD: session_writes.dump_order(moments[0].order),
                END_ORDER_FIELD: session_writes.dump_order(moments[3].order),
            }
            parallel = session_writes.UnknownWrite(
                repository,
                None,
                moments[1].time,
                moments[2].time,
                BASH_TOOL,
                session_writes.RECORD_FORMAT,
                moments[1].order,
                moments[2].order,
            )

            record.write_text(json.dumps({**first, "before": before, "after": after, **first_orders}) + "\n")
            session_writes.append_events(OWN_SESSION, [parallel])
        (self.fixture.repository / LOG_FILE).write_text(LOG_BASE + PARALLEL_LINE + MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(result.returncode, FOREIGN_LINES_EXIT, result.stdout + result.stderr)
        self.assertIn(PARALLEL_LINE.strip(), result.stderr)
        self.assertIn(UNPLACED_EARLIER_TEXT, result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_call_that_ends_between_the_reads_of_the_records_is_seen(self) -> None:
        other = self.fixture.start_command(OTHER_SESSION)
        own = self.fixture.start_command(OWN_SESSION)
        self.fixture.append(LOG_FILE, FOREIGN_LINE)
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.finish_command(own)
        finished: list[str] = []
        read_events = finish_after_first_read(self.fixture, other, session_writes._read_file_events, finished)
        read_running = finish_after_first_read(self.fixture, other, session_writes._read_running_calls, finished)

        with (
            mock.patch.dict(os.environ, self.fixture.environment(OWN_SESSION)),
            mock.patch.object(session_writes, "_read_file_events", read_events),
            mock.patch.object(session_writes, "_read_running_calls", read_running),
        ):
            history = session_writes.load_file_history(OWN_SESSION, str(self.fixture.repository), LOG_FILE)
        assert history is not None

        self.assertEqual(len(finished), 1)
        self.assertTrue(history.own_writes[0].contested)


class RecordStartAfterClockStepTest(ClockStepCase):
    """A record begun late stays late whatever the clock did, since the calls it saw must also show it began in time."""

    def test_record_begun_after_the_first_call_ended_stays_late_after_a_step_back(self) -> None:
        ended = self.fixture.clock.read_time() + STEP_SECONDS
        write_first_call(self.fixture, OWN_SESSION, UNRECORDED_CALL, ended)
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        started = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / STARTED_FILE

        self.assertLess(started.stat().st_mtime, ended)
        self.assertEqual(result.returncode, USAGE_EXIT, result.stdout + result.stderr)

    def test_record_begun_by_the_first_call_is_still_refused_when_the_times_say_late(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        write_first_call(self.fixture, OWN_SESSION, FIRST_CALL, self.fixture.clock.read_time() - STEP_SECONDS)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(result.returncode, USAGE_EXIT, result.stdout + result.stderr)

    def test_subagent_call_before_the_record_began_makes_it_late_after_a_step_back(self) -> None:
        ended = self.fixture.clock.read_time() + STEP_SECONDS
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        write_first_call(self.fixture, OWN_SESSION, FIRST_CALL, self.fixture.clock.read_time())
        write_first_call(self.fixture, OWN_SESSION, UNRECORDED_CALL, ended, SUBAGENT_FOLDER)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        started = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / STARTED_FILE

        self.assertLess(started.stat().st_mtime, ended)
        self.assertEqual(result.returncode, USAGE_EXIT, result.stdout + result.stderr)

    def test_calls_starting_together_all_land_in_one_record_folder(self) -> None:
        payloads = [
            self.fixture.make_hook_payload(OWN_SESSION, PRE_TOOL_USE, f"call-{number}", {"command": "true"})
            for number in range(1, STARTING_CALLS + 1)
        ]
        children = [
            subprocess.Popen(
                [sys.executable, str(RECORD_HOOK)],
                stdin=subprocess.PIPE,
                env=self.fixture.environment(None),
                text=True,
            )
            for _ in payloads
        ]
        for child, payload in zip(children, payloads):
            assert child.stdin is not None
            child.stdin.write(json.dumps(payload))
            child.stdin.close()
        codes = [child.wait() for child in children]
        records = self.fixture.config_directory / RECORD_DIRECTORY_NAME
        calls = (records / OWN_SESSION / CALLS_FILE).read_text().split()

        self.assertEqual(codes, [0] * STARTING_CALLS)
        self.assertTrue((records / OWN_SESSION / STARTED_FILE).is_file())
        self.assertEqual(sorted(calls), sorted(payload["tool_use_id"] for payload in payloads))
        self.assertEqual([path.name for path in records.iterdir() if path.name.endswith(STAGING_SUFFIX)], [])

    def test_calls_that_cannot_be_read_stop_the_commit(self) -> None:
        head = self.fixture.run_git("rev-parse", "HEAD")
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        write_first_call(self.fixture, OWN_SESSION, FIRST_CALL, self.fixture.clock.read_time())
        calls = self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / CALLS_FILE
        calls.chmod(0)
        try:
            result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        finally:
            calls.chmod(0o600)

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.fixture.run_git("rev-parse", "HEAD"), head)

    def test_folder_made_before_calls_were_kept_follows_the_times(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        (self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / CALLS_FILE).unlink()
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class RecordKeepingAfterClockStepTest(ClockStepCase):
    """Old records go as before, the counter stays, and a commit the wrapper kept is placed by its numbers and found
    by its name, whatever the clock read."""

    def test_old_records_expire_and_the_counter_and_its_lock_stay(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        records = self.fixture.config_directory / RECORD_DIRECTORY_NAME
        staging = records / f".{OWN_SESSION}{STAGING_SUFFIX}"
        staging.mkdir()
        long_ago = time.time() - RECORD_LIFETIME_SECONDS - DAY_SECONDS

        for path in records.rglob("*"):
            os.utime(path, (long_ago, long_ago))
        with mock.patch.dict(os.environ, self.fixture.environment(None)):
            session_writes.remove_expired_records()
        left = sorted(path.name for path in records.iterdir() if path.is_file())

        self.assertFalse(staging.exists())
        self.assertIn(COUNTER_FILE, left)
        self.assertIn(MOMENT_LOCK_FILE, left)
        self.assertEqual([name for name in left if not name.startswith(COUNTER_FILE)], [])
        self.assertEqual([path for path in (records / OWN_SESSION).iterdir()], [])

    def test_wrapper_keeps_each_commit_with_its_numbers(self) -> None:
        self.fixture.write(OWN_SESSION, LOG_FILE, MINE_1)
        result = self.fixture.run_own_lines_commit("--own-lines", HEAD_COMMIT_MESSAGE, LOG_FILE)
        kept = read_record_lines(self.fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / COMMITS_FILE)
        before = record_order.parse_order(kept[0][ORDER_FIELD])
        after = record_order.parse_order(kept[0][AFTER_FIELD])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(kept[0][COMMIT_FIELD], self.fixture.run_git("rev-parse", "HEAD"))
        assert before is not None and after is not None
        self.assertTrue(before.is_before(after))

    def test_kept_commit_is_found_by_its_name_whatever_its_date(self) -> None:
        self.fixture.append(LOG_FILE, MINE_1)
        self.fixture.run_git("commit", "-q", "-am", HEAD_COMMIT_MESSAGE)
        commit = self.fixture.run_git("rev-parse", "HEAD")
        moment = session_writes.RecordMoment(0.0, None)
        kept = {commit: session_writes._KeptCommit(moment, moment)}
        found = session_writes._list_kept_file_commits(str(self.fixture.repository), LOG_FILE, kept)
        self.fixture.run_git("reset", "-q", "--hard", "HEAD~1")
        dropped = session_writes._list_kept_file_commits(str(self.fixture.repository), LOG_FILE, kept)

        self.assertEqual([file_commit.commit for file_commit in found], [commit])
        self.assertEqual(dropped, [])

    def test_kept_commit_the_repository_lost_hides_no_other(self) -> None:
        commit = self.fixture.run_git("log", "-1", "--format=%H", "--", LOG_FILE)
        moment = session_writes.RecordMoment(0.0, None)
        kept = {
            commit: session_writes._KeptCommit(moment, moment),
            "0" * len(commit): session_writes._KeptCommit(moment, moment),
        }

        with mock.patch.dict(os.environ, self.fixture.environment(None)):
            found = session_writes._list_kept_file_commits(str(self.fixture.repository), LOG_FILE, kept)

        self.assertEqual([file_commit.commit for file_commit in found], [commit])

    def test_own_write_that_ended_while_the_commit_was_made_may_be_in_it(self) -> None:
        own = [make_numbered_write(1, 2), make_numbered_write(3, 5)]
        kept = session_writes._KeptCommit(make_numbered_moment(4), make_numbered_moment(COMMIT_AFTER_NUMBER))
        counts = [count for count, _ in session_writes._count_numbered_commit(own, kept)]

        self.assertEqual(counts, [1, 2])


class MissedCallTest(ClockStepCase):
    """A call whose start went unrecorded is kept as an unknown write, covered by a pending file until it is kept."""

    def test_writes_of_a_call_whose_start_went_unrecorded_stay_covered_until_kept(self) -> None:
        scope = session_writes.SnapshotScope(str(self.fixture.repository), LOG_FILE)
        pending = get_pending(self.fixture, OTHER_SESSION, MISSED_CALL)
        cut_off = mock.patch.object(session_writes, "append_events", side_effect=OSError)

        with mock.patch.dict(os.environ, self.fixture.environment(None)), cut_off, self.assertRaises(OSError):
            session_writes.finish_call_record(OTHER_SESSION, MISSED_CALL, BASH_TOOL, missed=[scope])
        self.assertTrue(pending.exists())

    def test_writes_of_a_call_whose_start_went_unrecorded_are_covered_until_kept_then_not(self) -> None:
        scope = session_writes.SnapshotScope(str(self.fixture.repository), LOG_FILE)
        pending = get_pending(self.fixture, OTHER_SESSION, MISSED_CALL)
        append_events = session_writes.append_events
        covered: list[bool] = []

        def append_while_checking(session: str, events: list[object]) -> None:
            call = session_writes.read_pending(OTHER_SESSION, MISSED_CALL)

            covered.append(call is not None and call.is_covering(str(self.fixture.repository), LOG_FILE))
            append_events(session, events)

        checking = mock.patch.object(session_writes, "append_events", append_while_checking)

        with mock.patch.dict(os.environ, self.fixture.environment(None)), checking:
            session_writes.finish_call_record(OTHER_SESSION, MISSED_CALL, BASH_TOOL, missed=[scope])
        self.assertEqual(covered, [True])
        self.assertFalse(pending.exists())


class OwnerGapAfterClockStepTest(ClockStepCase):
    """A gap counts as the owner's only when its claim of the folder was in place, whatever the clock did."""

    def setUp(self) -> None:
        super().setUp()
        worktree = folder_owner.find_linked_worktree(self.fixture.create_worktree(TASK_FOLDER))
        assert worktree is not None
        self.worktree = worktree
        self.identity = folder_owner.SessionIdentity(None, OWN_SESSION, None)
        self.other = folder_owner.SessionIdentity(None, OTHER_SESSION, None)

    def test_gap_from_before_the_claim_is_asked_after_a_step_back(self) -> None:
        with clock_ahead(self.fixture):
            folder_owner.add_gap(self.worktree, self.identity, EARLY_GAP, None)
        owner = folder_owner.claim_folder(
            self.worktree, self.identity, OWNER_TITLE, folder_owner.ClaimMethod.FIRST_WRITE
        )
        folder_owner.add_gap(self.worktree, self.identity, LATE_GAP, None)
        gaps = folder_owner.read_gaps(self.worktree)

        self.assertGreater(gaps[0].time, owner.claimed_at)
        self.assertEqual([gap.what for gap in folder_owner.list_asked_gaps(self.worktree, gaps)], [EARLY_GAP])

    def test_gap_from_an_earlier_claim_of_the_same_session_is_asked(self) -> None:
        """The earlier claim and its gap run with the clock ahead, so the gap's time is after the later claim's."""
        with clock_ahead(self.fixture):
            first = folder_owner.claim_folder(
                self.worktree, self.identity, OWNER_TITLE, folder_owner.ClaimMethod.FIRST_WRITE
            )
            folder_owner.add_gap(self.worktree, self.identity, OLD_GAP, None)
        taken = folder_owner.transfer_folder(
            self.worktree, first, self.other, OWNER_TITLE, folder_owner.ClaimMethod.TAKEN_OVER
        )
        folder_owner.transfer_folder(
            self.worktree, taken, self.identity, OWNER_TITLE, folder_owner.ClaimMethod.TAKEN_OVER
        )
        folder_owner.add_gap(self.worktree, self.identity, LATE_GAP, None)
        gaps = folder_owner.read_gaps(self.worktree)
        owner = folder_owner.read_owner(self.worktree)

        assert owner is not None
        self.assertGreater(gaps[0].time, owner.claimed_at)
        self.assertEqual([gap.what for gap in folder_owner.list_asked_gaps(self.worktree, gaps)], [OLD_GAP])

    def test_gap_kept_before_claims_were_named_is_asked(self) -> None:
        folder_owner.claim_folder(self.worktree, self.identity, OWNER_TITLE, folder_owner.ClaimMethod.FIRST_WRITE)
        folder_owner.add_gap(self.worktree, self.identity, LATE_GAP, None)
        rewrite_record_lines(self.worktree.gaps_file, CLAIM_FIELD)
        gaps = folder_owner.read_gaps(self.worktree)

        self.assertEqual([gap.what for gap in folder_owner.list_asked_gaps(self.worktree, gaps)], [LATE_GAP])

    def test_gap_after_an_owner_record_kept_before_claims_were_named_is_the_owners(self) -> None:
        folder_owner.claim_folder(self.worktree, self.identity, OWNER_TITLE, folder_owner.ClaimMethod.FIRST_WRITE)
        record = json.loads(self.worktree.owner_file.read_text())
        self.worktree.owner_file.write_text(
            json.dumps({key: value for key, value in record.items() if key != CLAIM_FIELD})
        )
        folder_owner.add_gap(self.worktree, self.identity, LATE_GAP, None)
        gaps = folder_owner.read_gaps(self.worktree)
        promoted = json.loads(self.worktree.owner_file.read_text())

        self.assertIn(CLAIMED_AT_FIELD, record)
        self.assertNotEqual(promoted[CLAIM_FIELD], record[CLAIM_FIELD])
        self.assertEqual([gap.claim for gap in gaps], [promoted[CLAIM_FIELD]])
        self.assertEqual(folder_owner.list_asked_gaps(self.worktree, gaps), [])


if __name__ == "__main__":
    unittest.main()
