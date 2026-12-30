"""Find the decision and follow-up rows of a notes index left handed on or past their check, telling each once a day.

A user decision that another session carries out is one row of a table under a "Decisions" heading in the notes index
of its project, and a follow-up step a report hands to another owner is one row of a table under a "Follow-ups"
heading there; each state cell is a state word followed by the date of that change, and a received row names its next
check date (report-writing "Notes folders", user decisions, 2026-11-29 and 2026-12-05; decision rows from 2026-12-27).
A main session lists the rows still handed on and asks each owner about rows handed on more than a day earlier, and
about received rows whose check date has come (session-management). A decision table written before it had a next
check date column still reads; its received rows are named together once a day, since nothing would bring them back
otherwise. People edit the tables by hand, so every line of such a section that looks like a row but cannot be read is
named rather than skipped.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from atomic_write import read_ordinary_bytes, replace_file_if_unchanged
from integration_lock import hold_file_lock


class TableKind(str, Enum):
    DECISION = "decision"
    FOLLOW_UP = "follow-up"


_INDEX_FILE_NAME = "INDEX.md"
_NOTES_DIRECTORY = Path("Documents") / "session-notes"
_RECORD_DIRECTORY_NAME = "handed-decisions-notice"
_LOCK_FILE_NAME = "records.lock"
_ENCODING = "utf-8"
_HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>.*?)[ \t]*#*[ \t]*$")
_SECTION_KINDS = {
    "결정": TableKind.DECISION,
    "Decisions": TableKind.DECISION,
    "후속 일": TableKind.FOLLOW_UP,
    "Follow-ups": TableKind.FOLLOW_UP,
}
_FENCE = re.compile(r"^ {0,3}(?P<marks>\x60{3,}|~{3,})(?P<rest>.*)$")
_INDENTED_CODE = re.compile(r"^( {4}|\t)")
_SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")
_STATE_CELL = re.compile(r"^(?P<word>\D+?)[ \t]+(?:(?P<year>\d{4})-)?(?P<month>\d{1,2})-(?P<day>\d{1,2})(?![\d-])")
_CHECK_CELL = re.compile(r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})")
_REMOTE_NAME = re.compile(r"(?P<name>[^/:\\]+?)(?:\.git)?/?$")
_CELL_BORDER = re.compile(r"(?<!\\)\|")
_PIPE = "|"
_MARKS_GROUP = "marks"
_LEVEL_GROUP = "level"
_YEAR_GROUP = "year"
_WORD_GROUP = "word"
_MONTH_GROUP = "month"
_DAY_GROUP = "day"
_STATE_HEADERS = ("상태", "State")
_DECIDED_HEADERS = ("정한 날", "정한 날짜", "Date decided")
_OWNER_HEADERS = ("맡은 세션", "Owner session")
_WORDS_HEADERS = ("사용자 말과 날짜", "사용자 말(날짜)", "User's words with their date")
_STEP_HEADERS = ("할 일", "Step")
_DATE_HEADERS = ("날짜", "Date")
_REQUEST_HEADERS = ("요청한 문서", "Requesting document")
_APPROVAL_HEADERS = ("승인 근거", "Approval")
_CHECK_HEADERS = ("다음 확인일", "Next check date")
_TEXT_HEADERS = {TableKind.DECISION: _WORDS_HEADERS, TableKind.FOLLOW_UP: _STEP_HEADERS}
_REQUIRED_HEADERS = {
    TableKind.DECISION: (_STATE_HEADERS, _OWNER_HEADERS, _WORDS_HEADERS),
    TableKind.FOLLOW_UP: (
        _DATE_HEADERS,
        _STEP_HEADERS,
        _REQUEST_HEADERS,
        _APPROVAL_HEADERS,
        _OWNER_HEADERS,
        _STATE_HEADERS,
        _CHECK_HEADERS,
    ),
}
_HANDED_WORDS = ("맡김", "handed on")
_RECEIVED_WORDS = ("받음", "received")
_DONE_WORDS = ("끝남", "done")
_DECIDED_WORDS = ("정함", "decided")
_OPEN_WORDS = (*_HANDED_WORDS, *_RECEIVED_WORDS)
_STATE_WORDS = {
    TableKind.DECISION: (*_DECIDED_WORDS, *_OPEN_WORDS, *_DONE_WORDS),
    TableKind.FOLLOW_UP: (*_OPEN_WORDS, *_DONE_WORDS),
}
_OVERDUE_DAYS = 2
_WRITE_ATTEMPTS = 3
_NO_CHECK_CELL = "-"
_ESCAPED_PIPE = "\\|"
_LINE_BREAK_CHARACTERS = "\r\n"
_NEW_LINE = "\n"
_FUTURE_TYPING_DAYS = 31
_SHOWN_LIMIT = 5
_WORDS_LENGTH_LIMIT = 80
_RECORD_LIFETIME_SECONDS = 14 * 24 * 60 * 60
_LOCK_WAIT_SECONDS = 2.0
_LOCK_POLL_SECONDS = 0.05
_GIT_TIMEOUT_SECONDS = 3
_REMOTE_URL_ARGUMENTS = ["config", "--get", "remote.origin.url"]
_DATE_KEY = "date"
_SHOWN_KEY = "shown"
_PARTIAL_SUFFIX = ".tmp"
_RECORD_SUFFIX = ".json"
_UNSAFE_NAME_CHARACTERS = re.compile(r"[^\w-]")
_KEY_SEPARATOR = "\x1f"
_DATE_FORMAT = "%m-%d"
_DUE_NOTICE = "{index} holds {total} {kind} {noun} handed on (맡김) for more than a day or received (받음) with the next check date reached; not yet told today: {rows}. session-management has a main session ask each owner about them."
_UNCHECKED_NOTICE = "{index} holds {count} received (받음) decision {noun} without a 다음 확인일 (Next check date) column, at {line_word} {lines}, outside the check-date reminder; the reports rule has a decision table carry that column and each received row a next check date written as YYYY-MM-DD."
_UNCHECKED_KEY_MARK = "received rows without a check date column"
_ROW_NOUN = "row"
_LINE_NOUN = "line"
_PLURAL_SUFFIX = "s"
_LINE_SEPARATOR = ", "
_MORE_ROWS = "; {count} more on a later turn"
_ROW_TEXT = 'line {line}, {owner}, handed on {date}, "{words}"'
_CHECKED_ROW_TEXT = 'line {line}, {owner}, {state} {date}, next check {check}, "{words}"'
_NO_CHECK_DATE = "unset"
_UNREADABLE_NOTICE = "Lines {lines} of {index} look like decision or follow-up rows but cannot be read: each needs a table under a 결정 or 후속 일 heading (Decisions or Follow-ups) with the columns the reports rule names, a state word that table uses with a past date, for a follow-up its owner and step, and once received a next check date written as YYYY-MM-DD wherever its table has that column, which a decision table may have at most once and a follow-up table must."
_TABLE_MISSING_NOTICE = "{index} mentions 맡김 or handed on but has no decision table with 상태, 맡은 세션, and 사용자 말과 날짜 columns (or State, Owner session, and User's words with their date), nor a follow-up table with 상태, 맡은 세션, 할 일, and 다음 확인일 columns (or State, Owner session, Step, and Next check date)."
_FAILURE_NOTICE = "The check for decision and follow-up rows left handed on or past their check could not finish ({error}), so this turn has no such list."


class FollowUpWrite(str, Enum):
    ADDED = "added"
    ALREADY_OPEN = "already-open"
    NO_INDEX = "no-index"
    NO_TABLE = "no-table"
    BUSY = "busy"


@dataclass(frozen=True)
class FollowUpRow:
    """A follow-up a tool hands on: the step, which holds the marker that finds the same unfinished row again, the
    requesting document, the approval, and the owner."""

    marker: str
    step: str
    request: str
    approval: str
    owner: str


@dataclass(frozen=True)
class HandedRow:
    """A row due for a question: its line in the index, its table, owner, text, state, and a key for the row.

    The key leaves out the line number, so moving a row keeps it; editing its text, owner, state, or check date makes
    it a new row. The text is the user's words for a decision and the step for a follow-up.
    """

    line_number: int
    kind: TableKind
    owner: str
    words: str
    state_word: str
    state_on: datetime.date
    check_on: datetime.date | None
    key: str


@dataclass(frozen=True)
class HandedTablesReading:
    """Rows due for a question, section lines that cannot be read, whether a needed table is missing, and the lines of
    received decision rows in a table without a next check date column."""

    due_rows: tuple[HandedRow, ...]
    unreadable_lines: tuple[tuple[int, str], ...]
    is_table_missing: bool
    unchecked_lines: tuple[int, ...]

    def has_findings(self) -> bool:
        return bool(self.due_rows or self.unreadable_lines or self.is_table_missing or self.unchecked_lines)


@dataclass(frozen=True)
class DecisionRow:
    """A readable row of a decision table: its 1-based line, its cells by column header, its decided date as written,
    the user's words, its owner, and its state."""

    line_number: int
    cells: dict[str, str]
    decided: str
    words: str
    owner: str
    state_word: str
    state_on: datetime.date


@dataclass(frozen=True)
class DecisionRows:
    """The readable rows of a notes index's decision tables, and the lines that look like rows but cannot be read."""

    rows: tuple[DecisionRow, ...]
    unreadable_lines: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class MarkdownHeading:
    """A heading outside code: its 1-based line, its level (the number of #), and its title."""

    line_number: int
    level: int
    title: str


@dataclass(frozen=True)
class _Section:
    start: int
    end: int
    kind: TableKind


@dataclass(frozen=True)
class _RowState:
    word: str
    changed_on: datetime.date
    check_on: datetime.date | None


@dataclass(frozen=True)
class _Table:
    kind: TableKind
    header_line: int
    header: list[str]
    rows: list[tuple[int, list[str]]]


def make_handed_notice(
    find_checkout: Callable[[], Path],
    session_id: str,
    config_directory: Path,
    today: datetime.date,
) -> str | None:
    """Sentences for what this session was not yet told today, a failure sentence when the check cannot finish, or None.

    It is auxiliary to the main-session notice, so it catches every failure of its own, finding the checkout included,
    and never removes that notice. The caller passes how it finds the checkout so the hook's Git reading is shared.
    """
    try:
        index = _find_notes_index(find_checkout())
        reading = read_handed_tables(index.read_text(encoding=_ENCODING) if index is not None else "", today)
        directory = config_directory / _RECORD_DIRECTORY_NAME

        return (
            _tell_new(index, reading, directory, session_id, today)
            if index is not None and reading.has_findings()
            else None
        )
    except Exception as error:
        return describe_handed_failure(error)


def describe_handed_failure(error: Exception) -> str:
    """The one sentence that stands for this check when it cannot finish, for this module and its caller alike."""
    return _FAILURE_NOTICE.format(error=f"{type(error).__name__}: {error}")


def read_handed_tables(text: str, today: datetime.date) -> HandedTablesReading:
    """Every decision and follow-up section of the index, each to the next heading of the same or a higher level, code
    left out; a line belongs to the innermost such section, so a follow-up section inside a decision one keeps its kind.
    A table row elsewhere with a handed-on or received state cell is named too, since a renamed heading or column
    would otherwise hide it."""
    lines = text.splitlines()
    code = _list_code_lines(lines)
    sections = _list_handed_sections(lines, code)
    tables = [table for section in sections for table in _list_tables(lines, code, section)]
    readable = [table for table in tables if _has_required_columns(table)]
    due: list[HandedRow] = []
    unreadable: list[tuple[int, str]] = []
    unchecked: list[int] = []

    for table in readable:
        _read_table_rows(table, today, due, unreadable, unchecked)
    unreadable.extend(_list_stray_lines(lines, code, sections, tables))
    unreadable.extend((table.header_line, lines[table.header_line - 1]) for table in tables if table not in readable)
    unreadable.extend(_list_outside_rows(lines, code, sections))
    return HandedTablesReading(
        tuple(due),
        tuple(sorted(unreadable)),
        not readable and any(_mentions_handed_word(line) for number, line in enumerate(lines) if number not in code),
        tuple(unchecked),
    )


def list_decision_rows(text: str, today: datetime.date) -> DecisionRows:
    """Every readable row of the decision tables, for a reader that reports decisions rather than chases them, with the
    lines read_handed_tables cannot read, so a renamed heading or column is named rather than silently dropped."""
    lines = text.splitlines()
    code = _list_code_lines(lines)
    sections = [section for section in _list_handed_sections(lines, code) if section.kind == TableKind.DECISION]
    tables = [table for section in sections for table in _list_tables(lines, code, section)]
    rows = (
        _read_decision_row(table, line_number, cells, today)
        for table in tables
        if _has_required_columns(table)
        for line_number, cells in table.rows
    )

    return DecisionRows(
        tuple(row for row in rows if row is not None),
        read_handed_tables(text, today).unreadable_lines,
    )


def list_markdown_headings(text: str) -> tuple[MarkdownHeading, ...]:
    lines = text.splitlines()

    return tuple(
        MarkdownHeading(number + 1, len(match.group(_LEVEL_GROUP)), match.group("title"))
        for number, match in _list_headings(lines, _list_code_lines(lines))
    )


def list_code_line_numbers(text: str) -> frozenset[int]:
    """1-based numbers of the lines inside fenced or indented code."""
    return frozenset(number + 1 for number in _list_code_lines(text.splitlines()))


def add_follow_up_row(checkout: Path, row: FollowUpRow, today: datetime.date) -> FollowUpWrite:
    """Hand a step on in the notes index the daily reminder reads for this checkout: one row at the end of the last
    readable follow-up table, unless an unfinished row of any follow-up table holds the marker. People edit the index
    by hand and the notes sync writes it, so the index is replaced only while it still holds the bytes read, read
    afresh up to three times; a write after that last comparison is not seen."""
    index = _find_notes_index(checkout)

    if index is not None:
        results = (_write_follow_up_row(index, row, today) for _ in range(_WRITE_ATTEMPTS))

        return next((result for result in results if result != FollowUpWrite.BUSY), FollowUpWrite.BUSY)
    else:
        return FollowUpWrite.NO_INDEX


def _write_follow_up_row(index: Path, row: FollowUpRow, today: datetime.date) -> FollowUpWrite:
    data = read_ordinary_bytes(index)

    if data is not None:
        return _insert_follow_up_row(index, data, row, today)
    else:
        return FollowUpWrite.NO_INDEX


def _insert_follow_up_row(index: Path, data: bytes, row: FollowUpRow, today: datetime.date) -> FollowUpWrite:
    """BUSY when the index changed after it was read."""
    text = data.decode(_ENCODING)
    tables = _list_follow_up_tables(text)

    if not tables:
        return FollowUpWrite.NO_TABLE
    elif any(_has_open_marker(table, row.marker, today) for table in tables):
        return FollowUpWrite.ALREADY_OPEN
    elif replace_file_if_unchanged(index, data, _insert_row(text, tables[-1], row, today).encode(_ENCODING)):
        return FollowUpWrite.ADDED
    else:
        return FollowUpWrite.BUSY


def _list_follow_up_tables(text: str) -> list[_Table]:
    """The follow-up tables with every column the reminder reads, in the index's order."""
    lines = text.splitlines()
    code = _list_code_lines(lines)
    sections = [section for section in _list_handed_sections(lines, code) if section.kind == TableKind.FOLLOW_UP]
    tables = [table for section in sections for table in _list_tables(lines, code, section)]

    return [table for table in tables if _has_required_columns(table)]


def _has_open_marker(table: _Table, marker: str, today: datetime.date) -> bool:
    """A row holding the marker, as it was written into a cell, counts as open unless its state reads done, so an
    unreadable one is not doubled."""
    state_column = _find_column(table.header, _STATE_HEADERS)
    written = _escape_cell(marker)

    return any(
        any(written in cell for cell in cells) and not _is_done_row(cells, state_column, today)
        for _, cells in table.rows
    )


def _is_done_row(cells: list[str], state_column: int, today: datetime.date) -> bool:
    state = _parse_state(cells[state_column], today, TableKind.FOLLOW_UP) if state_column < len(cells) else None

    return state is not None and state[0] in _DONE_WORDS


def _insert_row(text: str, table: _Table, row: FollowUpRow, today: datetime.date) -> str:
    """The row goes right after the table's last line, ending as the line before it ends."""
    lines = text.splitlines(keepends=True)
    last = table.rows[-1][0] if table.rows else table.header_line + 1
    body = lines[last - 1].rstrip(_LINE_BREAK_CHARACTERS)
    header = lines[table.header_line - 1]
    ending = lines[last - 1][len(body) :] or header[len(header.rstrip(_LINE_BREAK_CHARACTERS)) :] or _NEW_LINE
    cells = [_escape_cell(value) for value in _list_row_values(table, row, today)]
    joined = f"{_PIPE} {f' {_PIPE} '.join(cells)} {_PIPE}{ending}"

    return "".join([*lines[: last - 1], body, ending, joined, *lines[last:]])


def _list_row_values(table: _Table, row: FollowUpRow, today: datetime.date) -> list[str]:
    """Each cell under its column as the table's header orders them, in the language of its state column."""
    handed = _HANDED_WORDS[_STATE_HEADERS.index(table.header[_find_column(table.header, _STATE_HEADERS)])]
    values = {
        _DATE_HEADERS: today.isoformat(),
        _STEP_HEADERS: row.step,
        _REQUEST_HEADERS: row.request,
        _APPROVAL_HEADERS: row.approval,
        _OWNER_HEADERS: row.owner,
        _STATE_HEADERS: f"{handed} {today.isoformat()}",
        _CHECK_HEADERS: _NO_CHECK_CELL,
    }

    return [next(value for names, value in values.items() if cell in names) for cell in table.header]


def _escape_cell(value: str) -> str:
    return " ".join(value.split()).replace(_PIPE, _ESCAPED_PIPE)


def _list_code_lines(lines: list[str]) -> set[int]:
    """0-based numbers of the lines inside fenced or indented code, which no heading, table, or row check reads.

    A fence closes only on the same mark at least as long with nothing after it, as CommonMark has it.
    """
    code: set[int] = set()
    opening: str | None = None

    for number, line in enumerate(lines):
        fence = _FENCE.match(line)

        if opening is not None:
            code.add(number)
            opening = None if _is_closing_fence(fence, opening) else opening
        elif fence is not None:
            code.add(number)
            opening = fence.group(_MARKS_GROUP)
        elif _INDENTED_CODE.match(line) and line.strip():
            code.add(number)
    return code


def _is_closing_fence(fence: re.Match[str] | None, opening: str) -> bool:
    return (
        fence is not None
        and fence.group(_MARKS_GROUP)[0] == opening[0]
        and len(fence.group(_MARKS_GROUP)) >= len(opening)
        and not fence.group("rest").strip()
    )


def _list_handed_sections(lines: list[str], code: set[int]) -> list[_Section]:
    """Runs of lines under the same innermost decision or follow-up heading, each from the line after a heading to the
    next heading of the same or a higher level; a section of the same kind inside another joins it and is read once."""
    headings = _list_headings(lines, code)
    kinds: dict[int, TableKind] = {}

    for position, (number, match) in enumerate(headings):
        level = len(match.group(_LEVEL_GROUP))
        later = (other for other, found in headings[position + 1 :] if len(found.group(_LEVEL_GROUP)) <= level)
        kind = _SECTION_KINDS.get(match.group("title"))

        if kind is not None:
            kinds.update(dict.fromkeys(range(number + 1, next(later, len(lines))), kind))
    return _join_runs(kinds)


def _join_runs(kinds: dict[int, TableKind]) -> list[_Section]:
    sections: list[_Section] = []

    for number in sorted(kinds):
        if sections and sections[-1].end == number and sections[-1].kind == kinds[number]:
            sections[-1] = _Section(sections[-1].start, number + 1, kinds[number])
        else:
            sections.append(_Section(number, number + 1, kinds[number]))
    return sections


def _list_headings(lines: list[str], code: set[int]) -> list[tuple[int, re.Match[str]]]:
    matches = ((number, _HEADING.match(line)) for number, line in enumerate(lines) if number not in code)

    return [(number, match) for number, match in matches if match is not None]


def _list_tables(lines: list[str], code: set[int], section: _Section) -> list[_Table]:
    """A pipe line followed by a separator line starts a table, as GitHub Markdown has it; a blank line ends it."""
    tables: list[_Table] = []
    number = section.start

    while number < section.end:
        if _is_table_start(lines, code, number, section.end):
            table = _read_table_block(lines, code, number, section)

            tables.append(table)
            number = table.rows[-1][0] if table.rows else number + 2
        else:
            number += 1
    return tables


def _is_table_start(lines: list[str], code: set[int], number: int, end: int) -> bool:
    return (
        number not in code
        and number + 1 < end
        and number + 1 not in code
        and lines[number].strip().startswith(_PIPE)
        and all(_SEPARATOR_CELL.match(cell) for cell in _split_cells(lines[number + 1]))
    )


def _read_table_block(lines: list[str], code: set[int], start: int, section: _Section) -> _Table:
    rows: list[tuple[int, list[str]]] = []
    number = start + 2

    while number < section.end and number not in code and lines[number].strip().startswith(_PIPE):
        rows.append((number + 1, _split_cells(lines[number])))
        number += 1
    return _Table(kind=section.kind, header_line=start + 1, header=_split_cells(lines[start]), rows=rows)


def _read_table_rows(
    table: _Table,
    today: datetime.date,
    due: list[HandedRow],
    unreadable: list[tuple[int, str]],
    unchecked: list[int],
) -> None:
    check_column = _find_optional_column(table.header, _CHECK_HEADERS)

    for line_number, cells in table.rows:
        state = _read_row_state(table, cells, check_column, today)

        if state is None:
            unreadable.append((line_number, _PIPE.join(cells)))
        elif check_column is None and state.word in _RECEIVED_WORDS:
            unchecked.append(line_number)
        elif _is_due(state.word, state.changed_on, state.check_on, today):
            due.append(_make_row(table, line_number, cells, state))


def _read_row_state(
    table: _Table,
    cells: list[str],
    check_column: int | None,
    today: datetime.date,
) -> _RowState | None:
    """The state of a row the reports rule can read, or None: a row has the table's cell count and a state word that
    table uses with a past date, and _is_complete_row holds for it."""
    state = (
        _parse_state(cells[_find_column(table.header, _STATE_HEADERS)], today, table.kind)
        if len(cells) == len(table.header)
        else None
    )

    if state is not None:
        word, changed_on = state
        check_on = _parse_check_date(cells[check_column]) if check_column is not None else None

        return (
            _RowState(word, changed_on, check_on)
            if _is_complete_row(table, cells, word, check_on, check_column is not None)
            else None
        )
    else:
        return None


def _is_complete_row(
    table: _Table,
    cells: list[str],
    word: str,
    check_on: datetime.date | None,
    has_check_column: bool,
) -> bool:
    """A follow-up names its owner and step, and a received row in a table with a next check date column names that
    date, as the reports rule asks; rows in other states need no readable check date."""
    is_check_missing = has_check_column and word in _RECEIVED_WORDS and check_on is None
    is_kind_complete = table.kind == TableKind.DECISION or (
        bool(cells[_find_column(table.header, _OWNER_HEADERS)])
        and bool(cells[_find_column(table.header, _STEP_HEADERS)])
    )

    return is_kind_complete and not is_check_missing


def _make_row(table: _Table, line_number: int, cells: list[str], state: _RowState) -> HandedRow:
    """The key is every cell of the row, so rows differing only in their requesting document stay apart."""
    return HandedRow(
        line_number=line_number,
        kind=table.kind,
        owner=cells[_find_column(table.header, _OWNER_HEADERS)],
        words=cells[_find_column(table.header, _TEXT_HEADERS[table.kind])],
        state_word=state.word,
        state_on=state.changed_on,
        check_on=state.check_on,
        key=_hash_text(_KEY_SEPARATOR.join([table.kind.value, *cells])),
    )


def _read_decision_row(
    table: _Table,
    line_number: int,
    cells: list[str],
    today: datetime.date,
) -> DecisionRow | None:
    """A row read_handed_tables names as unreadable is left out here, so no row is both an item and an unreadable
    line."""
    state = _read_row_state(table, cells, _find_optional_column(table.header, _CHECK_HEADERS), today)

    if state is not None:
        decided_column = _find_optional_column(table.header, _DECIDED_HEADERS)

        return DecisionRow(
            line_number=line_number,
            cells=dict(zip(table.header, cells)),
            decided=cells[decided_column] if decided_column is not None else "",
            words=cells[_find_column(table.header, _WORDS_HEADERS)],
            owner=cells[_find_column(table.header, _OWNER_HEADERS)],
            state_word=state.word,
            state_on=state.changed_on,
        )
    else:
        return None


def _list_stray_lines(
    lines: list[str],
    code: set[int],
    sections: list[_Section],
    tables: list[_Table],
) -> list[tuple[int, str]]:
    """Rows a reader would take for decision or follow-up rows but no table holds, such as one after a blank line."""
    table_lines = {line for table in tables for line in (table.header_line, *(row[0] for row in table.rows))}
    numbers = (number for section in sections for number in range(section.start, section.end))

    return [
        (number + 1, lines[number].strip())
        for number in numbers
        if number not in code and number + 1 not in table_lines and _is_stray_row(lines[number])
    ]


def _list_outside_rows(lines: list[str], code: set[int], sections: list[_Section]) -> list[tuple[int, str]]:
    """Table rows outside every decision and follow-up section whose cell is a handed-on or received state."""
    inside = {number for section in sections for number in range(section.start, section.end)}

    return [
        (number + 1, line.strip())
        for number, line in enumerate(lines)
        if number not in inside and number not in code and line.strip().startswith(_PIPE) and _has_open_state_cell(line)
    ]


def _has_open_state_cell(line: str) -> bool:
    matches = (_STATE_CELL.match(cell) for cell in _split_cells(line))

    return any(match.group(_WORD_GROUP).strip() in _OPEN_WORDS for match in matches if match is not None)


def _is_stray_row(line: str) -> bool:
    """A line with a cell border and a handed-on or received state cell; prose or a word that only contains a state
    word is not a row."""
    return bool(_CELL_BORDER.search(line)) and _has_open_state_cell(line)


def _split_cells(line: str) -> list[str]:
    """Cells of a table line; a pipe escaped with a backslash stays inside its cell, as Markdown tables allow."""
    return [cell.strip() for cell in _CELL_BORDER.split(line.strip().strip(_PIPE))]


def _parse_state(cell: str, today: datetime.date, kind: TableKind) -> tuple[str, datetime.date] | None:
    """The state word and the day of that change, or None for a cell that is not a word this kind of table uses and a
    real past date."""
    match = _STATE_CELL.match(cell)
    word = match.group(_WORD_GROUP).strip() if match else ""

    if match is None or word not in _STATE_WORDS[kind]:
        return None
    else:
        date = _read_state_date(match, today)

        return (word, date) if date is not None else None


def _read_state_date(match: re.Match[str], today: datetime.date) -> datetime.date | None:
    """A written year must not be in the future. A month and day alone is this year's, or last year's when this
    year's is more than a month ahead, as on 01-02 for 12-31; one a month ahead or less is a typing slip."""
    try:
        month = int(match.group(_MONTH_GROUP))
        day = int(match.group(_DAY_GROUP))

        if match.group(_YEAR_GROUP):
            written = datetime.date(int(match.group(_YEAR_GROUP)), month, day)

            return written if written <= today else None
        else:
            return _place_month_day(month, day, today)
    except ValueError:
        return None


def _place_month_day(month: int, day: int, today: datetime.date) -> datetime.date | None:
    this_year = datetime.date(today.year, month, day)

    if this_year <= today:
        return this_year
    elif (this_year - today).days > _FUTURE_TYPING_DAYS:
        return datetime.date(today.year - 1, month, day)
    else:
        return None


def _parse_check_date(cell: str) -> datetime.date | None:
    """A next check date is written with its year, since a month and day alone could fall on either side of a year end
    and turn a passed check into one a year ahead."""
    match = _CHECK_CELL.fullmatch(cell.strip())

    try:
        return (
            datetime.date(int(match.group(_YEAR_GROUP)), int(match.group(_MONTH_GROUP)), int(match.group(_DAY_GROUP)))
            if match is not None
            else None
        )
    except ValueError:
        return None


def _is_due(word: str, state_on: datetime.date, check_on: datetime.date | None, today: datetime.date) -> bool:
    """Handed on more than a day earlier, or received with its next check date today or past."""
    return (word in _HANDED_WORDS and _is_overdue(state_on, today)) or (
        word in _RECEIVED_WORDS and check_on is not None and check_on <= today
    )


def _is_overdue(handed_on: datetime.date, today: datetime.date) -> bool:
    """Handed on more than a day earlier: two calendar days back or more, since the row keeps no time of day."""
    return (today - handed_on).days >= _OVERDUE_DAYS


def _find_column(header: list[str], names: tuple[str, ...]) -> int:
    return next(number for number, cell in enumerate(header) if cell in names)


def _find_optional_column(header: list[str], names: tuple[str, ...]) -> int | None:
    return next((number for number, cell in enumerate(header) if cell in names), None)


def _has_required_columns(table: _Table) -> bool:
    """A decision table needs its three read columns among others and at most one next check date column; a follow-up
    table has exactly its seven, each once, as the reports rule names them."""
    required = _REQUIRED_HEADERS[table.kind]
    counts = [sum(cell in names for cell in table.header) for names in required]

    if table.kind == TableKind.DECISION:
        return all(count >= 1 for count in counts) and sum(cell in _CHECK_HEADERS for cell in table.header) <= 1
    else:
        return len(table.header) == len(required) and all(count == 1 for count in counts)


def _mentions_handed_word(text: str) -> bool:
    return any(word in text for word in _HANDED_WORDS)


def _tell_new(
    index: Path,
    reading: HandedTablesReading,
    directory: Path,
    session_id: str,
    today: datetime.date,
) -> str | None:
    """Pick what this session was not told today and record it, under one lock for every session's records, so a
    turn of this session that overlaps another and the cleanup of expired records never undo each other."""
    directory.mkdir(parents=True, exist_ok=True)
    with hold_file_lock(directory / _LOCK_FILE_NAME, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS):
        record = directory / f"{_to_safe_name(session_id)}{_RECORD_SUFFIX}"
        is_new_record = not record.is_file()
        notice = _select_new_sentences(index, reading, record, today)

        if notice is not None and is_new_record:
            _remove_expired_records(directory)
        return notice


def _select_new_sentences(
    index: Path,
    reading: HandedTablesReading,
    record: Path,
    today: datetime.date,
) -> str | None:
    """Sentences for the rows, lines, missing table, and received rows without a check date column not yet told
    today; only what a sentence names is recorded, so rows past the shown limit come on a later turn. The received rows
    without that column share one sentence a day per index, so adding a row to that table does not tell it again the
    same day. The record is replaced before the notice is shown."""
    shown = _read_shown_today(record, today)
    new_lines = [line for line in reading.unreadable_lines if _hash_text(line[1]) not in shown]
    missing_key = _hash_text(str(index))
    is_missing_new = reading.is_table_missing and missing_key not in shown
    unchecked_key = _hash_text(_KEY_SEPARATOR.join([_UNCHECKED_KEY_MARK, str(index)]))
    is_unchecked_new = bool(reading.unchecked_lines) and unchecked_key not in shown
    sentences: list[str] = []
    told: set[str] = set()

    for kind in TableKind:
        rows = [row for row in reading.due_rows if row.kind == kind]
        new_rows = [row for row in rows if row.key not in shown]
        named_rows = new_rows[:_SHOWN_LIMIT]

        if named_rows:
            sentences.append(_make_due_sentence(index, kind, len(rows), named_rows, len(new_rows)))
            told.update(row.key for row in named_rows)
    if new_lines:
        sentences.append(
            _UNREADABLE_NOTICE.format(lines=_LINE_SEPARATOR.join(str(line[0]) for line in new_lines), index=index)
        )
        told.update(_hash_text(line[1]) for line in new_lines)
    if is_missing_new:
        sentences.append(_TABLE_MISSING_NOTICE.format(index=index))
        told.add(missing_key)
    if is_unchecked_new:
        sentences.append(_make_unchecked_sentence(index, reading.unchecked_lines))
        told.add(unchecked_key)
    if sentences:
        _write_record(record, today, shown | told)
        return " ".join(sentences)
    else:
        return None


def _make_due_sentence(index: Path, kind: TableKind, total: int, rows: list[HandedRow], new_count: int) -> str:
    """The kind is passed as its value, since Python 3.12 formats a str enum member by its name."""
    more = _MORE_ROWS.format(count=new_count - len(rows)) if new_count > len(rows) else ""

    return _DUE_NOTICE.format(
        index=index,
        total=total,
        kind=kind.value,
        noun=_pluralize_noun(_ROW_NOUN, total),
        rows="; ".join(_describe_row(row) for row in rows) + more,
    )


def _make_unchecked_sentence(index: Path, lines: tuple[int, ...]) -> str:
    return _UNCHECKED_NOTICE.format(
        index=index,
        count=len(lines),
        noun=_pluralize_noun(_ROW_NOUN, len(lines)),
        line_word=_pluralize_noun(_LINE_NOUN, len(lines)),
        lines=_LINE_SEPARATOR.join(str(line) for line in lines),
    )


def _pluralize_noun(noun: str, count: int) -> str:
    return noun if count == 1 else noun + _PLURAL_SUFFIX


def _describe_row(row: HandedRow) -> str:
    words = row.words[:_WORDS_LENGTH_LIMIT]

    if row.kind == TableKind.DECISION and row.state_word in _HANDED_WORDS:
        return _ROW_TEXT.format(
            line=row.line_number, owner=row.owner, date=row.state_on.strftime(_DATE_FORMAT), words=words
        )
    else:
        return _CHECKED_ROW_TEXT.format(
            line=row.line_number,
            owner=row.owner,
            state=row.state_word,
            date=row.state_on.strftime(_DATE_FORMAT),
            check=row.check_on.strftime(_DATE_FORMAT) if row.check_on is not None else _NO_CHECK_DATE,
            words=words,
        )


def _find_notes_index(checkout: Path) -> Path | None:
    """The notes folder is named after the repository: its origin remote's name, then the checkout folder's name."""
    names = [_read_remote_name(checkout), checkout.name]
    candidates = (Path.home() / _NOTES_DIRECTORY / name / _INDEX_FILE_NAME for name in names if name)

    return next((path for path in candidates if path.is_file()), None)


def _read_remote_name(checkout: Path) -> str | None:
    """The origin remote's repository name as Git reads its settings, quoting and includes alike; a checkout without
    one gives None, and Git failing or taking too long raises, which the caller turns into one failure sentence."""
    result = subprocess.run(
        ["git", "-C", str(checkout), *_REMOTE_URL_ARGUMENTS],
        capture_output=True,
        text=True,
        encoding=_ENCODING,
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    name = _REMOTE_NAME.search(result.stdout.strip()) if result.returncode == 0 else None

    return name.group("name") if name else None


def _read_shown_today(record: Path, today: datetime.date) -> set[str]:
    """What the record says this session was told today; an unreadable record counts as nothing told."""
    try:
        value = json.loads(record.read_text(encoding=_ENCODING))
        shown = value.get(_SHOWN_KEY) if isinstance(value, dict) and value.get(_DATE_KEY) == today.isoformat() else None

        return {key for key in shown if isinstance(key, str)} if isinstance(shown, list) else set()
    except (OSError, ValueError, RecursionError):
        return set()


def _write_record(record: Path, today: datetime.date, shown: set[str]) -> None:
    """Replace the record whole, so a reader never sees half of it."""
    partial = record.with_name(f"{record.stem}.{os.getpid()}{_PARTIAL_SUFFIX}")

    partial.write_text(json.dumps({_DATE_KEY: today.isoformat(), _SHOWN_KEY: sorted(shown)}), encoding=_ENCODING)
    partial.replace(record)


def _remove_expired_records(directory: Path) -> None:
    """Records no turn has touched for two weeks, cleared when a session makes its first record; a cleanup that fails
    leaves them for the next one and never cancels the notice already recorded."""
    try:
        deadline = time.time() - _RECORD_LIFETIME_SECONDS

        for path in directory.iterdir():
            _remove_if_expired(path, deadline)
    except OSError:
        pass


def _remove_if_expired(path: Path, deadline: float) -> None:
    try:
        if path.suffix in (_RECORD_SUFFIX, _PARTIAL_SUFFIX) and path.stat().st_mtime < deadline:
            path.unlink()
    except OSError:
        pass


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode(_ENCODING)).hexdigest()


def _to_safe_name(text: str) -> str:
    return _UNSAFE_NAME_CHARACTERS.sub("_", text)
