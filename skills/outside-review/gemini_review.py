"""Start an outside review on Gemini through the Antigravity CLI (`agy`), read-only, and read its answer.

The reviewer runs as the `outside-reviewer` agent, whose only tool is `read_file`: Antigravity's permission rules
did not stop its web search, subagent, schedule, and message tools, while an agent's tool list removed them (tests on
2026-12-07, Antigravity CLI 1.5.25), so the run checks that agent before it starts. Deny rules still refuse writes, web,
and MCP, and refuse reading the credential stores, Git folders, personal folders the review does not use, and every
secret-looking file in the folders the review is given. A read a deny rule refuses lets the run go on, while a refused
action ends it with no answer, so an empty answer, a refused action, or a failed exit fails the review.
"""

from __future__ import annotations

import contextlib
import functools
import glob
import json
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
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
GEMINI_GROUP = "Gemini Models"
FIVE_HOUR_LIMIT = "Five Hour Limit Remaining"
WEEKLY_LIMIT = "Weekly Limit Remaining"
PERCENT_MARK = "%"
USAGE_COLUMNS = 4
USAGE_TIMEOUT_SECONDS = 60
WILDCARDS = "*?["
RECURSIVE_WILDCARD = "**"
FOLDER_WILDCARD = "/**"
RULE_END = ")"
GIT_FOLDER = ".git"
GIT_NULL_SEPARATED = "-z"
NULL_SEPARATOR = "\0"
SKIPPED_FOLDERS = frozenset({GIT_FOLDER, "node_modules", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"})
MAXIMUM_SCANNED_FILES = 50_000
EXTRA_DENIED = ("~/.gemini", "~/.codex")
PERSONAL_FOLDERS = ("~/Desktop", "~/Documents", "~/Downloads", "~/Movies", "~/Music", "~/Pictures")
UNSCANNED_FOLDERS = ("/", "~", "/tmp", "/private/tmp", "/var", "/private/var")
FALLBACK_STEP = "use Codex (--reviewer codex) if the user subscribes to it, or use a same-family reviewer if not"
INSTALL_STEP = "install.py --from-upstream --apply"
ALWAYS_DENIED = ("write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)")
ABSOLUTE_PATH = re.compile(r"(?<![\w.~])(/[^\s`\"'<>()\[\]{}|,;]+)")
PATH_TRAILING_MARKS = ".:"


@dataclass(frozen=True)
class Limits:
    five_hour_percent: int
    five_hour_reset: str
    weekly_percent: int
    weekly_reset: str


@dataclass(frozen=True)
class ReviewOutcome:
    status: str
    answer: str
    denied_actions: tuple[str, ...]
    refused_reads: tuple[str, ...]
    returncode: int
    timed_out: bool = False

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


def build_settings(denied_paths: Iterable[str]) -> str:
    """Default mode (`agentMode` empty), so an action that would ask is refused in a run nobody watches."""
    deny = [*ALWAYS_DENIED, *(f"{READ_TOOL}({path})" for path in sorted({_cut_rule_end(path) for path in denied_paths}))]
    settings = {"agentMode": "", "permissions": {"deny": deny, "allow": [f"{READ_TOOL}(*)"]}}

    return json.dumps(settings, ensure_ascii=False)


def list_brief_folders(brief_text: str) -> list[Path]:
    """The folders of the absolute paths the brief names, since the reviewer is sent to read there; a folder as wide as
    the home folder is left out, as scanning it would take too long, and its secrets rely on the store list alone."""
    unscanned = {os.path.realpath(os.path.expanduser(folder)) for folder in UNSCANNED_FOLDERS}
    folders: dict[str, Path] = {}

    for match in ABSOLUTE_PATH.finditer(brief_text):
        path = match.group(1).rstrip(PATH_TRAILING_MARKS)
        folder = path if os.path.isdir(path) else os.path.dirname(path)

        if os.path.isdir(folder) and os.path.realpath(folder) not in unscanned:
            folders.setdefault(os.path.abspath(folder), Path(os.path.abspath(folder)))
    return list(folders.values())


def list_denied_paths(folders: Iterable[Path]) -> list[str]:
    """Every credential store, the Antigravity and Codex folders, the personal folders the review does not use, each
    Git folder, and each secret-looking file inside the folders the review gets, as written and as resolved."""
    stores = [path for store in (*list_credential_stores(), *EXTRA_DENIED) for path in _expand_store(store)]
    scanned = [Path(os.path.abspath(folder)) for folder in folders if not _is_denied_folder(folder, stores)]
    found = [path for folder in scanned for path in (*_find_git_folders(folder), *_find_secret_files(folder))]
    paths = {*stores, *_list_unused_personal_folders(scanned), *found}

    return sorted({form for path in paths for form in _path_forms(path)})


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

    for event in _read_events(stream):
        result_part = event.get(RESULT_EVENT)
        step_part = event.get(STEP_EVENT)

        if isinstance(result_part, dict):
            result = result_part
        elif isinstance(step_part, dict):
            failed_reads.extend(_find_failed_read(step_part))
    return ReviewOutcome(
        _read_text_field(result, "status"),
        _read_text_field(result, "response"),
        tuple(_describe_denied(result.get("denied_actions"))),
        tuple(failed_reads),
        returncode,
        timed_out,
    )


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

    if step.get("state") == ERROR_STATE and step.get("tool_name") == READ_TOOL and isinstance(info, dict):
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


def _cut_rule_end(path: str) -> str:
    """A `)` would end the rule early, so such a path is refused through the nearest folder above it without one."""
    while RULE_END in path:
        path = os.path.dirname(path)
    return path


def _path_forms(path: str) -> set[str]:
    """Both the written and the resolved form, since a macOS /tmp or /var path reaches the tool through /private."""
    return {os.path.abspath(path), os.path.realpath(path)}


def _list_unused_personal_folders(scanned: list[Path]) -> list[str]:
    """Each personal folder that holds none of the review's folders, and in one that does, each entry that is not on the
    way to them, so a review of notes kept in Documents cannot read a resume kept beside them."""
    used = [os.path.realpath(folder) for folder in scanned]
    denied: list[str] = []

    for personal in (os.path.realpath(os.path.expanduser(folder)) for folder in PERSONAL_FOLDERS):
        inside = [path for path in used if _is_within(path, personal)]

        if os.path.isdir(personal):
            denied.extend(_list_unused_entries(personal, inside))
    return denied


def _list_unused_entries(personal: str, inside: list[str]) -> list[str]:
    if not inside:
        return [personal]
    elif personal in inside:
        return []
    else:
        entries = [os.path.join(personal, name) for name in os.listdir(personal)]

        return [entry for entry in entries if not any(_is_within(path, entry) for path in inside)]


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


def _find_secret_files(folder: Path) -> list[str]:
    """Inside a repository, untracked and changed files by name and content, tracked files by name; elsewhere every
    file by name and content. A link is judged by its own name and by the file it leads to."""
    full_check, name_check = _list_candidate_files(folder)

    if len(full_check) + len(name_check) > MAXIMUM_SCANNED_FILES:
        raise GeminiRefusal(
            f"{folder} holds more than {MAXIMUM_SCANNED_FILES} files to check for secrets; give a narrower folder"
        )
    return [path for path in full_check if _is_secret_file(path)] + [path for path in name_check if _has_secret_name(path)]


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


def _list_candidate_files(folder: Path) -> tuple[list[str], list[str]]:
    untracked = _read_git_names(folder, ["ls-files", "--others"])

    if untracked is None:
        return list(_walk_files(folder)), []
    else:
        changed = set(_read_git_names(folder, ["diff", "--name-only", "--no-renames", "HEAD"]) or [])
        tracked = _read_git_names(folder, ["ls-files"]) or []
        full_check = [path for name in [*untracked, *changed] for path in _expand_entry(folder, name)]

        return full_check, [str(folder / name) for name in tracked if name not in changed]


def _expand_entry(folder: Path, name: str) -> list[str]:
    """Git lists a nested repository or a linked folder as one entry, so the folder is walked instead."""
    path = folder / name

    if SKIPPED_FOLDERS.intersection(Path(name).parts):
        return []
    elif path.is_dir():
        return list(_walk_files(path))
    else:
        return [str(path)]


def _walk_files(folder: Path) -> Iterator[str]:
    for current, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if name not in SKIPPED_FOLDERS]
        yield from (os.path.join(current, name) for name in files)


def _read_git_names(folder: Path, arguments: list[str]) -> list[str] | None:
    """File names Git separates with a null byte, so names with new lines or odd characters stay whole."""
    text = _run_git(folder, [*arguments, GIT_NULL_SEPARATED])

    return None if text is None else [name for name in text.split(NULL_SEPARATOR) if name]


def _read_git_lines(folder: Path, arguments: list[str]) -> list[str] | None:
    text = _run_git(folder, arguments)

    return None if text is None else [line for line in text.splitlines() if line]


def _run_git(folder: Path, arguments: list[str]) -> str | None:
    """Git's answer, or None outside a repository or when Git fails."""
    finished = subprocess.run(
        ["git", "-C", str(folder), *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )

    return finished.stdout.decode(ENCODING, errors="surrogateescape") if finished.returncode == 0 else None
