"""Where a project's rules live, their headings, and the role list that the session hooks and the morning report read.

A project's rules are the CLAUDE.md, AGENTS.md, and .claude/CLAUDE.md files at
the root of its Git repository, the nearest folder holding `.git`, so a task
worktree reads its own copy. A heading is a line of one to six `#` and a
space; lines split on any line break, Windows `\\r\\n` included. The role list is the one
`session-management` "Project master and role sessions" defines (user
decision, 2026-11-16): under a "Role sessions" heading of any level, with any
parenthetical after it, one list item per session that starts with its title
in backticks, the project master's first, followed by `(not main)` for a
top-level role the user set apart from the main session, and `(earlier title)`
for the title a session had before a rename, listed right below its new title
until its tab shows the new one; the two marks may stand in either order. The
list ends at the next heading, and an `(earlier title)` item belongs to the
unmarked item above it in the same list. An unreadable file counts as empty.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from operator import attrgetter
from pathlib import Path

PROJECT_ROOT_MARKER = ".git"
RULES_FILES = ("CLAUDE.md", "AGENTS.md", str(Path(".claude") / "CLAUDE.md"))
_ENCODING = "utf-8"
_ROLE_HEADING = "role sessions"
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*$")
_PARENTHETICAL = re.compile(r"[ \t]*\(.*\)$")
_ROLE_ITEM = re.compile(r"^[ \t]*[-*+][ \t]+`([^`]+)`")
_NOT_MAIN_MARK = "(not main)"
_EARLIER_MARK = "(earlier title)"
_ROLE_MARKS = re.compile(rf"(?:[ \t]*(?:{re.escape(_NOT_MAIN_MARK)}|{re.escape(_EARLIER_MARK)}))*", re.IGNORECASE)


@dataclass(frozen=True)
class MasterTitles:
    """The project master's title and, while its tab is being renamed, the titles it had before (2026-12-31:
    the master's title lives only in its project's role list)."""

    current: str
    earlier: tuple[str, ...]


@dataclass(frozen=True)
class _RoleItem:
    title: str
    is_not_main: bool
    is_earlier: bool

    @property
    def is_master_title(self) -> bool:
        return bool(self.title) and not self.is_not_main and not self.is_earlier

    @property
    def is_earlier_master_title(self) -> bool:
        return bool(self.title) and not self.is_not_main and self.is_earlier


def find_project_root(folder: Path) -> Path | None:
    roots = (directory for directory in [folder, *folder.parents] if (directory / PROJECT_ROOT_MARKER).exists())

    return next(roots, None)


def list_rules_files(root: Path) -> list[Path]:
    return [root / name for name in RULES_FILES if (root / name).is_file()]


def list_headings(text: str) -> list[str]:
    return [heading.group(1) for line in text.splitlines() if (heading := _HEADING.match(line)) is not None]


def list_role_titles(folder: Path) -> set[str]:
    return {item.title for items in _list_role_lists(folder) for item in items}


def list_not_main_role_titles(folder: Path) -> set[str]:
    return {item.title for items in _list_role_lists(folder) for item in items if item.is_not_main}


def read_master_titles(folder: Path) -> MasterTitles | None:
    """The master is the first item of a role list that is neither blank nor marked, since the list puts the master
    first, with the `(earlier title)` items right below it; None when no list has one."""
    found = (titles for items in _list_role_lists(folder) if (titles := _find_master_titles(items)) is not None)

    return next(found, None)


def _find_master_titles(items: list[_RoleItem]) -> MasterTitles | None:
    first = next((index for index, item in enumerate(items) if item.is_master_title), None)

    if first is not None:
        current = items[first].title
        following = itertools.takewhile(attrgetter("is_earlier_master_title"), items[first + 1 :])
        earlier = dict.fromkeys(item.title for item in following if item.title != current)

        return MasterTitles(current, tuple(earlier))
    else:
        return None


def _list_role_lists(folder: Path) -> list[list[_RoleItem]]:
    root = find_project_root(folder)
    rules_files = list_rules_files(root) if root is not None else []

    return [items for path in rules_files for items in _parse_role_lists(_read_text(path))]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding=_ENCODING, errors="replace")
    except OSError:
        return ""


def _parse_role_lists(text: str) -> list[list[_RoleItem]]:
    role_lists: list[list[_RoleItem]] = []
    current: list[_RoleItem] | None = None

    for line in text.splitlines():
        heading = _HEADING.match(line)
        item = _ROLE_ITEM.match(line)

        if heading is not None and _is_role_heading(heading.group(1)):
            current = []
            role_lists.append(current)
        elif heading is not None:
            current = None
        elif current is not None and item is not None:
            current.append(_read_role_item(item, line))
    return role_lists


def _read_role_item(item: re.Match[str], line: str) -> _RoleItem:
    marks = _ROLE_MARKS.match(line, item.end())
    marked = marks.group(0).casefold() if marks is not None else ""

    return _RoleItem(item.group(1).strip(), _NOT_MAIN_MARK in marked, _EARLIER_MARK in marked)


def _is_role_heading(heading: str) -> bool:
    return _PARENTHETICAL.sub("", heading).casefold() == _ROLE_HEADING
