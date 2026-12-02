"""Read the patches Codex applies: which files each changes, and the lines it adds and removes.

Codex hands a hook the whole patch text as `tool_input.command`, both for its apply_patch tool and inside a shell
line, where it runs a lone `apply_patch <<'EOF'` here-document itself and puts `apply_patch` and `applypatch`
programs on the shell's path for every other form (experiment e13, 2026-12-01). This module reads that text the way
Codex 0.163.0 does (codex-rs/apply-patch/src/parser.rs and streaming_parser.rs, read 2026-12-01), so a hook judges
the files Codex will change: a text Codex would refuse raises PatchError, and so does a patch naming another
environment, whose files these checks cannot place.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum

PATCH_TOOL = "apply_patch"
PATCH_PROGRAMS = frozenset({"apply_patch", "applypatch"})

_WHITESPACE = (
    "\t\n\x0b\x0c\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
_LINE_BREAK = "\n"
_CARRIAGE_RETURN = "\r"
_BEGIN_PATCH = "*** Begin Patch"
_END_PATCH = "*** End Patch"
_ADD_FILE = "*** Add File: "
_DELETE_FILE = "*** Delete File: "
_UPDATE_FILE = "*** Update File: "
_MOVE_TO = "*** Move to: "
_END_OF_FILE = "*** End of File"
_CHANGE_CONTEXT = "@@ "
_EMPTY_CHANGE_CONTEXT = "@@"
_ENVIRONMENT_ID = "*** Environment ID:"
_HEREDOC_STARTS = frozenset({"<<EOF", "<<'EOF'", '<<"EOF"'})
_HEREDOC_END = "EOF"
_HEREDOC_MIN_LINES = 4
_CONTEXT_LINE_START = " "
_ADDED_LINE_START = "+"
_REMOVED_LINE_START = "-"
_HOME_MARK = "~"
_FIRST_LINE_ERROR = "The first line of the patch must be '*** Begin Patch'"
_LAST_LINE_ERROR = "The last line of the patch must be '*** End Patch'"
_HEADER_ERROR = "'{line}' is not a valid hunk header"
_EMPTY_UPDATE_ERROR = "Update file hunk for path '{path}' is empty"
_EMPTY_CHUNK_ERROR = "Update hunk does not contain any lines"
_UNEXPECTED_LINE_ERROR = "Unexpected line found in update hunk: '{line}'"
_CONTEXT_MARKER_ERROR = "Expected update hunk to start with a @@ context marker, got: '{line}'"
_ENVIRONMENT_TWICE_ERROR = "apply_patch environment_id cannot be specified more than once"
_EMPTY_ENVIRONMENT_ERROR = "apply_patch environment_id cannot be empty"
_OTHER_ENVIRONMENT_ERROR = "the patch names environment '{name}', whose files these checks cannot place"
_PATCH_PROGRAM_PATTERN = "(?:apply_patch|applypatch)"
_PLAIN_WORD_PATTERN = r"[A-Za-z0-9_./~+:,@%^-]+"
_ASSIGNMENT_PATTERN = r"""[A-Za-z_][A-Za-z0-9_]*=(?:[^\s'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")*"""
_LINE_PART_PATTERN = r"(?:[^\n]|\\\n)"
_SHELL_PATCH_CANDIDATE = re.compile(
    rf"(?:{_ASSIGNMENT_PATTERN}\s+)*(?:cd(?:[ \t]|\\\n){_LINE_PART_PATTERN}*?&&\s*(?:{_ASSIGNMENT_PATTERN}\s+)*)?"
    rf"{_PATCH_PROGRAM_PATTERN}(?=[\s<\\]|$){_LINE_PART_PATTERN}*<<"
)
_SHELL_PATCH_HEAD = re.compile(
    rf"(?:cd[ \t]+(?:(?P<word>{_PLAIN_WORD_PATTERN})|\"(?P<string>[^\"$`\\\n]+)\"|'(?P<raw>[^']*)')[ \t]*&&[ \t]*"
    rf"{_PATCH_PROGRAM_PATTERN}(?:[ \t]+{_PLAIN_WORD_PATTERN})*|{_PATCH_PROGRAM_PATTERN})"
    r"""[ \t]*<<[ \t]*(?P<quote>['"]?)(?P<delimiter>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)[ \t]*\n"""
)
_UNREAD_SHELL_PATCH_ERROR = (
    "Codex may apply this line's here-document as a patch itself, in a form these checks cannot read; write it as"
    " `apply_patch <<'EOF'` alone, or after one plain `cd <folder> &&`"
)


class PatchError(ValueError):
    """A patch Codex would refuse, or one whose files these checks cannot place."""


@dataclass(frozen=True)
class ShellPatch:
    """A patch Codex takes from a shell line and applies itself, never running the shell: its text, and the folder a
    leading `cd` names, as written, since Codex joins it to the call's folder without expanding it."""

    text: str
    folder: str | None


class PatchFileKind(str, Enum):
    ADD = "add"
    DELETE = "delete"
    UPDATE = "update"


@dataclass(frozen=True)
class PatchFile:
    """One file a patch changes. An added file's lines are its whole content; an update's added and removed lines
    hold its context lines on both sides, as Codex matches and writes them."""

    kind: PatchFileKind
    path: str
    move_path: str | None
    added_lines: tuple[str, ...]
    removed_lines: tuple[str, ...]

    @property
    def result_path(self) -> str | None:
        """The file that holds the new text afterwards, as list_paths writes it; a deleted file leaves none."""
        if self.kind == PatchFileKind.DELETE:
            return None
        else:
            return _keep_literal(self.move_path if self.move_path is not None else self.path)

    def list_paths(self) -> list[str]:
        """Every file the change touches, a move's destination included, written so a reader that expands `~` keeps
        it as Codex does, which places every path as written."""
        return [_keep_literal(path) for path in [self.path, *([self.move_path] if self.move_path is not None else [])]]


@dataclass
class _Chunk:
    removed_lines: list[str] = field(default_factory=list)
    added_lines: list[str] = field(default_factory=list)
    is_end_of_file: bool = False

    @property
    def is_empty(self) -> bool:
        return not self.removed_lines and not self.added_lines

    def add_context_line(self, line: str) -> None:
        self.removed_lines.append(line)
        self.added_lines.append(line)


@dataclass
class _Hunk:
    kind: PatchFileKind
    path: str
    move_path: str | None = None
    added_lines: list[str] = field(default_factory=list)
    chunks: list[_Chunk] = field(default_factory=list)

    def to_patch_file(self) -> PatchFile:
        added = [*self.added_lines, *(line for chunk in self.chunks for line in chunk.added_lines)]
        removed = [line for chunk in self.chunks for line in chunk.removed_lines]

        return PatchFile(self.kind, self.path, self.move_path, tuple(added), tuple(removed))


class _Mode(Enum):
    NOT_STARTED = "not started"
    STARTED = "started"
    ADD_FILE = "add file"
    DELETE_FILE = "delete file"
    UPDATE_FILE = "update file"
    ENDED = "ended"


class _PatchReader:
    """Codex's streaming patch parser, line by line, keeping what the checks need of each file."""

    def __init__(self) -> None:
        self._mode = _Mode.NOT_STARTED
        self._hunks: list[_Hunk] = []
        self._environment: str | None = None

    @property
    def environment(self) -> str | None:
        return self._environment

    def read(self, text: str) -> list[_Hunk]:
        """Each complete line loses one carriage return at its end; the unfinished last line keeps it, as Codex's
        `finish` reads it."""
        *lines, rest = text.split(_LINE_BREAK)

        for line in lines:
            self._read_line(line[:-1] if line.endswith(_CARRIAGE_RETURN) else line)
        if rest:
            self._read_last_line(rest)
        self._check_ended()
        return self._hunks

    def _read_last_line(self, line: str) -> None:
        trimmed = _trim(line)

        if trimmed == _END_PATCH:
            self._end_patch(trimmed)
        else:
            self._read_line(line)

    def _read_line(self, line: str) -> None:
        trimmed = _trim(line)

        if self._mode == _Mode.NOT_STARTED:
            self._start_patch(trimmed)
        elif self._mode == _Mode.UPDATE_FILE:
            self._read_update_line(line)
        elif self._mode == _Mode.ENDED:
            self._check_blank_after_end(trimmed)
        elif not self._read_header(trimmed):
            self._read_added_line(line, trimmed)

    def _start_patch(self, trimmed: str) -> None:
        if trimmed == _BEGIN_PATCH:
            self._mode = _Mode.STARTED
        else:
            raise PatchError(_FIRST_LINE_ERROR)

    def _read_added_line(self, line: str, trimmed: str) -> None:
        if self._mode == _Mode.ADD_FILE and line.startswith(_ADDED_LINE_START):
            self._hunks[-1].added_lines.append(line[len(_ADDED_LINE_START) :])
        else:
            raise PatchError(_HEADER_ERROR.format(line=trimmed))

    def _read_header(self, header: str) -> bool:
        """Read the line as a header, returning whether it was one: the environment right after the start, the end,
        or a file's first line."""
        if self._mode == _Mode.STARTED and header.startswith(_ENVIRONMENT_ID):
            self._set_environment(_trim(header[len(_ENVIRONMENT_ID) :]))
            return True
        elif header == _END_PATCH:
            self._end_patch(header)
            return True
        elif header.startswith(_ADD_FILE):
            self._start_hunk(header, _Hunk(PatchFileKind.ADD, header[len(_ADD_FILE) :]), _Mode.ADD_FILE)
            return True
        elif header.startswith(_DELETE_FILE):
            self._start_hunk(header, _Hunk(PatchFileKind.DELETE, header[len(_DELETE_FILE) :]), _Mode.DELETE_FILE)
            return True
        elif header.startswith(_UPDATE_FILE):
            self._start_hunk(header, _Hunk(PatchFileKind.UPDATE, header[len(_UPDATE_FILE) :]), _Mode.UPDATE_FILE)
            return True
        else:
            return False

    def _set_environment(self, name: str) -> None:
        if self._environment is not None:
            raise PatchError(_ENVIRONMENT_TWICE_ERROR)
        elif not name:
            raise PatchError(_EMPTY_ENVIRONMENT_ERROR)
        else:
            self._environment = name

    def _end_patch(self, header: str) -> None:
        self._check_update_has_lines(header)
        self._mode = _Mode.ENDED

    def _start_hunk(self, header: str, hunk: _Hunk, mode: _Mode) -> None:
        self._check_update_has_lines(header)
        self._hunks.append(hunk)
        self._mode = mode

    def _read_update_line(self, line: str) -> None:
        """A header inside an update keeps its leading spaces, as Codex trims only the end there, and a blank line
        after `*** End of File` is skipped."""
        update_line = line.rstrip(_WHITESPACE)
        hunk = self._hunks[-1]
        is_skipped = not update_line and _is_after_end_of_file(hunk.chunks)

        if not is_skipped and not self._read_header(update_line):
            self._read_change_line(hunk, line, update_line)

    def _read_change_line(self, hunk: _Hunk, line: str, update_line: str) -> None:
        chunks = hunk.chunks
        is_context_marker = update_line == _EMPTY_CHANGE_CONTEXT or update_line.startswith(_CHANGE_CONTEXT)

        _check_marker_after_end_of_file(chunks, line, is_context_marker)
        if not chunks and hunk.move_path is None and update_line.startswith(_MOVE_TO):
            hunk.move_path = update_line[len(_MOVE_TO) :]
        elif is_context_marker:
            _check_last_chunk_has_lines(chunks, _UNEXPECTED_LINE_ERROR.format(line=line))
            chunks.append(_Chunk())
        elif update_line == _END_OF_FILE:
            _check_last_chunk_has_lines(chunks, _EMPTY_CHUNK_ERROR)
            _mark_end_of_file(chunks)
        else:
            _read_chunk_line(chunks, line)

    def _check_blank_after_end(self, trimmed: str) -> None:
        if trimmed:
            raise PatchError(_LAST_LINE_ERROR)

    def _check_ended(self) -> None:
        if self._mode != _Mode.ENDED:
            raise PatchError(_LAST_LINE_ERROR)

    def _check_update_has_lines(self, header: str) -> None:
        """An update must change something, and its last chunk must hold a line, before the next header."""
        chunks = self._hunks[-1].chunks if self._mode == _Mode.UPDATE_FILE else None

        if chunks is not None and not chunks:
            raise PatchError(_EMPTY_UPDATE_ERROR.format(path=self._hunks[-1].path))
        if chunks:
            _check_last_chunk_has_lines(
                chunks, _EMPTY_CHUNK_ERROR if header == _END_PATCH else _UNEXPECTED_LINE_ERROR.format(line=header)
            )


def _read_chunk_line(chunks: list[_Chunk], line: str) -> None:
    """An empty line is an empty context line."""
    if not line:
        _open_chunk(chunks).add_context_line("")
    elif line.startswith(_CONTEXT_LINE_START):
        _open_chunk(chunks).add_context_line(line[len(_CONTEXT_LINE_START) :])
    elif line.startswith(_ADDED_LINE_START):
        _open_chunk(chunks).added_lines.append(line[len(_ADDED_LINE_START) :])
    elif line.startswith(_REMOVED_LINE_START):
        _open_chunk(chunks).removed_lines.append(line[len(_REMOVED_LINE_START) :])
    elif chunks and not chunks[-1].is_empty:
        raise PatchError(_CONTEXT_MARKER_ERROR.format(line=line))
    else:
        raise PatchError(_UNEXPECTED_LINE_ERROR.format(line=line))


def _open_chunk(chunks: list[_Chunk]) -> _Chunk:
    """The chunk a changed line goes in: the last one, or a first one when no `@@` came before."""
    if not chunks:
        chunks.append(_Chunk())
    return chunks[-1]


def _mark_end_of_file(chunks: list[_Chunk]) -> None:
    """Codex lets `*** End of File` before any chunk pass without marking one."""
    if chunks:
        chunks[-1].is_end_of_file = True


def _is_after_end_of_file(chunks: list[_Chunk]) -> bool:
    return bool(chunks) and chunks[-1].is_end_of_file


def _check_marker_after_end_of_file(chunks: list[_Chunk], line: str, is_context_marker: bool) -> None:
    if _is_after_end_of_file(chunks) and not is_context_marker:
        raise PatchError(_CONTEXT_MARKER_ERROR.format(line=line))


def _check_last_chunk_has_lines(chunks: list[_Chunk], message: str) -> None:
    if chunks and chunks[-1].is_empty:
        raise PatchError(message)


def read_patch(text: str) -> list[PatchFile]:
    """The files a patch changes, in its order; a text Codex would refuse, or one naming another environment, raises
    PatchError."""
    lines = _split_lines(_trim(text))
    reader = _PatchReader()
    hunks = reader.read(_LINE_BREAK.join(_find_patch_lines(lines)))

    if reader.environment is not None:
        raise PatchError(_OTHER_ENVIRONMENT_ERROR.format(name=reader.environment))
    else:
        return [hunk.to_patch_file() for hunk in hunks]


def read_shell_patch(script: str) -> ShellPatch | None:
    """The patch Codex 0.163.0 applies itself in place of running a shell line: a lone `apply_patch` or
    `applypatch` fed one here-document, alone or after one `cd <folder> &&`, the line holding nothing else
    (extract_apply_patch_from_bash in invocation.rs, read 2026-12-01). Codex reads that here-document as written, so a
    variable in it stays as it is. A line that starts that way but which this reader cannot match exactly, such as a
    `cd` to a quoted variable, raises PatchError; any other line is run by the shell and gives None."""
    text = script.lstrip()
    head = _SHELL_PATCH_HEAD.match(text)

    if head is not None:
        return _read_shell_patch_body(text, head)
    elif _SHELL_PATCH_CANDIDATE.match(text):
        raise PatchError(_UNREAD_SHELL_PATCH_ERROR)
    else:
        return None


def _read_shell_patch_body(text: str, head: re.Match[str]) -> ShellPatch | None:
    """Codex trims the line breaks that end the here-document; a line holding more after it is run by the shell."""
    lines = text[head.end() :].split(_LINE_BREAK)
    end = next((index for index, line in enumerate(lines) if line == head["delimiter"]), None)
    rest = _LINE_BREAK.join(lines[end + 1 :]) if end is not None else ""
    folder = next((head[name] for name in ("word", "string", "raw") if head[name] is not None), None)

    if end is None:
        raise PatchError(_UNREAD_SHELL_PATCH_ERROR)
    elif rest.strip():
        return None
    else:
        return ShellPatch(_LINE_BREAK.join(lines[:end]).rstrip(_LINE_BREAK), folder)


def _keep_literal(path: str) -> str:
    return os.path.join(os.curdir, path) if path.startswith(_HOME_MARK) else path


def _trim(text: str) -> str:
    """Rust's `trim`, whose white space leaves out the separator controls Python's `strip` removes."""
    return text.strip(_WHITESPACE)


def _split_lines(text: str) -> list[str]:
    """Rust's `lines` on a trimmed text: a carriage return goes only before a line break."""
    parts = text.split(_LINE_BREAK) if text else []

    return [part[:-1] if part.endswith(_CARRIAGE_RETURN) else part for part in parts[:-1]] + parts[-1:]


def _find_patch_lines(lines: list[str]) -> list[str]:
    """The lines between the patch's markers, also inside a here-document a model passed as one word."""
    try:
        _check_patch_boundaries(lines)
        return lines
    except PatchError:
        inner_lines = lines[1:-1]
        is_heredoc = (
            len(lines) >= _HEREDOC_MIN_LINES and lines[0] in _HEREDOC_STARTS and lines[-1].endswith(_HEREDOC_END)
        )

        if is_heredoc:
            _check_patch_boundaries(inner_lines)
            return inner_lines
        else:
            raise


def _check_patch_boundaries(lines: list[str]) -> None:
    first = _trim(lines[0]) if lines else None
    last = _trim(lines[-1]) if lines else None

    if first is not None and first != _BEGIN_PATCH:
        raise PatchError(_FIRST_LINE_ERROR)
    elif first is None or last != _END_PATCH:
        raise PatchError(_LAST_LINE_ERROR)
