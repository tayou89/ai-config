"""Decide whether a file holds credentials that must never be committed.

Shared by the shell guard hook (staging) and claude-commit.py (the
final staged set). Names that always hold secrets are matched by name;
names that only sometimes do (.pem, .key, .json, registry configs) are
matched only when their content carries a private key or a token.
Example and template copies (.env.example, secrets.sample.json) pass.

It also names the variables that hold secrets, for the shell parser, which never
reads their values, and for the checks that mask tool results.
"""

from __future__ import annotations

import errno
import functools
import os
import posixpath
import re
from typing import Callable, Final, Optional

ContentReader = Callable[[], Optional[bytes]]

MAX_CONTENT_BYTES = 64 * 1024
ENV_FILE_NAME = ".env"
ENV_FILE_PREFIX = ".env."
ENV_FILE_SUFFIX = ".env"
DIRENV_FILE_NAME = ".envrc"
EXEMPT_NAME_PARTS = frozenset({
    "example",
    "examples",
    "sample",
    "samples",
    "template",
    "templates",
    "tmpl",
    "tpl",
    "dist",
    "default",
    "defaults",
    "schema",
})
PRIVATE_KEY_NAMES = frozenset({
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_ecdsa_sk",
    "id_ed25519_sk",
})
KEY_STORE_SUFFIXES = (".p12", ".pfx", ".jks", ".keystore", ".ppk", ".p8", ".kdbx")
CREDENTIAL_NAMES = frozenset({
    ".git-credentials",
    ".netrc",
    "_netrc",
    ".pgpass",
    ".htpasswd",
    "credentials.json",
})
CREDENTIAL_NAME_PATTERNS = (
    re.compile(r"^client_secret.*\.json$"),
    re.compile(r"^service[-_]account.*\.json$"),
    re.compile(r"\.tfstate(?:\.backup)?$"),
)
CREDENTIAL_PATH_SUFFIXES = ("/.aws/credentials", "/.docker/config.json", "/.kube/config")
PRIVATE_KEY_CONTENT_SUFFIXES = (".pem", ".key", ".json")
PRIVATE_KEY_PATTERN = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
TOKEN_CONFIG_NAMES = frozenset({".npmrc", ".yarnrc.yml", ".pypirc"})
TOKEN_CONTENT_PATTERN = re.compile(
    rb"(?im)^[ \t]*[^#;\n]*(?:_authtoken|_auth|_password|npmauthtoken|password)[ \t]*[=:]"
)
REASON_ENV_FILE = "environment file"
REASON_PRIVATE_KEY = "private key"
REASON_KEY_STORE = "key store"
REASON_CREDENTIAL_FILE = "credential file"
REASON_PRIVATE_KEY_CONTENT = "contains a private key"
REASON_TOKEN_CONTENT = "contains a registry token or password"
API_KEY_KIND = "API secret key"
# An API key needs a digit and a capital letter, checked on the found run rather than looked ahead for from each
# "sk-", which went through a long run once from each and took 1.2 s on 40,000 characters (2026-12-23).
_API_KEY_REQUIRED_PATTERNS = (re.compile(r"[0-9]"), re.compile(r"[A-Z]"))
_SECRET_TOKEN_PATTERNS = (
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    (API_KEY_KIND, re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Stripe live key", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{24,}")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("Figma token", re.compile(r"\bfigd_[A-Za-z0-9_-]{40,}")),
)
SHOWN_TOKEN_PREFIX_LENGTH = 6
STAGED_DIFF_ARGUMENTS = (
    "-c",
    "core.quotepath=false",
    "diff",
    "--cached",
    "--no-color",
    "--no-ext-diff",
    "--unified=0",
    "--diff-filter=d",
)
DIFF_FILE_PREFIX = "diff --git "
DIFF_NEW_PATH_PREFIX = "+++ "
DIFF_HUNK_PREFIX = "@@"
DIFF_ADDED_PREFIX = "+"
DIFF_NEW_SIDE_PREFIX = "b/"
DIFF_PATH_QUOTE = '"'
DIFF_PATH_END = "\t"
_SECRET_NAME_PARTS = frozenset(
    {"TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS", "AUTH"}
)
_SECRET_NAME_PAIRS = frozenset({("API", "KEY"), ("ACCESS", "KEY"), ("PRIVATE", "KEY")})
_NAME_PART_SEPARATOR = "_"
_MISSING_FILE_ERRORS = (FileNotFoundError, IsADirectoryError, NotADirectoryError)
_READ_MODE: Final = "rb"
# A folder on the way needs only search permission, not read (POSIX open): O_SEARCH on macOS, O_PATH on Linux.
_FOLDER_FLAGS: int = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY)) | os.O_DIRECTORY
_VARIABLE_REFERENCE_PATTERN = re.compile(
    r"\$\{(?:[#!^=~+]*\([^)]*\))?[#!^=~+]*([A-Za-z_][A-Za-z0-9_]*)|\$[\^=~]*([A-Za-z_][A-Za-z0-9_]*)"
)


def get_credential_reason(path: str, read_content: ContentReader) -> str | None:
    normalized = "/" + path.replace("\\", "/").lstrip("/")
    name = posixpath.basename(normalized).lower()
    name_parts = frozenset(name.split("."))

    if name_parts & EXEMPT_NAME_PARTS:
        return None
    elif _is_env_file(name):
        return REASON_ENV_FILE
    elif name in PRIVATE_KEY_NAMES:
        return REASON_PRIVATE_KEY
    elif name.endswith(KEY_STORE_SUFFIXES):
        return REASON_KEY_STORE
    elif _is_credential_name(name) or normalized.lower().endswith(CREDENTIAL_PATH_SUFFIXES):
        return REASON_CREDENTIAL_FILE
    elif name.endswith(PRIVATE_KEY_CONTENT_SUFFIXES):
        return _find_content_reason(read_content, PRIVATE_KEY_PATTERN, REASON_PRIVATE_KEY_CONTENT)
    elif name in TOKEN_CONFIG_NAMES:
        return _find_content_reason(read_content, TOKEN_CONTENT_PATTERN, REASON_TOKEN_CONTENT)
    else:
        return None


def find_added_secret_tokens(diff_text: str) -> list[str]:
    """Describe each live-looking token on an added line of a unified diff, showing only its prefix.

    Header lines come only before a file's first hunk, so an added line that
    itself starts with "++ " is still read as content.
    """
    findings: list[str] = []
    path = ""
    in_hunk = False

    for line in diff_text.splitlines():
        if line.startswith(DIFF_FILE_PREFIX):
            in_hunk = False
        elif not in_hunk and line.startswith(DIFF_NEW_PATH_PREFIX):
            path = read_diff_path(line[len(DIFF_NEW_PATH_PREFIX) :])
        elif line.startswith(DIFF_HUNK_PREFIX):
            in_hunk = True
        elif in_hunk and line.startswith(DIFF_ADDED_PREFIX):
            findings.extend(describe_token(path, kind, token) for kind, token in find_secret_tokens(line))
    return findings


def read_diff_path(text: str) -> str:
    unquoted = text.strip(DIFF_PATH_QUOTE) if text.startswith(DIFF_PATH_QUOTE) else text.removesuffix(DIFF_PATH_END)

    return unquoted.removeprefix(DIFF_NEW_SIDE_PREFIX)


def describe_token(path: str, kind: str, token: str) -> str:
    return f"{path}: {kind} ({token[:SHOWN_TOKEN_PREFIX_LENGTH]}…)"


def find_secret_tokens(text: str) -> list[tuple[str, str]]:
    return [
        (kind, match.group(0))
        for kind, pattern in _SECRET_TOKEN_PATTERNS
        for match in pattern.finditer(text)
        if _has_required_characters(kind, match.group(0))
    ]


def _has_required_characters(kind: str, token: str) -> bool:
    return kind != API_KEY_KIND or all(pattern.search(token) is not None for pattern in _API_KEY_REQUIRED_PATTERNS)


def read_file_head(path: str) -> bytes | None:
    """A file's first bytes, or None when there is no file there to stage; any other failure to read it raises, so
    a check that must see the content refuses instead of reading it as clean (user decision, 2026-11-24)."""
    return read_file_start(path, MAX_CONTENT_BYTES)


def read_file_start(path: str, limit: int) -> bytes | None:
    """A file's first bytes up to `limit`, or None when there is no file there; any other failure to read it raises,
    so a guard refuses instead of reading the file as clean. A path the system refuses whole as too long is followed one
    part at a time: a long command word that only looks like a name, such as a search pattern, stopped the bypass
    guard's secret check (its error lines, 2026-12-05), while a real file that deep must still be read."""
    try:
        with open(path, _READ_MODE) as handle:
            return handle.read(limit)
    except _MISSING_FILE_ERRORS:
        return None
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            return _read_start_by_parts(path, limit)
        else:
            raise


def is_secret_variable_name(name: str) -> bool:
    parts = name.upper().split(_NAME_PART_SEPARATOR)

    return bool(_SECRET_NAME_PARTS.intersection(parts)) or any(
        tuple(parts[index : index + 2]) in _SECRET_NAME_PAIRS for index in range(len(parts) - 1)
    )


def names_secret_variable(text: str) -> bool:
    """Whether a text refers to a secret-looking variable, as `$NAME`, `${NAME}`, `${#NAME}`, or `${!NAME}`."""
    names = [match.group(1) or match.group(2) for match in _VARIABLE_REFERENCE_PATTERN.finditer(text)]

    return any(map(is_secret_variable_name, names))


def _read_start_by_parts(path: str, limit: int) -> bytes | None:
    """Open each part of the path from the folder before it, as `openat` lets a program reach a file deeper than the
    path limit (POSIX.1-2008), so a file a program could read there is still judged; a path that ends in a slash
    names a folder, as it does for `open`."""
    parts = [part for part in path.split(os.sep) if part]
    names_folder = path.endswith(os.sep) or not parts
    folder = os.open(os.sep if os.path.isabs(path) else os.curdir, _FOLDER_FLAGS)

    try:
        for part in parts if names_folder else parts[:-1]:
            previous, folder = folder, _open_part(part, _FOLDER_FLAGS, folder)

            os.close(previous)
        return None if names_folder else _read_start_in_folder(parts[-1], folder, limit)
    except _MISSING_FILE_ERRORS:
        return None
    finally:
        os.close(folder)


def _read_start_in_folder(name: str, folder: int, limit: int) -> bytes:
    with open(name, _READ_MODE, opener=functools.partial(_open_part, folder=folder)) as handle:
        return handle.read(limit)


def _open_part(part: str, flags: int, folder: int) -> int:
    """One part of a path opened in its folder. A part the system refuses itself as too long names no file there, as
    for every program, so it reads as missing; a link whose target makes the path too long still names a file (POSIX
    `open`, ENAMETOOLONG), so that error raises."""
    try:
        return os.open(part, flags, dir_fd=folder)
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG and _is_name_too_long(part, folder):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), part) from error
        else:
            raise


def _is_name_too_long(part: str, folder: int) -> bool:
    try:
        os.lstat(part, dir_fd=folder)
    except OSError as error:
        return error.errno == errno.ENAMETOOLONG
    else:
        return False


def _find_content_reason(read_content: ContentReader, pattern: re.Pattern[bytes], reason: str) -> str | None:
    content = read_content()

    if content and pattern.search(content[:MAX_CONTENT_BYTES]):
        return reason
    else:
        return None


def _is_env_file(name: str) -> bool:
    is_dotenv = name == ENV_FILE_NAME or name.startswith(ENV_FILE_PREFIX)

    return is_dotenv or name.endswith(ENV_FILE_SUFFIX) or name == DIRENV_FILE_NAME


def _is_credential_name(name: str) -> bool:
    return name in CREDENTIAL_NAMES or any(pattern.search(name) for pattern in CREDENTIAL_NAME_PATTERNS)
