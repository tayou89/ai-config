#!/usr/bin/env python3
"""Tests for scripts/shell_command.py: which files a command writes, for the hooks that guard file writes.

The in-place editors take scripts, backup suffixes, and script files as arguments;
only the files they edit count as written. macOS sed reads the argument after a
bare `-i` as the backup suffix and stops reading options at its first operand,
while GNU sed takes no separate suffix and reads options anywhere, so when the
flavor is unknown the files of both readings count; an empty or dot-led argument
after `-i` is a suffix in both (GNU sed would fail on such a script and edit
nothing). macOS sed also edits in place with `-I`, which GNU sed lacks, and GNU
sed's `-l` takes a value. The macOS cases were checked against /usr/bin/sed on
2026-11-18.
"""

from __future__ import annotations

import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
WORK_DIRECTORY = "/tmp"
NO_CONFIG_DIRECTORY = Path("/nonexistent-claude-config")

if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from shell_command import (  # noqa: E402
    DYNAMIC_PLACEHOLDER,
    GhAliasReadError,
    GitCommand,
    expand_shell_command,
    list_gh_command_readings,
    parse_git_command,
    read_gh_alias,
)

OTHER_WORK_DIRECTORY = "/home/someone"
TEMP_FOLDER = os.environ.get("TMPDIR", "/tmp").rstrip("/")
GH_ALIAS_LIST_TEXT = "co: pr checkout\nml: |-\n    pr\n    merge\nq: 'pr view'\n"

WRITTEN_FILE_CASES: dict[str, tuple[str, list[str]]] = {
    "sed without -i": ("sed 's/A/B/' f", []),
    "sed -i with an empty suffix": ("sed -i '' 's/A/B/' f", ["f"]),
    "sed -i without a suffix": ("sed -i 's/A/B/' f", ["f"]),
    "sed -i with an attached suffix": ("sed -i.bak 's/A/B/' f", ["f"]),
    "sed -i with a separate dot suffix": ("sed -i .bak 's/A/B/' f", ["f"]),
    "sed -i with two -e scripts after an empty suffix": ("sed -i '' -e 's/A/B/' -e 's/C/D/' f g", ["f", "g"]),
    "macOS sed reads everything after its script as files": (
        "sed -i -e 's/A/B/' -e 's/C/D/' f g",
        ["-e", "s/C/D/", "f", "g"],
    ),
    "GNU sed reads -i after the script": ("sed 's/A/B/' -i f", ["f"]),
    "sed -e before -i with an empty suffix": ("sed -e 's/A/B/' -i '' f", ["f"]),
    "sed -i with an attached -e script": ("sed -i -e's/A/B/' f", ["f"]),
    "sed -i with --expression=": ("sed -i --expression='s/A/B/' f", ["f"]),
    "sed -i with --expression and a value": ("sed -i --expression 's/A/B/' f", ["f"]),
    "sed -i with a script file": ("sed -i -f edits.sed f", ["f"]),
    "sed -i with --file=": ("sed -i --file=edits.sed f", ["f"]),
    "sed -n then -i": ("sed -n -i 's/A/B/p' f", ["f"]),
    "sed -E then -i with an empty suffix": ("sed -E -i '' 's/A/B/' f", ["f"]),
    "sed clustered -ni": ("sed -ni 's/A/B/p' f", ["f"]),
    "sed clustered -Ei with an empty suffix": ("sed -Ei '' 's/A/B/' f", ["f"]),
    "sed -ie takes e as the suffix": ("sed -ie 's/A/B/' f", ["f"]),
    "sed --in-place": ("sed --in-place 's/A/B/' f", ["f"]),
    "sed --in-place=": ("sed --in-place=.bak 's/A/B/' f", ["f"]),
    "sed operands after --": ("sed -i 's/A/B/' -- -odd.md", ["-odd.md"]),
    "sed -i with a one-letter GNU script": ("sed -i p README.md", ["README.md"]),
    "sed -i with an empty suffix before -e": ("sed -i '' -e 's/A/B/' f", ["f"]),
    "gsed is sed": ("gsed -i 's/A/B/' f", ["f"]),
    "macOS sed -I with an empty suffix": ("sed -I '' 's/A/B/' f", ["f"]),
    "macOS sed -I with a separate suffix": ("sed -I .bak 's/A/B/' f", ["f"]),
    "macOS sed -I with an attached suffix": ("sed -I.bak 's/A/B/' f", ["f"]),
    "macOS sed clustered -EI": ("sed -EI '' 's/A/B/' f", ["f"]),
    "macOS sed -I before -e": ("sed -I '' -e 's/A/B/' f g", ["f", "g"]),
    "macOS sed -I takes the script as its suffix, GNU sed has no -I": ("sed -I 's/A/B/' f", []),
    "GNU sed -l takes a separate value": ("sed -l 5 -i 's/A/B/' f", ["f"]),
    "GNU sed -l takes an attached value": ("sed -l5 -i 's/A/B/' f", ["f"]),
    "GNU sed abbreviates --in-place": ("sed --in=.bak 's/A/B/' f", ["f"]),
    "GNU sed abbreviates --expression": ("sed --expr 's/A/B/' --in-pl f", ["f"]),
    "sed -f with an attached file name i is not in place": ("sed -fi edits.sed f", []),
    "perl -pi -e": ("perl -pi -e 's/A/B/' f", ["f"]),
    "perl -i -pe with two files": ("perl -i -pe 's/A/B/' f g", ["f", "g"]),
    "perl -pi with an attached suffix": ("perl -pi.bak -e 's/A/B/' f", ["f"]),
    "perl with two -e": ("perl -pi -e 's/A/B/' -e 's/C/D/' f", ["f"]),
    "perl -E": ("perl -pi -E 's/A/B/' f", ["f"]),
    "perl with a program file": ("perl -pi edit.pl f", ["f"]),
    "perl with -M": ("perl -Mstrict -pi -e 's/A/B/' f", ["f"]),
    "perl with a separate -I directory": ("perl -I lib -pi -e 's/A/B/' f", ["f"]),
    "perl without -i": ("perl -ne 'print' f", []),
    "perl -i after digits in a cluster": ("perl -0777pi -e 's/A/B/' f", ["f"]),
    "perl -i after -l digits": ("perl -l0pi -e 's/A/B/' f", ["f"]),
    "tee": ("tee a b", ["a", "b"]),
    "redirection with an in-place edit": ("sed -i 's/A/B/' f > out", ["out", "f"]),
}


FIELD_CASES: dict[str, tuple[str, list[str]]] = {
    "an unquoted value splits at blanks": ('C="commit -m x"; git $C', ["git", "commit", "-m", "x"]),
    "the program comes from the split too": ('C="git commit"; $C -m x', ["git", "commit", "-m", "x"]),
    "a quoted value stays whole": ('C="a b"; echo "$C"', ["echo", "a b"]),
    "an unquoted word that comes out empty goes away": ('E=""; git $E status', ["git", "status"]),
    "a quoted empty word stays": ('E=""; git "$E" status', ["git", "", "status"]),
    "literal text joins the first and last fields": ('C="a b"; echo x$C.y', ["echo", "xa", "b.y"]),
    "env takes words of the form name=value as assignments": ('C="A=1 B=2"; env $C node', ["node"]),
}
DYNAMIC_WORD_CASES: dict[str, tuple[str, bool]] = {
    "a copied variable the line does not set": ("F=$UNSET_WORD; echo $F", True),
    "a quoted copy": ('F="$UNSET_WORD"; echo $F', True),
    "a chain of copies": ("F=$UNSET_WORD; G=$F; echo $G", True),
    "an exported copy": ("export F=$UNSET_WORD; echo $F", True),
    "a loop over a substitution": ("for f in $(ls); do echo $f; done", True),
    "a variable read from input": ("read X; echo $X", True),
    "a copied substitution": ("F=$(date); G=$F; echo $G", True),
    "a literal placeholder": (f"echo '{DYNAMIC_PLACEHOLDER}'", False),
    "a variable the line sets": ("F=a; export F; echo $F", False),
    "each field of a split value keeps its own mark": ('C="a $(date)"; echo $C', False),
}
WRITE_PLACE_CASES: dict[str, tuple[str, list[str], str | None]] = {
    "pushd keeps PWD": ("pushd /tmp >/dev/null && echo x > $PWD/a", ["/tmp/a"], "/tmp"),
    "OLDPWD is known only when it runs": ("cd /tmp && echo > $OLDPWD/a", ["$OLDPWD/a"], "/tmp"),
    "a PWD the line sets": ("PWD=/x; echo > $PWD/a", ["/x/a"], OTHER_WORK_DIRECTORY),
    "a cd in a subshell does not last": ("(cd /tmp); echo > a", ["a"], OTHER_WORK_DIRECTORY),
    "zsh runs the last part of a pipe in the shell": ("echo | cd /tmp; echo x > a", ["a"], "/tmp"),
    "a cd before a pipe does not last": ("cd /tmp | cat; echo x > a", ["a"], OTHER_WORK_DIRECTORY),
    "a variable set before a pipe does not last": ('X=/tmp | cat; echo > "$X/a"', ["$X/a"], OTHER_WORK_DIRECTORY),
    "watch runs its command in another process": ('watch -n1 "X=/tmp"; echo > "$X/a"', ["$X/a"], OTHER_WORK_DIRECTORY),
    "a temporary file": ('echo x > "$(mktemp)"', [f"{TEMP_FOLDER}/{DYNAMIC_PLACEHOLDER}"], OTHER_WORK_DIRECTORY),
    "a temporary folder kept in a variable": (
        't=$(mktemp -d); echo x > "$t/y"',
        [f"{TEMP_FOLDER}/{DYNAMIC_PLACEHOLDER}/y"],
        OTHER_WORK_DIRECTORY,
    ),
    "mktemp with a template of its own": ('echo x > "$(mktemp out.XXXX)"', [DYNAMIC_PLACEHOLDER], OTHER_WORK_DIRECTORY),
    "an outer redirection after a cd inside bash -c": (
        "bash -c 'cd /etc && ls' > out.log",
        [f"{OTHER_WORK_DIRECTORY}/out.log"],
        "/etc",
    ),
}
GH_READING_CASES: dict[str, tuple[list[str], list[list[int]]]] = {
    "an unknown option before the command is read both ways": (
        ["gh", "-b", "x", "pr", "merge"],
        [[2, 3], [2, 4], [3, 2], [3, 4]],
    ),
    "the repository option inside the command path": (["gh", "pr", "-R", "o/r", "merge"], [[1, 4]]),
    "an attached value takes no word": (["gh", "pr", "--repo=o/r", "merge"], [[1, 3]]),
    "a switch takes no word": (["gh", "--help"], [[]]),
    "gh defines no -h where it finds commands": (["gh", "-h", "repo", "view"], [[2], [2, 3], [3], [3, 2]]),
    "--version is a switch only at the top level": (["gh", "--version", "pr", "view"], [[2], [2, 3]]),
    "each level reads the earlier options again": (
        ["gh", "--version", "repo", "create", "review-probe", "--help"],
        [[2, 3], [2, 4]],
    ),
    "--version below the top level is read both ways": (["gh", "pr", "--version", "view", "merge"], [[1, 3], [1, 4]]),
    "the words after the path are not read": (["gh", "pr", "view", "--json", "x", "3"], [[1, 2]]),
}


class CommandCallTest(unittest.TestCase):
    def test_each_argument_says_whether_its_value_is_dynamic(self) -> None:
        command = "orca agent launch --prompt 'Cost $5' --name \"$NAME\" $(cat brief.md)"
        calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        call = next(call for call in calls if call.argv[:1] == ["orca"])

        self.assertEqual(call.dynamic_words, frozenset(range(6, len(call.argv))))


class WrittenFilesTest(unittest.TestCase):
    def test_in_place_editors_write_only_the_files_they_edit(self) -> None:
        for name, (command, expected) in WRITTEN_FILE_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(sorted(calls[0].list_written_files()), sorted(expected))

    def test_redirections_land_where_the_shell_opens_them(self) -> None:
        for name, (command, expected, cwd) in WRITE_PLACE_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, OTHER_WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual((last.write_targets, last.cwd), (expected, cwd))


class FieldSplittingTest(unittest.TestCase):
    """Bash and sh split an unquoted variable's value into words; zsh does not, but a line the split changes fails
    there, so the hook reads the split."""

    def test_unquoted_values_split_into_words(self) -> None:
        for name, (command, expected) in FIELD_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(last.argv, expected)

    def test_an_assignment_and_a_redirection_target_stay_whole(self) -> None:
        calls = expand_shell_command('C="a b"; D=$C; echo $D > $C', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual((calls[1].assignments, calls[-1].argv), ([("D", "a b")], ["echo", "a", "b"]))
        self.assertEqual(calls[-1].write_targets, ["a b"])


class DynamicWordTest(unittest.TestCase):
    """A word is known only when the line runs by where its value came from, not by what its text looks like."""

    def test_values_copied_through_variables_stay_known_only_when_the_line_runs(self) -> None:
        for name, (command, expected) in DYNAMIC_WORD_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(last.is_dynamic_word(1), expected)


class GitOptionTest(unittest.TestCase):
    def test_an_empty_folder_option_keeps_the_folder_git_runs_in(self) -> None:
        """Git reads `-C ""` as the folder it already runs in, so an alias there stays readable (Git-side review,
        2026-12-01)."""
        self.assertEqual(
            parse_git_command(["git", "-C", "", "zz"], WORK_DIRECTORY),
            GitCommand("zz", [], [], {}, WORK_DIRECTORY, 3),
        )


class GhAliasReadingTest(unittest.TestCase):
    """Each test gives gh a configuration folder of its own, since the aliases are read once for each one, and a PATH
    holding only the stand-in gh, so its script uses shell builtins alone."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def use_gh(self, script: str | None) -> None:
        programs = self.folder / "bin"

        programs.mkdir()
        if script is not None:
            (programs / "gh").write_text(script)
            (programs / "gh").chmod(0o755)
        environment = {"PATH": str(programs), "GH_CONFIG_DIR": str(self.folder / "gh-config")}
        patcher = mock.patch.dict(os.environ, environment)

        patcher.start()
        self.addCleanup(patcher.stop)

    def test_aliases_are_read_from_the_list_gh_prints(self) -> None:
        lines = " ".join(shlex.quote(line) for line in GH_ALIAS_LIST_TEXT.splitlines())

        self.use_gh(f"#!/bin/sh\nprintf '%s\\n' {lines}\n")
        self.assertEqual(
            [read_gh_alias(name) for name in ("co", "ml", "q", "zz")],
            ["pr checkout", "pr\nmerge", "pr view", None],
        )

    def test_a_list_gh_cannot_print_raises(self) -> None:
        self.use_gh("#!/bin/sh\nexit 1\n")
        with self.assertRaises(GhAliasReadError):
            read_gh_alias("m")

    def test_no_gh_means_no_aliases(self) -> None:
        self.use_gh(None)
        self.assertIsNone(read_gh_alias("m"))

    def test_each_configuration_folder_is_read_on_its_own(self) -> None:
        self.use_gh('#!/bin/sh\necho "m: $GH_CONFIG_DIR"\n')
        first = read_gh_alias("m")

        with mock.patch.dict(os.environ, {"GH_CONFIG_DIR": str(self.folder / "other")}):
            self.assertEqual((first, read_gh_alias("m")), (str(self.folder / "gh-config"), str(self.folder / "other")))


class GhCommandReadingTest(unittest.TestCase):
    def test_command_words_are_read_as_cobra_finds_them(self) -> None:
        for name, (argv, expected) in GH_READING_CASES.items():
            with self.subTest(name, argv=argv):
                self.assertEqual(list_gh_command_readings(argv), expected)


class WrapperTest(unittest.TestCase):
    def test_env_without_a_command_stays_a_call_since_it_prints_the_environment(self) -> None:
        """A bare `env` lists every variable, the session's tokens included, so the guards must see it."""
        bare = expand_shell_command("env", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        wrapped = expand_shell_command("env NAME=value node app.js", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv for call in bare], [["env"]])
        self.assertEqual([call.argv for call in wrapped], [["node", "app.js"]])


if __name__ == "__main__":
    unittest.main()
