"""Start an outside review on Gemini through the Antigravity CLI (`agy`), read-only, and read its answer.

The reviewer runs as the `outside-reviewer` agent, whose only tool is `read_file`: Antigravity's permission rules
did not stop its web search, subagent, schedule, and message tools, while an agent's tool list removed them (tests on
2026-12-07, Antigravity CLI 1.5.25), so the run checks that agent before it starts. Deny rules still refuse writes, web,
and MCP, and refuse reading the credential stores, Git folders, personal folders the review does not use, and every
secret-looking file in the folders the review is given. A read a deny rule refuses lets the run go on, while a refused
action ends it with no answer, so an empty answer, a refused action, or a failed exit fails the review.
"""

from __future__ import annotations

import functools
import glob
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"

if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from secret_paths import (
    find_file_secret,
    judge_file_name,
    list_credential_stores,
    read_file_bytes,
)

PROGRAM = "agy"
MODEL = "gemini-4-carbon-high"
AGENT = "outside-reviewer"
AGENT_FILE = Path(".gemini") / "config" / "agents" / f"{AGENT}.md"
AGENT_TOOLS_LINE = "tools:"
AGENT_LIST_ITEM = "- "
AGENT_REQUIRED_LINES = ('commandExecutionPolicy: "off"', "subagent: false")
FRONT_MATTER_MARK = "---"
PRINT_TIMEOUT = "60m"
ENCODING = "utf-8"
MAXIMUM_ARGUMENT_BYTES = 100 * 1024
MINIMUM_FIVE_HOUR_PERCENT = 10
MINIMUM_WEEKLY_PERCENT = 1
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

    def describe_failure(self) -> str:
        if self.returncode != 0:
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
        return self.returncode == 0 and self.status == SUCCESS and bool(self.answer.strip()) and not self.denied_actions


class GeminiRefusal(Exception):
    """A reason the review does not start on Gemini, worded for the user, with the step to take instead."""


def build_command(prompt: str, folders: Iterable[Path], settings: str) -> list[str]:
    """The prompt is one argument, and the prompt flag takes it as its value, so its text is never an option."""
    command = [
        PROGRAM,
        "--agent",
        AGENT,
        "--model",
        MODEL,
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


def check_limits(limits: Limits | None) -> None:
    if limits is None:
        raise GeminiRefusal("Gemini's remaining share could not be read (not signed in, or agy is missing); use Codex (--reviewer codex)")
    elif limits.five_hour_percent < MINIMUM_FIVE_HOUR_PERCENT:
        raise GeminiRefusal(
            f"Gemini's five-hour share is at {limits.five_hour_percent}% until {limits.five_hour_reset}; use Codex (--reviewer codex)"
        )
    elif limits.weekly_percent < MINIMUM_WEEKLY_PERCENT:
        raise GeminiRefusal(f"Gemini's weekly share is used up until {limits.weekly_reset}; use Codex (--reviewer codex)")


def check_reviewer_agent(home: Path) -> None:
    """The agent's tool list is what keeps web search, subagents, scheduling, and messages out of the run, so a missing,
    linked, or widened agent file stops the review."""
    agent = home / AGENT_FILE

    if agent.is_symlink() or not agent.is_file():
        raise GeminiRefusal(f"the read-only reviewer agent {agent} is not installed; run install.py --apply or use Codex")
    elif not _is_read_only_agent(agent.read_text(encoding=ENCODING)):
        raise GeminiRefusal(f"{agent} allows more than reading files; run install.py --apply or use Codex")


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


def read_outcome(stream: Iterable[str], returncode: int) -> ReviewOutcome:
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
    return any(find_file_secret(form, functools.partial(read_file_bytes, form)) for form in _path_forms(path))


def _has_secret_name(path: str) -> bool:
    return any(judge_file_name(form, functools.partial(read_file_bytes, form)) for form in _path_forms(path))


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
