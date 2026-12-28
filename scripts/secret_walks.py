"""The secret files a call that reads every file under a folder would show, found by walking the folder.

The secret read guard judges the paths a command names, and a folder counts only as a credential folder or above a
read this computer's settings refuse, so `find . -exec cat {} +`, `grep -r KEY .`, and a content search of the Grep
tool in a folder holding `.env` showed it unasked (follow-up of 2026-12-17, reproduced 2026-12-29). A walk here visits
the files such a program reads, as its own rules leave them (hidden files, the folders Git's ignore rules list, its
include and exclude patterns, links, a depth limit), and judges each by its path and name, reading only the head of
the few files whose name rules read one, since reading every settings file under a folder of packages would cost the
guard seconds. A folder too large to walk within the limit, or one the walk cannot open, counts as unknown, which the
guard refuses rather than pass unseen (decision 2026-11-26). Where the hook cannot tell how a program would read a
pattern, it keeps the file, so a doubt refuses more rather than less. The walks of one judgment are kept until the
next starts (clear_walks).
"""

from __future__ import annotations

import functools
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from typing import Protocol

from secret_files import MAX_CONTENT_BYTES, read_file_start
from secret_paths import PathRules, SecretFinding, read_path_rules

_WALK_ENTRY_LIMIT = 200_000
# The secret read guard refuses a call when it does not answer within Claude Code's 30-second hook limit, so a walk
# stops well inside it, Git's answers included, and counts as unknown (review of the code, 2026-12-29)
_WALK_SECONDS = 12.0
_GIT_TIMEOUT_SECONDS = 5
_GIT_SAFE_OPTIONS = ("-c", "core.fsmonitor=false", "--no-optional-locks")
_HIDDEN_NAME_START = "."
_PATH_SEPARATOR = "/"
_GIT_NAME_END = "\0"
_ENCODING = "utf-8"
_NAME_ERRORS = "surrogateescape"
_SHOWN_FINDING_LIMIT = 5
_TOO_LARGE_REASON = (
    "{folder} holds too many files and folders to check for secret files before the call (more than {limit:,}, or "
    "longer than {seconds:g} seconds); name the files or a smaller folder"
)
# Claude Code's own grep skips what Git ignores and the system's grep reads it, so `grep -r KEY .` reads a .env Git
# ignores only outside Claude Code (review of the code, 2026-12-29); the hint names the searches that skip it
_IGNORED_HINT = " (a search of the whole folder reads it; the Grep tool and rg leave out files Git ignores)"
_UNREADABLE_REASON = "{path} could not be opened to check for secret files before the call"
_MORE_FINDINGS_NOTE = "and {count} more secret files under {folder}"
_GLOB_PIECE_PATTERN = re.compile(r"\*\*/|/\*\*$|\*\*|\*|\?|\[[^\]/]+\]|\\.|.", re.DOTALL)
# fnmatch(3) without FNM_PATHNAME, as find's -name and -path and grep's --include read a pattern: "*" and "?" cross
# "/", a class may start with "!" or "^" and hold "]" first, and "\" makes the next character plain; Python's fnmatch
# reads "\" and "[^" as plain characters, which let `-name '\.e*'` pass (review of the code, 2026-12-29)
_NAME_GLOB_PIECE_PATTERN = re.compile(r"\*|\?|\[[!^]?\]?[^\]]*\]|\\.|.", re.DOTALL)
_NAME_GLOB_EXPRESSIONS = {"*": ".*", "?": "."}
_GLOB_PIECE_EXPRESSIONS = {"**/": "(?:.*/)?", "/**": "/.*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
_CLASS_NEGATIONS = ("!", "^")
_CLASS_START = "["
_ESCAPE_MARK = "\\"
# The characters a class in a Python pattern reads apart from a glob's class; "-" keeps its range meaning.
_CLASS_SPECIAL_PATTERN = re.compile(r"[\\\[\]^&~|]")
_BRACE_PATTERN = re.compile(r"\{([^{}]*)\}")
_BRACE_MARKS = ("{", "}")
_BRACE_SEPARATOR = ","
_ANY_DEPTH_PREFIX = "(?:.*/)?"


class PathFilter(Protocol):
    """Which files and folders below a walked folder a program reads, by their path below it joined with "/", and
    which it reads even when hidden or listed by Git's ignore rules."""

    def keeps_file(self, folder: str, path: str) -> bool: ...

    def keeps_folder(self, folder: str, path: str) -> bool: ...

    def overrides(self, path: str, is_folder: bool) -> bool: ...


@dataclass(frozen=True)
class FolderRead:
    """A read of every file under some folders, as its program walks them, `folders` as the call wrote them:
    `follows_ignore_files` says the program skips what Git's ignore rules list, `max_depth` counts the folder's own
    entries as depth 1, as find's `-maxdepth` and ripgrep's `--max-depth` do, and `reads_linked_files` says a
    file reached as a link is read where it leads though links to folders are not followed, as the program find runs
    on each path opens it; grep and ripgrep skip such a link (checked on this Mac, 2026-12-29)."""

    folders: tuple[str, ...]
    reads_hidden: bool
    follows_ignore_files: bool
    follows_links: bool
    max_depth: int | None
    path_filter: PathFilter
    reads_linked_files: bool = False


@dataclass(frozen=True)
class GlobFilter:
    """Globs as ripgrep, ugrep's `-g`, and the Grep tool read them, written as Git's ignore files are: one without a
    "/" but a trailing one matches a name at any depth, any other is matched from the folder searched, `*` stays within
    a folder and `**` crosses folders, and the last glob that matches decides; a file no glob matches is kept unless
    some glob keeps files (ripgrep's guide, "Manual filtering: globs"). A kept glob is matched ignoring letter case and
    a skipping one minding it, and one with braces is read for each choice; a glob this reading cannot follow, nested
    braces, keeps every file it might."""

    globs: tuple[tuple[str, bool], ...]

    def keeps_file(self, folder: str, path: str) -> bool:
        decision = self._read_last_match(path, False)
        has_kept = any(is_kept for _, is_kept in self.globs)

        return decision if decision is not None else not has_kept

    def keeps_folder(self, folder: str, path: str) -> bool:
        return self._read_last_match(path, True) is not False

    def overrides(self, path: str, is_folder: bool) -> bool:
        """A path a glob keeps is read even when hidden or ignored, as `rg -g '*.txt'` reads an ignored notes.txt
        but not one in an ignored folder `*.txt` does not match (checked with ripgrep and the Grep tool on this
        Mac, 2026-12-29)."""
        return self._read_last_match(path, is_folder) is True

    def _read_last_match(self, path: str, is_folder: bool) -> bool | None:
        """Whether the last glob that matches keeps the path, or None when none matches; a glob ending in "/" matches
        folders only."""
        matched = [
            is_kept
            for glob, is_kept in self.globs
            if (is_folder or not glob.endswith(_PATH_SEPARATOR)) and _matches_glob(glob, path, is_kept)
        ]

        return matched[-1] if matched else None


@dataclass(frozen=True)
class NameFilter:
    """Patterns matched to the last name of a file or folder with the shell's wildcards, as grep's `--include`,
    `--exclude`, and `--exclude-dir` and diff's `-x` match them (checked with macOS grep and diff, 2026-12-29): for
    files the last of the include and exclude patterns that matches decides, and a file none matches is kept unless
    the first of them is an include (GNU grep's manual, "File and Directory Selection")."""

    file_patterns: tuple[tuple[str, bool], ...]
    skipped_folders: tuple[str, ...]

    def keeps_file(self, folder: str, path: str) -> bool:
        name = os.path.basename(path)
        matched = [is_kept for pattern, is_kept in self.file_patterns if matches_name_glob(pattern, name, False)]
        first_keeps = bool(self.file_patterns) and self.file_patterns[0][1]

        return matched[-1] if matched else not first_keeps

    def keeps_folder(self, folder: str, path: str) -> bool:
        name = os.path.basename(path)

        return not any(matches_name_glob(pattern, name, False) for pattern in self.skipped_folders)

    def overrides(self, path: str, is_folder: bool) -> bool:
        return False


@dataclass(frozen=True)
class BothFilters:
    """Two filters a program applies together, as ugrep's globs and its include and exclude options."""

    first: PathFilter
    second: PathFilter

    def keeps_file(self, folder: str, path: str) -> bool:
        return self.first.keeps_file(folder, path) and self.second.keeps_file(folder, path)

    def keeps_folder(self, folder: str, path: str) -> bool:
        return self.first.keeps_folder(folder, path) and self.second.keeps_folder(folder, path)

    def overrides(self, path: str, is_folder: bool) -> bool:
        return self.first.overrides(path, is_folder) or self.second.overrides(path, is_folder)


def clear_walks() -> None:
    """The walks one judgment keeps, cleared by the guard that starts the next."""
    _walk_folder.cache_clear()


def matches_name_glob(pattern: str, text: str, folds_case: bool) -> bool:
    return _compile_name_glob(pattern, folds_case).fullmatch(text) is not None


def list_walked_secrets(read: FolderRead, cwd: str | None) -> list[str]:
    """A line for each secret file the read would show, at most a few per folder, one for each folder too large to
    walk, and one for each folder that could not be opened."""
    return [line for folder in read.folders for line in _describe_folder_secrets(read, folder, cwd)]


def _describe_folder_secrets(read: FolderRead, folder: str, cwd: str | None) -> list[str]:
    walk = _walk_folder(read, folder, os.path.join(cwd or "", os.path.expanduser(folder)))
    hint = "" if read.follows_ignore_files else _IGNORED_HINT
    lines = [f"{_describe_finding(folder, path, finding)}{hint}" for path, finding in walk.found[:_SHOWN_FINDING_LIMIT]]
    more = len(walk.found) - _SHOWN_FINDING_LIMIT
    unreadable = [_UNREADABLE_REASON.format(path=os.path.join(folder, path)) for path in walk.unreadable]
    too_large = _TOO_LARGE_REASON.format(folder=folder, limit=_WALK_ENTRY_LIMIT, seconds=_WALK_SECONDS)
    rest = [_MORE_FINDINGS_NOTE.format(count=more, folder=folder)] if more > 0 else []

    return [*([] if walk.is_complete else [too_large]), *unreadable, *lines, *rest]


def _describe_finding(folder: str, path: str, finding: SecretFinding) -> str:
    return SecretFinding(os.path.join(folder, path), finding.kind, finding.detail).describe()


@dataclass(frozen=True)
class _Walk:
    found: tuple[tuple[str, SecretFinding], ...]
    unreadable: tuple[str, ...]
    is_complete: bool


@dataclass(frozen=True)
class _Entry:
    """A folder to list: its path below the walked folder with a trailing "/", where it is, its depth, the folders
    above it a link could lead back to, and whether a link led to it, below which Git answers nothing."""

    path: str
    real: str
    depth: int
    ancestors: frozenset[tuple[int, int]]
    is_linked: bool


@functools.cache
def _walk_folder(read: FolderRead, folder: str, full_folder: str) -> _Walk:
    """The secret files the read would reach under one folder, each by its path below it, walked one depth at a time
    so a program that skips what Git's ignore rules list skips those folders here too, asked of Git once per depth:
    a project with three worktrees under an ignored folder holds over 200,000 entries a search never reads (review
    of plan v1, 2026-12-29). The entry limit and the time limit are checked at each folder listed, so one wide level
    cannot run past them, and a folder left unlisted for them leaves the walk incomplete, even when no folder below
    remains (review of the code, 2026-12-29)."""
    found: list[tuple[str, SecretFinding]] = []
    unreadable: list[str] = []
    real_folder = os.path.realpath(full_folder)
    identity = _read_path_identity(real_folder)
    level = [_Entry("", real_folder, 1, frozenset([identity] if identity is not None else []), False)]
    rules = read_path_rules()
    deadline = time.monotonic() + _WALK_SECONDS
    count = 0
    is_cut = False

    while level and not is_cut:
        folders: list[_Entry] = []
        files: list[tuple[str, SecretFinding]] = []
        linked: set[str] = set()

        for entry in level:
            is_cut = is_cut or not _is_within_limits(count, deadline)
            is_listed = not is_cut and (read.max_depth is None or entry.depth <= read.max_depth)
            listed = _list_entries(entry.real) if is_listed else []
            entries = listed or []
            kept_files = _list_kept_files(read, folder, entry, entries)
            judged = _judge_files(rules, kept_files)

            count += len(entries)
            unreadable.extend([entry.path.rstrip(_PATH_SEPARATOR) or os.curdir] if listed is None else [])
            unreadable.extend(judged.unreadable)
            folders.extend(_list_kept_folders(read, folder, entry, entries))
            files.extend(judged.found)
            linked.update(path for path, item in kept_files if entry.is_linked or item.is_symlink())
        ignored = _list_ignored(full_folder, _list_asked_paths(read, folders, files, linked), read, deadline)
        level = [item for item in folders if item.path not in ignored]
        found.extend(item for item in files if item[0] not in ignored)
    return _Walk(tuple(found), tuple(unreadable), not level and not is_cut)


def _is_within_limits(count: int, deadline: float) -> bool:
    return count <= _WALK_ENTRY_LIMIT and time.monotonic() < deadline


def _list_asked_paths(
    read: FolderRead,
    folders: list[_Entry],
    files: list[tuple[str, SecretFinding]],
    linked: set[str],
) -> list[str]:
    """The paths of a level to ask Git's ignore rules about: not one a glob keeps, which overrides them, and not one
    a link led to, which makes Git refuse the whole question ("beyond a symbolic link"), so it counts as not ignored."""
    folder_paths = [item.path for item in folders if not item.is_linked]
    file_paths = [path for path, _ in files if path not in linked]

    return [
        *(path for path in folder_paths if not read.path_filter.overrides(path.rstrip(_PATH_SEPARATOR), True)),
        *(path for path in file_paths if not read.path_filter.overrides(path, False)),
    ]


def _list_entries(folder: str) -> list[os.DirEntry[str]] | None:
    """A folder's entries, or None for one the walk cannot open."""
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return None


def _list_kept_folders(
    read: FolderRead,
    folder: str,
    parent: _Entry,
    entries: list[os.DirEntry[str]],
) -> list[_Entry]:
    """The folders the program goes into, without one a link leads back to above it, as find and ripgrep skip a
    loop; a folder reached by two links that make no loop is walked under each, as they read it twice."""
    kept: list[_Entry] = []

    for entry in entries:
        path = f"{parent.path}{entry.name}"
        is_kept = (
            _is_folder(entry, read) and _is_shown(read, path, True) and read.path_filter.keeps_folder(folder, path)
        )
        identity = _read_identity(entry) if read.follows_links and is_kept else None
        is_new = identity is None or identity not in parent.ancestors

        if is_kept and is_new:
            ancestors = parent.ancestors | ({identity} if identity is not None else set())
            is_linked = parent.is_linked or entry.is_symlink()

            kept.append(
                _Entry(f"{path}{_PATH_SEPARATOR}", _resolve_entry(entry), parent.depth + 1, ancestors, is_linked)
            )
    return kept


def _list_kept_files(
    read: FolderRead,
    folder: str,
    parent: _Entry,
    entries: list[os.DirEntry[str]],
) -> list[tuple[str, os.DirEntry[str]]]:
    reads_links = read.follows_links or read.reads_linked_files
    paths = [
        (f"{parent.path}{entry.name}", entry)
        for entry in entries
        if not _is_folder(entry, read) and (reads_links or not entry.is_symlink())
    ]

    return [
        (path, entry)
        for path, entry in paths
        if _is_shown(read, path, False) and read.path_filter.keeps_file(folder, path)
    ]


@dataclass(frozen=True)
class _JudgedFiles:
    found: list[tuple[str, SecretFinding]]
    unreadable: list[str]


def _judge_files(rules: PathRules, files: list[tuple[str, os.DirEntry[str]]]) -> _JudgedFiles:
    """The secret files among those a program reads, and those whose head the name rules need and cannot be read.
    Only a regular file's head is read, since opening a pipe named like a key waits for a writer."""
    judged = _JudgedFiles([], [])

    for path, entry in files:
        resolved = _resolve_entry(entry)
        reader = functools.cache(functools.partial(_read_regular_file_start, resolved))

        try:
            finding = rules.judge(entry.path, resolved, reader)
        except OSError:
            judged.unreadable.append(path)
        else:
            judged.found.extend([(path, finding)] if finding is not None else [])
    return judged


def _read_regular_file_start(path: str) -> bytes | None:
    try:
        is_regular = stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return None
    else:
        return read_file_start(path, MAX_CONTENT_BYTES) if is_regular else None


def _is_shown(read: FolderRead, path: str, is_folder: bool) -> bool:
    """A program that skips hidden files still reads one its glob keeps."""
    is_hidden = os.path.basename(path).startswith(_HIDDEN_NAME_START)

    return read.reads_hidden or not is_hidden or read.path_filter.overrides(path, is_folder)


def _is_folder(entry: os.DirEntry[str], read: FolderRead) -> bool:
    try:
        return entry.is_dir(follow_symlinks=read.follows_links)
    except OSError:
        return False


def _resolve_entry(entry: os.DirEntry[str]) -> str:
    return os.path.realpath(entry.path) if entry.is_symlink() else entry.path


def _read_path_identity(path: str) -> tuple[int, int] | None:
    try:
        status = os.stat(path)
    except OSError:
        return None
    else:
        return status.st_dev, status.st_ino


def _read_identity(entry: os.DirEntry[str]) -> tuple[int, int] | None:
    return _read_path_identity(entry.path)


def _list_ignored(folder: str, paths: list[str], read: FolderRead, deadline: float) -> set[str]:
    """The paths Git's ignore rules list, for a program that skips them, tracked or not, as ripgrep and the Grep tool
    do; a folder is asked with its trailing "/", so a rule for folders only matches it. When Git cannot answer, as
    outside a repository or past the walk's time, none is ignored, which walks more rather than less, and the time
    limit then ends the walk as unknown. A name that is not UTF-8 goes to Git as its own bytes."""
    remaining = min(_GIT_TIMEOUT_SECONDS, deadline - time.monotonic())

    if read.follows_ignore_files and paths and remaining > 0:
        try:
            result = subprocess.run(
                ["git", *_GIT_SAFE_OPTIONS, "-C", folder, "check-ignore", "--no-index", "--stdin", "-z"],
                input=_GIT_NAME_END.join(paths) + _GIT_NAME_END,
                capture_output=True,
                text=True,
                encoding=_ENCODING,
                errors=_NAME_ERRORS,
                timeout=remaining,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return set()
        else:
            return set(result.stdout.split(_GIT_NAME_END)) - {""} if result.returncode == 0 else set()
    else:
        return set()


def _matches_glob(glob: str, path: str, is_kept: bool) -> bool:
    """Whether a glob matches a path; one this reading cannot follow matches when it keeps files and not when it
    skips them, so a doubt keeps the file."""
    choices = _expand_braces(glob)
    target = path.casefold() if is_kept else path

    if choices is None:
        return is_kept
    else:
        return any(_compile_glob(choice, is_kept).fullmatch(target) is not None for choice in choices)


def _expand_braces(glob: str) -> list[str] | None:
    """Each glob a glob with braces stands for, or None for braces nested or left open."""
    found = _BRACE_PATTERN.search(glob)

    if found is None:
        return None if any(mark in glob for mark in _BRACE_MARKS) else [glob]
    else:
        head, tail = glob[: found.start()], glob[found.end() :]
        expanded = [_expand_braces(f"{head}{choice}{tail}") for choice in found.group(1).split(_BRACE_SEPARATOR)]
        choices = [choice for item in expanded for choice in item or []]

        return None if any(item is None for item in expanded) else choices


@functools.cache
def _compile_glob(glob: str, folds_case: bool) -> re.Pattern[str]:
    """A glob as a pattern for a path below the folder searched: one holding a "/" before its end is anchored there,
    any other matches at any depth."""
    trimmed = glob.rstrip(_PATH_SEPARATOR) or glob
    is_anchored = _PATH_SEPARATOR in trimmed
    pieces = _GLOB_PIECE_PATTERN.findall(trimmed.removeprefix(_PATH_SEPARATOR))
    expression = "".join(
        _translate_glob_piece(piece.casefold() if folds_case else piece, _GLOB_PIECE_EXPRESSIONS) for piece in pieces
    )

    return re.compile(expression if is_anchored else f"{_ANY_DEPTH_PREFIX}{expression}", re.DOTALL)


def _translate_glob_piece(piece: str, expressions: dict[str, str]) -> str:
    """One piece of a glob as a pattern: a wildcard by the reading's table, a class, an escaped character, or a plain
    one; a class left empty, as `[!]` is, is plain text, as fnmatch(3) reads an unclosed class (review of the code,
    2026-12-29)."""
    inner = piece[1:-1]
    body = inner[1:] if inner.startswith(_CLASS_NEGATIONS) else inner

    if piece in expressions:
        return expressions[piece]
    elif piece.startswith(_CLASS_START) and body:
        return _translate_glob_class(inner)
    elif piece.startswith(_ESCAPE_MARK) and len(piece) == 2:
        return re.escape(piece[1])
    else:
        return re.escape(piece)


@functools.cache
def _compile_name_glob(pattern: str, folds_case: bool) -> re.Pattern[str]:
    pieces = _NAME_GLOB_PIECE_PATTERN.findall(pattern)
    flags = re.DOTALL | re.IGNORECASE if folds_case else re.DOTALL

    return re.compile("".join(_translate_glob_piece(piece, _NAME_GLOB_EXPRESSIONS) for piece in pieces), flags)


def _translate_glob_class(inner: str) -> str:
    is_negated = inner.startswith(_CLASS_NEGATIONS)
    body = _CLASS_SPECIAL_PATTERN.sub(r"\\\g<0>", inner[1:] if is_negated else inner)

    return f"[^{body}]" if is_negated else f"[{body}]"
