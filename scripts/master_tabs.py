"""Which Orca terminal is each project master's tab, for the morning decision report's notices (decision 2026-12-07).

The report folder's masters.json names each master by its tab title, which Orca shows as the terminal's title and the
master's own /rename sets. When a master's title changes (decision 2026-12-23: names are English), an entry keeps the
old titles in `earlier_titles` until the tab shows the new one, so a run between the two steps still finds it. Orca
keeps listing a pane whose process is gone, so connected tabs come first, then the current title before earlier ones:
the first of these groups that holds a tab decides, and it finds the master only when it holds exactly one. Titles are
compared as written, without their outer spaces, as the session hooks compare role titles.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from orca_calls import OrcaLookupError, OrcaTerminal, list_orca_terminals

MASTERS_FILE_NAME = "masters.json"
_ENCODING = "utf-8"
_PROJECT_KEY = "project"
_MASTER_KEY = "master"
_EARLIER_TITLES_KEY = "earlier_titles"
_ENVIRONMENT_KEY = "environment"
_NOTES_ROOT_KEY = "notes_root"
_WHOLE_NOTE_KEY = "whole_note"


class MasterListError(Exception):
    """The master list cannot be read or has an entry of the wrong shape."""


class TabMiss(str, Enum):
    """Why no tab was chosen; a str Enum rather than StrEnum, since the morning run's Python may be 3.9."""

    NO_TAB = "no_tab"
    SEVERAL_TABS = "several_tabs"
    LISTING_FAILED = "listing_failed"


@dataclass(frozen=True)
class MasterEntry:
    project: str
    master: str
    earlier_titles: tuple[str, ...]
    environment: str | None
    notes_root: str
    whole_note: bool


@dataclass(frozen=True)
class MasterTab:
    """Where a master's notice goes: the chosen terminal, or why none was chosen and how many tabs were in question."""

    entry: MasterEntry
    handle: str | None
    tab_title: str | None
    tab_count: int
    miss: TabMiss | None
    error: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            **asdict(self.entry),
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
    """Each environment's terminals are listed once; a listing that fails leaves its entries with the reason."""
    listings: dict[str | None, list[OrcaTerminal] | OrcaLookupError] = {}

    for environment in dict.fromkeys(entry.environment for entry in entries):
        try:
            listings[environment] = list_terminals(environment)
        except OrcaLookupError as error:
            listings[environment] = error
    return [_choose_tab(entry, listings[entry.environment]) for entry in entries]


def _choose_tab(entry: MasterEntry, listing: list[OrcaTerminal] | OrcaLookupError) -> MasterTab:
    if isinstance(listing, OrcaLookupError):
        return MasterTab(entry, None, None, 0, TabMiss.LISTING_FAILED, str(listing))
    else:
        best = _find_best_group(entry, listing)

        if len(best) == 1:
            return MasterTab(entry, best[0].handle, best[0].title, 1, None, None)
        elif best:
            return MasterTab(entry, None, None, len(best), TabMiss.SEVERAL_TABS, None)
        else:
            return MasterTab(entry, None, None, 0, TabMiss.NO_TAB, None)


def _find_best_group(entry: MasterEntry, terminals: list[OrcaTerminal]) -> list[OrcaTerminal]:
    titled = _list_titled(terminals, (entry.master, *entry.earlier_titles))
    current = _list_titled(titled, (entry.master,))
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
            master=entry[_MASTER_KEY],
            earlier_titles=tuple(entry.get(_EARLIER_TITLES_KEY, [])),
            environment=entry.get(_ENVIRONMENT_KEY),
            notes_root=entry[_NOTES_ROOT_KEY],
            whole_note=entry[_WHOLE_NOTE_KEY],
        )
    else:
        raise MasterListError(f"an entry of the list of masters has the wrong shape: {entry!r}")


def _is_entry_shape(entry: dict[str, Any]) -> bool:
    earlier = entry.get(_EARLIER_TITLES_KEY, [])
    environment = entry.get(_ENVIRONMENT_KEY)

    return (
        isinstance(entry.get(_PROJECT_KEY), str)
        and isinstance(entry.get(_MASTER_KEY), str)
        and bool(entry[_MASTER_KEY].strip())
        and isinstance(earlier, list)
        and all(isinstance(title, str) and title.strip() for title in earlier)
        and (environment is None or isinstance(environment, str))
        and isinstance(entry.get(_NOTES_ROOT_KEY), str)
        and isinstance(entry.get(_WHOLE_NOTE_KEY), bool)
    )
