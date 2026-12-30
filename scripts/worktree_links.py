#!/usr/bin/env python3
"""Keep notes links into a task's worktree opening once the worktree is removed.

    python3 ~/.claude/scripts/worktree_links.py [--apply] [--log <file>] [<notes folder> ...]

A session working in a task's worktree links the files it changes there from its notes (reports, plans, review
packets), since the original checkout shows the base branch until the merge. Once the worktree is removed, those links
open nothing (2026-12-30: 593 links in ai-config's reports, plans, and review packets, reported by the personal-website
master). So worktree-cleanup.py, once it has proved the work integrated and right before it removes the folder, points
links into that worktree, wherever the worktree lies, at the same file in the original checkout, and this file run by
hand does the same for worktrees under .claude/worktrees/ already gone, such as an unchanged subagent worktree Claude
Code removes by itself or one removed before this existed. It cannot tell whether such a gone worktree's work was
merged, so there a link opens the original checkout's file of the same path as it is now.

A link is a Markdown link destination outside code (an inline link or image closed by its parenthesis, a reference
definition, or a file URL autolink, inside a quote or callout too) whose path, read as a file URL or a plain absolute
path, lies inside the worktree. It is pointed at the same path in the original checkout only when that file is there:
in the cleanup, when the base that proved the merge holds it, the original checkout has it on disk, or the cleanup is
about to copy it there (a plan); by hand, when the worktree folder is gone, the original checkout is a Git checkout,
and it has the file on disk. A path with an empty, "." or ".." part, or one into a worktree folder of the original, is
never pointed, since stripping the worktree part would change what it names. Only the part naming the worktree changes,
so the anchor, title, and line number written after the link stay. Other links, those naming the worktree folder itself
included, are left and counted. Bare paths and paths in code are records of where work ran, not links, and stay.

Notes are the Markdown files under ~/Documents/session-notes, apart from review records, which keep what a reviewer
was given and wrote, and files in hidden folders or folders named backup or ending in -backup. Of a review only its
packet (review-packet-<topic>.md) is the author's note: every other file whose name starts with review-, whatever
follows, and every file in a folder named reviews is a record, as are Codex briefs and results and transcripts. A
stand-in reviewer's answer has no set name (2026-12-30: 47 answers such as review-<topic>-answer.md,
review-<topic>.answer.md, and review-result-<topic>.md had no brief beside them), so a review file is told by where it
lies and its review- name rather than by a brief beside it; a note an author names review- or keeps in reviews/ other
than a packet is left too, and a reviewer's answer kept elsewhere under another name is not told from a note.

Other sessions write notes at the same time, and a note's author keeps it (collaboration-core, one writer), so this
changes nothing but link paths, the way any session may change its own rows of a notes index after reading it again
(report-writing "Notes folders"): it replaces an ordinary file through an atomic rename only while it still holds the
bytes read (atomic_write.replace_file_if_unchanged), trying again on fresh bytes up to three times and otherwise leaving
the file and naming it. A write between that last comparison and the rename is not seen. A changed note gets a new
content hash, so the knowledge vault's weekly run may read it again; --log writes each change's hashes, which check a
copy of the notes taken before the run when undoing it, so take that copy first.

Without --apply it changes nothing and prints what it would change.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from atomic_write import read_ordinary_bytes, replace_file_if_unchanged

NOTES_ROOT = Path.home() / "Documents" / "session-notes"
_ENCODING = "utf-8"
_MARKDOWN_SUFFIX = ".md"
_WORKTREES_PART = "/.claude/worktrees/"
_WORKTREES_INNER_PREFIX = ".claude/worktrees/"
_REPOSITORY_ENTRY = ".git"
_FILE_SCHEME = "file://"
_SEPARATOR = "/"
_ANGLE_OPEN = "<"
_ANGLE_CLOSE = ">"
_PERCENT = "%"
_BACKTICK = "\x60"
_QUOTE_MARK = ">"
_REVIEW_PREFIX = "review-"
_PACKET_PREFIX = "review-packet-"
_REVIEWS_FOLDER = "reviews"
_RECORD_PREFIXES = (_REVIEW_PREFIX, "codex-brief-", "codex-result-", "transcript-")
_BACKUP_NAMES = frozenset({"backup", "backups"})
_BACKUP_SUFFIXES = ("-backup", "-backups")
_HIDDEN_PREFIX = "."
_UNCLEAN_PARTS = frozenset({"", ".", ".."})
_UNANGLED_UNSAFE = frozenset(" \t()")
_NUL = "\x00"
_LINE_BREAKS = "\r\n"
_REPLACE_ATTEMPTS = 3
_MAX_SHOWN_FILES = 5
_EXIT_DONE = 0
_EXIT_UNFINISHED = 2
_TITLE = r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?"""
_DESTINATION = r"(<[^<>\n]*>|[^\s()<>]+(?:\([^\s()]*\)[^\s()<>]*)*)"
_INLINE_LINK = re.compile(rf"(?<!\\)(?:\\\\)*\]\([ \t]*{_DESTINATION}{_TITLE}[ \t]*\)")
_REFERENCE_DEFINITION = re.compile(rf"(?:[ \t]*>)*[ \t]{{0,3}}\[[^\]\n]+\]:[ \t]*{_DESTINATION}{_TITLE}[ \t]*")
_AUTOLINK = re.compile(r"<(file://[^<>\s]*)>")
_QUOTE_PREFIX = re.compile(r"(?:[ \t]*>)*")
_FENCE = re.compile(r"[ \t]*(\x60{3,}|~{3,})(.*)")
_BACKTICK_RUN = re.compile(r"\x60+")
_BLANK_LINE = re.compile(r"\n(?:[ \t]*>)*[ \t]*(?:\n|$)")
_URL_TAIL = re.compile(r"[#?]")
_GONE_WORKTREE_PATH = re.compile(r"(/.+?)/\.claude/worktrees/([^/]+)(?:/(.*))?")
_GONE_WORKTREE_HINTS = (_WORKTREES_PART.encode(_ENCODING),)


@dataclass(frozen=True)
class _LinkTarget:
    """A link path inside a worktree: the worktree prefix as the link writes it, the original checkout to point it
    at as it should be written, and the path below both ("" for the worktree folder itself)."""

    prefix: str
    original: str
    inner_path: str


@dataclass(frozen=True)
class _LinkPolicy:
    """Which link paths a run handles (read_target gives None for the rest), whether the original checkout holds each
    one's file, and byte strings one of which a note must hold to be read at all."""

    read_target: Callable[[str], _LinkTarget | None]
    is_held: Callable[[_LinkTarget], bool]
    hints: tuple[bytes, ...]


@dataclass(frozen=True)
class _TextChange:
    text: str
    moved: int
    left: list[str]


@dataclass(frozen=True)
class FileChange:
    path: Path
    moved: int
    left: list[str]
    written: bool
    busy: bool
    before_digest: str = ""
    after_digest: str = ""


@dataclass(frozen=True)
class NotesChange:
    files: list[FileChange]
    failed: list[Path]

    def count_moved(self) -> int:
        return sum(change.moved for change in self.files)

    def count_left(self) -> int:
        return sum(len(change.left) for change in self.files)

    def list_busy(self) -> list[Path]:
        return [change.path for change in self.files if change.busy]


def point_links_to_original(
    worktree: Path,
    original: Path,
    is_held: Callable[[str], bool],
    root: Path = NOTES_ROOT,
) -> NotesChange:
    """Points notes links into this worktree at the original checkout wherever is_held(path from the top) says the
    file is there."""
    return _change_notes(root, _make_worktree_policy(worktree, original, is_held), True, None)


def preview_links_to_original(
    worktree: Path,
    original: Path,
    is_held: Callable[[str], bool],
    root: Path = NOTES_ROOT,
) -> NotesChange:
    """What point_links_to_original would change, changing nothing."""
    return _change_notes(root, _make_worktree_policy(worktree, original, is_held), False, None)


def count_worktree_links(worktree: Path, original: Path, root: Path = NOTES_ROOT) -> NotesChange:
    """Every notes link into this worktree, all counted as left, changing nothing."""
    return _change_notes(root, _make_worktree_policy(worktree, original, _is_never_held), False, None)


def describe_change(change: NotesChange, applied: bool) -> str:
    """One paragraph for the person running it: what moved, what stays, and what could not be changed."""
    verb = _choose_verb(applied)
    moved_files = [item for item in change.files if item.moved]
    left_files = [item.path for item in change.files if item.left]
    lines = [f"{verb} {change.count_moved()} notes link(s) in {len(moved_files)} file(s) at the original checkout."]

    if left_files:
        lines.append(
            f"Left {change.count_left()} link(s) that name the worktree folder itself or a file the original checkout lacks, in {_show_files(left_files)}."
        )
    if change.list_busy():
        lines.append(
            f"Could not change {_show_files(change.list_busy())}, which another writer kept changing; run worktree_links.py --apply later."
        )
    if change.failed:
        lines.append(f"Could not read or change {_show_files(change.failed)}.")
    return " ".join(lines)


def main(arguments: Sequence[str]) -> int:
    options = _parse_options(arguments)
    roots = options.folders or [NOTES_ROOT]
    missing = [root for root in roots if not root.is_dir()]

    if missing:
        print(f"No such notes folder: {_show_files(missing)}", file=sys.stderr)
        return _EXIT_UNFINISHED
    elif options.apply and options.log is not None:
        return _apply_with_log(roots, options.log)
    else:
        return _report_changes(
            [_change_notes(root, _make_gone_policy(), options.apply, None) for root in roots], options.apply
        )


def _apply_with_log(roots: Sequence[Path], log_path: Path) -> int:
    """The log is opened before the first note changes, so no change goes unrecorded."""
    try:
        with log_path.open("a", encoding=_ENCODING) as log:
            changes = [_change_notes(root, _make_gone_policy(), True, _make_log_writer(log)) for root in roots]
    except OSError as error:
        print(f"Could not write the log {log_path}: {error}", file=sys.stderr)
        return _EXIT_UNFINISHED
    else:
        return _report_changes(changes, True)


def _report_changes(changes: Sequence[NotesChange], applied: bool) -> int:
    for change in changes:
        _print_change(change, applied)
    return _EXIT_UNFINISHED if any(change.list_busy() or change.failed for change in changes) else _EXIT_DONE


def _parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Point notes links into removed task worktrees at the same file in the original checkout."
    )

    parser.add_argument("folders", nargs="*", type=Path, help=f"notes folders to search (default: {NOTES_ROOT})")
    parser.add_argument(
        "--apply", action="store_true", help="change the notes; without it, only show what would change"
    )
    parser.add_argument(
        "--log", type=Path, help="with --apply, add one JSON line per changed note: its path, hashes, and links moved"
    )
    return parser.parse_args(arguments)


def _make_gone_policy() -> _LinkPolicy:
    return _LinkPolicy(_read_gone_worktree_target, _has_original_file, _GONE_WORKTREE_HINTS)


def _has_original_file(target: _LinkTarget) -> bool:
    return (Path(target.original) / target.inner_path).exists()


def _make_worktree_policy(worktree: Path, original: Path, is_held: Callable[[str], bool]) -> _LinkPolicy:
    """Links match the worktree as cleanup resolved it, or any written path that resolves to it, such as /var for
    /private/var on macOS; a worktree inside the original checkout keeps the written form of the original's path."""
    resolved = str(worktree.resolve())
    name = worktree.name
    hints = (name.encode(_ENCODING), urllib.parse.quote(name).encode(_ENCODING))

    def is_target_held(target: _LinkTarget) -> bool:
        return is_held(target.inner_path)

    def read_target(path: str) -> _LinkTarget | None:
        prefix = _find_worktree_prefix(path, name, resolved)

        if prefix is None:
            return None
        else:
            written_original = _read_written_original(prefix, name, original)

            return _LinkTarget(prefix, written_original, _trim_inner_path(path[len(prefix) :]))

    return _LinkPolicy(read_target, is_target_held, hints)


def _find_worktree_prefix(path: str, name: str, resolved: str) -> str | None:
    ending = _SEPARATOR + name
    position = path.find(ending)

    while position >= 0:
        end = position + len(ending)
        prefix = path[:end]

        if path[end : end + 1] in ("", _SEPARATOR) and (prefix == resolved or os.path.realpath(prefix) == resolved):
            return prefix
        else:
            position = path.find(ending, position + 1)
    return None


def _read_written_original(prefix: str, name: str, original: Path) -> str:
    """The original checkout as the link writes it when the worktree sits in its .claude/worktrees/ folder, else the
    original checkout's own path."""
    inner_part = f"{_WORKTREES_PART}{name}"
    written = prefix[: -len(inner_part)]

    if prefix.endswith(inner_part) and os.path.realpath(written) == str(original.resolve()):
        return written
    else:
        return str(original)


def _read_gone_worktree_target(path: str) -> _LinkTarget | None:
    match = _GONE_WORKTREE_PATH.fullmatch(path)

    if match is None:
        return None
    else:
        original = Path(match[1])
        worktree = original / _WORKTREES_INNER_PREFIX / match[2]

        if _is_missing_path(worktree) and (original / _REPOSITORY_ENTRY).exists():
            return _LinkTarget(f"{match[1]}{_WORKTREES_PART}{match[2]}", match[1], _trim_inner_path(match[3] or ""))
        else:
            return None


def _trim_inner_path(raw_inner: str) -> str:
    """One separator on each side goes, so a folder link ending in "/" still names that folder, while a doubled one
    stays for the unclean-path check."""
    return raw_inner.removeprefix(_SEPARATOR).removesuffix(_SEPARATOR)


def _is_missing_path(path: Path) -> bool:
    """Only an answer that nothing is there counts: a folder that cannot be read may still hold the worktree."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    else:
        return False


def _is_never_held(inner_path: str) -> bool:
    return False


def _make_log_writer(log: TextIO) -> Callable[[FileChange], None]:
    def record(change: FileChange) -> None:
        entry = {
            "file": str(change.path),
            "before_sha256": change.before_digest,
            "after_sha256": change.after_digest,
            "moved": change.moved,
        }

        log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        log.flush()

    return record


def _choose_verb(applied: bool) -> str:
    return "Pointed" if applied else "Would point"


def _print_change(change: NotesChange, applied: bool) -> None:
    verb = _choose_verb(applied)

    for item in change.files:
        if item.moved:
            print(f"{verb} {item.moved} link(s) at the original checkout in {item.path}")
    print(describe_change(change, applied))


def _show_files(paths: Sequence[Path]) -> str:
    shown = ", ".join(str(path) for path in paths[:_MAX_SHOWN_FILES])
    rest = len(paths) - _MAX_SHOWN_FILES

    return f"{shown} and {rest} more" if rest > 0 else shown


def _change_notes(
    root: Path,
    policy: _LinkPolicy,
    apply: bool,
    record: Callable[[FileChange], None] | None,
) -> NotesChange:
    files: list[FileChange] = []
    failed: list[Path] = []

    for path in _list_notes_files(root, failed):
        try:
            change = _apply_file(path, policy) if apply else _preview_file(path, policy)
        except (OSError, UnicodeDecodeError):
            failed.append(path)
        else:
            if change.moved or change.left or change.busy:
                files.append(change)
            if record is not None and change.written:
                record(change)
    return NotesChange(files, failed)


def _list_notes_files(root: Path, failed: list[Path]) -> list[Path]:
    """Markdown notes under root, sorted, without review records or hidden and backup folders; links are not
    followed, and a folder that cannot be listed is added to failed rather than passed over in silence."""
    found: list[Path] = []

    def add_failed(error: OSError) -> None:
        failed.append(Path(error.filename) if error.filename else root)

    is_review_root = _is_review_folder(root.absolute()) or _is_review_folder(root.resolve())

    for folder, folders, names in os.walk(root, onerror=add_failed):
        is_review_folder = is_review_root or _is_review_folder(Path(folder))

        folders[:] = sorted(name for name in folders if _is_notes_folder(name))
        found += [Path(folder) / name for name in sorted(names) if _is_notes_file(name, is_review_folder)]
    return found


def _preview_file(path: Path, policy: _LinkPolicy) -> FileChange:
    """A link, or anything but an ordinary file, is no note, even when it became one after the listing."""
    data = read_ordinary_bytes(path)
    change = _change_text(data, policy) if data is not None else _TextChange("", 0, [])

    return FileChange(path, change.moved, change.left, False, False)


def _apply_file(path: Path, policy: _LinkPolicy) -> FileChange:
    """Tries again on fresh bytes while another writer changes the file between the read and the rename."""
    change = _TextChange("", 0, [])

    for _ in range(_REPLACE_ATTEMPTS):
        data = read_ordinary_bytes(path)

        if data is None:
            return FileChange(path, 0, [], False, False)
        else:
            change = _change_text(data, policy)
            replacement = change.text.encode(_ENCODING)

            if not change.moved:
                return FileChange(path, 0, change.left, False, False)
            elif replace_file_if_unchanged(path, data, replacement):
                return FileChange(path, change.moved, change.left, True, False, _digest(data), _digest(replacement))
    return FileChange(path, 0, change.left, False, True)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _change_text(data: bytes, policy: _LinkPolicy) -> _TextChange:
    if any(hint in data for hint in policy.hints):
        return _change_links(data.decode(_ENCODING), policy)
    else:
        return _TextChange("", 0, [])


def _change_links(text: str, policy: _LinkPolicy) -> _TextChange:
    pieces: list[str] = []
    left: list[str] = []
    moved = 0
    position = 0

    for start, end in _find_destinations(text):
        destination = text[start:end]
        target = policy.read_target(_read_link_path(destination))

        if target is not None:
            replacement = _move_destination(destination, target, policy)

            if replacement is None:
                left.append(destination)
            else:
                pieces += [text[position:start], replacement]
                position = end
                moved += 1
    pieces.append(text[position:])
    return _TextChange("".join(pieces), moved, left)


def _move_destination(destination: str, target: _LinkTarget, policy: _LinkPolicy) -> str | None:
    """The destination with its worktree prefix written as the original checkout, or None to leave it: the folder
    itself, an unclean path, a file the original lacks, or a prefix not written plainly enough to find again."""
    inner_parts = target.inner_path.split(_SEPARATOR)
    is_clean = _UNCLEAN_PARTS.isdisjoint(inner_parts) and not target.inner_path.startswith(_WORKTREES_INNER_PREFIX)

    if target.inner_path and is_clean and policy.is_held(target):
        return _rewrite_prefix(destination, target)
    else:
        return None


def _rewrite_prefix(destination: str, target: _LinkTarget) -> str | None:
    start = len(_ANGLE_OPEN) if destination.startswith(_ANGLE_OPEN) else 0
    start += len(_FILE_SCHEME) if destination.startswith(_FILE_SCHEME, start) else 0
    raw_end = _find_raw_prefix_end(destination, start, target.prefix)

    if raw_end is None:
        return None
    else:
        written = _write_original(destination, start, destination[start:raw_end], target)
        moved = destination[:start] + written + destination[raw_end:] if written is not None else ""
        expected = f"{target.original}{_SEPARATOR}{target.inner_path}"

        return moved if moved and _read_link_path(moved).rstrip(_SEPARATOR) == expected else None


def _write_original(destination: str, start: int, raw_prefix: str, target: _LinkTarget) -> str | None:
    """The original checkout as this link should write it: the written text before the worktree part when that part
    ends the prefix, so no other byte changes, else the original's path, percent-encoded in a file URL outside angle
    brackets or when the link already encodes; None for a plain path outside angle brackets that a space or
    parenthesis in the original's path would break."""
    worktree_part = raw_prefix.rfind(_WORKTREES_PART)
    kept = raw_prefix[:worktree_part] if worktree_part >= 0 else ""
    is_url = destination.startswith(_FILE_SCHEME, start - len(_FILE_SCHEME)) if start >= len(_FILE_SCHEME) else False
    is_angled = destination.startswith(_ANGLE_OPEN)

    if worktree_part >= 0 and urllib.parse.unquote(kept) == target.original:
        return kept
    elif _PERCENT in raw_prefix or (is_url and not is_angled):
        return urllib.parse.quote(target.original, safe=_SEPARATOR)
    elif is_angled or _UNANGLED_UNSAFE.isdisjoint(target.original):
        return target.original
    else:
        return None


def _find_raw_prefix_end(destination: str, start: int, prefix: str) -> int | None:
    """Where the written text that decodes to the worktree prefix ends, at a separator."""
    position = destination.find(_SEPARATOR, start + 1)

    while position >= 0:
        if urllib.parse.unquote(destination[start:position]) == prefix:
            return position
        else:
            position = destination.find(_SEPARATOR, position + 1)
    return None


def _read_link_path(destination: str) -> str:
    """The path a destination names, read as a file URL or a plain path, percent-decoded, without its # or ? part;
    empty for one holding a NUL, which no file path can."""
    bare = destination.removeprefix(_ANGLE_OPEN).removesuffix(_ANGLE_CLOSE)
    path = urllib.parse.unquote(_URL_TAIL.split(bare.removeprefix(_FILE_SCHEME), maxsplit=1)[0])

    return "" if _NUL in path else path


def _find_destinations(text: str) -> list[tuple[int, int]]:
    """Spans of link destinations outside fenced code blocks and code spans, in order."""
    fences = _find_fence_ranges(text)
    code = [*fences, *_find_code_span_ranges(text, fences)]
    spans: list[tuple[int, int]] = []
    offset = 0

    for line in text.splitlines(keepends=True):
        if not _is_inside_any(offset, fences):
            spans += _find_line_destinations(line, offset, code)
        offset += len(line)
    return spans


def _find_fence_ranges(text: str) -> list[tuple[int, int]]:
    """Fenced code blocks, inside quotes and callouts and at any indentation too, open to the end when unclosed."""
    ranges: list[tuple[int, int]] = []
    opening: tuple[int, str, int] | None = None
    offset = 0

    for line in text.splitlines(keepends=True):
        depth, fence = _read_fence(line)

        if opening is not None and depth < opening[0]:
            ranges.append((opening[2], offset))
            opening = None
        if opening is None and fence is not None and _is_opening_fence(fence):
            opening = (depth, fence[1], offset)
        elif opening is not None and fence is not None and _is_closing_fence(fence, depth, opening):
            ranges.append((opening[2], offset + len(line)))
            opening = None
        offset += len(line)
    if opening is not None:
        ranges.append((opening[2], len(text)))
    return ranges


def _read_fence(line: str) -> tuple[int, re.Match[str] | None]:
    prefix = _QUOTE_PREFIX.match(line)
    quotes = prefix[0] if prefix is not None else ""

    return quotes.count(_QUOTE_MARK), _FENCE.fullmatch(line[len(quotes) :].rstrip(_LINE_BREAKS))


def _is_opening_fence(fence: re.Match[str]) -> bool:
    """A backtick fence's info string may not hold a backtick (CommonMark 0.31, fenced code blocks)."""
    return not (fence[1].startswith(_BACKTICK) and _BACKTICK in fence[2])


def _is_closing_fence(fence: re.Match[str], depth: int, opening: tuple[int, str, int]) -> bool:
    return (
        depth == opening[0]
        and fence[1][0] == opening[1][0]
        and len(fence[1]) >= len(opening[1])
        and not fence[2].strip()
    )


def _find_code_span_ranges(text: str, fences: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Code spans: a run of backticks up to the next run of the same length before a blank line."""
    runs = [run for run in _BACKTICK_RUN.finditer(text) if not _is_inside_any(run.start(), fences)]
    spans: list[tuple[int, int]] = []
    index = 0

    while index < len(runs):
        closing = _find_closing_run(text, runs, index)

        if closing is None:
            index += 1
        else:
            spans.append((runs[index].start(), runs[closing].end()))
            index = closing + 1
    return spans


def _find_closing_run(text: str, runs: Sequence[re.Match[str]], index: int) -> int | None:
    blank = _BLANK_LINE.search(text, runs[index].end())
    limit = blank.start() if blank is not None else len(text)
    length = len(runs[index][0])

    return next(
        (
            later
            for later in range(index + 1, len(runs))
            if runs[later].start() < limit and len(runs[later][0]) == length
        ),
        None,
    )


def _find_line_destinations(line: str, offset: int, code: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Whole constructs, titles included, are taken leftmost and longest first and never overlap each other or code,
    so an autolink written in a title, or a link inside an autolink, is no link of its own."""
    reference = _REFERENCE_DEFINITION.fullmatch(line.rstrip(_LINE_BREAKS))
    found = [*([reference] if reference is not None else []), *_INLINE_LINK.finditer(line), *_AUTOLINK.finditer(line)]
    matches = sorted(found, key=lambda match: (match.start(0), -match.end(0)))
    taken: list[tuple[int, int]] = []
    spans: list[tuple[int, int]] = []

    for match in matches:
        construct = (offset + match.start(0), offset + match.end(0))

        if not _is_overlapping_any(construct, code) and not _is_overlapping_any(construct, taken):
            taken.append(construct)
            spans.append((offset + match.start(1), offset + match.end(1)))
    return sorted(spans)


def _is_overlapping_any(target: tuple[int, int], spans: Sequence[tuple[int, int]]) -> bool:
    return any(target[0] < end and start < target[1] for start, end in spans)


def _is_inside_any(position: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in spans)


def _is_notes_folder(name: str) -> bool:
    lowered = name.lower()

    return (
        not name.startswith(_HIDDEN_PREFIX) and lowered not in _BACKUP_NAMES and not lowered.endswith(_BACKUP_SUFFIXES)
    )


def _is_review_folder(folder: Path) -> bool:
    """outside-review keeps what a reviewer is given and writes in the notes' reviews folder; any folder on the path
    counts, so a reviews folder given as the notes folder, by a relative path or a link included, is not taken for
    notes."""
    return _REVIEWS_FOLDER in (part.lower() for part in folder.parts)


def _is_notes_file(name: str, is_review_folder: bool) -> bool:
    """By name and folder alone; a link or a folder with a notes name is left when it is read."""
    lowered = name.lower()
    is_packet = lowered.startswith(_PACKET_PREFIX)
    is_record = is_review_folder or lowered.startswith(_RECORD_PREFIXES)

    return name.endswith(_MARKDOWN_SUFFIX) and not name.startswith(_HIDDEN_PREFIX) and (is_packet or not is_record)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
