"""Where secrets live on this computer: the credential stores, the files this computer's settings refuse to read,
the names of key and token files, and settings files whose content holds secret values, judged without reading a
shell line, so the secret read guard and the shared shell parser use one definition and the parser follows no file
whose values the guard keeps from the conversation (plan-secret-mask-v2, 2026-12-01)."""

from __future__ import annotations

import fnmatch
import functools
import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from secret_files import ContentReader, get_credential_reason
from secret_text import find_content_secrets, is_config_name
from skill_gate_records import get_config_directory

DENIED_HERE_DETAIL = "this computer's settings refuse reading it"
PUBLIC_KEY_SUFFIX = ".pub"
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
_TEXT_ENCODING = "utf-8"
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
_STORE_FOLDER_SUFFIX = "/**"
_CONTENT_READ_LIMIT = 1024 * 1024
_BINARY_MARK = b"\x00"
_SHEBANG_START = b"#!"
_DECODE_ERRORS = "replace"
_DETAIL_SEPARATOR = ", "


class SecretKind(str, Enum):
    STORE = "a credential store the settings refuse to read"
    NAME = "a credential file by its name"
    CONTENT = "a file whose content holds secret-looking values"
    POSSIBLE = "a file whose name holds credentials only sometimes, on a machine or in a folder not read here"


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


def is_credential_store(path: str) -> bool:
    resolved = resolve_path(path).casefold()

    return any(fnmatch.fnmatchcase(resolved, resolve_path(store).casefold()) for store in list_credential_stores())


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


def resolve_path(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def is_in_store_folder(path: str) -> bool:
    """Whether a folder is one the store list gives whole, such as ~/.gnupg, or lies inside one."""
    resolved = resolve_path(path).casefold()
    folders = [
        resolve_path(store.removesuffix(_STORE_FOLDER_SUFFIX)).casefold()
        for store in list_credential_stores()
        if store.endswith(_STORE_FOLDER_SUFFIX)
    ]

    return any(resolved == folder or resolved.startswith(folder + os.sep) for folder in folders)


def judge_file_name(path: str, read_content: ContentReader) -> SecretFinding | None:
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


def find_file_secret(path: str, read_content: ContentReader) -> SecretFinding | None:
    """A file judged by its place, its name, and, for a file named like a settings file, its content, read through
    `read_content`, so the secret read guard and the shell parser judge a file alike and the parser judges the very
    text it would follow (review of the commit for plan-secret-mask-v2, 2026-12-01)."""
    if is_denied_here(path):
        return SecretFinding(path, SecretKind.STORE, DENIED_HERE_DETAIL)
    elif path.lower().endswith(PUBLIC_KEY_SUFFIX):
        return None
    elif is_credential_store(path):
        return SecretFinding(path, SecretKind.STORE, "")
    else:
        return judge_file_name(path, read_content) or _judge_file_content(path, read_content)


def read_file_bytes(path: str) -> bytes | None:
    """A file's bytes up to one past the content limit, or None when there is no file there; any other failure to read
    it raises, so a guard refuses instead of reading the file as clean."""
    try:
        with open(path, "rb") as handle:
            return handle.read(_CONTENT_READ_LIMIT + 1)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _judge_file_content(path: str, read_content: ContentReader) -> SecretFinding | None:
    text = _read_config_text(path, read_content)
    kinds = find_content_secrets(text, os.path.basename(path)) if text else []

    return SecretFinding(path, SecretKind.CONTENT, _DETAIL_SEPARATOR.join(kinds)) if kinds else None


def _read_config_text(path: str, read_content: ContentReader) -> str:
    """The text of a file named like a settings file and no larger than 1 MiB, or "" for any other file and one that
    is gone."""
    content = (read_content() or b"") if is_config_name(path) else b""

    if len(content) > _CONTENT_READ_LIMIT or is_binary_content(content) or content.startswith(_SHEBANG_START):
        return ""
    else:
        return decode_text(content)


def is_binary_content(content: bytes) -> bool:
    return _BINARY_MARK in content


def decode_text(content: bytes) -> str:
    return content.decode(_TEXT_ENCODING, _DECODE_ERRORS)
