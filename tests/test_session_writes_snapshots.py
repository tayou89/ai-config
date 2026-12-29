"""Tests for which repositories the write record covers and what a command's snapshot writes into Git.

Run: python3 -m unittest discover -s tests -p test_session_writes_snapshots.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from test_shell_guard import (
    ASK,
    CONFIG_DIRECTORY_VARIABLE,
    CREATE_TYPE,
    FOREIGN_LINES_EXIT,
    HEAD_COMMIT_MESSAGE,
    LOG_BASE,
    LOG_FILE,
    OTHER_SESSION,
    OWN_SESSION,
    PENDING_SUFFIX,
    POST_TOOL_USE,
    PRE_TOOL_USE,
    RECORD_DIRECTORY_NAME,
    RECORD_FORMAT,
    WRITE_TOOL,
    SessionWritesFixture,
    session_writes,
)

# Values the record and its hook promise, kept here so a change to them fails these tests.
LINE_TRACKED_BYTES = 1024 * 1024
MACOS_PLATFORM = "darwin"
SNAPSHOTS_FIELD = "snapshots"
NAMED_FIELD = "named"
NEWER_FIELD = "added_by_a_newer_hook"
UNREADABLE_RECORD = "cannot be read back"
DATA_HOME_VARIABLE = "XDG_DATA_HOME"
HOME_VARIABLE = "HOME"
BROKEN_GIT_LINK = "gitdir: /nonexistent/worktrees/old-project\n"
TRASH_FILE = "deleted.txt"
UNKNOWN_KIND = "unknown"
GIT_DIRECTORY_VARIABLE = "GIT_DIR"
WORK_TREE_VARIABLE = "GIT_WORK_TREE"
SCRATCH_FILE = "scratch.txt"
CAPTURE_FILE = "capture.bin"
CAPTURE_COMMAND = "python3 make-capture.py"
CAPTURE_CALL = "call-capture"
SCRATCH_TEXT = "scratch\n"
WORKTREE_NAME = "old-worktree"
TRASHED_WORKTREE = f"home/.Trash/{WORKTREE_NAME}"
NOTE_FILE = "note.txt"
BIG_TEXT_FILE = "big.txt"
BIG_TEXT = "a line of a large generated file\n" * 40_000
SMALL_TEXT = "small again\n"
OWN_LINE = "mine\n"
TRASH_REPOSITORIES = (
    "home/.Trash/old-project",
    "volume/.Trashes/501/old-project",
    "disk/.Trash-1000/files/old-project",
    "disk/.Trash/1000/files/old-project",
)
WORKING_REPOSITORIES = ("work/.Trashy/project", "work/Trash-notes/project")


class CoveredRootTest(unittest.TestCase):
    """Which repository the record covers for a path, on real folders."""

    folder: Path

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self.folder = Path(os.path.realpath(directory.name))

    def test_repositories_in_trash_folders_are_not_covered(self) -> None:
        for place in TRASH_REPOSITORIES:
            with self.subTest(place=place):
                self.assertIsNone(session_writes.find_covered_root(str(self.make_repository(place))))

    def test_other_repositories_are_covered(self) -> None:
        for place in WORKING_REPOSITORIES:
            with self.subTest(place=place):
                repository = self.make_repository(place)

                self.assertEqual(str(repository), session_writes.find_covered_root(str(repository)))

    def test_freedesktop_home_trash_is_not_covered(self) -> None:
        """The home trash is `$XDG_DATA_HOME/Trash`, a link included; a relative value counts as unset."""
        configured = self.make_repository("data/Trash/files/old-project")
        default = self.make_repository("home/.local/share/Trash/files/old-project")
        linked = self.make_repository("store/files/old-project")
        link_home = self.folder / "linked-data"
        environments = (
            ({DATA_HOME_VARIABLE: str(self.folder / "data")}, configured),
            ({DATA_HOME_VARIABLE: "data", HOME_VARIABLE: str(self.folder / "home")}, default),
            ({DATA_HOME_VARIABLE: str(link_home)}, linked),
        )

        link_home.mkdir()
        (link_home / "Trash").symlink_to(self.folder / "store")
        for environment, repository in environments:
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                self.assertIsNone(session_writes.find_covered_root(str(repository)))

    def test_broken_git_link_fails_only_outside_the_trash(self) -> None:
        """A worktree moved to the Trash keeps a Git link that leads nowhere; elsewhere such a link stays an error."""
        trashed = self.make_broken_worktree(TRASHED_WORKTREE)
        working = self.make_broken_worktree(f"work/{WORKTREE_NAME}")

        self.assertIsNone(session_writes.find_covered_root(str(trashed)))
        with self.assertRaises(session_writes.SessionWritesError):
            session_writes.find_covered_root(str(working))

    def test_link_in_a_trashed_worktree_is_not_covered(self) -> None:
        """A link that leads out of the trash, or nowhere, must not take Git into the trashed worktree it sits in."""
        worktree = self.make_broken_worktree(TRASHED_WORKTREE)
        outside = self.folder / "outside.md"
        links = {"leading-out": outside, "leading-nowhere": self.folder / "missing" / "file"}

        outside.write_text("outside\n")
        for name, target in links.items():
            with self.subTest(link=name):
                (worktree / name).symlink_to(target)
                self.assertIsNone(session_writes.find_covered_root(str(worktree / name)))

    @unittest.skipUnless(sys.platform == MACOS_PLATFORM, "macOS volumes ignore case; other systems tell .trash apart")
    def test_trash_typed_in_lower_case_is_not_covered(self) -> None:
        self.make_broken_worktree(TRASHED_WORKTREE)
        self.assertIsNone(session_writes.find_covered_root(str(self.folder / "home" / ".trash" / WORKTREE_NAME)))

    def make_repository(self, place: str) -> Path:
        repository = self.folder / place

        repository.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        return repository

    def make_broken_worktree(self, place: str) -> Path:
        worktree = self.folder / place

        worktree.mkdir(parents=True)
        (worktree / ".git").write_text(BROKEN_GIT_LINK)
        return worktree


class TrashSnapshotTest(unittest.TestCase):
    """A Git folder moved into the Trash makes the Trash a repository; the record must neither snapshot nor write it."""

    fixture: SessionWritesFixture
    trash: Path

    def setUp(self) -> None:
        self.fixture = SessionWritesFixture()
        self.fixture.create()
        self.addCleanup(self.fixture.close)
        self.trash = self.fixture.root / "home" / ".Trash"
        self.trash.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.trash)], env=self.fixture.environment(None), check=True)
        (self.trash / TRASH_FILE).write_text("deleted\n")

    def test_cleanup_into_the_trash_writes_nothing_there(self) -> None:
        command = {"command": f"mv {SCRATCH_FILE} {self.trash}/"}

        (self.fixture.repository / SCRATCH_FILE).write_text(SCRATCH_TEXT)
        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-trash", command)
        shutil.move(str(self.fixture.repository / SCRATCH_FILE), str(self.trash / SCRATCH_FILE))
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "call-trash", command, {})
        self.assertEqual([], list_object_files(self.trash))
        self.assertNotIn(str(self.trash), [entry["root"] for entry in read_record(self.fixture)])

    def test_trash_an_older_record_names_is_not_snapshotted(self) -> None:
        """A session whose record already names the Trash as a root stops copying it on its next command."""
        trash_entry = {
            "kind": "unknown",
            "root": str(self.trash),
            "path": None,
            "start": 1.0,
            "end": 2.0,
            "tool": "Bash",
            "record_format": RECORD_FORMAT,
        }
        record = self.fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OWN_SESSION}.jsonl"

        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(trash_entry) + "\n")
        self.fixture.write(OWN_SESSION, LOG_FILE, "more\n")
        self.assertEqual([], list_object_files(self.trash))
        self.assertEqual(1, [entry["root"] for entry in read_record(self.fixture)].count(str(self.trash)))

    def test_write_inside_the_trash_is_not_recorded(self) -> None:
        path = self.trash / SCRATCH_FILE
        write_input = {"file_path": str(path)}
        response: dict[str, Any] = {
            "type": CREATE_TYPE,
            "content": SCRATCH_TEXT,
            "structuredPatch": [],
            "originalFile": None,
        }

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "write-trash", write_input, tool=WRITE_TOOL)
        path.write_text(SCRATCH_TEXT)
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "write-trash", write_input, response, tool=WRITE_TOOL)
        self.assertEqual([], list_object_files(self.trash))
        self.assertEqual([], read_record(self.fixture))

    def test_broken_worktree_in_the_trash_keeps_the_call_recorded(self) -> None:
        """Naming a trashed worktree whose Git link leads nowhere must not cost the other repositories' snapshots."""
        worktree = self.trash / WORKTREE_NAME
        command = {"command": f"rm -rf {worktree}/cache && python3 write.py {LOG_FILE}"}

        worktree.mkdir()
        (worktree / ".git").write_text(BROKEN_GIT_LINK)
        started = self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-worktree", command)
        self.fixture.append(LOG_FILE, OWN_LINE)
        finished = self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "call-worktree", command, {})
        events = read_record(self.fixture)

        self.assertEqual((0, ""), (started.returncode, started.stderr))
        self.assertEqual((0, ""), (finished.returncode, finished.stderr))
        self.assertEqual([LOG_FILE], [entry["path"] for entry in events])


class LargeFileSnapshotTest(unittest.TestCase):
    fixture: SessionWritesFixture

    def setUp(self) -> None:
        self.fixture = SessionWritesFixture()
        self.fixture.create()
        self.addCleanup(self.fixture.close)

    def test_command_names_a_large_file_without_storing_it(self) -> None:
        """Storing a large file can outlast Git's time limit and leave a partly written file; naming writes nothing."""
        capture = self.fixture.repository / CAPTURE_FILE
        note = self.fixture.repository / NOTE_FILE
        command = {"command": CAPTURE_COMMAND}

        write_large_file(capture)
        note.write_text("first\n")
        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, CAPTURE_CALL, command)
        write_large_file(capture)
        note.write_text("second\n")
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, CAPTURE_CALL, command, {})
        events = {entry["path"]: entry for entry in read_record(self.fixture)}

        self.assertEqual(name_file(self.fixture, CAPTURE_FILE), events[CAPTURE_FILE]["after"])
        self.assertFalse(is_stored(self.fixture, events[CAPTURE_FILE]["before"]))
        self.assertFalse(is_stored(self.fixture, events[CAPTURE_FILE]["after"]))
        self.assertEqual((False, True), (events[CAPTURE_FILE]["stored"], events[NOTE_FILE]["stored"]))
        self.assertTrue(is_stored(self.fixture, events[NOTE_FILE]["after"]))

    def test_large_file_a_session_made_commits_as_its_own(self) -> None:
        """Whole-file ownership compares object names only, so a named large file is still proven."""
        command = {"command": CAPTURE_COMMAND}

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, CAPTURE_CALL, command)
        write_large_file(self.fixture.repository / CAPTURE_FILE)
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, CAPTURE_CALL, command, {})
        result = self.fixture.run_own_lines_commit(HEAD_COMMIT_MESSAGE, CAPTURE_FILE)

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_file_that_was_large_asks_instead_of_failing(self) -> None:
        """Its lines cannot be told apart once a version was only named, so the commit asks rather than fails."""
        including = ("--include-unrecorded", NOTE_FILE, HEAD_COMMIT_MESSAGE, NOTE_FILE)

        self.fixture.write(OWN_SESSION, NOTE_FILE, BIG_TEXT, "w")
        self.fixture.write(OWN_SESSION, NOTE_FILE, SMALL_TEXT, "w")
        refused = self.fixture.run_own_lines_commit(HEAD_COMMIT_MESSAGE, NOTE_FILE)
        dialog = self.fixture.show_include_dialog(OWN_SESSION, including)
        included = self.fixture.run_own_lines_commit(*including)

        self.assertEqual(FOREIGN_LINES_EXIT, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn(SMALL_TEXT.strip(), refused.stderr)
        self.assertNotIn(UNREADABLE_RECORD, refused.stderr)
        self.assertEqual(ASK, read_decision(dialog))
        self.assertEqual(0, included.returncode, included.stdout + included.stderr)

    def test_another_session_large_write_asks_instead_of_failing(self) -> None:
        """Another session made the file large for a while after this one wrote, so its lines cannot be told apart."""
        including = ("--include-unrecorded", LOG_FILE, HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.fixture.write(OWN_SESSION, LOG_FILE, OWN_LINE)
        self.fixture.write(OTHER_SESSION, LOG_FILE, BIG_TEXT, "w")
        self.fixture.write(OTHER_SESSION, LOG_FILE, LOG_BASE + OWN_LINE, "w")
        refused = self.fixture.run_own_lines_commit(HEAD_COMMIT_MESSAGE, LOG_FILE)
        dialog = self.fixture.show_include_dialog(OWN_SESSION, including)
        included = self.fixture.run_own_lines_commit(*including)

        self.assertEqual(FOREIGN_LINES_EXIT, refused.returncode, refused.stdout + refused.stderr)
        self.assertNotIn(UNREADABLE_RECORD, refused.stderr)
        self.assertEqual(ASK, read_decision(dialog))
        self.assertEqual(0, included.returncode, included.stdout + included.stderr)

    def test_contested_large_file_asks_instead_of_failing(self) -> None:
        """Another session's command ran meanwhile, so the whole-file proof fails and the include dialog must ask."""
        including = ("--include-unrecorded", CAPTURE_FILE, HEAD_COMMIT_MESSAGE, CAPTURE_FILE)
        command = {"command": CAPTURE_COMMAND}
        other = self.fixture.start_command(OTHER_SESSION)

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, CAPTURE_CALL, command)
        write_large_file(self.fixture.repository / CAPTURE_FILE)
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, CAPTURE_CALL, command, {})
        self.fixture.finish_command(other)
        refused = self.fixture.run_own_lines_commit(HEAD_COMMIT_MESSAGE, CAPTURE_FILE)
        dialog = self.fixture.show_include_dialog(OWN_SESSION, including)
        included = self.fixture.run_own_lines_commit(*including)

        self.assertEqual(FOREIGN_LINES_EXIT, refused.returncode, refused.stdout + refused.stderr)
        self.assertEqual(ASK, read_decision(dialog))
        self.assertEqual(0, included.returncode, included.stdout + included.stderr)

    def test_report_on_a_file_that_was_large_names_the_include_option(self) -> None:
        self.fixture.write(OWN_SESSION, NOTE_FILE, BIG_TEXT, "w")
        self.fixture.write(OWN_SESSION, NOTE_FILE, SMALL_TEXT, "w")
        report = self.fixture.report(OWN_SESSION, NOTE_FILE)

        self.assertIn(f"--include-unrecorded {NOTE_FILE}", report)
        self.assertNotIn("Traceback", report)

    def test_file_the_session_made_large_then_deleted_commits_as_its_own(self) -> None:
        """A removal is proven by the chain of object names, so a named version in it costs no question."""
        command = {"command": f"rm {LOG_FILE}"}

        self.fixture.write(OWN_SESSION, LOG_FILE, BIG_TEXT, "w")
        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-remove", command)
        (self.fixture.repository / LOG_FILE).unlink()
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "call-remove", command, {})
        result = self.fixture.run_own_lines_commit(HEAD_COMMIT_MESSAGE, LOG_FILE)

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_include_approval_does_not_store_a_file_changed_after_the_dialog(self) -> None:
        """Approval only names the files, so a large content the user never saw is not written into Git either."""
        including = ("--include-unrecorded", CAPTURE_FILE, HEAD_COMMIT_MESSAGE, CAPTURE_FILE)
        capture = self.fixture.repository / CAPTURE_FILE

        write_large_file(capture)
        self.fixture.show_include_dialog(OWN_SESSION, including)
        write_large_file(capture)
        refused = self.fixture.run_own_lines_commit(*including)

        self.assertIn("changed after the shell guard's dialog", refused.stderr)
        self.assertFalse(is_stored(self.fixture, name_file(self.fixture, CAPTURE_FILE)))

    def test_write_of_a_large_file_stays_proven(self) -> None:
        """An Edit or Write keeps storing its own file whole, so its exactness check can read it back."""
        self.fixture.create_file(OWN_SESSION, BIG_TEXT_FILE, BIG_TEXT)
        events = [entry for entry in read_record(self.fixture) if entry.get("path") == BIG_TEXT_FILE]

        self.assertGreater(len(BIG_TEXT), LINE_TRACKED_BYTES)
        self.assertEqual([(True, True)], [(entry["exact"], entry["stored"]) for entry in events])
        self.assertTrue(is_stored(self.fixture, events[0]["after"]))


class PendingFileTest(unittest.TestCase):
    """A call's pending file must stay readable across versions of the record hook."""

    fixture: SessionWritesFixture

    def setUp(self) -> None:
        self.fixture = SessionWritesFixture()
        self.fixture.create()
        self.addCleanup(self.fixture.close)

    def test_pending_file_leaves_out_an_empty_named_list(self) -> None:
        """A record hook from before `named` existed reads such a file, as after a rollback while a call runs."""
        command = {"command": CAPTURE_COMMAND}

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-plain", command)
        write_large_file(self.fixture.repository / CAPTURE_FILE)
        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-large", command)
        plain = read_pending(self.fixture, "call-plain")[SNAPSHOTS_FIELD]
        large = read_pending(self.fixture, "call-large")[SNAPSHOTS_FIELD]

        self.assertEqual([False], [NAMED_FIELD in snapshot for snapshot in plain])
        self.assertEqual([[CAPTURE_FILE]], [snapshot.get(NAMED_FIELD) for snapshot in large])

    def test_pending_file_from_a_newer_hook_still_finishes(self) -> None:
        command = {"command": f"python3 write.py {LOG_FILE}"}

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-newer", command)
        add_pending_snapshot_field(self.fixture, "call-newer")
        self.fixture.append(LOG_FILE, OWN_LINE)
        finished = self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "call-newer", command, {})

        self.assertEqual((0, ""), (finished.returncode, finished.stderr))
        self.assertEqual([LOG_FILE], [entry["path"] for entry in read_record(self.fixture)])


class RecordedRootTest(unittest.TestCase):
    """A repository the session wrote stays a snapshot root only while its folder holds its own Git entry: a folder
    whose Git folder alone was removed failed on every later command, or, inside another repository, was snapshotted
    as that repository under its own name (2026-12-23)."""

    fixture: SessionWritesFixture

    def setUp(self) -> None:
        self.fixture = SessionWritesFixture()
        self.fixture.create()
        self.addCleanup(self.fixture.close)

    def test_folder_whose_git_folder_was_removed_is_left_out(self) -> None:
        alone = self.make_folder(self.fixture.root / "alone")
        inside = self.make_folder(self.fixture.create_side_repository("outer") / "inner")

        for folder in (alone, inside):
            with self.subTest(folder=folder.name):
                self.assertNotIn(str(folder), self.find_roots_after_recording(folder))

    def test_repositories_stay_covered(self) -> None:
        """A repository named through a link, and ones whose Git entry is a broken link or a link file that leads
        nowhere, stay covered, so a damaged repository still records its calls as unknown writes."""
        side = self.fixture.create_side_repository("side")
        linked = self.fixture.root / "linked-side"
        broken_file = self.make_folder(self.fixture.root / "broken-file")
        broken_link = self.make_folder(self.fixture.root / "broken-link")

        linked.symlink_to(side)
        (broken_file / ".git").write_text(BROKEN_GIT_LINK)
        (broken_link / ".git").symlink_to(self.fixture.root / "missing-git-folder")
        for folder in (side, linked, broken_file, broken_link):
            with self.subTest(folder=folder.name):
                self.assertIn(str(folder), self.find_roots_after_recording(folder))

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root reads any folder, and Windows ignores the mode")
    def test_git_entry_that_cannot_be_examined_stays_covered(self) -> None:
        folder = self.make_folder(self.fixture.root / "closed")

        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        self.assertIn(str(folder), self.find_roots_after_recording(folder))

    def test_git_location_variables_keep_it_covered(self) -> None:
        folder = self.make_folder(self.fixture.root / "placed")
        locations = {
            GIT_DIRECTORY_VARIABLE: self.fixture.repository / ".git",
            WORK_TREE_VARIABLE: self.fixture.repository,
        }

        for variable, location in locations.items():
            with self.subTest(variable=variable), mock.patch.dict(os.environ, {variable: str(location)}):
                self.assertIn(str(folder), self.find_roots_after_recording(folder))

    def test_next_command_leaves_no_failure_line(self) -> None:
        folder = self.make_folder(self.fixture.root / "alone")

        write_unknown_entry(self.fixture, folder)
        self.fixture.write(OWN_SESSION, LOG_FILE, OWN_LINE)
        self.assertEqual(1, [entry["root"] for entry in read_record(self.fixture)].count(str(folder)))

    def test_removing_a_nested_git_folder_does_not_snapshot_the_repository_around_it(self) -> None:
        """The call's after snapshot is of a folder that is no repository any more, so the call is an unknown write
        there rather than a copy of the repository around it, which no snapshot of the call covers, under the nested
        folder's name."""
        outer = self.fixture.create_side_repository("outer")
        nested = outer / "nested"
        command = {"command": f"cd {nested} && rm -rf .git"}

        nested.mkdir()
        subprocess.run(["git", "init", "-q", str(nested)], env=self.fixture.environment(None), check=True)
        (nested / NOTE_FILE).write_text("nested\n")
        (outer / SCRATCH_FILE).write_text(SCRATCH_TEXT)
        objects = list_object_files(outer)

        self.fixture.run_record_hook(OWN_SESSION, PRE_TOOL_USE, "call-nested", command)
        shutil.rmtree(nested / ".git")
        self.fixture.run_record_hook(OWN_SESSION, POST_TOOL_USE, "call-nested", command, {})
        nested_entries = [entry for entry in read_record(self.fixture) if entry["root"] == str(nested)]

        self.assertEqual(objects, list_object_files(outer))
        self.assertEqual([(UNKNOWN_KIND, None)], [(entry.get("kind"), entry["path"]) for entry in nested_entries])

    def test_a_line_whose_writes_are_named_leaves_other_recorded_repositories_out(self) -> None:
        """A line of readers, git calls, and file commands with known words writes only in its folders and the files it
        names, so repositories this session wrote before are not snapshotted for it, which caught other sessions'
        writes there as overlapping (row on the write record's candidates, approved 2026-12-27); a script, a word
        known only when it runs, or words `xargs` adds keep them."""
        side = self.fixture.create_side_repository("side")
        repository = str(self.fixture.repository)
        cases = [
            ("git status && cat README.md | rg x > found.txt", False),
            (f"cp a.txt b.txt && git -C {repository} add b.txt", False),
            ("mkdir -p made && cd made && touch x", False),
            ("TZ=UTC LANG=C cp a.txt b.txt && LC_ALL=C git log -1 > log.txt", False),
            (f"python3 write.py {LOG_FILE}", True),
            ('rm -f "$x"', True),
            ("echo a | xargs rm -f", True),
            ("sed -i '' 's/a/b/' a.txt", True),
            ("git apply p.patch && echo x > l/new.txt", True),
            ("git checkout -- l && echo x > l/new.txt", True),
            ("./mv a.txt b.txt", True),
            ("cp -a a.txt b.txt && echo x > b.txt/new.txt", True),
            ("git -c core.fsmonitor=./x add a.txt", True),
            ("git fetch --upload-pack=./x origin", True),
            ("git fetch --upl=./x origin", True),
            ("git fetch origin", True),
            ("git grep -nO./x a", True),
            ("V=./x git --config-env=core.fsmonitor=V add a.txt", True),
            ("EDITOR=./x git commit -q", True),
            ("export VISUAL=./x && git tag -a v1 -m x", True),
            ("git --exec-path=./bin fetch ../src", True),
            ("PATH=./bin:/usr/bin cp a.txt b.txt", True),
            ("install -l s a.txt b.txt", True),
        ]

        write_unknown_entry(self.fixture, side)
        for command, keeps in cases:
            with self.subTest(command=command):
                roots = self.find_roots(command)

                self.assertIn(repository, roots)
                self.assertEqual(str(side) in roots, keeps)
        self.assertIn(str(side), self.find_roots(f"echo x > {side}/new.txt"))
        self.assertIn(str(side), self.find_roots(f"git push {side} HEAD:main"))
        self.assertIn(str(side), self.find_roots(f"git archive -o {side}/x.tar HEAD"))
        self.assertIn(str(side), self.find_roots(f"git -c core.worktree={side} checkout -f"))
        self.assertIn(str(side), self.find_roots(f"ln -s {side} l && echo x > l/new.txt"))
        (self.fixture.repository / "linked").symlink_to(side)
        self.assertIn(str(side), self.find_roots("echo x > linked/new.txt"))
        self.assertIn(str(side), self.find_roots(f"cd {side} && touch new.txt"))
        self.assertIn(repository, self.find_roots("cp a.txt ../b.txt && git config --file ../x.cfg a.b c"))
        self.assertEqual([], self.find_roots("git diff --text"))
        self.assertIn(repository, self.find_roots("mkdir -p ../newdir && echo x > ../out.txt"))
        with mock.patch.dict(os.environ, {"GIT_CONFIG_PARAMETERS": "'core.fsmonitor'='./x'"}):
            self.assertIn(str(side), self.find_roots("cp a.txt b.txt && git status"))
        reading = sys.modules["command_reading"]
        self.assertLessEqual(reading.LINKLESS_WRITERS, reading.LISTED_WRITERS)

    def find_roots(self, command: str) -> list[str]:
        with mock.patch.dict(os.environ, {CONFIG_DIRECTORY_VARIABLE: str(self.fixture.config_directory)}):
            roots: list[str] = session_writes.find_command_roots(OWN_SESSION, command, str(self.fixture.repository))

        return roots

    def find_roots_after_recording(self, folder: Path) -> list[str]:
        """The roots of a later command run in the fixture's repository, once the record names the folder."""
        write_unknown_entry(self.fixture, folder)
        with mock.patch.dict(os.environ, {CONFIG_DIRECTORY_VARIABLE: str(self.fixture.config_directory)}):
            roots: list[str] = session_writes.find_command_roots(
                OWN_SESSION, f"python3 write.py {LOG_FILE}", str(self.fixture.repository)
            )

        return roots

    def make_folder(self, folder: Path) -> Path:
        folder.mkdir(parents=True)
        (folder / NOTE_FILE).write_text("kept\n")
        return folder


def write_unknown_entry(fixture: SessionWritesFixture, root: Path) -> None:
    """A record line naming the root, as an earlier call of this session wrote it."""
    entry = {
        "kind": UNKNOWN_KIND,
        "root": str(root),
        "path": None,
        "start": 1.0,
        "end": 2.0,
        "tool": "Bash",
        "record_format": RECORD_FORMAT,
    }
    record = fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OWN_SESSION}.jsonl"

    record.parent.mkdir(parents=True, exist_ok=True)
    with record.open("a") as file:
        file.write(json.dumps(entry) + "\n")


def read_record(fixture: SessionWritesFixture) -> list[dict[str, Any]]:
    record = fixture.config_directory / RECORD_DIRECTORY_NAME / f"{OWN_SESSION}.jsonl"

    return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []


def read_pending(fixture: SessionWritesFixture, tool_use: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(get_pending_path(fixture, tool_use).read_text())

    return payload


def add_pending_snapshot_field(fixture: SessionWritesFixture, tool_use: str) -> None:
    """A field this code does not know, as a newer record hook may add."""
    pending = get_pending_path(fixture, tool_use)
    payload = json.loads(pending.read_text())

    for snapshot in payload[SNAPSHOTS_FIELD]:
        snapshot[NEWER_FIELD] = True
    pending.write_text(json.dumps(payload))


def get_pending_path(fixture: SessionWritesFixture, tool_use: str) -> Path:
    return fixture.config_directory / RECORD_DIRECTORY_NAME / OWN_SESSION / f"{tool_use}{PENDING_SUFFIX}"


def read_decision(result: subprocess.CompletedProcess[str]) -> str:
    decision: str = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]

    return decision


def write_large_file(path: Path) -> None:
    """Random bytes one past the line-tracking limit, so the snapshot only names the file."""
    path.write_bytes(os.urandom(LINE_TRACKED_BYTES + 1))


def list_object_files(repository: Path) -> list[Path]:
    return [path for path in (repository / ".git" / "objects").rglob("*") if path.is_file()]


def name_file(fixture: SessionWritesFixture, path: str) -> str:
    return fixture.run_git("hash-object", path)


def is_stored(fixture: SessionWritesFixture, blob: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", blob],
        cwd=fixture.repository,
        env=fixture.environment(None),
        capture_output=True,
        check=False,
    )

    return result.returncode == 0


if __name__ == "__main__":
    unittest.main()
