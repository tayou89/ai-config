"""How long the own-lines diff takes on a large file a tool rewrote, the case that ran past the shell guard's limit.

On 2026-12-23 the shell guard refused a commit of two feedback record files a
tool had re-masked (8,326 changed lines, one in each of 4,163 records) on its
30-second timeout both times: listing the lines for the commit dialog spent
35 seconds in difflib, which compares every copy of a repeated line with every
other. These tests build files of the same shape and hold the work to a budget
far below that limit, counted in this process's processor time (and its
children's for the hook) and scaled to the computer's speed (time_budget.py),
so neither a loaded computer nor a slower one fails them.
"""

from __future__ import annotations

import difflib
import json
import os
import random
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from functools import partial
from pathlib import Path
from unittest import mock

import time_budget

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

import own_lines

RECORD_COUNT = 2_800
OLD_MASK = "f144d58b5846"
NEW_MASK = "0123456789ab"
DIFF_SECONDS = 3.0
HOOK_SECONDS = 10.0
RECORDS_FILE = "feedback/2026-11.json"
SESSION_ID = "00000000-0000-4000-8000-000000000001"
GUARD_CALL_ID = "toolu_guard_call"
CALL_TRANSCRIPT_NAME = "call-transcript.jsonl"
HOOK_OUTPUT_KEY = "hookSpecificOutput"
SHOWN_DIALOG_LINES = 8
GIT_VARIABLE_PREFIX = "GIT_"
SESSION_VARIABLES = ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "ORCA_WORKTREE_ID")
DEFAULT_BRANCH = "main"
SANDBOX_FOLDERS = {
    "config": "CLAUDE_CONFIG_DIR",
    "gh": "GH_CONFIG_DIR",
    "xdg": "XDG_CONFIG_HOME",
    "data": "XDG_DATA_HOME",
}
EQUAL_TAG = "equal"
KINDS = ("input", "answer")
CATEGORIES = ("question", "new_request", "correction", "approval", "other")
CONFIDENCES = ("high", "medium", "low")
MATCHED_RECORD_COUNT = 200
# The most of these records a file can hold under 1 MiB, above which a command's snapshot only names the file; the
# follow-up of 2026-12-23 measured 400 of them at 15 seconds with difflib
OWN_RECORD_COUNT = 2_000
OTHER_SESSION_LINE = "a line another session wrote\n"
OWN_LINE = "a line this session wrote\n"
CLASHING_HASH_MODULUS = 7
PRE_TOOL_USE_EVENT = "PreToolUse"
POST_TOOL_USE_EVENT = "PostToolUse"
RECORD_TOOL_USE = "call-remask"
# A session appending to the records file and committing every few writes; main took 19.6 seconds on it (code review,
# 2026-12-23)
HISTORY_WRITE_COUNT = 40
HISTORY_COMMIT_EVERY = 4
# The judgment and listing take 1.3 seconds on Python 3.9 on the reference computer (2026-12-23); 6 seconds held the
# pull-request check's runner at 2.8 times that, which time_budget.py now allows for itself
HISTORY_SECONDS = 3.0
# A commit in the same second as the write that follows it reads as made after the write, since commit times count
# whole seconds; the seed commit is dated well before
EARLIER_COMMIT_DATE = "2026-01-01T00:00:00+0000"
EARLIER_COMMIT_DATES = {"GIT_AUTHOR_DATE": EARLIER_COMMIT_DATE, "GIT_COMMITTER_DATE": EARLIER_COMMIT_DATE}
RANDOM_SEED = 20261223
RANDOM_CASES = 300
RANDOM_OLD_TEXTS = "abcdefgh"
RANDOM_NEW_TEXTS = "abcdefghij"
CASCADE_LENGTH = 400
REVERSED_LENGTH = 3_000
# Past the pairs of equal lines a stretch may have and still go to difflib, so the hashed search runs
HASHED_REVERSED_LENGTH = 20_500
REPLACE_TAG = "replace"
DELETE_TAG = "delete"
INSERT_TAG = "insert"
EXPECTED_TAGS = {
    (True, True, True): EQUAL_TAG,
    (True, True, False): REPLACE_TAG,
    (True, False, False): DELETE_TAG,
    (False, True, False): INSERT_TAG,
}


def make_records(mask: str, count: int = RECORD_COUNT) -> str:
    """A feedback file as the vault keeps it: records whose lines repeat across records but for a few unique ones."""
    records = "".join(make_record(mask, index) for index in range(count))

    return '{\n "messages": [\n' + records + " ]\n}\n"


def make_record(mask: str, index: int) -> str:
    lines = [
        "  {\n",
        f'   "id": "record-{index:06d}",\n',
        f'   "time": "2026-11-01T00:00:{index:06d}+09:00",\n',
        '   "project": "ai-config",\n',
        '   "source": "user",\n',
        f'   "kind": "{KINDS[index % len(KINDS)]}",\n',
        f'   "category": "{CATEGORIES[index % len(CATEGORIES)]}",\n',
        '   "via": "model",\n',
        '   "themeId": "",\n',
        '   "summary": "",\n',
        '   "quote": "",\n',
        f'   "confidence": "{CONFIDENCES[index % len(CONFIDENCES)]}",\n',
        '   "recordedIn": [\n',
        '    "memory"\n',
        "   ],\n",
        '   "answersQuestion": false,\n',
        f'   "presentationId": "presentation-{index:06d}",\n',
        '   "taskSessionId": "",\n',
        '   "guideVersion": "2026-12-21.2",\n',
        '   "filterVersion": "2026-12-21.4",\n',
        f'   "maskVersion": "{mask}"\n',
        "  },\n",
    ]

    return "".join(lines)


class RecordFileDiffTest(unittest.TestCase):
    def test_listing_every_rewritten_record_stays_within_budget(self) -> None:
        base = make_records(OLD_MASK)
        changed = make_records(NEW_MASK)
        listing = partial(own_lines.list_foreign_lines, base, changed, own_lines.make_base_content(base))
        found = time_budget.run_within_processor_budget(self, listing, DIFF_SECONDS)

        self.assertEqual(len(found), 2 * RECORD_COUNT)


class DiffOpcodesTest(unittest.TestCase):
    """The quick search for difflib's blocks gives difflib's own opcodes, so whose line a line is stays as it was."""

    def test_opcodes_match_difflib(self) -> None:
        for old, new in make_random_cases():
            with self.subTest(old=old, new=new):
                check_difflib_opcodes(self, old, new)

    def test_opcodes_match_difflib_when_every_stretch_is_hashed(self) -> None:
        with mock.patch.object(own_lines, "_DIFFLIB_WORK_LIMIT", 0):
            for old, new in make_random_cases():
                with self.subTest(old=old, new=new):
                    check_difflib_opcodes(self, old, new)

    def test_hash_clashes_keep_difflib_opcodes(self) -> None:
        with mock.patch.multiple(own_lines, _DIFFLIB_WORK_LIMIT=0, _HASH_MODULUS=CLASHING_HASH_MODULUS):
            for old, new in make_random_cases():
                with self.subTest(old=old, new=new):
                    check_difflib_opcodes(self, old, new)

    def test_record_rewrite_matches_difflib(self) -> None:
        old = make_records(OLD_MASK, MATCHED_RECORD_COUNT).splitlines(keepends=True)
        new = make_records(NEW_MASK, MATCHED_RECORD_COUNT).splitlines(keepends=True)

        check_difflib_opcodes(self, old, new)

    def test_lines_unique_one_split_at_a_time_stay_within_budget(self) -> None:
        old = make_cascade_lines("old\n")
        new = make_cascade_lines("new\n")
        diff = partial(own_lines._diff_opcodes, old, new)
        opcodes = time_budget.run_within_processor_budget(self, diff, DIFF_SECONDS)

        check_opcodes(self, old, new, opcodes)

    def test_reversed_lines_stay_within_budget(self) -> None:
        old = [f"line {index}\n" for index in range(HASHED_REVERSED_LENGTH)]
        diff = partial(own_lines._diff_opcodes, old, old[::-1])
        opcodes = time_budget.run_within_processor_budget(self, diff, DIFF_SECONDS)

        check_opcodes(self, old, old[::-1], opcodes)


class OwnRecordsCostTest(unittest.TestCase):
    """Own lines and the listing for the largest records file whose writes this session's record keeps."""

    def test_own_rewrite_stays_within_budget(self) -> None:
        base = make_records(OLD_MASK, OWN_RECORD_COUNT)
        rewritten = make_records(NEW_MASK, OWN_RECORD_COUNT)
        staged = rewritten + OTHER_SESSION_LINE
        history = own_lines.FileHistory(base, (own_lines.RecordedWrite(base, rewritten, False),), staged)
        own, foreign = run_judgment_within_budget(self, base, staged, history, DIFF_SECONDS)

        self.assertEqual((own.text, own.entangled, own.contested), (rewritten, (), ()))
        self.assertEqual(
            [(line.kind, line.text) for line in foreign],
            [(own_lines.ChangeKind.ADDED, OTHER_SESSION_LINE.rstrip("\n"))],
        )

    def test_own_line_after_another_session_rewrite_stays_within_budget(self) -> None:
        base = make_records(OLD_MASK, OWN_RECORD_COUNT)
        rewritten = make_records(NEW_MASK, OWN_RECORD_COUNT)
        staged = rewritten + OWN_LINE
        history = own_lines.FileHistory(rewritten, (own_lines.RecordedWrite(rewritten, staged, False),), staged)
        own, foreign = run_judgment_within_budget(self, base, staged, history, DIFF_SECONDS)

        self.assertEqual((own.text, own.entangled, own.contested), (base + OWN_LINE, (), ()))
        self.assertEqual(len(foreign), 2 * OWN_RECORD_COUNT)

    def test_another_session_rewrite_after_an_own_line_stays_within_budget(self) -> None:
        base = make_records(OLD_MASK, OWN_RECORD_COUNT)
        rewritten = make_records(NEW_MASK, OWN_RECORD_COUNT)
        history = own_lines.FileHistory(
            base, (own_lines.RecordedWrite(base, base + OWN_LINE, False),), rewritten + OWN_LINE
        )
        own, foreign = run_judgment_within_budget(self, base, history.working_tree, history, DIFF_SECONDS)

        self.assertEqual((own.text, own.entangled, own.contested), (base + OWN_LINE, (), ()))
        self.assertEqual(len(foreign), 2 * OWN_RECORD_COUNT)

    def test_appending_history_with_commits_stays_within_budget(self) -> None:
        versions = [make_records(OLD_MASK, OWN_RECORD_COUNT)]

        for index in range(HISTORY_WRITE_COUNT):
            versions.append(versions[-1] + f"line {index}\n")
        writes = tuple(own_lines.RecordedWrite(before, after, False) for before, after in zip(versions, versions[1:]))
        points = tuple(
            own_lines.CommitPoint(count, versions[count], versions[count - HISTORY_COMMIT_EVERY], versions[count])
            for count in range(HISTORY_COMMIT_EVERY, HISTORY_WRITE_COUNT + 1, HISTORY_COMMIT_EVERY)
        )
        history = own_lines.FileHistory(versions[0], writes, versions[-1], frozenset(), points)
        own, foreign = run_judgment_within_budget(self, versions[-1], versions[-1], history, HISTORY_SECONDS)

        self.assertEqual((own.text, own.entangled, own.contested, foreign), (versions[-1], (), (), []))


class PatienceOpcodesTest(unittest.TestCase):
    def test_opcodes_cover_both_sides_in_difflib_form(self) -> None:
        generator = random.Random(RANDOM_SEED)
        cases = [([], []), ([], ["a\n"]), (["a\n"], []), (["a\n", "b\n"], ["a\n", "b\n"]), (["a\n"] * 5, ["a\n"] * 3)]

        for _ in range(RANDOM_CASES):
            old = [generator.choice(RANDOM_OLD_TEXTS) for _ in range(generator.randrange(0, 40))]
            new = [generator.choice(RANDOM_NEW_TEXTS) for _ in range(generator.randrange(0, 40))]

            cases.append((old, new))
        for old, new in cases:
            with self.subTest(old=old, new=new):
                check_opcodes(self, old, new, own_lines._diff_patience_opcodes(old, new))

    def test_record_rewrite_matches_difflib(self) -> None:
        old = make_records(OLD_MASK, MATCHED_RECORD_COUNT).splitlines(keepends=True)
        new = make_records(NEW_MASK, MATCHED_RECORD_COUNT).splitlines(keepends=True)
        expected = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()

        self.assertEqual(own_lines._diff_patience_opcodes(old, new), expected)

    def test_lines_unique_one_split_at_a_time_stay_within_budget(self) -> None:
        """Each split leaves one more line unique, the case a split without a depth limit counts over and over."""
        old = make_cascade_lines("old\n")
        new = make_cascade_lines("new\n")
        patience = partial(own_lines._diff_patience_opcodes, old, new)
        opcodes = time_budget.run_within_processor_budget(self, patience, DIFF_SECONDS)
        matched = sum(old_end - old_start for tag, old_start, old_end, _, _ in opcodes if tag == EQUAL_TAG)

        check_opcodes(self, old, new, opcodes)
        self.assertEqual(matched, 2 * CASCADE_LENGTH - 1)

    def test_reversed_lines_give_valid_opcodes(self) -> None:
        old = [f"line {index}\n" for index in range(REVERSED_LENGTH)]

        check_opcodes(self, old, old[::-1], own_lines._diff_patience_opcodes(old, old[::-1]))


class ForeignListingTest(unittest.TestCase):
    """The quick diff lists only a file the session has no stored write of, where pairing decides nothing; with own
    changes the listing keeps difflib's pairing, since the quick one hid other sessions' lines there (reviews of the
    plan, 2026-12-23)."""

    def test_listing_without_own_changes_holds_every_changed_line(self) -> None:
        generator = random.Random(RANDOM_SEED)

        for _ in range(RANDOM_CASES):
            base = "".join(f"{generator.choice(RANDOM_OLD_TEXTS)}\n" for _ in range(generator.randrange(0, 40)))
            staged = "".join(f"{generator.choice(RANDOM_NEW_TEXTS)}\n" for _ in range(generator.randrange(0, 40)))

            with self.subTest(base=base, staged=staged):
                check_listing(self, base, staged)

    def test_line_ends_alone_are_listed(self) -> None:
        self.assertEqual(list_changes("a\n", "a", "a\n"), [("-", "a"), ("+", "a")])
        self.assertEqual(list_changes("a\r\n", "a\n", "a\r\n"), [("-", "a\r"), ("+", "a")])

    def test_moving_a_line_past_others_lines_keeps_them_listed(self) -> None:
        before = "theirs\ntheirs\nmine\n"
        after = "mine\ntheirs\ntheirs\n"
        history = own_lines.FileHistory(before, (own_lines.RecordedWrite(before, after, False),), after)
        own = own_lines.build_own_content("mine\n", history)

        foreign = own_lines.list_foreign_lines("mine\n", after, own)

        self.assertEqual([(line.kind.value, line.text) for line in foreign], [("+", "theirs"), ("+", "theirs")])

    def test_own_changes_left_out_are_not_listed(self) -> None:
        foreign = own_lines.list_foreign_lines("a\nb\n", "a\nb\nmine 1\n", make_own("a\nmine 1\nmine 2\n"))

        self.assertEqual(foreign, [])

    def test_moving_base_lines_lists_only_their_line(self) -> None:
        changes = list_changes("a\na\nmine\n", "mine\na\na\ntheirs\n", "mine\na\na\n")

        self.assertEqual(changes, [(own_lines.ChangeKind.ADDED.value, "theirs")])

    def test_reordering_lines_after_an_own_move_is_listed(self) -> None:
        base = "a\na\nb\nb\nu\n"
        own_after = "u\na\na\nb\nb\n"
        staged = "u\nb\nb\na\na\n"
        history = own_lines.FileHistory(base, (own_lines.RecordedWrite(base, own_after, False),), staged)
        own = own_lines.build_own_content(base, history)

        self.assertNotEqual(own_lines.list_foreign_lines(base, staged, own), [])

    def test_readded_line_after_an_own_removal_is_listed(self) -> None:
        changes = list_changes("secret = 1\na\na\n", "a\na\nmine = 1\nsecret = 1\n", "a\na\nmine = 1\n")

        self.assertEqual(changes, [(own_lines.ChangeKind.ADDED.value, "secret = 1")])

    def test_removed_base_line_before_an_own_addition_is_listed(self) -> None:
        changes = list_changes("guard = True\na\na\n", "a\na\nguard = True\n", "guard = True\na\na\nguard = True\n")

        self.assertEqual(changes, [(own_lines.ChangeKind.REMOVED.value, "guard = True")])


def judge_and_list(
    base: str, staged: str, history: own_lines.FileHistory
) -> tuple[own_lines.OwnCommitContent, list[own_lines.ForeignLine]]:
    """The own-line judgment and the listing it feeds, the work a commit of the file does."""
    own = own_lines.build_own_content(base, history)

    return own, own_lines.list_foreign_lines(base, staged, own)


def run_judgment_within_budget(
    test: unittest.TestCase, base: str, staged: str, history: own_lines.FileHistory, seconds: float
) -> tuple[own_lines.OwnCommitContent, list[own_lines.ForeignLine]]:
    """The judgment and listing once their processor time kept within the budget; judge_and_list is looked up at
    each call, so a test can slow it down on purpose."""
    return time_budget.run_within_processor_budget(test, partial(judge_and_list, base, staged, history), seconds)


def make_random_cases() -> list[tuple[list[str], list[str]]]:
    """Short line lists of few texts, where equal lines repeat and the leftmost longest block decides the pairing."""
    generator = random.Random(RANDOM_SEED)
    cases = [([], []), ([], ["a\n"]), (["a\n"], []), (["a\n", "b\n"], ["a\n", "b\n"]), (["a\n"] * 5, ["a\n"] * 3)]

    for _ in range(RANDOM_CASES):
        old = [f"{generator.choice(RANDOM_OLD_TEXTS[:3])}\n" for _ in range(generator.randrange(0, 60))]
        new = [f"{generator.choice(RANDOM_NEW_TEXTS[:4])}\n" for _ in range(generator.randrange(0, 60))]

        cases.append((old, new))
    return cases


def check_difflib_opcodes(test: unittest.TestCase, old: list[str], new: list[str]) -> None:
    test.assertEqual(own_lines._diff_opcodes(old, new), make_difflib_opcodes(old, new))


def make_difflib_opcodes(old: list[str], new: list[str]) -> list[tuple[str, int, int, int, int]]:
    """The opcodes own_lines took from difflib before 2026-12-23: SequenceMatcher on what lies between the common
    prefix and suffix, which pair equal lines as this repository's records were judged with."""
    limit = min(len(old), len(new))
    prefix = next((index for index in range(limit) if old[index] != new[index]), limit)
    suffix = next((index for index in range(limit - prefix) if old[-1 - index] != new[-1 - index]), limit - prefix)
    matcher = difflib.SequenceMatcher(
        None, old[prefix : len(old) - suffix], new[prefix : len(new) - suffix], autojunk=False
    )
    middle = [
        (tag, old_start + prefix, old_end + prefix, new_start + prefix, new_end + prefix)
        for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes()
    ]
    head = [(EQUAL_TAG, 0, prefix, 0, prefix)] if prefix else []
    tail = [(EQUAL_TAG, len(old) - suffix, len(old), len(new) - suffix, len(new))] if suffix else []

    return head + middle + tail


def check_listing(test: unittest.TestCase, base: str, staged: str) -> None:
    """With no own changes, every line staged has more or fewer copies of than base is listed."""
    foreign = own_lines.list_foreign_lines(base, staged, own_lines.make_base_content(base))
    added = Counter(line.text for line in foreign if line.kind == own_lines.ChangeKind.ADDED)
    removed = Counter(line.text for line in foreign if line.kind == own_lines.ChangeKind.REMOVED)
    base_counts = Counter(base.splitlines())
    staged_counts = Counter(staged.splitlines())

    test.assertFalse(staged_counts - base_counts - added)
    test.assertFalse(base_counts - staged_counts - removed)


def list_changes(base: str, staged: str, own: str) -> list[tuple[str, str]]:
    """The listed changes as their sign and text, for own content with no change that may be another session's."""
    return [(line.kind.value, line.text) for line in own_lines.list_foreign_lines(base, staged, make_own(own))]


def make_own(text: str) -> own_lines.OwnCommitContent:
    return own_lines.OwnCommitContent(text, (), ())


def check_opcodes(
    test: unittest.TestCase,
    old: list[str],
    new: list[str],
    opcodes: list[tuple[str, int, int, int, int]],
) -> None:
    """Opcodes in difflib's form: they follow each other over both sides, no two equal runs touch, an equal run holds
    equal lines, and each change tag says what its spans hold."""
    old_position = new_position = 0
    previous = ""

    for tag, old_start, old_end, new_start, new_end in opcodes:
        test.assertEqual((old_start, new_start), (old_position, new_position))
        test.assertEqual(tag, EXPECTED_TAGS[(old_end > old_start, new_end > new_start, tag == EQUAL_TAG)])
        test.assertFalse(tag == previous == EQUAL_TAG)
        test.assertTrue(tag != EQUAL_TAG or old[old_start:old_end] == new[new_start:new_end])
        old_position, new_position, previous = old_end, new_end, tag
    test.assertEqual((old_position, new_position), (len(old), len(new)))


def make_cascade_lines(separator: str) -> list[str]:
    """Lines where only the last number occurs once on each side until each split peels one pair off, with a
    differing line between pairs so trimming never takes the rest at once."""
    pairs = [line for step in range(1, CASCADE_LENGTH) for line in (separator, f"{step}\n", f"{step - 1}\n")]

    return [separator, "0\n", *pairs, separator]


class ShellGuardDialogTest(unittest.TestCase):
    """The guard builds the --include-unrecorded dialog for a large tool rewrite well inside its 30-second limit."""

    def test_dialog_for_a_rewritten_records_file_stays_within_budget(self) -> None:
        hook_output = time_budget.run_within_budget(self, time_records_dialog, HOOK_SECONDS)
        reason = hook_output["permissionDecisionReason"]

        self.assertEqual(hook_output["permissionDecision"], "ask")
        self.assertIn(f"{RECORDS_FILE}:", reason)
        self.assertIn(f'maskVersion": "{NEW_MASK}"', reason)
        self.assertIn(f"그 밖에 {2 * RECORD_COUNT - SHOWN_DIALOG_LINES}줄", reason)


class OwnRecordsDialogTest(unittest.TestCase):
    """The guard tells this session's rewrite of the largest kept records file from another session's line in time."""

    def test_dialog_lists_only_the_other_session_line_within_budget(self) -> None:
        hook_output = time_budget.run_within_budget(self, time_own_records_dialog, HOOK_SECONDS)
        reason = hook_output["permissionDecisionReason"]

        self.assertEqual(hook_output["permissionDecision"], "ask")
        self.assertIn(OTHER_SESSION_LINE.rstrip("\n"), reason)
        self.assertNotIn(f'maskVersion": "{NEW_MASK}"', reason)

    def test_dialog_lists_a_line_the_rewrite_moved_past_the_records(self) -> None:
        dialog = partial(time_own_records_dialog, is_moving=True)
        hook_output = time_budget.run_within_budget(self, dialog, HOOK_SECONDS)
        reason = hook_output["permissionDecisionReason"]

        self.assertEqual(hook_output["permissionDecision"], "ask")
        self.assertIn(OTHER_SESSION_LINE.rstrip("\n"), reason)


def time_own_records_dialog(is_moving: bool = False) -> time_budget.Measurement[dict[str, str]]:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        environment = make_environment(root)
        repository = seed_own_rewrite_repository(root, environment, is_moving)

        return time_shell_guard(repository, environment)


def seed_own_rewrite_repository(root: Path, environment: dict[str, str], is_moving: bool) -> Path:
    """A committed records file this session rewrote through a recorded command, with a line another session added:
    after the rewrite, or before it at the top, where the rewrite moved it to the end."""
    repository = root / "vault"
    records_path = repository / RECORDS_FILE
    git_steps = (["init", "-q", "-b", DEFAULT_BRANCH], ["add", "-A"], ["commit", "-q", "-m", "records"])

    records_path.parent.mkdir(parents=True)
    records_path.write_text(make_records(OLD_MASK, OWN_RECORD_COUNT))
    for arguments in git_steps:
        subprocess.run(
            ["git", "-C", str(repository), *arguments], env={**environment, **EARLIER_COMMIT_DATES}, check=True
        )
    if is_moving:
        records_path.write_text(OTHER_SESSION_LINE + make_records(OLD_MASK, OWN_RECORD_COUNT))
    run_record_hook(repository, environment, PRE_TOOL_USE_EVENT)
    records_path.write_text(make_records(NEW_MASK, OWN_RECORD_COUNT) + (OTHER_SESSION_LINE if is_moving else ""))
    run_record_hook(repository, environment, POST_TOOL_USE_EVENT)
    if not is_moving:
        with records_path.open("a") as records_file:
            records_file.write(OTHER_SESSION_LINE)
    return repository


def run_record_hook(repository: Path, environment: dict[str, str], event: str) -> None:
    """The write-record hook's run around this session's command that rewrites the records file."""
    payload = {
        "session_id": SESSION_ID,
        "hook_event_name": event,
        "tool_use_id": RECORD_TOOL_USE,
        "tool_name": "Bash",
        "tool_input": {"command": f"python3 remask.py {RECORDS_FILE}"},
        "cwd": str(repository),
        **({"tool_response": {}} if event == POST_TOOL_USE_EVENT else {}),
    }

    subprocess.run(
        [sys.executable, str(SCRIPTS_DIRECTORY / "session-writes-hook.py")],
        input=json.dumps(payload),
        env=environment,
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    )


def time_records_dialog() -> time_budget.Measurement[dict[str, str]]:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        environment = make_environment(root)
        repository = seed_records_repository(root, environment)

        return time_shell_guard(repository, environment)


def seed_records_repository(root: Path, environment: dict[str, str]) -> Path:
    """A repository holding a committed records file that a tool has since rewritten, as the vault's was."""
    repository = root / "vault"
    records_path = repository / RECORDS_FILE
    git_steps = (["init", "-q", "-b", DEFAULT_BRANCH], ["add", "-A"], ["commit", "-q", "-m", "records"])

    records_path.parent.mkdir(parents=True)
    records_path.write_text(make_records(OLD_MASK))
    for arguments in git_steps:
        subprocess.run(["git", "-C", str(repository), *arguments], env=environment, check=True)
    records_path.write_text(make_records(NEW_MASK))
    return repository


def time_shell_guard(repository: Path, environment: dict[str, str]) -> time_budget.Measurement[dict[str, str]]:
    """The guard's answer and the processor time it took, counted for its own process so load does not count."""
    return time_budget.measure_children_processor_time(partial(read_shell_guard_answer, repository, environment))


def read_shell_guard_answer(repository: Path, environment: dict[str, str]) -> dict[str, str]:
    return run_shell_guard(repository, environment)[HOOK_OUTPUT_KEY]


def make_environment(root: Path) -> dict[str, str]:
    """This process's environment without its Git and session settings, with every folder the guard and Git read
    moved under root."""
    git_config = root / "gitconfig"
    folders = {variable: root / name for name, variable in SANDBOX_FOLDERS.items()}
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(GIT_VARIABLE_PREFIX) and name not in SESSION_VARIABLES
    }
    overrides = {
        **{variable: str(folder) for variable, folder in folders.items()},
        "GIT_CONFIG_GLOBAL": str(git_config),
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    for folder in folders.values():
        folder.mkdir()
    git_config.write_text("[user]\n\tname = test\n\temail = test@example.com\n")
    return {**inherited, **overrides}


def run_shell_guard(repository: Path, environment: dict[str, str]) -> dict[str, dict[str, str]]:
    command = f"cd {shlex.quote(str(repository))} && python3 ~/.claude/scripts/claude-commit.py --include-unrecorded {RECORDS_FILE} 'Fix: remask records' {RECORDS_FILE}"
    transcript = repository.parent / CALL_TRANSCRIPT_NAME
    payload = {
        "session_id": SESSION_ID,
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "test"},
        "cwd": str(repository),
        "tool_use_id": GUARD_CALL_ID,
        "transcript_path": str(transcript),
    }

    transcript.touch()
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIRECTORY / "shell-guard-hook.py")],
        input=json.dumps(payload),
        env=environment,
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    )
    output: dict[str, dict[str, str]] = json.loads(result.stdout)

    return output


if __name__ == "__main__":
    unittest.main()
