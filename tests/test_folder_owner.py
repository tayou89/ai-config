#!/usr/bin/env python3
"""Tests for scripts/folder_owner.py: one owner session per task worktree, claimed and handed over atomically."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from owner_world import (
    CALL_RAN,
    HOOK_REFUSAL,
    OTHER,
    OWNER,
    PS_START,
    TERMINAL,
    THIRD,
    UNKNOWN_ID_START,
    WHOLE_ID_SESSION,
    OwnerWorld,
    Session,
    ended_process_start,
    make_twin_session_id,
    write_result_line,
)
from workflow_world import ENCODING, SCRIPTS_DIRECTORY, load_script

folder_owner = load_script("folder_owner")
CONTENDERS = 8
CLAIM_ROUNDS = 12
BOOT_ID = "0b6e0a8e-7f6f-4f3c-9c55-0c1a2b3c4d5e"
OTHER_BOOT_ID = "5d1f9c2a-0e4b-4a7d-8f60-6b7c8d9e0f1a"
BROKEN_MARK = "linux-boot-ticks:a:123"
STAT_PID = 4321
STAT_PROGRAM = "prog"
HIDDEN_PID = 5432
STAT_PARENT = 77
STAT_START = "98765"
OTHER_START = "12345"
STAT_FILLER_COUNT = 17
MISSING_PID = 9999
CONTENDER_SCRIPT = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    import folder_owner
    worktree = folder_owner.find_linked_worktree(Path(sys.argv[2]))
    me = folder_owner.SessionIdentity(None, sys.argv[3], None)
    barrier = Path(sys.argv[5])
    expected = folder_owner.read_owner(worktree)
    (barrier / sys.argv[3]).touch()
    while not (barrier / "go").exists():
        time.sleep(0.005)
    if sys.argv[4] == "claim":
        owner = folder_owner.claim_folder(worktree, me, "", folder_owner.ClaimMethod.FIRST_WRITE)
    else:
        owner = folder_owner.transfer_folder(worktree, expected, me, "", folder_owner.ClaimMethod.TAKEN_OVER)
    print(owner.owner.cli_session)
    """
)


def identity(session: Session) -> folder_owner.SessionIdentity:
    return folder_owner.SessionIdentity(session.app, session.cli, None)


def boot_ticks(boot_id: str, start: str) -> str:
    return f"linux-boot-ticks:{boot_id}:{start}"


def terminal_owner(process: folder_owner.ProcessMark | None) -> folder_owner.FolderOwner:
    return folder_owner.FolderOwner(
        folder_owner.SessionIdentity(None, TERMINAL.cli, process),
        "",
        5.0,
        folder_owner.ClaimMethod.HANDED_OVER,
        identity(OWNER),
    )


class FolderOwnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree_path = self.world.add_worktree("task-a")
        self.worktree = folder_owner.find_linked_worktree(self.worktree_path)
        home = patch.dict(os.environ, {"HOME": str(self.world.home)})

        home.start()
        self.addCleanup(home.stop)

    def test_finds_linked_worktrees_only(self) -> None:
        nested = self.worktree_path / "deep" / "new-file.txt"
        submodule = self.world.root / "submodule"
        submodule_git = self.world.root / "modules" / "submodule"

        submodule_git.parent.mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-q", "--separate-git-dir", str(submodule_git), str(submodule)],
            env=self.world.environment(OWNER),
            capture_output=True,
            check=True,
        )
        self.assertEqual(self.worktree.root, self.worktree_path)
        self.assertEqual(self.worktree.git_directory, self.world.git_directory(self.worktree_path))
        self.assertEqual(folder_owner.find_linked_worktree(nested), self.worktree)
        self.assertIsNone(folder_owner.find_linked_worktree(self.world.original / "README.md"))
        self.assertIsNone(folder_owner.find_linked_worktree(submodule))
        self.assertIsNone(folder_owner.find_linked_worktree(self.world.root))

    def test_claim_records_the_first_owner_and_keeps_it(self) -> None:
        first = folder_owner.claim_folder(self.worktree, identity(OWNER), OWNER.title, folder_owner.ClaimMethod.CREATED)
        second = folder_owner.claim_folder(self.worktree, identity(OTHER), OTHER.title, folder_owner.ClaimMethod.CREATED)

        self.assertTrue(first.owner.is_same(identity(OWNER)))
        self.assertEqual(second, first)
        self.assertEqual(folder_owner.read_owner(self.worktree), first)
        self.assertEqual(self.world.read_owner(self.worktree_path)["title"], OWNER.title)

    def test_concurrent_claims_leave_exactly_one_owner(self) -> None:
        for round_number in range(CLAIM_ROUNDS):
            with self.subTest(round=round_number):
                winners = self.run_contenders("claim")

                self.assertEqual(len(set(winners)), 1, winners)
                self.assertEqual(self.world.read_owner_cli(self.worktree_path), winners[0])
                self.world.owner_file(self.worktree_path).unlink()

    def test_concurrent_transfers_from_one_owner_have_one_winner(self) -> None:
        for round_number in range(CLAIM_ROUNDS // 2):
            with self.subTest(round=round_number):
                self.world.write_owner(self.worktree_path, OWNER)
                winners = self.run_contenders("transfer")

                self.assertEqual(len(set(winners)), 1, winners)
                self.assertEqual(self.world.read_owner_cli(self.worktree_path), winners[0])

    def test_transfer_from_a_stale_owner_returns_the_current_one(self) -> None:
        self.world.write_owner(self.worktree_path, OWNER)
        stale = folder_owner.read_owner(self.worktree)
        current = folder_owner.transfer_folder(
            self.worktree, stale, identity(OTHER), OTHER.title, folder_owner.ClaimMethod.HANDED_OVER
        )
        result = folder_owner.transfer_folder(
            self.worktree, stale, identity(THIRD), THIRD.title, folder_owner.ClaimMethod.TAKEN_OVER
        )

        self.assertTrue(current.owner.is_same(identity(OTHER)))
        self.assertEqual(current.previous, stale.owner)
        self.assertEqual(result, current)

    def test_lock_of_a_process_that_died_holding_it_does_not_block(self) -> None:
        self.world.write_owner(self.worktree_path, OWNER)
        holder = self.start_lock_holder()

        holder.kill()
        holder.wait()
        expected = folder_owner.read_owner(self.worktree)
        result = folder_owner.transfer_folder(
            self.worktree, expected, identity(OTHER), OTHER.title, folder_owner.ClaimMethod.TAKEN_OVER
        )

        self.assertTrue(result.owner.is_same(identity(OTHER)))

    def test_lock_held_by_a_live_process_refuses_after_waiting(self) -> None:
        self.world.write_owner(self.worktree_path, OWNER)
        holder = self.start_lock_holder()

        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        expected = folder_owner.read_owner(self.worktree)

        with self.assertRaises(folder_owner.OwnerBusyError):
            folder_owner.transfer_folder(
                self.worktree, expected, identity(OTHER), OTHER.title, folder_owner.ClaimMethod.TAKEN_OVER
            )
        self.assertEqual(self.world.read_owner_cli(self.worktree_path), OWNER.cli)

    def start_lock_holder(self) -> subprocess.Popen[str]:
        """A process that takes the owner lock, says so, and keeps it until it is killed."""
        lock_file = self.worktree.git_directory / folder_owner.LOCK_FILE_NAME
        code = (
            "import fcntl, sys, time\n"
            "handle = open(sys.argv[1], 'a')\n"
            "fcntl.flock(handle.fileno(), fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "time.sleep(60)\n"
        )
        holder = subprocess.Popen([sys.executable, "-c", code, str(lock_file)], stdout=subprocess.PIPE, text=True)

        self.addCleanup(holder.stdout.close)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        return holder

    def test_same_app_session_with_a_new_claude_code_id_is_the_same_owner(self) -> None:
        resumed = folder_owner.SessionIdentity(OWNER.app, "cli-owner-resumed", None)
        terminal = identity(TERMINAL)

        self.assertTrue(identity(OWNER).is_same(resumed))
        self.assertFalse(identity(OWNER).is_same(identity(OTHER)))
        self.assertTrue(terminal.is_same(folder_owner.SessionIdentity(None, TERMINAL.cli, None)))
        self.assertFalse(terminal.is_same(folder_owner.SessionIdentity(None, "cli-terminal-other", None)))
        self.assertFalse(terminal.is_same(folder_owner.SessionIdentity(OTHER.app, TERMINAL.cli + "x", None)))

    def test_current_identity_prefers_the_app_session(self) -> None:
        app_environment = {"CLAUDE_CODE_HOST_SESSION_ID": OWNER.app, "CLAUDE_CODE_SESSION_ID": OWNER.cli}

        with patch.dict(os.environ, app_environment):
            current = folder_owner.read_current_identity()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            os.environ.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
            from_payload = folder_owner.read_current_identity(TERMINAL.cli)
            nobody = folder_owner.read_current_identity()
        self.assertEqual((current.app_session, current.cli_session), (OWNER.app, OWNER.cli))
        self.assertEqual((from_payload.app_session, from_payload.cli_session), (None, TERMINAL.cli))
        self.assertIsNone(nobody)

    def test_owner_state_follows_the_app_record_and_the_process(self) -> None:
        sleeper = subprocess.Popen(["sleep", "30"])

        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        live_mark = folder_owner.read_process_mark(sleeper.pid)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])

        dead.wait()
        cases = [
            (OWNER, None, False, folder_owner.OwnerState.ACTIVE),
            (OWNER, None, True, folder_owner.OwnerState.GONE),
            (Session("local_missing", "cli-missing", ""), None, False, folder_owner.OwnerState.UNKNOWN),
            (TERMINAL, live_mark, False, folder_owner.OwnerState.ACTIVE),
            (TERMINAL, folder_owner.ProcessMark(dead.pid, ended_process_start()), False, folder_owner.OwnerState.GONE),
            (TERMINAL, None, False, folder_owner.OwnerState.UNKNOWN),
        ]

        self.assertIsNotNone(live_mark)
        for session, mark, archived, expected in cases:
            with self.subTest(session=session.cli, mark=mark, archived=archived):
                self.world.write_app_record(OWNER, isArchived=archived)
                owner = folder_owner.FolderOwner(
                    folder_owner.SessionIdentity(session.app, session.cli, mark),
                    session.title,
                    1.0,
                    folder_owner.ClaimMethod.CREATED,
                    None,
                )

                self.assertEqual(folder_owner.read_owner_state(owner), expected)

    def test_this_process_reads_twice_as_the_same_running_mark_in_this_computers_form(self) -> None:
        """Run on each computer the checks run on, so a change in how `ps` or /proc writes a start shows here first."""
        first = folder_owner.read_process_mark(os.getpid())
        second = folder_owner.read_process_mark(os.getpid())

        self.assertIsNotNone(first)
        self.assertEqual(folder_owner._read_mark_form(first.started), folder_owner._get_reading_form())
        self.assertEqual(first, second)
        self.assertEqual(folder_owner._read_process_state(first), folder_owner.OwnerState.ACTIVE)

    def test_a_process_lookup_that_fails_is_unknown_not_gone(self) -> None:
        mark = folder_owner.ProcessMark(os.getpid(), PS_START)
        owner = folder_owner.FolderOwner(
            folder_owner.SessionIdentity(None, TERMINAL.cli, mark),
            "",
            1.0,
            folder_owner.ClaimMethod.CREATED,
            None,
        )
        timeout = subprocess.TimeoutExpired("ps", 3)
        ps_only = patch.object(folder_owner, "_USES_PROC", False)

        with ps_only, patch.object(folder_owner.subprocess, "run", side_effect=timeout):
            self.assertEqual(folder_owner.read_owner_state(owner), folder_owner.OwnerState.UNKNOWN)

    def test_refreshing_the_owners_process_keeps_the_rest_of_the_record(self) -> None:
        handed = folder_owner.FolderOwner(
            folder_owner.SessionIdentity(None, TERMINAL.cli, None),
            "",
            5.0,
            folder_owner.ClaimMethod.HANDED_OVER,
            identity(OWNER),
        )
        mark = folder_owner.ProcessMark(os.getpid(), PS_START)
        acting = folder_owner.SessionIdentity(None, TERMINAL.cli, mark)

        with folder_owner._write_temporary_record(self.worktree, handed) as temporary:
            os.replace(temporary, self.worktree.owner_file)
        folder_owner.refresh_owner_process(self.worktree, handed, acting)
        refreshed = folder_owner.read_owner(self.worktree)

        self.assertEqual(refreshed.owner.process, mark)
        self.assertEqual((refreshed.previous, refreshed.claimed_at), (identity(OWNER), 5.0))

    def test_the_owner_rewrites_its_own_process_only_when_recorded_in_another_form(self) -> None:
        pid = os.getpid()
        current = folder_owner.ProcessMark(pid, boot_ticks(BOOT_ID, STAT_START))
        acting = folder_owner.SessionIdentity(None, TERMINAL.cli, current)
        other_process = folder_owner.ProcessMark(pid + 1, PS_START)
        other_start = folder_owner.ProcessMark(pid, boot_ticks(BOOT_ID, OTHER_START))
        cases = [
            (folder_owner.ProcessMark(pid, PS_START), current),
            (folder_owner.ProcessMark(pid, BROKEN_MARK), current),
            (other_process, other_process),
            (other_start, other_start),
        ]

        for stored, expected in cases:
            with self.subTest(stored=stored):
                owner = terminal_owner(stored)

                with folder_owner._write_temporary_record(self.worktree, owner) as temporary:
                    os.replace(temporary, self.worktree.owner_file)
                folder_owner.refresh_owner_process(self.worktree, owner, acting)
                self.assertEqual(folder_owner.read_owner(self.worktree).owner.process, expected)

    def test_app_worktree_names_the_session_the_app_made_it_for(self) -> None:
        self.world.write_app_record(OTHER, worktreePath=str(self.worktree_path))
        self.assertTrue(folder_owner.is_app_worktree(self.worktree, identity(OTHER)))
        self.assertFalse(folder_owner.is_app_worktree(self.worktree, identity(OWNER)))
        self.assertFalse(folder_owner.is_app_worktree(self.worktree, identity(TERMINAL)))

    def test_unreadable_owner_file_is_an_error(self) -> None:
        self.world.owner_file(self.worktree_path).write_text("{not json", encoding=ENCODING)
        with self.assertRaises(folder_owner.OwnerFileError):
            folder_owner.read_owner(self.worktree)

    def test_gaps_are_kept_until_settled(self) -> None:
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: ValueError: broken", None)
        folder_owner.add_gap(self.worktree, None, "Edit: OSError: gone", None)
        gaps = folder_owner.read_gaps(self.worktree)

        self.assertEqual([gap.what for gap in gaps], ["Bash: ValueError: broken", "Edit: OSError: gone"])
        self.assertEqual(gaps[0].session, OTHER.app)
        folder_owner.settle_gaps(self.worktree, gaps)
        self.assertEqual(folder_owner.read_gaps(self.worktree), [])

    def test_a_gap_added_after_the_commit_read_them_stays(self) -> None:
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: ValueError: seen", None)
        shown = folder_owner.read_gaps(self.worktree)

        folder_owner.add_gap(self.worktree, identity(THIRD), "Bash: ValueError: later", None)
        folder_owner.settle_gaps(self.worktree, shown)
        left = folder_owner.read_gaps(self.worktree)
        settled = (self.worktree.git_directory / "claude-owner-gaps-settled.jsonl").read_text(encoding=ENCODING)

        self.assertEqual([gap.what for gap in left], ["Bash: ValueError: later"])
        self.assertIn("seen", settled)

    def test_a_gap_counts_as_shown_only_by_a_dialog_whose_call_still_runs(self) -> None:
        """The commit runs inside the call whose dialog listed the gaps, so a dialog whose call ended, which another
        hook's refusal or the user's no also ends, counts as not shown, and so does a line kept before the record kept
        the call; gaps listing none read no transcript, and settling a gap removes its dialog lines of both kinds
        (follow-up of 2026-12-11)."""
        transcript = self.world.root / "offer-transcript.jsonl"
        refused = folder_owner.CallReference("toolu_refused", str(transcript))
        ended = folder_owner.CallReference("toolu_ended", str(transcript))
        running = folder_owner.CallReference("toolu_running", str(transcript))
        offered_file = self.worktree.offered_gaps_file
        descriptions = ["Bash: refused dialog", "Bash: kept before calls were", "Bash: running dialog", "Bash: ended"]

        for what in descriptions:
            folder_owner.add_gap(self.worktree, identity(OTHER), what, None)
        first, legacy, last, old = folder_owner.read_gaps(self.worktree)

        write_result_line(transcript, refused.call_id, HOOK_REFUSAL)
        write_result_line(transcript, ended.call_id, CALL_RAN)
        folder_owner.offer_gaps(self.worktree, [first], refused)
        folder_owner.offer_gaps(self.worktree, [old], ended)
        with offered_file.open("a", encoding=ENCODING) as file:
            file.write(legacy.line + "\n")
        folder_owner.offer_gaps(self.worktree, [last], running)
        folder_owner.offer_gaps(self.worktree, [last], running)
        unseen = folder_owner.list_unoffered_gaps(self.worktree, [first, legacy, last, old])
        offered_lines = offered_file.read_text(encoding=ENCODING).splitlines()

        self.assertEqual([gap.what for gap in unseen], [first.what, legacy.what, old.what])
        self.assertEqual(len(offered_lines), 4)
        with patch.object(folder_owner, "list_running_calls", return_value=set()) as reads:
            self.assertEqual(folder_owner.list_unoffered_gaps(self.worktree, []), [])
        self.assertEqual(reads.call_args.args[0], [])
        folder_owner.settle_gaps(self.worktree, [first, legacy, last, old])
        self.assertEqual(offered_file.read_text(encoding=ENCODING) if offered_file.exists() else "", "")

    def test_a_gap_dialog_line_is_kept_once_and_damaged_lines_count_as_no_dialog(self) -> None:
        """A dialog listing a gap twice keeps one line, a line whose gap is not text or that nests too deep counts as
        no dialog shown, and gaps no dialog listed read no transcript."""
        transcript = self.world.root / "offer-transcript.jsonl"
        call = folder_owner.CallReference("toolu_running", str(transcript))
        offered_file = self.worktree.offered_gaps_file
        damaged = [json.dumps({"gap": None, **call.to_fields()}), "[" * 100_000]

        transcript.touch()
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: listed twice", None)
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: listed by a damaged line", None)
        twice, other = folder_owner.read_gaps(self.worktree)

        folder_owner.offer_gaps(self.worktree, [twice, twice], call)
        with offered_file.open("a", encoding=ENCODING) as file:
            file.write("\n".join(damaged) + "\n")
        with patch.object(folder_owner, "list_running_calls", wraps=folder_owner.list_running_calls) as reads:
            unseen = folder_owner.list_unoffered_gaps(self.worktree, [other])

        self.assertEqual(len(offered_file.read_text(encoding=ENCODING).splitlines()), 3)
        self.assertEqual(unseen, [other])
        self.assertEqual(reads.call_args.args[0], [])
        self.assertEqual(folder_owner.list_unoffered_gaps(self.worktree, [twice]), [])

    def test_one_call_is_one_gap_however_often_the_guard_fails_on_it(self) -> None:
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: OSError: before the call", "toolu_a")
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: OSError: after the call", "toolu_a")
        folder_owner.add_gap(self.worktree, identity(OTHER), "Bash: OSError: another call", "toolu_b")
        folder_owner.add_gap(self.worktree, None, "Bash: OSError: no call id", None)
        folder_owner.add_gap(self.worktree, None, "Bash: OSError: no call id again", None)
        gaps = folder_owner.read_gaps(self.worktree)

        self.assertEqual([gap.call_id for gap in gaps], ["toolu_a", "toolu_b", None, None])

    def test_a_gap_field_of_another_type_reads_as_missing(self) -> None:
        """A damaged line still counts as a gap, and the readers of its call, which take text, never trip on it
        (review, 2026-12-07)."""
        line = {"time": 1.0, "session": 7, "what": "Bash: OSError: x", "call": ["toolu_a"], "transcript": {}, "mark": 2}

        self.worktree.gaps_file.write_text(json.dumps(line) + "\n", encoding=ENCODING)
        gap = folder_owner.read_gaps(self.worktree)[0]

        self.assertEqual(
            (gap.session, gap.what, gap.call_id, gap.transcript, gap.mark), (None, "Bash: OSError: x", None, None, None)
        )

    def test_an_unreadable_gap_record_raises_rather_than_reads_as_one_gap(self) -> None:
        """A dialog could not show what such a record holds, so its approval must not cover it (user decision,
        2026-11-24)."""
        self.worktree.gaps_file.write_bytes(b"\xff\xfe not text")
        with self.assertRaises(folder_owner.OwnerFileError):
            folder_owner.read_gaps(self.worktree)

    def test_uncommitted_changes_include_untracked_files(self) -> None:
        self.assertFalse(folder_owner.has_uncommitted_changes(self.worktree))
        self.world.write(self.worktree_path, "new.txt", "x\n")
        self.assertTrue(folder_owner.has_uncommitted_changes(self.worktree))

    def test_uncommitted_changes_are_read_without_running_a_filter_program(self) -> None:
        """`git status` runs a filter on a file whose saved timestamps no longer match, and the guards read this while
        they only judge (review of the code, 2026-12-02)."""
        marker = self.world.root / "filter-ran"

        self.world.git(self.worktree_path, "config", "filter.probe.clean", f"touch {marker}; cat")
        self.world.write(self.worktree_path, ".gitattributes", "README.md filter=probe\n")
        os.utime(self.worktree_path / "README.md", (1, 1))
        self.assertTrue(folder_owner.has_uncommitted_changes(self.worktree))
        self.assertFalse(marker.exists())

    def test_content_mark_changes_only_with_what_a_commit_could_take(self) -> None:
        self.world.write(self.worktree_path, ".gitignore", "build/\n")
        self.world.write(self.worktree_path, "changed.txt", "one\n")
        start = folder_owner.read_content_mark(self.worktree)

        self.assertEqual(folder_owner.read_content_mark(self.worktree), start)
        self.world.write(self.worktree_path, "build/out.txt", "ignored\n")
        self.assertEqual(folder_owner.read_content_mark(self.worktree), start)
        self.world.write(self.worktree_path, "changed.txt", "two\n")
        edited = folder_owner.read_content_mark(self.worktree)
        self.assertNotEqual(edited, start)
        self.world.git(self.worktree_path, "add", "changed.txt")
        staged = folder_owner.read_content_mark(self.worktree)
        self.assertNotEqual(staged, edited)
        self.world.write(self.worktree_path, "README.md", "edited\n")
        self.assertNotEqual(folder_owner.read_content_mark(self.worktree), staged)

    def test_owner_file_names_are_protected(self) -> None:
        owner_file = self.world.owner_file(self.worktree_path)

        self.assertTrue(folder_owner.is_protected_file(owner_file))
        self.assertTrue(folder_owner.is_protected_file(owner_file.with_name(folder_owner.LOCK_FILE_NAME)))
        self.assertTrue(folder_owner.is_protected_file(owner_file.with_name(folder_owner.GAPS_FILE_NAME)))
        self.assertFalse(folder_owner.is_protected_file(self.worktree_path / folder_owner.OWNER_FILE_NAME))

    def run_contenders(self, action: str) -> list[str]:
        """Start the contenders, let each read the owner, then release them all at once."""
        barrier = Path(tempfile.mkdtemp(dir=self.world.root))
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    CONTENDER_SCRIPT,
                    str(SCRIPTS_DIRECTORY),
                    str(self.worktree_path),
                    f"cli-contender-{number}",
                    action,
                    str(barrier),
                ],
                env={**os.environ, "HOME": str(self.world.home)},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for number in range(CONTENDERS)
        ]

        while len(list(barrier.iterdir())) < CONTENDERS and all(process.poll() is None for process in processes):
            time.sleep(0.005)
        (barrier / "go").touch()
        outputs = [process.communicate(timeout=60) for process in processes]

        for (_, error), process in zip(outputs, processes):
            self.assertEqual(process.returncode, 0, error)
        return [output.strip() for output, _ in outputs]


class LinuxProcessMarkTest(unittest.TestCase):
    """Reads a fake `/proc`, so the Linux marks are tested on macOS too."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.proc = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.boot_id_file = self.proc / "boot_id"
        self.running: dict[int, OSError | None] = {STAT_PID: None, HIDDEN_PID: None}

        self.addCleanup(stack.close)
        stack.enter_context(patch.object(folder_owner, "_USES_PROC", True))
        stack.enter_context(patch.object(folder_owner, "_PROC_ROOT", self.proc))
        stack.enter_context(patch.object(folder_owner, "_BOOT_ID_PATH", self.boot_id_file))
        stack.enter_context(patch.object(os, "kill", side_effect=self.check_signal))
        self.addCleanup(folder_owner._read_boot_id.cache_clear)
        self.write_boot_id(BOOT_ID)
        self.write_stat(STAT_PROGRAM, STAT_START)

    def check_signal(self, pid: int, signal: int) -> None:
        """Stands in for os.kill: a signal-0 check finds the processes this test runs, hidden from /proc or not."""
        if pid in self.running:
            error = self.running[pid]

            if error is not None:
                raise error
        else:
            raise ProcessLookupError(pid)

    def write_boot_id(self, text: str) -> None:
        self.write_boot_id_bytes(f"{text}\n".encode(ENCODING))

    def write_boot_id_bytes(self, data: bytes) -> None:
        self.boot_id_file.write_bytes(data)
        folder_owner._read_boot_id.cache_clear()

    def write_stat(self, command: str, start: str) -> None:
        fields = " ".join(["S", str(STAT_PARENT), *["0"] * STAT_FILLER_COUNT, start, "1000", "200"])

        self.write_stat_line(f"{STAT_PID} ({command}) {fields}")

    def write_stat_line(self, line: str) -> None:
        folder = self.proc / str(STAT_PID)

        folder.mkdir(exist_ok=True)
        (folder / "stat").write_text(f"{line}\n", encoding=ENCODING)

    def read_state(self, started: str, pid: int = STAT_PID) -> folder_owner.OwnerState:
        return folder_owner.read_owner_state(terminal_owner(folder_owner.ProcessMark(pid, started)))

    def test_a_stat_line_gives_the_parent_and_the_start_counted_from_boot(self) -> None:
        started = boot_ticks(BOOT_ID, STAT_START)

        self.write_stat("my (odd) prog", STAT_START)
        self.assertEqual(
            folder_owner._read_process_row(STAT_PID),
            folder_owner._ProcessRow(STAT_PARENT, started, "my (odd) prog"),
        )
        self.assertEqual(folder_owner.read_process_mark(STAT_PID), folder_owner.ProcessMark(STAT_PID, started))

    def test_owner_state_compares_the_boot_and_the_start_ticks(self) -> None:
        cases = [
            (boot_ticks(BOOT_ID, STAT_START), STAT_PID, folder_owner.OwnerState.ACTIVE),
            (boot_ticks(BOOT_ID, OTHER_START), STAT_PID, folder_owner.OwnerState.GONE),
            (boot_ticks(OTHER_BOOT_ID, STAT_START), STAT_PID, folder_owner.OwnerState.GONE),
            (boot_ticks(BOOT_ID, STAT_START), MISSING_PID, folder_owner.OwnerState.GONE),
        ]

        for started, pid, expected in cases:
            with self.subTest(started=started, pid=pid):
                self.assertEqual(self.read_state(started, pid), expected)

    def test_a_broken_mark_or_one_written_by_ps_is_unknown_even_when_its_process_is_gone(self) -> None:
        marks = [
            BROKEN_MARK,
            "",
            boot_ticks(BOOT_ID, STAT_START).replace("ticks", "tick"),
            boot_ticks(BOOT_ID.upper(), STAT_START),
            boot_ticks(BOOT_ID, f"{STAT_START}a"),
            PS_START,
        ]

        for started in marks:
            for pid in [STAT_PID, MISSING_PID]:
                with self.subTest(started=started, pid=pid):
                    self.assertEqual(self.read_state(started, pid), folder_owner.OwnerState.UNKNOWN)

    def test_a_mark_whose_number_names_no_single_process_is_unknown(self) -> None:
        """kill(2) reads 0 and negative numbers as process groups and Python refuses one past pid_t, so a damaged
        record's number must not read as an ended owner (review, 2026-12-29)."""
        started = boot_ticks(BOOT_ID, STAT_START)

        for pid in [0, -1, 2**31, 2**70]:
            with self.subTest(pid=pid):
                self.assertEqual(self.read_state(started, pid), folder_owner.OwnerState.UNKNOWN)

    def test_a_ps_reader_takes_only_ps_marks(self) -> None:
        ps_reader = patch.object(folder_owner, "_USES_PROC", False)

        with ps_reader:
            for started in [boot_ticks(BOOT_ID, STAT_START), BROKEN_MARK, "yesterday"]:
                with self.subTest(started=started):
                    self.assertEqual(self.read_state(started, os.getpid()), folder_owner.OwnerState.UNKNOWN)

    def test_a_process_hidden_from_proc_is_unknown_not_gone(self) -> None:
        started = boot_ticks(BOOT_ID, STAT_START)

        self.running[HIDDEN_PID] = PermissionError(HIDDEN_PID)
        for pid in [HIDDEN_PID, STAT_PID]:
            with self.subTest(pid=pid):
                (self.proc / str(STAT_PID) / "stat").unlink(missing_ok=True)
                self.assertEqual(self.read_state(started, pid), folder_owner.OwnerState.UNKNOWN)
        self.assertEqual(self.read_state(started, MISSING_PID), folder_owner.OwnerState.GONE)

    def test_a_stat_line_or_boot_id_it_cannot_read_is_unknown(self) -> None:
        started = boot_ticks(BOOT_ID, STAT_START)
        stat_lines = [
            f"{STAT_PID} (prog S {STAT_PARENT}",
            f"{STAT_PID} (prog) S {STAT_PARENT} 0",
            f"{STAT_PID} (prog) S {STAT_PARENT} {' '.join(['0'] * STAT_FILLER_COUNT)} x{STAT_START}",
        ]

        for line in stat_lines:
            with self.subTest(line=line):
                self.write_stat_line(line)
                self.assertEqual(self.read_state(started), folder_owner.OwnerState.UNKNOWN)
        (self.proc / str(STAT_PID) / "stat").unlink()
        (self.proc / str(STAT_PID) / "stat").mkdir()
        self.assertEqual(self.read_state(started), folder_owner.OwnerState.UNKNOWN)
        (self.proc / str(STAT_PID) / "stat").rmdir()
        self.write_stat(STAT_PROGRAM, STAT_START)
        for text in ["", "not-a-boot-id", BOOT_ID.upper()]:
            with self.subTest(boot_id=text):
                self.write_boot_id(text)
                self.assertEqual(self.read_state(started), folder_owner.OwnerState.UNKNOWN)
        self.write_boot_id_bytes(b"\xff\xfe")
        self.assertEqual(self.read_state(started), folder_owner.OwnerState.UNKNOWN)
        self.boot_id_file.unlink()
        folder_owner._read_boot_id.cache_clear()
        self.assertEqual(self.read_state(started), folder_owner.OwnerState.UNKNOWN)


class FolderOwnerCommandTest(unittest.TestCase):
    """The command line: show, claim, take, and hand-over."""

    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree = self.world.add_worktree("task-a")

    def test_owner_hands_the_folder_to_another_session(self) -> None:
        self.world.use_new_processes()
        self.world.write_owner(self.worktree, OWNER)
        result = self.world.run_folder_owner(OWNER, self.worktree, "hand-over", "--to", OTHER.app)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)
        self.assertEqual(self.world.read_owner(self.worktree)["method"], "handed-over")

    def test_the_start_of_an_id_hands_the_folder_to_the_one_session_it_names(self) -> None:
        """A handover that names a session by the start of its id records the whole id (2026-12-14: a recorded start
        matched no session, so the receiver could not clean up its own folder)."""
        start = WHOLE_ID_SESSION.cli[:8]

        self.world.write_owner(self.worktree, OWNER)
        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        handed = self.world.run_folder_owner(OWNER, self.worktree, "hand-over", "--to", start)

        self.assertEqual(handed.returncode, 0, handed.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), WHOLE_ID_SESSION.cli)

    def test_the_start_of_an_id_that_names_no_session_or_several_is_refused(self) -> None:
        start = WHOLE_ID_SESSION.cli[:8]

        self.world.write_owner(self.worktree, OWNER)
        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        self.world.write_transcript(make_twin_session_id(start))
        for named in (start, UNKNOWN_ID_START, start[:4]):
            with self.subTest(named=named):
                result = self.world.run_folder_owner(OWNER, self.worktree, "hand-over", "--to", named)

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_an_id_in_capitals_is_recorded_as_claude_code_writes_it_and_text_that_is_no_id_is_refused(self) -> None:
        """Text in a shape no session id takes, such as an Orca terminal handle, a session's title, or a made-up name,
        is refused, so a handover never leaves a record no session matches (review, 2026-12-14; follow-up of
        2026-12-08)."""
        start = WHOLE_ID_SESSION.cli[:8]

        self.world.write_owner(self.worktree, OWNER)
        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        for named in (
            "term_5e1c0a9b",
            WHOLE_ID_SESSION.cli.replace("-", ""),
            f" {start}",
            f"{start} ",
            "dev tab",
            f"dev tab ({start})",
            f"{start}…",
            "ttogallae-dev",
            "local_",
            "local_5e1c0a9b…",
            "local_*",
        ):
            with self.subTest(named=named):
                result = self.world.run_folder_owner(OWNER, self.worktree, "hand-over", "--to", named)

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)
        handed = self.world.run_folder_owner(OWNER, self.worktree, "hand-over", "--to", WHOLE_ID_SESSION.cli.upper())

        self.assertEqual(handed.returncode, 0, handed.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), WHOLE_ID_SESSION.cli)

    def test_take_refuses_a_made_up_name(self) -> None:
        """A name no session has would leave the folder with an owner no session is (follow-up of 2026-12-08)."""
        self.world.write_owner(self.worktree, OWNER)
        taken = self.world.run_folder_owner(THIRD, self.worktree, "take", "--from", "ttogallae-dev")

        self.assertNotEqual(taken.returncode, 0)
        self.assertIn("is not a session id", taken.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_take_names_the_owner_by_the_start_of_its_id(self) -> None:
        self.world.write_owner(self.worktree, WHOLE_ID_SESSION)
        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        taken = self.world.run_folder_owner(THIRD, self.worktree, "take", "--from", WHOLE_ID_SESSION.cli[:8])

        self.assertEqual(taken.returncode, 0, taken.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), THIRD.cli)

    def test_a_record_holding_the_start_of_an_id_belongs_to_the_session_it_names(self) -> None:
        """A record written before 2026-12-14 may hold only the first characters of the owner's id."""
        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        self.world.write_owner(self.worktree, Session(None, WHOLE_ID_SESSION.cli[:8], ""))
        claimed = self.world.run_folder_owner(WHOLE_ID_SESSION, self.worktree, "claim")
        shown = self.world.run_folder_owner(OTHER, self.worktree, "show")

        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        self.assertIn("already this session's", claimed.stdout)
        self.assertIn(WHOLE_ID_SESSION.cli, shown.stdout)

    def test_only_the_owner_hands_over(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        result = self.world.run_folder_owner(OTHER, self.worktree, "hand-over", "--to", OTHER.app)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_claim_takes_a_folder_without_an_owner_or_with_a_gone_one(self) -> None:
        first = self.world.run_folder_owner(OTHER, self.worktree, "claim")

        self.world.archive(OTHER)
        second = self.world.run_folder_owner(THIRD, self.worktree, "claim")

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), THIRD.cli)
        self.assertEqual(self.world.read_owner(self.worktree)["previous"]["appSession"], OTHER.app)

    def test_claim_refuses_a_folder_whose_owner_is_open(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        result = self.world.run_folder_owner(OTHER, self.worktree, "claim")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("take --from", result.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_take_needs_the_current_owner(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        wrong = self.world.run_folder_owner(THIRD, self.worktree, "take", "--from", OTHER.app)
        right = self.world.run_folder_owner(THIRD, self.worktree, "take", "--from", OWNER.app)

        self.assertNotEqual(wrong.returncode, 0)
        self.assertEqual(right.returncode, 0, right.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), THIRD.cli)

    def test_adopt_in_a_task_worktree_takes_the_folder(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        result = subprocess.run(
            [sys.executable, str(SCRIPTS_DIRECTORY / "session_writes.py"), "adopt", "--from", OWNER.app, "README.md"],
            cwd=self.worktree,
            env=self.world.environment(OTHER),
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_show_names_the_owner(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        result = self.world.run_folder_owner(OTHER, self.worktree, "show")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(OWNER.title, result.stdout)
        self.assertIn(OWNER.app, result.stdout)

    def test_a_command_line_it_does_not_take_is_refused(self) -> None:
        cases = [("take",), ("hand-over", "--to"), ("give",), ("show", "a", "b")]

        for arguments in cases:
            with self.subTest(arguments=arguments):
                result = self.world.run_folder_owner(OWNER, self.worktree, *arguments)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("usage", result.stderr)

    def test_outside_a_task_worktree_the_command_says_so(self) -> None:
        result = self.world.run_folder_owner(OWNER, self.world.original, "claim")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("task worktree", result.stderr)

    def test_owner_record_is_json_with_both_ids(self) -> None:
        self.world.run_folder_owner(OWNER, self.worktree, "claim")
        record = json.loads(self.world.owner_file(self.worktree).read_text(encoding=ENCODING))

        self.assertEqual(record["owner"]["appSession"], OWNER.app)
        self.assertEqual(record["owner"]["cliSession"], OWNER.cli)
        self.assertEqual(record["title"], OWNER.title)


if __name__ == "__main__":
    unittest.main()
