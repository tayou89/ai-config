#!/usr/bin/env python3
"""Number the clauses a change removes or rewords in a repository's Markdown sources, to start a shortening table.

`rule-writing` asks for one row per removed or reworded requirement when a change shortens or merges rule text.
Tables written by topic hid requirements, so the rows start from this list, cut from the changed text itself rather
than from the author's idea of a topic (decision 2026-11-26). By default it compares the point where the branch left
the upstream with the working tree, so work merged upstream since is not read as removed, and it reads a renamed
file at its old path in the base. It pairs lines with `difflib`: a removed line gives all its clauses, a rewritten
line the clauses its new text no longer has. Generated copies, headings, source pointers, and lines whose only change
is a decision date, spacing, or letter case get no number. It prints the marker that `report_check.py` reads to find
numbers no row covers, the table header, and the numbered list for the report's appendix.
"""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from report_check import SHORTENING_ENGLISH_COLUMNS, SHORTENING_KOREAN_COLUMNS, SHORTENING_MARKER

_UPSTREAM = "origin/HEAD"
_UPSTREAM_FALLBACK = "origin/main"
_HEAD = "HEAD"
_WORKING_TREE = "worktree"
_DATE = r"(?:\d{4}-)?\d{2}-\d{2}"
_DATES = rf"{_DATE}(?:(?:,\s*|\s+and\s+|\s+to\s+){_DATE})*"
_DATE_LABEL = r"(?:user )?(?:decisions?|corrections?|corrected)(?: and (?:decisions?|corrections?))?"
_DATE_MARK = re.compile(rf"\s*\({_DATE_LABEL},?\s+{_DATES}(?:;\s*{_DATE_LABEL},?\s+{_DATES})*\)")
_CLAUSE_BREAK = re.compile(r";\s+|:\s+|,\s+(?:and|or)\s+|(?<=[.!?])\s+")
_LIST_MARK = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")
_PARENTHESIS_STEPS = {"(": 1, ")": -1}
_CODE_MARK = "`"
_MASK = "_"
_FRONT_MATTER = "---"
_GENERATED_MARK = "Generated from"
_SKIPPED_PREFIXES = ("#", "<!-- Adapted from")
_TWO_PATH_STATUSES = ("R", "C")
_CHANGED_TAGS = frozenset({"replace", "delete"})
_EQUAL_TAG = "equal"
_MARKDOWN_PATTERN = "*.md"
_MINIMUM_CLAUSE_LENGTH = 4
_ENCODING = "utf-8"
_EXIT_GIT_FAILURE = 2


@dataclass(frozen=True)
class _Place:
    path: str
    line: int


@dataclass(frozen=True)
class _Clause:
    """A removed or reworded clause as the base wrote it, with every place it was removed from."""

    text: str
    places: tuple[_Place, ...]


@dataclass(frozen=True)
class _Comparison:
    clauses: list[_Clause]
    unnumbered_lines: int


@dataclass(frozen=True)
class _Piece:
    text: str
    place: _Place


@dataclass(frozen=True)
class _FileChange:
    """A changed file's lines on both sides; the places name its base path, where the line numbers belong."""

    path: str
    old_lines: list[str]
    new_lines: list[str]


@dataclass(frozen=True)
class _FileComparison:
    pieces: list[_Piece]
    unnumbered_lines: frozenset[str]


@dataclass(frozen=True)
class _Labels:
    columns: tuple[str, ...]
    list_title: str
    place: str
    unnumbered: str


_KOREAN_LABELS = _Labels(
    columns=SHORTENING_KOREAN_COLUMNS,
    list_title="지우거나 고친 조각 {count}개({source})",
    place="{path} {line}줄",
    unnumbered="날짜 표시, 띄어쓰기, 대소문자만 바뀐 줄 {count}곳은 번호를 받지 않았습니다(같은 줄은 한 번만 셈).",
)
_ENGLISH_LABELS = _Labels(
    columns=SHORTENING_ENGLISH_COLUMNS,
    list_title="Removed or reworded clauses: {count} ({source})",
    place="{path} line {line}",
    unnumbered="{count} lines whose only change is a decision date, spacing, or letter case have no number (the same line counted once).",
)


def main(arguments: Sequence[str]) -> int:
    try:
        options = _parse_options(arguments)
        root = Path(_run_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        base = _resolve_base(root, options.base, options.head)
        head_name = _shorten_revision(root, options.head) if options.head else _WORKING_TREE
        comparison = _compare_sources(root, base, options.head)
        labels = _ENGLISH_LABELS if options.english else _KOREAN_LABELS

        print(_format_rows(comparison, f"{_shorten_revision(root, base)}..{head_name}", labels))
        return 0
    except subprocess.CalledProcessError as error:
        print(f"shortening_rows.py: git failed: {error.stderr.strip()}", file=sys.stderr)
        return _EXIT_GIT_FAILURE


def _parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Number removed or reworded rule clauses for a shortening table.")

    parser.add_argument(
        "--base",
        help=f"revision to compare against (default: where the head left {_UPSTREAM}, or {_UPSTREAM_FALLBACK})",
    )
    parser.add_argument("--head", help="revision to compare instead of the working tree")
    parser.add_argument("--english", action="store_true", help="print the English header and list")
    return parser.parse_args(arguments)


def _resolve_base(root: Path, base: str | None, head: str | None) -> str:
    """The given base, or where the head left the upstream, so work merged there since is not read as removed."""
    if base:
        return base
    else:
        return _run_git(root, "merge-base", _find_upstream(root), head or _HEAD).strip()


def _find_upstream(root: Path) -> str:
    """The remote's default branch: a clone sets origin/HEAD, but a remote added by hand may lack it."""
    if _has_revision(root, _UPSTREAM):
        return _UPSTREAM
    else:
        return _UPSTREAM_FALLBACK


def _compare_sources(root: Path, base: str, head: str | None) -> _Comparison:
    revisions = [base, head] if head else [base]
    changes = [
        _FileChange(old_path, _read_lines(root, base, old_path), _read_head_lines(root, head, new_path))
        for old_path, new_path in _list_path_pairs(root, revisions)
    ]
    comparisons = [
        _compare_file(change) for change in changes if not _is_generated(change.new_lines or change.old_lines)
    ]
    pieces = [piece for comparison in comparisons for piece in comparison.pieces]
    unnumbered = frozenset().union(*(comparison.unnumbered_lines for comparison in comparisons))

    return _Comparison(_merge_same_clauses(pieces), len(unnumbered))


def _list_path_pairs(root: Path, revisions: list[str]) -> list[tuple[str, str]]:
    """(base path, head path) for each changed Markdown file, so a renamed file is read at its old path in the base."""
    fields = _run_git(root, "diff", "--name-status", "-z", "-M", *revisions, "--", _MARKDOWN_PATTERN).split("\0")
    pairs = []
    index = 0

    while index + 1 < len(fields):
        path_count = 2 if fields[index].startswith(_TWO_PATH_STATUSES) else 1
        paths = fields[index + 1 : index + 1 + path_count]

        pairs.append((paths[0], paths[-1]))
        index += 1 + path_count
    return pairs


def _compare_file(change: _FileChange) -> _FileComparison:
    old_keys = [_normalize(line) for line in change.old_lines]
    opcodes = difflib.SequenceMatcher(
        a=old_keys,
        b=[_normalize(line) for line in change.new_lines],
        autojunk=False,
    ).get_opcodes()
    pieces = [
        piece
        for tag, old_start, old_end, new_start, new_end in opcodes
        if tag in _CHANGED_TAGS
        for piece in _list_removed_pieces(change, range(old_start, old_end), change.new_lines[new_start:new_end])
    ]
    unnumbered = frozenset(
        old_keys[index]
        for tag, old_start, old_end, new_start, _ in opcodes
        if tag == _EQUAL_TAG
        for index in range(old_start, old_end)
        if change.old_lines[index] != change.new_lines[index - old_start + new_start]
    )

    return _FileComparison(pieces, unnumbered)


def _list_removed_pieces(change: _FileChange, old_indexes: range, new_lines: list[str]) -> Iterator[_Piece]:
    """The old clauses the paired new lines no longer have, compared clause by clause so an added exception counts."""
    kept = {_normalize(clause) for line in new_lines for clause in _split_clauses(line)}

    return (
        _Piece(clause, _Place(change.path, index + 1))
        for index in old_indexes
        if not change.old_lines[index].lstrip().startswith(_SKIPPED_PREFIXES)
        for clause in _split_clauses(change.old_lines[index])
        if _normalize(clause) not in kept
    )


def _split_clauses(line: str) -> list[str]:
    text = _LIST_MARK.sub("", _DATE_MARK.sub("", line).strip())
    breaks = [position for match in _CLAUSE_BREAK.finditer(_mask_nested(text)) for position in match.span()]
    bounds = [0, *breaks, len(text)]
    parts = [text[start:end] for start, end in zip(bounds[::2], bounds[1::2])]

    return [part for part in parts if len(_normalize(part)) >= _MINIMUM_CLAUSE_LENGTH]


def _mask_nested(text: str) -> str:
    """The text with the inside of parentheses and code spans masked, so no clause ends inside them."""
    depth = 0
    in_code = False
    masked = []

    for character in text:
        in_code = in_code != (character == _CODE_MARK)
        depth = depth if in_code else max(depth + _PARENTHESIS_STEPS.get(character, 0), 0)

        masked.append(_MASK if in_code or depth else character)
    return "".join(masked)


def _normalize(text: str) -> str:
    return " ".join(_DATE_MARK.sub("", text).split()).rstrip(".").casefold()


def _merge_same_clauses(pieces: list[_Piece]) -> list[_Clause]:
    """One number for the same clause removed from several files, such as a rule and its hand-adapted copy."""
    texts: dict[str, str] = {}
    places: dict[str, list[_Place]] = {}

    for piece in pieces:
        key = _normalize(piece.text)

        texts.setdefault(key, piece.text)
        places.setdefault(key, []).append(piece.place)
    return [_Clause(text, tuple(places[key])) for key, text in texts.items()]


def _format_rows(comparison: _Comparison, source: str, labels: _Labels) -> str:
    count = len(comparison.clauses)
    marker = SHORTENING_MARKER.format(source=source, count=count)
    header = f"| {' | '.join(labels.columns)} |"
    divider = "|" + " --- |" * len(labels.columns)
    title = labels.list_title.format(count=count, source=source)
    items = [
        f'> {number}. "{clause.text}" — {", ".join(_format_place(place, labels) for place in clause.places)}'
        for number, clause in enumerate(comparison.clauses, start=1)
    ]
    unnumbered = labels.unnumbered.format(count=comparison.unnumbered_lines)
    note = [">", f"> {unnumbered}"] if comparison.unnumbered_lines else []

    return "\n".join([marker, header, divider, "", f"> [!note]- {title}", *items, *note])


def _format_place(place: _Place, labels: _Labels) -> str:
    return labels.place.format(path=place.path, line=place.line)


def _read_head_lines(root: Path, head: str | None, path: str) -> list[str]:
    target = root / path

    if head:
        return _read_lines(root, head, path)
    elif target.is_file():
        return target.read_text(encoding=_ENCODING).splitlines()
    else:
        return []


def _read_lines(root: Path, revision: str, path: str) -> list[str]:
    """A file's lines at a revision, or none when the file did not exist there."""
    result = _call_git(root, "show", f"{revision}:{path}", is_checked=False)

    return result.stdout.splitlines() if result.returncode == 0 else []


def _shorten_revision(root: Path, revision: str) -> str:
    return _run_git(root, "rev-parse", "--short", revision).strip()


def _run_git(root: Path, *arguments: str) -> str:
    return _call_git(root, *arguments, is_checked=True).stdout


def _call_git(root: Path, *arguments: str, is_checked: bool) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        encoding=_ENCODING,
        check=is_checked,
    )


def _has_revision(root: Path, revision: str) -> bool:
    result = _call_git(root, "rev-parse", "--verify", "--quiet", revision, is_checked=False)

    return result.returncode == 0


def _is_generated(lines: list[str]) -> bool:
    """A copy a script writes, whose mark is the first line after the front matter when it has one."""
    body = _skip_front_matter(lines)
    first_line = next((line for line in body if line.strip()), "")

    return _GENERATED_MARK in first_line


def _skip_front_matter(lines: list[str]) -> list[str]:
    if lines and lines[0] == _FRONT_MATTER and _FRONT_MATTER in lines[1:]:
        return lines[lines.index(_FRONT_MATTER, 1) + 1 :]
    else:
        return lines


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
