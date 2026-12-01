#!/usr/bin/env python3
"""Show a file's layout with every value not known to be safe hidden, so a session can look at a credential store or a
config that holds secrets without its values entering the transcript.

The secret read guard refuses other reads of such files and points here. Only what can be told safe is shown: field
and section names without a secret shape, the layout, true, false, null, numbers outside secret fields, the values of
fields that name a place, a version, or a kind when they carry no secret shape, and the armor lines around a key
block. Every other value becomes its length, with a hash prefix from 20 characters so a rotated key can be told apart:
anything under a secret field, a commented-out field's value, a comment's text, a key block's body, and every line of
a file that is not a settings file. It works from an allowlist rather than a list of secrets, since a value it shows
by mistake must be rotated (plan v2 review, 2026-11-30; comments, key blocks, and nested fields by review of the code,
2026-12-01).
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, NamedTuple

from command_reading import LINE_BREAK, QUOTES
from secret_paths import (
    decode_text,
    is_binary_content,
)
from secret_reads import (
    list_known_values,
)
from secret_text import (
    DEEP_MASK,
    MASK_PREFIX,
    MAX_NESTING,
    KeyClass,
    describe_value,
    is_config_name,
    is_random_value,
    is_secret_number_key,
    mask_secrets,
    read_key_class,
    split_key,
)

_HIDDEN_MARK_PREFIX = f"{MASK_PREFIX}: "
_HIDDEN_MARK_END = ">"
_READ_LIMIT = 4 * 1024 * 1024
_READ_LIMIT_TEXT = "4 MiB"
_BINARY_PROBE_BYTES = 8192
_JSON_INDENT = 2
_SHOWN_FIELD_WORDS = frozenset(
    {
        "port",
        "host",
        "hostname",
        "path",
        "dir",
        "directory",
        "url",
        "uri",
        "address",
        "endpoint",
        "version",
        "type",
        "kind",
        "mode",
        "name",
        "platform",
        "scheme",
        "protocol",
    }
)
_SHOWN_WORDS = frozenset({"true", "false", "null", "none", "yes", "no", "on", "off"})
_QUERY_MARK = "?"
_LINE_PATTERN = re.compile(
    r"^(?P<lead>\s*(?:export\s+)?(?P<key>[^\s=:#;\[\]][^=:]*?)\s*(?:=|:)\s*)(?P<value>.*?)(?P<trail>\s*)$"
)
_LIST_ITEM_PATTERN = re.compile(r"^(?P<lead>\s*-\s+)(?P<value>.*?)(?P<trail>\s*)$")
_COMMENT_PATTERN = re.compile(r"^(?P<lead>\s*(?:#|;|//)\s*)(?P<value>.*?)(?P<trail>\s*)$")
_SECTION_PATTERN = re.compile(r"^(?P<lead>\s*\[+)(?P<value>[^\]]*)(?P<trail>\]+\s*)$")
_ARMOR_PATTERN = re.compile(r"^\s*-----(?P<edge>BEGIN|END) [A-Z0-9 ]+-----\s*$")
_ARMOR_START = "BEGIN"
_EDGE_GROUP = "edge"
_NUMBER_PATTERN = re.compile(r"^-?\d+(?:\.\d+)?$")
_CHUNK_PATTERN = re.compile(r"[A-Za-z0-9_+=-]+")
_KEY_GROUP = "key"
_LEAD_GROUP = "lead"
_VALUE_GROUP = "value"
_TRAIL_GROUP = "trail"
_EXIT_SUCCESS = 0
_EXIT_FAILED = 1
_USAGE = "usage: masked-read.py <file>..."
_HEADER = "== {path} =="
_BINARY_NOTICE = "binary file, not read; ask the program that owns it for the one field you need"
_TRUNCATED_NOTICE = f"only the first {_READ_LIMIT_TEXT} shown"
_READ_ERROR = "{path}: cannot read ({error})"


class _Parent(NamedTuple):
    """A settings field with no value of its own, which opens a block for the lines indented under it."""

    indent: int
    key: str


def main() -> int:
    paths = sys.argv[1:]

    if paths:
        known_values = list_known_values()
        shown = [_show_file(path, known_values) for path in paths]

        return _EXIT_SUCCESS if all(shown) else _EXIT_FAILED
    else:
        print(_USAGE, file=sys.stderr)
        return _EXIT_FAILED


def render_content(content: bytes, path: str, known_values: frozenset[str]) -> str:
    if is_binary_content(content[:_BINARY_PROBE_BYTES]):
        return _BINARY_NOTICE
    else:
        text = decode_text(content)
        layout = _parse_layout(text)

        if layout is not None:
            return json.dumps(_hide_json(layout, "", False, known_values, 0), indent=_JSON_INDENT, ensure_ascii=False)
        else:
            return LINE_BREAK.join(_hide_lines(text.splitlines(), is_config_name(path), known_values))


def _show_file(path: str, known_values: frozenset[str]) -> bool:
    try:
        with open(path, "rb") as handle:
            content = handle.read(_READ_LIMIT + 1)
        print(_HEADER.format(path=path))
        print(render_content(content[:_READ_LIMIT], path, known_values))
        if len(content) > _READ_LIMIT:
            print(_TRUNCATED_NOTICE)
        return True
    except OSError as error:
        print(_READ_ERROR.format(path=path, error=error.strerror or type(error).__name__), file=sys.stderr)
        return False


def _parse_layout(text: str) -> dict[str, Any] | list[Any] | None:
    """A JSON object or array; a bare JSON number or string is read as text, so a file holding only a code is hidden
    as one."""
    try:
        parsed = json.loads(text)

        return parsed if isinstance(parsed, (dict, list)) else None
    except (ValueError, RecursionError):
        return None


def _hide_json(value: Any, key: str, under_secret: bool, known_values: frozenset[str], depth: int) -> Any:
    """Everything under a secret field is hidden, so `{"password": {"value": 4821}}` shows no digit."""
    is_secret = under_secret or is_secret_number_key(key)

    if depth > MAX_NESTING:
        return DEEP_MASK
    elif isinstance(value, dict):
        return {
            _hide_name(str(name), known_values): _hide_json(item, str(name), is_secret, known_values, depth + 1)
            for name, item in value.items()
        }
    elif isinstance(value, list):
        return [_hide_json(item, key, is_secret, known_values, depth + 1) for item in value]
    elif isinstance(value, bool) or value is None:
        return value
    elif isinstance(value, (int, float)):
        return _make_hidden_mark(str(value)) if is_secret else value
    elif isinstance(value, str) and not is_secret and _is_shown_value(key, value, known_values):
        return value
    else:
        return _make_hidden_mark(str(value))


def _hide_lines(lines: list[str], is_config: bool, known_values: frozenset[str]) -> list[str]:
    """A settings file line by line, where a field under a secret field, as a YAML list item under `password:` is,
    counts as secret too; any other file is hidden whole but for its key block armor."""
    shown: list[str] = []
    parents: list[_Parent] = []
    in_key_block = False

    for line in lines:
        armor = _ARMOR_PATTERN.match(line)

        if armor is not None:
            in_key_block = armor.group(_EDGE_GROUP) == _ARMOR_START
            shown.append(line)
        elif in_key_block or not is_config:
            shown.append(_hide_whole_line(line))
        else:
            text, parents = _hide_config_line(line, parents, known_values)

            shown.append(text)
    return shown


def _hide_config_line(
    line: str,
    parents: list[_Parent],
    known_values: frozenset[str],
) -> tuple[str, list[_Parent]]:
    """A settings line with its value hidden, and the fields that open the blocks it and the lines after it sit in."""
    indent = len(line) - len(line.lstrip())
    section = _SECTION_PATTERN.match(line)
    comment = _COMMENT_PATTERN.match(line)
    field = _LINE_PATTERN.match(line)
    item = _LIST_ITEM_PATTERN.match(line)

    if not line.strip():
        return line, parents
    elif section is not None:
        return _replace_value(section, _hide_name(section.group(_VALUE_GROUP), known_values)), []
    elif comment is not None:
        return _replace_value(comment, _hide_comment(comment.group(_VALUE_GROUP), known_values)), parents
    elif field is not None:
        return _hide_field(field, [parent for parent in parents if parent.indent < indent], indent, known_values)
    elif item is not None:
        return _hide_item(item, [parent for parent in parents if parent.indent <= indent], known_values)
    else:
        return _hide_whole_line(line), parents


def _hide_field(
    field: re.Match[str],
    parents: list[_Parent],
    indent: int,
    known_values: frozenset[str],
) -> tuple[str, list[_Parent]]:
    key = field.group(_KEY_GROUP)
    value = field.group(_VALUE_GROUP)
    shown = _hide_config_value(key, value, _is_under_secret(parents), known_values)
    opened = parents if value else [*parents, _Parent(indent, key)]

    return _replace_field(field, shown, known_values), opened


def _hide_item(
    item: re.Match[str],
    parents: list[_Parent],
    known_values: frozenset[str],
) -> tuple[str, list[_Parent]]:
    parent_key = parents[-1].key if parents else ""
    shown = _hide_config_value(parent_key, item.group(_VALUE_GROUP), _is_under_secret(parents), known_values)

    return _replace_value(item, shown), parents


def _hide_comment(text: str, known_values: frozenset[str]) -> str:
    """A commented-out field keeps its name, as live fields do; any other comment text is hidden whole."""
    field = _LINE_PATTERN.match(text)

    if field is not None:
        value = _hide_config_value(field.group(_KEY_GROUP), field.group(_VALUE_GROUP), False, known_values)

        return _replace_field(field, value, known_values)
    elif text:
        return _make_hidden_mark(text)
    else:
        return text


def _hide_config_value(key: str, value: str, under_secret: bool, known_values: frozenset[str]) -> str:
    bare = value.strip(QUOTES)

    return value if _is_shown_config_value(key, bare, under_secret, known_values) else _make_hidden_mark(bare)


def _hide_name(name: str, known_values: frozenset[str]) -> str:
    """A field or section name is shown unless it has a secret shape or holds a known value, as a store keyed by its
    tokens would."""
    is_plain = not mask_secrets(name, known_values, False).kinds and not any(
        is_random_value(chunk) for chunk in _CHUNK_PATTERN.findall(name)
    )

    return name if is_plain else _make_hidden_mark(name)


def _hide_whole_line(line: str) -> str:
    stripped = line.strip()
    lead = line[: len(line) - len(line.lstrip())]
    trail = line[len(line.rstrip()) :]

    return f"{lead}{_make_hidden_mark(stripped)}{trail}" if stripped else line


def _replace_value(found: re.Match[str], value: str) -> str:
    return f"{found.group(_LEAD_GROUP)}{value}{found.group(_TRAIL_GROUP)}"


def _replace_field(field: re.Match[str], value: str, known_values: frozenset[str]) -> str:
    """A field's line with its value replaced and its name hidden when the name itself looks secret."""
    line = field.string
    before_key = line[: field.start(_KEY_GROUP)]
    between = line[field.end(_KEY_GROUP) : field.start(_VALUE_GROUP)]

    return f"{before_key}{_hide_name(field.group(_KEY_GROUP), known_values)}{between}{value}{field.group(_TRAIL_GROUP)}"


def _make_hidden_mark(value: str) -> str:
    return f"{_HIDDEN_MARK_PREFIX}{describe_value(value)}{_HIDDEN_MARK_END}"


def _is_under_secret(parents: list[_Parent]) -> bool:
    return any(is_secret_number_key(parent.key) for parent in parents)


def _is_shown_config_value(key: str, bare: str, under_secret: bool, known_values: frozenset[str]) -> bool:
    is_number = _NUMBER_PATTERN.match(bare) is not None
    is_secret = under_secret or is_secret_number_key(key)

    return (
        not bare
        or bare.lower() in _SHOWN_WORDS
        or (not is_secret and (is_number or _is_shown_value(key, bare, known_values)))
    )


def _is_shown_value(key: str, value: str, known_values: frozenset[str]) -> bool:
    """A value is shown only under a field that names a place, a version, or a kind, and only when it has no secret
    shape, no query part, which may carry a code, and no random-looking part."""
    parts = split_key(key)

    return (
        bool(parts)
        and parts[-1] in _SHOWN_FIELD_WORDS
        and read_key_class(key) != KeyClass.SECRET
        and _QUERY_MARK not in value
        and not mask_secrets(value, known_values, True).kinds
        and not any(is_random_value(chunk) for chunk in _CHUNK_PATTERN.findall(value))
    )


if __name__ == "__main__":
    sys.exit(main())
