"""Start an outside review on Gemini through the Antigravity CLI (`agy`), read-only, and read its answer.

The reviewer runs as the `outside-reviewer` agent, whose only tool is `read_file`: Antigravity's permission rules
did not stop its web search, subagent, schedule, and message tools, while an agent's tool list removed them (tests on
2026-12-07, Antigravity CLI 1.5.25), so the run checks that agent before it starts. Deny rules still refuse writes, web,
and MCP, and refuse reading the credential stores, Git folders, personal folders the review does not use, everything in
the Claude folder but the configuration the install puts there other than its settings, and every secret-looking file
in the folders the review is given and in that configuration. A read a deny rule refuses lets the run go on, while a
refused action ends it with no answer, so an empty answer, a refused action, or a failed exit fails the review.
"""

from __future__ import annotations

import contextlib
import functools
import glob
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import TextIO

if sys.platform != "win32":
    import fcntl

_SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"

if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from secret_files import ContentReader
from secret_paths import (
    SecretFinding,
    find_file_secret,
    judge_file_name,
    list_credential_stores,
    read_file_bytes,
)

PROGRAM = "agy"
# Antigravity names a model with its thinking level, as `agy models` lists them (2026-12-11); each pair below is that
# model's deepest level there (2026-12-15). Reviews run on Neon to save the share (decision 2026-12-15), and on Carbon,
# which found the rule cross-checks Neon missed in the 12-14 comparison, only in the cases the outside-review skill lists.
MODEL_NAME = "gemini-4-neon"
EFFORT = "xhigh"
MODEL = f"{MODEL_NAME}-{EFFORT}"
CARBON_MODEL_NAME = "gemini-4-carbon"
CARBON_EFFORT = "high"
CARBON_MODEL = f"{CARBON_MODEL_NAME}-{CARBON_EFFORT}"
AGENT = "outside-reviewer"
AGENT_FILE = Path(".gemini") / "config" / "agents" / f"{AGENT}.md"
AGENT_TOOLS_LINE = "tools:"
AGENT_LIST_ITEM = "- "
AGENT_REQUIRED_LINES = ('commandExecutionPolicy: "off"', "subagent: false")
FRONT_MATTER_MARK = "---"
PRINT_TIMEOUT_MINUTES = 60
PRINT_TIMEOUT = f"{PRINT_TIMEOUT_MINUTES}m"
OUTER_TIMEOUT_SECONDS = (PRINT_TIMEOUT_MINUTES + 2) * 60
WINDOWS = "win32"
ENCODING = "utf-8"
MAXIMUM_ARGUMENT_BYTES = 100 * 1024
MINIMUM_FIVE_HOUR_PERCENT = 10
MINIMUM_WEEKLY_PERCENT = 1
WEEKLY_PERCENT_PER_RUNNING_REVIEW = 3
WEEK = timedelta(days=7)
# Points of the weekly share a week may run ahead of the part of the week gone, about five Carbon reviews (2026-12-23).
PACE_MARGIN_PERCENT = 10
# A brief line whose value is filled in: one holding an unfilled placeholder such as "<the user's words>" fails.
FILLED_LINE_PATTERN = r"^{label}:[ \t]*(?![^\n]*<[^>\n]*>)\S"
CARBON_PAST_PACE_LINE = re.compile(FILLED_LINE_PATTERN.format(label="Carbon past pace"), re.MULTILINE)
# Beside the Codex budget ledger, which this follows (2026-12-23).
LEDGER_FILE = Path(".claude") / "gemini-review" / "ledger.jsonl"
UTC_MARK = "Z"
UTC_OFFSET = "+00:00"
SLOT_FOLDER = Path(".gemini") / "outside-review-slots"
SLOT_COUNT = 2
SLOT_NAME = "slot-{index}.lock"
SLOT_TABLE_NAME = "slots.lock"
SLOT_TIME_FORMAT = "%Y-%m-%d %H:%M"
SUCCESS = "SUCCESS"
RESULT_EVENT = "result"
STEP_EVENT = "step_update"
ERROR_STATE = "ERROR"
READ_TOOL = "read_file"
DONE_STATE = "DONE"
STATE_KEY = "state"
TOOL_NAME_KEY = "tool_name"
USAGE_KEY = "usage"
USAGE_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")
GEMINI_GROUP = "Gemini Models"
FIVE_HOUR_LIMIT = "Five Hour Limit Remaining"
WEEKLY_LIMIT = "Weekly Limit Remaining"
PERCENT_MARK = "%"
USAGE_COLUMNS = 4
USAGE_TIMEOUT_SECONDS = 60
WILDCARDS = "*?["
RECURSIVE_WILDCARD = "**"
FOLDER_WILDCARD = "/**"
RULE_OPEN = "("
RULE_CLOSE = ")"
GIT_FOLDER = ".git"
GIT_NULL_SEPARATED = "-z"
NULL_SEPARATOR = "\0"
SKIPPED_FOLDERS = frozenset({GIT_FOLDER, "node_modules", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"})
MAXIMUM_SCANNED_FILES = 50_000
# The whole scan took 1.7 to 2.8 seconds for the last four briefs and one folder at most 26.5 seconds over 670 past
# briefs (2026-12-23), while a device that never answered held a review slot for over an hour (2026-12-22).
SCAN_TIMEOUT_SECONDS = 300
GIT_TIMEOUT_SECONDS = 60
GIT_LISTS = (
    ["ls-files", "--others"],
    ["diff", "--name-only", "--no-renames", "--relative", "HEAD"],
    ["ls-files"],
)
# Conversation records hold capture addresses and any secret a tool returned; reviewers get the masked text and copy
# the transcript text tool writes (2026-12-23).
EXTRA_DENIED = ("~/.gemini", "~/.codex", "~/.claude/projects")
PERSONAL_FOLDERS = ("~/Desktop", "~/Documents", "~/Downloads", "~/Movies", "~/Music", "~/Pictures")
CLAUDE_HOME = "~/.claude"
# What install.py puts in the Claude folder that a review checks the work against, but its settings, which keep each
# computer's own lines and open only when a brief names them. The rest of the folder is every session's transcripts,
# file backups, prompt history, and app state.
REVIEWABLE_CLAUDE_ENTRIES = frozenset(
    {
        "CLAUDE.md",
        "rules",
        "skills",
        "scripts",
        "agents",
        "commands",
        "output-styles",
        "statusline-command.sh",
        "keybindings.json",
    },
)
UNSCANNED_FOLDERS = ("/", "~", "/tmp", "/private/tmp", "/var", "/private/var")
FALLBACK_STEP = "use Codex (--reviewer codex) if the user subscribes to it, or use a same-family reviewer if not"
INSTALL_STEP = "install.py --from-upstream --apply"
ALWAYS_DENIED = ("write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)")
PATH_CHARACTERS = r"[^\s`\"'<>()\[\]{}|,;]"
PATH_BODY = rf"{PATH_CHARACTERS}*(?:\({PATH_CHARACTERS}*\){PATH_CHARACTERS}*)*"
# One scan from left to right, so a path wrapped in angle brackets or quotes, which may hold spaces, is read whole and
# never again in pieces (2026-12-21: the pieces of a wrapped path opened a neighbour with the same start); a plain path
# may hold paired parentheses and follow `file://`, while a web address's `//host` and what follows a closing
# parenthesis are no path.
FILE_URL_START = r"(?:file://)?"
ANGLE_PATH = rf"<{FILE_URL_START}(/[^\n<>]+)>"
DOUBLE_QUOTED_PATH = rf"\"{FILE_URL_START}(/[^\n\"]+)\""
SINGLE_QUOTED_PATH = rf"'{FILE_URL_START}(/[^\n']+)'"
PLAIN_PATH = rf"(?<![\w.~/)>}}]){FILE_URL_START}(?P<plain>/(?!/){PATH_BODY})"
BRIEF_PATH = re.compile(f"{ANGLE_PATH}|{DOUBLE_QUOTED_PATH}|{SINGLE_QUOTED_PATH}|{PLAIN_PATH}")
PLAIN_GROUP = "plain"
# A plain path followed by one of these, or by a closing parenthesis inside a word, was cut off mid-name, as in a
# placeholder such as `projects/<slug>/` or a name with a parenthesis that has no pair.
CUT_MARKS = "<({["
LINE_REFERENCE = re.compile(r"(#L\d+(-L?\d+)?|(:\d+(-\d+)?)+)$")
PATH_TRAILING_MARKS = ".:"


@dataclass(frozen=True)
class Limits:
    five_hour_percent: int
    five_hour_reset: str
    weekly_percent: int
    weekly_reset: str


@dataclass(frozen=True)
class Pace:
    """How much of the week's share is used against how much of the week is gone, in points."""

    used_percent: int
    gone_percent: int
    reset: str

    def describe(self) -> str:
        return f"Gemini's weekly share is {self.used_percent}% used with {self.gone_percent}% of the week gone"

    def is_ahead(self) -> bool:
        return self.used_percent > self.gone_percent + PACE_MARGIN_PERCENT


class LedgerResult(str, Enum):
    """How a review the ledger keeps ended; a str enum, as the Codex budget ledger's kinds, so JSON writes its value."""

    ANSWERED = "answered"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    REFUSED_BY_PACE = "refused: ahead of pace"
    REFUSED_BY_SHARE = "refused: share under the floor"


@dataclass(frozen=True)
class TokenUsage:
    """The token counts agy reports for a run as the event stream names them, thinking already inside output, and the
    files read."""

    input_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    reads: int = 0


@dataclass(frozen=True)
class LedgerEntry:
    """One Gemini review as the ledger keeps it, with the share read before it and how many other reviews ran here then
    (2026-12-23: no per-review cost was kept since 2026-12-07). The share is not read again after the run: readings are
    whole percents a Neon review hardly moves, so the tokens and the next start's reading carry the cost."""

    topic: str
    model: str
    started: str
    ended: str
    others_running: int
    result: LedgerResult
    pace: Pace | None
    before: Limits | None
    usage: TokenUsage


@dataclass(frozen=True)
class ReviewOutcome:
    status: str
    answer: str
    denied_actions: tuple[str, ...]
    refused_reads: tuple[str, ...]
    returncode: int
    timed_out: bool = False
    usage: TokenUsage = TokenUsage()

    def describe_failure(self) -> str:
        if self.timed_out:
            return f"run-review stopped agy after {OUTER_TIMEOUT_SECONDS // 60} minutes"
        elif self.returncode != 0:
            return f"agy ended with exit {self.returncode}"
        elif not self.status:
            return "agy gave no result"
        elif self.status != SUCCESS:
            return f"status {self.status}"
        elif self.denied_actions:
            return f"refused {', '.join(self.denied_actions)}"
        else:
            return "the answer is empty"

    def is_success(self) -> bool:
        return (
            self.returncode == 0
            and not self.timed_out
            and self.status == SUCCESS
            and bool(self.answer.strip())
            and not self.denied_actions
        )


class GeminiRefusal(Exception):
    """A reason the review does not start on Gemini, worded for the user, with the step to take instead."""


class PaceRefusal(GeminiRefusal):
    """A Carbon start refused while the week runs ahead of pace, kept apart in the ledger from a share under a floor."""


@dataclass
class _ScanProgress:
    """What a scan in its own thread reached and found, so the caller can stop waiting at the time limit and name the
    folder that held it."""

    folder: str = ""
    paths: list[str] | None = None
    error: GeminiRefusal | OSError | ValueError | None = None


@dataclass
class _FolderFindings:
    """One folder's scan: what to refuse where it lies, the links to refuse as written, and the folder links left
    open, whose targets are scanned next."""

    folder: Path
    secrets: list[str]
    links: list[str]
    ways: list[str]


class _UnreadableFileError(Exception):
    """A file the secret scan could not read, which the review then refuses instead of reading it as clean."""


def build_command(prompt: str, folders: Iterable[Path], settings: str, model: str = MODEL) -> list[str]:
    """The prompt is one argument, and the prompt flag takes it as its value, so its text is never an option."""
    command = [
        PROGRAM,
        "--agent",
        AGENT,
        "--model",
        model,
        "--sandbox",
        "--output-format",
        "stream-json",
        "--print-timeout",
        PRINT_TIMEOUT,
        "--settings",
        settings,
    ]

    for folder in folders:
        command.extend(["--add-dir", str(folder)])
    command.extend(["--print", prompt])
    return command


def build_settings(denied_paths: Iterable[str], review_folders: Iterable[Path]) -> str:
    """Default mode (`agentMode` empty), so an action that would ask is refused in a run nobody watches; the review's
    folders, but those refused by design, are the ones a rule must never hide, as the reviewer would read nothing
    there."""
    stores = _list_stores()
    readable = [folder for folder in review_folders if not _is_denied_folder(folder, stores)]
    folders = [form for folder in readable for form in _path_forms(str(folder))]
    targets = sorted({_find_rule_target(path, folders) for path in denied_paths})
    deny = [*ALWAYS_DENIED, *(f"{READ_TOOL}({target})" for target in targets)]
    settings = {"agentMode": "", "permissions": {"deny": deny, "allow": [f"{READ_TOOL}(*)"]}}

    return json.dumps(settings, ensure_ascii=False)


def list_named_paths(text: str) -> list[str]:
    """Each absolute local path the text names, as written but for a `file://` start and closing marks: whole when
    wrapped or plain, and cut off mid-name, each where it appears."""
    return [path for path, _ in _find_named_paths(text)]


def list_brief_paths(brief_text: str) -> list[str]:
    """Each existing path the brief names whole, without a line reference that is not part of its name: the paths the
    review reads, whose way stays open. A wide folder named alone (the home, a temporary, a personal, or the Claude
    folder) opens nothing, as briefs name one in passing, and a path cut off mid-name or missing opens nothing, since
    what it meant is unknown (2026-12-21: such pieces opened a neighbour, every project's transcripts, and the whole
    Desktop)."""
    whole, _ = _read_brief_paths(brief_text)

    return [path for path in whole if os.path.lexists(path) and not _is_wide_folder(path)]


def list_brief_folders(brief_text: str) -> list[Path]:
    """The folders the brief sends the reviewer to read, which a rule must never hide: each named folder, and each
    named file's folder that can hold the user's own files, but a wide folder, which would take too long to scan; a
    file at the top of a wide folder, or in a folder of the system's, is checked alone."""
    folders = [_find_scanned_folder(path) for path in list_brief_paths(brief_text)]

    return _list_narrow_folders([folder for folder in folders if folder is not None])


def list_cut_path_folders(brief_text: str) -> list[Path]:
    """The folder of each path the brief names cut off mid-name or missing, when that folder exists, such as a path with
    a space outside angle brackets or quotes: scanned for secrets as the folders of every named path once were, but
    neither opened nor kept from rules, since what the brief meant is unknown."""
    whole, cut = _read_brief_paths(brief_text)
    unsure = [*cut, *(path for path in whole if not os.path.lexists(path))]
    folders = [_find_scanned_folder(path) for path in unsure]

    return _list_narrow_folders([folder for folder in folders if folder is not None and os.path.isdir(folder)])


def _find_folder(path: str) -> str:
    return path if os.path.isdir(path) else os.path.dirname(path)


def _find_scanned_folder(path: str) -> str | None:
    """A named folder, or a named file's folder, when it can hold the user's own files; a file elsewhere is checked
    alone, and a folder elsewhere, such as a system folder a brief names in passing, is not scanned (review of the
    plan, 2026-12-23: a cut path under the device folder still named the whole folder)."""
    folder = _find_folder(path)

    if _is_user_folder(folder):
        return folder
    else:
        return None


def _is_user_folder(folder: str) -> bool:
    """Whether a folder can hold the user's own files: one the user owns, or may write in unless it is a shared drop
    folder whose sticky bit keeps each user's files their own. The others hold what the system or other users put
    there, so a file named in one is checked alone rather than with every entry beside it (2026-12-22: a brief naming
    the null device had the whole device folder scanned, holding a review slot for over an hour, and over 670 past
    briefs such scans refused only files every Mac ships, 2026-12-23)."""
    try:
        status = os.stat(folder)
    except OSError:
        return False
    else:
        is_shared = bool(status.st_mode & stat.S_ISVTX)

        return sys.platform == WINDOWS or status.st_uid == os.getuid() or (os.access(folder, os.W_OK) and not is_shared)


def _list_narrow_folders(folders: list[str]) -> list[Path]:
    """Each folder once, but a wide one, whose scan would take too long and whose entries are judged one by one."""
    return [Path(folder) for folder in dict.fromkeys(folders) if not _is_wide_folder(folder)]


def _find_named_paths(text: str) -> Iterator[tuple[str, bool]]:
    """A path's closing marks end the sentence around it rather than its name."""
    for match in BRIEF_PATH.finditer(text):
        after = text[match.end() : match.end() + 2]
        is_cut = match.group(PLAIN_GROUP) is not None and _is_cut_end(after)
        path = next(group for group in match.groups() if group is not None)

        yield path.rstrip(PATH_TRAILING_MARKS), is_cut


def _is_cut_end(after: str) -> bool:
    """A placeholder or an unpaired parenthesis right after a plain path shows its name went on, while a closing
    parenthesis followed by a space or the end closes the text around it."""
    if after.startswith(RULE_CLOSE):
        return bool(re.match(PATH_CHARACTERS, after[1:]))
    else:
        return bool(after) and after[0] in CUT_MARKS


def _read_brief_paths(brief_text: str) -> tuple[list[str], list[str]]:
    named = list(_find_named_paths(brief_text))
    whole = [_clean_brief_path(path) for path, is_cut in named if not is_cut]
    cut = [os.path.abspath(path) for path, is_cut in named if is_cut]

    return list(dict.fromkeys(whole)), list(dict.fromkeys(cut))


def _is_wide_folder(path: str) -> bool:
    return bool(_path_forms(path) & _list_folder_forms((*UNSCANNED_FOLDERS, *PERSONAL_FOLDERS, CLAUDE_HOME)))


def _list_folder_forms(folders: Iterable[str]) -> set[str]:
    return {form for folder in folders for form in _path_forms(os.path.expanduser(folder))}


def _find_claude_home() -> str:
    return os.path.abspath(os.path.expanduser(CLAUDE_HOME))


def _clean_brief_path(path: str) -> str:
    trimmed = path.rstrip(PATH_TRAILING_MARKS)

    return os.path.abspath(trimmed if os.path.lexists(trimmed) else LINE_REFERENCE.sub("", trimmed))


def list_denied_paths(folders: Iterable[Path], used_paths: Iterable[str] | None = None) -> list[str]:
    """Every credential store, the Antigravity and Codex folders, the personal folders the review does not use, the
    Claude folder's private entries, each Git folder, and each secret-looking file inside the folders the review gets
    and the Claude configuration it can read, as written and as resolved. The existing used paths (the given folders
    when none are given) are what the review reads: the way to each stays open, and a used path outside the scanned
    folders, such as a file at the top of a personal folder or a device, is checked alone. A scan passes over what is
    refused whole. A link into what is refused, to nothing yet, or to a folder no used path passes through is refused
    as written, with the folder or path it leads to when the review reads nothing there, and an open folder link's
    target is scanned by its resolved path, since Antigravity refuses a read whose written or resolved path a rule
    matches (review of #200's code and a run of Antigravity, 2026-12-23). The scan runs in a thread given
    `SCAN_TIMEOUT_SECONDS`, since a file that never answered held a review slot for over an hour (2026-12-22), and its
    thread ends with the runner."""
    progress = _ScanProgress()
    used = None if used_paths is None else list(used_paths)
    scan = threading.Thread(target=_run_scan, args=(progress, list(folders), used), daemon=True)

    scan.start()
    scan.join(SCAN_TIMEOUT_SECONDS)
    if scan.is_alive():
        raise GeminiRefusal(
            f"checking {progress.folder or 'the review folders'} for secrets took longer than "
            f"{SCAN_TIMEOUT_SECONDS // 60} minutes; name narrower folders or files in the brief, or {FALLBACK_STEP}"
        )
    elif progress.error is not None:
        raise progress.error
    elif progress.paths is None:
        raise GeminiRefusal(f"the secret scan stopped without a list of refused paths; {FALLBACK_STEP}")
    else:
        return progress.paths


def _run_scan(progress: _ScanProgress, folders: list[Path], used_paths: list[str] | None) -> None:
    """The failures the runner reports are handed to the caller; any other ends the thread without a list, which the
    caller refuses rather than start the review with no refusals."""
    try:
        progress.paths = _list_denied_paths(folders, used_paths, progress)
    except (GeminiRefusal, OSError, ValueError) as error:
        progress.error = error


def _list_denied_paths(folders: list[Path], used_paths: list[str] | None, progress: _ScanProgress) -> list[str]:
    progress.folder = "the credential stores, the personal folders, and the Claude folder"
    stores = _list_stores()
    claude_home = Path(_find_claude_home())
    given = [Path(os.path.abspath(folder)) for folder in folders if not _is_denied_folder(folder, stores)]
    claude = [claude_home] if claude_home.is_dir() and not _is_denied_folder(claude_home, stores) else []
    scanned = list(dict.fromkeys([*given, *claude]))
    named = [str(folder) for folder in given] if used_paths is None else used_paths
    readable = [path for path in named if os.path.lexists(path) and not _is_denied_folder(Path(path), stores)]
    used = _list_way_ends(readable)
    refused = [*stores, *_list_unused_personal_folders(used), *_list_unused_claude_entries(used)]
    skipped = _list_skipped_paths(refused)
    through = [*readable, *map(str, _list_linked_claude_entries(claude))]
    findings = _scan_folders(scanned, skipped, through, progress)

    progress.folder = "the files the brief names"
    reached = [str(finding.folder) for finding in findings]
    alone = [path for path in readable if not os.path.isdir(path) and not _is_reached(path, reached)]
    found = {path for finding in findings for path in finding.secrets}
    links = [*(path for finding in findings for path in finding.links), *filter(_is_dangling_link, alone)]
    kept = [*reached, *through]
    targets = _list_unread_link_targets(links, kept)
    paths = {*refused, *found, *targets, *(path for path in alone if _is_secret_file(path))}
    link_forms = {form for path in links for form in _link_forms(path)}

    return sorted({form for path in paths for form in _refusal_forms(path)} | link_forms)


def _scan_folders(
    folders: list[Path],
    skipped: list[str],
    named: list[str],
    progress: _ScanProgress,
) -> list[_FolderFindings]:
    """The given folders, then each folder an open link in them leads to, by its resolved path: Antigravity refuses a
    read whose resolved path a rule matches (2026-12-23), so a secret refused where it lies stays refused under every
    name that reaches it (review of the code, 2026-12-23: a link reached under another name kept its secrets open)."""
    queue = list(dict.fromkeys(folders))
    findings: list[_FolderFindings] = []

    for folder in queue:
        finding = _scan_folder(folder, skipped, named, progress)
        reached = [str(queued) for queued in queue]

        findings.append(finding)
        queue.extend(Path(target) for target in _list_read_link_targets(finding.ways, skipped, reached))
    return findings


def _scan_folder(folder: Path, skipped: list[str], named: list[str], progress: _ScanProgress) -> _FolderFindings:
    """The Git folders and secret files in a folder, and apart from them the links in it refused as written and the
    folder links left open."""
    progress.folder = str(folder)
    secrets, links, ways = _find_secret_files(folder, skipped, named)

    return _FolderFindings(folder, [*_find_git_folders(folder), *secrets], links, ways)


def _list_read_link_targets(ways: list[str], skipped: list[str], reached: list[str]) -> list[str]:
    """Where each open folder link leads, when no scan reaches it yet, it holds no scanned folder, and it can hold the
    user's own files; a target elsewhere is read as the system or other users left it, as a folder the brief names
    there is, and a target above a scanned folder would scan the folders beside the review (review of the change,
    2026-12-23)."""
    targets = dict.fromkeys(os.path.realpath(path) for path in ways)
    real_reached = [os.path.realpath(folder) for folder in reached]

    return [
        target
        for target in targets
        if not _is_reached(target, reached)
        and not any(_is_within(folder, target) for folder in real_reached)
        and not _is_skipped(target, skipped)
        and not _is_wide_folder(target)
        and _is_user_folder(target)
    ]


def _list_unread_link_targets(links: list[str], kept: list[str]) -> list[str]:
    """The folder each refused link leads to, refused whole too when it holds nothing the review reads and lies inside
    nothing it reads, so a chain of links the scan never followed cannot reach it either (review of the plan,
    2026-12-23); a target whose parentheses do not pair is refused through the nearest folder whose names pair, as
    the rules are, and only when that folder too holds nothing the review reads. Where a link to nothing yet leads is
    refused too, inside a folder the review reads or not, so a file made there during the review is refused under every
    name (review of the change, 2026-12-23); it holds nothing to hide yet."""
    real_kept = [os.path.realpath(path) for path in kept]
    targets = dict.fromkeys(_find_paired_folder(os.path.realpath(path)) for path in links if _is_folder_link(path))
    later = dict.fromkeys(os.path.realpath(path) for path in links if _is_dangling_link(path))
    unread = [target for target in targets if not any(_is_within(target, path) for path in real_kept)]
    gone = [target for target in later if _has_paired_parentheses(target)]

    return [target for target in [*unread, *gone] if not any(_is_within(path, target) for path in real_kept)]


def _find_paired_folder(path: str) -> str:
    return path if _has_paired_parentheses(path) else _find_paired_folder(os.path.dirname(path))


def _is_dangling_link(path: str) -> bool:
    return os.path.islink(path) and not os.path.exists(path)


def _list_linked_claude_entries(claude: list[Path]) -> list[Path]:
    """The installed configuration entries of the Claude folder that are links, left open, their folders scanned where
    they lead, and where they lead kept from a refusal whole, since every review may read them."""
    return [
        folder / name
        for folder in claude
        for name in sorted(REVIEWABLE_CLAUDE_ENTRIES)
        if os.path.islink(folder / name) and os.path.exists(folder / name)
    ]


def _is_reached(path: str, folders: list[str]) -> bool:
    """Whether a folder walk reaches a path by its resolved path, as the walks follow no link: inside a scanned folder,
    under no folder they pass over, and below folders they can list (reviews of 2026-12-23: a named file behind a link,
    in a skipped folder, or below a folder that cannot be listed went unchecked)."""
    real = os.path.realpath(path)

    return any(_is_walked_to(real, os.path.realpath(folder)) for folder in folders)


def _is_walked_to(path: str, folder: str) -> bool:
    return (
        _is_within(path, folder)
        and not SKIPPED_FOLDERS.intersection(Path(os.path.relpath(path, folder)).parts)
        and all(os.access(parent, os.R_OK) for parent in Path(path).parents if _is_within(str(parent), folder))
    )


def _is_refused_link(path: str, skipped: list[str], named: list[str]) -> bool:
    """Whether a link is refused by its own name: one to a folder no named path passes through, whose files no scan
    checked, a dangling one, whose target may appear during the review, or one into what the rules refuse whole. A run
    of Antigravity refused reads through a link when its written or its resolved path matched a rule (2026-12-23), so
    only the first two leave anything open; the last stays refused by name too, as one version was tested."""
    return os.path.islink(path) and (
        _is_dangling_link(path)
        or _is_refused_target(os.path.realpath(path), skipped)
        or (os.path.isdir(path) and not _is_named_through(path, named))
    )


def _is_refused_target(path: str, skipped: list[str]) -> bool:
    return _is_skipped(path, skipped) or GIT_FOLDER in Path(path).parts


def _is_named_through(link: str, named: list[str]) -> bool:
    """Whether a named path passes through a link to the same folder, under any name of either: a link reached through
    a linked folder is written differently in the brief and in the scan (review of the code, 2026-12-23)."""
    target = os.path.realpath(link)

    return any(
        os.path.islink(way) and os.path.realpath(way) == target
        for path in named
        for way in map(str, [Path(os.path.abspath(path)), *Path(os.path.abspath(path)).parents])
    )


def _is_folder_link(path: str) -> bool:
    return os.path.islink(path) and os.path.isdir(path)


def _link_forms(path: str) -> set[str]:
    """A link as written and through its resolved folder, as a scan from a linked folder finds it, but never where it
    leads, which may be the review's own folder."""
    return {os.path.abspath(path), os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))}


def check_argument_size(text: str, label: str) -> None:
    if len(text.encode(ENCODING)) > MAXIMUM_ARGUMENT_BYTES:
        raise GeminiRefusal(
            f"the {label} is larger than {MAXIMUM_ARGUMENT_BYTES // 1024} KiB, which one command argument cannot carry; "
            "shorten the brief or point to narrower folders"
        )


def find_start_floors(running: int) -> tuple[int, int]:
    """The five-hour and weekly shares a start needs while `running` reviews already run here: each running review takes
    its own share out of what remains, and a review cut off by the limit wastes what it already spent (2026-12-11:
    twelve reviews averaged about 2.5% of the week)."""
    return (
        MINIMUM_FIVE_HOUR_PERCENT * (running + 1),
        MINIMUM_WEEKLY_PERCENT + WEEKLY_PERCENT_PER_RUNNING_REVIEW * running,
    )


def check_limits(limits: Limits | None, running: int = 0) -> None:
    five_hour_floor, weekly_floor = find_start_floors(running)

    if limits is None:
        raise GeminiRefusal(
            f"Gemini's remaining share could not be read (not signed in, or agy is missing); {FALLBACK_STEP}",
        )
    elif limits.five_hour_percent < five_hour_floor:
        raise GeminiRefusal(
            f"Gemini's five-hour share is at {limits.five_hour_percent}% until {limits.five_hour_reset}, under the "
            f"{five_hour_floor}% a start needs (reviews already running here: {running}); {FALLBACK_STEP}"
        )
    elif limits.weekly_percent < weekly_floor:
        raise GeminiRefusal(
            f"Gemini's weekly share is at {limits.weekly_percent}% until {limits.weekly_reset}, under the "
            f"{weekly_floor}% a start needs (reviews already running here: {running}); {FALLBACK_STEP}"
        )


def find_pace(limits: Limits | None, now: datetime) -> Pace | None:
    """None when the share or its reset time is unknown, so only the floors judge the start; a week whose reset has
    passed counts as gone."""
    reset = _read_reset_time(limits.weekly_reset) if limits is not None else None

    if limits is not None and reset is not None:
        gone = (now - (reset - WEEK)) / WEEK

        return Pace(100 - limits.weekly_percent, round(min(max(gone, 0.0), 1.0) * 100), limits.weekly_reset)
    else:
        return None


def build_filled_line_pattern(label: str) -> re.Pattern[str]:
    return re.compile(FILLED_LINE_PATTERN.format(label=re.escape(label)), re.MULTILINE)


def check_carbon_pace(pace: Pace | None, model: str, brief_text: str) -> None:
    """Carbon costs about six Neon reviews, so while the week runs ahead of pace a Carbon start is refused unless the
    user asked for it, and the review goes to the fallback reviewer rather than a weaker model (2026-12-23: the week of
    2026-12-21 ran out in two days, 44 of 85 reviews on Carbon)."""
    if model == CARBON_MODEL and pace is not None and pace.is_ahead() and not CARBON_PAST_PACE_LINE.search(brief_text):
        raise PaceRefusal(
            f"{pace.describe()}, more than {PACE_MARGIN_PERCENT} points ahead of pace, so Carbon is refused until the "
            f"week is back on pace or resets at {pace.reset}; review this piece now with a same-family reviewer, not "
            "on Neon, as outside-review section 2 sets, or, only when the user asked for Carbon, add a line 'Carbon "
            "past pace: ' with their words"
        )


def warn_pace(pace: Pace | None, model: str) -> None:
    """A Neon start ahead of pace runs with a warning that names what to do, and a pace that cannot be judged is said,
    never silent (review of the plan, 2026-12-23)."""
    if pace is None:
        print(
            "Warning: the week's pace could not be judged, as Gemini's weekly reset time could not be read",
            file=sys.stderr,
        )
    elif model != CARBON_MODEL and pace.is_ahead():
        print(
            f"Warning: {pace.describe()}, more than {PACE_MARGIN_PERCENT} points ahead of pace (the week resets at "
            f"{pace.reset}); check fixes that keep the approach yourself, review a small plan together with its "
            "result, and tell your project's master, if it has one",
            file=sys.stderr,
        )


def record_review(home: Path, entry: LedgerEntry) -> None:
    """The ledger is a record beside the review, so a failed write warns and never changes the review's outcome; one
    short line appended in one write keeps concurrent reviews' lines whole."""
    try:
        path = home / LEDGER_FILE

        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding=ENCODING) as ledger:
            ledger.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
    except (OSError, ValueError) as error:
        print(f"Warning: the review ledger could not be written ({error})", file=sys.stderr)


def _read_reset_time(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text.strip().replace(UTC_MARK, UTC_OFFSET))
    except ValueError:
        return None
    else:
        return moment if moment.tzinfo is not None else None


@dataclass
class ReviewSlot:
    """One of this computer's review slots, held by its open file's lock until the run closes it; the system drops the
    lock when the run ends in any way, so a run that crashes or is killed frees its slot."""

    handle: TextIO
    others: tuple[str, ...]

    def list_inherited_descriptors(self) -> tuple[int, ...]:
        """agy gets the slot's open file too, so the lock lasts as long as the run, also when this script is killed
        without the chance to stop it; Windows can pass no such file and has no lock."""
        if sys.platform == WINDOWS:
            return ()
        else:
            return (self.handle.fileno(),)

    def close(self) -> None:
        """Clear the holder before the lock goes, so a later look never names a finished review."""
        try:
            self.handle.seek(0)
            self.handle.truncate()
            self.handle.flush()
        finally:
            self.handle.close()


def take_review_slot(home: Path, topic: str) -> ReviewSlot:
    """Reviews that start together, as many tabs do at their checkpoints, spend the share at once, so at most
    SLOT_COUNT run on one computer; the slot is taken before the slow checks, so two starts cannot both pass them.
    Taking and looking happen under one short table lock, since a look tries each free slot's lock for a moment and
    would otherwise turn a start away."""
    folder = home / SLOT_FOLDER

    with _lock_slot_table(folder):
        return _take_free_slot(folder, topic)


def list_running_reviews(home: Path) -> list[str]:
    """The reviews holding this computer's slots, each as its topic and start time."""
    folder = home / SLOT_FOLDER
    holders: list[str] = []

    if folder.is_dir():
        with _lock_slot_table(folder):
            for index in range(SLOT_COUNT):
                path = folder / SLOT_NAME.format(index=index)

                if path.is_file():
                    with open(path, encoding=ENCODING) as handle:
                        _note_holder(handle, holders)
    return holders


@contextlib.contextmanager
def _lock_slot_table(folder: Path) -> Iterator[None]:
    """Held only while slots are taken or looked at, never for a run, so a waiting start blocks for a moment at most."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / SLOT_TABLE_NAME, "a+", encoding=ENCODING) as table:
        if sys.platform != WINDOWS:
            fcntl.flock(table.fileno(), fcntl.LOCK_EX)
        yield


def _take_free_slot(folder: Path, topic: str) -> ReviewSlot:
    taken: TextIO | None = None
    others: list[str] = []

    try:
        for index in range(SLOT_COUNT):
            handle = _open_slot(folder, index)

            if taken is None and _lock_slot(handle):
                taken = handle
                _write_holder(handle, topic)
            else:
                with handle:
                    _note_holder(handle, others)
    except BaseException:
        if taken is not None:
            taken.close()
        raise
    if taken is None:
        raise GeminiRefusal(
            f"{SLOT_COUNT} Gemini reviews already run on this computer ({'; '.join(others)}); wait until one finishes, "
            "as 'python3 ~/.claude/skills/outside-review/gemini-limits.py --running-only' shows, then start this one "
            "again instead of using another reviewer"
        )
    else:
        return ReviewSlot(taken, tuple(others))


def _open_slot(folder: Path, index: int) -> TextIO:
    """The slot file is only ever appended to or rewritten whole by its holder, so opening it never clears it."""
    return open(folder / SLOT_NAME.format(index=index), "a+", encoding=ENCODING)


def _lock_slot(handle: TextIO) -> bool:
    """Windows has no such lock, so every run there gets a slot and nothing limits how many run at once."""
    if sys.platform == WINDOWS:
        return True
    else:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        else:
            return True


def _note_holder(handle: TextIO, holders: list[str]) -> None:
    """Add the slot's holder when another run has it locked; a free slot's lock lasts only until the caller closes the
    file, and the table lock keeps that moment from turning a start away."""
    if not _lock_slot(handle):
        handle.seek(0)
        holders.append(handle.read().strip() or "a review whose start is not recorded yet")


def _write_holder(handle: TextIO, topic: str) -> None:
    handle.seek(0)
    handle.truncate()
    handle.write(f"{topic} since {time.strftime(SLOT_TIME_FORMAT)}")
    handle.flush()


def check_reviewer_agent(home: Path) -> None:
    """The agent's tool list is what keeps web search, subagents, scheduling, and messages out of the run, so a missing,
    linked, or widened agent file stops the review."""
    agent = home / AGENT_FILE

    if agent.is_symlink() or not agent.is_file():
        raise GeminiRefusal(
            f"the read-only reviewer agent {agent} is not installed; run {INSTALL_STEP}, or else {FALLBACK_STEP}",
        )
    elif not _is_read_only_agent(agent.read_text(encoding=ENCODING)):
        raise GeminiRefusal(f"{agent} allows more than reading files; run {INSTALL_STEP}, or else {FALLBACK_STEP}")


def read_limits() -> Limits | None:
    """`agy usage` prints one tab-separated row per limit; None when it fails or lacks a Gemini row."""
    try:
        finished = subprocess.run(
            [PROGRAM, "usage"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding=ENCODING,
            errors="replace",
            timeout=USAGE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_limits(finished.stdout) if finished.returncode == 0 else None


def parse_limits(text: str) -> Limits | None:
    rows: dict[str, tuple[int, str]] = {}

    for cells in (line.split("\t") for line in text.splitlines()):
        group, limit, percent, reset = cells if len(cells) == USAGE_COLUMNS else ("", "", "", "")
        number = percent.strip().removesuffix(PERCENT_MARK)

        if group == GEMINI_GROUP and number.isascii() and number.isdigit():
            rows[limit] = (int(number), reset.strip())
    if FIVE_HOUR_LIMIT in rows and WEEKLY_LIMIT in rows:
        return Limits(*rows[FIVE_HOUR_LIMIT], *rows[WEEKLY_LIMIT])
    else:
        return None


def read_outcome(stream: Iterable[str], returncode: int, timed_out: bool = False) -> ReviewOutcome:
    """The answer is the final result event's response; reads that failed are tool steps that ended in an error."""
    result: dict[str, object] = {}
    failed_reads: list[str] = []
    steps: list[dict[str, object]] = []

    for event in _read_events(stream):
        result_part = event.get(RESULT_EVENT)
        step_part = event.get(STEP_EVENT)

        if isinstance(result_part, dict):
            result = result_part
        elif isinstance(step_part, dict):
            failed_reads.extend(_find_failed_read(step_part))
            steps.append(step_part)
    return ReviewOutcome(
        _read_text_field(result, "status"),
        _read_text_field(result, "response"),
        tuple(_describe_denied(result.get("denied_actions"))),
        tuple(failed_reads),
        returncode,
        timed_out,
        _sum_usage(result, steps),
    )


def _sum_usage(result: dict[str, object], steps: list[dict[str, object]]) -> TokenUsage:
    """The result event's totals when it has them, else the finished steps' own counts, which matched them in 250 of
    251 logs of the week of 2026-12-21 (a failed or cut run has no result); a count that is missing or not a whole
    number counts as none."""
    finished = [step for step in steps if step.get(STATE_KEY) == DONE_STATE]
    total = result.get(USAGE_KEY)
    step_usages = [usage for step in finished if isinstance(usage := step.get(USAGE_KEY), dict)]
    usages = [total] if isinstance(total, dict) else step_usages
    totals = {field: sum(_read_count(usage, field) for usage in usages) for field in USAGE_FIELDS}
    reads = sum(1 for step in finished if step.get(TOOL_NAME_KEY) == READ_TOOL)

    return TokenUsage(**totals, reads=reads)


def _read_count(usage: dict[str, object], field: str) -> int:
    value = usage.get(field)

    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _read_text_field(result: dict[str, object], key: str) -> str:
    """A field that is missing or not text, such as a JSON null, reads as empty, so it can never pass as an answer."""
    value = result.get(key)

    return value if isinstance(value, str) else ""


def _read_events(stream: Iterable[str]) -> Iterator[dict[str, object]]:
    for line in stream:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def _find_failed_read(step: dict[str, object]) -> list[str]:
    info = step.get("tool_info")

    if step.get(STATE_KEY) == ERROR_STATE and step.get(TOOL_NAME_KEY) == READ_TOOL and isinstance(info, dict):
        parameters = info.get("parameters")
        path = parameters.get("Path") if isinstance(parameters, dict) else None

        return [path] if isinstance(path, str) and path else []
    else:
        return []


def _describe_denied(actions: object) -> list[str]:
    if isinstance(actions, list):
        return [str(action.get("action", action)) if isinstance(action, dict) else str(action) for action in actions]
    else:
        return []


def _is_read_only_agent(text: str) -> bool:
    parts = text.split(FRONT_MATTER_MARK)
    header = parts[1].splitlines() if text.startswith(FRONT_MATTER_MARK) and len(parts) >= 3 else []
    tools_start = header.index(AGENT_TOOLS_LINE) + 1 if AGENT_TOOLS_LINE in header else len(header)
    tools = []

    for line in header[tools_start:]:
        if not line.strip().startswith(AGENT_LIST_ITEM):
            break
        tools.append(line.strip().removeprefix(AGENT_LIST_ITEM))
    return tools == [READ_TOOL] and all(line in header for line in AGENT_REQUIRED_LINES)


def _expand_store(store: str) -> list[str]:
    """Antigravity rules take a plain file or folder, so a store pattern becomes the folder before a `**` or before
    wildcards in its last name (`~/.ssh/id_*` refuses all of `~/.ssh`), and the folders or files that exist now when
    its wildcards are earlier (`/mnt/*/Users/*/.ssh` on a Windows computer's Linux)."""
    path = os.path.expanduser(store).removesuffix(FOLDER_WILDCARD)

    if RECURSIVE_WILDCARD in path:
        prefix = path.split(RECURSIVE_WILDCARD, 1)[0]
        path = prefix.rstrip(os.sep) if prefix.endswith(os.sep) else os.path.dirname(prefix)
    if _has_wildcard(os.path.basename(path)):
        path = os.path.dirname(path)
    if _has_wildcard(path):
        return sorted(glob.glob(path))
    else:
        return [path]


def _has_wildcard(path: str) -> bool:
    return any(mark in path for mark in WILDCARDS)


def _find_rule_target(path: str, review_folders: list[str]) -> str:
    """Antigravity 1.6.1 takes a rule's target from its first opening parenthesis to the closing one that ends the rule
    and compares it as a plain path, with no pattern (read from the program on 2026-12-21), so every parenthesis in a
    target stays in it; as no run has shown it, a name whose parentheses do not pair is still refused through the
    nearest folder above it whose names pair."""
    target = _find_paired_folder(path)

    _check_rule_target(path, target, review_folders)
    return target


def _has_paired_parentheses(path: str) -> bool:
    """Each name pairs on its own, so an opening in a folder's name and a closing in a file's name inside it never
    count as one pair."""
    return all(_has_paired_name(name) for name in path.split(os.sep))


def _has_paired_name(text: str) -> bool:
    depths = list(itertools.accumulate((int(mark == RULE_OPEN) - int(mark == RULE_CLOSE) for mark in text), initial=0))

    return min(depths) >= 0 and depths[-1] == 0


def _check_rule_target(path: str, target: str, review_folders: list[str]) -> None:
    """A rule that holds the review's own folders, or that refuses a folder inside them in place of one path, would hide
    files the reviewer must read, as a Desktop file whose name had a parenthesis once did to every project on the
    Desktop (2026-12-21)."""
    covered = [folder for folder in review_folders if _is_within(folder, target)]
    hidden = [folder for folder in review_folders if target != path and _is_within(target, folder)]

    if covered or hidden:
        reason = (
            f"{path} has a parenthesis without its pair, so {target} would be refused in its place"
            if target != path
            else f"{path} would be refused"
        )
        guidance = f"put the review's files elsewhere or {FALLBACK_STEP}, and leave that entry as it is, as it may be the user's own file"

        raise GeminiRefusal(f"{reason}, hiding files of the review's folder {(covered or hidden)[0]}; {guidance}")


def _path_forms(path: str) -> set[str]:
    """Both the written and the resolved form, since a macOS /tmp or /var path reaches the tool through /private."""
    return {os.path.abspath(path), os.path.realpath(path)}


def _list_way_ends(paths: list[str]) -> list[str]:
    """Where the way to each path the review uses ends: a folder is itself, and a file is its folder, but at the top of
    a personal or the Claude folder, where unrelated entries sit side by side, a file is itself (2026-12-21: a brief
    naming a file at the top of Documents left all of Documents readable)."""
    tops = _list_folder_forms((*PERSONAL_FOLDERS, CLAUDE_HOME))
    ends: list[str] = []

    for absolute_path in map(os.path.abspath, paths):
        folder = _find_folder(absolute_path)

        ends.append(absolute_path if _path_forms(folder) & tops and folder != absolute_path else folder)
    return ends


def _list_unused_personal_folders(used: list[str]) -> list[str]:
    """Each personal folder that holds none of the review's paths, and in one that does, each entry that is not on the
    way to any of them, so a review of notes kept in Documents cannot read a resume kept beside them; a linked entry
    leading to a used path named in its resolved form is on the way too, as refusing it would refuse that path."""
    denied: list[str] = []

    for personal in (os.path.abspath(os.path.expanduser(folder)) for folder in PERSONAL_FOLDERS):
        if os.path.isdir(personal):
            denied.extend(_list_unused_entries(personal, used))
    return denied


def _list_unused_entries(personal: str, used: list[str]) -> list[str]:
    inside = [path for path in used if _is_on_the_way(personal, path)]

    if not inside:
        return [personal]
    elif any(_is_within(personal, os.path.abspath(path)) for path in inside):
        return []
    else:
        entries = [os.path.join(personal, name) for name in sorted(os.listdir(personal))]

        return [entry for entry in entries if _is_link_back(entry) or not _is_on_any_way(entry, used)]


def _list_unused_claude_entries(used: list[str]) -> list[str]:
    """Everything in the Claude folder but the installed configuration and the way to the review's paths: the folder
    keeps every session's transcripts, file backups, and prompt history, and a brief naming its CLAUDE.md had the scan
    walk all of it, refusing 1,113 paths in 116,608 bytes, more than one argument carries (2026-12-21)."""
    home = _find_claude_home()

    if os.path.isdir(home):
        return _list_entries_off_the_way(home, used, REVIEWABLE_CLAUDE_ENTRIES, frozenset())
    else:
        return []


def _list_entries_off_the_way(folder: str, used: list[str], kept: frozenset[str], seen: frozenset[str]) -> list[str]:
    """Each entry neither kept nor on the way to a used path, and the same inside each entry on the way that is not a
    used path itself, so nothing beside the way stays readable, at any depth; a link back to a folder already passed is
    refused whole, which stops the start if it holds the review's folders."""
    refused: list[str] = []
    passed = seen | {os.path.realpath(folder)}

    for entry in (os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name not in kept):
        inside = [path for path in used if _is_on_the_way(entry, path)]

        if not inside or os.path.realpath(entry) in passed or _is_link_back(entry):
            refused.append(entry)
        elif not any(_is_on_the_way(path, entry) for path in inside):
            refused.extend(_list_entries_off_the_way(entry, used, frozenset(), passed))
    return refused


def _is_on_any_way(entry: str, used: list[str]) -> bool:
    return any(_is_on_the_way(entry, path) for path in used)


def _is_on_the_way(entry: str, path: str) -> bool:
    """Whether `path` is `entry` or inside it, as written or as resolved, so a linked folder on the way stays open."""
    return _is_within(os.path.abspath(path), os.path.abspath(entry)) or _is_within(
        os.path.realpath(path), os.path.realpath(entry)
    )


def _is_link_back(entry: str) -> bool:
    """Whether the entry is a link to the folder it sits in or one above it, so that, as resolved, it would hold every
    entry beside it (2026-12-21: a Desktop link to the user folder, named in a brief, opened the whole Desktop)."""
    return os.path.islink(entry) and _is_within(os.path.realpath(os.path.dirname(entry)), os.path.realpath(entry))


def _refusal_forms(path: str) -> set[str]:
    """A link that leads back above itself is refused as written alone, as its resolved form would refuse the folders
    the review reads and the entries beside it are refused on their own."""
    return {os.path.abspath(path)} if _is_link_back(path) else _path_forms(path)


def _list_skipped_paths(refused: list[str]) -> list[str]:
    """What a scan passes over: paths refused whole, whose files need no rule of their own, in both of their forms."""
    return sorted({form for path in refused for form in _refusal_forms(path)})


def _is_skipped(path: str, skipped: list[str]) -> bool:
    return any(_is_within(path, folder) for folder in skipped)


def _is_passed_over(path: str, skipped: list[str]) -> bool:
    """A path refused whole needs no check of its own, unless it is a link that leads out of what is refused, since the
    file it leads to was refused through it when every file was scanned."""
    return _is_skipped(path, skipped) and not _is_link_out(path, skipped)


def _is_link_out(path: str, skipped: list[str]) -> bool:
    return os.path.islink(path) and not _is_skipped(os.path.realpath(path), skipped)


def _list_stores() -> list[str]:
    return [path for store in (*list_credential_stores(), *EXTRA_DENIED) for path in _expand_store(store)]


def _is_denied_folder(folder: Path, stores: list[str]) -> bool:
    """A folder the rules refuse whole needs no scan, and scanning one as large as `~/.codex` took over a minute."""
    real = os.path.realpath(folder)

    return GIT_FOLDER in Path(real).parts or any(_is_within(real, os.path.realpath(store)) for store in stores)


def _is_within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _find_git_folders(folder: Path) -> list[str]:
    """A Git folder can hold a remote's token in its settings, and a reviewer reads the change from the files instead."""
    found = [str(folder / GIT_FOLDER)] if os.path.lexists(folder / GIT_FOLDER) else []

    for option in ("--git-dir", "--git-common-dir"):
        found.extend(os.path.join(folder, line) for line in (_read_git_lines(folder, ["rev-parse", option]) or [])[:1])
    return found


def _find_secret_files(folder: Path, skipped: list[str], named: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Inside a repository, untracked and changed files by name and content, tracked files by name; elsewhere every
    file by name and content. A link to a file is judged by its own name and by the file it leads to, the links
    refused as written come apart, unjudged, and a nested repository's Git folder is refused whole, as the scanned
    folder's own is (review of the plan, 2026-12-23: a nested repository's Git folder stayed readable)."""
    full_check, name_check = _list_candidate_files(folder, skipped)

    if len(full_check) + len(name_check) > MAXIMUM_SCANNED_FILES:
        raise GeminiRefusal(
            f"{folder} holds more than {MAXIMUM_SCANNED_FILES} files to check for secrets; give a narrower folder"
        )
    else:
        links = {path for path in (*full_check, *name_check) if _is_refused_link(path, skipped, named)}
        ways = [path for path in (*full_check, *name_check) if path not in links and _is_folder_link(path)]
        git_folders = [path for path in full_check if os.path.basename(path) == GIT_FOLDER and path not in links]
        judged = {*links, *ways}
        files = [path for path in full_check if path not in {*judged, *git_folders}]
        names = [path for path in name_check if path not in judged]
        secrets = [*git_folders, *filter(_is_secret_file, files), *filter(_has_secret_name, names)]

        return secrets, sorted(links), ways


def _is_secret_file(path: str) -> bool:
    return _finds_secret(path, find_file_secret)


def _has_secret_name(path: str) -> bool:
    return _finds_secret(path, judge_file_name)


def _finds_secret(path: str, judge: Callable[[str, ContentReader], SecretFinding | None]) -> bool:
    """Whether the judge finds a secret in either form of a path, a file whose content it needs but cannot read, or
    whose content it needs but that is no plain file, such as a pipe or a socket, counting as one, so the reviewer is
    refused what the scan could not check and a pipe cannot hold the scan (plan-guard-misreads-3, 2026-12-21, after
    an unreadable file stopped a review with a message about its answer file). A form the judge did not need to read
    counts too when it cannot be read or is no plain file, so a pipe named `work.pipe` cannot hold the reviewer
    either (review of the code, 2026-12-21). Settings the judge cannot read still stop the review."""
    forms = _path_forms(path)

    try:
        return any(judge(form, functools.partial(_read_scanned_file, form)) for form in forms) or any(
            map(_is_unreadable_entry, forms)
        )
    except _UnreadableFileError:
        return True


def _is_unreadable_entry(path: str) -> bool:
    """A file the scan cannot read, or a pipe, socket, or device, whose reads may hang or change; a folder, such as a
    submodule in Git's file list, is none (checklist review, 2026-12-21)."""
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        return False
    except OSError:
        return True
    else:
        return not stat.S_ISDIR(mode) and (not stat.S_ISREG(mode) or not os.access(path, os.R_OK))


def _read_scanned_file(path: str) -> bytes | None:
    """A file's bytes as `read_file_bytes` reads them, or None when nothing is there or it is a folder; one that is no
    plain file raises before it is opened, and so does one that cannot be read."""
    try:
        mode = os.stat(path).st_mode

        if stat.S_ISREG(mode):
            return read_file_bytes(path)
        elif stat.S_ISDIR(mode):
            return None
        else:
            raise _UnreadableFileError(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _UnreadableFileError(path) from error


def _list_candidate_files(folder: Path, skipped: list[str]) -> tuple[list[str], list[str]]:
    """Git's lists when all three answer, and otherwise every file walked, so a Git command that fails or outlives its
    limit never leaves a changed file checked by name alone (review of the code, 2026-12-23)."""
    lists = _read_git_lists(folder)

    if lists is None:
        return list(_walk_files(folder, skipped)), []
    else:
        untracked, changed, tracked = lists
        walked = {name for name in tracked if os.path.islink(folder / name) or os.path.isdir(folder / name)}
        full_names = {*changed, *walked}
        full_check = [path for name in [*untracked, *full_names] for path in _expand_entry(folder, name, skipped)]
        name_check = [str(folder / name) for name in tracked if name not in full_names]

        return full_check, [path for path in name_check if not _is_passed_over(path, skipped)]


def _read_git_lists(folder: Path) -> tuple[list[str], list[str], list[str]] | None:
    """The untracked, changed, and tracked names, or None at the first list Git cannot give, so a folder outside Git
    or a Git that hangs costs one command's limit, not three (review of the change, 2026-12-23)."""
    lists: list[list[str]] = []

    for arguments in GIT_LISTS:
        names = _read_git_names(folder, arguments)

        if names is None:
            return None
        else:
            lists.append(names)
    return lists[0], lists[1], lists[2]


def _expand_entry(folder: Path, name: str, skipped: list[str]) -> list[str]:
    """Git lists a nested repository or a linked folder as one entry: a nested repository is walked, and a linked
    folder is judged as a link, but one leading out of a folder refused whole, which is walked where it leads."""
    path = folder / name

    if SKIPPED_FOLDERS.intersection(Path(name).parts) or _is_passed_over(str(path), skipped):
        return []
    elif os.path.islink(path) and not _is_skipped(str(path), skipped):
        return [str(path)]
    elif os.path.isdir(path):
        return list(_walk_files(Path(os.path.realpath(path)) if _is_skipped(str(path), skipped) else path, skipped))
    else:
        return [str(path)]


def _walk_files(folder: Path, skipped: list[str]) -> Iterator[str]:
    """Every file, linked folder, and nested Git folder but those refused whole; a folder refused whole is still looked
    through, for the links that lead out of it, by its entries' types alone, so its other files cost no check (the
    Claude folder, scanned on every start, held 36,071 files on 2026-12-21)."""
    if _is_skipped(str(folder), skipped):
        yield from _find_links_out(str(folder), skipped)
    else:
        for current, folders, files in os.walk(folder):
            children = [(name, os.path.join(current, name)) for name in folders if name not in SKIPPED_FOLDERS]
            refused = [path for _, path in children if _is_skipped(path, skipped) and not os.path.islink(path)]
            paths = [os.path.join(current, name) for name in files]
            linked = [path for _, path in children if os.path.islink(path)]
            nested = [os.path.join(current, GIT_FOLDER)] if GIT_FOLDER in folders else []

            folders[:] = [name for name, path in children if not _is_skipped(path, skipped)]
            yield from (path for path in [*paths, *linked, *nested] if not _is_passed_over(path, skipped))
            for path in refused:
                yield from _find_links_out(path, skipped)


def _find_links_out(folder: str, skipped: list[str]) -> Iterator[str]:
    for entry in _read_entries(folder):
        if entry.is_dir(follow_symlinks=False) and entry.name not in SKIPPED_FOLDERS:
            yield from _find_links_out(entry.path, skipped)
        elif entry.is_symlink() and not os.path.isdir(entry.path) and _is_link_out(entry.path, skipped):
            yield entry.path


def _read_entries(folder: str) -> list[os.DirEntry[str]]:
    """A folder that cannot be listed has nothing to check, as `os.walk` treats it."""
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return []


def _read_git_names(folder: Path, arguments: list[str]) -> list[str] | None:
    """File names Git separates with a null byte, so names with new lines or odd characters stay whole."""
    text = _run_git(folder, [*arguments, GIT_NULL_SEPARATED])

    return None if text is None else [name for name in text.split(NULL_SEPARATOR) if name]


def _read_git_lines(folder: Path, arguments: list[str]) -> list[str] | None:
    text = _run_git(folder, arguments)

    return None if text is None else [line for line in text.splitlines() if line]


def _run_git(folder: Path, arguments: list[str]) -> str | None:
    """Git's answer, or None outside a repository or when Git fails or outlives its limit, so the folder is walked
    instead and no Git process outlives the scan by long (review of the plan, 2026-12-23)."""
    try:
        finished = subprocess.run(
            ["git", "-C", str(folder), *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return None
    else:
        return finished.stdout.decode(ENCODING, errors="surrogateescape") if finished.returncode == 0 else None
