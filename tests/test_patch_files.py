#!/usr/bin/env python3
"""Tests for scripts/patch_files.py and the patch reading of shell lines: which files a Codex patch changes.

The expected results follow Codex 0.163.0's own apply_patch program, run on each patch in an empty folder holding
a.txt, b.txt, and sub/c.txt on 2026-12-01: a patch it refuses raises here, and one it reads names the same files,
also when applying it then fails because a file lacks the lines it changes, since the checks judge what a patch would
write before it runs. The one difference on purpose is a patch naming another environment, which Codex's program
applies here and these checks refuse, since they cannot tell where its files are.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
WORK_DIRECTORY = "/w"
NO_CONFIG_DIRECTORY = Path("/nonexistent-claude-config")

if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from command_calls import expand_calls
from command_reading import RUN_TIME_FOLDER
from patch_files import PATCH_PROGRAMS, PATCH_TOOL, PatchError, PatchFileKind, ShellPatch, read_patch, read_shell_patch
from shell_command import CommandCall, expand_shell_command
from tool_calls import list_written_files

ADD = PatchFileKind.ADD
DELETE = PatchFileKind.DELETE
UPDATE = PatchFileKind.UPDATE
ADD_NEW = "*** Begin Patch\n*** Add File: new.txt\n+hello\n*** End Patch"
MIXED_PATCH = (
    "*** Begin Patch\n*** Add File: sub/new.txt\n+a\n*** Update File: sub/c.txt\n@@\n-one\n+ONE\n"
    "*** Delete File: b.txt\n*** End Patch"
)
FileShape = tuple[PatchFileKind, str, "str | None"]
READ_PATCHES: tuple[tuple[str, list[FileShape]], ...] = (
    (ADD_NEW, [(ADD, "new.txt", None)]),
    (ADD_NEW + "\n\n\n", [(ADD, "new.txt", None)]),
    ("  " + ADD_NEW + "  ", [(ADD, "new.txt", None)]),
    ("*** Begin Patch\r\n*** Add File: new.txt\r\n+hello\r\n*** End Patch\r\n", [(ADD, "new.txt", None)]),
    ("<<'EOF'\n" + ADD_NEW + "\nEOF", [(ADD, "new.txt", None)]),
    ("<<EOF\n" + ADD_NEW + "\nEOF\n", [(ADD, "new.txt", None)]),
    ("*** Begin Patch\n*** Add File: new.txt\n*** End Patch", [(ADD, "new.txt", None)]),
    ("*** Begin Patch\n*** Update File: a.txt\n@@\n-two\n+TWO\n*** End Patch", [(UPDATE, "a.txt", None)]),
    ("*** Begin Patch\n*** Update File: a.txt\n-two\n+TWO\n*** End Patch", [(UPDATE, "a.txt", None)]),
    (
        "*** Begin Patch\n*** Update File: a.txt\n*** Move to: moved.txt\n@@\n-two\n+TWO\n*** End Patch",
        [(UPDATE, "a.txt", "moved.txt")],
    ),
    ("*** Begin Patch\n*** Delete File: b.txt\n*** End Patch", [(DELETE, "b.txt", None)]),
    (
        "*** Begin Patch\n*** Delete File: b.txt\n*** Add File: b.txt\n+x\n*** End Patch",
        [(DELETE, "b.txt", None), (ADD, "b.txt", None)],
    ),
    (
        "*** Begin Patch\n*** Update File: a.txt\n@@\n three\n+four\n*** End of File\n\n*** End Patch",
        [(UPDATE, "a.txt", None)],
    ),
    (
        "*** Begin Patch\n*** Update File: a.txt\n@@ one\n-two\n+2\n@@ two\n-three\n+3\n*** End Patch",
        [(UPDATE, "a.txt", None)],
    ),
    ("*** Begin Patch\n*** Update File: a.txt\n\n-two\n+TWO\n*** End Patch", [(UPDATE, "a.txt", None)]),
    ("*** Begin Patch\n*** Update File: a.txt\n*** End of File\n-two\n+TWO\n*** End Patch", [(UPDATE, "a.txt", None)]),
    ("*** Begin Patch\n*** Update File: a.txt\n-two\n+TWO\n*** End Patch\r", [(UPDATE, "a.txt", None)]),
    ("<<'EOF'\n*** Begin Patch\n*** Update File: a.txt\n-two\n+TWO\n*** End Patch\nXEOF", [(UPDATE, "a.txt", None)]),
    (MIXED_PATCH, [(ADD, "sub/new.txt", None), (UPDATE, "sub/c.txt", None), (DELETE, "b.txt", None)]),
    ("*** Begin Patch\n*** End Patch", []),
)
REFUSED_PATCHES = (
    ("*** Begin Patch\n*** Update File: a.txt\n*** Move to: moved.txt\n*** End Patch", "is empty"),
    ("*** Begin Patch\n*** Update File: a.txt\n*** End Patch", "is empty"),
    ("*** Begin Patch\n*** Update File: a.txt\n@@\n three\n+four\n*** End of File\n+bad\n*** End Patch", "@@"),
    ("*** Begin Patch\n*** Update File: a.txt\n@@\n@@\n-two\n*** End Patch", "Unexpected line"),
    ("*** Begin Patch\n*** Add File: new.txt\nhello\n*** End Patch", "not a valid hunk header"),
    (ADD_NEW + "\nmore", "last line"),
    ("\x1c" + ADD_NEW, "first line"),
    ("*** Begin Patch\n*** Update File: a.txt\n-two\n+TWO\nbad line\n*** End Patch", "@@"),
    ("*** Begin Patch\n*** Update File: a.txt\nbad line\n*** End Patch", "Unexpected line"),
    ("*** Begin Patch\n*** Update File: a.txt\n@@\n*** End of File\n*** End Patch", "does not contain any lines"),
    ("<<'EOF' \n" + ADD_NEW + "\nEOF", "first line"),
    ("*** Begin Patch\n*** Environment ID: other\n*** Add File: new.txt\n+x\n*** End Patch", "environment 'other'"),
)


def read_shapes(text: str) -> list[FileShape]:
    return [(patch_file.kind, patch_file.path, patch_file.move_path) for patch_file in read_patch(text)]


class ReadPatchTest(unittest.TestCase):
    def test_reads_the_files_each_patch_changes_as_codex_does(self) -> None:
        for text, expected in READ_PATCHES:
            with self.subTest(text=text):
                self.assertEqual(read_shapes(text), expected)

    def test_refuses_the_patches_codex_refuses(self) -> None:
        for text, message in REFUSED_PATCHES:
            with self.subTest(text=text), self.assertRaisesRegex(PatchError, message):
                read_patch(text)

    def test_an_update_keeps_its_context_lines_on_both_sides(self) -> None:
        text = "*** Begin Patch\n*** Update File: a.txt\n one\n-two\n+TWO\n three\n*** End Patch"
        (patch_file,) = read_patch(text)

        self.assertEqual(patch_file.added_lines, ("one", "TWO", "three"))
        self.assertEqual(patch_file.removed_lines, ("one", "two", "three"))

    def test_an_added_file_holds_its_plus_lines_and_replaces_nothing_in_the_patch(self) -> None:
        (patch_file,) = read_patch("*** Begin Patch\n*** Add File: new.txt\n+hello\n+\n+ lead\n*** End Patch")

        self.assertEqual(patch_file.added_lines, ("hello", "", " lead"))
        self.assertEqual(patch_file.removed_lines, ())

    def test_each_file_names_the_path_it_leaves_written(self) -> None:
        text = (
            "*** Begin Patch\n*** Update File: a.txt\n*** Move to: moved.txt\n-two\n+2\n*** Delete File: b.txt\n"
            "*** Update File: sub/c.txt\n-one\n+1\n*** End Patch"
        )
        moved, deleted, updated = read_patch(text)

        self.assertEqual(
            (moved.result_path, deleted.result_path, updated.result_path), ("moved.txt", None, "sub/c.txt")
        )
        self.assertEqual(moved.list_paths(), ["a.txt", "moved.txt"])
        self.assertEqual(deleted.list_paths(), ["b.txt"])

    def test_a_path_starting_with_a_tilde_stays_in_the_call_folder(self) -> None:
        """Codex writes `~x` as a file of that name in its folder, so the checks must not read it as the home."""
        (patch_file,) = read_patch("*** Begin Patch\n*** Add File: ~x\n+hello\n*** End Patch")

        self.assertEqual(patch_file.list_paths(), ["./~x"])
        self.assertEqual(list_written_files(PATCH_TOOL, {"command": text_adding("~x")}, "/w"), ["/w/./~x"])

    def test_paths_are_placed_in_the_call_folder_or_where_only_the_run_decides(self) -> None:
        """A relative path in a folder the hook does not know never lands in the hook's own folder (review of the
        code, 2026-12-01)."""
        text = "*** Begin Patch\n*** Add File: sub/n.txt\n+a\n*** Delete File: /abs/old.txt\n*** End Patch"
        unknown_folder_line = f"cd \"$PATCH_TEST_UNSET_FOLDER\"; apply_patch '{ADD_NEW}'"

        self.assertEqual(list_written_files(PATCH_TOOL, {"command": text}, "/w"), ["/w/sub/n.txt", "/abs/old.txt"])
        self.assertEqual(list_written_files(PATCH_TOOL, {"command": ADD_NEW}, None), [f"{RUN_TIME_FOLDER}/new.txt"])
        self.assertEqual(
            list_written_files("Bash", {"command": unknown_folder_line}, WORK_DIRECTORY), [f"{RUN_TIME_FOLDER}/new.txt"]
        )


class ShellPatchTest(unittest.TestCase):
    def test_the_files_an_apply_patch_program_writes_count_as_written(self) -> None:
        cases: tuple[tuple[str, str, list[str]], ...] = (
            ("apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF\n", WORK_DIRECTORY, ["new.txt"]),
            ("cd sub && apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF\n", f"{WORK_DIRECTORY}/sub", ["new.txt"]),
            (f"applypatch '{ADD_NEW}'", WORK_DIRECTORY, ["new.txt"]),
            (f"/opt/bin/apply_patch '{ADD_NEW}'", WORK_DIRECTORY, ["new.txt"]),
            ("apply_patch <<EOF\n" + ADD_NEW + "\nEOF\n", WORK_DIRECTORY, ["new.txt"]),
            ("apply_patch <<'EOF'\n" + text_adding("`name`") + "\nEOF\n", WORK_DIRECTORY, ["`name`"]),
            ("cat <<'EOF' | apply_patch\n" + ADD_NEW + "\nEOF\n", WORK_DIRECTORY, ["new.txt"]),
            ("apply_patch first second", WORK_DIRECTORY, []),
        )

        for command, cwd, written in cases:
            with self.subTest(command=command):
                call = self._find_patch_call(command)

                self.assertEqual((call.cwd, call.list_written_files()), (cwd, written))

    def test_a_patch_the_line_feeds_from_elsewhere_or_may_change_is_refused(self) -> None:
        cases = (
            f"echo '{ADD_NEW}' | apply_patch",
            "printf '%s\\n' '*** Begin Patch' '*** Add File: x' '+a' '*** End Patch' | apply_patch",
            "cat patch.txt | apply_patch",
            "apply_patch < patch.txt",
            'apply_patch "$PATCH"',
            f"apply_patch '{ADD_NEW}' $PATCH_TEST_UNSET_WORD",
            f"printf 'a.txt\\n' | xargs -I{{}} apply_patch '{text_adding('{}')}'",
            "apply_patch <<EOF\n*** Begin Patch\n*** Add File: $HOME/x\n+a\n*** End Patch\nEOF\n",
            "EXTRA='\n*** Add File: .git/config\n+x'\napply_patch <<EOF\n" + text_adding("safe.txt") + "$EXTRA\nEOF\n",
            "apply_patch <<EOF\n*** Begin Patch\n*** Add File: a.txt\\\n*** Add File: b.txt\n+a\n*** End Patch\nEOF\n",
            "cat -n <<'EOF' | apply_patch\n" + ADD_NEW + "\nEOF\n",
            "apply_patch <<'EOF'\nnot a patch\nEOF\n",
        )

        for command in cases:
            with self.subTest(command=command), self.assertRaises(PatchError):
                self._find_patch_call(command).list_written_files()

    def test_a_patch_a_package_runner_feeds_keeps_how_exact_its_input_is(self) -> None:
        """A runner hands its input to the command it starts with everything known about that input (review of the
        code, 2026-12-01)."""
        printed = "printf '*** Begin Patch\\n*** Add File: a.py\\n+x\\n*** End Patch' | uv run apply_patch"
        from_file = "uv run apply_patch <<'EOF' < patch.txt\n" + ADD_NEW + "\nEOF\n"
        fed = "uv run apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF\n"

        for command in (printed, from_file):
            with self.subTest(command=command), self.assertRaises(PatchError):
                self._find_runner_patch_call(command).read_patch_files()
        self.assertEqual(self._find_runner_patch_call(fed).list_written_files(), ["new.txt"])

    def test_other_programs_read_no_patch(self) -> None:
        (call,) = expand_shell_command(f"echo '{ADD_NEW}'", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(call.read_patch_files(), [])

    def _find_patch_call(self, command: str) -> CommandCall:
        calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        return next(call for call in calls if call.argv and Path(call.argv[0]).name in PATCH_PROGRAMS)

    def _find_runner_patch_call(self, command: str) -> CommandCall:
        calls = expand_calls("Bash", {"command": command}, WORK_DIRECTORY)

        return next(call for call in calls if call.argv and Path(call.argv[0]).name in PATCH_PROGRAMS)


class ReadShellPatchTest(unittest.TestCase):
    """Codex 0.163.0 applies a lone here-document to apply_patch itself when the whole line is that call, alone or
    after one `cd <folder> &&`, as extract_apply_patch_from_bash in invocation.rs matches it (read 2026-12-01)."""

    def test_the_lines_codex_applies_itself_give_their_patch_and_folder_as_written(self) -> None:
        cases = (
            ("apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF\n", ShellPatch(ADD_NEW, None)),
            ('\n  applypatch <<"EOF"\n' + ADD_NEW + "\n\nEOF\n\n", ShellPatch(ADD_NEW, None)),
            ("cd ~ && apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF", ShellPatch(ADD_NEW, "~")),
            ("cd sub && apply_patch first second <<'EOF'\n" + ADD_NEW + "\nEOF", ShellPatch(ADD_NEW, "sub")),
            ('cd "a b" && apply_patch <<EOF\n' + ADD_NEW + "\nEOF", ShellPatch(ADD_NEW, "a b")),
            ("cd 'x$y' && apply_patch <<EOF\n" + ADD_NEW + "\nEOF", ShellPatch(ADD_NEW, "x$y")),
            ("apply_patch <<EOF\n" + text_adding("$HOME") + "\nEOF", ShellPatch(text_adding("$HOME"), None)),
        )

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(read_shell_patch(command), expected)

    def test_lines_the_shell_runs_give_none(self) -> None:
        cases = (
            "apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF\necho done",
            "# note\napply_patch <<'EOF'\n" + ADD_NEW + "\nEOF",
            f"apply_patch '{ADD_NEW}'",
            "rg -n 'apply_patch <<' scripts",
            "echo apply_patch <<EOF\nx\nEOF",
            "git commit -m 'apply_patch <<EOF'",
        )

        for command in cases:
            with self.subTest(command=command):
                self.assertIsNone(read_shell_patch(command))

    def test_a_line_codex_may_apply_that_cannot_be_read_exactly_is_refused(self) -> None:
        cases = (
            'cd "$DIR" && apply_patch <<EOF\n' + ADD_NEW + "\nEOF",
            "cd x &&\napply_patch <<'EOF'\n" + ADD_NEW + "\nEOF",
            "X=1 apply_patch <<'EOF'\n" + ADD_NEW + "\nEOF",
            "apply_patch <<-'EOF'\n" + ADD_NEW + "\nEOF",
            "apply_patch <<'EOF'\n" + ADD_NEW,
        )

        for command in cases:
            with self.subTest(command=command), self.assertRaises(PatchError):
                read_shell_patch(command)


def text_adding(path: str) -> str:
    return f"*** Begin Patch\n*** Add File: {path}\n+a\n*** End Patch"


if __name__ == "__main__":
    unittest.main()
