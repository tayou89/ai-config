#!/usr/bin/env python3
"""Measure the shape problems a reader meets in a Markdown report: its first screen, its tables, and its references.

The `report-writing` skill sets the limits (user decision, 2026-11-16): the
opening fits about one screen of the note app, record details stay out of the
text before the first section, table cells stay short because the note app's
reading column is about 700 pixels wide, only one summary stands before the
appendix, sections are linked by heading rather than by number, and file paths
are `file:///` links. `report-check-hook.py` runs these checks after a write to
a notes folder; `python3 report_check.py <file>...` runs them by hand.
A document the knowledge vault reads for lessons also needs its lessons section
(user decision, 2026-11-23), and `lessons.md`, which only gathers lessons, has
no first screen to measure.
The checks see shape only, not whether the conclusion is right or the words
are plain.

Shortening tables, which `rule-writing` asks for when a change shortens rule
text, are checked row by row: quoted surviving words, a "situation → action"
case, and every clause number that `shortening_rows.py` printed in the marker
above the table, counted over the tables of its section whose first column is
the requirement, since tables written by topic hid requirements (decision
2026-11-26). Tables after the appendix heading are checked only when they carry
a marker, which only a new table has.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_REQUIREMENT = "requirement"
_SURVIVING_TEXT = "surviving text"
_CASE = "case"
INDEX_FILE_NAME = "INDEX.md"
SHORTENING_KOREAN_COLUMNS = ("지우거나 고친 의무", "남는 문장", "자리와 읽는 경로", "사례")
SHORTENING_ENGLISH_COLUMNS = (_REQUIREMENT, _SURVIVING_TEXT, "place and reading path", _CASE)
SHORTENING_MARKER = "<!-- shortening-rows {source} {count} -->"
APP_NOTES_PATH = Path("Library") / "Application Support" / "Claude" / "side-session-notes"
PROJECT_NOTES_PATH = Path("Documents") / "session-notes"
CLAUDE_CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
_CLAUDE_FOLDER_NAME = ".claude"
_CLAUDE_PROJECTS_NAME = "projects"
_MEMORY_INDEX_NAME = "MEMORY.md"
_MEMORY_INDEX_DEPTH = 3
_MEMORY_FOLDER_NAME = "memory"
_MEMORY_INDEX_CHECK = "memory-index"
# Half of what Claude Code loads of a memory index, its first 200 lines or 25 KB (Claude Code docs "Manage
# Claude's memory", read 2026-12-17), since the whole index rides along in every session of its project.
_MEMORY_INDEX_BYTE_BUDGET = 12 * 1024
_MEMORY_INDEX_LINE_BUDGET = 100
_MEMORY_INDEX_LOADED_BYTES = 25_000
_MEMORY_INDEX_LOADED_LINES = 200
_NOTES_DIRECTORY_NAME = APP_NOTES_PATH.name
_PROJECT_NOTES_PARTS = PROJECT_NOTES_PATH.parts
_SESSION_FOLDER_PREFIX = "local_"
_REPORT_SUFFIX = ".md"
_USAGE = "usage: report_check.py <report.md>..."
_EXIT_FINDINGS = 1
_EXIT_USAGE = 2
_PREAMBLE_LIMIT = 400
_OPENING_LIMIT = 1500
_OPENING_CELL_LIMIT = 40
_BODY_CELL_LIMIT = 100
_COLUMN_LIMIT = 6
_OPENING_LATIN_LIMIT = 30
_OPENING_CODE_LIMIT = 3
_ENCODING = "utf-8"
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_FENCED_CODE = re.compile(r"^(?:> ?)?```.*?^(?:> ?)?```[^\n]*\n?", re.MULTILINE | re.DOTALL)
_SECTION_START = re.compile(r"^## ", re.MULTILINE)
_TABLE_DIVIDER = re.compile(r"^\s*\|[\s|:-]+\|\s*$")
_STRICT_TABLE_DIVIDER = re.compile(r"^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
_TITLE_LINE = re.compile(r"\A\s*# [^\n]*\n?")
_SUMMARY_HEADING = re.compile(r"^## .*(요약|결론|summary)", re.MULTILINE | re.IGNORECASE)
_APPENDIX_HEADING = re.compile(r"^## (부록|appendix)", re.MULTILINE | re.IGNORECASE)
_SECTION_NUMBER = re.compile(r"(?<![\[#\w])\d+(?:\.\d+)?(?:절|장)")
_BARE_PATH = re.compile(r"(?<![/:\w`])(?:~/|/Users/)[^\s)]+")
_CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_LINK_TARGET = re.compile(r"\]\([^)]*\)")
_CALLOUT_TYPE = re.compile(r"\[![\w-]+\][+-]?")
_HANGUL = re.compile(r"[가-힣]")
_LATIN = re.compile(r"[A-Za-z]")
_CALLOUT_LINE = ">"
_SUMMARY_CALLOUT = "> [!"
_TABLE_LINE = "|"
_SECTION_MARK = "## "
_HEADING_MARK = "#"
_SHORTENING_HEADERS = frozenset({SHORTENING_KOREAN_COLUMNS[:2], SHORTENING_ENGLISH_COLUMNS[:2]})
_REQUIREMENT_COLUMNS = frozenset({SHORTENING_KOREAN_COLUMNS[0], SHORTENING_ENGLISH_COLUMNS[0]})
_SHORTENING_COLUMN_NAMES = " or ".join(
    f'"{" | ".join(columns)}"' for columns in (SHORTENING_KOREAN_COLUMNS, SHORTENING_ENGLISH_COLUMNS)
)
_MARKER_SOURCE = "{source}"
_MARKER_COUNT = "{count}"
_SHORTENING_MARKER = re.compile(
    "^"
    + re.escape(SHORTENING_MARKER)
    .replace(re.escape(_MARKER_SOURCE), r"\S+")
    .replace(re.escape(_MARKER_COUNT), r"(\d+)")
    + "$"
)
_SHORTENING_LIKE_FIRST = re.compile(r"지운|지우|removed|reworded|requirement", re.IGNORECASE)
_SHORTENING_LIKE_OTHER = re.compile(r"남는|남은|surviving|remaining|still holds", re.IGNORECASE)
_SURVIVING_COLUMN = SHORTENING_ENGLISH_COLUMNS.index(_SURVIVING_TEXT)
_CASE_COLUMN = SHORTENING_ENGLISH_COLUMNS.index(_CASE)
_QUOTED_WORDS = re.compile(r'"[^"\n]+"|“[^”\n]+”|`[^`\n]+`')
_PLACEHOLDER_WORDS = re.compile(r"그대로|같음|unchanged|\bsame\b", re.IGNORECASE)
_CASE_ARROW = "→"
_NUMBER_RANGE_PATTERN = r"(\d+)(?:\s*[-–]\s*(\d+))?"
_NUMBER_RANGE = re.compile(_NUMBER_RANGE_PATTERN)
_CLAUSE_NUMBERS = re.compile(rf"^{_NUMBER_RANGE_PATTERN}(?:\s*,\s*{_NUMBER_RANGE_PATTERN})*(?!\d)")
_RULE_POINTER = "see rule-writing"
_NUMBERS_CHECK = "shortening-numbers"
_LESSONS_CHECK = "lessons-section"
_LESSONS_FILE_NAME = "lessons.md"
_LESSONS_HEADING = "보관함에 올릴 교훈"
_LESSONS_SOURCE = "report-writing and knowledge-vault give its form, lessons or `없음` with the reason"
_HIDDEN_PREFIX = "."
_TRANSCRIPT_PREFIX = "transcript-"
_REVIEW_PREFIX = "review-"
_REVIEW_PACKET_PREFIX = "review-packet-"
_EXTRACTED_FOLDER = "extracted"
_BACKUP_NAME = re.compile(r"(?:^|-)backups?(?:-|$)", re.IGNORECASE)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_HEADING_LINE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_LESSON_TABLE_ROW = re.compile(r"^ {0,3}\|")
_DIVIDER_CELL = re.compile(r"^:?-{3,}:?$")
_PLACEHOLDER_CELL = re.compile(r"^(?:\{[^{}]*\}|<[^<>]*>|)$")
_OPENING_FENCE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")
_CLOSING_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


@dataclass(frozen=True)
class Finding:
    """One shape problem: the check that found it and what it measured."""

    check: str
    detail: str


@dataclass(frozen=True)
class _Table:
    """A Markdown table with its nearest heading, the `##` section it sits in, and the nearest non-blank line above it.

    The rows start with the header, and `in_appendix` tells a table after the appendix heading.
    """

    heading: str
    section: int
    line_above: str
    in_appendix: bool
    rows: tuple[list[str], ...]

    @property
    def header(self) -> list[str]:
        return self.rows[0]

    @property
    def body(self) -> tuple[list[str], ...]:
        return self.rows[1:]


@dataclass(frozen=True)
class _Line:
    """A line of a document and whether a code fence holds it."""

    text: str
    is_code: bool


def is_notes_report(path: str) -> bool:
    """Whether a path is a Markdown file in a project notes folder or a session folder of the app's notes folder."""
    candidate = Path(path).expanduser()
    parts = candidate.parts
    is_in_notes = _is_inside_app_notes(parts) or _is_inside_project_notes(parts)

    return is_in_notes and candidate.suffix.lower() == _REPORT_SUFFIX


def is_app_session_folder_file(path: str, home: Path | None = None) -> bool:
    """Whether a path lies inside a session folder of the desktop app's notes folder, which the app may delete.

    Only the real notes folder under the home folder counts, not a copy of it elsewhere, and only folders named
    after a session (`local_…`), since the app keeps its bulletin and other top-level files.
    """
    root = os.path.normpath((home or Path.home()) / APP_NOTES_PATH)
    relative_parts = _list_relative_parts(os.path.normpath(os.path.expanduser(path)), root)

    return len(relative_parts) > 1 and relative_parts[0].startswith(_SESSION_FOLDER_PREFIX)


def is_memory_index(path: str, claude_folder: Path | None = None) -> bool:
    """Whether a path is a Claude project's memory index, `<Claude folder>/projects/<project>/memory/MEMORY.md`.

    The Claude folder is CLAUDE_CONFIG_DIR when it is set, as in Claude Code, and `~/.claude` otherwise.
    """
    root = os.path.normpath((claude_folder or _find_claude_folder()) / _CLAUDE_PROJECTS_NAME)
    relative_parts = _list_relative_parts(os.path.normpath(os.path.expanduser(path)), root)
    is_index_name = relative_parts[1:] == (_MEMORY_FOLDER_NAME, _MEMORY_INDEX_NAME)

    return len(relative_parts) == _MEMORY_INDEX_DEPTH and is_index_name


def _list_relative_parts(path: str, root: str) -> tuple[str, ...]:
    """The parts of a path below a folder, or none when it lies outside."""
    try:
        relative_parts = Path(path).relative_to(root).parts
    except ValueError:
        return ()
    else:
        return relative_parts


def check_memory_index(text: str) -> list[Finding]:
    size = len(text.encode(_ENCODING))
    line_count = len(text.splitlines())
    is_cut = size > _MEMORY_INDEX_LOADED_BYTES or line_count > _MEMORY_INDEX_LOADED_LINES
    cut = (
        f" Claude Code loads only its first {_MEMORY_INDEX_LOADED_LINES} lines or {_MEMORY_INDEX_LOADED_BYTES:,} bytes, so the rest is not loaded."
        if is_cut
        else ""
    )

    if size > _MEMORY_INDEX_BYTE_BUDGET or line_count > _MEMORY_INDEX_LINE_BUDGET:
        detail = f"the memory index is {size:,} bytes and {line_count} lines, over its budget of {_MEMORY_INDEX_BYTE_BUDGET:,} bytes or {_MEMORY_INDEX_LINE_BUDGET} lines; pointers to finished work can move to an archive memory file.{cut}"

        return [Finding(_MEMORY_INDEX_CHECK, detail)]
    else:
        return []


def _find_claude_folder() -> Path:
    if os.environ.get(CLAUDE_CONFIG_VARIABLE):
        return Path(os.environ[CLAUDE_CONFIG_VARIABLE])
    else:
        return Path.home() / _CLAUDE_FOLDER_NAME


def _is_inside_app_notes(parts: tuple[str, ...]) -> bool:
    """A file inside a folder of the app's notes folder, wherever that folder or a copy of it sits."""
    return _NOTES_DIRECTORY_NAME in parts and len(parts) - parts.index(_NOTES_DIRECTORY_NAME) > 2


def _is_inside_project_notes(parts: tuple[str, ...]) -> bool:
    """`Documents/session-notes/<project>/…`: a file at the folder's top or in its backup does not count."""
    width = len(_PROJECT_NOTES_PARTS)

    return any(
        parts[index : index + width] == _PROJECT_NOTES_PARTS and len(parts) - index > width + 1
        for index in range(len(parts) - width)
    )


def check_report_file(path: str, text: str, home: Path | None = None) -> list[Finding]:
    """A report's checks, without the first screen's for `lessons.md`, and the lessons section of a document the
    knowledge vault reads."""
    shape = _check_lessons_file(text) if Path(path).name == _LESSONS_FILE_NAME else check_report(text)
    lessons = _check_lessons_section(text) if _is_vault_notes_document(path, home) else []

    return [*shape, *lessons]


def _is_vault_notes_document(path: str, home: Path | None) -> bool:
    """Whether the knowledge vault reads a path's lessons: a Markdown file under `~/Documents/session-notes/<project>/`,
    not a copy elsewhere, other than the index, a hidden, `transcript-`, or backup file, a reviewer's text
    (`review-` but not `review-packet-`), and a file in a hidden, `extracted`, or backup folder, as the vault's
    `vault_sources.py` and `vault_projects.py` select them (read 2026-12-31). Every notes folder counts, since the
    vault names the ones it has not registered yet. Links are resolved on both sides, so a home folder reached
    through a link still matches."""
    root = os.path.realpath((home or Path.home()) / PROJECT_NOTES_PATH)
    relative_parts = _list_relative_parts(os.path.realpath(os.path.expanduser(path)), root)

    return len(relative_parts) > 1 and _is_author_note(relative_parts)


def _is_author_note(relative_parts: tuple[str, ...]) -> bool:
    *folders, name = relative_parts
    is_reviewer_text = name.startswith(_REVIEW_PREFIX) and not name.startswith(_REVIEW_PACKET_PREFIX)
    is_set_aside = (
        name == INDEX_FILE_NAME
        or name.startswith(_TRANSCRIPT_PREFIX)
        or _is_set_aside_part(name.removesuffix(_REPORT_SUFFIX))
        or is_reviewer_text
        or any(folder == _EXTRACTED_FOLDER or _is_set_aside_part(folder) for folder in folders)
    )

    return name.endswith(_REPORT_SUFFIX) and not is_set_aside


def _is_set_aside_part(part: str) -> bool:
    """A hidden or backup file or folder name, which the vault skips wherever it stands."""
    return part.startswith(_HIDDEN_PREFIX) or _BACKUP_NAME.search(part) is not None


def _check_lessons_section(text: str) -> list[Finding]:
    """The vault reads a notes document's lessons only under this heading, at any level outside code, and reads a
    section holding only headings, a table header, HTML comments, or rows of empty or `{…}` or `<…>` cells as one
    without lessons (`vault_sources.py`, read 2026-12-31)."""
    lines = _mark_code(_HTML_COMMENT.sub(_keep_line_breaks, text.replace("\r\n", "\n")).splitlines())
    sections = _list_lessons_sections(lines)
    heading = f"`## {_LESSONS_HEADING}`"

    empty = f"the {heading} section holds only headings, a table header, HTML comments, or template placeholders, which the knowledge vault reads as no section"
    missing = f"no {heading} heading outside code fences, the only place the knowledge vault reads a notes document's lessons from"

    if any(map(_has_lesson_content, sections)):
        return []
    else:
        return [Finding(_LESSONS_CHECK, f"{empty if sections else missing}; {_LESSONS_SOURCE}")]


def _keep_line_breaks(match: re.Match[str]) -> str:
    return "\n" * match.group(0).count("\n")


def _mark_code(lines: list[str]) -> list[_Line]:
    """Each line with whether a code fence holds it, fence lines included; a fence never closed runs to the end, as
    CommonMark and the vault read it, and only a closing line of the same mark, at least as long, ends one."""
    marked = []
    fence = ""

    for line in lines:
        if fence:
            marked.append(_Line(line, True))
            fence = "" if _is_closing_fence(line, fence) else fence
        else:
            opening = _OPENING_FENCE.match(line)

            marked.append(_Line(line, opening is not None))
            fence = opening.group(1) if opening else ""
    return marked


def _is_closing_fence(line: str, fence: str) -> bool:
    closing = _CLOSING_FENCE.match(line)

    return closing is not None and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence)


def _list_lessons_sections(lines: list[_Line]) -> list[list[_Line]]:
    """Each lessons heading's lines, up to the next heading of the same or a higher level."""
    matches = [(index, _match_heading(line)) for index, line in enumerate(lines)]
    headings = [(index, len(match.group(1)), match.group(2)) for index, match in matches if match]

    return [
        lines[index + 1 : _find_section_end(headings, index, level, len(lines))]
        for index, level, title in headings
        if title == _LESSONS_HEADING
    ]


def _match_heading(line: _Line) -> re.Match[str] | None:
    return None if line.is_code else _HEADING_LINE.match(line.text)


def _find_section_end(headings: list[tuple[int, int, str]], start: int, level: int, end: int) -> int:
    return next((index for index, depth, _ in headings if index > start and depth <= level), end)


def _has_lesson_content(section: list[_Line]) -> bool:
    following = [*section[1:], _Line("", False)]

    return any(map(_is_lesson_line, section, following))


def _is_lesson_line(line: _Line, next_line: _Line) -> bool:
    """Table rows count unless they head, divide, or hold only placeholder cells; any other text counts unless it is a
    heading outside code, as the vault groups a section's lines into items."""
    if _is_lesson_table_row(line):
        cells = _split_lesson_cells(line.text)
        is_table_header = _is_lesson_table_row(next_line) and _is_divider_cells(_split_lesson_cells(next_line.text))
        is_frame = is_table_header or _is_divider_cells(cells)

        return not is_frame and not all(map(_PLACEHOLDER_CELL.match, cells))
    else:
        return bool(line.text.strip()) and not _match_heading(line)


def _is_lesson_table_row(line: _Line) -> bool:
    return not line.is_code and _LESSON_TABLE_ROW.match(line.text) is not None


def _is_divider_cells(cells: list[str]) -> bool:
    return bool(cells) and all(map(_DIVIDER_CELL.match, cells))


def _split_lesson_cells(row: str) -> list[str]:
    """The vault's own split, whose outer pipes are optional, as in GitHub's tables; `_split_cells` needs both."""
    cells = [cell.strip() for cell in _CELL_SEPARATOR.split(row.strip())]
    start = 1 if cells and not cells[0] else 0
    end = len(cells) - 1 if len(cells) > start and not cells[-1] else len(cells)

    return cells[start:end]


def check_report(text: str) -> list[Finding]:
    body = _read_body(text)
    sections = _SECTION_START.split(body)
    preamble_lines = _TITLE_LINE.sub("", sections[0], count=1).splitlines() if len(sections) > 1 else []
    preamble = "\n".join(line for line in preamble_lines if not line.startswith(_CALLOUT_LINE)).strip()
    has_summary_callout = any(line.startswith(_SUMMARY_CALLOUT) for line in preamble_lines)
    opening = sections[0] if has_summary_callout else _SECTION_MARK.join(sections[:2])

    return [*_check_opening(preamble, opening), *_check_body(body, body[len(opening) :])]


def _check_lessons_file(text: str) -> list[Finding]:
    """`lessons.md` only gathers lessons, so it has no first screen to measure and every table is a body table."""
    body = _read_body(text)

    return _check_body(body, body)


def _read_body(text: str) -> str:
    return _FENCED_CODE.sub("", _FRONTMATTER.sub("", text.replace("\r\n", "\n"), count=1))


def _check_body(body: str, rest: str) -> list[Finding]:
    """The checks of the whole body, and the table checks of the `rest` after the opening."""
    return [
        *_check_tables(rest, _BODY_CELL_LIMIT, "body"),
        *_check_shortening_tables(body),
        *_check_structure(body),
    ]


def format_findings(name: str, findings: list[Finding]) -> str:
    details = "; ".join(f"{finding.detail} [{finding.check}]" for finding in findings)

    return f"{name}: {details}"


def _check_opening(preamble: str, opening: str) -> list[Finding]:
    plain = _CALLOUT_TYPE.sub("", _INLINE_CODE.sub("", _LINK_TARGET.sub("]", opening)))
    hangul = len(_HANGUL.findall(plain))
    latin = len(_LATIN.findall(plain))
    latin_share = round(100 * latin / max(hangul + latin, 1))
    code_spans = len(_INLINE_CODE.findall(opening))
    findings = []

    if len(preamble) > _PREAMBLE_LIMIT:
        findings.append(
            Finding(
                "preamble",
                f"text before the first section outside callouts is {len(preamble)} characters (limit {_PREAMBLE_LIMIT})",
            )
        )
    if len(opening) > _OPENING_LIMIT:
        findings.append(Finding("opening", f"the opening is {len(opening)} characters (limit {_OPENING_LIMIT})"))
    if latin_share > _OPENING_LATIN_LIMIT:
        findings.append(
            Finding(
                "opening-latin",
                f"Latin letters are {latin_share}% of the opening's letters (limit {_OPENING_LATIN_LIMIT}%)",
            )
        )
    if code_spans > _OPENING_CODE_LIMIT:
        findings.append(
            Finding("opening-code", f"the opening has {code_spans} code spans (limit {_OPENING_CODE_LIMIT})")
        )
    return [*findings, *_check_tables(opening, _OPENING_CELL_LIMIT, "opening")]


def _check_tables(text: str, cell_limit: int, place: str) -> list[Finding]:
    rows = _list_table_rows(text)
    long_cells = [length for row in rows for length in map(_measure_cell, row) if length > cell_limit]
    wide_rows = [row for row in rows if len(row) > _COLUMN_LIMIT]
    findings = []

    if long_cells:
        findings.append(
            Finding(
                "table-cell",
                f"{len(long_cells)} {place} table cells over {cell_limit} characters (longest {max(long_cells)})",
            )
        )
    if wide_rows:
        findings.append(Finding("table-columns", f"{len(wide_rows)} {place} table rows over {_COLUMN_LIMIT} columns"))
    return findings


def _list_table_rows(text: str) -> list[list[str]]:
    return [row for table in _list_tables(text) for row in table.rows]


def _list_tables(text: str) -> list[_Table]:
    """Each table on its own: a header row followed by a divider opens a new one even right after another table.

    Inside a table only a divider of three or more hyphens opens one, so a `| - | - |` row meaning "none" stays a row.
    """
    lines = [line.lstrip("> ").rstrip() if line.startswith(_CALLOUT_LINE) else line for line in text.splitlines()]
    contexts: list[tuple[str, int, str, bool]] = []
    table_rows: list[list[list[str]]] = []
    heading = ""
    section = 0
    line_above = ""
    in_appendix = False
    in_table = False
    starts_table = False

    for index, line in enumerate(lines):
        follows_header = starts_table
        is_row = line.lstrip().startswith(_TABLE_LINE)
        is_divider = _is_divider(line, in_table and not follows_header)
        next_is_divider = index + 1 < len(lines) and _is_divider(lines[index + 1], in_table)
        starts_table = is_row and next_is_divider and not is_divider

        in_table = starts_table or (in_table and is_row)
        if starts_table:
            contexts.append((heading, section, line_above, in_appendix))
            table_rows.append([])
        if in_table and not is_divider:
            table_rows[-1].append(_split_cells(line))
        if line.startswith(_HEADING_MARK):
            heading = line.lstrip(_HEADING_MARK).strip()
        if line.startswith(_SECTION_MARK):
            section += 1
            in_appendix = in_appendix or bool(_APPENDIX_HEADING.match(line))
        if line.strip():
            line_above = line.strip()
    return [_Table(*context, tuple(rows)) for context, rows in zip(contexts, table_rows)]


def _is_divider(line: str, is_strict: bool) -> bool:
    return bool((_STRICT_TABLE_DIVIDER if is_strict else _TABLE_DIVIDER).match(line))


def _split_cells(line: str) -> list[str]:
    return [cell.strip() for cell in _CELL_SEPARATOR.split(line.strip().strip(_TABLE_LINE))]


def _measure_cell(cell: str) -> int:
    return len(_LINK_TARGET.sub("]", cell))


def _check_shortening_tables(body: str) -> list[Finding]:
    """Finished tables move to the appendix as dated records without a marker, and only those stop being checked."""
    tables = _list_tables(body)
    checked = [table for table in tables if not table.in_appendix or _SHORTENING_MARKER.match(table.line_above)]

    return [finding for table in checked for finding in _check_shortening_table(table, tables)]


def _check_shortening_table(table: _Table, tables: list[_Table]) -> list[Finding]:
    if _is_shortening_table(table):
        return [*_check_shortening_rows(table), *_check_clause_numbers(table, tables)]
    elif _is_shortening_like(table):
        return [
            Finding(
                "shortening-header",
                f"{_name_table(table)} looks like a shortening table, but its header is not {_SHORTENING_COLUMN_NAMES}; {_RULE_POINTER}",
            )
        ]
    else:
        return []


def _check_shortening_rows(table: _Table) -> list[Finding]:
    unquoted = [row[0] for row in table.body if not _is_quoted(_read_cell(row, _SURVIVING_COLUMN))]
    without_case = [row[0] for row in table.body if not _is_case(_read_cell(row, _CASE_COLUMN))]
    findings = []

    if unquoted:
        findings.append(
            Finding(
                "shortening-quote",
                f"{_name_table(table)}: rows that do not quote the surviving words, or call them unchanged: {len(unquoted)} (first: {unquoted[0]}); {_RULE_POINTER}",
            )
        )
    if without_case:
        findings.append(
            Finding(
                "shortening-case",
                f'{_name_table(table)}: rows without a "situation → required action" case: {len(without_case)} (first: {without_case[0]}); {_RULE_POINTER}',
            )
        )
    return findings


def _check_clause_numbers(table: _Table, tables: list[_Table]) -> list[Finding]:
    marker = _SHORTENING_MARKER.match(table.line_above)

    if marker:
        return _check_covered_numbers(table, _list_section_rows(table, tables), int(marker.group(1)))
    else:
        return [
            Finding(
                "shortening-source",
                f"{_name_table(table)} has no shortening_rows.py marker right above it, so no clause numbers can be checked; {_RULE_POINTER}",
            )
        ]


def _list_section_rows(table: _Table, tables: list[_Table]) -> list[list[str]]:
    """Rows of every table in the marked table's section whose first column is the requirement, such as the
    before-and-after table that takes the requirements whose action changes."""
    return [
        row
        for other in tables
        if other.section == table.section and other.header[0].lower() in _REQUIREMENT_COLUMNS
        for row in other.body
    ]


def _check_covered_numbers(table: _Table, section_rows: list[list[str]], count: int) -> list[Finding]:
    unnumbered = [row[0] for row in table.body if not _read_clause_numbers(row[0])]
    covered = {number for row in section_rows for number in _read_clause_numbers(row[0])}
    missing = [str(number) for number in range(1, count + 1) if number not in covered]
    beyond = [str(number) for number in sorted(covered) if number > count]
    findings = []

    if unnumbered:
        findings.append(
            Finding(
                _NUMBERS_CHECK,
                f"{_name_table(table)}: rows that do not start with clause numbers: {len(unnumbered)} (first: {unnumbered[0]}); {_RULE_POINTER}",
            )
        )
    if missing:
        findings.append(
            Finding(
                _NUMBERS_CHECK,
                f"{_name_table(table)}: no row under this heading covers clause numbers {', '.join(missing)} of {count}; {_RULE_POINTER}",
            )
        )
    if beyond:
        findings.append(
            Finding(
                _NUMBERS_CHECK,
                f"{_name_table(table)}: clause numbers {', '.join(beyond)} are above the marker's {count}; {_RULE_POINTER}",
            )
        )
    return findings


def _read_clause_numbers(cell: str) -> set[int]:
    """`4`, `4, 7`, and `3-5` at the start of a row's first cell."""
    numbers = _CLAUSE_NUMBERS.match(cell)
    spans = _NUMBER_RANGE.findall(numbers.group(0)) if numbers else []

    return {number for start, end in spans for number in range(int(start), int(end or start) + 1)}


def _read_cell(row: list[str], column: int) -> str:
    return row[column] if column < len(row) else ""


def _name_table(table: _Table) -> str:
    return f'the table under "{table.heading}"' if table.heading else "a table"


def _check_structure(body: str) -> list[Finding]:
    main_part = _INLINE_CODE.sub("", _cut_appendix(body))
    summaries = _SUMMARY_HEADING.findall(main_part)
    section_numbers = _SECTION_NUMBER.findall(main_part)
    bare_paths = _BARE_PATH.findall(_INLINE_CODE.sub("", body))
    findings = []

    if len(summaries) > 1:
        findings.append(Finding("history", f"{len(summaries)} summary or conclusion headings before the appendix"))
    if section_numbers:
        findings.append(
            Finding("section-number", f"{len(section_numbers)} references by section number instead of a heading link")
        )
    if bare_paths:
        findings.append(Finding("bare-path", f"{len(bare_paths)} absolute paths outside file:/// links"))
    return findings


def _cut_appendix(body: str) -> str:
    appendix = _APPENDIX_HEADING.search(body)

    return body[: appendix.start()] if appendix else body


def _is_shortening_table(table: _Table) -> bool:
    return tuple(cell.lower() for cell in table.header[:2]) in _SHORTENING_HEADERS


def _is_shortening_like(table: _Table) -> bool:
    return bool(_SHORTENING_LIKE_FIRST.search(table.header[0])) and any(
        _SHORTENING_LIKE_OTHER.search(cell) for cell in table.header[1:]
    )


def _is_quoted(cell: str) -> bool:
    return bool(_QUOTED_WORDS.search(cell)) and not _has_placeholder(cell)


def _is_case(cell: str) -> bool:
    return _CASE_ARROW in cell and not _has_placeholder(cell)


def _has_placeholder(cell: str) -> bool:
    """Words that say "unchanged" outside quotes; inside a quote they belong to the rule text itself."""
    return bool(_PLACEHOLDER_WORDS.search(_QUOTED_WORDS.sub("", cell)))


def main(arguments: list[str]) -> int:
    if arguments:
        failures = [_check_file(Path(argument)) for argument in arguments]
        return _EXIT_FINDINGS if any(failures) else 0
    else:
        print(_USAGE, file=sys.stderr)
        return _EXIT_USAGE


def _check_file(path: Path) -> bool:
    """Print one file's findings; True when it has some or cannot be read."""
    try:
        text = path.read_text(encoding=_ENCODING)
        absolute_path = os.path.abspath(path)
        findings = (
            check_memory_index(text) if is_memory_index(absolute_path) else check_report_file(absolute_path, text)
        )

        print(format_findings(path.name, findings) if findings else f"{path.name}: no findings")
        return bool(findings)
    except OSError as error:
        print(f"{path.name}: cannot be read ({error.strerror})", file=sys.stderr)
        return True


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
