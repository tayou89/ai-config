#!/usr/bin/env python3
"""Find the decisions recorded in the notes folders and not yet reported, for the morning decision report.

Each morning a scheduled run on the main computer writes one note of the decisions every project recorded since the
last report and sends each project master its section (report-writing "Notes folders",
decision 2026-12-07); the run follows daily-decisions-brief.md beside this file. This tool decides which recorded items
are new, so the run neither repeats nor drops one; the run judges which of them are decisions and writes the note.

It reads five things in every project folder of the notes root: the decision rows of INDEX.md (through
handed_decisions, which owns that table's shape), the bullets and paragraphs of every "먼저 정한 것" section, whether a
heading, a bold label, a bullet, a quote, or a callout starts it (the record work-principles 2 asks each task to keep),
the summary of daily field reports (daily-reports/<date>/<field>.md), the user's recorded answers each computer copies
to .question-log/decisions-<computer>.jsonl, and any other line that names "먼저 정한 것", so a section in a shape this
tool does not know still reaches the run. Sections of plan versions marked SUPERSEDED are history and are left out.
The same "먼저 정한 것" records are read in two places outside the notes, for each repository the report folder's
repositories.json lists: the code plans in its claude-plans folder, which Git ignores and so only this computer holds,
and the bodies of its pull requests updated in the last 30 days, read with gh (work-principles 2 names the plan and
the pull request beside the report). A repository source counts its items dated before the day it is first read in
full as reported (the floor for a first record or baseline), so adding one never floods a report with its history;
the scheduled check writes that day into an existing record, so a decision written after one morning's check is not
taken for history the next morning, and a source never read in full lists nothing until it is.

The notes sync keeps each file's original modification time (unison "times = true"), so a decision written on another
computer can arrive after a later report; the tool therefore reads every file on each run, about 1,780 files on
2026-12-11, and filters by the items already reported rather than by time. Time is used once, for the first record:
baseline --floor writes it with every item dated before a chosen day counted as reported, so a schedule set up days
later still reports the decisions since that day, and a first pending --save without one counts items dated before
yesterday, so older records never flood a report (a 72-hour start listed 352 items on 2026-12-07, this one 271).
Later runs compare item ids and fingerprints only, and an item under a new id whose fingerprint was reported under
another, as after a file moved, counts as reported.

The record of reported items stays in this computer's Claude folder, since the notes sync spreads a deletion or an
emptied file to both computers; mark leaves a copy in the report folder for reading, only for the default record, so
a trial against a temporary one never writes into the synced notes. pending --save takes a lease for the run, so a
manual run and a scheduled one cannot report the same items twice, and mark releases it. A day's list runs past what
the run can read at once (128 items, about 130,000 characters, on 2026-12-11), so pending --save prints a summary,
show prints the saved list in numbered slices, and mark records it only when told every item was judged.

exists exits 10 when nothing is new and no file or decision row became unreadable since the last check, and 0
otherwise, a failure included; precheck, the scheduled run's precheck, does the same and on a day with nothing new
sends the no-decisions mail, so a day without any mail means a failed or skipped run, and exits 0 when that mail could
not go out, so the run opens and tells the settings master. The precheck command turns only 10 into a skip, so a
crash, which Python reports as 1, still lets the run go on and show it. mail sends the run's summary mail through
decision_mail, and mail-setup enrolls this computer's key with the web app once (decision 2026-12-11).
"""

from __future__ import annotations

import argparse
import datetime
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

from atomic_write import replace_file
from decision_mail import (
    Mail,
    MailKind,
    MailLimitError,
    MailNotSetUpError,
    MailSendError,
    MailSetupError,
    MailSummaryError,
    compose_failed,
    compose_nothing,
    compose_report,
    compose_test,
    enroll_secret,
    is_set_up,
    read_recent_mails,
    read_settings,
    read_summary,
    send_mail,
)
from handed_decisions import (
    DecisionRow,
    MarkdownHeading,
    list_code_line_numbers,
    list_decision_rows,
    list_markdown_headings,
)
from integration_lock import LockTimeoutError, hold_file_lock
from master_tabs import MASTERS_FILE_NAME, MasterListError, find_master_tabs, read_master_entries


class ItemKind(str, Enum):
    DECISION_ROW = "decision-row"
    DECIDED_FIRST = "decided-first"
    DAILY_REPORT = "daily-report"
    ANSWER = "answer"
    MENTION = "mention"


class ItemStatus(str, Enum):
    NEW = "new"
    CHANGED = "changed"


class ReportedRecordError(Exception):
    """The record of reported items is missing or cannot be read, so nothing may be reported or recorded against
    it."""


class RunLeaseError(Exception):
    """Another run holds an unexpired lease, so this one must not report the same items."""


class UnjudgedItemsError(Exception):
    """The run did not judge every item of its list, so recording it would count unseen items as reported."""


class _PullRequestReadError(Exception):
    """A repository's pull requests could not be listed whole, so none of them is read this time."""


NOTES_ROOT = Path.home() / "Documents" / "session-notes"
REPORT_FOLDER_NAME = "daily-decisions"
STATE_DIRECTORY = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")).expanduser() / "daily-decisions"
_RECORD_FILE_NAME = "reported.json"
_MIRROR_FILE_NAME = ".reported-mirror.json"
_LOCK_FILE_NAME = "records.lock"
_LEASE_FILE_NAME = "run-lease.json"
_LAST_CHECK_FILE_NAME = "last-check.json"
_RUNS_FOLDER_NAME = "runs"
_RUN_FILE_PATTERN = "*.json"
REPOSITORIES_FILE_NAME = "repositories.json"
_REPOSITORIES_KEY = "repositories"
_REPOSITORY_PROJECT_KEY = "project"
_REPOSITORY_PATH_KEY = "path"
_REPOSITORY_GITHUB_KEY = "github"
_GITHUB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+")
_PLANS_FOLDER_NAME = "claude-plans"
_PLANS_PREFIX = "plans "
_PULL_REQUESTS_PREFIX = "pull requests "
_PLANS_SOURCE = _PLANS_PREFIX + "{path}"
_PULL_REQUESTS_SOURCE = _PULL_REQUESTS_PREFIX + "{repository}"
_GH_PROGRAM = "gh"
_GH_FALLBACK_PATH = "/opt/homebrew/bin:/usr/local/bin"
_GH_TIMEOUT_SECONDS = 60
_GH_WORKERS = 8
_PULL_REQUEST_WINDOW = datetime.timedelta(days=30)
_PULL_REQUEST_LIMIT = 1000
_PULL_REQUEST_FIELDS = "number,title,body,url,updatedAt"
_NUMBER_KEY = "number"
_TITLE_KEY = "title"
_BODY_KEY = "body"
_URL_KEY = "url"
_UPDATED_AT_KEY = "updatedAt"
_PULL_REQUEST_TEXT_KEYS = (_TITLE_KEY, _BODY_KEY, _URL_KEY, _UPDATED_AT_KEY)
_NO_PULL_REQUEST_LIST = "gh printed no pull request list"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"
_FOLD_TAG_LINE = re.compile(r"^[ \t]*</?details(?:[ \t][^>]*)?>[ \t]*$", re.MULTILINE | re.IGNORECASE)
_SUMMARY_TAG = re.compile(r"</?summary(?:[ \t][^>]*)?>", re.IGNORECASE)
_CRLF = "\r\n"
_LF = "\n"
_PULL_REQUEST_BODIES_KEY = "pull_request_bodies"
_INDEX_FILE_NAME = "INDEX.md"
_ANSWER_FOLDER_NAME = ".question-log"
_ANSWER_FILE_PATTERN = "decisions-*.jsonl"
_MARKDOWN_PATTERN = "*.md"
_SKIPPED_FOLDER_NAMES = frozenset({"extracted", "backups", "versions"})
_HIDDEN_PREFIX = "."
_DAILY_REPORT_FOLDER_NAME = "daily-reports"
_DECIDED_FIRST_WORDS = "먼저 정한 것"
_SUMMARY_TITLE_STARTS = ("요약", "Summary")
_SUPERSEDED_MARK = "SUPERSEDED"
_DONE_SUFFIXES = ((".done.md", ".md"), (".md.done", ".md"))
_QUOTE_PREFIX = re.compile(r"^(?:[ \t]*>[ \t]?)+")
_CALLOUT_MARKER = re.compile(r"^\[![\w-]+\][-+]?[ \t]*")
_LABEL_DECORATION = re.compile(r"^[#*_ \t]+")
_LABEL_REST = re.compile(r"^[ \t]*(?:\([^)]*\))?[*_ \t]*(?P<colon>[:：])?(?P<rest>.*)$")
_LABEL_TRIM = "*_ \t"
_BULLET = re.compile(r"^(?:[-*+]|\d+[.)])[ \t]+(?P<text>.*)$")
_HEADING_START = "#"
_BOLD_START = re.compile(r"^\*\*(?P<text>[^*]+)\*\*")
_MASTER_DECISION_PREFIX = re.compile(r"^마스터 결정[ \t]*\([^)]*\)[ \t]*[:：][ \t]*")
_SPACES = re.compile(r"\s+")
_DATE_FOLDER = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ENCODING = "utf-8"
_ID_SEPARATOR = " | "
_CELL_SEPARATOR = " | "
_DETAIL_SEPARATOR = " · "
_LEAD_LENGTH = 60
_WORDS_LENGTH = 80
_SAME_WORDS_LENGTH = 20
_EXCERPT_LENGTH = 400
_FIRST_RUN_WINDOW = datetime.timedelta(hours=24)
_EXCERPT_LIFETIME = datetime.timedelta(days=30)
_CHECK_HISTORY_LENGTH = 30
_SHOW_COUNT = 20
_NO_SUMMARY_LEAD = "요약 없는 보고"
_ANSWERS_LABEL = "(answers)"
_LEASE_LIFETIME = datetime.timedelta(hours=3)
_RUN_FILE_LIFETIME = datetime.timedelta(days=30)
_RECORD_VERSION = 1
_LOCK_WAIT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.1
_TIME_KEY = "time"
_TARGET_KEY = "target"
_ANSWER_KEY = "answer"
_SOURCE_KEY = "source"
_SCOPE_KEY = "scope"
_RELATION_KEY = "relation"
_CONDITIONS_KEY = "conditions"
_READING_KEY = "reading"
_REPORTED_ON_KEY = "reported_on"
_CHECKS_KEY = "checks"
_UNREADABLE_KEY = "unreadable"
_VERSION_KEY = "version"
_FLOOR_KEY = "floor"
_SOURCES_KEY = "sources"
_ITEMS_KEY = "items"
_LISTED_ONLY_KEYS = frozenset({_ITEMS_KEY, _PULL_REQUEST_BODIES_KEY})
_ITEM_ID_KEY = "item_id"
_FINGERPRINT_KEY = "fingerprint"
_EXCERPT_KEY = "excerpt"
_RUN_KEY = "run"
_STARTED_KEY = "started"
_EXPIRES_KEY = "expires"
_RESULT_KEY = "result"
_RESULT_ITEMS = "items"
_RESULT_NOTHING = "nothing"
_EXIT_SUCCESS = 0
_EXIT_RECORD_FAILURE = 2
_EXIT_LEASE_HELD = 3
_EXIT_MAIL_NOT_SET_UP = 4
_EXIT_SUMMARY_REJECTED = 5
_SETUP_RETRY_HINT = (
    "If the request timed out or its answer could not be read, the web app may have stored the key: delete the script"
    " property secret_sha256 in the project's settings before running mail-setup again."
)
_EXIT_NOTHING = 10
_STATE_TEXT = "{word} {date}"
_BELOW_LOWEST_HEADING_LEVEL = 7
_INDEX_PATH_PARTS = 2
_DAILY_REPORT_PATH_PARTS = 4


@dataclass(frozen=True)
class Item:
    """One recorded item that may be a decision: where it is, what the report needs to judge it, and how it compares
    with what was reported."""

    item_id: str
    fingerprint: str
    status: ItemStatus
    kind: ItemKind
    project: str
    path: str
    line: int
    heading: str
    lead: str
    excerpt: str
    date: str
    owner: str = ""
    state: str = ""
    words: str = ""
    reading: str = ""
    previous_excerpt: str = ""
    same_as: tuple[str, ...] = ()
    source: str = ""
    title: str = ""


@dataclass(frozen=True)
class RepositoryReading:
    """What one listed repository gave: its plan files and its pull requests read, each None when not read in full."""

    project: str
    path: str
    plan_files: int | None
    pull_requests: int | None


@dataclass(frozen=True)
class Collection:
    """sources_read holds the repository sources read in full, the only ones whose history may be counted as
    reported on their first day."""

    items: tuple[Item, ...]
    files_read: int
    unreadable_files: tuple[str, ...]
    unreadable_rows: tuple[str, ...]
    answer_logs: tuple[tuple[str, str], ...]
    repositories: tuple[RepositoryReading, ...]
    sources_read: frozenset[str]
    pull_request_bodies: dict[str, dict[str, str]]


@dataclass(frozen=True)
class ReportedItem:
    """The excerpt only shows what a changed item said before, so it is dropped a month after the item was reported,
    keeping the record from growing by every excerpt ever reported."""

    fingerprint: str
    excerpt: str
    reported_on: str = ""


@dataclass(frozen=True)
class ReportedRecord:
    """sources holds the day each repository source was first read in full."""

    floor: datetime.date
    items: dict[str, ReportedItem]
    sources: dict[str, datetime.date] = field(default_factory=dict)


@dataclass(frozen=True)
class _Repository:
    project: str
    path: Path
    github: str | None


@dataclass(frozen=True)
class _SourceReading:
    """One repository source's items, how many files or pull requests gave them, whether it was read in full, and the
    pull requests' titles and bodies by web address, which a saved run keeps for the ones it lists."""

    source: str
    items: list[Item]
    count: int
    is_whole: bool
    bodies: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Note:
    """A Markdown file read once: its lines, the 1-based numbers of lines inside code, and its headings."""

    lines: list[str]
    code: frozenset[int]
    headings: tuple[MarkdownHeading, ...]
    heading_lines: frozenset[int]


@dataclass(frozen=True)
class _Section:
    heading: str
    covered: range
    blocks: list[tuple[int, str]]


@dataclass(frozen=True)
class _Label:
    rest: str
    is_bullet: bool
    is_quoted: bool


@dataclass(frozen=True)
class _FileReading:
    items: list[Item]
    unreadable_rows: list[str]


def main(arguments: list[str]) -> int:
    options = _make_parser().parse_args(arguments)
    run: Callable[[argparse.Namespace], int] = options.run

    return run(options)


def collect_items(notes_root: Path, today: datetime.date) -> Collection:
    """Every item the notes and the listed repositories hold now, before any filtering, with what could not be read."""
    items: list[Item] = []
    unreadable_files: list[str] = []
    unreadable_rows: list[str] = []
    answer_logs: list[tuple[str, str]] = []
    files_read = 0

    for path in _list_markdown_files(notes_root):
        dated_text = _read_dated_text(path, unreadable_files)

        if dated_text is not None:
            reading = _read_markdown(notes_root, path, dated_text, today)
            files_read += 1
            items.extend(reading.items)
            unreadable_rows.extend(reading.unreadable_rows)
    for path in sorted((notes_root / _ANSWER_FOLDER_NAME).glob(_ANSWER_FILE_PATTERN)):
        text = _read_text(path, unreadable_files)

        if text is not None:
            answers = _read_answers(notes_root, path, text, unreadable_files)
            files_read += 1
            items.extend(answers)
            answer_logs.append((str(path), max((item.date for item in answers), default="")))
    repositories, sources_read, bodies = _read_repositories(notes_root, today, items, unreadable_files)
    return Collection(
        _link_same_answers(items),
        files_read + sum(repository.plan_files or 0 for repository in repositories),
        tuple(unreadable_files),
        tuple(unreadable_rows),
        tuple(answer_logs),
        tuple(repositories),
        frozenset(sources_read),
        bodies,
    )


def select_pending(items: tuple[Item, ...], record: ReportedRecord) -> tuple[Item, ...]:
    """Items never reported, and reported items whose fingerprint changed since, with the excerpt last reported; an
    item under a new id whose fingerprint was reported under another, as after its file moved, counts as reported.
    Answers, which a file across computers groups, come after the notes, which come by project, file, and line, so
    the run reads each file's items together. An item of a repository source never read in full waits, so a first
    reading that fails in part lets none of that source's history through."""
    reported_fingerprints = {reported.fingerprint for reported in record.items.values() if reported.fingerprint}
    listed = [item for item in items if not item.source or item.source in record.sources]
    pending: list[Item] = []

    for item in listed:
        reported = record.items.get(item.item_id)

        if reported is None and item.fingerprint not in reported_fingerprints:
            pending.append(item)
        elif reported is not None and reported.fingerprint != item.fingerprint:
            pending.append(replace(item, status=ItemStatus.CHANGED, previous_excerpt=reported.excerpt))
    return tuple(sorted(pending, key=_make_reading_order))


def add_first_sources(
    record: ReportedRecord,
    collection: Collection,
    before: datetime.date,
    today: datetime.date,
) -> ReportedRecord:
    """A repository source read in full for the first time counts its items dated before `before` as reported, as
    the first record does for the notes, and keeps that day: today for a record that exists, the first record's floor
    for a new one, and the chosen floor for baseline. A source read only in part waits for a day it is read whole, so
    a failed first reading never lets its history through later."""
    new_sources = collection.sources_read - record.sources.keys()
    cutoff = before.isoformat()

    if new_sources:
        items = dict(record.items)

        for item in collection.items:
            if item.source in new_sources and item.date < cutoff:
                items.setdefault(item.item_id, ReportedItem(item.fingerprint, item.excerpt, today.isoformat()))
        return ReportedRecord(record.floor, items, {**record.sources, **dict.fromkeys(sorted(new_sources), before)})
    else:
        return record


def make_first_record(items: tuple[Item, ...], floor: datetime.date, today: datetime.date) -> ReportedRecord:
    """A first record: every note item dated before the floor counted as already reported; a repository source's
    items wait for add_first_sources, which counts them only once the source is read in full."""
    baseline = {
        item.item_id: ReportedItem(item.fingerprint, item.excerpt, today.isoformat())
        for item in items
        if not item.source and item.date < floor.isoformat()
    }

    return ReportedRecord(floor, baseline)


def _make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(required=True)
    pending = commands.add_parser("pending", help="print the items not yet reported as JSON")
    exists = commands.add_parser(
        "exists",
        help="exit 10 when nothing is to be reported, else 0, a failure included; keeps a repository's first full read",
    )
    precheck = commands.add_parser("precheck", help="exists, sending the no-decisions mail on a day with nothing new")
    mail = commands.add_parser("mail", help="send the morning mail: exit 4 when not set up, 5 for a rejected summary")
    mail_setup = commands.add_parser("mail-setup", help="enroll a new key with the web app whose address is on stdin")
    show = commands.add_parser("show", help="print a numbered slice of a run file's items as JSON")
    mark = commands.add_parser("mark", help="record the items of a run file as reported and end the run's lease")
    baseline = commands.add_parser("baseline", help="write the first record before the first run")
    masters = commands.add_parser("masters", help="print each master's Orca tab from the report folder's masters.json")

    for command in (pending, exists, precheck, mark, baseline, mail, mail_setup):
        command.add_argument("--notes", type=Path, default=NOTES_ROOT, help="the notes root folder")
        command.add_argument("--state-dir", type=Path, default=STATE_DIRECTORY, help="where the record is kept")
    masters.add_argument("--notes", type=Path, default=NOTES_ROOT, help="the notes root folder")
    pending.add_argument(
        "--save",
        type=Path,
        help="start a run: take its lease, write the list to this new file, and print only a summary",
    )
    show.add_argument("saved", type=Path, help="the run file pending --save wrote")
    show.add_argument("--start", type=int, default=1, help="the number of the first item to print, from 1")
    show.add_argument("--count", type=int, default=_SHOW_COUNT, help="how many items to print")
    show.add_argument(
        "--pull-request",
        help="print instead the title and whole body of this listed pull request, by its web address",
    )
    mark.add_argument("saved", type=Path, help="the run file pending --save wrote")
    mark.add_argument(
        "--judged",
        type=int,
        required=True,
        help="how many of the run file's items the run judged; nothing is recorded unless it is all of them",
    )
    mail.add_argument("kind", choices=[kind.value for kind in MailKind], help="which mail to send")
    mail.add_argument("--summary", type=Path, help="report only: the run's summary file in the state folder's runs")
    mail.add_argument("--saved", type=Path, help="report only: the run file pending --save wrote")
    baseline.add_argument(
        "--floor",
        type=datetime.date.fromisoformat,
        required=True,
        help="the first day (YYYY-MM-DD) whose items the first report lists; earlier ones count as reported",
    )
    pending.set_defaults(run=_run_pending)
    exists.set_defaults(run=_run_exists)
    precheck.set_defaults(run=_run_precheck)
    mail.set_defaults(run=_run_mail)
    mail_setup.set_defaults(run=_run_mail_setup)
    show.set_defaults(run=_run_show)
    mark.set_defaults(run=_run_mark)
    baseline.set_defaults(run=_run_baseline)
    masters.set_defaults(run=_run_masters)
    return parser


def _run_pending(options: argparse.Namespace) -> int:
    try:
        now = datetime.datetime.now().astimezone()
        state_directory: Path = options.state_dir
        saved: Path | None = options.save
        collection = collect_items(options.notes, now.date())
        record = (
            _read_record_or_first(state_directory, collection, now)
            if saved is None
            else _start_run(state_directory, saved.stem, collection, now)
        )
        listing = _make_listing(state_directory, collection, record, now)

        if saved is None:
            print(_dump_json(listing))
        else:
            _write_run_file(state_directory, saved, _dump_json(listing))
            print(_dump_json(_make_run_summary(saved, listing)))
        return _EXIT_SUCCESS
    except (ReportedRecordError, LockTimeoutError, OSError) as error:
        print(f"Nothing was listed: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE
    except RunLeaseError as error:
        print(str(error), file=sys.stderr)
        return _EXIT_LEASE_HELD


def _run_precheck(options: argparse.Namespace) -> int:
    exit_code = _run_exists(options)

    if exit_code == _EXIT_NOTHING:
        return _send_nothing_mail(options.state_dir)
    else:
        return exit_code


def _run_mail(options: argparse.Namespace) -> int:
    try:
        now = datetime.datetime.now().astimezone()
        mail = _compose_mail(options, now)

        is_sent = send_mail(options.state_dir, mail, now)

        print(f"Sent the {mail.kind.value} mail: {mail.subject}" if is_sent else "Today's mail went out already.")
        return _EXIT_SUCCESS
    except MailNotSetUpError as error:
        print(f"No mail was sent; the mail is not set up on this computer: {error}", file=sys.stderr)
        return _EXIT_MAIL_NOT_SET_UP
    except MailSummaryError as error:
        print(f"No mail was sent; the summary file does not match the run: {error}", file=sys.stderr)
        return _EXIT_SUMMARY_REJECTED
    except (MailLimitError, MailSendError, LockTimeoutError, OSError) as error:
        print(f"No mail was sent: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE


def _run_mail_setup(options: argparse.Namespace) -> int:
    """The address comes on standard input, so it stays out of the command line and the conversation."""
    try:
        enroll_secret(options.state_dir, sys.stdin.readline().strip())
        print("The key is set up: the web app took it, and this computer keeps it in its state folder.")
        return _EXIT_SUCCESS
    except (MailSetupError, LockTimeoutError) as error:
        print(f"Nothing was set up: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE
    except (MailSendError, OSError) as error:
        print(f"Nothing was set up: {type(error).__name__}: {error}", file=sys.stderr)
        print(_SETUP_RETRY_HINT, file=sys.stderr)
        return _EXIT_RECORD_FAILURE


def _run_exists(options: argparse.Namespace) -> int:
    """Any failure lets the run go on, so the run itself writes the failure where the user sees it; files or decision
    rows that became unreadable start it too, so a changed table shape shows on a day with nothing new."""
    unreadable: list[str] = []

    try:
        now = datetime.datetime.now().astimezone()
        collection = collect_items(options.notes, now.date())
        record = _read_record_for_check(options.state_dir, collection, now)
        unreadable = sorted(collection.unreadable_files + collection.unreadable_rows)
        has_new_unreadable = bool(unreadable) and unreadable != _read_last_unreadable(options.state_dir)
        has_items = bool(select_pending(collection.items, record)) or has_new_unreadable
        result = _RESULT_ITEMS if has_items else _RESULT_NOTHING
    except Exception as error:
        has_items = True
        result = f"failed: {type(error).__name__}: {error}"
    _add_check(options.state_dir, result, unreadable)
    return _EXIT_SUCCESS if has_items else _EXIT_NOTHING


def _run_show(options: argparse.Namespace) -> int:
    """A pull request's whole body comes from the saved run, so the run reads the text its items came from without
    another command or a later edit of the body."""
    try:
        listing = json.loads(options.saved.read_text(encoding=_ENCODING))
        pull_request: str | None = options.pull_request

        print(
            _dump_json(_make_page(listing, options) if pull_request is None else _make_body_page(listing, pull_request))
        )
        return _EXIT_SUCCESS
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Nothing was shown: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE


def _make_page(listing: dict[str, Any], options: argparse.Namespace) -> dict[str, Any]:
    items = listing[_ITEMS_KEY]
    start = max(options.start, 1)
    chosen = items[start - 1 : start - 1 + max(options.count, 0)]

    return {
        "total": len(items),
        "start": start,
        "end": start + len(chosen) - 1,
        _ITEMS_KEY: [{_NUMBER_KEY: start + offset, **item} for offset, item in enumerate(chosen)],
    }


def _make_body_page(listing: dict[str, Any], url: str) -> dict[str, Any]:
    body: dict[str, Any] = listing[_PULL_REQUEST_BODIES_KEY][url]

    return {_URL_KEY: url, **body}


def _run_masters(options: argparse.Namespace) -> int:
    """The tab each master's notice goes to, found by the tool rather than by the run, by the title its project's role
    list gives, so a title that changed is still found under the earlier titles that list keeps (decision 2026-12-23;
    2026-12-31)."""
    try:
        entries = read_master_entries(options.notes / REPORT_FOLDER_NAME / MASTERS_FILE_NAME)
    except MasterListError as error:
        print(f"No master was looked up: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE
    else:
        print(_dump_json([tab.to_json() for tab in find_master_tabs(entries)]))
        return _EXIT_SUCCESS


def _run_mark(options: argparse.Namespace) -> int:
    """Adds the run's items to the record under the lock, so a second run marking at the same time loses nothing, and
    only when the run judged all of them, so an item it never read is not counted as reported."""
    state_directory: Path = options.state_dir

    try:
        listing = json.loads(options.saved.read_text(encoding=_ENCODING))
        now = datetime.datetime.now().astimezone()

        _check_judged_count(listing, options.judged)
        with _hold_lock(state_directory):
            _add_reported_items(state_directory, listing, now.date())
            _release_lease(state_directory, options.saved.stem)
            _write_mirror(state_directory, options.notes)
        _remove_old_runs(state_directory, now)
        print(f"Recorded {len(listing[_ITEMS_KEY])} items as reported in {state_directory / _RECORD_FILE_NAME}")
        return _EXIT_SUCCESS
    except (
        ReportedRecordError,
        UnjudgedItemsError,
        LockTimeoutError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        print(f"Nothing was recorded: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE


def _run_baseline(options: argparse.Namespace) -> int:
    """The first record from a chosen day rather than the first run's time, made once before the schedule starts."""
    state_directory: Path = options.state_dir

    try:
        today = datetime.datetime.now().astimezone().date()
        collection = collect_items(options.notes, today)
        first = make_first_record(collection.items, options.floor, today)
        record = add_first_sources(first, collection, options.floor, today)
        remaining = len(select_pending(collection.items, record))

        with _hold_lock(state_directory):
            _check_no_record(state_directory)
            _write_record(state_directory / _RECORD_FILE_NAME, record)
        print(f"Recorded {len(record.items)} items dated before {options.floor} as reported; {remaining} remain.")
        _print_unread_sources(collection)
        return _EXIT_SUCCESS
    except (ReportedRecordError, LockTimeoutError, OSError) as error:
        print(f"Nothing was recorded: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_RECORD_FAILURE


def _print_unread_sources(collection: Collection) -> None:
    """A place baseline could not read starts later from the day it is first read in full, not from the floor, so the
    person running it sees which and can run baseline again once it reads."""
    for place in collection.unreadable_files:
        if place.startswith((_PLANS_PREFIX, _PULL_REQUESTS_PREFIX)):
            print(f"Not read, so counted from the day it is first read in full: {place}", file=sys.stderr)


def _send_nothing_mail(state_directory: Path) -> int:
    """Auxiliary to the precheck: not set up, or the day's mail already sent, keeps the skip; a mail that could not
    go out opens the run instead, since a skipped run would tell no one, and so does a crash here, which exits 1."""
    try:
        now = datetime.datetime.now().astimezone()

        if is_set_up(state_directory):
            send_mail(state_directory, compose_nothing(now.date()), now)
        return _EXIT_NOTHING
    except (MailNotSetUpError, MailLimitError, MailSendError, LockTimeoutError, OSError) as error:
        print(f"The no-decisions mail did not go out: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_SUCCESS


def _compose_mail(options: argparse.Namespace, now: datetime.datetime) -> Mail:
    kind = MailKind(options.kind)

    if kind == MailKind.REPORT:
        return _compose_report_mail(options)
    elif kind == MailKind.NOTHING:
        return compose_nothing(now.date())
    elif kind == MailKind.FAILED:
        return compose_failed(now.date())
    else:
        return compose_test(now.date())


def _compose_report_mail(options: argparse.Namespace) -> Mail:
    """Only a run file and a summary in this computer's runs folder, the default notes with the default state folder,
    and a note in the report folder, so another session cannot mail text or settings of its own through this command."""
    state_directory: Path = options.state_dir

    _check_default_notes(state_directory, options.notes)
    _check_run_folder_file(state_directory, options.saved)
    _check_run_folder_file(state_directory, options.summary)
    run_items = _read_run_items(options.saved)
    summary = read_summary(options.summary, run_items)
    report_folder = options.notes / REPORT_FOLDER_NAME

    _check_note_exists(report_folder, summary.note)
    return compose_report(summary, len(run_items), read_settings(report_folder))


def _read_run_items(saved: Path) -> list[dict[str, Any]]:
    try:
        items = json.loads(saved.read_text(encoding=_ENCODING))[_ITEMS_KEY]

        if isinstance(items, list):
            return items
        else:
            raise MailSummaryError(f"{saved} has no item list")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise MailSummaryError(f"{saved}: {type(error).__name__}: {error}") from error


def _start_run(state_directory: Path, run: str, collection: Collection, now: datetime.datetime) -> ReportedRecord:
    """Reads the record, or makes a first run's, before taking the lease, so a broken record never leaves one; a
    repository source read in full for the first time is written in with its history, under the same lock."""
    with _hold_lock(state_directory):
        record_path = state_directory / _RECORD_FILE_NAME
        is_first = not record_path.exists()
        record = (
            make_first_record(collection.items, _make_default_floor(now), now.date())
            if is_first
            else _parse_record(record_path)
        )
        started = add_first_sources(record, collection, record.floor if is_first else now.date(), now.date())

        _take_lease(state_directory, run, now)
        if is_first or started.sources != record.sources:
            _write_started_record(state_directory, run, started)
        return started


def _write_started_record(state_directory: Path, run: str, record: ReportedRecord) -> None:
    try:
        _write_record(state_directory / _RECORD_FILE_NAME, record)
    except BaseException:
        _release_lease(state_directory, run)
        raise


def _write_run_file(state_directory: Path, saved: Path, text: str) -> None:
    """A run whose list could not be saved cannot be marked, so it gives up its lease at once."""
    try:
        _write_new_file(saved, text)
    except BaseException:
        with _hold_lock(state_directory):
            _release_lease(state_directory, saved.stem)
        raise


def _read_record_or_first(state_directory: Path, collection: Collection, now: datetime.datetime) -> ReportedRecord:
    """The record as the next saved run would start it, written nowhere."""
    record_path = state_directory / _RECORD_FILE_NAME

    if record_path.exists():
        return add_first_sources(_parse_record(record_path), collection, now.date(), now.date())
    else:
        first = make_first_record(collection.items, _make_default_floor(now), now.date())

        return add_first_sources(first, collection, first.floor, now.date())


def _read_record_for_check(state_directory: Path, collection: Collection, now: datetime.datetime) -> ReportedRecord:
    """The scheduled check writes a repository source's first full reading into the record, so a decision written
    after one morning's check is never taken for history on a later morning (review, 2026-12-27); it never makes a
    record, which only pending --save or baseline makes."""
    record_path = state_directory / _RECORD_FILE_NAME

    if record_path.exists():
        with _hold_lock(state_directory):
            record = _parse_record(record_path)
            checked = add_first_sources(record, collection, now.date(), now.date())

            if checked.sources != record.sources:
                _write_record(record_path, checked)
            return checked
    else:
        return _read_record_or_first(state_directory, collection, now)


def _make_default_floor(now: datetime.datetime) -> datetime.date:
    return (now - _FIRST_RUN_WINDOW).date()


def _make_listing(
    state_directory: Path,
    collection: Collection,
    record: ReportedRecord,
    now: datetime.datetime,
) -> dict[str, Any]:
    checks = [
        {_TIME_KEY: check.get(_TIME_KEY), _RESULT_KEY: check.get(_RESULT_KEY)}
        for check in _read_checks(state_directory)
    ]
    pending = select_pending(collection.items, record)

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        _FLOOR_KEY: record.floor.isoformat(),
        "files_read": collection.files_read,
        "unreadable_files": list(collection.unreadable_files),
        "unreadable_rows": list(collection.unreadable_rows),
        "answer_logs": [{"path": path, "last_date": last} for path, last in collection.answer_logs],
        _REPOSITORIES_KEY: [asdict(repository) for repository in collection.repositories],
        "recent_checks": checks,
        "recent_mails": read_recent_mails(state_directory),
        _PULL_REQUEST_BODIES_KEY: {
            item.path: collection.pull_request_bodies[item.path]
            for item in pending
            if item.path in collection.pull_request_bodies
        },
        _ITEMS_KEY: [asdict(item) for item in pending],
    }


def _make_run_summary(saved: Path, listing: dict[str, Any]) -> dict[str, Any]:
    """What the run needs before reading its items with show: everything but the items and pull request bodies, and
    the items' counts."""
    counts: dict[str, dict[str, int]] = {}

    for item in listing[_ITEMS_KEY]:
        kinds = counts.setdefault(item["project"] or _ANSWERS_LABEL, {})

        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    return {
        **{key: value for key, value in listing.items() if key not in _LISTED_ONLY_KEYS},
        "run_file": str(saved),
        "item_count": len(listing[_ITEMS_KEY]),
        "item_counts": counts,
    }


def _make_reading_order(item: Item) -> tuple[bool, str, str, int]:
    return (item.kind == ItemKind.ANSWER, item.project, item.path, item.line)


def _dump_json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _hold_lock(state_directory: Path) -> AbstractContextManager[None]:
    state_directory.mkdir(parents=True, exist_ok=True)
    return hold_file_lock(state_directory / _LOCK_FILE_NAME, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS)


def _take_lease(state_directory: Path, run: str, now: datetime.datetime) -> None:
    lease_path = state_directory / _LEASE_FILE_NAME
    lease = _read_json(lease_path) if lease_path.exists() else None

    if lease is not None and lease.get(_RUN_KEY) != run and _is_lease_alive(lease, now):
        raise RunLeaseError(f"Run {lease.get(_RUN_KEY)} started {lease.get(_STARTED_KEY)} still holds the lease.")
    else:
        lease = {_RUN_KEY: run, _STARTED_KEY: now.isoformat(), _EXPIRES_KEY: (now + _LEASE_LIFETIME).isoformat()}

        replace_file(lease_path, json.dumps(lease))


def _release_lease(state_directory: Path, run: str) -> None:
    lease_path = state_directory / _LEASE_FILE_NAME

    if lease_path.exists() and (_read_json(lease_path) or {}).get(_RUN_KEY) == run:
        lease_path.unlink()


def _add_reported_items(state_directory: Path, listing: dict[str, Any], today: datetime.date) -> None:
    """pending --save always writes the record first, so a missing one was lost and is not silently restarted
    without its first-run baseline."""
    record_path = state_directory / _RECORD_FILE_NAME

    if record_path.exists():
        record = _parse_record(record_path)
        oldest_kept = (today - _EXCERPT_LIFETIME).isoformat()
        items = {item_id: _drop_old_excerpt(reported, oldest_kept) for item_id, reported in record.items.items()}

        for entry in listing[_ITEMS_KEY]:
            items[str(entry[_ITEM_ID_KEY])] = ReportedItem(
                str(entry[_FINGERPRINT_KEY]),
                str(entry[_EXCERPT_KEY]),
                today.isoformat(),
            )
        _write_record(record_path, ReportedRecord(record.floor, items, record.sources))
    else:
        raise ReportedRecordError(f"{record_path} is missing; pending --save makes it before any run can be marked")


def _drop_old_excerpt(reported: ReportedItem, oldest_kept: str) -> ReportedItem:
    if reported.excerpt and reported.reported_on and reported.reported_on < oldest_kept:
        return replace(reported, excerpt="")
    else:
        return reported


def _write_mirror(state_directory: Path, notes_root: Path) -> None:
    """Auxiliary to mark: a reading copy of the default record only, so a trial against a temporary record never
    writes into the synced notes; its failure is reported and never undoes the mark."""
    try:
        report_folder = notes_root / REPORT_FOLDER_NAME

        if report_folder.is_dir() and _is_default_state(state_directory):
            text = (state_directory / _RECORD_FILE_NAME).read_text(encoding=_ENCODING)

            replace_file(report_folder / _MIRROR_FILE_NAME, text)
    except (OSError, ValueError) as error:
        print(f"The reading copy in the report folder was not updated: {error}", file=sys.stderr)


def _remove_old_runs(state_directory: Path, now: datetime.datetime) -> None:
    """Auxiliary cleanup after the record is written, so its failure is reported and never undoes the mark."""
    try:
        deadline = (now - _RUN_FILE_LIFETIME).timestamp()

        for path in (state_directory / _RUNS_FOLDER_NAME).glob(_RUN_FILE_PATTERN):
            if path.stat().st_mtime < deadline:
                path.unlink()
    except OSError as error:
        print(f"Old run files were not all removed: {error}", file=sys.stderr)


def _parse_record(record_path: Path) -> ReportedRecord:
    try:
        data = json.loads(record_path.read_text(encoding=_ENCODING))
        items = data[_ITEMS_KEY]
        sources = data.get(_SOURCES_KEY, {})

        if data.get(_VERSION_KEY) == _RECORD_VERSION and isinstance(items, dict) and isinstance(sources, dict):
            return ReportedRecord(
                datetime.date.fromisoformat(data[_FLOOR_KEY]),
                {
                    str(key): ReportedItem(
                        str(value[_FINGERPRINT_KEY]),
                        str(value[_EXCERPT_KEY]),
                        str(value.get(_REPORTED_ON_KEY, "")),
                    )
                    for key, value in items.items()
                },
                {str(key): datetime.date.fromisoformat(value) for key, value in sources.items()},
            )
        else:
            raise ReportedRecordError(f"{record_path} is not version {_RECORD_VERSION} with item and source maps")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ReportedRecordError(f"{record_path}: {type(error).__name__}: {error}") from error


def _write_record(record_path: Path, record: ReportedRecord) -> None:
    data = {
        _VERSION_KEY: _RECORD_VERSION,
        _FLOOR_KEY: record.floor.isoformat(),
        _ITEMS_KEY: {item_id: asdict(value) for item_id, value in record.items.items()},
        _SOURCES_KEY: {source: day.isoformat() for source, day in record.sources.items()},
    }

    replace_file(record_path, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))


def _add_check(state_directory: Path, result: str, unreadable: list[str]) -> None:
    """Auxiliary to the precheck, whose exit code alone decides the run, so its own failure is ignored. The last
    checks stay, so the report can tell a day with nothing new from a day the check never ran."""
    try:
        check = {
            _TIME_KEY: datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            _RESULT_KEY: result,
            _UNREADABLE_KEY: unreadable,
        }
        checks = [*_read_checks(state_directory), check][-_CHECK_HISTORY_LENGTH:]

        replace_file(state_directory / _LAST_CHECK_FILE_NAME, json.dumps({_CHECKS_KEY: checks}, ensure_ascii=False))
    except OSError:
        pass


def _read_checks(state_directory: Path) -> list[dict[str, Any]]:
    path = state_directory / _LAST_CHECK_FILE_NAME
    data = _read_json(path) if path.exists() else None
    checks = data.get(_CHECKS_KEY) if data is not None else None

    return [check for check in checks if isinstance(check, dict)] if isinstance(checks, list) else []


def _read_last_unreadable(state_directory: Path) -> list[str]:
    checks = _read_checks(state_directory)
    unreadable = checks[-1].get(_UNREADABLE_KEY) if checks else None

    return [str(entry) for entry in unreadable] if isinstance(unreadable, list) else []


def _check_judged_count(listing: dict[str, Any], judged: int) -> None:
    total = len(listing[_ITEMS_KEY])

    if judged != total:
        raise UnjudgedItemsError(f"The run judged {judged} of {total} items; read the rest with show, then mark.")


def _check_default_notes(state_directory: Path, notes_root: Path) -> None:
    """The real key mails only the real notes, so other notes cannot bring settings that show more titles."""
    if _is_default_state(state_directory) and notes_root.expanduser().resolve() != NOTES_ROOT.resolve():
        raise MailSummaryError(f"the default state folder mails only notes from {NOTES_ROOT}")


def _check_run_folder_file(state_directory: Path, path: Path | None) -> None:
    runs = (state_directory / _RUNS_FOLDER_NAME).resolve()

    if path is None or path.resolve().parent != runs:
        raise MailSummaryError(f"a report mail needs --summary and --saved files in {runs}")


def _check_note_exists(report_folder: Path, note: str) -> None:
    if not (report_folder / note).is_file():
        raise MailSummaryError(f"{report_folder / note} does not exist; the summary names the note this run wrote")


def _check_no_record(state_directory: Path) -> None:
    record_path = state_directory / _RECORD_FILE_NAME

    if record_path.exists():
        raise ReportedRecordError(f"{record_path} exists already; a baseline is only for the first record")


def _is_default_state(state_directory: Path) -> bool:
    return state_directory.expanduser().resolve() == STATE_DIRECTORY.resolve()


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding=_ENCODING))

        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_new_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding=_ENCODING) as handle:
        handle.write(text)


def _list_markdown_files(notes_root: Path) -> Iterator[Path]:
    """Markdown files of the project folders, leaving out the report folder, hidden folders, and unpacked, backup, or
    version copies, whose decisions are already in their originals."""
    projects = sorted(entry for entry in notes_root.iterdir() if _is_project_folder(entry))

    for project in projects:
        for path in sorted(project.rglob(_MARKDOWN_PATTERN)):
            if _is_read_path(path.relative_to(notes_root)) and path.is_file():
                yield path


def _read_text(path: Path, unreadable: list[str]) -> str | None:
    try:
        return path.read_text(encoding=_ENCODING)
    except (OSError, UnicodeDecodeError) as error:
        unreadable.append(f"{path}: {type(error).__name__}")
        return None


def _read_markdown(notes_root: Path, path: Path, dated_text: tuple[str, str], today: datetime.date) -> _FileReading:
    text, date = dated_text
    relative = path.relative_to(notes_root)
    project = relative.parts[0]
    note = _read_note(text)
    reading = _FileReading(_read_decided_first(str(relative), project, note, date), [])

    if path.name == _INDEX_FILE_NAME and len(relative.parts) == _INDEX_PATH_PARTS:
        _read_decision_rows(relative, project, text, today, reading)
    if _is_daily_report(relative):
        _read_daily_report(relative, project, note, reading)
    return reading


def _read_decided_first(path: str, project: str, note: _Note, date: str) -> list[Item]:
    """The "먼저 정한 것" records of one text, a notes file, a code plan, or a pull request body, with the lines that
    name the words outside them."""
    sections = _list_decided_first_sections(note)

    return [
        *_make_block_items(ItemKind.DECIDED_FIRST, path, project, sections, date),
        *_read_mentions(path, project, note, sections, date),
    ]


def _read_note(text: str) -> _Note:
    headings = list_markdown_headings(text)

    return _Note(
        text.splitlines(),
        list_code_line_numbers(text),
        headings,
        frozenset(heading.line_number for heading in headings),
    )


def _read_dated_text(path: Path, unreadable: list[str]) -> tuple[str, str] | None:
    """The text with the day it last changed, read in one guard, since the notes sync can remove a file between the
    listing and the read, and one vanished file must not stop the whole listing."""
    try:
        date = datetime.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()

        return path.read_text(encoding=_ENCODING), date
    except (OSError, UnicodeDecodeError) as error:
        unreadable.append(f"{path}: {type(error).__name__}")
        return None


def _read_decision_rows(
    relative: Path,
    project: str,
    text: str,
    today: datetime.date,
    reading: _FileReading,
) -> None:
    """Rows sharing a decided date and the start of the user's words, as when one answer settles several items, are
    told apart by their order; a row keeps its id while its state, owner, or later words change, and while a master's
    decision loses its "마스터 결정(사용자 확인 전, …):" mark once the user confirms it."""
    rows = list_decision_rows(text, today)
    seen: dict[str, int] = {}

    reading.unreadable_rows.extend(f"{relative}:{line}: {content}" for line, content in rows.unreadable_lines)
    for row in rows.rows:
        words = _MASTER_DECISION_PREFIX.sub("", _normalize(row.words))
        base = _join_parts(
            ItemKind.DECISION_ROW.value, _make_path_key(str(relative)), _normalize(row.decided), words[:_WORDS_LENGTH]
        )
        occurrence = seen.get(base, 0)

        seen[base] = occurrence + 1
        reading.items.append(_make_decision_row_item(relative, project, row, _join_parts(base, str(occurrence))))


def _make_decision_row_item(relative: Path, project: str, row: DecisionRow, item_id: str) -> Item:
    state = _STATE_TEXT.format(word=row.state_word, date=row.state_on.isoformat())
    words = _normalize(row.words)

    return Item(
        item_id=item_id,
        fingerprint=_join_parts(words, state, _normalize(row.owner)),
        status=ItemStatus.NEW,
        kind=ItemKind.DECISION_ROW,
        project=project,
        path=str(relative),
        line=row.line_number,
        heading="",
        lead=words[:_WORDS_LENGTH],
        excerpt=_shorten(_CELL_SEPARATOR.join(row.cells.values()), _EXCERPT_LENGTH),
        date=row.state_on.isoformat(),
        owner=row.owner,
        state=state,
        words=words,
    )


def _read_daily_report(relative: Path, project: str, note: _Note, reading: _FileReading) -> None:
    """A report without a summary heading is one item for the run to read whole, so its decisions are not lost, and
    like any item it is listed again only when its text changes."""
    sections = _list_heading_sections(note, _is_summary_title)
    date = relative.parts[-2]

    if sections:
        reading.items.extend(_make_block_items(ItemKind.DAILY_REPORT, str(relative), project, sections, date))
    else:
        text = _normalize(" ".join(note.lines))

        reading.items.append(
            Item(
                item_id=_join_parts(ItemKind.DAILY_REPORT.value, _make_path_key(str(relative)), _NO_SUMMARY_LEAD),
                fingerprint=text,
                status=ItemStatus.NEW,
                kind=ItemKind.DAILY_REPORT,
                project=project,
                path=str(relative),
                line=1,
                heading="",
                lead=_NO_SUMMARY_LEAD,
                excerpt=_shorten(text, _EXCERPT_LENGTH),
                date=date,
            )
        )


def _make_block_items(
    kind: ItemKind,
    path: str,
    project: str,
    sections: list[_Section],
    date: str,
) -> list[Item]:
    items: dict[str, Item] = {}

    for section in sections:
        for line, block in section.blocks:
            _add_block_item(items, _make_block_item(kind, path, project, section.heading, line, block, date))
    return list(items.values())


def _add_block_item(items: dict[str, Item], item: Item) -> None:
    """A block repeating an earlier one of the file, such as the same decision in another section, is the same item;
    another block with the same lead, such as a second table under the same header, gets the next number."""
    item_id = item.item_id
    occurrence = 1

    while item_id in items and items[item_id].fingerprint != item.fingerprint:
        occurrence += 1
        item_id = _join_parts(item.item_id, str(occurrence))
    items.setdefault(item_id, replace(item, item_id=item_id))


def _list_decided_first_sections(note: _Note) -> list[_Section]:
    """Sections under a heading that names the words, and blocks a label line starts: a bold label, a bullet label,
    a quote, or a callout title. Plan versions marked SUPERSEDED are left out."""
    headed = [
        section
        for section in _list_heading_sections(note, _is_decided_first_title)
        if not _is_superseded(note, section.covered.start - 1)
    ]
    labelled = []

    for number, line in enumerate(note.lines, start=1):
        label = _read_label(line) if number not in note.code and number not in note.heading_lines else None

        if label is not None and not _is_superseded(note, number):
            labelled.append(_read_label_section(note, number, label))
    return headed + labelled


def _is_decided_first_title(title: str) -> bool:
    return _DECIDED_FIRST_WORDS in title


def _is_summary_title(title: str) -> bool:
    return title.startswith(_SUMMARY_TITLE_STARTS)


def _is_superseded(note: _Note, line: int) -> bool:
    """Whether the line sits under a heading marked SUPERSEDED, at any enclosing level, or in a quote or callout whose
    first line is marked so, as a plan's folded history of earlier versions is."""
    return _is_under_superseded_heading(note.headings, line) or _is_in_superseded_quote(note.lines, line)


def _is_under_superseded_heading(headings: tuple[MarkdownHeading, ...], line: int) -> bool:
    level = _BELOW_LOWEST_HEADING_LEVEL

    for heading in reversed([heading for heading in headings if heading.line_number <= line]):
        if heading.level < level:
            level = heading.level
            if _SUPERSEDED_MARK in heading.title:
                return True
    return False


def _is_in_superseded_quote(lines: list[str], number: int) -> bool:
    first = number

    while first > 1 and _QUOTE_PREFIX.match(lines[first - 2]):
        first -= 1
    return bool(_QUOTE_PREFIX.match(lines[number - 1])) and _SUPERSEDED_MARK in lines[first - 1]


def _read_label(line: str) -> _Label | None:
    """A "먼저 정한 것" label that starts a line, or its first bullet, and ends at a colon or the line's end; a
    sentence that only mentions the words is no label."""
    inner = _CALLOUT_MARKER.sub("", _QUOTE_PREFIX.sub("", line))
    bullet = _BULLET.match(inner)
    bare = _LABEL_DECORATION.sub("", bullet.group("text") if bullet is not None else inner)
    match = _LABEL_REST.match(bare[len(_DECIDED_FIRST_WORDS) :]) if bare.startswith(_DECIDED_FIRST_WORDS) else None

    if match is not None and (match.group("colon") or not match.group("rest").strip(_LABEL_TRIM)):
        return _Label(
            _normalize(match.group("rest").strip(_LABEL_TRIM)),
            bullet is not None,
            _QUOTE_PREFIX.match(line) is not None,
        )
    else:
        return None


def _read_label_section(note: _Note, start: int, label: _Label) -> _Section:
    """A label's text, then the bullets or paragraphs after it: a bullet label takes its indented lines, and other
    labels run to a heading, the end of their quote, or the first line after a blank line that is not a bullet."""
    body: list[tuple[int, str]] = []
    opening = (start, label.rest) if label.rest else None

    for number in range(start + 1, len(note.lines) + 1):
        line = note.lines[number - 1]
        inner = _QUOTE_PREFIX.sub("", line)

        if _is_label_end(note, number, label, inner, body, opening is not None):
            break
        else:
            body.append((number, inner))
    blocks = _list_blocks(_remove_indent(body) if label.is_bullet else body, opening)

    return _Section(_DECIDED_FIRST_WORDS, range(start, start + len(body) + 1), blocks)


def _is_label_end(
    note: _Note,
    number: int,
    label: _Label,
    inner: str,
    body: list[tuple[int, str]],
    has_label_text: bool,
) -> bool:
    line = note.lines[number - 1]
    is_quoted = _QUOTE_PREFIX.match(line) is not None

    return (
        number in note.code
        or number in note.heading_lines
        or inner.lstrip().startswith(_HEADING_START)
        or (is_quoted != label.is_quoted and bool(line.strip()))
        or (label.is_quoted and not line.strip())
        or (label.is_bullet and not inner[:1].isspace())
        or _is_paragraph_after_blank(inner, body, has_label_text)
    )


def _is_paragraph_after_blank(inner: str, body: list[tuple[int, str]], has_label_text: bool) -> bool:
    has_text = has_label_text or any(text.strip() for _, text in body)

    return (
        bool(inner.strip())
        and has_text
        and bool(body)
        and not body[-1][1].strip()
        and _BULLET.match(inner) is None
        and not inner[:1].isspace()
    )


def _remove_indent(body: list[tuple[int, str]]) -> list[tuple[int, str]]:
    indents = [len(text) - len(text.lstrip()) for _, text in body if text.strip()]
    indent = min(indents, default=0)

    return [(number, text[indent:]) for number, text in body]


def _list_heading_sections(note: _Note, is_wanted: Callable[[str], bool]) -> list[_Section]:
    """Each wanted heading's section, to the next heading of the same or a higher level, outside code."""
    sections = []

    for position, heading in enumerate(note.headings):
        if is_wanted(heading.title):
            later = (other.line_number for other in note.headings[position + 1 :] if other.level <= heading.level)
            end = next(later, len(note.lines) + 1)
            body = [
                (number, _QUOTE_PREFIX.sub("", note.lines[number - 1]))
                for number in range(heading.line_number + 1, end)
                if number not in note.code and number not in note.heading_lines
            ]

            sections.append(_Section(heading.title, range(heading.line_number, end), _list_blocks(body, None)))
    return sections


def _list_blocks(body: list[tuple[int, str]], opening: tuple[int, str] | None) -> list[tuple[int, str]]:
    """Top-level bullets, numbered items, and paragraphs, each with its continuation lines joined; indented lines
    belong to the block above them even after a blank line."""
    blocks: list[tuple[int, list[str]]] = [(opening[0], [opening[1]])] if opening is not None else []
    is_open = opening is not None

    for number, text in body:
        bullet = _BULLET.match(text)

        if bullet is not None:
            blocks.append((number, [bullet.group("text")]))
            is_open = True
        elif not text.strip():
            is_open = False
        elif blocks and (is_open or text[:1].isspace()):
            blocks[-1][1].append(text.strip())
        else:
            blocks.append((number, [text.strip()]))
            is_open = True
    return [(number, _normalize(" ".join(parts))) for number, parts in blocks if _normalize(" ".join(parts))]


def _read_mentions(path: str, project: str, note: _Note, sections: list[_Section], date: str) -> list[Item]:
    """Lines naming the words outside every section read, so a record in a shape this tool misses still reaches the
    run, which leaves plain mentions out."""
    covered = {number for section in sections for number in section.covered}
    items: dict[str, Item] = {}

    for number, line in enumerate(note.lines, start=1):
        if _is_mention(note, covered, number, line):
            _add_block_item(items, _make_block_item(ItemKind.MENTION, path, project, "", number, line, date))
    return list(items.values())


def _is_mention(note: _Note, covered: set[int], number: int, line: str) -> bool:
    return (
        _DECIDED_FIRST_WORDS in line
        and number not in covered
        and number not in note.code
        and not _is_superseded(note, number)
    )


def _make_block_item(
    kind: ItemKind,
    path: str,
    project: str,
    heading: str,
    line: int,
    block: str,
    date: str,
) -> Item:
    """The id is the kind of section and the bold text that starts the block, or its start when there is none, so a
    renamed heading or a reworded rest of the bullet is the same item, reported again as changed."""
    bold = _BOLD_START.match(block)
    lead = _normalize(bold.group("text")) if bold is not None else _shorten(block, _LEAD_LENGTH)

    return Item(
        item_id=_join_parts(kind.value, _make_path_key(path), lead),
        fingerprint=_normalize(block),
        status=ItemStatus.NEW,
        kind=kind,
        project=project,
        path=path,
        line=line,
        heading=heading,
        lead=lead,
        excerpt=_shorten(block, _EXCERPT_LENGTH),
        date=date,
    )


def _read_repositories(
    notes_root: Path,
    today: datetime.date,
    items: list[Item],
    unreadable: list[str],
) -> tuple[list[RepositoryReading], set[str], dict[str, dict[str, str]]]:
    """Each listed repository's code plans and recent pull request bodies, adding their items; what could not be read
    goes to unreadable in words that stay the same from day to day, so a lasting failure starts one run, not one every
    morning, and its source is left out of the sources read in full. The pull requests are listed side by side, so
    the slowest repository, not their sum, bounds the scheduled check's time."""
    repositories = _read_repository_list(notes_root, unreadable)
    listed = [repository for repository in repositories if repository.github is not None]

    with ThreadPoolExecutor(max_workers=max(1, min(len(listed), _GH_WORKERS))) as pool:
        listings = dict(zip(listed, pool.map(functools.partial(_list_pull_requests, today=today), listed)))
    readings: list[RepositoryReading] = []
    sources_read: set[str] = set()
    bodies: dict[str, dict[str, str]] = {}

    for repository in repositories:
        plans = _read_plans(repository, unreadable)
        pull_requests = _read_pull_requests(repository, listings.get(repository), unreadable)

        items.extend([*plans.items, *pull_requests.items])
        sources_read.update(reading.source for reading in (plans, pull_requests) if reading.is_whole)
        bodies.update(pull_requests.bodies)
        readings.append(
            RepositoryReading(
                repository.project,
                str(repository.path),
                plans.count if plans.is_whole else None,
                pull_requests.count if pull_requests.is_whole else None,
            )
        )
    return readings, sources_read, bodies


def _read_repository_list(notes_root: Path, unreadable: list[str]) -> list[_Repository]:
    """No list means no repository is read, as on a computer that keeps none; a list in a wrong shape is unreadable,
    so the run shows it rather than reading none in silence."""
    path = notes_root / REPORT_FOLDER_NAME / REPOSITORIES_FILE_NAME

    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding=_ENCODING))[_REPOSITORIES_KEY]
            repositories = [_parse_repository(entry) for entry in entries]

            _check_unique_repositories(repositories)
            return repositories
        except (OSError, ValueError, KeyError, TypeError) as error:
            unreadable.append(f"{path}: {type(error).__name__}")
            return []
    else:
        return []


def _check_unique_repositories(repositories: list[_Repository]) -> None:
    """A repository listed twice would list each of its items twice."""
    paths = [repository.path for repository in repositories]
    names = [repository.github for repository in repositories if repository.github is not None]

    if len(set(paths)) != len(paths) or len(set(names)) != len(names):
        raise ValueError("a repository is listed twice")


def _parse_repository(entry: dict[str, Any]) -> _Repository:
    """The path is resolved once, so a ~, a trailing slash, or a link never changes the items' paths and sources."""
    project = entry[_REPOSITORY_PROJECT_KEY]
    path = entry[_REPOSITORY_PATH_KEY]
    github = entry.get(_REPOSITORY_GITHUB_KEY)

    if (
        isinstance(project, str)
        and project
        and isinstance(path, str)
        and path
        and (github is None or (isinstance(github, str) and _GITHUB_NAME.fullmatch(github) is not None))
    ):
        return _Repository(project, Path(path).expanduser().resolve(), github.lower() if github else None)
    else:
        raise ValueError(f"{entry!r} needs a project, a path, and an optional GitHub owner/name")


def _read_plans(repository: _Repository, unreadable: list[str]) -> _SourceReading:
    """Every plan file in the repository's claude-plans folder, outside hidden, unpacked, backup, and version folders
    as in the notes. A repository folder that is missing or cannot be listed, or a plans folder or file that cannot be
    read, leaves the source not read in full, so its plans are not taken for history once they can be read; a
    repository without the plans folder has none and is read in full."""
    source = _PLANS_SOURCE.format(path=repository.path)

    try:
        readings = [(path, _read_dated_text(path, unreadable)) for path in _list_plan_files(repository.path)]
        items = [
            replace(item, source=source)
            for path, dated_text in readings
            if dated_text is not None
            for item in _read_decided_first(str(path), repository.project, _read_note(dated_text[0]), dated_text[1])
        ]
        count = sum(1 for _, dated_text in readings if dated_text is not None)

        return _SourceReading(source, items, count, count == len(readings))
    except OSError as error:
        unreadable.append(f"{source}: {type(error).__name__}")
        return _SourceReading(source, [], 0, False)


def _list_plan_files(repository_path: Path) -> list[Path]:
    """os.listdir and os.walk raise on a folder they cannot list, which Path.rglob passes over in silence."""
    folder = repository_path / _PLANS_FOLDER_NAME

    return _walk_markdown_files(folder) if _PLANS_FOLDER_NAME in os.listdir(repository_path) else []


def _walk_markdown_files(folder: Path) -> list[Path]:
    paths: list[Path] = []

    for directory, folders, files in os.walk(folder, onerror=_raise_walk_error):
        folders[:] = sorted(name for name in folders if _is_read_folder(name))
        paths.extend(Path(directory) / name for name in files if Path(name).match(_MARKDOWN_PATTERN))
    return sorted(paths)


def _raise_walk_error(error: OSError) -> None:
    raise error


def _read_pull_requests(
    repository: _Repository,
    listing: list[dict[str, Any]] | str | None,
    unreadable: list[str],
) -> _SourceReading:
    """A listing is the pull requests, the words saying why they could not be listed, or None for a repository with
    no GitHub name."""
    source = _PULL_REQUESTS_SOURCE.format(repository=repository.github)

    if isinstance(listing, list):
        items = [item for record in listing for item in _read_pull_request(repository.project, record, source)]
        bodies = {
            str(record[_URL_KEY]): {_TITLE_KEY: str(record[_TITLE_KEY]), _BODY_KEY: str(record[_BODY_KEY])}
            for record in listing
        }

        return _SourceReading(source, items, len(listing), True, bodies)
    elif isinstance(listing, str):
        unreadable.append(f"{source}: {listing}")
        return _SourceReading(source, [], 0, False)
    else:
        return _SourceReading("", [], 0, False)


def _list_pull_requests(repository: _Repository, today: datetime.date) -> list[dict[str, Any]] | str:
    """The pull requests updated in the last 30 days, long enough for missed mornings, since items already reported
    are filtered by the record, or fixed words saying why they could not be listed."""
    since = (today - _PULL_REQUEST_WINDOW).isoformat()

    try:
        command = [
            _find_gh_program(),
            "pr",
            "list",
            "--repo",
            str(repository.github),
            "--state",
            "all",
            "--search",
            f"updated:>={since}",
            "--limit",
            str(_PULL_REQUEST_LIMIT),
            "--json",
            _PULL_REQUEST_FIELDS,
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding=_ENCODING,
            timeout=_GH_TIMEOUT_SECONDS,
            check=False,
        )

        return _parse_pull_requests(result.stdout) if result.returncode == 0 else f"gh exited {result.returncode}"
    except subprocess.TimeoutExpired:
        return "gh timed out"
    except _PullRequestReadError as error:
        return str(error)
    except ValueError:
        return _NO_PULL_REQUEST_LIST
    except OSError as error:
        return type(error).__name__


def _find_gh_program() -> str:
    """gh from the search path, or from Homebrew's folders when the precheck runs with a short one."""
    program = shutil.which(_GH_PROGRAM) or shutil.which(_GH_PROGRAM, path=_GH_FALLBACK_PATH)

    if program is not None:
        return program
    else:
        raise _PullRequestReadError("gh not found")


def _parse_pull_requests(output: str) -> list[dict[str, Any]]:
    """A list cut at the limit may leave pull requests out, so it counts as not read in full."""
    records = json.loads(output)

    if isinstance(records, list) and all(_is_pull_request_record(record) for record in records):
        _check_listing_whole(records)
        return records
    else:
        raise _PullRequestReadError(_NO_PULL_REQUEST_LIST)


def _read_pull_request(project: str, record: dict[str, Any], source: str) -> list[Item]:
    """Each item's path is the pull request's web address, its line the body's line, and its date the day of the
    pull request's last update on this computer's clock. The body's line ends are read as one kind, so an edit on
    GitHub's web page that saves them otherwise changes no fingerprint. The lines of the fold the pull request template
    wraps its developer record in are read as blank, and a fold's title keeps its words without its tags, so neither
    joins a decision nor stands as one, while a title that names "먼저 정한 것" still reaches the run as a mention (dry
    run over 473 real bodies, 2026-12-27: 17 items held fold tags before)."""
    date = _read_update_time(record).astimezone().date().isoformat()
    body = _SUMMARY_TAG.sub("", _FOLD_TAG_LINE.sub("", str(record[_BODY_KEY]).replace(_CRLF, _LF)))
    items = _read_decided_first(str(record[_URL_KEY]), project, _read_note(body), date)

    return [replace(item, source=source, title=str(record[_TITLE_KEY])) for item in items]


def _read_update_time(record: dict[str, Any]) -> datetime.datetime:
    """gh writes UTC with a Z, which Python before 3.11 does not read."""
    return datetime.datetime.fromisoformat(str(record[_UPDATED_AT_KEY]).replace(_UTC_SUFFIX, _UTC_OFFSET))


def _read_answers(notes_root: Path, path: Path, text: str, unreadable: list[str]) -> list[Item]:
    """The user's recorded answers; the report finds each one's project from its source text."""
    items = []

    for number, line in enumerate(text.splitlines(), start=1):
        entry = _parse_answer(line)

        if entry is not None:
            items.append(_make_answer_item(notes_root, path, number, entry))
        elif line.strip():
            unreadable.append(f"{path}:{number}: not an answer entry")
    return items


def _parse_answer(line: str) -> dict[str, str] | None:
    try:
        entry = json.loads(line)

        return (
            {key: str(value) for key, value in entry.items()}
            if isinstance(entry, dict) and entry.get(_TIME_KEY) and entry.get(_TARGET_KEY)
            else None
        )
    except ValueError:
        return None


def _make_answer_item(notes_root: Path, path: Path, number: int, entry: dict[str, str]) -> Item:
    target = _shorten(entry[_TARGET_KEY], _WORDS_LENGTH)
    details = (
        entry.get(_RELATION_KEY, ""),
        entry.get(_SCOPE_KEY, ""),
        entry.get(_CONDITIONS_KEY, ""),
        entry.get(_ANSWER_KEY, ""),
        entry.get(_SOURCE_KEY, ""),
    )

    return Item(
        item_id=_join_parts(ItemKind.ANSWER.value, entry[_TIME_KEY], target),
        fingerprint="",
        status=ItemStatus.NEW,
        kind=ItemKind.ANSWER,
        project="",
        path=str(path.relative_to(notes_root)),
        line=number,
        heading="",
        lead=target,
        excerpt=_shorten(_DETAIL_SEPARATOR.join(part for part in details if part), _EXCERPT_LENGTH),
        date=entry[_TIME_KEY][:10],
        state=entry.get(_RELATION_KEY, ""),
        words=_normalize(entry.get(_ANSWER_KEY, "")),
        reading=_normalize(entry.get(_READING_KEY, "")),
    )


def _link_same_answers(items: list[Item]) -> tuple[Item, ...]:
    """An answer whose words a decision row quotes names that row, so the report writes the decision once."""
    rows = [item for item in items if item.kind == ItemKind.DECISION_ROW]

    return tuple(_link_answer(item, rows) if item.kind == ItemKind.ANSWER else item for item in items)


def _link_answer(answer: Item, rows: list[Item]) -> Item:
    start = answer.words[:_SAME_WORDS_LENGTH]
    same = (
        tuple(f"{row.path}:{row.line}" for row in rows if start in row.words)
        if len(start) == _SAME_WORDS_LENGTH
        else ()
    )

    return replace(answer, same_as=same) if same else answer


def _make_path_key(path: str) -> str:
    """A plan renamed when it is done keeps its items. A pull request's path is its web address, which a Path would
    shorten by one slash."""
    text = path

    for suffix, plain in _DONE_SUFFIXES:
        text = text[: -len(suffix)] + plain if text.endswith(suffix) else text
    return text


def _join_parts(*parts: str) -> str:
    """Item ids and fingerprints are readable text rather than hashes, since the secret read guard refuses to show a
    file of random-looking values and the run reads its own lists."""
    return _ID_SEPARATOR.join(parts)


def _normalize(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def _shorten(text: str, length: int) -> str:
    return _normalize(text)[:length]


def _is_project_folder(entry: Path) -> bool:
    return entry.is_dir() and not entry.name.startswith(_HIDDEN_PREFIX) and entry.name != REPORT_FOLDER_NAME


def _is_read_path(relative: Path) -> bool:
    return all(_is_read_folder(part) for part in relative.parts[:-1])


def _is_read_folder(name: str) -> bool:
    return not name.startswith(_HIDDEN_PREFIX) and name not in _SKIPPED_FOLDER_NAMES


def _is_daily_report(relative: Path) -> bool:
    return (
        len(relative.parts) >= _DAILY_REPORT_PATH_PARTS
        and relative.parts[-3] == _DAILY_REPORT_FOLDER_NAME
        and bool(_DATE_FOLDER.match(relative.parts[-2]))
    )


def _check_listing_whole(records: list[dict[str, Any]]) -> None:
    if len(records) >= _PULL_REQUEST_LIMIT:
        raise _PullRequestReadError("listing limit reached")


def _is_pull_request_record(record: object) -> bool:
    """A record whose update time cannot be read fails the whole listing here, not one morning's collection later."""
    return (
        isinstance(record, dict)
        and isinstance(record.get(_NUMBER_KEY), int)
        and not isinstance(record.get(_NUMBER_KEY), bool)
        and all(isinstance(record.get(key), str) for key in _PULL_REQUEST_TEXT_KEYS)
        and _is_update_time(record)
    )


def _is_update_time(record: dict[str, Any]) -> bool:
    try:
        _read_update_time(record)
        return True
    except ValueError:
        return False


def _is_lease_alive(lease: dict[str, Any], now: datetime.datetime) -> bool:
    """A lease whose expiry cannot be read counts as expired, so a broken file never blocks every later run."""
    try:
        return datetime.datetime.fromisoformat(str(lease.get(_EXPIRES_KEY, ""))) > now
    except (ValueError, TypeError):
        return False


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
