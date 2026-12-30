#!/usr/bin/env python3
"""check-time-comparisons.py — stop new code from ordering events by times another program wrote.

A time read from a file's status (its modification time) or from a record's text says when that program's clock
read that value, not when the event happened relative to this computer's clock or to another record: the WSL
laptop's clock stepped back 1-2 seconds (kernel log "Time jumped backwards", 2026-12-06), and code that compared such
times counted no child sessions, missed a waiting session, or reused an old result (2026-12-07 report on clock-based
judgments). The same assumption came in separately in five places, so the commit check runs this script, which stops
a commit that adds such a comparison. Order records by the numbers record_order.py gives or by their content, and
measure a span inside one process with time.monotonic(); when the wall clock is the only source (a server's reset
time, a lifetime of days), add the function to time-comparisons.json with the reason, where the change's review sees
it.

The places this repository had when the check came in are listed there by file, function, and count, so only new
ones stop a commit, and a list entry that no longer matches stops it too, so a fix also shortens the list, as the
PHPStan baseline and ESLint bulk suppressions do with their unmatched entries.

Python files, and the Python programs the usage panel holds as String.raw blocks, are read as syntax trees. Within
one function, assignments, appends, loops, and comprehensions carry every kind a name is given, a lambda's
parameters hide the function's names, and imported aliases are read as what they import: a file status time field,
os.path.getmtime and its kin, and text parsed by fromisoformat or strptime are recorded times; time.time(),
datetime.now(), date.today(), and a value named now or today (now_milliseconds too) are this process's clock;
constants, timedelta, monotonic readings, and names ending in a duration word (seconds, days, timeout, ...) are
spans; a value of unknown source named like a time (ending in _at, time, since, deadline, created, ...) is
time-named. An order comparison or a subtraction is a finding when it puts a recorded time against anything but a
span, the clock against a time-named or unknown value, or two time-named values together, and sorted(), min(),
max(), and sort() are findings when they order recorded or time-named values. A function of the same file that
returns a recorded time counts as one. TypeScript and JavaScript files are read a line at a time: the same kinds are
guessed from the two operands next to each order operator or minus sign (a parenthesized group read whole, a
difference of two times counted as a span, an operand multiplied by a span counted as a span) and from the arguments
of Math.max and Math.min, and a name a const, let, or var line assigned earlier in the same top-level declaration
keeps the kind of its value. An expression wrapped over several lines, or inside a block comment or a string, is
read as it stands, and a String.raw block that is not Python is read as lines. Names are read as lowercase words, so
createdAt and created_at match alike. The kinds rest partly on names, so a time with another name is missed and a
number named like a time can be listed by mistake; list such a place with the reason. Equality, such as a
modification time used to see that a file changed, is never a finding.

Exit codes:
    0  no comparison beyond the list, and every list entry still matches
    1  a function holds more comparisons than the list allows, or fewer than an entry records
    2  the list or a source file cannot be read, or Git cannot list the files
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

_ALLOWED_FILE = "time-comparisons.json"
_ALLOWED_KEY = "allowed"
_FILE_KEY = "file"
_FUNCTION_KEY = "function"
_COUNT_KEY = "count"
_REASON_KEY = "reason"
_ENTRY_KEYS = frozenset({_FILE_KEY, _FUNCTION_KEY, _COUNT_KEY, _REASON_KEY})
_MODULE_FUNCTION = "<module>"
_BLOCK_SEPARATOR = ":"
_ENCODING = "utf-8"
_PYTHON_SUFFIX = ".py"
_SCRIPT_SUFFIXES = (".ts", ".tsx", ".js")
_SKIPPED_SUFFIXES = (".d.ts",)
_SKIPPED_FOLDERS = frozenset({"tests", "node_modules", "__pycache__"})
_HIDDEN_PREFIX = "."
_GIT_FOLDER = ".git"
_GIT_VARIABLE_PREFIX = "GIT_"
_TOP_LEVEL_COMMAND = ("git", "rev-parse", "--show-toplevel")
_LIST_FILES_COMMAND = ("git", "ls-files", "-z", "--cached", "--others", "--exclude-standard")
_LIST_SEPARATOR = "\0"
_TEST_FILE_PATTERN = re.compile(r"^test_.*\.py$|_test\.py$|\.test\.[jt]sx?$")
_PYTHON_BLOCK_PATTERN = re.compile(r"^const (\w+) = String\.raw`\n(.*?)^`", re.DOTALL | re.MULTILINE)
_SCRIPT_DECLARATION_PATTERN = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*|const\s+|let\s+|var\s+|class\s+)([\w$]+)"
)
_SCRIPT_OPERAND = r"[\w.$?()\[\]'\"!]+"
_SCRIPT_OPERATOR_PATTERN = re.compile(r"\s(?:<=|>=|<|>|-)\s")
_SCRIPT_LEFT_OPERAND_PATTERN = re.compile(rf"({_SCRIPT_OPERAND})\s*$")
_SCRIPT_RIGHT_OPERAND_PATTERN = re.compile(rf"^\s*((?:new\s+)?{_SCRIPT_OPERAND})")
_SCRIPT_COMMENT_PATTERN = re.compile(r"(?<!:)//.*$")
_SCRIPT_SCALED_AFTER_PATTERN = re.compile(r"^\s*[*/%]")
_SCRIPT_SCALED_BEFORE_PATTERN = re.compile(r"[*/%]\s*$")
_SCRIPT_ASSIGNMENT_PATTERN = re.compile(r"\b(?:const|let|var)\s+([\w$]+)(?:\s*:\s*[\w$<>\[\]| ]+)?\s*=\s*(.+)$")
_SCRIPT_EXTREMES_PATTERN = re.compile(r"Math\.(?:max|min)\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
_SCRIPT_ARGUMENT_SEPARATOR = ","
_SCRIPT_MINUS = " - "
_SCRIPT_STRIPPED_CHARACTERS = "()!"
_LINE_BREAK = "\n"
_SCRIPT_OPENING = "("
_SCRIPT_CLOSING = ")"
_DEPTH_STEPS = {_SCRIPT_OPENING: 1, _SCRIPT_CLOSING: -1}
_SCRIPT_ARROW = "=>"
_SCRIPT_ARROW_STAND_IN = " ARROW "
_SCRIPT_RECORDED_PATTERN = re.compile(r"Date\.parse\(|\b(?:m|c|a|birth)time(?:Ms)?\b|getTime\(\)|\bDate\([^)]")
_SCRIPT_CLOCK_PATTERN = re.compile(r"Date\.now\(\)|clock\.now\(\)|(?<![\w.$])Date\(\)")
_SCRIPT_NUMBER_PATTERN = re.compile(r"[\d_.]+")
_SCRIPT_NAME_SPLIT_PATTERN = re.compile(r"[.?\[\]()'\"!]+")
_CLOCK_NAME_PATTERN = re.compile(r"^(?:now|today)(?:_\w+|[A-Z]\w*)?$")
_TIME_NAME_PATTERN = re.compile(
    r"(?:^|_)(?:at|time|moment|stamp|timestamp|when|since|until|deadline|oldest|cutoff|expires|expiry|mtime|ctime|modified|created|updated|started|finished|stopped|measured|changed)(?:_(?:ms|milliseconds|seconds|ns))?$"
)
_DURATION_NAME_PATTERN = re.compile(
    r"(?:^|_)(?:seconds|ms|milliseconds|minutes|hours|days|delta|duration|age|window|interval|lifetime|timeout|grace|ttl|delay|backoff|period|every)$"
)
_WORD_START_PATTERN = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_WORD_SEPARATOR = "_"
_CONSTANT_NAME_PATTERN = re.compile(r"^_*[A-Z][A-Z0-9_]*$")
_KEY_SUFFIX = "_key"
_STATUS_TIME_FIELDS = frozenset(
    {"st_mtime", "st_mtime_ns", "st_ctime", "st_ctime_ns", "st_atime", "st_atime_ns", "st_birthtime"}
)
_CLOCK_CALLS = frozenset(
    {
        ("time", "time"),
        ("time", "time_ns"),
        ("datetime", "now"),
        ("datetime", "utcnow"),
        ("datetime", "today"),
        ("date", "today"),
    }
)
_RECORDED_CALLS = frozenset(
    {
        "getmtime",
        "getctime",
        "getatime",
        "fromisoformat",
        "strptime",
        "parsedate_to_datetime",
        "parsedate",
        "parsedate_tz",
    }
)
_RECORDED_KEYS = frozenset({"ST_MTIME", "ST_CTIME", "ST_ATIME"})
_DURATION_CALLS = frozenset({"timedelta", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns"})
_PASSING_METHODS = frozenset({"timestamp", "date", "astimezone", "replace", "total_seconds", "isoformat", "strftime"})
_PASSING_FUNCTIONS = frozenset({"float", "int", "round", "abs", "fromtimestamp", "min", "max", "mktime", "timegm"})
_ORDERING_CALLS = frozenset({"sorted", "min", "max", "sort", "nlargest", "nsmallest"})
_COLLECTING_METHODS = frozenset({"append", "add", "extend", "insert"})
_GET_METHOD = "get"
_HEAP_CALLS = frozenset({"nlargest", "nsmallest"})
_OWN_RECEIVERS = frozenset({"self", "cls"})
_ATTRIBUTE_GETTER = "attrgetter"
_ITEM_GETTER = "itemgetter"
_ATTRIBUTE_SEPARATOR = "."
_SORT_KEY_ARGUMENT = "key"
_ORDER_OPERATORS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_SCALING_OPERATORS = (ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)
_SETTLING_PASSES = 2
_RETURN_PASSES = 3
_LINE_SHOWN_LENGTH = 120
_FOUND_HEADING = "the comparisons of recorded times do not match {list}:"
_FOUND_LINE = "  - {path}:{line} in {function}: {text}"
_TOO_MANY_LINE = "{path} {function} holds {found} where the list allows {allowed}; the ones there now:"
_TOO_FEW_LINE = "{path} {function} holds {found} where the list records {allowed}: lower its count or remove the entry"
_ADVICE = "A time another program wrote (a file's modification time, a time in a record) does not order events, since that computer's clock can step back. Order records by record_order.py numbers or by their content, and measure a span in one process with time.monotonic(). When the wall clock is the only source, add the function to {list} with its count and the reason, where the change's review sees it."
_PASSED_MESSAGE = "OK: no comparison of recorded times beyond {list}"
_UNUSABLE_MESSAGE = "FAIL: {list} or a source file cannot be read: {error}"
_SYNTAX_ERROR_LINE = "{file} line {line} is not valid Python: {message}"
_EXIT_PASSED = 0
_EXIT_FOUND = 1
_EXIT_UNUSABLE = 2


class _Kind(str, Enum):
    """Where a value came from, as far as the check can tell."""

    RECORDED = "recorded"
    TIME_NAMED = "time-named"
    UNKNOWN = "unknown"
    CLOCK = "clock"
    SPAN = "span"


_KIND_PRIORITY = (_Kind.RECORDED, _Kind.TIME_NAMED, _Kind.UNKNOWN, _Kind.CLOCK, _Kind.SPAN)
_SPAN_PARTNERS = frozenset({_Kind.SPAN, _Kind.UNKNOWN})


@dataclass(frozen=True)
class Site:
    """One comparison: the file from the repository top, its line, the enclosing function, and the line's text."""

    path: str
    line: int
    function: str
    text: str


@dataclass(frozen=True)
class _AllowedEntry:
    count: int
    reason: str


class _UnusableListError(Exception):
    """Raised when the list cannot be read; main reports it and exits 2."""


def main(arguments: Sequence[str]) -> int:
    options = _parse_options(arguments)

    try:
        root = Path(options.root).resolve()
        allowed = _read_allowed(root / _ALLOWED_FILE)
        failures = _compare_with_allowed(_find_sites(root), allowed)

        if failures:
            print(
                _LINE_BREAK.join(
                    [_FOUND_HEADING.format(list=_ALLOWED_FILE), *failures, _ADVICE.format(list=_ALLOWED_FILE)]
                ),
                file=sys.stderr,
            )
            return _EXIT_FOUND
        else:
            print(_PASSED_MESSAGE.format(list=_ALLOWED_FILE))
            return _EXIT_PASSED
    except (_UnusableListError, OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as error:
        print(_UNUSABLE_MESSAGE.format(list=_ALLOWED_FILE, error=_describe_error(error)), file=sys.stderr)
        return _EXIT_UNUSABLE


def _describe_error(error: Exception) -> str:
    """The error in words, naming the file and line for a source file that cannot be read as Python."""
    if isinstance(error, SyntaxError):
        return _SYNTAX_ERROR_LINE.format(file=error.filename, line=error.lineno, message=error.msg)
    else:
        return str(error)


def _parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stop new comparisons of times another program wrote.")

    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="the repository top")
    return parser.parse_args(arguments)


def _read_allowed(path: Path) -> dict[tuple[str, str], _AllowedEntry]:
    """The list's entries by file and function; raises _UnusableListError for a malformed or repeated entry."""
    data = json.loads(path.read_text(encoding=_ENCODING))
    entries = data.get(_ALLOWED_KEY) if isinstance(data, dict) else None
    allowed: dict[tuple[str, str], _AllowedEntry] = {}

    if isinstance(entries, list):
        for entry in entries:
            key, value = _parse_entry(entry)

            if key in allowed:
                raise _UnusableListError(f"{key[0]} {key[1]} is listed twice")
            else:
                allowed[key] = value
        return allowed
    else:
        raise _UnusableListError(f"it needs an {_ALLOWED_KEY!r} list")


def _parse_entry(entry: object) -> tuple[tuple[str, str], _AllowedEntry]:
    fields = entry if isinstance(entry, dict) else {}
    file, function = fields.get(_FILE_KEY), fields.get(_FUNCTION_KEY)
    count, reason = fields.get(_COUNT_KEY), fields.get(_REASON_KEY)

    if (
        set(fields) == _ENTRY_KEYS
        and isinstance(file, str)
        and file.strip()
        and isinstance(function, str)
        and function.strip()
        and isinstance(count, int)
        and not isinstance(count, bool)
        and count > 0
        and isinstance(reason, str)
        and reason.strip()
    ):
        return (file, function), _AllowedEntry(count, reason)
    else:
        raise _UnusableListError(f"each entry needs only a file, a function, a count above 0, and a reason: {entry!r}")


def _compare_with_allowed(sites: Sequence[Site], allowed: dict[tuple[str, str], _AllowedEntry]) -> list[str]:
    """The failure lines: functions holding more comparisons than listed, then entries recording more than found."""
    found = Counter((site.path, site.function) for site in sites)
    failures: list[str] = []

    for key, count in sorted(found.items()):
        listed = allowed[key].count if key in allowed else 0

        if count > listed:
            failures.append(_TOO_MANY_LINE.format(path=key[0], function=key[1], found=count, allowed=listed))
            failures += [_describe_site(site) for site in sites if (site.path, site.function) == key]
    for key, entry in sorted(allowed.items()):
        if found[key] < entry.count:
            failures.append(_TOO_FEW_LINE.format(path=key[0], function=key[1], found=found[key], allowed=entry.count))
    return failures


def _describe_site(site: Site) -> str:
    return _FOUND_LINE.format(path=site.path, line=site.line, function=site.function, text=site.text)


def _find_sites(root: Path) -> list[Site]:
    """Every comparison of recorded times in the files the check reads under root, in file order."""
    sites: list[Site] = []

    for path in _list_source_files(root):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding=_ENCODING)

        if path.suffix == _PYTHON_SUFFIX:
            sites += find_python_sites(relative, text)
        else:
            sites += find_script_sites(relative, text)
    return sites


def _list_source_files(root: Path) -> list[Path]:
    """The files Git would commit in a work tree, else every file of the copy the commit check made."""
    files = _list_git_files(root) if _is_work_tree_root(root) else _walk_files(root)

    return sorted(path for path in files if _is_read_file(path.relative_to(root)) and path.is_file())


def _list_git_files(root: Path) -> list[Path]:
    result = _run_git(root, _LIST_FILES_COMMAND)

    result.check_returncode()
    return [root / name for name in result.stdout.split(_LIST_SEPARATOR) if name]


def _walk_files(folder: Path) -> Iterator[Path]:
    for entry in folder.iterdir():
        if entry.is_file():
            yield entry
        elif entry.is_dir() and not entry.is_symlink() and _is_read_folder(entry):
            yield from _walk_files(entry)


def _is_read_folder(folder: Path) -> bool:
    is_skipped = folder.name.startswith(_HIDDEN_PREFIX) or folder.name in _SKIPPED_FOLDERS

    return not is_skipped and not (folder / _GIT_FOLDER).exists()


def _is_work_tree_root(root: Path) -> bool:
    result = _run_git(root, _TOP_LEVEL_COMMAND)

    return result.returncode == 0 and Path(result.stdout.strip()).resolve() == root


def _run_git(root: Path, command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    # A GIT_DIR or GIT_WORK_TREE left by a hook would point Git at another repository.
    environment = {name: value for name, value in os.environ.items() if not name.startswith(_GIT_VARIABLE_PREFIX)}

    return subprocess.run(command, cwd=root, env=environment, capture_output=True, encoding=_ENCODING, check=False)


def _is_read_file(relative: Path) -> bool:
    name = relative.name
    is_source = name.endswith(_PYTHON_SUFFIX) or name.endswith(_SCRIPT_SUFFIXES)
    is_skipped_folder = any(part.startswith(_HIDDEN_PREFIX) or part in _SKIPPED_FOLDERS for part in relative.parts[:-1])

    return (
        is_source
        and not is_skipped_folder
        and not name.endswith(_SKIPPED_SUFFIXES)
        and not _TEST_FILE_PATTERN.search(name)
    )


def find_python_sites(path: str, text: str, prefix: str = "", first_line: int = 1) -> list[Site]:
    """The comparisons in one Python program; a block inside another file passes its name and first line."""
    lines = text.splitlines()
    tree = ast.parse(text, filename=f"{path} {prefix}".strip())
    module = _Module(tree)

    return [
        Site(path, line + first_line - 1, f"{prefix}{function}", _shorten(lines[line - 1]))
        for function, line in module.find_comparisons()
    ]


def find_script_sites(path: str, text: str) -> list[Site]:
    """The comparisons in one TypeScript or JavaScript file, its Python blocks read as Python."""
    sites: list[Site] = []
    block_lines: set[int] = set()

    for block in _PYTHON_BLOCK_PATTERN.finditer(text):
        first_line = text.count(_LINE_BREAK, 0, block.start(2)) + 1
        block_sites = _find_block_sites(path, block, first_line)

        if block_sites is not None:
            block_lines.update(range(first_line - 1, first_line + block.group(2).count(_LINE_BREAK) + 1))
            sites += block_sites
    sites += _find_script_line_sites(path, text, block_lines)
    return sorted(sites, key=lambda site: site.line)


def _find_block_sites(path: str, block: re.Match[str], first_line: int) -> list[Site] | None:
    """The comparisons in a String.raw block read as Python, or None for a block that is not Python, read as lines."""
    try:
        return find_python_sites(path, block.group(2), f"{block.group(1)}{_BLOCK_SEPARATOR}", first_line)
    except SyntaxError:
        return None


def _find_script_line_sites(path: str, text: str, skipped: set[int]) -> Iterator[Site]:
    """Comparisons a line at a time, with the kinds of the names each top-level declaration assigned so far."""
    function = _MODULE_FUNCTION
    names: dict[str, _Kind] = {}

    for number, line in enumerate(text.splitlines(), start=1):
        declaration = _SCRIPT_DECLARATION_PATTERN.match(line)

        if declaration:
            function = declaration.group(1)
            names = {}
        if number not in skipped:
            code = _SCRIPT_COMMENT_PATTERN.sub("", line).replace(_SCRIPT_ARROW, _SCRIPT_ARROW_STAND_IN)
            count = _count_script_comparisons(code, names)

            _record_script_name(code, names)
            yield from (Site(path, number, function, _shorten(line)) for _ in range(count))


def _count_script_comparisons(code: str, names: dict[str, _Kind]) -> int:
    operations = sum(
        1 for operator in _SCRIPT_OPERATOR_PATTERN.finditer(code) if _is_script_operation(code, operator, names)
    )
    extremes = sum(
        1
        for found in _SCRIPT_EXTREMES_PATTERN.finditer(code)
        if _is_comparison([_read_script_kind(part, names) for part in found.group(1).split(_SCRIPT_ARGUMENT_SEPARATOR)])
    )

    return operations + extremes


def _is_script_operation(code: str, operator: re.Match[str], names: dict[str, _Kind]) -> bool:
    before, after = code[: operator.start()], code[operator.end() :]
    left_operand, right_operand = _find_left_operand(before), _find_right_operand(after)
    left = _read_script_kind(left_operand, names)
    right = _read_script_kind(right_operand, names)
    left_rest = before.rstrip()[: len(before.rstrip()) - len(left_operand)]
    right_rest = after.lstrip()[len(right_operand) :]

    if _is_balanced(left_operand) and _SCRIPT_SCALED_BEFORE_PATTERN.search(left_rest):
        left = _Kind.SPAN
    if _is_balanced(right_operand) and _SCRIPT_SCALED_AFTER_PATTERN.search(right_rest):
        right = _Kind.SPAN
    return _is_comparison([left, right])


def _is_balanced(operand: str) -> bool:
    """Whether an operand closes every group it opens, so an operator next to it binds to it and not to a group."""
    return operand.count(_SCRIPT_OPENING) == operand.count(_SCRIPT_CLOSING)


def _find_left_operand(before: str) -> str:
    """The operand that ends just before an operator: a call with its callee, a parenthesized group, or a name."""
    stripped = before.rstrip()
    opening = _find_matching_opening(stripped) if stripped.endswith(_SCRIPT_CLOSING) else None
    callee = _SCRIPT_LEFT_OPERAND_PATTERN.search(stripped[:opening]) if opening is not None else None

    if opening is not None and callee is not None and stripped[opening - 1 : opening].strip():
        return f"{callee.group(1)}{stripped[opening:]}"
    elif opening is not None:
        return stripped[opening:]
    else:
        found = _SCRIPT_LEFT_OPERAND_PATTERN.search(stripped)

        return found.group(1) if found else ""


def _find_right_operand(after: str) -> str:
    """The operand that starts just after an operator, taking a parenthesized group whole."""
    stripped = after.lstrip()

    if stripped.startswith(_SCRIPT_OPENING):
        closing = _find_matching_closing(stripped)

        return stripped[: closing + 1] if closing is not None else stripped
    else:
        found = _SCRIPT_RIGHT_OPERAND_PATTERN.search(stripped)

        return found.group(1) if found else ""


def _find_matching_opening(text: str) -> int | None:
    depth = 0

    for index in range(len(text) - 1, -1, -1):
        depth -= _DEPTH_STEPS.get(text[index], 0)
        if depth == 0:
            return index
    return None


def _find_matching_closing(text: str) -> int | None:
    depth = 0

    for index, character in enumerate(text):
        depth += _DEPTH_STEPS.get(character, 0)
        if depth == 0:
            return index
    return None


def _record_script_name(code: str, names: dict[str, _Kind]) -> None:
    """Keep the kind of a name the line assigns, so a later line comparing it is read by where it came from."""
    found = _SCRIPT_ASSIGNMENT_PATTERN.search(code)

    if found:
        kind = _read_script_kind(found.group(2), names)

        names[found.group(1)] = _read_kind_or_name(kind, found.group(1))


def _read_script_kind(operand: str, names: dict[str, _Kind]) -> _Kind:
    """The kind of an operand: a difference, a recorded-time call or field, the clock, a number, or its first name."""
    terms = _split_differences(_strip_group(operand.strip()))
    bare = operand.strip().strip(_SCRIPT_STRIPPED_CHARACTERS)
    words = bare.split()
    parts = [part for part in _SCRIPT_NAME_SPLIT_PATTERN.split(words[0] if words else "") if part]

    if len(terms) > 1:
        return _read_difference_kind([_read_script_kind(term, names) for term in terms])
    elif _SCRIPT_RECORDED_PATTERN.search(operand):
        return _Kind.RECORDED
    elif _SCRIPT_CLOCK_PATTERN.search(operand):
        return _Kind.CLOCK
    elif not parts or _SCRIPT_NUMBER_PATTERN.fullmatch(parts[-1]):
        return _Kind.SPAN
    elif len(parts) == 1 and parts[0] in names:
        return names[parts[0]]
    else:
        return _read_name_kind(parts[-1])


def _strip_group(operand: str) -> str:
    """The inside of an operand wrapped whole in one pair of parentheses, else the operand."""
    is_group = operand.startswith(_SCRIPT_OPENING) and _find_matching_closing(operand) == len(operand) - 1

    return operand[1:-1].strip() if is_group else operand


def _split_differences(operand: str) -> list[str]:
    """The terms of a subtraction outside any parentheses, such as Date.now() and start in Date.now() - start."""
    terms, depth, start = [], 0, 0

    for index, character in enumerate(operand):
        depth += _DEPTH_STEPS.get(character, 0)
        if depth == 0 and operand.startswith(_SCRIPT_MINUS, index):
            terms.append(operand[start:index])
            start = index + len(_SCRIPT_MINUS)
    return [*terms, operand[start:]]


def _read_difference_kind(kinds: list[_Kind]) -> _Kind:
    """Two times subtracted give a span; a time minus a span stays that time, as in the Python reading."""
    times = [kind for kind in kinds if kind != _Kind.SPAN]

    return times[0] if len(times) == 1 else _Kind.SPAN


def _read_kind_or_name(kind: _Kind, name: str) -> _Kind:
    """A value's kind, or what the name it is given says when its source is unknown."""
    return kind if kind != _Kind.UNKNOWN else _read_name_kind(name)


def _read_name_kind(name: str) -> _Kind:
    if _CONSTANT_NAME_PATTERN.match(name):
        return _Kind.SPAN
    elif _CLOCK_NAME_PATTERN.match(name):
        return _Kind.CLOCK
    else:
        return _read_words_kind(name)


def _read_words_kind(name: str) -> _Kind:
    """The kind a name's words say, read as lowercase words so createdAt, created_at, and CREATED_AT match alike."""
    words = _WORD_START_PATTERN.sub(_WORD_SEPARATOR, name).lower()

    if _TIME_NAME_PATTERN.search(words):
        return _Kind.TIME_NAMED
    elif _DURATION_NAME_PATTERN.search(words):
        return _Kind.SPAN
    else:
        return _Kind.UNKNOWN


def _read_field_kind(field: str) -> _Kind:
    return _Kind.RECORDED if field in _STATUS_TIME_FIELDS else _read_name_kind(field)


def _read_key_kind(key: ast.expr) -> _Kind:
    """The kind a record's field gets from its key: a string, or a constant whose name says the field."""
    key_name = _read_dotted_name(key)

    if key_name and key_name[-1] in _RECORDED_KEYS:
        return _Kind.RECORDED
    elif isinstance(key, ast.Constant) and isinstance(key.value, str):
        return _read_words_kind(key.value)
    elif isinstance(key, ast.Name) and _CONSTANT_NAME_PATTERN.match(key.id):
        return _read_name_kind(key.id.strip(_WORD_SEPARATOR).lower().removesuffix(_KEY_SUFFIX))
    else:
        return _Kind.UNKNOWN


def _is_comparison(kinds: Sequence[_Kind]) -> bool:
    """Whether an order comparison or a subtraction between values of these kinds orders by recorded times."""
    timed = [kind for kind in kinds if kind != _Kind.SPAN]
    present = set(timed)

    if _Kind.RECORDED in present:
        return len(timed) >= 2
    elif _Kind.CLOCK in present:
        return bool(present & {_Kind.TIME_NAMED, _Kind.UNKNOWN})
    else:
        return timed.count(_Kind.TIME_NAMED) >= 2


def _combine(kinds: Iterable[_Kind]) -> _Kind:
    present = set(kinds)

    return next((kind for kind in _KIND_PRIORITY if kind in present), _Kind.SPAN)


def _shorten(line: str) -> str:
    return line.strip()[:_LINE_SHOWN_LENGTH]


def _read_dotted_name(node: ast.expr) -> list[str]:
    parts: list[str] = []

    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return list(reversed(parts))


def _list_assigned_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    elif isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _list_assigned_names(element)]
    else:
        return []


def _read_collection_name(node: ast.Call) -> str | None:
    """The name of the list or set a call like found.append(value) adds to, or None for any other call."""
    function = node.func

    if (
        isinstance(function, ast.Attribute)
        and function.attr in _COLLECTING_METHODS
        and isinstance(function.value, ast.Name)
    ):
        return function.value.id
    else:
        return None


def _walk_own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """The node and everything under it, apart from functions and lambdas defined there, which are read on their own."""
    if isinstance(node, ast.Lambda):
        yield node
    elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield node
        for child in ast.iter_child_nodes(node):
            yield from _walk_own_nodes(child)


class _Module:
    """One Python program: its functions with their full names, and those that return a recorded time."""

    def __init__(self, tree: ast.Module) -> None:
        self._tree = tree
        self._aliases = {
            alias.asname or alias.name: [
                *(node.module.split(_ATTRIBUTE_SEPARATOR) if isinstance(node, ast.ImportFrom) and node.module else []),
                *alias.name.split(_ATTRIBUTE_SEPARATOR),
            ]
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        self._functions = list(self._list_functions(tree, []))
        self._recorded_returns: set[str] = set()

        for _ in range(_RETURN_PASSES):
            self._recorded_returns |= {
                function.name for _, function in self._functions if self._is_recorded_return(function)
            }

    def find_comparisons(self) -> Iterator[tuple[str, int]]:
        yield from ((_MODULE_FUNCTION, line) for line in _Scope(self, self._tree.body).find_comparisons())
        for name, function in self._functions:
            yield from ((name, line) for line in _Scope(self, function.body).find_comparisons())

    def expand_imported_name(self, name: list[str]) -> list[str]:
        """The dotted name with an imported alias replaced by what it imports, such as dt.now as datetime.now."""
        return [*self._aliases.get(name[0], [name[0]]), *name[1:]] if name else name

    def is_recorded_return(self, function: ast.expr) -> bool:
        """Whether a called name is a function of this file, called bare or on self or cls, that returns a recorded time."""
        name = _read_dotted_name(function)
        is_own = len(name) == 1 or (len(name) == 2 and name[0] in _OWN_RECEIVERS)

        return is_own and name[-1] in self._recorded_returns

    def _list_functions(
        self, node: ast.AST, names: list[str]
    ) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                full = [*names, child.name]

                yield _ATTRIBUTE_SEPARATOR.join(full), child
                yield from self._list_functions(child, full)
            elif isinstance(child, ast.ClassDef):
                yield from self._list_functions(child, [*names, child.name])
            else:
                yield from self._list_functions(child, names)

    def _is_recorded_return(self, function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        scope = _Scope(self, function.body)

        return any(
            isinstance(node, ast.Return) and node.value is not None and scope.read_kind(node.value) == _Kind.RECORDED
            for statement in function.body
            for node in _walk_own_nodes(statement)
        )


class _Scope:
    """The kinds of the names one function body assigns, and the comparisons it makes."""

    def __init__(self, module: _Module, roots: Sequence[ast.AST], names: dict[str, _Kind] | None = None) -> None:
        self._module = module
        self._nodes = [node for root in roots for node in _walk_own_nodes(root)]
        self._names = dict(names or {})

        for _ in range(_SETTLING_PASSES):
            for node in self._nodes:
                self._record_names(node)

    def find_comparisons(self) -> Iterator[int]:
        for node in self._nodes:
            if isinstance(node, ast.Lambda):
                yield from self._make_lambda_scope(node).find_comparisons()
            elif self._is_comparing(node):
                yield getattr(node, "lineno", 0)

    def read_kind(self, node: ast.expr) -> _Kind:
        if isinstance(node, ast.Constant):
            return _Kind.SPAN
        elif isinstance(node, ast.Name):
            return self._names.get(node.id, _read_name_kind(node.id))
        elif isinstance(node, ast.Attribute):
            return _read_field_kind(node.attr)
        elif isinstance(node, ast.Call):
            return self._read_call_kind(node)
        elif isinstance(node, ast.BinOp):
            return self._read_operation_kind(node)
        elif isinstance(node, ast.UnaryOp):
            return self.read_kind(node.operand)
        elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return _combine(self.read_kind(element) for element in node.elts)
        elif isinstance(node, ast.IfExp):
            return _combine([self.read_kind(node.body), self.read_kind(node.orelse)])
        elif isinstance(node, ast.BoolOp):
            return _combine(self.read_kind(value) for value in node.values)
        elif isinstance(node, ast.Subscript):
            return self._read_subscript_kind(node)
        elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
            return self._read_comprehension_kind(node)
        elif isinstance(node, ast.Lambda):
            return self._make_lambda_scope(node).read_kind(node.body)
        else:
            return _Kind.UNKNOWN

    def _record_names(self, node: ast.AST) -> None:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            kind = self.read_kind(node.value)

            for name in (name for target in targets for name in _list_assigned_names(target)):
                self._bind_name(name, kind)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            for name in _list_assigned_names(node.target):
                self._bind_name(name, self.read_kind(node.iter))
        elif isinstance(node, ast.NamedExpr):
            self._bind_name(node.target.id, self.read_kind(node.value))
        elif isinstance(node, ast.Call):
            self._record_collection(node)

    def _bind_name(self, name: str, kind: _Kind) -> None:
        """Keep every kind a name is given in the function, so an else branch setting None or 0 cannot hide a time."""
        resolved = _read_kind_or_name(kind, name)

        self._names[name] = _combine([self._names[name], resolved]) if name in self._names else resolved

    def _record_collection(self, node: ast.Call) -> None:
        """Mark a list or set that gathers recorded or time-named values, so ordering it later is found."""
        kind = _combine(self.read_kind(argument) for argument in node.args)
        collection = _read_collection_name(node)

        if collection is not None and kind in (_Kind.RECORDED, _Kind.TIME_NAMED):
            self._bind_name(collection, kind)

    def _read_call_kind(self, node: ast.Call) -> _Kind:
        name = self._module.expand_imported_name(_read_dotted_name(node.func))
        last = name[-1] if name else ""

        if tuple(name[-2:]) in _CLOCK_CALLS:
            return _Kind.CLOCK
        elif last in _RECORDED_CALLS or self._module.is_recorded_return(node.func):
            return _Kind.RECORDED
        elif last in _DURATION_CALLS:
            return _Kind.SPAN
        elif last in _PASSING_METHODS and isinstance(node.func, ast.Attribute):
            return self.read_kind(node.func.value)
        elif last in _PASSING_FUNCTIONS:
            return _combine(self.read_kind(argument) for argument in node.args)
        elif last == _GET_METHOD and node.args:
            return _read_key_kind(node.args[0])
        else:
            return _Kind.UNKNOWN

    def _read_operation_kind(self, node: ast.BinOp) -> _Kind:
        left, right = self.read_kind(node.left), self.read_kind(node.right)
        is_scaled_span = isinstance(node.op, _SCALING_OPERATORS) and _Kind.SPAN in (left, right)
        is_interval = isinstance(node.op, ast.Sub) and _Kind.SPAN not in (left, right)

        if (is_scaled_span and {left, right} <= _SPAN_PARTNERS) or is_interval:
            return _Kind.SPAN
        elif _Kind.CLOCK in (left, right) and {left, right} <= {_Kind.CLOCK, *_SPAN_PARTNERS}:
            return _Kind.CLOCK
        else:
            return _combine([left, right])

    def _read_comprehension_kind(self, node: ast.GeneratorExp | ast.ListComp | ast.SetComp) -> _Kind:
        names = dict(self._names)

        for generator in node.generators:
            for name in _list_assigned_names(generator.target):
                kind = self.read_kind(generator.iter)

                names[name] = _read_kind_or_name(kind, name)
        return _Scope(self._module, [], names).read_kind(node.elt)

    def _read_subscript_kind(self, node: ast.Subscript) -> _Kind:
        """A field of a recorded value is recorded, an item of a time-named list is time-named, else the key says."""
        value, key = self.read_kind(node.value), _read_key_kind(node.slice)

        if value == _Kind.RECORDED or (value == _Kind.TIME_NAMED and key == _Kind.UNKNOWN):
            return value
        else:
            return key

    def _read_sort_key_kind(self, key: ast.expr) -> _Kind:
        name = self._module.expand_imported_name(_read_dotted_name(key))

        if name and (name[-1] in _RECORDED_CALLS or self._module.is_recorded_return(key)):
            return _Kind.RECORDED
        elif isinstance(key, ast.Call):
            return self._read_getter_kind(key)
        elif isinstance(key, ast.Lambda):
            return self.read_kind(key)
        else:
            return _Kind.UNKNOWN

    def _read_getter_kind(self, getter: ast.Call) -> _Kind:
        """The kind of the fields operator.attrgetter or operator.itemgetter reads, or unknown for another call."""
        name = self._module.expand_imported_name(_read_dotted_name(getter.func))[-1:]
        fields = [str(argument.value) for argument in getter.args if isinstance(argument, ast.Constant)]

        if name == [_ATTRIBUTE_GETTER]:
            return _combine(_read_field_kind(field.split(_ATTRIBUTE_SEPARATOR)[-1]) for field in fields)
        elif name == [_ITEM_GETTER]:
            return _combine(_read_key_kind(argument) for argument in getter.args)
        else:
            return _Kind.UNKNOWN

    def _make_lambda_scope(self, node: ast.Lambda) -> _Scope:
        """A lambda's own scope: its parameters hide the function's names of the same spelling."""
        parameters = {argument.arg for argument in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
        names = {name: kind for name, kind in self._names.items() if name not in parameters}

        return _Scope(self._module, [node.body], names)

    def _is_comparing(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Compare):
            parts = [node.left, *node.comparators]

            return any(
                isinstance(operator, _ORDER_OPERATORS)
                and _is_comparison([self.read_kind(parts[index]), self.read_kind(parts[index + 1])])
                for index, operator in enumerate(node.ops)
            )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
            return _is_comparison([self.read_kind(node.left), self.read_kind(node.right)])
        elif isinstance(node, ast.Call):
            return self._is_ordering_call(node)
        else:
            return False

    def _is_ordering_call(self, node: ast.Call) -> bool:
        name = self._module.expand_imported_name(_read_dotted_name(node.func))
        last = name[-1] if name else ""
        is_heap = last in _HEAP_CALLS
        arguments = node.args[1:2] if is_heap else node.args
        keys = [keyword.value for keyword in node.keywords if keyword.arg == _SORT_KEY_ARGUMENT]
        keys += node.args[2:3] if is_heap else []

        if last in _ORDERING_CALLS and keys:
            return self._read_sort_key_kind(keys[0]) in (_Kind.RECORDED, _Kind.TIME_NAMED)
        elif last in _ORDERING_CALLS and len(arguments) >= 2:
            return _is_comparison([self.read_kind(argument) for argument in arguments])
        elif last in _ORDERING_CALLS:
            ordered = arguments[0] if arguments else getattr(node.func, "value", None)

            return isinstance(ordered, ast.expr) and self.read_kind(ordered) in (_Kind.RECORDED, _Kind.TIME_NAMED)
        else:
            return False


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
