"""How long the own-lines diff takes on a large file a tool rewrote, the case that ran past the shell guard's limit.

On 2026-12-23 the shell guard refused a commit of two feedback record files a
tool had re-masked (8,326 changed lines, one in each of 4,163 records) on its
30-second timeout both times: listing the lines for the commit dialog spent
35 seconds in difflib, which compares every copy of a repeated line with every
other. These tests build files of the same shape and hold the work to a budget
far below that limit, counted in this process's processor time (and its
children's for the hook), so a loaded computer does not fail them.
"""

from __future__ import annotations

import difflib
import importlib.util
import json
import os
import random
import resource
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
OWN_LINES_SPECIFICATION = importlib.util.spec_from_file_location("own_lines", SCRIPTS_DIRECTORY / "own_lines.py")
assert OWN_LINES_SPECIFICATION is not None and OWN_LINES_SPECIFICATION.loader is not None
own_lines = importlib.util.module_from_spec(OWN_LINES_SPECIFICATION)
sys.modules[OWN_LINES_SPECIFICATION.name] = own_lines
OWN_LINES_SPECIFICATION.loader.exec_module(own_lines)

RECORD_COUNT = 2_800
OLD_MASK = "f144d58b5846"
NEW_MASK = "0123456789ab"
DIFF_SECONDS = 3.0
HOOK_SECONDS = 10.0
RECORDS_FILE = "feedback/2026-11.json"
SESSION_ID = "00000000-0000-4000-8000-000000000001"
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
RANDOM_SEED = 20261223
RANDOM_CASES = 300
RANDOM_OLD_TEXTS = "abcdefgh"
RANDOM_NEW_TEXTS = "abcdefghij"
CASCADE_LENGTH = 400
REVERSED_LENGTH = 3_000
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
        start = time.process_time()
        found = own_lines.list_foreign_lines(base, changed, base)
        seconds = time.process_time() - start

        self.assertEqual(len(found), 2 * RECORD_COUNT)
        self.assertLess(seconds, DIFF_SECONDS)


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
        start = time.process_time()
        opcodes = own_lines._diff_patience_opcodes(old, new)
        seconds = time.process_time() - start
        matched = sum(old_end - old_start for tag, old_start, old_end, _, _ in opcodes if tag == EQUAL_TAG)

        check_opcodes(self, old, new, opcodes)
        self.assertEqual(matched, 2 * CASCADE_LENGTH - 1)
        self.assertLess(seconds, DIFF_SECONDS)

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

        self.assertEqual(list_changes("mine\n", after, own.text), [("+", "theirs"), ("+", "theirs")])

    def test_own_changes_left_out_are_not_listed(self) -> None:
        foreign = own_lines.list_foreign_lines("a\nb\n", "a\nb\nmine 1\n", "a\nmine 1\nmine 2\n")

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

        self.assertNotEqual(own_lines.list_foreign_lines(base, staged, own.text), [])

    def test_readded_line_after_an_own_removal_is_listed(self) -> None:
        changes = list_changes("secret = 1\na\na\n", "a\na\nmine = 1\nsecret = 1\n", "a\na\nmine = 1\n")

        self.assertEqual(changes, [(own_lines.ChangeKind.ADDED.value, "secret = 1")])

    def test_removed_base_line_before_an_own_addition_is_listed(self) -> None:
        changes = list_changes("guard = True\na\na\n", "a\na\nguard = True\n", "guard = True\na\na\nguard = True\n")

        self.assertEqual(changes, [(own_lines.ChangeKind.REMOVED.value, "guard = True")])


def check_listing(test: unittest.TestCase, base: str, staged: str) -> None:
    """With no own changes, every line staged has more or fewer copies of than base is listed."""
    foreign = own_lines.list_foreign_lines(base, staged, base)
    added = Counter(line.text for line in foreign if line.kind == own_lines.ChangeKind.ADDED)
    removed = Counter(line.text for line in foreign if line.kind == own_lines.ChangeKind.REMOVED)
    base_counts = Counter(base.splitlines())
    staged_counts = Counter(staged.splitlines())

    test.assertFalse(staged_counts - base_counts - added)
    test.assertFalse(base_counts - staged_counts - removed)


def list_changes(base: str, staged: str, own: str) -> list[tuple[str, str]]:
    """The listed changes as their sign and text."""
    return [(line.kind.value, line.text) for line in own_lines.list_foreign_lines(base, staged, own)]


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
        hook_output, seconds = time_records_dialog()
        reason = hook_output["permissionDecisionReason"]

        self.assertEqual(hook_output["permissionDecision"], "ask")
        self.assertIn(f"{RECORDS_FILE}:", reason)
        self.assertIn(f'maskVersion": "{NEW_MASK}"', reason)
        self.assertIn(f"그 밖에 {2 * RECORD_COUNT - SHOWN_DIALOG_LINES}줄", reason)
        self.assertLess(seconds, HOOK_SECONDS)


def time_records_dialog() -> tuple[dict[str, str], float]:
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


def time_shell_guard(repository: Path, environment: dict[str, str]) -> tuple[dict[str, str], float]:
    """The guard's answer and the processor time it took, counted for its own process so load does not count."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    hook_output = run_shell_guard(repository, environment)[HOOK_OUTPUT_KEY]
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    seconds = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)

    return hook_output, seconds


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
    payload = {
        "session_id": SESSION_ID,
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "test"},
        "cwd": str(repository),
    }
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
