"""Judge secrets at read time: which values in a tool's result must be masked before the conversation records it, and
which files hold secrets.

Claude Code saves every tool result in the session's transcript and attaches recently read files again after a
compaction, so a secret a tool shows stays there (checked with fake values on Claude Code 2.1.332, 2026-11-30). The
commit check (secret_files.py) judges added lines narrowly so that it rarely stops a commit by mistake; reading is
judged more broadly here, since a value masked by mistake costs a second look through masked-read.py, while a value
shown by mistake must be rotated. The rules were measured on the tool results of the week before 2026-11-30 (plan v2).
"""

from __future__ import annotations

import fnmatch
import functools
import glob
import hashlib
import json
import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlparse

from command_reading import (
    FIND_PROGRAM,
    LINE_BREAK,
    RUN_TIME_PREFIX,
    SSH_FAMILY,
    URL_SCHEME_PATTERN,
    VALUE_SEPARATOR,
    is_distinctive_end,
    is_hidden,
    is_remote,
    is_short_option,
    is_unplaced_path,
    join_cwd,
    join_folder,
    list_operands,
    names_action,
    read_inline_code,
    read_program,
)
from secret_files import ContentReader, get_credential_reason, read_file_head
from shell_command import (
    FIND_EXEC_ACTIONS,
    LOOP_KEYWORDS,
    OPTION_PREFIX,
    CommandCall,
    find_script_index,
    is_gh_help_call,
    parse_git_command,
)
from skill_gate_records import get_config_directory

CREDENTIAL_STORES = (
    "~/.ssh/id_*",
    "~/.aws/credentials",
    "~/.config/gh/hosts.yml",
    "~/.netrc",
    "~/.git-credentials",
    "~/.config/git/credentials",
    "~/.codex/auth.json",
    "~/.claude/.credentials.json",
    "~/.docker/config.json",
    "~/.kube/config",
    "~/.npmrc",
    "~/.pypirc",
    "~/.config/gcloud/**",
    "~/.azure/**",
    "~/.gnupg/**",
    "~/Library/Keychains/**",
    "~/.local/share/keyrings/**",
    "~/Library/Application Support/orca/agent-hooks/endpoint.env",
    "~/Library/Application Support/orca/agent-session-authority.key",
    "~/Library/Application Support/orca/codex-pane-accounts.json",
    "~/Library/Application Support/orca/codex-runtime-home/**",
    "~/Library/Application Support/orca/Cookies",
    "~/Library/Application Support/orca/Partitions/**",
    "~/Library/Application Support/orca/mcp-server-set-key.sealed",
    "~/Library/Application Support/orca/orca-e2ee-keypair.json",
    "~/Library/Application Support/orca/orca-environments.json",
    "~/Library/Application Support/orca/orca-runtime.json",
    "~/Library/Application Support/orca/orca-devices.json",
    "/mnt/*/Users/*/.ssh/id_*",
    "/mnt/*/Users/*/.aws/credentials",
    "/mnt/*/Users/*/.git-credentials",
    "/mnt/*/Users/*/AppData/Roaming/GitHub CLI/hosts.yml",
    "/mnt/*/Users/*/.codex/auth.json",
    "/mnt/*/Users/*/.claude/.credentials.json",
    "/mnt/*/Users/*/.docker/config.json",
)
_SETTINGS_FILE_NAME = "settings.json"
_PERMISSIONS_KEY = "permissions"
_DENY_KEY = "deny"
_READ_RULE_PATTERN = re.compile(r"Read\((?P<path>(?:~/|//).+)\)")
_ROOT_RULE_PREFIX = "//"
_RULE_WILDCARD_PATTERN = re.compile(r"(\*\*/|/\*\*$|\*\*|\*|\?)")
_RULE_CONTENTS_EXPRESSION = "(?:/.*)?"
_RULE_WILDCARD_EXPRESSIONS = {
    "**/": "(?:.*/)?",
    "/**": _RULE_CONTENTS_EXPRESSION,
    "**": ".*",
    "*": "[^/]*",
    "?": "[^/]",
}
_SETTINGS_SHAPE_ERROR = (
    "settings.json holds a permissions or deny value of the wrong shape, so its read bans cannot be read"
)
_DENIED_HERE_DETAIL = "this computer's settings refuse reading it"
MASK_PREFIX = "<masked"
MASK_MARK_PATTERN = re.compile(re.escape(MASK_PREFIX) + r"[^>\n]*>")
_KNOWN_VALUE_KIND = "known value"
_FINGERPRINT_MIN_LENGTH = 20
_KNOWN_VALUE_MIN_LENGTH = 6
_TEXT_VALUE_MIN_LENGTH = 4
_STORE_READ_LIMIT = 64 * 1024
_WILDCARD_MARK = "*"
_WILDCARD_MARKS = (_WILDCARD_MARK, "?", "[")
_TEXT_ENCODING = "utf-8"
_DECODE_ERRORS = "replace"
_JSON_STARTS = ("{", "[")
_IMAGE_TYPE = "image"
_TYPE_KEY = "type"
_STRUCTURE_KEYS = frozenset({_TYPE_KEY, "mode"})
_STRUCTURE_VALUE_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_IMAGE_SOURCE_KEY = "source"
MAX_NESTING = 64
DEEP_MASK = f"{MASK_PREFIX} nested too deep to check>"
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
_AUTH_VALUE_MIN_LENGTH = 24
_CODE_MARKS = ("{", "}", "(", "`", "<", "?", "&", "\\")
_TIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}|^\d{2}:\d{2}")
_CAMEL_PATTERN = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_KEY_SEPARATOR_PATTERN = re.compile(r"[_.\-\s]")
_TOKEN_PATTERNS = (
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("API secret key", re.compile(r"\bsk-(?:ant-|proj-)?(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{24,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("Stripe key", re.compile(r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("Figma token", re.compile(r"\bfigd_[A-Za-z0-9_-]{30,}")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    (
        "private key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    ),
)
_AUTH_SCHEME_KIND = "authorization header"
_AUTH_SCHEME_PATTERN = re.compile(r"\b(?:Bearer|Basic|Token|Bot)\s+(?P<value>[A-Za-z0-9._~+/=:-]{8,})")
_URL_PASSWORD_KIND = "password in an address"
_URL_PASSWORD_PATTERN = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]*:(?P<value>[^\s@/'\"]+)@")
_KEY_VALUE_PATTERN = re.compile(
    r"""(?P<key>[A-Za-z_][A-Za-z0-9_.-]{0,60})(?P<close>["']?)(?P<separator>[ \t]*(?::|=>|=)[ \t]*)(?:(?P<quote>["'])(?P<quoted>(?:\\.|(?!(?P=quote))[^\\\n])+)(?P=quote)|(?P<bare>[^\s,;}\]\)]+))"""
)
_KEY_GROUP = "key"
_CLOSE_GROUP = "close"
_SEPARATOR_GROUP = "separator"
_ASSIGNMENT_SEPARATOR = "="
_VARIABLE_NAME_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*")
_QUOTED_GROUP = "quoted"
_BARE_GROUP = "bare"
_VALUE_GROUP = "value"
_FIELD_KIND_PREFIX = "field "
_JSON_KIND_PREFIX = "JSON field "
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z_.]*(?:\(.*|\[.*)?$")
_WORD_LIKE_PATTERN = re.compile(r"^[A-Za-z]+(?:[-_./:][A-Za-z]+)*$")
_VERSION_PATTERN = re.compile(r"[\^~v]?\d+(?:\.\d+)+(?:[-+][0-9a-z.]+)?")
_PATH_PATTERN = re.compile(r"(?:~|\.{1,2})?(?:/[\w.@+-]+)+/?")
_PATH_SEPARATOR = "/"
_ROOT_PATH_MIN_PARTS = 2
_HOME_PATH_PATTERN = re.compile(r"/(?:home|Users)/[^/]+/(?P<rest>.+)|/root/(?P<root_rest>.+)")
_HOME_PREFIX = "~/"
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
_SECRET_NAME_PARTS = frozenset(
    {"TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS", "AUTH"}
)
_SECRET_NAME_PAIRS = frozenset({("API", "KEY"), ("ACCESS", "KEY"), ("PRIVATE", "KEY")})
_NAME_PART_SEPARATOR = "_"
_PLAIN_VARIABLE_PATTERN = re.compile(r"\$\{[#!]?([A-Za-z_][A-Za-z0-9_]*)|\$([A-Za-z_][A-Za-z0-9_]*)")
_CONTENT_FREE_PROGRAMS = frozenset(
    {
        "ls",
        "stat",
        "file",
        "test",
        "[",
        "[[",
        "wc",
        "du",
        "echo",
        "printf",
        "touch",
        "chmod",
        "chown",
        "basename",
        "dirname",
        "realpath",
        "readlink",
    }
)
_NAME_ONLY_GIT_ACTIONS = frozenset({"check-ignore", "ls-files", "status", "rm"})
_FIND_PATTERN_TESTS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"}
)
_FIND_NEGATIONS = frozenset({"-not", "!"})
_FIND_PRUNE = "-prune"
_SECRET_PRINTING_ACTIONS = (
    ("gh", "auth", "token"),
    ("op", "read"),
    ("op", "item", "get"),
    ("aws", "configure", "get"),
    ("aws", "configure", "export-credentials"),
    ("gcloud", "auth", "print-access-token"),
    ("gcloud", "auth", "print-identity-token"),
    ("git", "credential", "fill"),
    ("npm", "token"),
)
_GH_AUTH_STATUS = ("gh", "auth", "status")
_GH_TOKEN_OPTIONS = frozenset({"--show-token", "-t"})
KEYCHAIN_PROGRAM = "security"
_KEYCHAIN_DUMP = "dump-keychain"
_KEYCHAIN_LOOKUPS = frozenset({"find-generic-password", "find-internet-password"})
_KEYCHAIN_PRINT_LETTERS = frozenset({"w", "g"})
_ENVIRONMENT_LISTERS = frozenset({"printenv", "env", "set", "export", "declare", "typeset"})
_SET_PROGRAM = "set"
_EXPORT_PROGRAM = "export"
_EXPORT_PRINT_OPTION = "-p"
_FILE_VALUE_PREFIX = "@"
_SSH_KEY_OPTION = "-i"
_APP_KEY_NAMES = frozenset(
    {
        "orca-environments.json",
        "orca-runtime.json",
        "orca-devices.json",
        "orca-e2ee-keypair.json",
        "agent-session-authority.key",
    }
)
_TOKEN_FILE_SUFFIX = ".token"
_APP_KEY_DETAIL = "an app's connection key file"
_TOKEN_FILE_DETAIL = "a token file"
_PUBLIC_KEY_SUFFIX = ".pub"
_DEVICE_FOLDER = "/dev/"
_STORE_FOLDER_SUFFIX = "/**"
_STORE_FOLDER_DETAIL = "inside a credential folder"
_CONTENT_READ_LIMIT = 1024 * 1024
_BINARY_MARK = b"\x00"
_SHEBANG_START = b"#!"
_DETAIL_SEPARATOR = ", "
_MASKED_READ_SCRIPT = "masked-read.py"
_SCRIPTS_FOLDER = "scripts"
_INSTALLED_SCRIPT_PARTS = (".claude", _SCRIPTS_FOLDER, _MASKED_READ_SCRIPT)
_CONSUMING_PROGRAMS = frozenset({"source", ".", "ssh-add", "ssh-keygen", *SSH_FAMILY})
_MOVING_PROGRAMS = frozenset(
    {
        "cp",
        "mv",
        "ln",
        "rsync",
        "install",
        "ditto",
        "trash",
        "rm",
        "shred",
        "zip",
        "unzip",
        "tar",
        "mkdir",
        "rmdir",
        "open",
    }
)
_SHOWING_GIT_ACTIONS = frozenset(
    {
        "annotate",
        "archive",
        "blame",
        "cat-file",
        "diff",
        "difftool",
        "format-patch",
        "grep",
        "log",
        "range-diff",
        "show",
        "whatchanged",
    }
)
_IN_PLACE_EDITORS = frozenset({"sed", "gsed"})
_UNZIP_PROGRAM = "unzip"
_UNZIP_PRINT_LETTERS = frozenset({"p", "c"})
_TAR_PROGRAMS = frozenset({"tar", "bsdtar", "gtar"})
_TAR_PRINT_LETTER = "O"
_TAR_PRINT_OPTION = "--to-stdout"
_IN_PLACE_LETTER = "i"
_IN_PLACE_OPTION = "--in-place"
_OUTPUT_DEVICES = ("/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/1", "/dev/fd/2")
_PATTERN_FIRST_PROGRAMS = frozenset(
    {"grep", "egrep", "fgrep", "rg", "ag", "ugrep", "jq", "awk", "gawk", "sed", "gsed", "perl"}
)
_PATTERN_OPTIONS = frozenset({"-e", "-f", "--regexp", "--file", "--from-file"})
_SEARCH_TEXT_OPTIONS = frozenset({"-e", "--regexp"})
_TEXT_VALUE_OPTIONS = {
    **dict.fromkeys(("grep", "egrep", "fgrep", "rg", "ag", "ugrep"), _SEARCH_TEXT_OPTIONS),
    **dict.fromkeys(("sed", "gsed"), frozenset({"-e", "--expression"})),
    "diff": frozenset({"--label", "-L"}),
}
_OBJECT_PATH_SEPARATOR = ":"
_FILE_URL_PREFIX = "file://"
_WILDCARD_MATCH_LIMIT = 256
_SECRET_NAME_SAMPLES = (
    ".env",
    ".env.local",
    ".env.production",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "credentials",
    ".credentials.json",
    "auth.json",
    "hosts.yml",
    "device.token",
    "server.key",
)
_PACKAGE_MANIFEST_NAMES = frozenset({"package.json", "package-lock.json", "npm-shrinkwrap.json"})
_COMMAND_MAP_KEYS = frozenset({"scripts", "bin"})
_CONSUMING_LONG_OPTIONS = frozenset(
    {
        "--env-file",
        "--netrc-file",
        "--config",
        "--secret",
        "--password-file",
        "--key",
        "--cert",
        "--identity-file",
        "--credentials",
        "--kubeconfig",
        "--token-file",
    }
)
_CONSUMING_SHORT_OPTIONS = {"curl": frozenset({"-K", "-E"})}
_CODE_STRING_PATTERN = re.compile(r"""(['"])([^'"\n]{1,4096})\1""")
_PRINTING_REASON = "`{command}` prints stored credentials"


class KeyClass(str, Enum):
    """What a field's name says about its value: a credential, a description of one (its name, length, expiry, or a
    token count), or nothing."""

    SECRET = "secret"
    DESCRIPTIVE = "descriptive"
    PLAIN = "plain"


class SecretKind(str, Enum):
    STORE = "a credential store the settings refuse to read"
    NAME = "a credential file by its name"
    CONTENT = "a file whose content holds secret-looking values"
    POSSIBLE = "a file whose name holds credentials only sometimes, on a machine or in a folder not read here"


class _ProgramUse(str, Enum):
    """What a program does with the files a call names, which decides whether their content reaches its output."""

    SHOWS = "shows"
    LISTS = "lists names"
    CONSUMES = "consumes"
    MOVES = "moves"
    EDITS = "edits in place"


@dataclass(frozen=True)
class SecretFinding:
    path: str
    kind: SecretKind
    detail: str

    def describe(self) -> str:
        detail = f" ({self.detail})" if self.detail else ""

        return f"{self.path} is {self.kind.value}{detail}"

    def is_certain(self) -> bool:
        return self.kind != SecretKind.POSSIBLE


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
    spans = _find_spans(text, known_values, literal)
    pieces = [
        piece
        for previous, span in zip([_Span(0, 0, ""), *spans], spans)
        for piece in (text[previous.end : span.start], make_mask(text[span.start : span.end]))
    ]
    tail = text[spans[-1].end :] if spans else text

    return MaskResult("".join([*pieces, tail]), tuple(span.kind for span in spans))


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


def list_known_values() -> frozenset[str]:
    """The secret values this computer holds where a tool may show them without a field name: the session's variables
    with secret names, which Orca and other apps fill, and the secret fields of the listed stores. They stay in the
    hook's memory and are never written anywhere. Their names already mark them as secrets, so any value long enough
    to tell apart from ordinary text counts, short passwords and plain words included (review of the code,
    2026-12-01)."""
    variables = [value for name, value in os.environ.items() if is_secret_variable_name(name)]
    stored = [value for path in _list_store_files() for value in _read_store_values(path)]

    return frozenset(value for value in [*variables, *stored] if _is_known_value(value))


def is_credential_store(path: str) -> bool:
    resolved = _resolve(path).casefold()

    return any(fnmatch.fnmatchcase(resolved, _resolve(store).casefold()) for store in list_credential_stores())


def list_credential_stores() -> tuple[str, ...]:
    """The listed stores and every path this computer's own settings.json refuses to read, so a deny rule one computer
    adds for a folder of its own, such as a project's secrets kept outside the repository, also stops the shell and
    other tools from showing it (decision 2026-12-01). Only rules written from the home folder (`~/`) or the root
    (`//`) count, since the other forms are read against a folder that changes with the session."""
    return (*CREDENTIAL_STORES, *_read_settings_stores())


def is_denied_here(path: str) -> bool:
    """Whether a read deny rule only this computer's settings hold names a path, read as Claude Code reads the rule
    (`*` within a folder, `**` across folders, a rule without wildcards covering what lies inside it), by the path
    as written and by where its links lead, or a folder holds what such a rule names, since a search from it would
    show it (review of the code, 2026-12-01). The rule names the path itself, so the public-key exception of the
    shared stores does not apply."""
    written = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    targets = {written.casefold(), os.path.realpath(written).casefold()}
    rules = [_expand_rule(rule) for rule in _read_settings_stores() if rule not in CREDENTIAL_STORES]
    is_folder = os.path.isdir(written)

    return any(
        _compile_rule(rule).fullmatch(target) is not None or (is_folder and _is_folder_above_rule(target, rule))
        for rule in rules
        for target in targets
    )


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
        fields = [path for path, _value in _list_json_secrets(text, command_maps)]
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
        f", sha256 {hashlib.sha256(value.encode(_TEXT_ENCODING)).hexdigest()[:8]}"
        if len(value) >= _FINGERPRINT_MIN_LENGTH
        else ""
    )

    return f"{len(value)} chars{fingerprint}"


def _is_placeholder(value: str) -> bool:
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


def is_secret_variable_name(name: str) -> bool:
    parts = name.upper().split(_NAME_PART_SEPARATOR)

    return bool(_SECRET_NAME_PARTS.intersection(parts)) or any(
        tuple(parts[index : index + 2]) in _SECRET_NAME_PAIRS for index in range(len(parts) - 1)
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
    json_values = frozenset(
        value for _path, value in _list_json_secrets(text, command_maps) if len(value) >= _TEXT_VALUE_MIN_LENGTH
    )
    spans = [
        *_list_token_spans(text),
        *_list_header_spans(text),
        *_list_field_spans(text, literal),
        *_list_value_spans(text, known_values | json_values),
    ]
    marks = [(found.start(), found.end()) for found in MASK_MARK_PATTERN.finditer(text)]

    return _merge_spans([span for span in spans if not _overlaps_mark(span, marks)])


def _list_token_spans(text: str) -> Iterator[_Span]:
    return (
        _Span(found.start(), found.end(), kind)
        for kind, pattern in _TOKEN_PATTERNS
        for found in pattern.finditer(text)
        if len(set(found.group(0))) >= _TOKEN_MIN_DISTINCT
    )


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
        if not _is_placeholder(found.group(_VALUE_GROUP))
    )

    return (span for group in (headers, passwords) for span in group)


def _list_field_spans(text: str, literal: bool) -> Iterator[_Span]:
    for found in _KEY_VALUE_PATTERN.finditer(text):
        group = _QUOTED_GROUP if found.group(_QUOTED_GROUP) is not None else _BARE_GROUP
        key = found.group(_KEY_GROUP)

        if _is_secret_value(key, found.group(group), literal or _is_variable_assignment(found)):
            yield _Span(found.start(group), found.end(group), f"{_FIELD_KIND_PREFIX}{key}")


def _is_variable_assignment(found: re.Match[str]) -> bool:
    """`NAME=value` with a secret variable's name, as an environment listing, a shell script, or an env file sets it,
    gives the value whatever it looks like, unlike a constant in code (review of the code, 2026-12-01)."""
    key = found.group(_KEY_GROUP)

    return (
        found.group(_CLOSE_GROUP) == ""
        and found.group(_SEPARATOR_GROUP) == _ASSIGNMENT_SEPARATOR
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


def _list_json_secrets(text: str, command_maps: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """Each secret value of a JSON text with the path of its field, judged by parsed keys; the texts in a map named in
    `command_maps` are commands named by their keys, which the token shapes still check."""
    if text.lstrip().startswith(_JSON_STARTS):
        try:
            return list(_iter_json_secrets(json.loads(text), False, "", command_maps))
        except ValueError:
            return []
    else:
        return []


def _iter_json_secrets(
    value: Any,
    under_container: bool,
    path: str,
    command_maps: frozenset[str],
) -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _iter_entry_secrets(str(key), item, under_container, f"{path}.{key}", command_maps)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and under_container and is_random_value(item):
                yield (f"{_JSON_KIND_PREFIX}{path}[]", item)
            else:
                yield from _iter_json_secrets(item, under_container, path, command_maps)


def _iter_entry_secrets(
    key: str,
    item: Any,
    under_container: bool,
    path: str,
    command_maps: frozenset[str],
) -> Iterator[tuple[str, str]]:
    """A field holding a credential counts whatever its form, a number only for a password or a code; a random value
    counts under a field that describes a credential or inside a container of them."""
    key_class = read_key_class(key)
    kind = f"{_JSON_KIND_PREFIX}{path}"

    if isinstance(item, bool) or item is None:
        yield from ()
    elif isinstance(item, (str, int, float)):
        text = str(item)
        numeric = not isinstance(item, str)

        yield from [(kind, text)] if _is_json_secret(key, text, numeric, under_container) else []
    elif isinstance(item, list) and key_class == KeyClass.SECRET:
        yield from ((f"{kind}[]", entry) for entry in item if isinstance(entry, str) and is_random_value(entry))
    elif isinstance(item, dict) and key in command_maps:
        commands = {name: entry for name, entry in item.items() if not isinstance(entry, str)}

        yield from _iter_json_secrets(commands, under_container, path, command_maps)
    else:
        yield from _iter_json_secrets(item, under_container or key.lower() in _CONTAINER_WORDS, path, command_maps)


def _is_json_secret(key: str, text: str, numeric: bool, under_container: bool) -> bool:
    key_class = read_key_class(key)

    if key_class == KeyClass.SECRET:
        return _is_secret_field_value(key, text, numeric)
    else:
        return (under_container or key_class == KeyClass.DESCRIPTIVE) and not numeric and is_random_value(text)


def _is_secret_field_value(key: str, text: str, numeric: bool) -> bool:
    return not _is_plain_value(key, text) and (not numeric or bool(NUMERIC_SECRET_WORDS.intersection(split_key(key))))


def _list_store_files() -> list[str]:
    """The listed stores that are single small files on this computer; folders and patterns are left to the shape
    rules, and a private key is masked by its shape."""
    paths = [
        os.path.expanduser(store)
        for store in list_credential_stores()
        if not any(mark in store for mark in _WILDCARD_MARKS)
    ]

    return [path for path in paths if os.path.isfile(path) and os.path.getsize(path) <= _STORE_READ_LIMIT]


def _read_settings_stores() -> tuple[str, ...]:
    settings = get_config_directory() / _SETTINGS_FILE_NAME

    return _read_denied_stores(str(settings), _read_file_stamp(settings))


def _expand_rule(rule: str) -> str:
    return os.path.expanduser(rule).casefold()


@functools.cache
def _compile_rule(expanded: str) -> re.Pattern[str]:
    pieces = _RULE_WILDCARD_PATTERN.split(expanded)
    expression = "".join(_RULE_WILDCARD_EXPRESSIONS.get(piece) or re.escape(piece) for piece in pieces)

    return re.compile(expression if len(pieces) > 1 else expression + _RULE_CONTENTS_EXPRESSION)


def _is_folder_above_rule(folder: str, expanded: str) -> bool:
    """Whether a folder is, holds, or lies inside the fixed part of a rule, the folder named before its first
    wildcard."""
    fixed = _RULE_WILDCARD_PATTERN.split(expanded)[0]
    rule_folder = fixed.rstrip(os.sep) if _RULE_WILDCARD_PATTERN.search(expanded) is None else os.path.dirname(fixed)

    return os.path.commonpath([folder, rule_folder]) in (folder, rule_folder)


def _read_file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    else:
        return (status.st_mtime_ns, status.st_size)


@functools.cache
def _read_denied_stores(path: str, stamp: tuple[int, int] | None) -> tuple[str, ...]:
    """The stores a settings file's read deny rules name, read once for each version of the file (the stamp). A file
    that is there but cannot be read or parsed raises, so the guard refuses rather than judging without this computer's
    own rules."""
    if stamp is None:
        return ()
    else:
        settings = json.loads(Path(path).read_text(encoding=_TEXT_ENCODING))
        matches = [_READ_RULE_PATTERN.fullmatch(rule) for rule in _read_deny_rules(settings)]

        return tuple(_to_store(match.group("path")) for match in matches if match is not None)


def _read_deny_rules(settings: object) -> list[str]:
    """A settings file without permissions or a deny list bans nothing, while one whose values have another shape
    raises, since Claude Code may still read rules from it that the guard would then miss."""
    permissions = settings.get(_PERMISSIONS_KEY, {}) if isinstance(settings, dict) else None
    rules = permissions.get(_DENY_KEY, []) if isinstance(permissions, dict) else None

    if isinstance(rules, list) and all(isinstance(rule, str) for rule in rules):
        return rules
    else:
        raise ValueError(_SETTINGS_SHAPE_ERROR)


def _to_store(rule_path: str) -> str:
    return rule_path[1:] if rule_path.startswith(_ROOT_RULE_PREFIX) else rule_path


def _read_store_values(path: str) -> list[str]:
    """The secret values a store holds; a store this process cannot read adds none, since the shape rules still apply
    and a failure here must not hide every result."""
    try:
        with open(path, encoding=_TEXT_ENCODING, errors=_DECODE_ERRORS) as handle:
            text = handle.read(_STORE_READ_LIMIT)
    except OSError:
        text = ""
    json_values = [value for _path, value in _list_json_secrets(text)]
    field_values = [text[span.start : span.end] for span in _list_field_spans(text, True)]

    return [*json_values, *field_values]


def _is_known_value(value: str) -> bool:
    return len(value) >= _KNOWN_VALUE_MIN_LENGTH and not _is_placeholder(value) and not _is_path_value(value)


def _is_header_value(value: str) -> bool:
    return not _is_placeholder(value) and (
        _DIGIT_PATTERN.search(value) is not None or len(value) >= _AUTH_VALUE_MIN_LENGTH
    )


def _has_qualified_key(parts: list[str]) -> bool:
    return any(parts[index] in _KEY_QUALIFIERS and parts[index + 1] == _KEY_WORD for index in range(len(parts) - 1))


def _is_plain_value(key: str, value: str) -> bool:
    """What a secret field holds when it names or describes a credential instead of holding one: a placeholder, a
    whole version, a sentence, or a path such as a key file's place."""
    return (
        _is_placeholder(value)
        or _VERSION_PATTERN.fullmatch(value) is not None
        or _is_spaced_non_password(key, value)
        or _is_path_value(value)
    )


def _is_path_value(value: str) -> bool:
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
    except ValueError:
        return False


def _resolve(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def list_shown_environment() -> dict[str, str]:
    """The session's variables without the secret-looking ones, so a word that uses one keeps its name and no reason,
    log line, or error shows its value (review of the code, 2026-11-30)."""
    return {name: value for name, value in os.environ.items() if not is_secret_variable_name(name)}


def uses_secret(call: CommandCall) -> bool:
    """Whether a call prints stored credentials, names a variable that holds one, or names a secret file, possible
    ones included; the masked reader's files count as names only, since it prints none of their values."""
    named = [] if _sees_names_only(call) or _is_masked_read_call(call) else _list_named_files(_list_read_words(call))
    texts = [*call.argv, *call.write_targets, *call.stdin_texts]

    return (
        _prints_secrets(call)
        or any(map(names_secret_variable, texts))
        or any(is_secret_file(path, call.cwd, not is_remote(call)) for path in [*named, *call.list_written_files()])
    )


def list_secret_reads(calls: Sequence[CommandCall]) -> list[str]:
    """Each place where a command would show a secret: a command that prints stored credentials, a secret file it
    hands to a program that shows it, and one fed to a program's input with `<`. A program that only sees names, uses
    a file without printing it, moves it, or edits it in place passes, and so does the masked reader; a listing of the
    environment passes too, and the masking after the call hides its values (plan v2). A loop's list counts only when
    a program of the line shows a word known only at run time, such as the loop's variable, since a loop that moves
    or deletes the files it lists shows none of them (seven days of replayed calls, 2026-12-01)."""
    shows_unknown = any(_shows_unknown_word(call) for call in calls)
    printed = [_describe_printing(call) for call in calls if _prints_stored_secrets(call)]
    shown = [
        finding.describe()
        for call in calls
        if shows_unknown or read_program(call) not in LOOP_KEYWORDS
        for finding in _list_shown_secrets(call)
    ]
    fed = [finding.describe() for call in calls for finding in _list_fed_secrets(call)]

    return [*printed, *shown, *fed]


def list_certain_secrets(paths: Sequence[str], cwd: str | None, is_local: bool) -> list[SecretFinding]:
    """The paths that are secret files for certain, each judged once; a possible secret on another machine is left
    out, since a guard that refuses could not tell it from a plain file."""
    findings = [find_secret_file(path, cwd, is_local) for path in dict.fromkeys(paths)]

    return [finding for finding in findings if finding is not None and finding.is_certain()]


def _read_object_path(text: str) -> str:
    """The path after the last ":" of a word that is no web address, as Git's `HEAD:.env` and scp's `host:.env`
    name a file."""
    return "" if URL_SCHEME_PATTERN.match(text) else text.rpartition(_OBJECT_PATH_SEPARATOR)[2]


def read_file_url_path(text: str) -> str:
    """The local path a `file://` address names, or "" for any other text."""
    return unquote(urlparse(text).path) if text.startswith(_FILE_URL_PREFIX) else ""


def _is_masked_read_call(call: CommandCall) -> bool:
    """A call that runs the installed masked reader, which prints no value it cannot show safely; on another machine
    the script is known by its place in the configuration folder."""
    index = find_script_index(call.argv, _MASKED_READ_SCRIPT)
    script = call.argv[index] if index >= 0 else ""

    if not script:
        return False
    elif is_remote(call):
        return Path(script).parts[-len(_INSTALLED_SCRIPT_PARTS) :] == _INSTALLED_SCRIPT_PARTS
    else:
        return _resolve(join_cwd(call, script)) == _resolve(
            str(get_config_directory() / _SCRIPTS_FOLDER / _MASKED_READ_SCRIPT)
        )


def _sees_names_only(call: CommandCall) -> bool:
    git_command = parse_git_command(call.argv, call.cwd)

    return (
        read_program(call) in _CONTENT_FREE_PROGRAMS
        or (git_command is not None and git_command.subcommand in _NAME_ONLY_GIT_ACTIONS)
        or _finds_names_only(call)
    )


def _finds_names_only(call: CommandCall) -> bool:
    """find prints the names it finds and shows content only through a program it runs on them (`-exec` and its kin),
    so its tests name no file it shows; an ssh search's `-not -path '*/node_modules/*'` was refused as the secret
    names that pattern could match (2026-12-01)."""
    return read_program(call) == FIND_PROGRAM and FIND_EXEC_ACTIONS.isdisjoint(call.argv[1:])


def _list_read_words(call: CommandCall) -> list[str]:
    """The words after the program, without the key file ssh and its kin sign in with, which they read themselves
    like a program reading its own settings."""
    arguments = call.argv[1:]
    key_files = (
        {index + 1 for index, argument in enumerate(arguments) if argument == _SSH_KEY_OPTION}
        if read_program(call) in SSH_FAMILY
        else set()
    )

    return [argument for index, argument in enumerate(arguments) if index not in key_files]


def _list_named_files(words: Sequence[str]) -> list[str]:
    """The files the words may name: each word, the value after "=", the file after "@" that curl and its kin read,
    the path after a Git revision's or a remote copy's ":", as in `HEAD:.env`, and the path a `file://` address
    names."""
    names = [
        name
        for word in words
        for value in [word.split(VALUE_SEPARATOR, 1)[-1]]
        for name in (
            word,
            value,
            value.rsplit(_FILE_VALUE_PREFIX, 1)[-1],
            _read_object_path(value),
            read_file_url_path(value),
        )
    ]

    return [
        name for name in dict.fromkeys(names) if name and not name.startswith(OPTION_PREFIX) and not is_hidden(name)
    ]


def is_secret_file(path: str, cwd: str | None, is_local: bool) -> bool:
    return find_secret_file(path, cwd, is_local) is not None


def find_secret_file(path: str, cwd: str | None, is_local: bool) -> SecretFinding | None:
    """Judge both the requested path and the one its links lead to, since a link must not lose the protection of the
    name it was asked by; a device such as /dev/stdout, which may lead to the hook's own output, holds no file to
    judge. A file on another machine or in a folder only the run decides is judged by its name and the
    end of a store's path, where a name whose files hold credentials only sometimes is a possible secret. A file that
    cannot be read raises, so a guard refuses or asks instead of reading it as clean (plan v2; the stores and the
    unknown folders by review of the code, 2026-11-30)."""
    full_path = join_folder(cwd, path)

    if URL_SCHEME_PATTERN.match(path) or os.path.abspath(full_path).startswith(_DEVICE_FOLDER):
        return None
    elif is_local and not is_unplaced_path(full_path):
        candidates = dict.fromkeys([os.path.abspath(full_path), os.path.realpath(full_path)])
        findings = [finding for finding in map(_judge_local_file, candidates) if finding is not None]

        return findings[0] if findings else None
    else:
        finding = _judge_unread_file(full_path)

        return replace(finding, path=path) if finding is not None else None


def _is_in_store_folder(path: str) -> bool:
    """Whether a folder is one the store list gives whole, such as ~/.gnupg, or lies inside one."""
    resolved = _resolve(path).casefold()
    folders = [
        _resolve(store.removesuffix(_STORE_FOLDER_SUFFIX)).casefold()
        for store in list_credential_stores()
        if store.endswith(_STORE_FOLDER_SUFFIX)
    ]

    return any(resolved == folder or resolved.startswith(folder + os.sep) for folder in folders)


def _judge_local_file(path: str) -> SecretFinding | None:
    """A public key, and a device or pipe, hold nothing to hide; a folder counts only inside a store folder or above
    what this computer's own rules refuse."""
    if is_denied_here(path):
        return SecretFinding(path, SecretKind.STORE, _DENIED_HERE_DETAIL)
    elif path.lower().endswith(_PUBLIC_KEY_SUFFIX):
        return None
    elif os.path.isdir(path):
        return SecretFinding(path, SecretKind.STORE, _STORE_FOLDER_DETAIL) if _is_in_store_folder(path) else None
    elif os.path.exists(path) and not os.path.isfile(path):
        return None
    elif is_credential_store(path):
        return SecretFinding(path, SecretKind.STORE, "")
    else:
        return _judge_file_name(path, functools.partial(read_file_head, path)) or _judge_file_content(path)


def _judge_unread_file(path: str) -> SecretFinding | None:
    """A path in another machine's home folder, such as /home/alice/.npmrc, is matched to the store list as a path in
    this one's (review of the code, 2026-12-01)."""
    home_path = _read_home_path(path)
    is_store = (
        _may_be_credential_store(path)
        if is_unplaced_path(path)
        else is_credential_store(path) or (bool(home_path) and is_credential_store(home_path))
    )

    if is_denied_here(path) and not is_unplaced_path(path):
        return SecretFinding(path, SecretKind.STORE, _DENIED_HERE_DETAIL)
    elif path.lower().endswith(_PUBLIC_KEY_SUFFIX):
        return None
    elif is_store:
        return SecretFinding(path, SecretKind.STORE, "")
    else:
        return _judge_unread_name(path)


def _judge_unread_name(path: str) -> SecretFinding | None:
    """The name rules alone, where a name the commit check would decide by its content is a possible secret."""
    content_reads: list[str] = []
    named = _judge_file_name(path, functools.partial(_note_content_read, content_reads, path))

    if named is None and content_reads:
        return SecretFinding(path, SecretKind.POSSIBLE, "")
    else:
        return named


def _judge_file_name(path: str, read_content: ContentReader) -> SecretFinding | None:
    """The commit check's name rules, which read the head of a file whose name only sometimes holds a key, and the
    names of the app connection keys that leaked on 2026-11-30."""
    name = os.path.basename(path).lower()

    if name in _APP_KEY_NAMES:
        return SecretFinding(path, SecretKind.NAME, _APP_KEY_DETAIL)
    elif name.endswith(_TOKEN_FILE_SUFFIX):
        return SecretFinding(path, SecretKind.NAME, _TOKEN_FILE_DETAIL)
    else:
        reason = get_credential_reason(path, read_content)

        return SecretFinding(path, SecretKind.NAME, reason) if reason is not None else None


def _judge_file_content(path: str) -> SecretFinding | None:
    text = _read_config_text(path)
    kinds = find_content_secrets(text, os.path.basename(path)) if text else []

    return SecretFinding(path, SecretKind.CONTENT, _DETAIL_SEPARATOR.join(kinds)) if kinds else None


def _read_config_text(path: str) -> str:
    """The text of a file named like a settings file and no larger than 1 MiB, or "" for any other file and one that
    is gone; a file it cannot open raises."""
    is_candidate = is_config_name(path) and os.path.isfile(path) and os.path.getsize(path) <= _CONTENT_READ_LIMIT
    content = _read_bytes(path) if is_candidate else b""

    if is_binary_content(content) or content.startswith(_SHEBANG_START):
        return ""
    else:
        return decode_text(content)


def is_binary_content(content: bytes) -> bool:
    return _BINARY_MARK in content


def decode_text(content: bytes) -> str:
    return content.decode(_TEXT_ENCODING, _DECODE_ERRORS)


def _read_bytes(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return b""


def _read_home_path(path: str) -> str:
    found = _HOME_PATH_PATTERN.fullmatch(path)

    return f"{_HOME_PREFIX}{found.group('rest') or found.group('root_rest')}" if found is not None else ""


def _may_be_credential_store(path: str) -> bool:
    """Whether what can be read of a path in an unknown folder matches an end of a store's path that tells it apart,
    from a part that holds a name rather than only a wildcard."""
    end = path.removeprefix(RUN_TIME_PREFIX).casefold()
    stores = [Path(_resolve(store).casefold()).parts for store in list_credential_stores()]
    tails = [
        os.path.join(*parts[index:])
        for parts in stores
        for index in range(1, len(parts))
        if parts[index].strip(_WILDCARD_MARK) and is_distinctive_end(parts, index)
    ]

    return any(fnmatch.fnmatchcase(end, tail) for tail in tails)


def _note_content_read(content_reads: list[str], path: str) -> None:
    content_reads.append(path)


def _prints_secrets(call: CommandCall) -> bool:
    """A command that prints stored credentials, or a listing of the environment, which holds the session's tokens."""
    return _prints_stored_secrets(call) or _lists_environment(call)


def _prints_stored_secrets(call: CommandCall) -> bool:
    """A command that prints stored credentials, or a keychain lookup that prints the password."""
    program = read_program(call)
    operands = list_operands(call)
    letters = {letter for argument in call.argv[1:] if is_short_option(argument) for letter in argument[1:]}

    if program == KEYCHAIN_PROGRAM:
        return operands[:1] == [_KEYCHAIN_DUMP] or (
            bool(operands) and operands[0] in _KEYCHAIN_LOOKUPS and bool(letters & _KEYCHAIN_PRINT_LETTERS)
        )
    else:
        return not is_gh_help_call(call) and (
            any(names_action(call, action) for action in _SECRET_PRINTING_ACTIONS)
            or (names_action(call, _GH_AUTH_STATUS) and bool(_GH_TOKEN_OPTIONS.intersection(call.argv)))
        )


def _lists_environment(call: CommandCall) -> bool:
    """printenv, env, declare, and typeset given no name or a secret one, bare set, and export with nothing but -p
    print the variables that hold the session's tokens."""
    program = read_program(call)
    names = [operand for operand in list_operands(call) if VALUE_SEPARATOR not in operand]

    if program == _SET_PROGRAM:
        return len(call.argv) == 1
    elif program == _EXPORT_PROGRAM:
        return all(argument == _EXPORT_PRINT_OPTION for argument in call.argv[1:])
    elif program in _ENVIRONMENT_LISTERS:
        return not names or any(map(is_secret_variable_name, names))
    else:
        return False


def _describe_printing(call: CommandCall) -> str:
    command = " ".join([read_program(call), *list_operands(call)[:2]])

    return _PRINTING_REASON.format(command=command)


def _list_shown_secrets(call: CommandCall) -> list[SecretFinding]:
    """A program that uses, moves, or edits a file still shows it when the call sends it to the terminal, as `scp
    host:.env /dev/stdout` does."""
    use = _read_program_use(call)
    is_shown = use == _ProgramUse.SHOWS or (use != _ProgramUse.LISTS and _names_output_device(call))

    return list_certain_secrets(_list_shown_paths(call), call.cwd, not is_remote(call)) if is_shown else []


def _list_fed_secrets(call: CommandCall) -> list[SecretFinding]:
    """The files a call's `<` feeds to the program, which reach its output unless the program only counts or names,
    as `wc -l < .env` does."""
    paths = [path for source in call.input_files for path in _expand_wildcards(call, source)]

    return (
        list_certain_secrets(paths, call.cwd, not is_remote(call))
        if _read_program_use(call) != _ProgramUse.LISTS
        else []
    )


def _shows_unknown_word(call: CommandCall) -> bool:
    return _read_program_use(call) == _ProgramUse.SHOWS and (
        bool(call.dynamic_words) or any(map(is_hidden, call.input_files))
    )


def _read_program_use(call: CommandCall) -> _ProgramUse:
    """Git shows content only through the actions that print files or changes; any other Git action moves files."""
    program = read_program(call)
    git_command = parse_git_command(call.argv, call.cwd)

    if _sees_names_only(call) or _is_masked_read_call(call):
        return _ProgramUse.LISTS
    elif _prints_archive_members(call):
        return _ProgramUse.SHOWS
    elif program in _CONSUMING_PROGRAMS:
        return _ProgramUse.CONSUMES
    elif program in _MOVING_PROGRAMS or (
        git_command is not None and git_command.subcommand not in _SHOWING_GIT_ACTIONS
    ):
        return _ProgramUse.MOVES
    elif program in _IN_PLACE_EDITORS and _edits_in_place(call):
        return _ProgramUse.EDITS
    else:
        return _ProgramUse.SHOWS


def _prints_archive_members(call: CommandCall) -> bool:
    """unzip's `-p` and `-c` and tar's `-O` print the files they take out instead of writing them; tar also takes
    its letters without a dash as its first word."""
    program = read_program(call)
    arguments = call.argv[1:]
    letters = {letter for argument in arguments if is_short_option(argument) for letter in argument[1:]}
    bundled = set(arguments[0]) if arguments and not arguments[0].startswith(OPTION_PREFIX) else set()

    if program == _UNZIP_PROGRAM:
        return bool(letters & _UNZIP_PRINT_LETTERS)
    elif program in _TAR_PROGRAMS:
        return _TAR_PRINT_OPTION in arguments or _TAR_PRINT_LETTER in letters | bundled
    else:
        return False


def _edits_in_place(call: CommandCall) -> bool:
    """sed's `-i`, alone, with a backup suffix, or in a group of letters, and `--in-place`; perl's `-i` counts as
    showing, since its code can print each line it edits to the terminal, as `warn` does (review of the code,
    2026-12-01)."""
    return any(
        word.partition(VALUE_SEPARATOR)[0] == _IN_PLACE_OPTION or (is_short_option(word) and _IN_PLACE_LETTER in word)
        for word in call.argv[1:]
    )


def _names_output_device(call: CommandCall) -> bool:
    return any(device in word for word in call.argv[1:] for device in _OUTPUT_DEVICES)


def _list_shown_paths(call: CommandCall) -> list[str]:
    """The files a call may show: the words after its program without a search's pattern and a file an option hands
    to the program to use, and the strings in the code an interpreter gets inline."""
    program = read_program(call)
    consumed = _CONSUMING_LONG_OPTIONS | _CONSUMING_SHORT_OPTIONS.get(program, frozenset())
    read_words = _drop_find_exclusions(program, _list_read_words(call))
    words = _drop_option_values(_drop_pattern(program, read_words), consumed)
    strings = [match.group(2) for match in _CODE_STRING_PATTERN.finditer(read_inline_code(call))]
    paths = [path for path in [*_list_named_files(words), *strings] if _may_be_path(call, path)]

    return [expanded for path in paths for expanded in _expand_wildcards(call, path)]


def _drop_pattern(program: str, words: list[str]) -> list[str]:
    """grep, rg, jq, awk, sed, and perl take a pattern, filter, or script first unless an option gave it, and a
    pattern such as `.env` named no file in a week of replayed calls (plan v2); the text an option gives, as grep's
    `-e .env` or diff's `--label .env`, names none either (review of the code, 2026-12-01)."""
    gives_pattern = any(word.partition(VALUE_SEPARATOR)[0] in _PATTERN_OPTIONS for word in words)
    kept = _drop_option_values(words, _TEXT_VALUE_OPTIONS.get(program, frozenset()))
    first = next((index for index, word in enumerate(kept) if not word.startswith(OPTION_PREFIX)), None)

    if program in _PATTERN_FIRST_PROGRAMS and not gives_pattern:
        return [word for index, word in enumerate(kept) if index != first]
    else:
        return kept


def _drop_find_exclusions(program: str, words: list[str]) -> list[str]:
    """A find that runs a program on what it finds shows the files its tests keep, not those `-not -path X`,
    `! -name X`, or `-path X -prune` leave out."""
    if program == FIND_PROGRAM:
        excluded = {index + 1 for index in range(len(words) - 1) if _is_find_exclusion(words, index)}

        return [word for index, word in enumerate(words) if index not in excluded]
    else:
        return words


def _is_find_exclusion(words: list[str], index: int) -> bool:
    """Whether the test at the index leaves out what its pattern matches: a negated test, or one `-prune` follows."""
    is_negated = index > 0 and words[index - 1] in _FIND_NEGATIONS
    is_pruned = words[index + 2 : index + 3] == [_FIND_PRUNE]

    return words[index] in _FIND_PATTERN_TESTS and (is_negated or is_pruned)


def _drop_option_values(words: list[str], options: frozenset[str]) -> list[str]:
    """The words without the options given and their values, as the next word or after "="."""
    values = {index + 1 for index, word in enumerate(words) if word in options}

    return [
        word
        for index, word in enumerate(words)
        if index not in values and word.partition(VALUE_SEPARATOR)[0] not in options
    ]


def _expand_wildcards(call: CommandCall, path: str) -> list[str]:
    """A wildcard word stands for the files it matches, as the shell expands it: here those in the folder, and on
    another machine or in a folder only the run decides, the secret file names it could match (review of the code,
    2026-12-01)."""
    full_path = os.path.expanduser(join_cwd(call, path))

    if not any(mark in path for mark in _WILDCARD_MARKS):
        return [path]
    elif is_remote(call) or is_unplaced_path(full_path):
        folder, separator, pattern = path.rpartition(_PATH_SEPARATOR)
        names = [name for name in _SECRET_NAME_SAMPLES if fnmatch.fnmatchcase(name, pattern)]

        return [path, *(f"{folder}{separator}{name}" for name in names)]
    else:
        return [path, *sorted(glob.glob(full_path))[:_WILDCARD_MATCH_LIMIT]]


def _may_be_path(call: CommandCall, word: str) -> bool:
    """A word with a line break is text, and one with a space is a path only when such a file is there, since a title
    or message that ends in ".env" names no file; a path on another machine cannot be looked up."""
    if LINE_BREAK in word:
        return False
    elif any(character.isspace() for character in word):
        return is_remote(call) or os.path.lexists(join_cwd(call, word))
    else:
        return True


def names_secret_variable(text: str) -> bool:
    names = [match.group(1) or match.group(2) for match in _PLAIN_VARIABLE_PATTERN.finditer(text)]

    return any(map(is_secret_variable_name, names))
