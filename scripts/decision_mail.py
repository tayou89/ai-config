#!/usr/bin/env python3
"""The morning decision report's mail: a summary the user can read away from the Mac (decision 2026-12-11).

The run writes a small summary file, one entry per decision it kept with the numbers of the listed items it came
from; this module checks those numbers against the run's saved list, so a project's label never rests on the run's
word alone, and builds the mail by fixed rules rather than the run's prose. A project shows decision titles only when
mail-settings.json in the report folder marks it "titles" (default: the settings, ttogallae, and second-brain notes)
and every listed item of the decision is in such a project; every other project, one the settings do not name, and a
decision found only in the user's recorded answers, which carry no project, show counts only. Each title is hidden
whole when it holds a shape that could be personal or secret (an address, a phone or identity number, a path, a web
address, a key), since names of people and companies cannot be found by shape and are kept out by the counts-only
default instead.

It sends through a Google Apps Script web app in the user's own account (scripts/decision-mail.gs) that mails only its
owner, with a key kept in this computer's state folder in mail-secret.token, a name the secret read guard refuses to
show; the key's SHA-256 is all the web app keeps. Google answers a web app's request by redirecting to a one-time
address, so the request follows redirects, but only over https to Google's script hosts.
"""

from __future__ import annotations

import datetime
import http.client
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import IO, Any

from atomic_write import replace_file, sync_folder
from integration_lock import hold_file_lock
from secret_prose import mask_prose


class MailKind(str, Enum):
    REPORT = "report"
    NOTHING = "nothing"
    FAILED = "failed"
    TEST = "test"


class Action(str, Enum):
    ENROLL = "enroll"
    SEND = "send"


class Detail(str, Enum):
    TITLES = "titles"
    COUNT = "count"


class MailNotSetUpError(Exception):
    """No key on this computer yet; the mail step is skipped, not failed."""


class MailSummaryError(Exception):
    """The run's summary file does not match its list; the run fixes the file and tries once more."""


class MailLimitError(Exception):
    pass


class MailSendError(Exception):
    pass


class MailSetupError(Exception):
    pass


SECRET_FILE_NAME = "mail-secret.token"
SETTINGS_FILE_NAME = "mail-settings.json"
HIDDEN_TITLE = "[민감한 꼴이 있어 숨김 — 맥 노트 확인]"
DAILY_LIMIT = 3
_PENDING_SECRET_FILE_NAME = "mail-secret.pending.token"
_LOG_FILE_NAME = "mail-log.json"
_LOCK_FILE_NAME = "mail.lock"
_LOCK_WAIT_SECONDS = 60.0
_LOCK_POLL_SECONDS = 0.1
_REQUEST_TIMEOUT_SECONDS = 30
_REPLY_LIMIT = 64 * 1024
_LOG_LENGTH = 30
_RECENT_MAIL_COUNT = 5
_ENCODING = "utf-8"
_JSON_TYPE = "application/json"
_ALLOWED_SCHEME = "https"
_SCRIPT_HOST = "script.google.com"
_CONTENT_HOST = "script.googleusercontent.com"
_WEB_APP_PATTERN = re.compile(r"^https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec$")
_NOTE_NAME_PATTERN = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})(?:-\d{4})?\.md$")
_SECRET_BYTES = 32
_ACTION_KEY = "action"
_SUBJECT_KEY = "subject"
_BODY_KEY = "body"
_ERROR_WORD_PATTERN = re.compile(r"[a-z-]{1,40}")
_UNEXPECTED_REPLY = "unexpected-reply"
_OK_KEY = "ok"
_ERROR_KEY = "error"
_URL_KEY = "webhook_secret"
_SECRET_KEY = "secret"
_ENTRIES_KEY = "entries"
_TIME_KEY = "time"
_KIND_KEY = "kind"
_RESULT_KEY = "result"
_RESULT_OK = "ok"
_PROJECTS_KEY = "projects"
_NAME_KEY = "name"
_DETAIL_KEY = "detail"
_NOTE_KEY = "note"
_DECISIONS_KEY = "decisions"
_PROJECT_KEY = "project"
_ITEMS_KEY = "items"
_TITLE_KEY = "title"
_DECIDED_FOR_YOU_KEY = "decided_for_you"
_FIRST_LOOK_KEY = "first_look"
_ANSWER_KIND = "answer"
_FIRST_LOOK_LIMIT = 3
_TITLES_PER_PROJECT = 5
_TITLE_LENGTH = 120
_SUBJECT_DATE_FORMAT = "%m-%d"
_OTHER_PROJECTS = "그 밖의 프로젝트"
_COUNT_SEPARATOR = " · "
_DAILY_KINDS = frozenset({MailKind.REPORT.value, MailKind.NOTHING.value})
# Each pattern is searched for, so only whether it is found matters: an address is tried from the start of its run of
# name characters, an address scheme from its last letter, and a path with an extension is read once per run below,
# since trying them from every character took 14, 2, and 43 seconds on 100,000 characters (2026-12-23).
_SENSITIVE_PATTERNS = (
    re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?<!\d)(?:\+?82[- .]?)?0?1[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)0\d{1,2}[- .]\d{3,4}[- .]\d{4}(?!\d)"),
    re.compile(r"(?<!\d)\d{6}[- ]?[1-8]\d{6}(?!\d)"),
    re.compile(r"(?<!\d)\d{3}-\d{2}-\d{5}(?!\d)"),
    re.compile(r"(?<!\d)\d{4}([- ]?)\d{4}\1\d{4}\1\d{4}(?!\d)"),
    re.compile(r"[A-Za-z][0-9+.-]*://\S"),
    re.compile(r"(?<![A-Za-z0-9_.-])(?:~|\.{1,2})/[A-Za-z0-9_.~+-]+"),
    re.compile(r"(?<![A-Za-z0-9_.-])/[A-Za-z0-9_.~+-]+/[A-Za-z0-9_.~+-]+"),
    re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z]:\\\S+"),
    re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])"),
)
_PATH_RUN = re.compile(r"[A-Za-z0-9_./-]+")
_PATH_SEPARATOR = "/"
# A file name's extension in one part of a path: a dot after a name character, then one to six letters or digits
# with a letter among them, then the part's end or a character that is not a letter or digit.
_EXTENSION_IN_PART = re.compile(r"(?<=[A-Za-z0-9_.-])\.(?=[A-Za-z0-9]{0,5}[A-Za-z])[A-Za-z0-9]{1,6}(?![A-Za-z0-9])")
_ASCII_RUN = re.compile(r"[A-Za-z0-9_+/=-]{24,}")
_KEY_MIN_DISTINCT = 12
_WORD_SEPARATORS = re.compile(r"[-_]")
_WORD_PART = re.compile(
    r"[A-Za-z]+|v?\d{1,8}|sha(?:1|256|384|512)|md5|utf(?:8|16|32)|base(?:32|64)|oauth2|e2ee|http[23]|s3|ec2|arm64"
    r"|x86|i18n|l10n|k8s|p2p|[23]d",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Mail:
    kind: MailKind
    subject: str
    body: str


@dataclass(frozen=True)
class ProjectSetting:
    name: str
    detail: Detail


@dataclass(frozen=True)
class MailSettings:
    """Each notes project folder's shown name and detail; is_fallback when the file could not be read, so every
    project is counts only and the mail says why."""

    projects: dict[str, ProjectSetting]
    is_fallback: bool = False

    def get_project(self, folder: str) -> ProjectSetting | None:
        return None if self.is_fallback else self.projects.get(folder)

    def is_titled(self, folder: str) -> bool:
        setting = self.get_project(folder)

        return setting is not None and setting.detail == Detail.TITLES


@dataclass(frozen=True)
class Decision:
    """One decision the run kept: the project it names, the projects of its listed items that are not answers, and
    its place in the summary."""

    project: str
    title: str
    verified_projects: frozenset[str]
    decided_for_you: bool
    first_look: int | None


@dataclass(frozen=True)
class Summary:
    note: str
    note_date: datetime.date
    decisions: list[Decision] = field(default_factory=list)


def read_settings(report_folder: Path) -> MailSettings:
    try:
        data = json.loads((report_folder / SETTINGS_FILE_NAME).read_text(encoding=_ENCODING))
        projects = {str(folder): _read_project_setting(entry) for folder, entry in data[_PROJECTS_KEY].items()}

        return MailSettings(projects)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return MailSettings({}, is_fallback=True)


def read_summary(summary_path: Path, run_items: list[dict[str, Any]]) -> Summary:
    """The run's summary checked against its saved list: item numbers as show printed them (from 1), each decision's
    project among the projects of its items that are not answers, first-look ranks 1 to 3 used once each."""
    try:
        data = json.loads(summary_path.read_text(encoding=_ENCODING))

        _check_summary_types(data)
        note = data[_NOTE_KEY]
        found = _NOTE_NAME_PATTERN.fullmatch(note)

        if found is None:
            raise MailSummaryError(f"note {note!r} is not a report note name such as 2026-12-11.md")
        else:
            decisions = [_read_decision(entry, run_items) for entry in data[_DECISIONS_KEY]]

            _check_first_look_ranks(decisions)
            return Summary(note, datetime.date.fromisoformat(found.group("date")), decisions)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        raise MailSummaryError(f"{type(error).__name__}: {error}") from error


def compose_report(summary: Summary, candidates: int, settings: MailSettings) -> Mail:
    if summary.decisions:
        return _compose_decisions(summary, settings)
    else:
        return _compose_none_kept(summary, candidates)


def compose_nothing(day: datetime.date) -> Mail:
    body = (
        f"{_format_day(day)} 새로 기록된 결정이 없습니다.\n"
        "이 메일이 오지 않은 날은 아침 점검이 돌지 않았거나 실패한 날입니다."
    )

    return Mail(MailKind.NOTHING, _format_subject(day, "새 결정 없음"), body)


def compose_failed(day: datetime.date) -> Mail:
    body = (
        f"{_format_day(day)} 아침 결정 보고가 끝까지 돌지 못했습니다.\n"
        "까닭과 자세한 내용은 맥의 아침 결정 보고 노트와 ai-config master 알림에 있습니다."
    )

    return Mail(MailKind.FAILED, _format_subject(day, "보고 실패 — 맥 노트 확인"), body)


def compose_test(day: datetime.date) -> Mail:
    body = f"{_format_day(day)} 결정 보고 메일 시험입니다. 이 메일이 보이면 설정이 끝난 것입니다."

    return Mail(MailKind.TEST, _format_subject(day, "시험 메일"), body)


def hide_sensitive(title: str) -> str:
    if _has_sensitive_shape(title):
        return HIDDEN_TITLE
    else:
        return title


def send_mail(state_directory: Path, mail: Mail, now: datetime.datetime) -> bool:
    """Sends one mail under the mail lock, so two runs never pass the daily limit together, and returns whether it went
    out: a no-decisions mail is skipped on a day whose daily mail already went out, checked under the same lock so two
    prechecks that overlap send one."""
    with _hold_mail_lock(state_directory):
        if mail.kind == MailKind.NOTHING and has_sent_daily_mail(state_directory, now.date()):
            return False
        else:
            _deliver_mail(state_directory, mail, now)
            return True


def enroll_secret(state_directory: Path, address: str) -> None:
    """Makes the key, keeps it in a pending file while the web app stores its hash, and keeps it only when the web app
    took it, so a failed enrollment leaves no key that the web app would refuse."""
    pending = state_directory / _PENDING_SECRET_FILE_NAME

    _check_web_app_address(address)
    with _hold_mail_lock(state_directory):
        _check_no_secret(state_directory)
        secret = secrets.token_urlsafe(_SECRET_BYTES)

        replace_file(pending, json.dumps({_URL_KEY: address, _SECRET_KEY: secret}))
        try:
            _post_json(address, {_ACTION_KEY: Action.ENROLL.value, _SECRET_KEY: secret})
            os.replace(pending, state_directory / SECRET_FILE_NAME)
            sync_folder(state_directory)
        except BaseException:
            pending.unlink(missing_ok=True)
            raise


def read_recent_mails(state_directory: Path, count: int = _RECENT_MAIL_COUNT) -> list[dict[str, Any]]:
    return _read_log(state_directory)[-count:]


def has_sent_daily_mail(state_directory: Path, day: datetime.date) -> bool:
    """Whether a report or a no-decisions mail went out that day; a test mail does not count, so a setup test before
    the morning run does not take the day's mail."""
    return any(entry.get(_KIND_KEY) in _DAILY_KINDS and _is_sent_on(entry, day) for entry in _read_log(state_directory))


def _deliver_mail(state_directory: Path, mail: Mail, now: datetime.datetime) -> None:
    """Logs every failure after the key was found, a damaged key file or the daily limit included, so the next run's
    recent mails say why; no key at all is not logged, since the mail is simply not set up."""
    try:
        address, secret = _read_secret(state_directory)
        payload = {
            _ACTION_KEY: Action.SEND.value,
            _SECRET_KEY: secret,
            _SUBJECT_KEY: mail.subject,
            _BODY_KEY: mail.body,
        }

        _check_daily_limit(state_directory, now.date())
        _post_json(address, payload)
        _add_log_entry(state_directory, mail.kind, _RESULT_OK, now)
    except (MailSendError, MailLimitError) as error:
        _add_log_entry(state_directory, mail.kind, f"failed: {error}", now)
        raise


def is_set_up(state_directory: Path) -> bool:
    return (state_directory / SECRET_FILE_NAME).exists()


class _GoogleRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only over https to Google's Apps Script hosts, and only as a GET without a body, so the key
    and the report never travel past the web app address."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        redirected = (
            super().redirect_request(req, fp, code, msg, headers, newurl) if _is_google_address(newurl) else None
        )

        if redirected is not None and redirected.get_method() == "GET" and redirected.data is None:
            return redirected
        else:
            return None


def _compose_decisions(summary: Summary, settings: MailSettings) -> Mail:
    decisions = summary.decisions
    decided_for_you = [decision for decision in decisions if decision.decided_for_you]
    ranked = sorted((decision.first_look, index) for index, decision in enumerate(decisions) if decision.first_look)
    first_look = [decisions[index] for _, index in ranked]
    lines = [
        f"{_format_day(summary.note_date)} 결정 {len(decisions)}건: {_format_counts(decisions, settings)}",
        f"대신 정한 것 {len(decided_for_you)}건, 먼저 보실 것 {len(first_look)}건",
        *_list_first_look_lines(first_look, settings),
        *_list_decided_for_you_lines(decided_for_you, settings),
        "",
        f"자세한 내용은 맥의 아침 결정 보고 노트 {summary.note}에 있습니다.",
        *_list_fallback_lines(settings),
    ]
    subject = _format_subject(summary.note_date, f"결정 {len(decisions)}건(먼저 보실 것 {len(first_look)}건)")

    return Mail(MailKind.REPORT, subject, "\n".join(lines))


def _compose_none_kept(summary: Summary, candidates: int) -> Mail:
    body = (
        f"{_format_day(summary.note_date)} 후보 {candidates}건을 살폈지만 새로 정한 결정은 없었습니다.\n"
        f"자세한 내용은 맥의 아침 결정 보고 노트 {summary.note}에 있습니다."
    )

    return Mail(MailKind.REPORT, _format_subject(summary.note_date, "새 결정 없음"), body)


def _list_first_look_lines(first_look: list[Decision], settings: MailSettings) -> Iterator[str]:
    if first_look:
        yield ""
        yield "먼저 보실 것"
        for rank, decision in enumerate(first_look, start=1):
            yield f"{rank}. {_get_shown_name(decision.project, settings)}: {_get_shown_title(decision, settings)}"


def _list_decided_for_you_lines(decisions: list[Decision], settings: MailSettings) -> Iterator[str]:
    if decisions:
        yield ""
        yield "대신 정한 것"
        for name, group in _group_by_shown_name(decisions, settings):
            titled = [decision for decision in group if _is_titled_decision(decision, settings)]
            hidden_count = len(group) - min(len(titled), _TITLES_PER_PROJECT)

            if titled:
                yield f"{name} {len(group)}건"
                yield from (f"- {_format_title(decision.title)}" for decision in titled[:_TITLES_PER_PROJECT])
                yield from ([f"- 외 {hidden_count}건"] if hidden_count else [])
            else:
                yield f"{name} {len(group)}건 — 제목은 맥 노트에서 확인"


def _list_fallback_lines(settings: MailSettings) -> Iterator[str]:
    if settings.is_fallback:
        yield "메일 설정 파일을 읽지 못해 모든 프로젝트를 건수만 적었습니다."


def _format_counts(decisions: list[Decision], settings: MailSettings) -> str:
    return _COUNT_SEPARATOR.join(f"{name} {len(group)}" for name, group in _group_by_shown_name(decisions, settings))


def _group_by_shown_name(decisions: list[Decision], settings: MailSettings) -> list[tuple[str, list[Decision]]]:
    """Projects by count, most first, then name; projects the settings do not name share one group at the end, so a
    folder name, which may name a person or a company, never reaches the mail."""
    groups: dict[str, list[Decision]] = {}

    for decision in decisions:
        groups.setdefault(_get_shown_name(decision.project, settings), []).append(decision)
    named = sorted(
        ((name, group) for name, group in groups.items() if name != _OTHER_PROJECTS),
        key=lambda pair: (-len(pair[1]), pair[0]),
    )
    others = [(name, group) for name, group in groups.items() if name == _OTHER_PROJECTS]

    return [*named, *others]


def _get_shown_name(folder: str, settings: MailSettings) -> str:
    setting = settings.get_project(folder)

    return setting.name if setting is not None else _OTHER_PROJECTS


def _get_shown_title(decision: Decision, settings: MailSettings) -> str:
    if _is_titled_decision(decision, settings):
        return _format_title(decision.title)
    else:
        return "먼저 보실 결정 1건 — 맥 노트에서 확인"


def _is_titled_decision(decision: Decision, settings: MailSettings) -> bool:
    """Titled only when the tool could check the project: an answer-only decision has no project to check."""
    return (
        bool(decision.verified_projects)
        and settings.is_titled(decision.project)
        and all(settings.is_titled(project) for project in decision.verified_projects)
    )


def _read_project_setting(entry: Any) -> ProjectSetting:
    """A shown name the mail can use: not empty, and not the name shared by the projects the settings do not name."""
    name = entry[_NAME_KEY]

    if isinstance(name, str) and name.strip() and name.strip() != _OTHER_PROJECTS:
        return ProjectSetting(name.strip(), Detail(entry[_DETAIL_KEY]))
    else:
        raise ValueError(f"project name {name!r} cannot be shown")


def _read_decision(entry: Any, run_items: list[dict[str, Any]]) -> Decision:
    _check_entry_types(entry)
    project = entry[_PROJECT_KEY]
    numbers = entry[_ITEMS_KEY]
    title = entry[_TITLE_KEY].strip()
    decided_for_you = entry.get(_DECIDED_FOR_YOU_KEY, False)
    first_look = entry.get(_FIRST_LOOK_KEY)

    _check_decision_types(numbers, decided_for_you, first_look)
    _check_item_numbers(numbers, len(run_items))
    verified = frozenset(
        str(run_items[number - 1][_PROJECT_KEY])
        for number in numbers
        if run_items[number - 1].get(_KIND_KEY) != _ANSWER_KIND
    )

    _check_decision_project(project, verified, title)
    return Decision(
        project,
        title,
        verified,
        decided_for_you,
        first_look,
    )


def _format_title(title: str) -> str:
    """Checked whole before it is shortened, so a key that starts near the cut is not cut below the key patterns."""
    return _shorten(hide_sensitive(title))


def _format_subject(day: datetime.date, text: str) -> str:
    return f"{day.strftime(_SUBJECT_DATE_FORMAT)} {text}"


def _is_sent_on(entry: dict[str, Any], day: datetime.date) -> bool:
    return entry.get(_RESULT_KEY) == _RESULT_OK and str(entry.get(_TIME_KEY, "")).startswith(day.isoformat())


def _shorten(title: str) -> str:
    single_line = " ".join(title.split())

    return single_line if len(single_line) <= _TITLE_LENGTH else single_line[: _TITLE_LENGTH - 1] + "…"


def _format_day(day: datetime.date) -> str:
    return f"{day.month}월 {day.day}일"


def _has_sensitive_shape(text: str) -> bool:
    return (
        any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)
        or _has_path_with_extension(text)
        or mask_prose(text) != text
        or any(_is_key_like(run) for run in _ASCII_RUN.findall(text))
    )


def _has_path_with_extension(text: str) -> bool:
    """A relative or absolute path to a file (notes/plan.md, a/b/c.py): a part with a name and an extension right
    after another part that is not empty, which the pattern [A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+ then an extension
    found before (2026-12-23)."""
    return any(_has_named_file_part(run.group().split(_PATH_SEPARATOR)) for run in _PATH_RUN.finditer(text))


def _has_named_file_part(parts: list[str]) -> bool:
    return any(
        parts[index - 1] != "" and _EXTENSION_IN_PART.search(parts[index]) is not None for index in range(1, len(parts))
    )


def _is_key_like(run: str) -> bool:
    """A long run of letters and digits that is not a name joined by hyphens or underscores, such as
    decision-mail-2026-12-11, claude-sonnet-4-20250514, or secret_sha256_property."""
    parts = [part for part in _WORD_SEPARATORS.split(run) if part]
    is_word_name = len(parts) >= 2 and all(_WORD_PART.fullmatch(part) is not None for part in parts)
    has_letter_and_digit = any(character.isalpha() for character in run) and any(
        character.isdigit() for character in run
    )

    return not is_word_name and has_letter_and_digit and len(set(run)) >= _KEY_MIN_DISTINCT


def _post_json(address: str, payload: dict[str, str]) -> dict[str, Any]:
    """The web app's answer, which counts as success only when it says ok; Google's own error pages are not JSON."""
    request = urllib.request.Request(
        address,
        data=json.dumps(payload, ensure_ascii=False).encode(_ENCODING),
        headers={"Content-Type": _JSON_TYPE},
        method="POST",
    )
    opener = urllib.request.build_opener(_GoogleRedirectHandler())

    _check_sending_address(address)
    try:
        with opener.open(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
            reply = json.loads(response.read(_REPLY_LIMIT).decode(_ENCODING))
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise MailSendError(type(error).__name__) from error
    if isinstance(reply, dict) and reply.get(_OK_KEY) is True:
        return reply
    else:
        raise MailSendError(_read_error_word(reply))


def _read_error_word(reply: Any) -> str:
    """Only the web app's short error word, never other text, which could hold an address."""
    error = reply.get(_ERROR_KEY) if isinstance(reply, dict) else None

    return error if isinstance(error, str) and _ERROR_WORD_PATTERN.fullmatch(error) else _UNEXPECTED_REPLY


def _is_google_address(address: str) -> bool:
    parts = urllib.parse.urlsplit(address)
    host = (parts.hostname or "").lower()

    return parts.scheme == _ALLOWED_SCHEME and host in {_SCRIPT_HOST, _CONTENT_HOST}


def _read_secret(state_directory: Path) -> tuple[str, str]:
    path = state_directory / SECRET_FILE_NAME

    if path.exists():
        try:
            data = json.loads(path.read_text(encoding=_ENCODING))

            return str(data[_URL_KEY]), str(data[_SECRET_KEY])
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise MailSendError(f"the key file cannot be read: {type(error).__name__}") from error
    else:
        raise MailNotSetUpError(f"{path} does not exist; run mail-setup on the Mac first")


def _hold_mail_lock(state_directory: Path) -> AbstractContextManager[None]:
    state_directory.mkdir(parents=True, exist_ok=True)
    return hold_file_lock(state_directory / _LOCK_FILE_NAME, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS)


def _read_log(state_directory: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads((state_directory / _LOG_FILE_NAME).read_text(encoding=_ENCODING))
        entries = data.get(_ENTRIES_KEY) if isinstance(data, dict) else None

        return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
    except (OSError, ValueError):
        return []


def _add_log_entry(state_directory: Path, kind: MailKind, result: str, now: datetime.datetime) -> None:
    """Auxiliary to sending: a log that cannot be written is reported and never turns a sent mail into a failure."""
    try:
        entry = {
            _TIME_KEY: now.isoformat(timespec="seconds"),
            _KIND_KEY: kind.value,
            _RESULT_KEY: result,
        }
        entries = [*_read_log(state_directory), entry][-_LOG_LENGTH:]

        replace_file(
            state_directory / _LOG_FILE_NAME,
            json.dumps({_ENTRIES_KEY: entries}, ensure_ascii=False),
        )
    except OSError as error:
        print(f"The mail log was not updated: {error}", file=sys.stderr)


def _check_item_numbers(numbers: list[int], total: int) -> None:
    if not numbers or len(set(numbers)) != len(numbers) or not all(1 <= number <= total for number in numbers):
        raise MailSummaryError(f"items {numbers} must be distinct numbers from 1 to {total}")


def _check_decision_project(project: str, verified: frozenset[str], title: str) -> None:
    if verified and project not in verified:
        raise MailSummaryError(f"{title!r} names {project!r}, but its items are in {sorted(verified)}")
    elif not title:
        raise MailSummaryError("a decision has no title")


def _check_summary_types(data: Any) -> None:
    if not isinstance(data, dict):
        raise MailSummaryError("the summary must be a JSON object")
    elif not isinstance(data[_NOTE_KEY], str) or not isinstance(data[_DECISIONS_KEY], list):
        raise MailSummaryError("note must be text and decisions a list")


def _check_entry_types(entry: Any) -> None:
    if not isinstance(entry, dict):
        raise MailSummaryError(f"decision {entry!r} must be a JSON object")
    elif not isinstance(entry[_PROJECT_KEY], str) or not isinstance(entry[_TITLE_KEY], str):
        raise MailSummaryError(f"project and title of {entry!r} must be text")


def _check_decision_types(numbers: Any, decided_for_you: Any, first_look: Any) -> None:
    """Exact JSON types, so "false" is not read as true and a float or a huge number is refused, not converted."""
    if not isinstance(numbers, list) or not all(_is_whole_number(number) for number in numbers):
        raise MailSummaryError(f"items {numbers!r} must be a list of whole numbers")
    elif not isinstance(decided_for_you, bool):
        raise MailSummaryError(f"decided_for_you {decided_for_you!r} must be true or false")
    elif first_look is not None and not _is_whole_number(first_look):
        raise MailSummaryError(f"first_look {first_look!r} must be a whole number or null")


def _is_whole_number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_first_look_ranks(decisions: list[Decision]) -> None:
    ranks = [decision.first_look for decision in decisions if decision.first_look is not None]

    if len(set(ranks)) != len(ranks) or not all(1 <= rank <= _FIRST_LOOK_LIMIT for rank in ranks):
        raise MailSummaryError(f"first_look ranks {ranks} must be distinct numbers from 1 to {_FIRST_LOOK_LIMIT}")


def _check_daily_limit(state_directory: Path, day: datetime.date) -> None:
    sent = [entry for entry in _read_log(state_directory) if _is_sent_on(entry, day)]

    if len(sent) >= DAILY_LIMIT:
        raise MailLimitError(f"{len(sent)} mails went out on {day} already; the limit is {DAILY_LIMIT}")


def _check_sending_address(address: str) -> None:
    """The key goes only to the web app address itself, never to a host the redirect rule would allow."""
    if _WEB_APP_PATTERN.fullmatch(address) is None:
        raise MailSendError("not-web-app-address")


def _check_web_app_address(address: str) -> None:
    if _WEB_APP_PATTERN.fullmatch(address) is None:
        raise MailSetupError("the address is not a web app address ending in /exec on script.google.com")


def _check_no_secret(state_directory: Path) -> None:
    if is_set_up(state_directory):
        raise MailSetupError(
            f"{state_directory / SECRET_FILE_NAME} exists; move it to the Trash and clear the web app's key first"
        )
