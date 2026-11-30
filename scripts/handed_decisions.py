"""Find the decision rows of a notes index that stayed handed on for more than a day, and tell each row once a day.

A user decision that another session carries out is one row of a table under a "Decisions" heading in the notes index
of its project, whose state cell is a state word followed by the date of that change (report-writing "Notes folders",
user decision, 2026-11-29). A main session lists the rows still handed on and asks each owner about rows handed on
more than a day earlier (session-management, user decision, 2026-11-29). People edit the table by hand, so every line
of a decision section that looks like a row but cannot be read is named rather than skipped.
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
from pathlib import Path

from integration_lock import hold_file_lock

_INDEX_FILE_NAME = "INDEX.md"
_NOTES_DIRECTORY = Path("Documents") / "session-notes"
_RECORD_DIRECTORY_NAME = "handed-decisions-notice"
_LOCK_FILE_NAME = "records.lock"
_ENCODING = "utf-8"
_HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>.*?)[ \t]*#*[ \t]*$")
_DECISION_TITLES = ("결정", "Decisions")
_FENCE = re.compile(r"^ {0,3}(?P<marks>\x60{3,}|~{3,})(?P<rest>.*)$")
_INDENTED_CODE = re.compile(r"^( {4}|\t)")
_SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")
_STATE_CELL = re.compile(r"^(?P<word>\D+?)[ \t]+(?:(?P<year>\d{4})-)?(?P<month>\d{1,2})-(?P<day>\d{1,2})(?![\d-])")
_REMOTE_NAME = re.compile(r"(?P<name>[^/:\\]+?)(?:\.git)?/?$")
_CELL_BORDER = re.compile(r"(?<!\\)\|")
_PIPE = "|"
_MARKS_GROUP = "marks"
_LEVEL_GROUP = "level"
_YEAR_GROUP = "year"
_STATE_HEADERS = ("상태", "State")
_OWNER_HEADERS = ("맡은 세션", "Owner session")
_WORDS_HEADERS = ("사용자 말과 날짜", "User's words with their date")
_HANDED_WORDS = ("맡김", "handed on")
_OTHER_STATE_WORDS = ("정함", "받음", "끝남", "decided", "received", "done")
_OVERDUE_DAYS = 2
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
_OVERDUE_NOTICE = "{index} holds {total} decision {noun} handed on (맡김) for more than a day; not yet told today: {rows}. session-management has a main session ask each owner about them."
_MORE_ROWS = "; {count} more on a later turn"
_ROW_TEXT = 'line {line}, {owner}, handed on {date}, "{words}"'
_UNREADABLE_NOTICE = "Lines {lines} of the decision section in {index} look like decision rows but are not table rows with a state word and a past date the check can read."
_TABLE_MISSING_NOTICE = "{index} mentions 맡김 or handed on but has no decision table with 상태, 맡은 세션, and 사용자 말과 날짜 columns (or State, Owner session, and User's words with their date)."
_FAILURE_NOTICE = "The check for decision rows handed on for more than a day could not finish ({error}), so this turn has no such list."


@dataclass(frozen=True)
class HandedRow:
    """A row still handed on: its line in the index, its owner, the user's words, the day, and a key for the row.

    The key leaves out the line number, so moving a row keeps it; editing its words or owner makes it a new row.
    """

    line_number: int
    owner: str
    words: str
    handed_on: datetime.date
    key: str


@dataclass(frozen=True)
class DecisionTableReading:
    """Rows handed on more than a day ago, decision lines that cannot be read, and whether a needed table is missing."""

    overdue_rows: tuple[HandedRow, ...]
    unreadable_lines: tuple[tuple[int, str], ...]
    is_table_missing: bool

    def has_findings(self) -> bool:
        return bool(self.overdue_rows or self.unreadable_lines or self.is_table_missing)


@dataclass(frozen=True)
class _Table:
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
        reading = read_decision_table(index.read_text(encoding=_ENCODING) if index is not None else "", today)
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


def read_decision_table(text: str, today: datetime.date) -> DecisionTableReading:
    """Every decision section of the index, each to the next heading of the same or a higher level, code left out."""
    lines = text.splitlines()
    code = _list_code_lines(lines)
    sections = _list_decision_sections(lines, code)
    tables = [table for section in sections for table in _list_tables(lines, code, section)]
    readable = [table for table in tables if _has_required_columns(table.header)]
    overdue: list[HandedRow] = []
    unreadable: list[tuple[int, str]] = []

    for table in readable:
        _read_table_rows(table, today, overdue, unreadable)
    unreadable.extend(_list_stray_lines(lines, code, sections, tables))
    unreadable.extend((table.header_line, lines[table.header_line - 1]) for table in tables if table not in readable)
    return DecisionTableReading(
        tuple(overdue),
        tuple(sorted(unreadable)),
        not readable and any(_mentions_handed_word(line) for number, line in enumerate(lines) if number not in code),
    )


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


def _list_decision_sections(lines: list[str], code: set[int]) -> list[tuple[int, int]]:
    """Each decision section as a 0-based start (after its heading) and end; one inside another is read once."""
    headings = _list_headings(lines, code)
    sections: list[tuple[int, int]] = []

    for position, (number, match) in enumerate(headings):
        level = len(match.group(_LEVEL_GROUP))
        later = (other for other, found in headings[position + 1 :] if len(found.group(_LEVEL_GROUP)) <= level)
        is_inside = bool(sections) and number < sections[-1][1]

        if match.group("title") in _DECISION_TITLES and not is_inside:
            sections.append((number + 1, next(later, len(lines))))
    return sections


def _list_headings(lines: list[str], code: set[int]) -> list[tuple[int, re.Match[str]]]:
    matches = ((number, _HEADING.match(line)) for number, line in enumerate(lines) if number not in code)

    return [(number, match) for number, match in matches if match is not None]


def _list_tables(lines: list[str], code: set[int], section: tuple[int, int]) -> list[_Table]:
    """A pipe line followed by a separator line starts a table, as GitHub Markdown has it; a blank line ends it."""
    tables: list[_Table] = []
    number = section[0]

    while number < section[1]:
        if _is_table_start(lines, code, number, section[1]):
            table = _read_table_block(lines, code, number, section[1])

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


def _read_table_block(lines: list[str], code: set[int], start: int, end: int) -> _Table:
    rows: list[tuple[int, list[str]]] = []
    number = start + 2

    while number < end and number not in code and lines[number].strip().startswith(_PIPE):
        rows.append((number + 1, _split_cells(lines[number])))
        number += 1
    return _Table(header_line=start + 1, header=_split_cells(lines[start]), rows=rows)


def _read_table_rows(
    table: _Table,
    today: datetime.date,
    overdue: list[HandedRow],
    unreadable: list[tuple[int, str]],
) -> None:
    state_column = _find_column(table.header, _STATE_HEADERS)
    owner_column = _find_column(table.header, _OWNER_HEADERS)
    words_column = _find_column(table.header, _WORDS_HEADERS)

    for line_number, cells in table.rows:
        state = _parse_state(cells[state_column], today) if len(cells) == len(table.header) else None

        if state is None:
            unreadable.append((line_number, _PIPE.join(cells)))
        elif state[0] in _HANDED_WORDS and _is_overdue(state[1], today):
            overdue.append(_make_row(line_number, cells, owner_column, words_column, state[1]))


def _make_row(line_number: int, cells: list[str], owner: int, words: int, handed_on: datetime.date) -> HandedRow:
    key_text = _KEY_SEPARATOR.join([cells[owner], cells[words], handed_on.isoformat()])

    return HandedRow(
        line_number=line_number,
        owner=cells[owner],
        words=cells[words],
        handed_on=handed_on,
        key=_hash_text(key_text),
    )


def _list_stray_lines(
    lines: list[str],
    code: set[int],
    sections: list[tuple[int, int]],
    tables: list[_Table],
) -> list[tuple[int, str]]:
    """Rows a reader would take for decisions but no table holds, such as one after a blank line, are named."""
    table_lines = {line for table in tables for line in (table.header_line, *(row[0] for row in table.rows))}
    numbers = (number for start, end in sections for number in range(start, end))

    return [
        (number + 1, lines[number].strip())
        for number in numbers
        if number not in code and number + 1 not in table_lines and _is_stray_row(lines[number])
    ]


def _is_stray_row(line: str) -> bool:
    """A line with a cell border and the handed-on word; prose that only names the word is not a row."""
    return bool(_CELL_BORDER.search(line)) and _mentions_handed_word(line)


def _split_cells(line: str) -> list[str]:
    """Cells of a table line; a pipe escaped with a backslash stays inside its cell, as Markdown tables allow."""
    return [cell.strip() for cell in _CELL_BORDER.split(line.strip().strip(_PIPE))]


def _parse_state(cell: str, today: datetime.date) -> tuple[str, datetime.date] | None:
    """The state word and the day of that change, or None for a cell that is not a known word and a real past date."""
    match = _STATE_CELL.match(cell)
    word = match.group("word").strip() if match else ""

    if match is None or word not in (*_HANDED_WORDS, *_OTHER_STATE_WORDS):
        return None
    else:
        date = _read_state_date(match, today)

        return (word, date) if date is not None else None


def _read_state_date(match: re.Match[str], today: datetime.date) -> datetime.date | None:
    """A written year must not be in the future. A month and day alone is this year's, or last year's when this
    year's is more than a month ahead, as on 01-02 for 12-31; one a month ahead or less is a typing slip."""
    try:
        month = int(match.group("month"))
        day = int(match.group("day"))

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


def _is_overdue(handed_on: datetime.date, today: datetime.date) -> bool:
    """Handed on more than a day earlier: two calendar days back or more, since the row keeps no time of day."""
    return (today - handed_on).days >= _OVERDUE_DAYS


def _find_column(header: list[str], names: tuple[str, ...]) -> int:
    return next(number for number, cell in enumerate(header) if cell in names)


def _has_required_columns(header: list[str]) -> bool:
    return all(any(cell in names for cell in header) for names in (_STATE_HEADERS, _OWNER_HEADERS, _WORDS_HEADERS))


def _mentions_handed_word(text: str) -> bool:
    return any(word in text for word in _HANDED_WORDS)


def _tell_new(
    index: Path,
    reading: DecisionTableReading,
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
    reading: DecisionTableReading,
    record: Path,
    today: datetime.date,
) -> str | None:
    """Sentences for the rows, lines, and missing table not yet told today; only what a sentence names is recorded,
    so rows past the shown limit come on a later turn. The record is replaced before the notice is shown."""
    shown = _read_shown_today(record, today)
    new_rows = [row for row in reading.overdue_rows if row.key not in shown]
    named_rows = new_rows[:_SHOWN_LIMIT]
    new_lines = [line for line in reading.unreadable_lines if _hash_text(line[1]) not in shown]
    missing_key = _hash_text(str(index))
    is_missing_new = reading.is_table_missing and missing_key not in shown
    sentences = _list_sentences(index, len(reading.overdue_rows), named_rows, len(new_rows), new_lines, is_missing_new)
    told = {row.key for row in named_rows} | {_hash_text(line[1]) for line in new_lines}

    if sentences:
        _write_record(record, today, shown | told | ({missing_key} if is_missing_new else set()))
        return " ".join(sentences)
    else:
        return None


def _list_sentences(
    index: Path,
    total: int,
    rows: list[HandedRow],
    new_count: int,
    lines: list[tuple[int, str]],
    is_table_missing: bool,
) -> list[str]:
    sentences: list[str] = []

    if rows:
        sentences.append(_make_overdue_sentence(index, total, rows, new_count))
    if lines:
        sentences.append(_UNREADABLE_NOTICE.format(lines=", ".join(str(line[0]) for line in lines), index=index))
    if is_table_missing:
        sentences.append(_TABLE_MISSING_NOTICE.format(index=index))
    return sentences


def _make_overdue_sentence(index: Path, total: int, rows: list[HandedRow], new_count: int) -> str:
    more = _MORE_ROWS.format(count=new_count - len(rows)) if new_count > len(rows) else ""

    return _OVERDUE_NOTICE.format(
        index=index,
        total=total,
        noun="row" if total == 1 else "rows",
        rows="; ".join(_describe_row(row) for row in rows) + more,
    )


def _describe_row(row: HandedRow) -> str:
    return _ROW_TEXT.format(
        line=row.line_number,
        owner=row.owner,
        date=row.handed_on.strftime("%m-%d"),
        words=row.words[:_WORDS_LENGTH_LIMIT],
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
