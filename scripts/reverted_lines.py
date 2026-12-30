"""Find the changes of earlier commits that a pull request turns back to the text they replaced.

A deferred piece of work carried onto a new branch by copying whole files from an older branch or folder brings back
the old text of every line another pull request changed since (2026-12-22: a ttogallae pull request turned three lines
of its task list back to their text of five days earlier, and only a later pull request noticed). pr-merge.py stops a
pull request whose change does that unless its body names the commit, so a revert that is meant goes through and one
that is not is caught before the base holds it.

The signature is narrow, so ordinary edits of old lines pass: an earlier commit replaced X with L as the k-th line of
one hunk, and this change replaces L with X as the i-th line of one hunk, line for line in both, and it does so for
every line that commit replaced in place in the file and still wrote at the base is changed too, as a copy of the
file from before that commit does (one written over again later may come back older still). L's commit
and its place in that commit are found by blaming the lines this change removes at the point where it leaves the
base. Lines without a letter or digit (blank lines, braces) never count, and only files that stay regular files are
read. Turning back one line of a larger change, such as an import line, passes: on the last 120 merges of the shared
configuration, counting single lines stopped 13 of them, mostly imports and common code lines (2026-12-30).
The check misses a line the earlier commit only added or only deleted, a hunk whose lines shift against each other,
a copy that also edits one of that commit's lines for its own work, a merge commit's lines, and text older than the
commit that last wrote the line (a row moved through two states and copied back from the
first); the plan names these limits (plan-merge-tool-commit-skill.md, 2026-12-30).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from integration_commands import CommandError, run_binary_command

_DECODE_ERRORS = "surrogateescape"
_DISPLAY_ERRORS = "replace"
_ENCODING = "utf-8"
_BYTE_ENCODING = "latin-1"
_GIT_PREFIX = ("git", "-c", "core.quotePath=false", "--literal-pathspecs", "-C")
_HUNK_HEADER = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? \+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@"
)
_BLAME_HEADER = re.compile(r"^(?P<commit>[0-9a-f]{40,64}) (?P<earlier_line>\d+) \d+(?: \d+)?$")
_QUOTED_ESCAPE = re.compile(r"\\(?:([0-7]{3})|(.))")
_QUOTED_CHARACTERS = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
_FILENAME_PREFIX = "filename "
_BLAME_CONTENT_PREFIX = "\t"
_REMOVED_PREFIX = "-"
_ADDED_PREFIX = "+"
_QUOTE = '"'
_NAME_SEPARATOR = "\0"
_LINE_SEPARATOR = "\n"
_BODY_COMMIT = re.compile(r"(?<![0-9a-z])[0-9a-f]{7,64}(?![0-9a-z])")
_BODY_PULL_REQUEST = re.compile(r"(?:(?<![0-9a-z_/#])#|/pull/)(\d+)(?![0-9])")
_SUBJECT_PULL_REQUEST = re.compile(r"\(#(\d+)\)\s*$")
_REVERT_WORDS = ("revert", "되돌")
_REGULAR_FILE_MODES = frozenset({"100644", "100755"})
_RAW_MODIFIED = "M"
_RAW_FIELD_COUNT = 5
_NO_COMMON_ANCESTOR = 1
_DIFF_OPTIONS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames")


@dataclass(frozen=True)
class RevertedChange:
    """An earlier commit whose change to one file the head turns back: the head's line numbers and one such line."""

    commit: str
    subject: str
    pull_request: str | None
    path: str
    head_lines: tuple[int, ...]
    sample: str


@dataclass
class _Hunk:
    old_start: int
    new_start: int
    old_count: int
    new_count: int
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)

    def replaced_text(self, earlier_line: int) -> str | None:
        """The line this hunk removed at the place where it wrote the given line, when it replaced one there."""
        offset = earlier_line - self.new_start

        return self.removed[offset] if 0 <= offset < min(len(self.added), len(self.removed)) else None

    def is_complete(self) -> bool:
        return len(self.removed) >= self.old_count and len(self.added) >= self.new_count


@dataclass(frozen=True)
class _BlamedLine:
    commit: str
    path: str
    earlier_line: int


@dataclass(frozen=True)
class _RestoredLine:
    head_line: int
    text: str


def find_reverted_changes(root: Path, base: str, head: str, body: str) -> tuple[RevertedChange, ...]:
    """The changes of earlier commits on the base that the head turns back, apart from those the body names as
    reverted on purpose; histories with no common commit share no change to turn back."""
    result = run_binary_command([*_GIT_PREFIX, str(root), "merge-base", base, head])

    if result.returncode == 0:
        start = result.stdout.decode(_ENCODING, _DECODE_ERRORS).strip()
        reader = _CommitReader(root)
        found = [change for path in _list_changed_paths(root, start, head) for change in reader.find(start, head, path)]

        return tuple(change for change in found if not _is_named_in_body(change, body))
    elif result.returncode == _NO_COMMON_ANCESTOR and not result.stderr.strip():
        return ()
    else:
        raise CommandError(
            f"git merge-base {base} {head} failed: {result.stderr.decode(_ENCODING, _DISPLAY_ERRORS).strip()}"
        )


class _CommitReader:
    """Reads each earlier commit's hunks once, however many files and hunks point at it."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._hunks: dict[tuple[str, str], list[_Hunk]] = {}

    def find(self, start: str, head: str, path: str) -> list[RevertedChange]:
        hunks = [hunk for hunk in _read_hunks(self._root, start, head, path) if _has_meaningful_pair(hunk)]
        ranges = [(hunk.old_start, min(len(hunk.removed), len(hunk.added))) for hunk in hunks]
        blamed = iter(_blame_lines(self._root, start, path, ranges) if ranges else [])
        restored: dict[tuple[str, str], list[_RestoredLine]] = {}
        changed: set[tuple[str, str, int]] = set()

        for hunk, (_, count) in zip(hunks, ranges):
            for offset, line in zip(range(count), blamed):
                key = (line.commit, line.path)

                changed.add((*key, line.earlier_line))
                if _is_restored(hunk.added[offset], line.earlier_line, self._read(key)):
                    restored.setdefault(key, []).append(_RestoredLine(hunk.new_start + offset, hunk.added[offset]))
        whole_file = _blame_lines(self._root, start, path, []) if restored else []

        return [
            self._make_change(key, path, lines)
            for key, lines in restored.items()
            if self._is_whole(key, changed, whole_file)
        ]

    def _read(self, key: tuple[str, str]) -> list[_Hunk]:
        if key not in self._hunks:
            self._hunks[key] = _read_commit_hunks(self._root, *key)
        return self._hunks[key]

    def _make_change(self, key: tuple[str, str], path: str, lines: Sequence[_RestoredLine]) -> RevertedChange:
        subject = _git_text(self._root, "log", "-1", "--format=%s", key[0]).strip()
        number = _SUBJECT_PULL_REQUEST.search(subject)

        return RevertedChange(
            key[0],
            _make_printable(subject),
            number.group(1) if number else None,
            _make_printable(path),
            tuple(line.head_line for line in lines),
            _make_printable(lines[0].text),
        )

    def _is_whole(
        self, key: tuple[str, str], changed: set[tuple[str, str, int]], whole_file: Sequence[_BlamedLine]
    ) -> bool:
        """Whether the head changes every line the commit replaced in place that the base still has from it, as a
        copy from before the commit does; a line a later commit changed again may come back older still."""
        earlier = self._read(key)
        live = [
            line
            for line in whole_file
            if (line.commit, line.path) == key and _is_meaningful(_find_replaced_text(line.earlier_line, earlier) or "")
        ]

        return all((*key, line.earlier_line) in changed for line in live)


def _list_changed_paths(root: Path, start: str, head: str) -> list[str]:
    """Files modified in place that stay regular files: a submodule or link has no lines to blame."""
    fields = _git_text(root, "diff", "--raw", "-z", *_DIFF_OPTIONS, start, head).split(_NAME_SEPARATOR)
    pairs = zip(fields[0::2], fields[1::2])

    return [path for status, path in pairs if _is_modified_regular_file(status)]


def _is_modified_regular_file(status: str) -> bool:
    """A raw diff status reads ":<old mode> <new mode> <old blob> <new blob> <letter>"."""
    parts = status.lstrip(":").split()

    return len(parts) == _RAW_FIELD_COUNT and {parts[0], parts[1]} <= _REGULAR_FILE_MODES and parts[4] == _RAW_MODIFIED


def _has_meaningful_pair(hunk: _Hunk) -> bool:
    return any(_is_meaningful(line) for line in hunk.added[: len(hunk.removed)])


def _is_restored(text: str, earlier_line: int, earlier: Sequence[_Hunk]) -> bool:
    """Whether the earlier commit wrote its line in place of this text, at the same place in one of its hunks."""
    return _is_meaningful(text) and _find_replaced_text(earlier_line, earlier) == text


def _find_replaced_text(earlier_line: int, earlier: Sequence[_Hunk]) -> str | None:
    return next((text for hunk in earlier if (text := hunk.replaced_text(earlier_line)) is not None), None)


def _blame_lines(root: Path, start: str, path: str, ranges: Sequence[tuple[int, int]]) -> list[_BlamedLine]:
    """Each line's last writer, its file's name there, and its line number in that commit, for the given ranges in
    order or the whole file; porcelain output names a commit's file only at the commit's first line."""
    limits = [argument for first, count in ranges for argument in ("-L", f"{first},+{count}")]
    output = _git_text(root, "blame", "--porcelain", *limits, start, "--", path)
    names: dict[str, str] = {}
    blamed: list[_BlamedLine] = []
    commit = ""
    earlier_line = 0

    for line in output.split(_LINE_SEPARATOR):
        header = _BLAME_HEADER.match(line)

        if header is not None:
            commit = header.group("commit")
            earlier_line = int(header.group("earlier_line"))
        elif line.startswith(_FILENAME_PREFIX):
            names[commit] = _unquote_path(line[len(_FILENAME_PREFIX) :])
        elif line.startswith(_BLAME_CONTENT_PREFIX):
            blamed.append(_BlamedLine(commit, names.get(commit, path), earlier_line))
    return blamed


def _read_commit_hunks(root: Path, commit: str, path: str) -> list[_Hunk]:
    """The hunks a commit with one parent made in a file; a first commit replaced nothing, and a merge commit's first
    parent also lacks every line the merged branch brought, which blame gives to that branch's own commits."""
    parents = _git_text(root, "rev-list", "--parents", "-n", "1", commit).split()[1:]

    if len(parents) == 1:
        return _read_hunks(root, parents[0], commit, path)
    else:
        return []


def _read_hunks(root: Path, old: str, new: str, path: str) -> list[_Hunk]:
    """Hunks read by their counts, so the headers of a second diff of the same path (a type change) are not lines."""
    output = _git_text(root, "diff", "-U0", *_DIFF_OPTIONS, old, new, "--", path)
    hunks: list[_Hunk] = []

    for line in output.split(_LINE_SEPARATOR):
        header = _HUNK_HEADER.match(line)
        current = hunks[-1] if hunks and not hunks[-1].is_complete() else None

        if header is not None:
            hunks.append(_read_hunk_header(header))
        elif current is not None and line.startswith(_REMOVED_PREFIX) and len(current.removed) < current.old_count:
            current.removed.append(line[len(_REMOVED_PREFIX) :])
        elif current is not None and line.startswith(_ADDED_PREFIX) and len(current.added) < current.new_count:
            current.added.append(line[len(_ADDED_PREFIX) :])
    return hunks


def _read_hunk_header(header: re.Match[str]) -> _Hunk:
    """A count left out means one line, as unified diffs write it."""
    old_count = header.group("old_count")
    new_count = header.group("new_count")

    return _Hunk(
        int(header.group("old_start")),
        int(header.group("new_start")),
        int(old_count) if old_count is not None else 1,
        int(new_count) if new_count is not None else 1,
    )


def _unquote_path(name: str) -> str:
    """Git quotes a name with a quote mark, backslash, or control character even when it leaves other bytes as they
    are; the escapes are bytes, so the name is decoded the way every other git output here is."""
    if name.startswith(_QUOTE) and name.endswith(_QUOTE) and len(name) > 1:
        raw = name[1:-1].encode(_ENCODING, _DECODE_ERRORS)
        unescaped = _QUOTED_ESCAPE.sub(_unescape_byte, raw.decode(_BYTE_ENCODING))

        return unescaped.encode(_BYTE_ENCODING).decode(_ENCODING, _DECODE_ERRORS)
    else:
        return name


def _unescape_byte(match: re.Match[str]) -> str:
    octal, character = match.group(1), match.group(2)

    return chr(int(octal, 8)) if octal is not None else _QUOTED_CHARACTERS.get(character, character)


def _git_text(root: Path, *arguments: str) -> str:
    """Git's output read as UTF-8, with bytes that are not kept as they are, so any file's lines compare exactly."""
    command = [*_GIT_PREFIX, str(root), *arguments]
    result = run_binary_command(command)

    if result.returncode == 0:
        return result.stdout.decode(_ENCODING, _DECODE_ERRORS)
    else:
        raise CommandError(f"`{' '.join(command)}` failed: {result.stderr.decode(_ENCODING, _DISPLAY_ERRORS).strip()}")


def _make_printable(text: str) -> str:
    """Bytes that are not UTF-8 shown as replacement marks, so printing a name or subject never fails."""
    return text.encode(_ENCODING, _DECODE_ERRORS).decode(_ENCODING, _DISPLAY_ERRORS)


def _is_named_in_body(change: RevertedChange, body: str) -> bool:
    """Named on a line of the body that says it reverts, so a body that cites the pull request for context
    ("follows #243") does not let the check pass."""
    lines = [line.lower() for line in body.splitlines() if any(word in line.lower() for word in _REVERT_WORDS)]
    commits = [prefix for line in lines for prefix in _BODY_COMMIT.findall(line)]
    numbers = {number for line in lines for number in _BODY_PULL_REQUEST.findall(line)}

    return any(change.commit.startswith(prefix) for prefix in commits) or change.pull_request in numbers


def _is_meaningful(line: str) -> bool:
    return any(character.isalnum() for character in line)
