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
from collections.abc import Callable, Iterator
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
_STARTED_BRIEF_PREFIXES = ("[STARTED BY SESSION ", "[STARTED AS TOP-LEVEL BY SESSION ")
_PASTED_BLOCK = re.compile(r"<pasted_content((?:\s[^>]*)?)>([\s\S]*)</pasted_content\1>")
_PASTED_TAG = "<pasted_content"
_ORCA_NOTICE = r"You have \d+ orchestration messages?\. Run `orca orchestration check --terminal [^`\s]+`\."
_USAGE_RESET_NOTICE = r"Your claude\.ai usage limit has reset\. Continue the task you were working on when the limit was reached; do not repeat work that is already complete\."
_PROGRAM_NOTICES = re.compile(rf"(?:(?:{_ORCA_NOTICE}|{_USAGE_RESET_NOTICE})\s*)+")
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
_MASK = "[masked]"
_STRONG_WORDS = (
    r"password|passwd|passphrase|비밀번호|비번|암호|비밀값|비밀\s?키|접속\s?키|인증\s?번호|인증\s?코드|인증\s?토큰"
)
_SHORT_WORDS = r"pwd|otp"
_LONG_WEAK_WORDS = r"secret|token|api[_ -]?key|access[_ -]?key|client[_ -]?secret|private[_ -]?key|authorization|토큰"
_WEAK_WORDS = rf"{_LONG_WEAK_WORDS}|{_SHORT_WORDS}"
_SECRET_WORDS = rf"{_STRONG_WORDS}|{_WEAK_WORDS}"
_SECRET_QUESTION = re.compile(rf"(?i)(?:{_SECRET_WORDS})")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{6,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat|glpat|xox[abpors])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
)
_LONG_SECRET_PATTERNS = (
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
)
_LABEL_GROUP = "label"
_WORD_GROUP = "word"
_VALUE_WORD_GROUP = "value_word"
_VALUE_GROUP = "value"
_QUOTES = "\"'`"
# A backtick ends a value as Markdown inline code does (`password=X`, `X`로), unless a Latin letter or digit follows it
# inside the value (abc`123), as the earlier rule masked.
_VALUE_CHARACTERS = rf"(?:[^\s{_QUOTES},]|`(?=[A-Za-z0-9]))"
_KOREAN_VALUE_WORDS = r"값|키|번호|코드"
_KOREAN_PARTICLES = r"으로|로|은|는|이|가|을|를|도|만"
_SPACED_PARTICLES = r"으로|로|은|는|이|가|을|를"
_LABEL_ASSIGNMENT_PATTERN = re.compile(
    rf"(?i)(?P<{_LABEL_GROUP}>(?:{_SECRET_WORDS})[A-Za-z0-9_.가-힣-]{{0,80}}(?:[ \t]?(?:{_KOREAN_VALUE_WORDS}))?"
    rf"[{_QUOTES}]?\s*[:=]\s*(?:[{_QUOTES}]\s*)?)"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTERS}+)"
)
_NESTED_NAME_CHARACTERS = re.compile(r"[A-Za-z0-9가-힣_.-]+")
_NESTED_LABEL_WORD = re.compile(rf"(?i:{_SECRET_WORDS})")
_NESTED_LABEL_COLON = re.compile(rf"[{_QUOTES}]?:")
_NEXT_WORD = re.compile(r"\s*\S")
_COLON = ":"
_LABEL_PARTICLE_PATTERN = re.compile(
    rf"(?i)(?P<{_LABEL_GROUP}>(?P<{_WORD_GROUP}>{_SECRET_WORDS})s?(?P<{_VALUE_WORD_GROUP}>[ \t]?값)?"
    rf"[{_QUOTES}]?(?:[ \t](?:{_SPACED_PARTICLES})(?=[ \t])|(?:{_KOREAN_PARTICLES}))[{_QUOTES}]?\s*(?:[{_QUOTES}]\s*)?)"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTERS}+)"
)
_SPACED_SHORT_WORDS = (
    r"(?:(?:(?<![A-Za-z])[tThH]?|(?-i:(?<=[a-z0-9])(?=[A-Z]))|(?-i:(?<=[A-Z])(?=OTP)))(?i:otp)|(?i:pwd))"
)
_LABEL_SPACE_PATTERN = re.compile(
    rf"(?i)(?P<{_LABEL_GROUP}>(?P<{_WORD_GROUP}>{_STRONG_WORDS}|{_LONG_WEAK_WORDS}|{_SPACED_SHORT_WORDS})s?"
    rf"(?P<{_VALUE_WORD_GROUP}>[ \t]?값)?"
    rf"(?:[{_QUOTES}]?(?![A-Za-z])\s+(?:[{_QUOTES}]\s*)?|[{_QUOTES}]{{1,2}}(?!s(?![A-Za-z0-9]))))"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTERS}+)"
)
_LABEL_GLUED_PATTERN = re.compile(
    rf"(?P<{_LABEL_GROUP}>(?P<{_WORD_GROUP}>(?i:{_STRONG_WORDS}|{_LONG_WEAK_WORDS})"
    rf"|(?:(?<![A-Za-z])|(?<=[a-z0-9])(?=[A-Z]))(?i:{_SHORT_WORDS})|(?i:{_SHORT_WORDS})(?![A-Za-z]))"
    rf"(?P<{_VALUE_WORD_GROUP}>[ \t]?값)?)(?!(?:{_KOREAN_PARTICLES}))"
    rf"(?P<{_VALUE_GROUP}>[^\s{_QUOTES},:=]+)(?![^\s{_QUOTES},:=])"
)
_ASSIGNMENT_AFTER = re.compile(r"[ \t]*[:=]")
_ORDINARY_KOREAN_NOUNS = (
    "파일|관리자|관리|사용자|사용|변경|저장|입력|대화|감시|처리|직접|검사|보호|함께|단어|도움말|필요|필수|노출|"
    "명령|정책|규칙|출력|폴더|로그인|도구|생성|문구|인증|자체|문장|다음|기록|재설정|설정|확인|분실|만료|길이|"
    "조건|형식|유출|공유|전달|요구|화면|목록|대신|복잡도|강도|힌트|초기화|가리기|가림|읽기|넣기|찾기|바꾸기|"
    "옮기기|만들기|정하기|보내기|받기|쓰기|이름표|질문|교훈|항목|필드|오류|실패|검증|값"
)
_ORDINARY_KOREAN_ENDINGS = (
    "에서|에게|으로|까지|부터|처럼|보다|이나|이랑|하고|하다|한다|했다|하면|하는|하려면|하려고|해야|해서|하기|"
    "하지|합니다|했습니다|해요|하세요|됩니다|됐다|되다|된다|되면|되는|이다|입니다|이에요|예요|이라|이고|이며|"
    "인데|이면|이죠|할까요|될까요|합니까|됩니까|입니까|인가요|인지|하는지|되는지|했는지|됐는지|했던|됐던|하던|되던|"
    "였습니다|이었습니다|였다|이었다|은|는|이|가|을|를|도|만|의|에|로|와|과|나|랑|한|할|해|함|했|된|됨|될|돼"
)
_ORDINARY_KOREAN_FORM = re.compile(
    rf"(?:{_ORDINARY_KOREAN_NOUNS})(?:(?:{_ORDINARY_KOREAN_ENDINGS})(?:은|는|도|만|을|를|이|가|요)?)?"
)
_LONE_KOREAN_ENDING = re.compile(rf"(?:{_ORDINARY_KOREAN_ENDINGS})(?:은|는|도|만|을|를|이|가|요)?")
_ORDINARY_KOREAN_WORDS = frozenset(
    "바꾸면 바꿨다 바꿀 바꿔 바꿔야 바꾼 바꾸고 바꾼다 바뀌면 바뀌었다 없음 없이 없는 없다 없으면 "
    "없습니다 없어 없고 넣고 넣은 넣는 넣어 넣을 넣는다 맞지 맞는 맞으면 맞다 틀리면 틀렸다 틀린 틀려 "
    "잊었다 잊으면 잊은 모르면 모른다 모르는 같은 같이 같다 있는 있으면 있다 있음 있고 오지 온다 "
    "오면 받는 받으면 보낸다 쓰는 쓴다 묻는 남지 남는 남기지 섞일 섞인 달라질 다르면 가리지 "
    "가린 가려 가린다 가려진 읽는 읽어 정한다 만든다 찾는 아닙니다 아니다 아니면 아닌 등 칸 창 탭 든 "
    "그대로 바꿀까요 넣을까요 있는지 없는지 맞는지".split()
)
_ORDINARY_ENGLISH_AFTER_STRONG = frozenset(
    "an the is are was were be for to of in on at by as and or with from that this it not no must "
    "should will can may manager managers policy policies rule rules reset change changed "
    "changes field fields prompt prompts required protected protection hash hashes input login file files "
    "store stored storage auth authentication strength length expiry expired leak leaks leaked hint hints "
    "entry screen dialog question questions label labels value values check checks error errors".split()
)
_GLUED_ENGLISH_ENDINGS = frozenset({"s", "es", "less"})
_ENCRYPTION_FORM = re.compile(
    rf"화(?:(?:{_ORDINARY_KOREAN_ENDINGS})(?:은|는|도|만|을|를|이|가|요)?|\d+(?:[.~-]\d+)?(?:단계|자리|번|가지|종류))?"
)
_SENTENCE_MARKS = ".,?:;"
_KEY_JOINERS = "_.-"
_KEY_NUMBER_MAX_LENGTH = 2
_KOREAN_VALUE_WORD = re.compile(rf"(?:{_KOREAN_VALUE_WORDS})")
_PASSWORD_MARKS = "!@#$%^&+=~"
_PROSE_WRAPPERS = (("(", ")"), ("*", "*"), ("`", "`"))
_NAME_JOINER_CHARACTERS = "-_/.#"
_NAME_JOINERS = re.compile(rf"[{re.escape(_NAME_JOINER_CHARACTERS)}]+")
_FILE_NAME_END = re.compile(r"(?i)\.(?:md|py|txt|json|ya?ml|sh|js|ts|tsx|html|css|csv|log|toml)(?:#L\d+)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MIXED_SEGMENT_MIN_LENGTH = 6
_NAME_CONTINUATION = re.compile(r"[sS]?[-_/.#\]]")
_PLURAL_MARK = "s"
_ENCRYPTION_LABEL = "암호"
_POSSESSIVE_QUOTE = "'"
_IDENTIFIER_JOINERS = "_-"
_TOKEN_QUALIFIER_JOINERS = "_-."
_TOKEN_QUALIFIER = re.compile(
    r"(?:\b[A-Z]{2,}|보안|세션|접근|액세스|갱신|리프레시|로그인|접속|일회용|임시|개인용?)[ \t]$"
)
_SECRET_WORD = re.compile(
    rf"(?i){_STRONG_WORDS}|{_LONG_WEAK_WORDS}|{_SPACED_SHORT_WORDS}|(?i:{_SHORT_WORDS})(?![A-Za-z])"
)
_MOST_INNER_LABELS_READ = 16
_QUALIFIER_WINDOW = 12
_STRONG_LABEL = re.compile(rf"(?i)(?:{_STRONG_WORDS})")
_KOREAN_TEXT = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ]")
_DIGIT = re.compile(r"\d")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_KOREAN_TAIL = re.compile(r"(?<=[^가-힣ㄱ-ㅎㅏ-ㅣ])[가-힣ㄱ-ㅎㅏ-ㅣ]+$")
_BARE_NUMBER_SECRET_MIN_LENGTH = 6
_LONGEST_PROSE_VALUE = 128
_KOREAN_COUNTER_VALUE = re.compile(
    r"\d+(?:[.~-]\d+)?(?:번째|번|배|단계|자리|자|개|회|분|초|시간|일|주|개월|달|년|차|종류|가지)"
)
_MARKDOWN_LINK_VALUE = re.compile(r"\[[^\]\s]+\]\([^)\s]+\)")
_VALUE_ENDING = re.compile(
    r"(?:였습니다|이었습니다|였어요|이었어요|였는데|이었는데|이었다|였다|이죠|죠|네요|군요|"
    r"입니다|입니까|이에요|예요|이라서|라서|이라고|라고|이라|이고|이며|인데요|인데|이면|"
    r"으로|에서|까지|부터|처럼|이나|하고|을|를|이|가|은|는|에|의|로|과|와|도|만|요|씩|면)$"
)
_COUNTED_LABELS = ("token", "토큰")
_COUNT_VALUE = re.compile(r"(?P<prefix>[~≈<>≤≥])?\d[\d._]*(?P<unit>[kKmM]|만|천)?%?")
_COUNT_PREFIX_GROUP = "prefix"
_COUNT_UNIT_GROUP = "unit"
_COUNT_PARTICLES = frozenset({"을", "를", "까지", "부터", "씩", "만", "도", "으로", "에서", "에", "이", "가", "이면"})
_OBJECT_PARTICLES = ("을", "를")
_QUANTITY_PARTICLES = frozenset({"을", "를", "까지", "부터", "씩"})
_PERCENT = "%"
_LEADING_PUNCTUATION = "([*~"
_TRAILING_PUNCTUATION = ".;:!?)]*~"
_SPACED_VALUE_MIN_LENGTH = 16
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


def mask_secrets(text: str) -> str:
    """Mask secret shapes, then the value written after a secret's label: any value after `:` or `=`; after a
    password's or a code's label (or a label with 값), any value, spaced or glued, but a word of a short closed list of
    ordinary prose (변경, 입력, 관리자, passwordless), since passwords never belong in these logs; after a weaker label
    (token, secret, api key, pwd, otp) only a value with a digit, a symbol, or 16 characters, or a glued word with a
    digit or a secret's shape. Prose after weaker labels, Korean counters (2단계, 8자리입니다), Markdown links, code
    such as dict["password"].strip(), file names, and token counts stay, since masking every word after a label hid
    lesson conditions such as "토큰 사용량을" (second-brain weekly run, two Gemini reviews, and the settings master's
    decision, 2026-12-21 and 12-22)."""
    masked = text

    for pattern in _SECRET_PATTERNS:
        masked = pattern.sub(_MASK, masked)
    masked = _mask_label_values(_LABEL_ASSIGNMENT_PATTERN, masked, _find_assignment_suffix)
    masked = _mask_label_values(_LABEL_PARTICLE_PATTERN, masked, _find_value_suffix)
    masked = _mask_label_values(_LABEL_SPACE_PATTERN, masked, _find_value_suffix)
    masked = _mask_label_values(_LABEL_GLUED_PATTERN, masked, _find_glued_suffix)
    for pattern in _LONG_SECRET_PATTERNS:
        masked = pattern.sub(_MASK, masked)
    return masked


def _mask_label_values(pattern: re.Pattern[str], text: str, find_suffix: Callable[[re.Match[str]], str | None]) -> str:
    """When the word after a label is prose, the search goes on right after the label, so a label inside or right
    after that word (token password X, 토큰과password1234) is still read; past a prose word longer than any prose
    word, from the label _find_last_label_start picks, so a long run of labels (토큰은토큰은…) is read a bounded
    number of times rather than once per label."""
    pieces: list[str] = []
    cursor = 0
    found = pattern.search(text, cursor)

    while found is not None:
        suffix = find_suffix(found)

        if suffix is not None:
            pieces.extend((text[cursor : found.start()], found.group(_LABEL_GROUP), _MASK, suffix))
            cursor = found.end()
        elif len(found.group(_VALUE_GROUP)) > _LONGEST_PROSE_VALUE:
            resume = _find_last_label_start(found)
            pieces.append(text[cursor:resume])
            cursor = resume
        else:
            pieces.append(text[cursor : found.end(_LABEL_GROUP)])
            cursor = found.end(_LABEL_GROUP)
        found = pattern.search(text, cursor)
    pieces.append(text[cursor:])
    return "".join(pieces)


def _find_last_label_start(found: re.Match[str]) -> int:
    """Where to read on inside a long prose word: its first inner label when it holds a few, so no label in the
    middle is skipped (토큰은 가가…;비밀번호는hunter2;rootpath), and its last label when it repeats many
    (토큰은토큰은…), so each long word is read a bounded number of times; the word's end when it holds none."""
    inner_starts = [
        inner.start() for inner in _SECRET_WORD.finditer(found.string, found.start(_VALUE_GROUP), found.end())
    ]

    if not inner_starts:
        return found.end()
    elif len(inner_starts) <= _MOST_INNER_LABELS_READ:
        return inner_starts[0]
    else:
        return inner_starts[-1]


def _find_assignment_suffix(found: re.Match[str]) -> str | None:
    """Any value after a colon or an equals sign is masked, unless it is the next label of a nested list
    (Passwords:\n  password1: X, secrets: "api_key": X), whose own value is masked when the search reaches it."""
    if _is_nested_label(found):
        return None
    else:
        return ""


def _is_nested_label(found: re.Match[str]) -> bool:
    """A name holding a label, closed by a colon (never an equals sign) and followed by a word, is a nested label;
    hunter2Pwd= and abc-token= read as values."""
    value = found.group(_VALUE_GROUP)
    closing = _NESTED_LABEL_COLON.match(found.string, found.end())

    if value.endswith(_COLON):
        name, next_start = value[: -len(_COLON)], found.end()
    elif closing is not None:
        name, next_start = value, closing.end()
    else:
        return False
    is_label_name = _NESTED_NAME_CHARACTERS.fullmatch(name) is not None and _NESTED_LABEL_WORD.search(name) is not None

    return is_label_name and _NEXT_WORD.match(found.string, next_start) is not None


def _find_value_suffix(found: re.Match[str]) -> str | None:
    """The text to keep after the masked value, or None when the word after the label is prose, a quote closing a
    quoted label (dict["password"].strip()), or a plural possessive (passwords' strength). Letter-only values under
    16 characters and Korean words after a weaker label stay, so names (Claude, GitHub) survive; after a password's
    label only words of a short closed list (변경, 바꾸면, 관리자) stay."""
    if _is_closing_label_quote(found) or _is_plural_possessive(found):
        return None
    elif _is_quoted_strong_value(found):
        return _find_strong_value_suffix(found.group(_VALUE_GROUP))
    elif _is_strong_label(found):
        name_end = found.end(_VALUE_WORD_GROUP) if found.group(_VALUE_WORD_GROUP) else found.end(_WORD_GROUP)
        separator = found.string[name_end : found.start(_VALUE_GROUP)]
        return _find_strong_suffix(found, is_glued=not any(character.isspace() for character in separator))
    else:
        return _find_secret_suffix(found, _is_secret_value)


def _find_glued_suffix(found: re.Match[str]) -> str | None:
    """A word glued to a password's label is masked unless it is an ending or a listed word (passwords, 비밀번호에서,
    비밀번호변경); a word glued to a weaker label only when it holds a digit or a secret's shape (token123), since
    glued letters are mostly the rest of a word (tokens, 토큰수). A name that goes on after a joiner stays when it reads
    as a name (see _is_secret_name); 암호화 with an ending and the name before an assignment stay too."""
    raw_value = found.group(_VALUE_GROUP)
    is_name = _NAME_CONTINUATION.match(raw_value) is not None and not _is_secret_name(found, raw_value)
    is_encryption = found.group(_WORD_GROUP) == _ENCRYPTION_LABEL and _ENCRYPTION_FORM.fullmatch(raw_value) is not None
    is_assignment_name = _ASSIGNMENT_AFTER.match(found.string, found.end()) is not None and _is_key_name(
        found, raw_value
    )

    if is_name or is_encryption or is_assignment_name:
        return None
    elif _is_strong_label(found):
        return _find_strong_suffix(found, is_glued=True)
    else:
        return _find_secret_suffix(found, _is_glued_secret)


def _is_key_name(found: re.Match[str], raw_value: str) -> bool:
    """The rest of a key's name before `=` or `:` (DB_PASSWORD_PROD=, password1=, passwordHash:); after a password's
    label only a joined name, a short number, or a listed word, so passwordhunter2= reads as a value."""
    is_short_number = raw_value.isdigit() and len(raw_value) <= _KEY_NUMBER_MAX_LENGTH
    is_value_word = _KOREAN_VALUE_WORD.fullmatch(raw_value) is not None
    word = raw_value.lower()
    is_listed = _is_ordinary_after_strong(word, is_glued=False) or _is_ordinary_after_strong(word, is_glued=True)

    return not _is_strong_label(found) or raw_value[:1] in _KEY_JOINERS or is_short_number or is_value_word or is_listed


def _is_secret_name(found: re.Match[str], raw_value: str) -> bool:
    """Whether a name joined to a label (token-budget-2026-12-21, password-reset) hides a secret. Every segment is
    read, after sentence marks, Korean endings, and a file extension come off. After a password's label a name stays
    only when every segment is a listed ordinary word, or a number in a dated name (password-reset.md,
    [[비밀번호-교훈-2026-12-21]]); after a weaker label a long number (token-482913), a long mix of letters and digits
    (secret_v2_9fj2k3l4m5), or a known secret prefix (token_ghp_…) is a secret."""
    trimmed = raw_value.rstrip(_TRAILING_PUNCTUATION)
    ending = _VALUE_ENDING.search(trimmed)
    name = trimmed[: ending.start()] if ending is not None and ending.start() > 0 else trimmed
    name = name[1:] if name[:1].lower() == _PLURAL_MARK else name
    segments = [segment for segment in _NAME_JOINERS.split(name) if segment]
    has_symbol = any(not character.isalnum() for segment in segments for character in segment)

    if _is_strong_label(found):
        stem = _FILE_NAME_END.sub("", name)
        has_date = _DATE.search(stem) is not None
        stem_segments = [segment for segment in _NAME_JOINERS.split(stem) if segment]
        is_listed = all(
            _is_ordinary_after_strong(segment, is_glued=False) or (segment.isdigit() and has_date)
            for segment in stem_segments
        )
        return has_symbol or not is_listed
    else:
        is_long_number = any(
            segment.isdigit() and len(segment) >= _BARE_NUMBER_SECRET_MIN_LENGTH for segment in segments
        )
        is_long_mix = any(
            len(segment) >= _MIXED_SEGMENT_MIN_LENGTH
            and _DIGIT.search(segment) is not None
            and _LATIN_LETTER.search(segment) is not None
            for segment in segments
        )
        has_secret_prefix = any(pattern.search(name.lstrip(_NAME_JOINER_CHARACTERS)) for pattern in _SECRET_PATTERNS)
        return is_long_number or is_long_mix or has_secret_prefix


def _find_strong_suffix(found: re.Match[str], is_glued: bool) -> str | None:
    """After a password's label every word is a value but a listed ordinary word, a Korean counter, or a link."""
    raw_value = found.group(_VALUE_GROUP)
    stem, _suffix, core = _split_value(raw_value)
    word = _unwrap_word(raw_value)

    if _is_plain_strong_mention(raw_value, stem, core) or _is_ordinary_after_strong(word, is_glued):
        return None
    else:
        return _find_strong_value_suffix(raw_value)


def _unwrap_word(raw_value: str) -> str:
    """The word without sentence marks after it and without matching wrappers around it ((변경), **변경**); an
    unmatched mark stays, so it reads as part of a secret (*manager, 변경))."""
    word = raw_value.rstrip(_SENTENCE_MARKS)
    is_wrapped = True

    while is_wrapped:
        is_wrapped = len(word) >= 2 and any(
            word.startswith(opener) and word.endswith(closer) for opener, closer in _PROSE_WRAPPERS
        )
        word = word[1:-1] if is_wrapped else word
    return word


def _find_strong_value_suffix(raw_value: str) -> str:
    """A value with a Latin letter or a digit keeps its ending (hunter2로 keeps 로); any other value is masked whole,
    since its last syllable may be part of the secret (호랑이, 사과)."""
    if _LATIN_LETTER.search(raw_value) is None and _DIGIT.search(raw_value) is None:
        return ""
    else:
        return _split_value(raw_value)[1]


def _find_secret_suffix(found: re.Match[str], is_secret: Callable[[str], bool]) -> str | None:
    """Mask the word after the label whole when it is a secret, keeping its ending (hunter2로 keeps 로, hunter2입니다
    keeps 입니다); otherwise mask only a Latin head or a long number before other Korean text (1234사과나무)."""
    raw_value = found.group(_VALUE_GROUP)
    stem, suffix, core = _split_value(raw_value)

    if _is_plain_mention(raw_value, stem, core) or _is_token_count(found, core, suffix):
        return None
    elif is_secret(core):
        return suffix
    else:
        return _find_korean_tail_suffix(found, stem, suffix, is_secret)


def _find_korean_tail_suffix(
    found: re.Match[str], stem: str, suffix: str, is_secret: Callable[[str], bool]
) -> str | None:
    tail = _KOREAN_TAIL.search(stem)

    if tail is None:
        return None
    else:
        head = stem[: tail.start()].lstrip(_LEADING_PUNCTUATION).rstrip(_TRAILING_PUNCTUATION)
        is_secret_head = (
            any(character.isalnum() for character in head)
            and (_LATIN_LETTER.search(head) is not None or len(head) >= _BARE_NUMBER_SECRET_MIN_LENGTH)
            and is_secret(head)
            and not _is_token_count(found, head, tail.group())
        )
        return tail.group() + suffix if is_secret_head else None


def _is_strong_label(found: re.Match[str]) -> bool:
    """A password's or a code's label, or any label followed by 값 (토큰 값은 X), names a value outright."""
    return _STRONG_LABEL.fullmatch(found.group(_WORD_GROUP)) is not None or bool(found.group(_VALUE_WORD_GROUP))


def _is_closing_label_quote(found: re.Match[str]) -> bool:
    name_end = found.end(_VALUE_WORD_GROUP) if found.group(_VALUE_WORD_GROUP) else found.end(_WORD_GROUP)
    separator = found.string[name_end : found.end(_LABEL_GROUP)]
    quote = separator[1:] if separator[:1].lower() == _PLURAL_MARK else separator

    return len(quote) == 1 and quote in _QUOTES and _read_before_name(found) == quote


def _is_plural_possessive(found: re.Match[str]) -> bool:
    separator = found.string[found.end(_WORD_GROUP) : found.end(_LABEL_GROUP)]

    return (
        separator[:2].lower() == _PLURAL_MARK + _POSSESSIVE_QUOTE
        and separator[2:3].isspace()
        and _read_before_name(found) != _POSSESSIVE_QUOTE
    )


def _is_quoted_strong_value(found: re.Match[str]) -> bool:
    """A value between matching quotes after a password's label (비밀번호는 '무궁화삼천리') is a value even when it is
    a Korean word."""
    label = found.group(_LABEL_GROUP).rstrip()
    after = found.string[found.end() : found.end() + 1]

    return _is_strong_label(found) and label[-1:] in _QUOTES and after == label[-1:]


def _read_before_name(found: re.Match[str]) -> str:
    """The character before the identifier that holds the label, so the quote opening "password" in
    dict["password"] is found."""
    index = found.start(_WORD_GROUP)

    while index > 0 and (found.string[index - 1].isalnum() or found.string[index - 1] in _IDENTIFIER_JOINERS):
        index -= 1
    return found.string[index - 1 : index]


def _split_value(raw_value: str) -> tuple[str, str, str]:
    """The value without its particle or copula, that ending with any sentence mark after it (hunter2입니다. keeps
    입니다.), and the value without surrounding punctuation. A value with no ending is masked with its last mark, which
    can be part of a password (hunter2!)."""
    trimmed = raw_value.rstrip(_TRAILING_PUNCTUATION)
    ending = _VALUE_ENDING.search(trimmed)
    split = ending.start() if ending is not None and ending.start() > 0 else len(raw_value)
    stem = raw_value[:split]

    return stem, raw_value[split:], stem.lstrip(_LEADING_PUNCTUATION).rstrip(_TRAILING_PUNCTUATION)


def _is_plain_mention(raw_value: str, stem: str, core: str) -> bool:
    return (
        stem == _MASK
        or _MARKDOWN_LINK_VALUE.fullmatch(raw_value) is not None
        or not any(character.isalnum() for character in core)
        or _KOREAN_COUNTER_VALUE.fullmatch(core) is not None
    )


def _is_plain_strong_mention(raw_value: str, stem: str, core: str) -> bool:
    """After a password's label a value of marks only is prose (a dash, an arrow, a bracket) unless it holds a mark
    that passwords use (password-!@#$%)."""
    is_marks_only = not any(character.isalnum() for character in core)
    has_password_mark = any(character in _PASSWORD_MARKS for character in raw_value)

    return _is_plain_mention(raw_value, stem, core) and not (is_marks_only and has_password_mark)


def _is_secret_value(core: str) -> bool:
    if _KOREAN_TEXT.search(core) is not None:
        return False
    else:
        return any(character.isdigit() or not character.isalnum() for character in core) or (
            len(core) >= _SPACED_VALUE_MIN_LENGTH
        )


def _is_glued_secret(core: str) -> bool:
    has_secret_mark = _DIGIT.search(core) is not None or any(
        pattern.search(core.lstrip(_NAME_JOINER_CHARACTERS)) for pattern in (*_SECRET_PATTERNS, *_LONG_SECRET_PATTERNS)
    )

    return has_secret_mark and _KOREAN_TEXT.search(core) is None


def _is_ordinary_after_strong(word: str, is_glued: bool) -> bool:
    """A password's label hides any value after it except a whole word from a short closed list of what follows such
    a label in prose, drawn from the question log and the notes: a listed Korean word (없음, 바꾸면) or noun with a
    known ending (변경을, 입력한다, 관리자에, 비밀번호변경 when glued), a listed English word when spaced (manager,
    reset), and, glued, a Korean ending (비밀번호에서) or an English one (passwords, passwordless). Any symbol, digit,
    or other word reads as a secret."""
    if any(not character.isalnum() for character in word):
        return False
    elif _KOREAN_TEXT.search(word) is not None:
        is_lone_ending = is_glued and _LONE_KOREAN_ENDING.fullmatch(word) is not None
        return word in _ORDINARY_KOREAN_WORDS or _ORDINARY_KOREAN_FORM.fullmatch(word) is not None or is_lone_ending
    elif is_glued:
        return word.lower() in _GLUED_ENGLISH_ENDINGS
    else:
        return word.lower() in _ORDINARY_ENGLISH_AFTER_STRONG


def _is_token_count(found: re.Match[str], core: str, ending: str) -> bool:
    """A short number after a bare token label counts tokens when it reads as a count: after "tokens", with a unit or
    a sign (200k, 30%, ~1500), or before a quantity particle (150000을, 150000까지); when the label itself has no
    particle, also before a subject or place particle (토큰 150000으로 제한, 토큰 150000이 넘으면). A qualified label
    (MFA token, 보안 토큰, auth.token, access_token) or 값 names a secret, so "토큰은 482913입니다", "토큰은 482913이
    맞다", and "MFA token 482913을" stay masked."""
    word_start = found.start(_WORD_GROUP)
    word_end = found.end(_WORD_GROUP)
    before = found.string[word_start - 1 : word_start]
    is_plural = found.string[word_end : word_end + 1].lower() == _PLURAL_MARK
    is_qualified = (
        before.isalnum()
        or (before != "" and before in _TOKEN_QUALIFIER_JOINERS)
        or _TOKEN_QUALIFIER.search(found.string[max(0, word_start - _QUALIFIER_WINDOW) : word_start]) is not None
    )
    is_bare_token = (
        found.group(_WORD_GROUP).lower() in _COUNTED_LABELS and not is_qualified and not found.group(_VALUE_WORD_GROUP)
    )
    label_has_particle = _KOREAN_TEXT.search(found.string, word_end, found.end(_LABEL_GROUP)) is not None
    count_particles = _QUANTITY_PARTICLES if label_has_particle else _COUNT_PARTICLES
    plain_ending = ending.rstrip(_TRAILING_PUNCTUATION)
    count = _COUNT_VALUE.fullmatch(core) if len(core) < _SPACED_VALUE_MIN_LENGTH else None
    reads_as_count = count is not None and (
        is_plural
        or plain_ending in count_particles
        or plain_ending.startswith(_OBJECT_PARTICLES)
        or count.group(_COUNT_UNIT_GROUP) is not None
        or count.group(_COUNT_PREFIX_GROUP) is not None
        or core.endswith(_PERCENT)
    )

    return is_bare_token and reads_as_count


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


def is_turn_input(text: str) -> bool:
    """Whether an input opens a turn of its own: notices folded into a running turn do not, pasted text does."""
    stripped = text.lstrip()

    return bool(stripped) and (stripped.startswith(_PASTED_PREFIX) or not stripped.startswith(_MACHINE_PREFIXES))


def is_human_text(text: str) -> bool:
    """Whether an input holds the user's own words. Another program's notice typed into the terminal, or a started
    brief pasted alone, reaches a hook just like typing, so only their whole known text tells them apart."""
    stripped = text.strip()

    return is_turn_input(stripped) and not _is_program_input(stripped)


def _is_program_input(text: str) -> bool:
    pasted = _PASTED_BLOCK.fullmatch(text)
    inner = pasted.group(2).strip() if pasted else ""
    is_lone_brief = inner.startswith(_STARTED_BRIEF_PREFIXES) and _PASTED_TAG not in inner

    return _PROGRAM_NOTICES.fullmatch(text) is not None or is_lone_brief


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

            if (
                entry.get(_KIND) == KIND_INPUT
                and questions
                and all(isinstance(item, dict) for item in questions)
                and is_human_text(str(entry.get(_TEXT, "")))
            ):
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
