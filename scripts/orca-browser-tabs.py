#!/usr/bin/env python3
"""orca-browser-tabs.py — open the pages a reply asks the user to look at in Orca's browser through one record of the
tabs this session opened, so it reuses them and closes the ones a newer reply on the same topic or a recorded decision
replaced, since a master that opened every link of every reply as a new tab left 46 open in one day and the user asked
that no project do that again (user correction, 2026-12-27).

Usage:
    orca-browser-tabs.py show --topic <name> [--beside] [--driven] [--worktree <selector>] <url>...
    orca-browser-tabs.py close (--topic <name> | --all | --page <id>...) [--handle <terminal handle>]
    orca-browser-tabs.py list [--handle <terminal handle>]

`show` takes every page of one topic (a comparison, a preview) that the reply asks the user to look at. A tab of that
topic that still shows a page is reloaded, a tab the user opened on it is left alone and named, and the rest open
behind the visible tab, or with --beside in the pane beside the calling terminal, which Orca reuses for a later page.
Once every page opened, the topic's other tabs close. `close` closes a topic's tabs once its decision is recorded, or
every topic's at the end of the work. Other topics are never touched, and no tab closes or reloads that the user moved
to another address since it opened or that holds notes the user left and has not sent; those are forgotten or kept and
named; each tab's address is read again right before it closes, and a change of only the query or the fragment, such
as a design tool's selected frame, stays the same page. Tabs this session did not open are never closed, apart from
`close --page`, for tabs the user asked in their own words to close. The output's `pages` gives each shown page's id,
so a session that opens a page for its own browser work (reading a console, checking a layout) passes --driven, drives
it with `orca browser` commands, and closes its topic when that work ends; its address changing then does not count as
the user moving it. A close waits until Orca's list no longer shows the tab, since a close finishes a moment after
Orca answers.

Orca records no owner for a tab, and its `active` field marks the one tab its commands act on across all workspaces,
which a new tab takes, not the tab the user sees (Orca 1.4.323, observed 2026-12-27). So this script keeps the page ids it
opened per Orca terminal, named by the ORCA_TERMINAL_HANDLE variable Orca sets in each terminal and its subagents
inherit, and per topic, in ~/.local/state/orca-browser-tabs/<handle>.json (folder 0700, files 0600), one call at a time
per terminal. A page the list no longer shows was closed by the user and is forgotten. --handle reads or closes the
record of a terminal Orca no longer runs, such as one a finished or replaced session left; a live one's stays its own.
A record this script cannot read stops the call and is left as it is, to be moved to the Trash.

Exit codes:
    0  done
    1  an Orca call or the record failed; the output names it, and no topic closes when one of its pages failed to open
    2  not in an Orca terminal, or a usage error
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from atomic_write import replace_file
from integration_lock import LockTimeoutError, hold_file_lock

HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
STATE_DIRECTORY = Path.home() / ".local" / "state" / "orca-browser-tabs"
EXIT_DONE = 0
EXIT_FAILED = 1
EXIT_UNUSABLE = 2
CURRENT_WORKTREE = "current"
_HANDLE_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ORCA_PROGRAM = "orca"
_ORCA_TIMEOUT_SECONDS = 30
_LOAD_WAIT_MILLISECONDS = "10000"
_LOCK_WAIT_SECONDS = 60
_LOCK_POLL_SECONDS = 0.5
_CLOSE_SETTLE_SECONDS = 5.0
_CLOSE_POLL_SECONDS = 0.5
_ORCA_ERROR_LIMIT = 300
_WORKTREE_PATH_SEPARATOR = "::"
_ENCODING = "utf-8"
_FOLDER_MODE = 0o700
_FILE_MODE = 0o600
_LOCK_SUFFIX = ".lock"
_STATE_SUFFIX = ".json"
_PATH_SLASH = "/"
_PAGES_KEY = "pages"
_FAILED_KEY = "failed"
_RESULT_KEY = "result"
_OK_KEY = "ok"
_ERROR_KEY = "error"
_MESSAGE_KEY = "message"
_TABS_KEY = "tabs"
_TAB_KEY = "tab"
_ANNOTATIONS_KEY = "annotations"
_PAGE_ID_KEY = "browserPageId"
_URL_KEY = "url"
_WORKTREE_ID_KEY = "worktreeId"
_WORKTREE_KEY = "worktree"
_PATH_KEY = "path"
_STATE_FIELD = "state"
_TERMINALS_KEY = "terminals"
_SHOW_COMMAND = "show"
_LIST_COMMAND = "list"
_TOPIC_OPTION = "--topic"
_HANDLE_OPTION = "--handle"
_HANDLE_HELP = "the record of a terminal Orca no longer runs"
_HANDLE_KEY = "handle"
_PAGE_OPTION = "--page"
_WORKTREE_OPTION = "--worktree"
_URL_OPTION = "--url"
_EXPECT_URL_OPTION = "--expect-url"
_PATH_SELECTOR_PREFIX = "path:"
_ALL_WORKTREES = "all"
_TAB_LIST = ("browser", "tab", "list")
_TAB_SHOW = ("browser", "tab", "show")
_TAB_CREATE = ("browser", "tab", "create")
_TAB_CLOSE = ("browser", "tab", "close")
_TAB_ANNOTATIONS = ("browser", "tab", "annotations")
_RELOAD = ("browser", "reload")
_TERMINAL_LIST = ("terminal", "list")
_WAIT_FOR_LOAD = ("browser", "wait", "--load", "load", "--timeout", _LOAD_WAIT_MILLISECONDS)
_WORKTREE_SHOW = ("worktree", "show")
_BESIDE_PLACEMENT = ("--split", "right")
_NEXT_STEP = (
    "Once the decision this topic served is recorded, run close --topic with it; before reporting the work done, close"
    " the topics that are settled and ask the user, naming each, whether to close the others."
)


class _TabState(str, Enum):
    OPEN = "open"
    MOVED = "moved"
    CLOSED = "closed"


class OrcaError(Exception):
    """An Orca call that failed or answered in a shape this script does not read."""


class RecordError(Exception):
    """The record of this terminal's tabs cannot be read or written; it is left as it is."""


@dataclass
class OwnedPage:
    """A tab this terminal's session opened: its page id, its topic, the address it asked for, the address Orca showed
    once the page loaded (a page may redirect), the workspace folder it opened in, and whether the session drives it
    with its own browser commands, so its address changing does not mean the user moved it."""

    page: str
    topic: str
    url: str
    seen_url: str | None
    worktree_path: str
    is_driven: bool = False


@dataclass(frozen=True)
class BrowserTab:
    page: str
    url: str
    worktree_id: str


@dataclass
class Outcome:
    opened: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    pages: dict[str, str] = field(default_factory=dict)
    users_tabs: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    kept_with_notes: list[str] = field(default_factory=list)
    forgotten_moved: list[str] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    next: str = ""


@dataclass(frozen=True)
class _ShowRequest:
    topic: str
    urls: Sequence[str]
    worktree_path: str
    is_beside: bool
    is_driven: bool


class _SaveRecord:
    """Writes the record of this terminal's tabs; a failed write is named and the next write tries again."""

    def __init__(self, path: Path, outcome_failures: list[str]) -> None:
        self._path = path
        self._failures = outcome_failures

    def __call__(self, owned: list[OwnedPage]) -> None:
        try:
            _save_owned(self._path, owned)
        except OSError as error:
            self._failures.append(f"could not write the record {self._path}: {error}")


def main(arguments: Sequence[str]) -> int:
    options = _parse_arguments(arguments)
    own_handle = _read_handle()
    named = getattr(options, _HANDLE_KEY, None)
    handle = named if named is not None else own_handle

    if own_handle is None or handle is None or not _HANDLE_PATTERN.fullmatch(handle):
        print(
            f"Not in an Orca terminal ({HANDLE_VARIABLE} is not set), or the handle is malformed: give the links instead."
        )
        return EXIT_UNUSABLE
    elif handle != own_handle and _is_live_terminal(handle):
        print(f"{handle} is a terminal Orca still runs: only that session closes or lists its own tabs.")
        return EXIT_UNUSABLE
    else:
        try:
            return _run(options, handle)
        except RecordError as error:
            print(json.dumps({_FAILED_KEY: [str(error)]}, ensure_ascii=False, indent=2))
            return EXIT_FAILED


def _run(options: argparse.Namespace, handle: str) -> int:
    if options.command == _LIST_COMMAND:
        listing = _run_list(handle)

        print(json.dumps(listing, ensure_ascii=False, indent=2))
        return EXIT_FAILED if listing[_FAILED_KEY] else EXIT_DONE
    elif options.command == _SHOW_COMMAND:
        request = _ShowRequest(options.topic, options.urls, options.worktree, options.beside, options.driven)
        outcome = _run_show(handle, request)
    elif options.pages:
        outcome = _run_close_pages(handle, set(options.pages))
    else:
        outcome = _run_close(handle, None if options.all else {options.topic})
    print(json.dumps(asdict(outcome), ensure_ascii=False, indent=2))
    return EXIT_FAILED if outcome.failed else EXIT_DONE


def _parse_arguments(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Open review pages in Orca once each and close this session's old tabs."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser(_SHOW_COMMAND, help="open or reuse one topic's pages and close that topic's other tabs")
    show.add_argument("urls", nargs="+")
    show.add_argument(_TOPIC_OPTION, required=True, help="what these pages are for, such as one comparison")
    show.add_argument("--beside", action="store_true", help="open in the pane beside this terminal")
    show.add_argument("--driven", action="store_true", help="pages this session drives with orca browser commands")
    show.add_argument(_WORKTREE_OPTION, default=CURRENT_WORKTREE, help="Orca workspace selector (default: current)")
    close = commands.add_parser("close", help="close one topic's tabs, every topic's, or tabs the user named")
    which = close.add_mutually_exclusive_group(required=True)
    which.add_argument(_TOPIC_OPTION, help="the topic whose decision is recorded")
    which.add_argument("--all", action="store_true", help="every topic, once none is still in use")
    which.add_argument(_PAGE_OPTION, dest="pages", nargs="+", help="page ids of tabs the user asked to close")
    close.add_argument(_HANDLE_OPTION, help=_HANDLE_HELP)
    listing = commands.add_parser(_LIST_COMMAND, help="show the tabs this session opened")
    listing.add_argument(_HANDLE_OPTION, help=_HANDLE_HELP)
    return parser.parse_args(arguments)


def _run_show(handle: str, request: _ShowRequest) -> Outcome:
    with _hold_record(handle) as path:
        owned = _load_owned(path)

        try:
            worktree_path = _resolve_worktree_path(request.worktree_path)
            tabs = _list_tabs()
        except OrcaError as error:
            return Outcome(failed=[str(error)])
        else:
            failures: list[str] = []
            resolved = _ShowRequest(request.topic, request.urls, worktree_path, request.is_beside, request.is_driven)
            outcome = _show_pages(owned, tabs, resolved, _SaveRecord(path, failures))

            outcome.failed.extend(failures)
            outcome.next = _NEXT_STEP
            return outcome


def _run_close(handle: str, topics: set[str] | None) -> Outcome:
    with _hold_record(handle) as path:
        owned = _load_owned(path)

        try:
            tabs = _list_tabs()
        except OrcaError as error:
            return Outcome(failed=[str(error)])
        else:
            outcome = Outcome()
            present = [page for page in owned if page.page in tabs]

            for topic in sorted(topics if topics is not None else {page.topic for page in present}):
                _close_pages(present, [page for page in present if page.topic == topic], outcome)
            _save_closing_record(path, present)
            return outcome


def _run_close_pages(handle: str, pages: set[str]) -> Outcome:
    """Closes tabs the user asked to close by name, recorded or not, keeping one that holds notes they have not sent."""
    with _hold_record(handle) as path:
        owned = _load_owned(path)

        try:
            tabs = _list_tabs()
        except OrcaError as error:
            return Outcome(failed=[str(error)])
        else:
            outcome = Outcome()
            named = [_find_named_page(owned, tabs[page]) for page in sorted(pages) if page in tabs]
            present = [page for page in owned if page.page in tabs]

            _close_pages(present, named, outcome, keeps_moved=False)
            outcome.failed.extend(f"no open tab {page}" for page in sorted(pages) if page not in tabs)
            _save_closing_record(path, present)
            return outcome


def _find_named_page(owned: list[OwnedPage], tab: BrowserTab) -> OwnedPage:
    recorded = next((page for page in owned if page.page == tab.page), None)

    return recorded if recorded is not None else OwnedPage(tab.page, "", tab.url, tab.url, "")


def _run_list(handle: str) -> dict[str, Any]:
    with _hold_record(handle) as path:
        owned = _load_owned(path)

        try:
            tabs = _list_tabs()
        except OrcaError as error:
            return {_PAGES_KEY: [asdict(page) for page in owned], _FAILED_KEY: [str(error)]}
        else:
            return {_PAGES_KEY: [_describe_page(page, tabs.get(page.page)) for page in owned], _FAILED_KEY: []}


def _describe_page(page: OwnedPage, tab: BrowserTab | None) -> dict[str, Any]:
    if tab is None:
        state = _TabState.CLOSED
    elif _is_taken_over(page, tab.url):
        state = _TabState.MOVED
    else:
        state = _TabState.OPEN
    return {**asdict(page), _STATE_FIELD: state.value}


def _show_pages(
    owned: list[OwnedPage],
    tabs: dict[str, BrowserTab],
    request: _ShowRequest,
    save: _SaveRecord,
) -> Outcome:
    """Saves the record after each tab it opens, so a call cut short leaves none unrecorded."""
    outcome = Outcome()
    listed = dict(tabs)
    present = [page for page in owned if page.page in listed]
    kept: list[OwnedPage] = []
    opened_now: list[OwnedPage] = []

    for url in dict.fromkeys(request.urls):
        own = _find_own_tab(present, listed, url, request)
        users = _find_users_tab(present, listed, url, request.worktree_path)

        if own is not None and not request.is_beside:
            _reuse_tab(own, listed[own.page], outcome)
            kept.append(own)
        elif users is not None:
            outcome.users_tabs.append(url)
        else:
            opened = _open_tab(url, request, outcome)

            if opened is not None:
                listed[opened.page] = BrowserTab(opened.page, url, _WORKTREE_PATH_SEPARATOR + request.worktree_path)
                present.append(opened)
                kept.append(opened)
                opened_now.append(opened)
                save(present)
    if not outcome.failed:
        topic_pages = [page for page in present if page.topic == request.topic and page not in kept]

        _close_pages(present, topic_pages, outcome)
    _record_seen_urls(opened_now, outcome)
    save(present)
    return outcome


def _close_pages(
    present: list[OwnedPage],
    pages: list[OwnedPage],
    outcome: Outcome,
    keeps_moved: bool = True,
) -> None:
    """Closes these pages, reading each one's address right before closing it, so a tab the user moved meanwhile is
    forgotten instead; then waits until Orca's list no longer shows the closed tabs, since a close finishes a moment
    after Orca answers, and a later call would take a closing tab for one the user opened."""
    closed: set[str] = set()

    for page in pages:
        address = _read_address(page, outcome)

        if address is None:
            outcome.unsettled.append(f"left open, its address unread: {page.url}")
        elif keeps_moved and _is_taken_over(page, address):
            outcome.forgotten_moved.append(address)
            _forget(present, page)
        elif _has_notes(page, outcome):
            outcome.kept_with_notes.append(address)
        elif _close_tab(page, outcome):
            outcome.closed.append(page.url)
            closed.add(page.page)
            _forget(present, page)
    _wait_until_gone(closed, outcome)


def _forget(present: list[OwnedPage], page: OwnedPage) -> None:
    if page in present:
        present.remove(page)


def _wait_until_gone(pages: set[str], outcome: Outcome) -> None:
    deadline = time.monotonic() + _CLOSE_SETTLE_SECONDS
    remaining = _list_remaining(pages) if pages else set()

    while remaining and time.monotonic() < deadline:
        time.sleep(_CLOSE_POLL_SECONDS)
        remaining = _list_remaining(remaining)
    outcome.unsettled.extend(f"still closing: {page}" for page in sorted(remaining))


def _list_remaining(pages: set[str]) -> set[str]:
    try:
        return pages & set(_list_tabs())
    except OrcaError:
        return pages


def _find_own_tab(
    present: list[OwnedPage],
    tabs: dict[str, BrowserTab],
    url: str,
    request: _ShowRequest,
) -> OwnedPage | None:
    return next(
        (
            page
            for page in present
            if page.topic == request.topic
            and page.worktree_path == request.worktree_path
            and not _is_taken_over(page, tabs[page.page].url)
            and (_is_same_address(url, page.url) or _is_same_address(url, tabs[page.page].url))
        ),
        None,
    )


def _find_users_tab(
    present: list[OwnedPage],
    tabs: dict[str, BrowserTab],
    url: str,
    worktree_path: str,
) -> BrowserTab | None:
    owned_pages = {page.page for page in present}

    return next(
        (
            tab
            for tab in tabs.values()
            if tab.page not in owned_pages and _is_same_address(url, tab.url) and _is_in_worktree(tab, worktree_path)
        ),
        None,
    )


def _reuse_tab(page: OwnedPage, tab: BrowserTab, outcome: Outcome) -> None:
    """Reloads only while the page shows the address the list gave and holds no unsent notes of the user's."""
    if _has_notes(page, outcome):
        outcome.kept_with_notes.append(tab.url)
    else:
        try:
            _run_orca([*_RELOAD, _PAGE_OPTION, page.page, _EXPECT_URL_OPTION, tab.url])
            outcome.reused.append(page.url)
            outcome.pages[page.url] = page.page
        except OrcaError as error:
            outcome.failed.append(str(error))


def _open_tab(url: str, request: _ShowRequest, outcome: Outcome) -> OwnedPage | None:
    placement = _BESIDE_PLACEMENT if request.is_beside else ()
    location = f"{_PATH_SELECTOR_PREFIX}{request.worktree_path}"

    try:
        result = _run_orca([*_TAB_CREATE, _URL_OPTION, url, _WORKTREE_OPTION, location, *placement])
        page = result.get(_PAGE_ID_KEY) if isinstance(result, dict) else None

        if isinstance(page, str) and page:
            outcome.opened.append(url)
            outcome.pages[url] = page
            return OwnedPage(page, request.topic, url, None, request.worktree_path, request.is_driven)
        else:
            outcome.failed.append(f"orca browser tab create: no page id for {url}")
            return None
    except OrcaError as error:
        outcome.failed.append(str(error))
        return None


def _read_address(page: OwnedPage, outcome: Outcome) -> str | None:
    """The address the tab shows now; None, and the failure named, when Orca cannot say."""
    try:
        result = _run_orca([*_TAB_SHOW, _PAGE_OPTION, page.page])
        tab = result.get(_TAB_KEY, result) if isinstance(result, dict) else None
        address = tab.get(_URL_KEY) if isinstance(tab, dict) else None

        if isinstance(address, str):
            return address
        else:
            outcome.failed.append(f"orca browser tab show: no address for {page.page}")
            return None
    except OrcaError as error:
        outcome.failed.append(str(error))
        return None


def _has_notes(page: OwnedPage, outcome: Outcome) -> bool:
    """Notes the user left on the tab and has not sent; a failed read counts as notes, so nothing of theirs is lost."""
    try:
        result = _run_orca([*_TAB_ANNOTATIONS, _PAGE_OPTION, page.page])
        notes = result.get(_ANNOTATIONS_KEY) if isinstance(result, dict) else None

        return not (isinstance(notes, list) and len(notes) == 0)
    except OrcaError as error:
        outcome.failed.append(str(error))
        return True


def _close_tab(page: OwnedPage, outcome: Outcome) -> bool:
    try:
        _run_orca([*_TAB_CLOSE, _PAGE_OPTION, page.page])
        return True
    except OrcaError as error:
        outcome.failed.append(str(error))
        return False


def _record_seen_urls(opened_now: list[OwnedPage], outcome: Outcome) -> None:
    """Waits for each page this call opened to load and keeps the address it shows then, so a redirect is not taken
    for the user moving it; a page that does not load in time is named as slow and keeps only the asked address."""
    for page in opened_now:
        try:
            _run_orca([*_WAIT_FOR_LOAD, _PAGE_OPTION, page.page])
        except OrcaError:
            outcome.unsettled.append(f"not loaded in time: {page.url}")
        else:
            page.seen_url = _read_address(page, outcome)


def _is_taken_over(owned: OwnedPage, address: str) -> bool:
    """The tab shows another page than this session opened in it, so the user has moved it; a change of only the
    query or the fragment, such as a design tool's selected frame, stays the same page, and a tab the session drives
    itself is never taken for moved."""
    return not (owned.is_driven or _is_same_page(address, owned.url) or _is_same_page(address, owned.seen_url))


def _is_same_page(first: str, second: str | None) -> bool:
    return second is not None and _locate_page(first) == _locate_page(second)


def _locate_page(address: str) -> tuple[str, str, str]:
    parts = urlsplit(address)

    return parts.scheme, parts.netloc, parts.path.rstrip(_PATH_SLASH) or _PATH_SLASH


def _is_same_address(first: str, second: str | None) -> bool:
    """Addresses that differ only by a trailing slash on the path show the same page, as a server's redirect from
    /site to /site/ does."""
    return second is not None and _normalize_address(first) == _normalize_address(second)


def _normalize_address(address: str) -> str:
    parts = urlsplit(address)
    path = parts.path.rstrip(_PATH_SLASH) or _PATH_SLASH

    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _is_in_worktree(tab: BrowserTab, worktree_path: str) -> bool:
    """Orca names a tab's workspace as <project id>::<folder>."""
    return tab.worktree_id.endswith(_WORKTREE_PATH_SEPARATOR + worktree_path)


def _is_live_terminal(handle: str) -> bool:
    """Orca lists the terminals it still runs; when it cannot answer, the terminal counts as live, so no session
    closes another's tabs on a guess."""
    try:
        result = _run_orca([*_TERMINAL_LIST])
        terminals = result.get(_TERMINALS_KEY) if isinstance(result, dict) else None

        return not isinstance(terminals, list) or any(
            isinstance(item, dict) and item.get(_HANDLE_KEY) == handle for item in terminals
        )
    except OrcaError:
        return True


def _run_orca(arguments: Sequence[str]) -> Any:
    """The result of one Orca call made with --json."""
    try:
        completed = subprocess.run(
            [_ORCA_PROGRAM, *arguments, "--json"],
            capture_output=True,
            text=True,
            timeout=_ORCA_TIMEOUT_SECONDS,
            check=False,
        )
        answer = json.loads(completed.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise OrcaError(f"orca {' '.join(arguments)}: {error}") from error
    else:
        if isinstance(answer, dict) and answer.get(_OK_KEY) is True and completed.returncode == 0:
            return answer.get(_RESULT_KEY)
        else:
            raise OrcaError(f"orca {' '.join(arguments)}: {_describe_failure(answer, completed)}")


def _describe_failure(answer: Any, completed: subprocess.CompletedProcess[str]) -> str:
    error = answer.get(_ERROR_KEY) if isinstance(answer, dict) else None
    message = error.get(_MESSAGE_KEY) if isinstance(error, dict) else None
    text = message if isinstance(message, str) else (completed.stderr or completed.stdout)

    return f"exit {completed.returncode}: {text.strip()[:_ORCA_ERROR_LIMIT]}"


def _list_tabs() -> dict[str, BrowserTab]:
    result = _run_orca([*_TAB_LIST, _WORKTREE_OPTION, _ALL_WORKTREES])
    tabs = result.get(_TABS_KEY) if isinstance(result, dict) else None

    if isinstance(tabs, list):
        return {tab.page: tab for tab in (_read_tab(item) for item in tabs) if tab is not None}
    else:
        raise OrcaError("orca browser tab list: the answer has no list of tabs")


def _read_tab(item: Any) -> BrowserTab | None:
    if isinstance(item, dict) and isinstance(item.get(_PAGE_ID_KEY), str):
        return BrowserTab(
            page=item[_PAGE_ID_KEY],
            url=_read_text(item, _URL_KEY),
            worktree_id=_read_text(item, _WORKTREE_ID_KEY),
        )
    else:
        return None


def _read_text(item: dict[str, Any], key: str) -> str:
    value = item.get(key)

    return value if isinstance(value, str) else ""


def _resolve_worktree_path(selector: str) -> str:
    result = _run_orca([*_WORKTREE_SHOW, _WORKTREE_OPTION, selector])
    worktree = result.get(_WORKTREE_KEY) if isinstance(result, dict) else None
    path = worktree.get(_PATH_KEY) if isinstance(worktree, dict) else None

    if isinstance(path, str) and path:
        return path
    else:
        raise OrcaError(f"orca worktree show: no folder for {selector}")


def _read_handle() -> str | None:
    handle = os.environ.get(HANDLE_VARIABLE, "")

    return handle if _HANDLE_PATTERN.fullmatch(handle) else None


@contextmanager
def _hold_record(handle: str) -> Iterator[Path]:
    """One call at a time per terminal, so two calls never both open the same page or lose each other's records."""
    lock_path = _prepare_lock(handle)

    try:
        with hold_file_lock(lock_path, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS):
            yield STATE_DIRECTORY / f"{handle}{_STATE_SUFFIX}"
    except LockTimeoutError as error:
        raise RecordError(f"another call of this terminal still holds {lock_path}") from error


def _prepare_lock(handle: str) -> Path:
    lock_path = STATE_DIRECTORY / f"{handle}{_LOCK_SUFFIX}"

    try:
        STATE_DIRECTORY.mkdir(mode=_FOLDER_MODE, parents=True, exist_ok=True)
        os.chmod(STATE_DIRECTORY, _FOLDER_MODE)
        os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, _FILE_MODE))
        return lock_path
    except OSError as error:
        raise RecordError(f"could not prepare {STATE_DIRECTORY}: {error}") from error


def _load_owned(path: Path) -> list[OwnedPage]:
    """A missing record owns nothing; one that cannot be read stops the call, so it is never overwritten."""
    text = _read_record_text(path)

    return [] if text is None else _parse_record(path, text)


def _read_record_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding=_ENCODING)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RecordError(f"could not read {path}: {error}") from error


def _parse_record(path: Path, text: str) -> list[OwnedPage]:
    try:
        return [OwnedPage(**page) for page in json.loads(text)[_PAGES_KEY]]
    except (ValueError, TypeError, KeyError) as error:
        raise RecordError(
            f"{path} is not a record this script wrote ({error}); move it to the Trash to start a new record"
        ) from error


def _save_closing_record(path: Path, owned: list[OwnedPage]) -> None:
    try:
        _save_owned(path, owned)
    except OSError as error:
        raise RecordError(f"closed the tabs but could not write the record {path}: {error}") from error


def _save_owned(path: Path, owned: list[OwnedPage]) -> None:
    replace_file(path, json.dumps({_PAGES_KEY: [asdict(page) for page in owned]}, indent=2) + "\n")
    os.chmod(path, _FILE_MODE)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
