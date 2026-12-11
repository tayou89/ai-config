"""Keep the questions asked of the user and the answers that followed, so a later task finds them.

Questions were asked again because an answer given in one task had nowhere a
later task could look it up (repeated-questions report, 2026-11-30). This
module keeps two kinds of entries under the user's Claude folder, never in the
shared repository: observations, which a hook writes for every question shown
and the next human input after it, and decisions, which a session writes once
it has read the user's answer and knows its target and conditions. An
observation pairs a question with whatever came next, so it is only a lead:
a search marks it as unconfirmed, and only a decision may be acted on as given.

Each computer also keeps a whole copy of its own decisions in the notes folder,
one file per computer, so the knowledge vault can collect them on any computer
the notes reach and two computers never write the same synced file (knowhow
capture design, user decision, 2026-12-05). Observations stay here, since they
are unconfirmed.
"""

from __future__ import annotations

import bisect
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import socket
import tempfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LOG_DIRECTORY = Path.home() / ".claude" / "question-log"
NOTES_DIRECTORY = Path.home() / "Documents" / "session-notes"
MEMORY_PATTERN = ".claude/projects/*/memory/*.md"
DECISIONS_FILE_NAME = "decisions.jsonl"
EXPORT_DIRECTORY = NOTES_DIRECTORY / ".question-log"
EXPORT_FILE_FORMAT = "decisions-{computer}.jsonl"
COMPUTER_NAME_FILE_NAME = "computer-name"
OPEN_DIRECTORY_NAME = "open"
QUESTION_LIMIT = 600
INPUT_LIMIT = 400
OBSERVATION_DAYS_KEPT = 90
KIND_QUESTION = "question"
KIND_INPUT = "input"
SOURCE_DECISION = "decision"
SOURCE_OBSERVATION = "observation"
SOURCE_INDEX = "notes index"
SOURCE_MEMORY = "memory"
_READING_LABEL = "recorder's own reading, not the user's words:"
RELATION_WITHDRAW = "withdraw"
RELATIONS = ("approve", "decline", "hold", "ask-back", "partial", RELATION_WITHDRAW)
SCOPES = ("once", "way-of-working")
MASKED_ANSWER = "[masked: answer to a question about a secret]"
PAST_ANSWERS_SCRIPT = "past-answers.py"
FIND_COMMAND = "find"
CONTEXT_MINIMUM_SCORE = 3
CONTEXT_LIMIT = 3
CONTEXT_TEXT_LIMIT = 240
_MACHINE_PREFIXES = ("<", "[STARTED", "Background (from", "Caveat:", "Stop hook feedback:")
_PASTED_PREFIX = "<pasted_content"
_ENCODING = "utf-8"
_KIND = "kind"
_KEY = "key"
_SESSION = "session"
_CHANNEL = "channel"
_TEXT = "text"
_TRANSCRIPT = "transcript"
_ASKS_SECRET = "asks_secret"
_QUESTIONS = "questions"
_CHECKED = "checked"
_COPIED_FIELDS = ("id", _CHANNEL, _TEXT, _TRANSCRIPT)
_CHECKED_KEPT = 50
_SHORTEST_WORD = 2
_LOCK_FILE_NAME = "log.lock"
_CLEANED_FILE_NAME = "cleaned-on"
_DATE_START = len('{"time": "')
_DATE_END = _DATE_START + len("2026-11-30")
_LOCK_WAIT_SECONDS = 3.0
_LOCK_RETRY_SECONDS = 0.05
_FILE_MODE = 0o600
_DIRECTORY_MODE = 0o700
MASK = "[masked]"
_SECRET_WORDS = (
    r"password|passwd|passphrase|pwd|secret|token|api[_ -]?key|access[_ -]?key|client[_ -]?secret|"
    r"private[_ -]?key|authorization|otp|비밀번호|비번|암호|토큰|비밀값|비밀\s?키|접속\s?키|인증\s?번호|인증\s?코드"
)
_SECRET_QUESTION = re.compile(rf"(?i)(?:{_SECRET_WORDS})")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat|glpat|xox[abpors])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rf"(?i)(?:{_SECRET_WORDS})[\"']?\s*(?:[:=]|은|는|이|가|으로|로)?\s*[\"']?\s*[^\s\"',]+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
)
_WORD = re.compile(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9_.-]+")
_PARTICLE_ENDING = re.compile(r"(?:으로|에서|까지|부터|처럼|이나|하고|을|를|이|가|은|는|에|의|로|과|와|도|만|요)$")
_DECISION_HEADING = re.compile(r"(?i)^#+ .*(?:결정|decision)")
_HEADING = re.compile(r"^#+ ")
_USER_MEMORY_TYPE = re.compile(r"(?m)^\s*type:\s*(?:feedback|user)\s*$")
_SPACES = re.compile(r"\s+")
_UNSAFE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_-]")
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")
EXPORT_ERRORS = (OSError, ValueError)
_STOP_WORDS = frozenset(
    {
        "할까요",
        "진행",
        "진행할까요",
        "이대로",
        "승인",
        "주세요",
        "있나요",
        "될까요",
        "하실",
        "하시면",
        "그리고",
        "the",
        "and",
        "for",
    }
)


@dataclass(frozen=True)
class Match:
    source: str
    score: int
    date: str
    text: str
    place: str
    terms: str = ""


@dataclass
class Search:
    matches: list[Match] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _ShownPart:
    """A run of the masked text: kept text, or a mark that stands for text[start:end] of the original."""

    shown_start: int
    start: int
    end: int
    is_mark: bool


@dataclass(frozen=True)
class _ShownText:
    text: str
    parts: list[_ShownPart]
    shown_starts: list[int]

    def find_start(self, shown: int) -> int:
        part = self._find_part(shown)

        return part.start if part.is_mark else part.start + shown - part.shown_start

    def find_end(self, shown: int) -> int:
        part = self._find_part(shown - 1)

        return part.end if part.is_mark else part.start + shown - part.shown_start

    def _find_part(self, shown: int) -> _ShownPart:
        return self.parts[bisect.bisect_right(self.shown_starts, shown) - 1]


def find_secret_spans(text: str) -> list[tuple[int, int]]:
    """Where `mask_secrets` puts its marks: sorted (start, end) ranges of the text that never overlap, though two may
    touch. Each pattern runs on the text the patterns before it masked, as the masking does, and a match that reaches
    into a mark takes the whole part that mark hid, so a caller can keep what it needs from a hidden part (a quote
    mark, a line break) without guessing which part of the text each mark replaced."""
    return [(part.start, part.end) for part in _mask_in_turn(text).parts if part.is_mark]


def mask_secrets(text: str) -> str:
    return _mask_in_turn(text).text


def make_question_key(text: str) -> str:
    return hashlib.sha256(_SPACES.sub(" ", text).strip().encode(_ENCODING)).hexdigest()[:16]


def add_question(session: str, channel: str, question: str, transcript: str) -> bool:
    entry = _make_question_entry(session, channel, question, transcript)

    with _lock():
        state = _read_open_state(session)
        waiting = state[_QUESTIONS]

        if entry[_KEY] in [asked.get(_KEY) for asked in waiting]:
            return False
        else:
            _append(_get_month_file(), entry)
            _write_open_state(session, {**state, _QUESTIONS: [*waiting, entry]})
            return True


def add_answer(session: str, channel: str, question: str, answer: str, transcript: str) -> None:
    entry = _make_question_entry(session, channel, question, transcript)

    with _lock():
        _append(_get_month_file(), entry)
        _append(_get_month_file(), _make_input_entry(session, [entry], answer))


def add_input(session: str, text: str) -> bool:
    with _lock():
        state = _read_open_state(session)

        if state[_QUESTIONS]:
            _append(_get_month_file(), _make_input_entry(session, state[_QUESTIONS], text))
            _write_open_state(session, {**state, _QUESTIONS: []})
            return True
        else:
            return False


def mark_checked(session: str, key: str) -> bool:
    with _lock():
        state = _read_open_state(session)
        checked = state[_CHECKED]

        if key in checked:
            return False
        else:
            _write_open_state(session, {**state, _CHECKED: [*checked, key][-_CHECKED_KEPT:]})
            return True


def add_decision(
    target: str,
    answer: str,
    relation: str,
    scope: str,
    source: str,
    conditions: str,
    reading: str = "",
) -> str | None:
    """Record the decision here, then refresh the notes copy; a failed copy keeps the decision and is described.

    `conditions` holds only limits the user stated; `reading` holds the recording session's own narrower reading,
    which a search shows apart so it never reads as the user's limit (decision 2026-12-11)."""
    entry = {
        "target": mask_secrets(target),
        "answer": mask_secrets(answer),
        "relation": relation,
        "scope": scope,
        "conditions": mask_secrets(conditions),
        "source": mask_secrets(source),
    }

    if reading:
        entry["reading"] = mask_secrets(reading)
    with _lock():
        _append(LOG_DIRECTORY / DECISIONS_FILE_NAME, entry)
        return _write_export_reporting_failure()


def export_decisions() -> Path:
    """Replace this computer's notes copy with all of its decisions, so a missed or partial copy heals on the next one.

    It raises one of EXPORT_ERRORS when the decisions or this computer's name cannot be read, a missing decisions file
    included, so an unreadable or missing source never replaces a good copy with an empty one.
    """
    with _lock():
        return _write_export()


def _write_export_reporting_failure() -> str | None:
    try:
        _write_export()
    except EXPORT_ERRORS as error:
        return f"{EXPORT_DIRECTORY}: {error.__class__.__name__}: {error}"
    else:
        return None


def _write_export() -> Path:
    path = EXPORT_DIRECTORY / EXPORT_FILE_FORMAT.format(computer=_read_computer_name())

    _write_private(path, (LOG_DIRECTORY / DECISIONS_FILE_NAME).read_text(encoding=_ENCODING))
    return path


def _read_computer_name() -> str:
    """A name made once per computer and kept, since a laptop's network name can change and two computers can share
    one; the random part keeps two computers from replacing each other's copy."""
    path = LOG_DIRECTORY / COMPUTER_NAME_FILE_NAME
    kept = _read_strict_text(path).strip()

    if _SAFE_NAME.fullmatch(kept):
        return kept
    elif kept:
        raise ValueError(f"{path} holds characters a file name here cannot use")
    else:
        host = _UNSAFE_NAME_CHARACTERS.sub("-", socket.gethostname().split(".")[0])
        name = f"{host or 'computer'}-{secrets.token_hex(4)}"

        _write_private(path, name)
        return name


def _read_strict_text(path: Path) -> str:
    """A missing file reads as empty, as before its first entry; any other failure is raised to the caller."""
    try:
        return path.read_text(encoding=_ENCODING)
    except FileNotFoundError:
        return ""


def find_matches(text: str, minimum_score: int, limit: int) -> Search:
    words = list_words(text)
    search = Search()
    candidates = [
        *_list_decisions(search),
        *_list_observed_answers(search),
        *_list_index_rows(search),
        *_list_memories(search),
    ]
    scored = [_score(candidate, words) for candidate in candidates]
    kept = [match for match in scored if match.score >= minimum_score]
    by_date = sorted(kept, key=lambda match: match.date, reverse=True)

    search.matches = sorted(by_date, key=lambda match: (match.source != SOURCE_DECISION, -match.score))[:limit]
    return search


def format_matches(matches: list[Match], failures: list[str], text_limit: int) -> str:
    lines = [
        f"- {match.source}, {match.date or 'undated'}: {match.terms} {mask_secrets(match.text)[:text_limit]} ({match.place})"
        for match in matches
    ]
    incomplete = (
        [f"- search incomplete, so a missing answer is not no answer: {'; '.join(failures)}"] if failures else []
    )

    return "\n".join([*lines, *incomplete])


def is_human_text(text: str) -> bool:
    stripped = text.lstrip()

    return bool(stripped) and (stripped.startswith(_PASTED_PREFIX) or not stripped.startswith(_MACHINE_PREFIXES))


def list_words(text: str) -> set[str]:
    words = {_PARTICLE_ENDING.sub("", word.lower()) for word in _WORD.findall(text)}

    return {word for word in words if len(word) >= _SHORTEST_WORD and word not in _STOP_WORDS}


def remove_old_observations(today: datetime.date) -> None:
    cutoff = today - datetime.timedelta(days=OBSERVATION_DAYS_KEPT)
    marker = LOG_DIRECTORY / _CLEANED_FILE_NAME

    if _read_text(marker) != today.isoformat():
        with _lock():
            for path in LOG_DIRECTORY.glob("observations-*.jsonl"):
                _remove_entries_before(path, cutoff)
            _write_private(marker, today.isoformat())


def _remove_entries_before(path: Path, cutoff: datetime.date) -> None:
    month = _read_file_month(path)

    if month is not None:
        if _shift_month(month, 1) <= cutoff:
            path.unlink(missing_ok=True)
        elif month < cutoff:
            kept = [line for line in _read_lines(path) if line[_DATE_START:_DATE_END] >= cutoff.isoformat()]

            _write_private(path, "".join(line + "\n" for line in kept))


def _make_question_entry(session: str, channel: str, question: str, transcript: str) -> dict[str, Any]:
    return {
        _KIND: KIND_QUESTION,
        "id": f"{session}:{uuid.uuid4().hex}",
        _KEY: make_question_key(question),
        _SESSION: session,
        _CHANNEL: channel,
        _TEXT: mask_secrets(question)[:QUESTION_LIMIT],
        _ASKS_SECRET: bool(_SECRET_QUESTION.search(question)),
        _TRANSCRIPT: transcript,
    }


def _make_input_entry(session: str, questions: list[dict[str, Any]], text: str) -> dict[str, Any]:
    asked_secret = any(question.get(_ASKS_SECRET) for question in questions)

    return {
        _KIND: KIND_INPUT,
        _SESSION: session,
        _QUESTIONS: [{name: question.get(name, "") for name in _COPIED_FIELDS} for question in questions],
        _TEXT: MASKED_ANSWER if asked_secret else mask_secrets(text)[:INPUT_LIMIT],
    }


def _score(candidate: Match, words: set[str]) -> Match:
    found = list_words(candidate.text) & words

    return Match(candidate.source, len(found), candidate.date, candidate.text, candidate.place, candidate.terms)


def _list_decisions(search: Search) -> Iterator[Match]:
    latest: dict[str, dict[str, Any]] = {}

    for entry in _read_entries(LOG_DIRECTORY / DECISIONS_FILE_NAME, search):
        latest[_SPACES.sub(" ", str(entry.get("target", ""))).strip().casefold()] = entry
    for entry in latest.values():
        conditions = str(entry.get("conditions", ""))
        reading = str(entry.get("reading", ""))
        limits = f"; only {conditions}" if conditions else ""
        recorder_reading = f"; {_READING_LABEL} {reading}" if reading else ""

        yield Match(
            SOURCE_DECISION,
            0,
            str(entry.get("time", "")),
            f"{entry.get('target', '')} → {entry.get('answer', '')}",
            str(entry.get("source", "")),
            f"[{entry.get('relation', '')}, {entry.get('scope', '')}{limits}{recorder_reading}]",
        )


def _list_observed_answers(search: Search) -> Iterator[Match]:
    for path in sorted(LOG_DIRECTORY.glob("observations-*.jsonl")):
        for entry in _read_entries(path, search):
            questions = entry.get(_QUESTIONS) or []

            if entry.get(_KIND) == KIND_INPUT and questions and all(isinstance(item, dict) for item in questions):
                asked = " / ".join(str(question.get(_TEXT, "")) for question in questions)

                yield Match(
                    SOURCE_OBSERVATION,
                    0,
                    str(entry.get("time", "")),
                    f"{asked} → {entry.get(_TEXT, '')}",
                    str(questions[0].get(_TRANSCRIPT, "")),
                    "[unconfirmed: read the source]",
                )


def _list_index_rows(search: Search) -> Iterator[Match]:
    for index in sorted(NOTES_DIRECTORY.glob("*/INDEX.md")):
        in_decisions = False

        for number, line in enumerate(_read_lines(index, search), start=1):
            if _HEADING.match(line):
                in_decisions = bool(_DECISION_HEADING.match(line))
            elif in_decisions and line.startswith("| ") and not line.startswith("| ---"):
                yield Match(SOURCE_INDEX, 0, line.split("|")[1].strip(), line, f"{index}:{number}")


def _list_memories(search: Search) -> Iterator[Match]:
    for path in sorted(Path.home().glob(MEMORY_PATTERN)):
        lines = _read_lines(path, search) if path.name != "MEMORY.md" else []

        if _USER_MEMORY_TYPE.search("\n".join(lines[:12])):
            yield Match(SOURCE_MEMORY, 0, "", " ".join(lines), str(path))


def _read_lines(path: Path, search: Search | None = None) -> list[str]:
    try:
        return path.read_text(encoding=_ENCODING).splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        if search is not None:
            search.failures.append(f"{path}: {error.__class__.__name__}")
        return []


def _read_entries(path: Path, search: Search) -> Iterator[dict[str, Any]]:
    broken = 0

    for line in _read_lines(path, search):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            broken += 1
            continue
        if isinstance(entry, dict):
            yield entry
    if broken:
        search.failures.append(f"{path}: {broken} unreadable lines")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding=_ENCODING)
    except OSError:
        return ""


def _append(path: Path, entry: dict[str, Any]) -> None:
    line = json.dumps(
        {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), **entry},
        ensure_ascii=False,
    )
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, _FILE_MODE)

    with os.fdopen(descriptor, "a", encoding=_ENCODING) as log:
        log.write(line + "\n")


def _write_private(path: Path, text: str) -> None:
    _make_directory(path.parent)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")

    try:
        with os.fdopen(descriptor, "w", encoding=_ENCODING) as output:
            output.write(text)
        os.chmod(temporary, _FILE_MODE)
        os.replace(temporary, path)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise


def _lock() -> _FileLock:
    _make_directory(LOG_DIRECTORY)
    return _FileLock(os.open(LOG_DIRECTORY / _LOCK_FILE_NAME, os.O_WRONLY | os.O_CREAT, _FILE_MODE))


class _FileLock:
    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor

    def __enter__(self) -> None:
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS

        while not self._try_lock():
            if time.monotonic() > deadline:
                os.close(self._descriptor)
                raise TimeoutError("question log lock busy")
            else:
                time.sleep(_LOCK_RETRY_SECONDS)

    def __exit__(self, *_exception: object) -> None:
        fcntl.flock(self._descriptor, fcntl.LOCK_UN)
        os.close(self._descriptor)

    def _try_lock(self) -> bool:
        try:
            fcntl.flock(self._descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def _make_directory(path: Path) -> None:
    path.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)


def _get_month_file() -> Path:
    return LOG_DIRECTORY / f"observations-{datetime.date.today():%Y-%m}.jsonl"


def _get_open_file(session: str) -> Path:
    return LOG_DIRECTORY / OPEN_DIRECTORY_NAME / f"{_UNSAFE_NAME_CHARACTERS.sub('_', session)}.json"


def _read_open_state(session: str) -> dict[str, list[Any]]:
    try:
        value = json.loads(_get_open_file(session).read_text(encoding=_ENCODING))
    except (OSError, json.JSONDecodeError):
        value = {}
    state = value if isinstance(value, dict) else {}

    return {
        _QUESTIONS: [item for item in state.get(_QUESTIONS, []) if isinstance(item, dict)],
        _CHECKED: [str(item) for item in state.get(_CHECKED, [])],
    }


def _write_open_state(session: str, state: dict[str, list[Any]]) -> None:
    _write_private(_get_open_file(session), json.dumps(state, ensure_ascii=False))


def _read_file_month(path: Path) -> datetime.date | None:
    try:
        return datetime.datetime.strptime(path.stem.removeprefix("observations-"), "%Y-%m").date()
    except ValueError:
        return None


def _shift_month(month: datetime.date, months: int) -> datetime.date:
    index = month.year * 12 + month.month - 1 + months

    return datetime.date(index // 12, index % 12 + 1, 1)


def _mask_in_turn(text: str) -> _ShownText:
    """Text without secrets is copied once; the masked text is rebuilt only after a pattern finds something."""
    shown = _show_spans(text, [])
    spans: list[tuple[int, int]] = []

    for pattern in _SECRET_PATTERNS:
        found = [
            (shown.find_start(match.start()), shown.find_end(match.end()))
            for match in pattern.finditer(shown.text)
            if match.start() < match.end()
        ]

        if found:
            spans = _merge_spans([*spans, *found])
            shown = _show_spans(text, spans)
    return shown


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Overlapping ranges join, so no part of the text is shown twice; touching ranges stay two marks, as the masking
    writes them."""
    merged: list[tuple[int, int]] = []

    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _show_spans(text: str, spans: list[tuple[int, int]]) -> _ShownText:
    pieces: list[str] = []
    parts: list[_ShownPart] = []
    shown_at = 0
    kept_from = 0

    for start, end in [*spans, (len(text), len(text))]:
        if kept_from < start:
            parts.append(_ShownPart(shown_at, kept_from, start, False))
            pieces.append(text[kept_from:start])
            shown_at += start - kept_from
        if start < end:
            parts.append(_ShownPart(shown_at, start, end, True))
            pieces.append(MASK)
            shown_at += len(MASK)
        kept_from = end
    return _ShownText("".join(pieces), parts, [part.shown_start for part in parts])
