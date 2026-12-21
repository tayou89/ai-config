"""Tests for notes-snapshot.py: the daily copy of the notes, the bulletin folder, and the memory notes."""

from __future__ import annotations

import contextlib
import fcntl
import io
import stat
import tarfile
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from workflow_world import load_script

notes_snapshot = load_script("notes-snapshot")
CACHE_TAG = "CACHEDIR.TAG"
NOTES_FOLDER = Path("Documents/session-notes")
CACHE_SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55\n# written by a tool\n"


class NotesSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._home = Path(directory.name)
        self._snapshots = self._home / "backups" / "notes-snapshots"
        self._bulletin = self._home / "bulletin.md"
        self._today = self._snapshots / f"notes-{date.today().isoformat()}.tar.gz"
        files = {
            "Documents/session-notes/ai-config/INDEX.md": "목록\n",
            "Library/Application Support/Claude/side-session-notes/bulletin.md": "게시판\n",
            ".claude/projects/-Users-someone-project/memory/MEMORY.md": "기억\n",
            ".claude/projects/-Users-someone-project/session.jsonl": "대화\n",
            "Desktop/other.md": "다른 파일\n",
        }

        self.addCleanup(directory.cleanup)
        for name, text in files.items():
            (self._home / name).parent.mkdir(parents=True, exist_ok=True)
            (self._home / name).write_text(text, encoding="utf-8")
        for patch in (
            mock.patch.object(notes_snapshot, "_HOME", self._home),
            mock.patch.object(notes_snapshot, "_SNAPSHOT_DIRECTORY", self._snapshots),
            mock.patch.object(notes_snapshot, "_BULLETIN_FILE", self._bulletin),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_copy_holds_the_notes_the_bulletin_and_memory_only(self) -> None:
        self.assertEqual(self._run(), 0)
        with tarfile.open(self._today, mode="r:gz") as archive:
            names = set(archive.getnames())

        self.assertIn("Documents/session-notes/ai-config/INDEX.md", names)
        self.assertIn("Library/Application Support/Claude/side-session-notes/bulletin.md", names)
        self.assertIn(".claude/projects/-Users-someone-project/memory/MEMORY.md", names)
        self.assertNotIn(".claude/projects/-Users-someone-project/session.jsonl", names)
        self.assertNotIn("Desktop/other.md", names)
        self.assertEqual(stat.S_IMODE(self._today.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self._snapshots.stat().st_mode), 0o700)

    def test_caches_tools_make_again_are_left_out(self) -> None:
        """A folder holding a cache tag by the specification, and Python's own cache folders, are left out; a tag
        with another signature or one that is a link marks nothing, and the notes folder's own tag is ignored."""
        notes = self._home / NOTES_FOLDER
        files = {
            ".ruff_cache/data": "x",
            f".ruff_cache/{CACHE_TAG}": CACHE_SIGNATURE,
            "tools/__pycache__/a.pyc": "x",
            f"wrong/{CACHE_TAG}": CACHE_SIGNATURE.lower(),
            "wrong/kept.md": "x",
            "linked/kept.md": "x",
            "real.tag": CACHE_SIGNATURE,
            CACHE_TAG: CACHE_SIGNATURE,
        }

        for name, text in files.items():
            (notes / name).parent.mkdir(parents=True, exist_ok=True)
            (notes / name).write_text(text, encoding="utf-8")
        (notes / "linked" / CACHE_TAG).symlink_to(notes / "real.tag")
        (notes / "link-to-cache").symlink_to(notes / ".ruff_cache")
        (notes / "tools" / "linked" / "__pycache__").parent.mkdir(parents=True)
        (notes / "tools" / "linked" / "__pycache__").symlink_to(notes / "wrong")
        self.assertEqual(self._run(), 0)
        with tarfile.open(self._today, mode="r:gz") as archive:
            names = {name.removeprefix("Documents/session-notes/") for name in archive.getnames()}

        self.assertTrue({"ai-config/INDEX.md", "wrong/kept.md", "linked/kept.md", CACHE_TAG} <= names)
        self.assertTrue({"link-to-cache", "tools/linked/__pycache__"} <= names)
        self.assertFalse({".ruff_cache", ".ruff_cache/data", "tools/__pycache__", "tools/__pycache__/a.pyc"} & names)

    def test_notes_holding_only_caches_make_no_copy(self) -> None:
        notes = self._home / NOTES_FOLDER
        cache = notes / "ai-config" / ".mypy_cache"

        (notes / "ai-config" / "INDEX.md").unlink()
        cache.mkdir()
        (cache / CACHE_TAG).write_text(CACHE_SIGNATURE, encoding="utf-8")
        (cache / "data.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self._run(), 1)
        self.assertFalse(self._today.exists())

    def test_only_the_newest_thirty_are_kept(self) -> None:
        self._snapshots.mkdir(parents=True)
        for day in range(1, 32):
            (self._snapshots / f"notes-2020-01-{day:02d}.tar.gz").touch()

        self.assertEqual(self._run(), 0)
        kept = sorted(path.name for path in self._snapshots.glob("notes-*.tar.gz"))

        self.assertEqual(len(kept), 30)
        self.assertEqual(kept[0], "notes-2020-01-03.tar.gz")
        self.assertIn(self._today.name, kept)

    def test_empty_notes_make_no_copy_and_keep_the_old_ones(self) -> None:
        notes = self._home / NOTES_FOLDER
        old = self._snapshots / "notes-2020-01-01.tar.gz"

        (notes / "ai-config" / "INDEX.md").unlink()
        (notes / "ai-config").rmdir()
        self._snapshots.mkdir(parents=True)
        old.touch()
        self.assertEqual(self._run(), 1)
        self.assertTrue(old.exists())
        self.assertFalse(self._today.exists())
        self.assertIn("노트 날마다 사본 실패", self._bulletin.read_text(encoding="utf-8"))

    def test_a_half_written_copy_left_by_a_stopped_run_is_removed(self) -> None:
        self._snapshots.mkdir(parents=True)
        (self._snapshots / ".partial-1.tar.gz").write_bytes(b"half")

        self.assertEqual(self._run(), 0)
        self.assertEqual(list(self._snapshots.glob(".partial-*")), [])

    def test_a_copy_already_being_made_is_left_alone(self) -> None:
        self._snapshots.mkdir(parents=True)
        with (self._snapshots / ".lock").open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self._run(), 1)
        self.assertFalse(self._today.exists())
        self.assertFalse(self._bulletin.exists())

    def test_a_file_a_session_shortens_while_it_is_read_goes_in_as_read(self) -> None:
        index = self._home / NOTES_FOLDER / "ai-config" / "INDEX.md"
        original = tarfile.TarFile.gettarinfo

        def shorten_after_listing(archive: tarfile.TarFile, name: str, arcname: str) -> tarfile.TarInfo:
            info = original(archive, name, arcname)

            if Path(name) == index:
                index.write_text("짧", encoding="utf-8")
            return info

        with mock.patch.object(tarfile.TarFile, "gettarinfo", shorten_after_listing):
            self.assertEqual(self._run(), 0)
        with tarfile.open(self._today, mode="r:gz") as archive:
            member = archive.extractfile("Documents/session-notes/ai-config/INDEX.md")
            content = member.read() if member else b""

        self.assertEqual(content.decode("utf-8"), "짧")

    def _run(self) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result: int = notes_snapshot.main()

        return result


if __name__ == "__main__":
    unittest.main()
