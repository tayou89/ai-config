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
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from secret_files import ContentReader, get_credential_reason, read_file_start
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
WHOLE_FOLDER_SUFFIX = "/**"
_WILDCARD_ONLY_NAMES = frozenset({"", "*", "**"})
_RECURSIVE_RULE_MARK = "**"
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
_NO_MATCH_PATTERN = r"(?!)"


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
    return _compile_resolved_stores(*_read_store_key()).match(resolve_path(path).casefold()) is not None


def list_resolved_stores() -> tuple[str, ...]:
    """The stores with the home folder and links resolved, kept while the stores and the home folder stay the same,
    since a long shell line judged each of its paths against every store resolved again (125,852 resolutions in one
    bypass guard judgment, 2026-12-29); the guard or parser that starts a judgment clears them
    (clear_resolved_stores), so a link changed since the last judgment is followed anew."""
    return _resolve_stores(*_read_store_key())


def _read_store_key() -> tuple[tuple[str, ...], str]:
    return list_credential_stores(), os.path.expanduser("~")


@functools.cache
def _resolve_stores(stores: tuple[str, ...], home: str) -> tuple[str, ...]:
    """`home` keys the cache only, since resolve_path expands "~" from it."""
    return tuple(resolve_path(store).casefold() for store in stores)


@functools.cache
def _resolve_store_folders(stores: tuple[str, ...], home: str) -> tuple[str, ...]:
    return tuple(
        resolve_path(store.removesuffix(_STORE_FOLDER_SUFFIX)).casefold()
        for store in stores
        if store.endswith(_STORE_FOLDER_SUFFIX)
    )


@functools.cache
def _compile_resolved_stores(stores: tuple[str, ...], home: str) -> re.Pattern[str]:
    """One pattern for every store, as `_compile_store_ends` in secret_reads.py makes for their ends."""
    expressions = [fnmatch.translate(store) for store in _resolve_stores(stores, home)]

    return re.compile("|".join(expressions) or _NO_MATCH_PATTERN)


@functools.cache
def _compile_own_rules(rules: tuple[str, ...], home: str) -> tuple[re.Pattern[str], ...]:
    """`home` keys the cache only, since _expand_rule expands "~" from it."""
    return tuple(_compile_rule(_expand_rule(rule)) for rule in rules)


def clear_resolved_stores() -> None:
    _resolve_stores.cache_clear()
    _resolve_store_folders.cache_clear()
    _compile_resolved_stores.cache_clear()
    _compile_own_rules.cache_clear()


@dataclass(frozen=True)
class PathRules:
    """The store list and this computer's deny rules, read once for a guard that judges every file under a folder:
    reading them for each file, and resolving each file again, took 5.7 seconds for a folder of 83,000 entries,
    its names alone 0.3 seconds (2026-12-29)."""

    stores: re.Pattern[str]
    own_rules: tuple[re.Pattern[str], ...]

    def judge(self, written: str, resolved: str, read_content: ContentReader) -> SecretFinding | None:
        """A file judged as find_file_secret judges it, from its path as written and with its links already
        resolved. Only the name rules read content, the head of a key or a token settings file, which are few; a
        settings file's own content is not read, since a folder of packages holds thousands (plan v2, 2026-12-29)."""
        targets = dict.fromkeys([written.casefold(), resolved.casefold()])

        if any(pattern.fullmatch(target) for pattern in self.own_rules for target in targets):
            return SecretFinding(written, SecretKind.STORE, DENIED_HERE_DETAIL)
        elif resolved.lower().endswith(PUBLIC_KEY_SUFFIX):
            return None
        elif self.stores.match(resolved.casefold()) is not None:
            return SecretFinding(written, SecretKind.STORE, "")
        else:
            named = (judge_file_name(path, read_content) for path in targets)

            return next((SecretFinding(written, finding.kind, finding.detail) for finding in named if finding), None)


def read_path_rules() -> PathRules:
    stores, home = _read_store_key()

    return PathRules(_compile_resolved_stores(stores, home), _compile_own_rules(tuple(_list_own_rules()), home))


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
    return _is_denied_by(path, _is_folder_above_rule)


def is_within_denied_rule(path: str) -> bool:
    """Whether such a rule names a path, or a folder is or lies inside a rule's folder; a folder that only holds one
    deeper down, as the home folder and the root do, is left out, for the strings in an interpreter's inline code,
    which name such a folder to build a path or split text far more often than to search it (user decision
    2026-12-20, "2. 추천대로 해줘": 좁혀서 빼기)."""
    return _is_denied_by(path, _is_folder_within_rule)


def names_denied_folder(text: str) -> bool:
    """Whether a text holds, as a part of a path, the last name of a folder this computer's own read deny rules refuse,
    as `.config/ttogallae-server/key` and a lone `ttogallae-server` do for a rule on `~/.config/ttogallae-server/**`,
    so code that builds the path from pieces still counts once the folders above stop counting (review of plan v2,
    2026-12-17). Only a rule that refuses a whole folder other than the home folder and the root gives a name, since
    the folder of `~/secret-*.key` is the home folder, whose name is the user's own and starts every path in it
    (review of the code, 2026-12-21). Any rule's folder counts, so `~/.config/ttogallae-server/*.key` gives
    `ttogallae-server` too, and a text whose last name matches the last name of a rule in the home folder or the
    root, as `secret-1.key` does for `~/secret-*.key`, counts wherever it is written (second review of the code,
    2026-12-22); see `_names_rule_piece`."""
    pieces = text.casefold().split(os.sep)

    return any(_names_rule_piece(pieces, _expand_rule(rule)) for rule in _list_own_rules())


def _names_rule_piece(pieces: list[str], expanded: str) -> bool:
    """Whether the pieces of a path name what a rule refuses: any folder of the path named as the folder a rule refuses
    whole, the last piece named as the folder of a rule on some of its files, or a last piece matching the rule's file
    name after that folder's name or, for a rule in the home folder or the root, anywhere."""
    folder = _read_rule_folder(expanded)
    folder_name = os.path.basename(folder)
    file_name = os.path.basename(expanded)
    is_shared = folder in {os.sep, os.path.expanduser("~").casefold()}
    is_whole = _read_whole_rule_folder(expanded) is not None
    names_file = file_name not in _WILDCARD_ONLY_NAMES and fnmatch.fnmatchcase(pieces[-1], file_name)

    if is_shared:
        return names_file
    elif is_whole:
        return folder_name in pieces
    else:
        return pieces[-1] == folder_name or (folder_name in pieces[:-1] and names_file)


def _read_whole_rule_folder(expanded: str) -> str | None:
    """The folder a rule refuses whole, `~/x` for `~/x/**` and for `~/x` itself, or None for a rule on some files."""
    folder = expanded.removesuffix(WHOLE_FOLDER_SUFFIX)

    return folder.rstrip(os.sep) or os.sep if _RULE_WILDCARD_PATTERN.search(folder) is None else None


def _is_denied_by(path: str, is_near_folder: Callable[[str, str], bool]) -> bool:
    written = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    targets = {written.casefold(), os.path.realpath(written).casefold()}
    rules = [_expand_rule(rule) for rule in _list_own_rules()]
    is_folder = os.path.isdir(written)

    return any(
        _compile_rule(rule).fullmatch(target) is not None or (is_folder and is_near_folder(target, rule))
        for rule in rules
        for target in targets
    )


def _list_own_rules() -> list[str]:
    return [rule for rule in _read_settings_stores() if rule not in CREDENTIAL_STORES]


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
    rule_folder = _read_rule_folder(expanded)

    return os.path.commonpath([folder, rule_folder]) in (folder, rule_folder)


def _is_folder_within_rule(folder: str, expanded: str) -> bool:
    """Whether a folder is or lies inside a rule's folder when the rule reaches into folders below (`**`, or a rule
    on a whole folder); the folder of a rule on some of its files is none, as the home folder is for `~/secret-*.key`,
    whose files count by their names instead (second review of the code, 2026-12-22)."""
    rule_folder = _read_rule_folder(expanded)
    reaches_below = _RECURSIVE_RULE_MARK in expanded or _read_whole_rule_folder(expanded) is not None

    return reaches_below and os.path.commonpath([folder, rule_folder]) == rule_folder


def _read_rule_folder(expanded: str) -> str:
    """The folder named before a rule's first wildcard: `~/x` for `~/x/**`, `~/x/**/y`, and `~/x/a*` alike. The
    split before 2026-12-21 left `~/x` of `~/x/**` and took its parent, so every folder beside `~/x` counted too,
    which the inline-code narrowing of that day would have read as the rule's own folder."""
    wildcard = _RULE_WILDCARD_PATTERN.search(expanded)
    fixed = expanded[: wildcard.start()] if wildcard else expanded
    names_folder = wildcard is None or wildcard.group().startswith(os.sep) or fixed.endswith(os.sep)

    return (fixed.rstrip(os.sep) if names_folder else os.path.dirname(fixed)) or os.sep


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
    folders = _resolve_store_folders(*_read_store_key())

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
    return read_file_start(path, _CONTENT_READ_LIMIT + 1)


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
