"""Judge which values in a text are secrets, and mask them: a tool's result, a command line a hook quotes, and the
content of a settings file. The secret read guard, the masked reader, the bypass guard, and the shell command parser
share these rules, so a file or a value one of them counts as secret counts for all (plan-secret-mask-v2, 2026-12-01).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from typing import Any, NamedTuple

from secret_files import API_KEY_KIND, is_secret_variable_name

MASK_PREFIX = "<masked"
# A mark holds no "<", so a run of mark openings without an end is read once, not once from each opening (2026-12-23).
MASK_MARK_PATTERN = re.compile(re.escape(MASK_PREFIX) + r"[^<>\n]*>")
_KNOWN_VALUE_KIND = "known value"
_FINGERPRINT_MIN_LENGTH = 20
_TEXT_VALUE_MIN_LENGTH = 4
_TYPED_VALUE_MIN_LENGTH = 6
_TEXT_ENCODING = "utf-8"
# A value read from JSON or kept from bytes that are not UTF-8 can hold half of a character pair, which hashes as is.
_UNPAIRED_SURROGATES = "surrogatepass"
_JSON_STARTS = ("{", "[")
_IMAGE_TYPE = "image"
_TYPE_KEY = "type"
_STRUCTURE_KEYS = frozenset({_TYPE_KEY, "mode"})
_STRUCTURE_VALUE_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_IMAGE_SOURCE_KEY = "source"
MAX_NESTING = 64
DEEP_MASK = f"{MASK_PREFIX} nested too deep to check>"
TOO_DEEP_KIND = "JSON nested too deep to check"
# A conversation record line too deep to read is written as an entry the readers skip, holding only the mark.
_RECORD_TYPE_KEY = "type"
_LEFT_OUT_TYPE = "left-out"
_LEFT_OUT_REASON_KEY = "reason"
_SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "passphrase",
        "secret",
        "secrets",
        "token",
        "tokens",
        "credential",
        "credentials",
        "apikey",
        "privatekey",
        "auth",
        "authorization",
        "cookie",
        "cookies",
        "bearer",
        "jwt",
        "otp",
    }
)
_KEY_QUALIFIERS = frozenset(
    {
        "api",
        "access",
        "secret",
        "private",
        "signing",
        "encryption",
        "master",
        "client",
        "auth",
        "session",
        "license",
        "account",
        "service",
        "deploy",
        "webhook",
    }
)
_KEY_WORD = "key"
_JOINED_KEY_WORDS = ("apikey", "privatekey")
_TOKEN_WORDS = frozenset({"token", "tokens"})
_COUNT_WORDS = frozenset(
    {
        "input",
        "output",
        "max",
        "min",
        "total",
        "cache",
        "limit",
        "usage",
        "budget",
        "estimate",
        "prompt",
        "completion",
        "creation",
        "read",
        "num",
        "remaining",
        "per",
        "count",
        "used",
        "spent",
        "cost",
        "rate",
        "window",
        "reset",
        "tokens",
    }
)
_METADATA_WORDS = frozenset(
    {
        "header",
        "name",
        "path",
        "file",
        "env",
        "var",
        "variable",
        "field",
        "url",
        "uri",
        "endpoint",
        "type",
        "kind",
        "expires",
        "expiry",
        "expiration",
        "created",
        "updated",
        "ttl",
        "length",
        "len",
        "prefix",
        "suffix",
        "hash",
        "digest",
        "fingerprint",
        "sha",
        "id",
        "ids",
        "source",
        "storage",
        "store",
        "location",
        "dir",
        "format",
        "mode",
        "scope",
        "scopes",
        "label",
        "description",
        "hint",
        "help",
        "required",
        "enabled",
        "present",
        "set",
        "status",
        "policy",
        "rule",
        "rules",
        "pattern",
        "regex",
        "color",
        "colour",
        "font",
        "size",
        "spacing",
        "radius",
        "shadow",
        "opacity",
        "weight",
        "width",
        "height",
        "border",
        "background",
        "ms",
        "buffer",
        "seconds",
        "sec",
        "timeout",
        "interval",
        "date",
        "time",
        "at",
        "needs",
        "noticed",
        "shown",
        "seen",
        "dismissed",
        "prompted",
        "collection",
        "variables",
        "unique",
        "constraint",
        "index",
        "origin",
        "method",
        "provider",
        "scheme",
    }
)
_CONTAINER_WORDS = frozenset({"tokens", "credentials", "secrets", "passwords", "cookies"})
NUMERIC_SECRET_WORDS = frozenset({"password", "passwd", "passphrase", "pin", "otp"})
_SPACED_SECRET_WORDS = frozenset({"password", "passwd", "passphrase"})
_PLACEHOLDER_WORDS = frozenset(
    {
        "",
        "null",
        "none",
        "nil",
        "true",
        "false",
        "changeme",
        "password",
        "secret",
        "token",
        "redacted",
        "masked",
        "placeholder",
        "example",
        "dummy",
        "todo",
        "tbd",
        "undefined",
        "string",
        "required",
        "optional",
        "hidden",
        "bearer",
        "basic",
        "bot",
    }
)
_PLACEHOLDER_STARTS = ("$", "%", "op://", "env:", "<", "{{", "{%")
_PLACEHOLDER_FILL_CHARACTERS = frozenset("*xX.\u2026-_#")
_PLACEHOLDER_PARTS = ("***", "...", "\u2026")
_YOUR_VALUE_STARTS = ("your-", "your_", "your ")
_FIXTURE_STARTS = ("fake", "dummy", "example", "placeholder")
_PLACEHOLDER_BRACKETS = "<>[]{}()"
_NON_RANDOM_STARTS = ("/", "~", "http", ".")
_RANDOM_MIN_LENGTH = 16
_RANDOM_MIN_DISTINCT = 10
_CODE_VALUE_MIN_LENGTH = 6
_SHORT_NUMBER_LENGTH = 6
_SHORT_WORD_LENGTH = 12
_TOKEN_MIN_DISTINCT = 8
_WEB_TOKEN_KIND = "JSON web token"
# A JSON web token is read as a run of its characters and dots found once, then cut into its three parts here, since
# a pattern that tried each part from every "eyJ" went back through a long run once from each (2026-12-23).
_WEB_TOKEN_SEPARATOR = "."
_WEB_TOKEN_START = "eyJ"
_WEB_TOKEN_JOINER = "-"
_WEB_TOKEN_PART_MIN_LENGTH = 8
_WEB_TOKEN_PART_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]{8,}")
_WEB_TOKEN_TAIL_PATTERN = re.compile(r"[A-Za-z0-9_-]{8,}")
_AUTH_VALUE_MIN_LENGTH = 24
_CODE_MARKS = ("{", "}", "(", "`", "<", "?", "&", "\\")
_TIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}|^\d{2}:\d{2}")
_CAMEL_PATTERN = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_KEY_SEPARATOR_PATTERN = re.compile(r"[_.\-\s]")
_TOKEN_PATTERNS = (
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    (API_KEY_KIND, re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("Stripe key", re.compile(r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("Figma token", re.compile(r"\bfigd_[A-Za-z0-9_-]{30,}")),
    (_WEB_TOKEN_KIND, re.compile(r"\beyJ[A-Za-z0-9_.-]{24,}")),
    (
        "private key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    ),
)
_AUTH_SCHEME_KIND = "authorization header"
_AUTH_SCHEME_PATTERN = re.compile(r"\b(?:Bearer|Basic|Token|Bot)\s+(?P<value>[A-Za-z0-9._~+/=:-]{8,})")
_URL_PASSWORD_KIND = "password in an address"
CAPTURE_ADDRESS_KIND = "Figma capture address"
# The identifier and any path, query, or padding after it are ASCII and end at the first character an address cannot
# hold, so a particle written after it in another script, a table's bar, or a sentence's last dot stays outside the
# mask (reviews of the plan and the code, 2026-12-23).
_CAPTURE_ADDRESS_PATTERN = re.compile(
    r"figma\.com/api/mcp/asset/[A-Za-z0-9_~%-]+(?:[./:?&+=]+[A-Za-z0-9_~%-]+)*=*", re.IGNORECASE
)
# The address after "://" is found first and its scheme read backwards from there, so a long run of scheme letters
# without "://" is read once rather than once from each letter, which took 0.3 s on 40,000 characters (2026-12-23).
# The scheme is a lowercase letter starting a word, then letters, digits, "+", ".", or "-", as before.
_URL_PASSWORD_PATTERN = re.compile(r"://[^\s:/@'\"]*:(?P<value>[^\s@/'\"]+)@")
_SCHEME_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789+.-")
_SCHEME_START_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz")
_WORD_CHARACTER_PATTERN = re.compile(r"\w")
_KEY_VALUE_PATTERN = re.compile(
    r"""(?P<key>[A-Za-z_][A-Za-z0-9_.-]{0,60})(?P<close>["']?)(?P<separator>[ \t]*(?::|=>|\+?=)[ \t]*)(?:(?P<quote>["'])(?P<quoted>(?:\\.|(?!(?P=quote))[^\\\n])+)(?P=quote)|(?P<bare>[^\s,;}\]\)]+))"""
)
_KEY_GROUP = "key"
_KEY_RUN_PATTERN = re.compile(r"[A-Za-z0-9_.-]+")
_KEY_START_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_")
_LONGEST_KEY = 61
_CLOSE_GROUP = "close"
_SEPARATOR_GROUP = "separator"
_ASSIGNMENT_SEPARATORS = frozenset({"=", "+="})
_VARIABLE_NAME_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*")
_QUOTED_GROUP = "quoted"
_BARE_GROUP = "bare"
_VALUE_GROUP = "value"
_FIELD_KIND_PREFIX = "field "
_REFERENCE_START = "$"
_JSON_KIND_PREFIX = "JSON field "
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z_.]*(?:\(.*|\[.*)?$")
_WORD_LIKE_PATTERN = re.compile(r"^[A-Za-z]+(?:[-_./:][A-Za-z]+)*$")
_VERSION_PATTERN = re.compile(r"[\^~v]?\d+(?:\.\d+)+(?:[-+][0-9a-z.]+)?")
_PATH_PATTERN = re.compile(r"(?:~|\.{1,2})?(?:/[\w.@+-]+)+/?")
_PATH_SEPARATOR = "/"
_ROOT_PATH_MIN_PARTS = 2
_CODE_WORD_PATTERN = re.compile(r"^[a-z]+[0-9]*[a-z]*$")
_CONSTANT_REFERENCE_PATTERN = re.compile(r"^[A-Z0-9_.]+$")
_SOURCE_FILE_KEY_PATTERN = re.compile(
    r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|md|json|ya?ml|toml|sh|txt|css|html|svelte|vue|go|rs|java|kt|swift|rb|php|c|h|cpp|lock|log|jsonl)$",
    re.IGNORECASE,
)
_LETTER_PATTERN = re.compile(r"[A-Za-z]")
_DIGIT_PATTERN = re.compile(r"[0-9]")
_CONFIG_SUFFIXES = (
    ".env",
    ".ini",
    ".cfg",
    ".conf",
    ".toml",
    ".yaml",
    ".yml",
    ".properties",
    ".json",
    ".token",
    ".key",
    ".pem",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".envrc",
)
_CONFIG_NAMES = frozenset({"credentials", "config"})
_ENV_FILE_START = ".env"
_HIDDEN_NAME_START = "."
_SUFFIX_MARK = "."
_SAMPLE_NAME_PARTS = ("example", "sample", "template", "dist", "default", "schema")
_PACKAGE_MANIFEST_NAMES = frozenset({"package.json", "package-lock.json", "npm-shrinkwrap.json"})
_COMMAND_MAP_KEYS = frozenset({"scripts", "bin"})


class _JsonPlace(Enum):
    """Where a JSON value stands: the whole text or a value inside a map, an item of a list, or a map's entry."""

    VALUE = "value"
    ITEM = "item"
    ENTRY = "entry"


class _JsonTask(NamedTuple):
    place: _JsonPlace
    key: str
    value: Any
    under_container: bool
    path: str


class KeyClass(str, Enum):
    """What a field's name says about its value: a credential, a description of one (its name, length, expiry, or a
    token count), or nothing."""

    SECRET = "secret"
    DESCRIPTIVE = "descriptive"
    PLAIN = "plain"


@dataclass(frozen=True)
class MaskResult:
    text: str
    kinds: tuple[str, ...]


class _Span(NamedTuple):
    start: int
    end: int
    kind: str


def mask_secrets(text: str, known_values: frozenset[str], literal: bool) -> MaskResult:
    """The text with each secret value replaced by its length (and, from 20 characters, a hash prefix), and the kinds
    replaced. In a config file (literal) every value of a secret field counts; elsewhere it must also look like a
    credential, since code constants under secret names were most of the wrong masks measured."""
    return _mask_spans(text, _find_spans(text, known_values, literal))


def mask_command_text(text: str) -> str:
    """A text that quotes a command line, such as a hook's reason, masked as a tool's result is, and with every value
    typed after a secret-looking variable's name masked whatever it looks like, since such a value is someone's own
    rather than a sample's (plan-secret-mask-v2, 2026-12-01), wherever else the text repeats it, as the line may use it
    again (review of the commit, 2026-12-01)."""
    marks = [(found.start(), found.end()) for found in MASK_MARK_PATTERN.finditer(text)]
    typed = [span for span in list_assignment_spans(text) if not _overlaps_mark(span, marks)]
    repeated = frozenset(
        text[span.start : span.end] for span in typed if span.end - span.start >= _TYPED_VALUE_MIN_LENGTH
    )

    return _mask_spans(text, _merge_spans([*_find_spans(text, repeated, False), *typed])).text


def mask_record_text(text: str, known_values: frozenset[str]) -> str:
    """A text kept in a record another reader or vendor gets, such as a review's conversation text, answer, or log:
    secrets masked as in a tool's result, and also design-tool capture addresses, which the design rules treat as
    short-lived secrets (user decision, 2026-11-18). A tool's own result keeps the address, since the session must
    download the capture from it at once."""
    spans = [*_find_spans(text, known_values, False), *_list_capture_spans(text)]

    return _mask_spans(text, _merge_spans(spans)).text


def mask_record_line(line: str, known_values: frozenset[str]) -> str:
    """One JSON line of a conversation record masked as mask_record_text masks text, its strings judged as a tool's
    result is, and kept one valid JSON line, so a reviewer opening a line a conversation text names finds the same
    entry without its secrets (review of the code, 2026-12-07). A line that is not JSON is masked as text. Half of a
    character pair in the line stays in the result as is, so a caller writes it with an error handler such as
    backslashreplace, which keeps the line valid JSON."""
    ending = line[len(line.rstrip("\r\n")) :]

    try:
        entry = json.loads(line)
    except RecursionError:
        return json.dumps({_RECORD_TYPE_KEY: _LEFT_OUT_TYPE, _LEFT_OUT_REASON_KEY: DEEP_MASK}) + ending
    except ValueError:
        return mask_record_text(line, known_values)
    else:
        masked = json.dumps(_mask_structure(entry, known_values, False, 0), ensure_ascii=False)

        return mask_capture_addresses(masked) + ending


def list_record_spans(text: str) -> list[tuple[int, int]]:
    """Where a record written as prose, such as the question log or a mail's title, holds a secret: what a tool's
    result masks, and the design-tool capture addresses, except a value read from the text's JSON that cuts a word,
    which the prose rules judge instead, since "pass" masked inside "password=pass1234" broke the label that masks
    the rest (review of the plan, 2026-12-23)."""
    spans = [
        span
        for span in _list_unmerged_spans(text, frozenset(), False, frozenset())
        if span.kind != _KNOWN_VALUE_KIND or not _cuts_word(text, span)
    ]

    return [(span.start, span.end) for span in _merge_spans([*spans, *_list_capture_spans(text)])]


def _cuts_word(text: str, span: _Span) -> bool:
    is_cut_start = span.start > 0 and _is_word_pair(text[span.start - 1 : span.start + 1])
    is_cut_end = span.end < len(text) and _is_word_pair(text[span.end - 1 : span.end + 1])

    return is_cut_start or is_cut_end


def _is_word_pair(pair: str) -> bool:
    """Two word characters of one script: "pass" cuts password, but hunter2 is whole before a Korean particle
    (hunter2로), which no ASCII value continues into (review of the code, 2026-12-23)."""
    is_word = all(_WORD_CHARACTER_PATTERN.match(character) is not None for character in pair)

    return is_word and pair[0].isascii() == pair[1].isascii()


def mask_capture_addresses(text: str) -> str:
    """Only the capture addresses, which keeps a JSON line valid, for records kept apart from what reviewers read, such
    as Codex's own session records."""
    return _mask_spans(text, list(_list_capture_spans(text))).text


def has_capture_address(text: str) -> bool:
    return _CAPTURE_ADDRESS_PATTERN.search(text) is not None


def count_capture_addresses(text: str) -> int:
    return sum(1 for _ in _CAPTURE_ADDRESS_PATTERN.finditer(text))


def _list_capture_spans(text: str) -> Iterator[_Span]:
    for found in _CAPTURE_ADDRESS_PATTERN.finditer(text):
        yield _Span(found.start(), found.end(), CAPTURE_ADDRESS_KIND)


def _mask_spans(text: str, spans: list[_Span]) -> MaskResult:
    pieces = [
        piece
        for previous, span in zip([_Span(0, 0, ""), *spans], spans)
        for piece in (text[previous.end : span.start], _make_span_mask(text, span))
    ]
    tail = text[spans[-1].end :] if spans else text

    return MaskResult("".join([*pieces, tail]), tuple(span.kind for span in spans))


def _make_span_mask(text: str, span: _Span) -> str:
    """A text nested too deep to read is masked whole by one fixed mark rather than a hash of all of it."""
    return DEEP_MASK if span.kind == TOO_DEEP_KIND else make_mask(text[span.start : span.end])


def mask_tool_response(response: Any, known_values: frozenset[str], literal: bool) -> Any:
    """The tool's result in the same shape with its secret values masked: a text field whose own name marks it as a
    credential is masked as one value, and so is a number under a password's or a code's name. An image's picture is
    left whole, and a part nested deeper than any tool's own result is masked whole, so a crafted result cannot make
    the masking fail (review of the code, 2026-12-01)."""
    return _mask_structure(response, known_values, literal, 0)


def hide_text_fields(response: Any, notice: str) -> Any:
    """The result in the same shape with every text replaced by the notice, except a short word naming the result's
    kind, since Claude Code records the tool's original result when a replacement does not fit the tool's own shape
    (checked 2026-11-30); a number under a password's name and a part nested too deep are replaced too."""
    return _hide_structure(response, notice, "", 0)


def find_content_secrets(text: str, name: str) -> list[str]:
    """The kinds of secret value that make a file's content a secret, judged strictly: a JSON file by its parsed keys,
    since a text pattern reads keys such as "auth:check" wrongly, and a sample copy not at all. In a package manifest
    the `scripts` and `bin` maps are named by commands, not fields, so a command called `auth` holds no secret."""
    if _is_sample_name(name):
        return []
    else:
        literal = is_config_name(name)
        structured = _parses_as_json(text)
        command_maps = _COMMAND_MAP_KEYS if os.path.basename(name).lower() in _PACKAGE_MANIFEST_NAMES else frozenset()
        fields = [path for path, _value in list_json_secrets(text, command_maps)]
        spans = [
            span.kind
            for span in _find_spans(text, frozenset(), literal, command_maps)
            if not (structured and span.kind.startswith(_FIELD_KIND_PREFIX))
        ]

        return sorted({*fields, *spans})


def read_key_class(key: str) -> KeyClass:
    parts = split_key(key)
    joined = "".join(parts)
    has_secret_word = (
        bool(_SECRET_WORDS.intersection(parts))
        or _has_qualified_key(parts)
        or any(word in joined for word in _JOINED_KEY_WORDS)
        or joined == _KEY_WORD
    )
    describes = (
        (bool(_COUNT_WORDS.intersection(parts)) and bool(_TOKEN_WORDS.intersection(parts)))
        or bool(_METADATA_WORDS.intersection(parts))
        or joined == _KEY_WORD
    )

    if not has_secret_word:
        return KeyClass.PLAIN
    elif describes:
        return KeyClass.DESCRIPTIVE
    else:
        return KeyClass.SECRET


def make_mask(value: str) -> str:
    return f"{MASK_PREFIX} secret: {describe_value(value)}>"


def is_secret_number_key(key: str) -> bool:
    """A secret field, or a field named for a code people choose as digits (a password, a PIN, a one-time code)."""
    return read_key_class(key) == KeyClass.SECRET or bool(NUMERIC_SECRET_WORDS.intersection(split_key(key)))


def describe_value(value: str) -> str:
    """A value's length and, from 20 characters, a hash prefix to tell a rotated key apart; shorter values get no
    hash, since a short password can be guessed from one."""
    fingerprint = (
        f", sha256 {hashlib.sha256(value.encode(_TEXT_ENCODING, _UNPAIRED_SURROGATES)).hexdigest()[:8]}"
        if len(value) >= _FINGERPRINT_MIN_LENGTH
        else ""
    )

    return f"{len(value)} chars{fingerprint}"


def is_placeholder(value: str) -> bool:
    stripped = value.strip()
    lowered = stripped.lower().strip(_PLACEHOLDER_BRACKETS)

    return (
        lowered in _PLACEHOLDER_WORDS
        or stripped.startswith(_PLACEHOLDER_STARTS)
        or len(set(stripped)) <= 1
        or set(stripped) <= _PLACEHOLDER_FILL_CHARACTERS
        or lowered.startswith(_YOUR_VALUE_STARTS)
        or stripped.startswith(MASK_PREFIX)
        or any(part in stripped for part in _PLACEHOLDER_PARTS)
        or lowered.startswith(_FIXTURE_STARTS)
    )


def is_config_name(name: str) -> bool:
    base = os.path.basename(name).lower()

    return (
        base.startswith(_ENV_FILE_START)
        or base.endswith(_CONFIG_SUFFIXES)
        or _SUFFIX_MARK not in base.lstrip(_HIDDEN_NAME_START)
        or base in _CONFIG_NAMES
    )


def _is_sample_name(name: str) -> bool:
    base = os.path.basename(name).lower()

    return any(part in base for part in _SAMPLE_NAME_PARTS)


def split_key(key: str) -> list[str]:
    return [part.lower() for chunk in _KEY_SEPARATOR_PATTERN.split(key) for part in _CAMEL_PATTERN.findall(chunk)]


def is_random_value(value: str) -> bool:
    return (
        _TIME_PATTERN.match(value) is None
        and ":" not in value
        and len(value) >= _RANDOM_MIN_LENGTH
        and _LETTER_PATTERN.search(value) is not None
        and _DIGIT_PATTERN.search(value) is not None
        and len(set(value)) >= _RANDOM_MIN_DISTINCT
        and not value.startswith(_NON_RANDOM_STARTS)
    )


def _is_secret_value(key: str, value: str, literal: bool) -> bool:
    """Whether a field's value is a secret: any real value of a secret field in a config file, one that also looks
    like a credential elsewhere, and a random one under a field that only describes a credential, which outside a
    config file must not read as code either, as a secret field's value must not (a regular expression under a
    `*_TOKEN_*_PATTERN` name was masked, 2026-12-01)."""
    key_class = KeyClass.PLAIN if _SOURCE_FILE_KEY_PATTERN.search(key) else read_key_class(key)

    if _is_plain_value(key, value):
        return False
    elif key_class == KeyClass.SECRET:
        return literal or not _looks_like_code_value(value)
    elif key_class == KeyClass.DESCRIPTIVE:
        return is_random_value(value) and (literal or not _looks_like_code_value(value))
    else:
        return False


def _mask_structure(value: Any, known_values: frozenset[str], literal: bool, depth: int) -> Any:
    if depth > MAX_NESTING:
        return DEEP_MASK
    elif isinstance(value, str):
        return mask_secrets(value, known_values, literal).text
    elif isinstance(value, list):
        return [_mask_structure(item, known_values, literal, depth + 1) for item in value]
    elif isinstance(value, dict):
        is_image = value.get(_TYPE_KEY) == _IMAGE_TYPE

        return {
            mask_secrets(str(key), known_values, literal).text: (
                item
                if is_image and key == _IMAGE_SOURCE_KEY
                else _mask_field(str(key), item, known_values, literal, depth + 1)
            )
            for key, item in value.items()
        }
    else:
        return value


def _mask_field(key: str, value: Any, known_values: frozenset[str], literal: bool, depth: int) -> Any:
    if isinstance(value, str) and _is_secret_value(key, value, literal):
        return make_mask(value)
    elif _is_number(value) and is_secret_number_key(key):
        return make_mask(str(value))
    else:
        return _mask_structure(value, known_values, literal, depth)


def _hide_structure(value: Any, notice: str, key: str, depth: int) -> Any:
    if depth > MAX_NESTING:
        return notice
    elif isinstance(value, str):
        return value if key in _STRUCTURE_KEYS and _STRUCTURE_VALUE_PATTERN.fullmatch(value) else notice
    elif isinstance(value, list):
        return [_hide_structure(item, notice, key, depth + 1) for item in value]
    elif isinstance(value, dict):
        return {name: _hide_structure(item, notice, str(name), depth + 1) for name, item in value.items()}
    elif _is_number(value) and is_secret_number_key(key):
        return notice
    else:
        return value


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _find_spans(
    text: str,
    known_values: frozenset[str],
    literal: bool,
    command_maps: frozenset[str] = frozenset(),
) -> list[_Span]:
    return _merge_spans(_list_unmerged_spans(text, known_values, literal, command_maps))


def _list_unmerged_spans(
    text: str,
    known_values: frozenset[str],
    literal: bool,
    command_maps: frozenset[str],
) -> list[_Span]:
    """Every secret span outside the marks an earlier masking left, or the whole text when its JSON nests deeper
    than the parser reads, since reading it as not JSON let a deep settings file through the read guard (review of
    the plan, 2026-12-23)."""
    json_secrets = list_json_secrets(text, command_maps)

    if any(path == TOO_DEEP_KIND for path, _value in json_secrets):
        return [_Span(0, len(text), TOO_DEEP_KIND)]
    else:
        values = known_values | {value for _path, value in json_secrets if len(value) >= _TEXT_VALUE_MIN_LENGTH}
        spans = [
            *_list_token_spans(text),
            *_list_header_spans(text),
            *list_field_spans(text, literal),
            *_list_value_spans(text, values),
        ]
        marks = [(found.start(), found.end()) for found in MASK_MARK_PATTERN.finditer(text)]

        return [span for span in spans if not _overlaps_mark(span, marks)]


def _list_token_spans(text: str) -> Iterator[_Span]:
    return (
        _Span(start, end, kind)
        for kind, pattern in _TOKEN_PATTERNS
        for found in pattern.finditer(text)
        for start, end in _list_token_places(kind, found)
        if len(set(text[start:end])) >= _TOKEN_MIN_DISTINCT
    )


def _list_token_places(kind: str, found: re.Match[str]) -> list[tuple[int, int]]:
    """Where a token stands in a found run: an API secret key needs a digit, which the pattern no longer looks ahead
    for from each start; a JSON web token is the first three dotted parts that form one, as the pattern found them."""
    if kind == API_KEY_KIND:
        return [(found.start(), found.end())] if _DIGIT_PATTERN.search(found.group()) else []
    elif kind == _WEB_TOKEN_KIND:
        return _list_web_token_places(found)
    else:
        return [(found.start(), found.end())]


def _list_web_token_places(found: re.Match[str]) -> list[tuple[int, int]]:
    """Each token in the run, read from its first "eyJ" that starts a word, then a dot, a part starting with "eyJ",
    a dot, and a last part, each part of at least eight characters after any "eyJ", as the earlier pattern did."""
    parts = found.group().split(_WEB_TOKEN_SEPARATOR)
    starts = [found.start()]
    places = []
    index = 0

    for part in parts[:-1]:
        starts.append(starts[-1] + len(part) + len(_WEB_TOKEN_SEPARATOR))
    while index + 2 < len(parts):
        head = _find_web_token_head(parts[index])
        is_token_rest = (
            _WEB_TOKEN_PART_PATTERN.fullmatch(parts[index + 1]) is not None
            and _WEB_TOKEN_TAIL_PATTERN.fullmatch(parts[index + 2]) is not None
        )

        if head is not None and is_token_rest:
            places.append((starts[index] + head, starts[index + 2] + len(parts[index + 2])))
            index += 3
        else:
            index += 1
    return places


def _find_web_token_head(part: str) -> int | None:
    """Where the first part of a token starts: its first "eyJ" at the start of the part or after a hyphen, with
    enough characters after it; a later one is shorter, so it cannot be one either."""
    head = next(
        (
            index
            for index in range(len(part))
            if part.startswith(_WEB_TOKEN_START, index) and (index == 0 or part[index - 1] == _WEB_TOKEN_JOINER)
        ),
        None,
    )

    if head is not None and len(part) - head - len(_WEB_TOKEN_START) >= _WEB_TOKEN_PART_MIN_LENGTH:
        return head
    else:
        return None


def _list_header_spans(text: str) -> Iterator[_Span]:
    """An authorization header's value and the password in an address, which carry no field name."""
    headers = (
        _Span(found.start(_VALUE_GROUP), found.end(_VALUE_GROUP), _AUTH_SCHEME_KIND)
        for found in _AUTH_SCHEME_PATTERN.finditer(text)
        if _is_header_value(found.group(_VALUE_GROUP))
    )
    passwords = (
        _Span(found.start(_VALUE_GROUP), found.end(_VALUE_GROUP), _URL_PASSWORD_KIND)
        for found in _URL_PASSWORD_PATTERN.finditer(text)
        if _has_scheme_before(text, found.start()) and not is_placeholder(found.group(_VALUE_GROUP))
    )

    return (span for group in (headers, passwords) for span in group)


def _has_scheme_before(text: str, separator: int) -> bool:
    """Whether a scheme ends at the "://" found at separator: a lowercase letter that starts a word, then scheme
    characters up to it, as the pattern before matched them from the left."""
    start = separator

    while start > 0 and text[start - 1] in _SCHEME_CHARACTERS:
        start -= 1
    return any(
        text[index] in _SCHEME_START_CHARACTERS
        and (index == 0 or _WORD_CHARACTER_PATTERN.match(text[index - 1]) is None)
        for index in range(start, separator)
    )


def list_field_spans(text: str, literal: bool) -> Iterator[_Span]:
    for found in _list_key_values(text):
        group = _QUOTED_GROUP if found.group(_QUOTED_GROUP) is not None else _BARE_GROUP
        key = found.group(_KEY_GROUP)

        if _is_secret_value(key, found.group(group), literal or _is_variable_assignment(found)):
            yield _Span(found.start(group), found.end(group), f"{_FIELD_KIND_PREFIX}{key}")


def list_assignment_spans(text: str) -> Iterator[_Span]:
    """A value that starts with `$` names another variable or a command rather than holding one."""
    for found in _list_key_values(text):
        group = _QUOTED_GROUP if found.group(_QUOTED_GROUP) is not None else _BARE_GROUP

        if _is_variable_assignment(found) and not found.group(group).startswith(_REFERENCE_START):
            yield _Span(found.start(group), found.end(group), f"{_FIELD_KIND_PREFIX}{found.group(_KEY_GROUP)}")


def _list_key_values(text: str) -> Iterator[re.Match[str]]:
    """The matches _KEY_VALUE_PATTERN.finditer gives, tried once for each run of key characters: a key ends where its
    run does, since nothing after a key is a key character, so only the first character within a key's length of the
    run's end that can start a key can match, and a later one fails as it does. The pattern tried from every
    character went back up to 61 characters each time, 1.1 s on 800,000 letters (2026-12-23)."""
    position = 0

    for run in _KEY_RUN_PATTERN.finditer(text):
        first = max(run.start(), run.end() - _LONGEST_KEY, position)
        start = next((index for index in range(first, run.end()) if text[index] in _KEY_START_CHARACTERS), None)
        found = _KEY_VALUE_PATTERN.match(text, start) if start is not None else None

        if found is not None:
            position = found.end()
            yield found


def _is_variable_assignment(found: re.Match[str]) -> bool:
    """`NAME=value` or `NAME+=value` with a secret variable's name, as an environment listing, a shell script, or an
    env file sets it, gives the value whatever it looks like, unlike a constant in code (review of the code,
    2026-12-01)."""
    key = found.group(_KEY_GROUP)

    return (
        found.group(_CLOSE_GROUP) == ""
        and found.group(_SEPARATOR_GROUP) in _ASSIGNMENT_SEPARATORS
        and _VARIABLE_NAME_PATTERN.fullmatch(key) is not None
        and is_secret_variable_name(key)
    )


def _list_value_spans(text: str, values: frozenset[str]) -> Iterator[_Span]:
    return (
        _Span(found.start(), found.end(), _KNOWN_VALUE_KIND)
        for value in values
        for found in re.finditer(re.escape(value), text)
    )


def _overlaps_mark(span: _Span, marks: list[tuple[int, int]]) -> bool:
    """Whether a span touches a mark an earlier masking left, so masking a masked text changes nothing."""
    return any(span.start < end and start < span.end for start, end in marks)


def _merge_spans(spans: list[_Span]) -> list[_Span]:
    merged: list[_Span] = []

    for span in sorted(spans):
        if merged and span.start <= merged[-1].end:
            merged[-1] = _Span(merged[-1].start, max(span.end, merged[-1].end), merged[-1].kind)
        else:
            merged.append(span)
    return merged


def list_json_secrets(text: str, command_maps: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """Each secret value of a JSON text with the path of its field, judged by parsed keys; the texts in a map named in
    `command_maps` are commands named by their keys, which the token shapes still check. A text nested deeper than the
    parser reads gives one entry under TOO_DEEP_KIND with no value, so a caller masks or refuses it whole rather than
    reading it as not JSON (2026-12-23)."""
    if text.lstrip().startswith(_JSON_STARTS):
        try:
            parsed = json.loads(text)
        except ValueError:
            return []
        except RecursionError:
            return [(TOO_DEEP_KIND, "")]
        else:
            return list(_iter_json_secrets(parsed, command_maps))
    else:
        return []


def _iter_json_secrets(value: Any, command_maps: frozenset[str]) -> Iterator[tuple[str, str]]:
    """The secrets in the order a reading from the top finds them, with a stack of its own rather than recursion,
    since a text nested 600 deep parsed but stopped the recursive reading (2026-12-23)."""
    tasks = [_JsonTask(_JsonPlace.VALUE, "", value, False, "")]

    while tasks:
        found, children = _read_json_task(tasks.pop(), command_maps)

        yield from found
        tasks.extend(reversed(children))


def _read_json_task(
    task: _JsonTask,
    command_maps: frozenset[str],
) -> tuple[list[tuple[str, str]], list[_JsonTask]]:
    if task.place == _JsonPlace.ENTRY:
        return _read_json_entry(task, command_maps)
    elif task.place == _JsonPlace.ITEM and isinstance(task.value, str):
        is_secret = task.under_container and is_random_value(task.value)

        return ([(f"{_JSON_KIND_PREFIX}{task.path}[]", task.value)] if is_secret else [], [])
    elif isinstance(task.value, dict):
        entries = [
            _JsonTask(_JsonPlace.ENTRY, str(key), item, task.under_container, f"{task.path}.{key}")
            for key, item in task.value.items()
        ]

        return ([], entries)
    elif isinstance(task.value, list):
        return ([], [_JsonTask(_JsonPlace.ITEM, "", item, task.under_container, task.path) for item in task.value])
    else:
        return ([], [])


def _read_json_entry(
    task: _JsonTask,
    command_maps: frozenset[str],
) -> tuple[list[tuple[str, str]], list[_JsonTask]]:
    """A field holding a credential counts whatever its form, a number only for a password or a code; a random value
    counts under a field that describes a credential or inside a container of them."""
    key, item = task.key, task.value
    kind = f"{_JSON_KIND_PREFIX}{task.path}"

    if isinstance(item, bool) or item is None:
        return ([], [])
    elif isinstance(item, (str, int, float)):
        text = str(item)
        is_secret = _is_json_secret(key, text, not isinstance(item, str), task.under_container)

        return ([(kind, text)] if is_secret else [], [])
    elif isinstance(item, list) and read_key_class(key) == KeyClass.SECRET:
        return ([(f"{kind}[]", entry) for entry in item if isinstance(entry, str) and is_random_value(entry)], [])
    elif isinstance(item, dict) and key in command_maps:
        commands = {name: entry for name, entry in item.items() if not isinstance(entry, str)}

        return ([], [_JsonTask(_JsonPlace.VALUE, "", commands, task.under_container, task.path)])
    else:
        is_under = task.under_container or key.lower() in _CONTAINER_WORDS

        return ([], [_JsonTask(_JsonPlace.VALUE, "", item, is_under, task.path)])


def _is_json_secret(key: str, text: str, numeric: bool, under_container: bool) -> bool:
    key_class = read_key_class(key)

    if key_class == KeyClass.SECRET:
        return _is_secret_field_value(key, text, numeric)
    else:
        return (under_container or key_class == KeyClass.DESCRIPTIVE) and not numeric and is_random_value(text)


def _is_secret_field_value(key: str, text: str, numeric: bool) -> bool:
    return not _is_plain_value(key, text) and (not numeric or bool(NUMERIC_SECRET_WORDS.intersection(split_key(key))))


def _is_header_value(value: str) -> bool:
    return not is_placeholder(value) and (
        _DIGIT_PATTERN.search(value) is not None or len(value) >= _AUTH_VALUE_MIN_LENGTH
    )


def _has_qualified_key(parts: list[str]) -> bool:
    return any(parts[index] in _KEY_QUALIFIERS and parts[index + 1] == _KEY_WORD for index in range(len(parts) - 1))


def _is_plain_value(key: str, value: str) -> bool:
    """What a secret field holds when it names or describes a credential instead of holding one: a placeholder, a
    whole version, a sentence, or a path such as a key file's place."""
    return (
        is_placeholder(value)
        or _VERSION_PATTERN.fullmatch(value) is not None
        or _is_spaced_non_password(key, value)
        or is_path_value(value)
    )


def is_path_value(value: str) -> bool:
    """A path that starts from the root, the home folder, or the current folder, made of plain name characters with no
    random-looking part; one from the root has two parts at least, since a password may start with a slash (review of
    the code, 2026-12-01)."""
    parts = [part for part in value.split(_PATH_SEPARATOR) if part]
    is_rooted = value.startswith(_PATH_SEPARATOR)

    return (
        _PATH_PATTERN.fullmatch(value) is not None
        and (not is_rooted or len(parts) >= _ROOT_PATH_MIN_PARTS)
        and not any(map(is_random_value, parts))
    )


def _is_spaced_non_password(key: str, value: str) -> bool:
    """A value with spaces is a command, a sentence, or a header; only a pass phrase holds spaces."""
    return any(character.isspace() for character in value.strip()) and not _SPACED_SECRET_WORDS.intersection(
        split_key(key)
    )


def _looks_like_code_value(value: str) -> bool:
    """Outside config files, a value that reads as words, a name, a version, an expression, or prose is far more often
    a constant or a reference than a credential."""
    return (
        _WORD_LIKE_PATTERN.match(value) is not None
        or _VERSION_PATTERN.fullmatch(value) is not None
        or _IDENTIFIER_PATTERN.match(value) is not None
        or any(character.isspace() for character in value)
        or any(mark in value for mark in _CODE_MARKS)
        or (value.isdigit() and len(value) <= _SHORT_NUMBER_LENGTH)
        or (_CODE_WORD_PATTERN.match(value) is not None and len(value) <= _SHORT_WORD_LENGTH)
        or _CONSTANT_REFERENCE_PATTERN.match(value) is not None
        or len(value) < _CODE_VALUE_MIN_LENGTH
        or not value[0].isalnum()
    )


def _parses_as_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), (dict, list))
    except (ValueError, RecursionError):
        return False
