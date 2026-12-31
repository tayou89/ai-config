"""Which Orca terminal is each project master's tab, for the morning decision report's notices (decision 2026-12-07).

The report folder's masters.json names each project's folder, and the master's title comes from that project's role list
(`project_rules.read_master_titles`), the same list the main-session notice matches, so a rename is written in one place
(2026-12-31). While a master's tab is being renamed, the role list keeps the old title below the new one
marked `(earlier title)`, so a run between the two steps still finds it. Orca keeps listing a pane whose process is
gone, so connected tabs come first, then the current title before earlier ones: the first of these groups that holds a
tab decides, and it finds the master only when it holds exactly one. Titles are compared as written, without their
outer spaces, as the session hooks compare role titles. The folder is read on the computer that runs the report, so a
master whose tab runs on another computer needs its project's checkout here too, as every project has on the main
computer since 2026-12-17.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from orca_calls import OrcaLookupError, OrcaTerminal, list_orca_terminals
from project_rules import MasterTitles, read_master_titles

MASTERS_FILE_NAME = "masters.json"
_ENCODING = "utf-8"
_PROJECT_KEY = "project"
_FOLDER_KEY = "folder"
_ENVIRONMENT_KEY = "environment"
_NOTES_ROOT_KEY = "notes_root"
_WHOLE_NOTE_KEY = "whole_note"
_NO_MASTER_ERROR = 'no unmarked item of a "Role sessions" list in the rules of {folder} names the master'
_NO_FOLDER_ERROR = "{folder} is not a folder on this computer"


class MasterListError(Exception):
    """The master list cannot be read or has an entry of the wrong shape."""


class _MissingMasterError(Exception):
    """An entry's folder is missing or unreadable, or its role list names no master."""


class TabMiss(str, Enum):
    """Why no tab was chosen; a str Enum rather than StrEnum, since the morning run's Python may be 3.9."""

    NO_MASTER = "no_master"
    NO_TAB = "no_tab"
    SEVERAL_TABS = "several_tabs"
    LISTING_FAILED = "listing_failed"


@dataclass(frozen=True)
class MasterEntry:
    project: str
    folder: str
    environment: str | None
    notes_root: str
    whole_note: bool


@dataclass(frozen=True)
class MasterTab:
    """Where a master's notice goes: its titles, the chosen terminal, or why none was chosen and how many tabs were in
    question."""

    entry: MasterEntry
    titles: MasterTitles | None
    handle: str | None
    tab_title: str | None
    tab_count: int
    miss: TabMiss | None
    error: str | None

    def to_json(self) -> dict[str, Any]:
        master, earlier = (self.titles.current, list(self.titles.earlier)) if self.titles is not None else (None, [])

        return {
            **asdict(self.entry),
            "master": master,
            "earlier_titles": earlier,
            "handle": self.handle,
            "tab_title": self.tab_title,
            "tab_count": self.tab_count,
            "miss": self.miss.value if self.miss is not None else None,
            "error": self.error,
        }


def read_master_entries(path: Path) -> list[MasterEntry]:
    try:
        entries = json.loads(path.read_text(encoding=_ENCODING))
    except (OSError, ValueError) as error:
        raise MasterListError(f"{path}: {error}") from error
    else:
        if isinstance(entries, list):
            return [_read_entry(entry) for entry in entries]
        else:
            raise MasterListError(f"{path}: the list of masters is not a JSON list")


def find_master_tabs(
    entries: Sequence[MasterEntry],
    list_terminals: Callable[[str | None], list[OrcaTerminal]] = list_orca_terminals,
) -> list[MasterTab]:
    """Each environment's terminals are listed once; a listing that fails leaves its entries with the reason, and a
    project whose role list names no master leaves only its own entry without a tab."""
    listings: dict[str | None, list[OrcaTerminal] | OrcaLookupError] = {}

    for environment in dict.fromkeys(entry.environment for entry in entries):
        try:
            listings[environment] = list_terminals(environment)
        except OrcaLookupError as error:
            listings[environment] = error
    return [_choose_tab(entry, listings[entry.environment]) for entry in entries]


def _choose_tab(entry: MasterEntry, listing: list[OrcaTerminal] | OrcaLookupError) -> MasterTab:
    try:
        titles = _read_entry_titles(entry.folder)
    except _MissingMasterError as error:
        return MasterTab(entry, None, None, None, 0, TabMiss.NO_MASTER, str(error))
    else:
        return _match_master_tab(entry, titles, listing)


def _read_entry_titles(folder_text: str) -> MasterTitles:
    """A folder that does not exist is not searched upward, where the rules of a repository around it would name
    another project's master, and one that cannot be read leaves only its own entry without a master."""
    try:
        folder = Path(folder_text).expanduser()
        is_folder = folder.is_dir()
        titles = read_master_titles(folder) if is_folder else None
    except (OSError, RuntimeError) as error:
        raise _MissingMasterError(f"{folder_text}: {error}") from error
    else:
        if titles is not None:
            return titles
        else:
            raise _MissingMasterError((_NO_MASTER_ERROR if is_folder else _NO_FOLDER_ERROR).format(folder=folder_text))


def _match_master_tab(
    entry: MasterEntry,
    titles: MasterTitles,
    listing: list[OrcaTerminal] | OrcaLookupError,
) -> MasterTab:
    if isinstance(listing, OrcaLookupError):
        return MasterTab(entry, titles, None, None, 0, TabMiss.LISTING_FAILED, str(listing))
    else:
        best = _find_best_group(titles, listing)

        if len(best) == 1:
            return MasterTab(entry, titles, best[0].handle, best[0].title, 1, None, None)
        elif best:
            return MasterTab(entry, titles, None, None, len(best), TabMiss.SEVERAL_TABS, None)
        else:
            return MasterTab(entry, titles, None, None, 0, TabMiss.NO_TAB, None)


def _find_best_group(titles: MasterTitles, terminals: list[OrcaTerminal]) -> list[OrcaTerminal]:
    titled = _list_titled(terminals, (titles.current, *titles.earlier))
    current = _list_titled(titled, (titles.current,))
    groups = (
        [terminal for terminal in current if terminal.is_connected],
        [terminal for terminal in titled if terminal.is_connected],
        current,
        titled,
    )

    return next((group for group in groups if group), [])


def _list_titled(terminals: list[OrcaTerminal], titles: Sequence[str]) -> list[OrcaTerminal]:
    wanted = {title.strip() for title in titles}

    return [terminal for terminal in terminals if terminal.title.strip() in wanted]


def _read_entry(entry: Any) -> MasterEntry:
    if isinstance(entry, dict) and _is_entry_shape(entry):
        return MasterEntry(
            project=entry[_PROJECT_KEY],
            folder=entry[_FOLDER_KEY],
            environment=entry.get(_ENVIRONMENT_KEY),
            notes_root=entry[_NOTES_ROOT_KEY],
            whole_note=entry[_WHOLE_NOTE_KEY],
        )
    else:
        raise MasterListError(f"an entry of the list of masters has the wrong shape: {entry!r}")


def _is_entry_shape(entry: dict[str, Any]) -> bool:
    environment = entry.get(_ENVIRONMENT_KEY)

    return (
        isinstance(entry.get(_PROJECT_KEY), str)
        and isinstance(entry.get(_FOLDER_KEY), str)
        and bool(entry[_FOLDER_KEY].strip())
        and (environment is None or isinstance(environment, str))
        and isinstance(entry.get(_NOTES_ROOT_KEY), str)
        and isinstance(entry.get(_WHOLE_NOTE_KEY), bool)
    )
