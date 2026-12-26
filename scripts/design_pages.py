"""The design pages a project protects, the page guard put before design-tool code, and the review records.

A design-tool call names a file but not the page it writes: node ids carry no page, and the current page a call
starts on follows the call before it (a scratch-file trial, 2026-12-27), so a check that reads the call could only
guess. The check runs inside the design tool instead: `design-page-guard.js`, put before a call's code, refuses
writes to the protected pages and to file-wide variables, styles, annotation categories, and library imports before
they run. A project
lists its protected pages in `.agent-protected-pages.json` at the top of its repository, read from the worktree and
from the original checkout, so a worktree made before the file was added is still covered. Once a task's independent
review is finished, `design-review-record.py` prints a marker line that the page guard hook turns into a record for
the session and the agent that ran it. Plan: ~/Documents/session-notes/ai-config/plans/plan-design-page-guard.md.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skill_gate_records import get_config_directory, to_safe_name
from workflow_policy import find_repository_root, is_original_checkout, read_original_checkout

_PROTECTED_PAGES_FILE = ".agent-protected-pages.json"
FILE_KEY_PATTERN = re.compile(r"[0-9A-Za-z]{22,128}")
_RECORD_MARKER = "design-review-record: review finished "
MAIN_AGENT = ""
_PAGE_PATTERN = re.compile(r"\d+[:-]\d+")
_PAGE_SEPARATOR = ":"
_PAGE_SEPARATOR_ALTERNATIVE = "-"
_GUARD_SCRIPT = Path(__file__).resolve().parent / "design-page-guard.js"
_PAGES_PLACEHOLDER = "__PROTECTED_PAGES__"
_COMMAND_PLACEHOLDER = "__RECORD_COMMAND__"
_RECORD_COMMAND = (
    'python3 ~/.claude/scripts/design-review-record.py --file-key {file_key} --packet "<review packet file>"'
)
RECORD_SCRIPT_NAME = "design-review-record.py"
_RECORD_DIRECTORY_NAME = "design-page-guard"
_RECORD_SUFFIX = ".jsonl"
_RECORD_LIFETIME_SECONDS = 14 * 24 * 60 * 60
_SPACE = re.compile(r"\s+")
_ENCODING = "utf-8"
_LINE_END = "\n"
_FILES_KEY = "files"
_FILE_KEY_KEY = "file_key"
_PAGES_KEY = "protected_pages"
_RULES_KEY = "rules"
_ENTRY_KEYS = frozenset({_FILE_KEY_KEY, _PAGES_KEY, _RULES_KEY})
_PACKET_KEY = "packet"
_AGENT_KEY = "agent"
_TIME_KEY = "time"


class _DesignPagesError(Exception):
    """A protected-pages file or hook input the guard cannot read exactly, so the hook refuses rather than guess."""


@dataclass(frozen=True)
class ProtectedFile:
    """One design file a project protects: its key, its protected page ids, and the files and rules that say so."""

    file_key: str
    pages: tuple[str, ...]
    rules: tuple[str, ...]
    sources: tuple[Path, ...]


@dataclass(frozen=True)
class ReviewClaim:
    """A finished review that the record tool printed: the design file and the review packet that shows it."""

    file_key: str
    packet: Path


def _normalize_page_id(page_id: str) -> str:
    """A page id as the design tool writes it inside a file ("0:1"); its links write the same id as "0-1"."""
    return page_id.strip().replace(_PAGE_SEPARATOR_ALTERNATIVE, _PAGE_SEPARATOR)


def make_record_command(file_key: str) -> str:
    """The command that records a finished review of the file, as the guard and the hook's messages show it."""
    return _RECORD_COMMAND.format(file_key=file_key)


def read_page_id(value: Any) -> str | None:
    """A page id given in a tool input, as the design tool writes it inside a file, or None when it is not one."""
    if isinstance(value, str) and _PAGE_PATTERN.fullmatch(value):
        return _normalize_page_id(value)
    else:
        return None


def find_protected_file(cwd: Any, file_key: str) -> ProtectedFile | None:
    """The protected pages of a design file in the repository the session works in, joining the worktree's
    protected-pages file with the original checkout's, so neither can leave out pages the other lists."""
    root = find_repository_root(_read_folder(cwd))
    original = read_original_checkout(root) if root and not is_original_checkout(root) else None
    paths = dict.fromkeys(folder.resolve() / _PROTECTED_PAGES_FILE for folder in (root, original) if folder)
    entries = [entry for path in paths if os.path.lexists(path) for entry in _read_protected_files(path)]
    matches = [entry for entry in entries if entry.file_key == file_key]

    if matches:
        return _join_entries(matches)
    else:
        return None


def build_guard(protected: ProtectedFile) -> str:
    """The page guard for a file, its protected pages and record command written in as JavaScript literals."""
    page_list = json.dumps(list(protected.pages))
    command = json.dumps(make_record_command(protected.file_key))
    script = _GUARD_SCRIPT.read_text(encoding=_ENCODING)

    return script.replace(_PAGES_PLACEHOLDER, page_list).replace(_COMMAND_PLACEHOLDER, command)


def read_code_after_guard(code: str, guard: str) -> str | None:
    """The code after the guard with its spacing collapsed, or None when the code does not start with the guard;
    spacing is collapsed because the guard has no line comments and ends every statement with a semicolon or brace,
    so spacing changes no meaning."""
    collapsed_code = collapse_spacing(code)
    collapsed_guard = collapse_spacing(guard)

    if collapsed_code.startswith(collapsed_guard):
        return collapsed_code[len(collapsed_guard) :]
    else:
        return None


def make_record_line(claim: ReviewClaim) -> str:
    return _RECORD_MARKER + json.dumps({_FILE_KEY_KEY: claim.file_key, _PACKET_KEY: str(claim.packet)})


def read_record_lines(text: str) -> list[ReviewClaim]:
    """The finished reviews the record tool printed in a command's output; a line in another shape is not one."""
    lines = [
        line.strip()[len(_RECORD_MARKER) :] for line in text.splitlines() if line.strip().startswith(_RECORD_MARKER)
    ]

    return [claim for claim in (_read_claim(line) for line in lines) if claim]


def is_review_packet(packet: Path) -> bool:
    return packet.is_absolute() and packet.is_file() and packet.stat().st_size > 0


def _get_review_record_path(session_id: str) -> Path:
    return get_config_directory() / _RECORD_DIRECTORY_NAME / f"{to_safe_name(session_id)}{_RECORD_SUFFIX}"


def append_review_record(session_id: str, agent_id: str, claim: ReviewClaim) -> None:
    path = _get_review_record_path(session_id)
    entry = {
        _FILE_KEY_KEY: claim.file_key,
        _PACKET_KEY: str(claim.packet),
        _AGENT_KEY: agent_id,
        _TIME_KEY: time.time(),
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    _remove_expired_records(path.parent)
    with path.open("a", encoding=_ENCODING) as record_file:
        record_file.write(json.dumps(entry, ensure_ascii=False) + _LINE_END)


def has_review_record(session_id: str, agent_id: str, file_key: str) -> bool:
    """Whether the agent recorded a finished review for the file in this session whose packet is still there; a
    removed packet counts as no record, and an unreadable line is skipped."""
    path = _get_review_record_path(session_id)
    lines = path.read_text(encoding=_ENCODING).splitlines() if session_id and path.is_file() else []

    return any(_matches_review(line, agent_id, file_key) for line in lines)


def _read_folder(cwd: Any) -> Path:
    folder = Path(cwd) if isinstance(cwd, str) and cwd else None

    if folder and folder.is_absolute() and folder.is_dir():
        return folder
    else:
        raise _DesignPagesError(
            f"the working folder {cwd!r} is not an existing folder, so its protected pages are unknown"
        )


def _read_protected_files(path: Path) -> list[ProtectedFile]:
    try:
        data = json.loads(_read_regular_file(path))
    except (OSError, ValueError) as error:
        raise _DesignPagesError(f"{path} cannot be read as JSON: {error}") from error
    else:
        files = data.get(_FILES_KEY) if isinstance(data, dict) and set(data) == {_FILES_KEY} else None

        if isinstance(files, list):
            return [_read_protected_entry(entry, path) for entry in files]
        else:
            raise _DesignPagesError(f'{path} needs one key, "{_FILES_KEY}", holding a list')


def _read_protected_entry(entry: Any, path: Path) -> ProtectedFile:
    is_entry = isinstance(entry, dict) and _ENTRY_KEYS.issuperset(entry)
    file_key = entry.get(_FILE_KEY_KEY) if is_entry else None
    pages = entry.get(_PAGES_KEY) if is_entry else None
    rules = entry.get(_RULES_KEY, "") if is_entry else None

    if (
        isinstance(file_key, str)
        and FILE_KEY_PATTERN.fullmatch(file_key)
        and isinstance(pages, list)
        and pages
        and all(isinstance(page, str) and _PAGE_PATTERN.fullmatch(page) for page in pages)
        and isinstance(rules, str)
    ):
        page_ids = tuple(dict.fromkeys(_normalize_page_id(page) for page in pages))

        return ProtectedFile(file_key, page_ids, (rules,) if rules else (), (path,))
    else:
        raise _DesignPagesError(
            f'{path}: each entry needs "{_FILE_KEY_KEY}" (a design file key), a non-empty "{_PAGES_KEY}" list of page'
            f' ids such as "0:1", an optional "{_RULES_KEY}" text, and no other keys'
        )


def _read_regular_file(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding=_ENCODING)
    else:
        raise OSError(f"{path} is there but is not a readable file")


def _join_entries(entries: list[ProtectedFile]) -> ProtectedFile:
    pages = tuple(dict.fromkeys(page for entry in entries for page in entry.pages))
    rules = tuple(dict.fromkeys(rule for entry in entries for rule in entry.rules))
    sources = tuple(dict.fromkeys(source for entry in entries for source in entry.sources))

    return ProtectedFile(entries[0].file_key, pages, rules, sources)


def _read_claim(text: str) -> ReviewClaim | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    else:
        file_key = data.get(_FILE_KEY_KEY) if isinstance(data, dict) else None
        packet = data.get(_PACKET_KEY) if isinstance(data, dict) else None
        is_claim = isinstance(file_key, str) and FILE_KEY_PATTERN.fullmatch(file_key) and isinstance(packet, str)

        return ReviewClaim(str(file_key), Path(str(packet))) if is_claim else None


def _matches_review(line: str, agent_id: str, file_key: str) -> bool:
    try:
        entry = json.loads(line)
    except ValueError:
        return False
    else:
        packet = entry.get(_PACKET_KEY) if isinstance(entry, dict) else None

        return (
            isinstance(entry, dict)
            and entry.get(_FILE_KEY_KEY) == file_key
            and entry.get(_AGENT_KEY) == agent_id
            and isinstance(packet, str)
            and is_review_packet(Path(packet))
        )


def _remove_expired_records(directory: Path) -> None:
    """Drop record files no review touched for the lifetime, so the folder does not grow with every session."""
    deadline = time.time() - _RECORD_LIFETIME_SECONDS

    try:
        for record in directory.glob(f"*{_RECORD_SUFFIX}"):
            if record.stat().st_mtime < deadline:
                record.unlink(missing_ok=True)
    except OSError as error:
        print(f"design_pages: could not clear old review records: {error}", file=sys.stderr)


def collapse_spacing(text: str) -> str:
    """The text on one line, as the hook shows the guard in a refusal, since its spacing changes no meaning."""
    return _SPACE.sub(" ", text).strip()
