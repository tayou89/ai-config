#!/usr/bin/env python3
"""check-rule-size.py — keep always-loaded instructions within their size budgets.

Usage:
    check-rule-size.py            check every budget and the approved sizes
    check-rule-size.py --record   record the current always-loaded totals as the approved sizes

Every instruction line that loads in every session competes with all the
others for the model's attention, so the commit check measures the
always-loaded files in bytes (user decision, 2026-11-12):

- Claude loads CLAUDE.md and every file in rules/ in every session.
- Codex loads codex/global-instructions.md whole, outside any limit, so it gets a byte
  budget of its own. In the folder it runs in, it then adds one project
  instruction file per directory from the project root down to that folder
  and cuts their end at project_doc_max_bytes, a limit that covers project
  files only (codex-rs/core/src/agents_md.rs; tested with codex-cli 0.163.0
  on 2026-11-17). The folders are the working folders of the Codex sessions
  of the last 30 days, read from the first line of each session log under
  CODEX_HOME (default ~/.codex). A log that cannot be read or parsed is
  skipped, so one bad log never stops a commit.
- The Claude and Codex global totals must also equal the sizes recorded in
  always-loaded-sizes.json, the sizes last recorded with a reviewed rule change
  (user decision, 2026-11-23; decision 2026-12-05): growth stops the commit
  until text is removed or the growth is shown in the change's report and
  independent review, and a shrink stops it until --record lowers the record,
  so freed room is not refilled unreviewed. --record only writes the measured
  totals; the reviewed rule text is what allows them.
- Claude also loads, in the folder it runs in, CLAUDE.md, .claude/CLAUDE.md,
  CLAUDE.local.md, and the .claude/rules files without a `paths:` header of
  that folder and every folder above it, AGENTS.md beside them where the
  agents-md plugin option says so (otherwise only where no CLAUDE.md is in that
  chain), and the files they import with @path outside code, up to five
  hops (Claude Code docs "Manage Claude's memory", read 2026-12-17). Its own
  folder's CLAUDE.md and rules are the global rules above and are left out.
  The folders are the working folders of Codex and Claude sessions of the
  last 30 days, from their logs and transcripts, and this repository; worktrees
  of one repository count once, by their largest folder. Both tools' project
  chains get the same thresholds: a warning past 32 KiB and a failure past
  85% of project_doc_max_bytes. This repository's own Claude project rules,
  the files inside it, have an approved size in the record too, so the commit
  check and the pull-request check measure the same total.
- Each skill file, Claude's and Codex's copies, stays within
  SKILL_CHARACTER_LIMIT characters, about what Claude Code restores of a skill
  after a compaction (rule-writing "Size"). A file already over it is held
  at its SKILL_CEILINGS entry until it is split: growth fails, and so does a
  shrink until the ceiling is lowered to it, as with the record above.

Exit codes:
    0  every total is within its budget and matches its record, or --record wrote it
    1  a total is over its budget or differs from its record, the record cannot be used,
       or --record refused or failed
"""

from __future__ import annotations

import itertools
import json
import os
import re
import sys
import tempfile
import time
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, NamedTuple

CODEX_HOME_VARIABLE = "CODEX_HOME"
CODEX_SESSIONS_DIRECTORY = "sessions"
CODEX_LIMIT_KEY = "project_doc_max_bytes"
CODEX_DEFAULT_LIMIT_BYTES = 32 * 1024
CODEX_FAILURE_SHARE = 0.85
CODEX_GLOBAL_BUDGET_BYTES = 32 * 1024
# Raised by 256 bytes for the work-data location rule (user decision, 2026-12-06).
CLAUDE_BUDGET_BYTES = 32 * 1024 + 256
CLAUDE_PROJECT_BUDGET_BYTES = 32 * 1024
CLAUDE_CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
CLAUDE_PROJECTS_DIRECTORY = "projects"
SESSION_WINDOW_SECONDS = 30 * 24 * 60 * 60
PROJECT_WARNING_BYTES = CODEX_DEFAULT_LIMIT_BYTES
SKILL_CHARACTER_LIMIT = 20_000
# Skill files over the limit when the check began (2026-12-17), each held at its size until it is split.
SKILL_CEILINGS = {
    "skills/session-management/SKILL.md": 38_318,
    "skills/decisions-and-collaboration/SKILL.md": 28_595,
    "skills/emil-design-eng/SKILL.md": 27_415,
    "skills/git-commit/SKILL.md": 26_472,
    "skills/apple-design/SKILL.md": 22_880,
    "skills/outside-review/SKILL.md": 22_641,
    "skills/code-plan/SKILL.md": 21_548,
    "codex/skills/session-management/SKILL.md": 38_296,
    "codex/skills/decisions-and-collaboration/SKILL.md": 28_573,
    "codex/skills/emil-design-eng/SKILL.md": 27_415,
    "codex/skills/code-style/SKILL.md": 24_911,
    "codex/skills/code-plan/SKILL.md": 23_365,
    "codex/skills/apple-design/SKILL.md": 22_880,
}
_SKILL_FILE_PATTERNS = ("skills/*/SKILL.md", "codex/skills/*/SKILL.md")
_ROOT = Path(__file__).resolve().parent.parent
_CLAUDE_INSTRUCTION_NAME = "CLAUDE.md"
_RULES_DIRECTORY_NAME = "rules"
_CLAUDE_FOLDER_NAME = ".claude"
_AGENTS_NAME = "AGENTS.md"
_CLAUDE_INSTRUCTION_PATH = _ROOT / _CLAUDE_INSTRUCTION_NAME
_CLAUDE_RULES_DIRECTORY = _ROOT / _RULES_DIRECTORY_NAME
_CODEX_AGENTS_PATH = _ROOT / "codex" / "global-instructions.md"
_CODEX_SETTINGS_PATH = _ROOT / "codex" / "settings.json"
_CLAUDE_SETTINGS_PATH = _ROOT / "settings.json"
_AGENTS_PLUGIN_PATH = ("pluginConfigs", "cc-plugin-agents-md@builtin", "options", "instructionFiles")
_AGENTS_BESIDE_CLAUDE = "claude-md-and-agents-md"
_SHARED_CLAUDE_NAMES = (_CLAUDE_INSTRUCTION_NAME, f"{_CLAUDE_FOLDER_NAME}/{_CLAUDE_INSTRUCTION_NAME}")
_LOCAL_CLAUDE_NAMES = (*_SHARED_CLAUDE_NAMES, "CLAUDE.local.md")
_PROJECT_RULES_PATH = Path(_CLAUDE_FOLDER_NAME) / _RULES_DIRECTORY_NAME
_IMPORT_HOPS = 5
TRANSCRIPT_HEAD_LINES = 200
_CWD_KEY = "cwd"
_CWD_FIELD = f'"{_CWD_KEY}"'
_CODE_TEXT = re.compile(r"^(`{3,}|~{3,})[\s\S]*?^\1|(`+)[\s\S]*?(?<!`)\2(?!`)", re.MULTILINE)
_IMPORT_REFERENCE = re.compile(r"(?<![\w`])@((?:~/|\.{0,2}/|/)?[^\s`]+)")
_TRAILING_PUNCTUATION = ".,;:!?)]}'\""
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
_PATH_ERRORS = (OSError, RuntimeError, ValueError)
_PATHS_FIELD = re.compile(r"^paths\s*:", re.MULTILINE)
_GIT_FILE_PREFIX = "gitdir:"
_COMMON_DIRECTORY_NAME = "commondir"
_PROJECT_ROOT_MARKER = ".git"
_PROJECT_INSTRUCTION_NAMES = ("AGENTS.override.md", _AGENTS_NAME)
_CLAUDE_FAILURE = (
    "Claude always-loaded rules are {total:,} bytes, over the {budget:,}-byte budget:"
    " remove or move text to a skill as the rule-writing skill describes"
)
_CODEX_GLOBAL_FAILURE = (
    "Codex global instructions are {total:,} bytes, over the {budget:,}-byte budget:"
    " remove or move text to a skill as the rule-writing skill describes"
)
_CLAUDE_PROJECT_FAILURE = "Claude project rules of this repository are {total:,} bytes, over the {budget:,}-byte budget: remove or move text to a skill as the rule-writing skill describes"
_CLAUDE_CHAIN_WARNING = "Claude project instructions in {root} are {total:,} bytes, over {warning:,} bytes: every session opened in that folder reads them all"
_CLAUDE_CHAIN_FAILURE = "Claude project instructions in {root} are {total:,} bytes, over {failure:,} bytes: every session opened in that folder reads them all; shrink that project's rules in its own session"
_SKILL_OVER_LIMIT = "{path} is {size:,} characters, over the {limit:,}-character limit, past which a compaction restores only its first part: move long examples and rarely needed procedures into a reference file"
_SKILL_GROWTH = (
    "{path} grew to {size:,} characters, over its ceiling of {ceiling:,} in SKILL_CEILINGS: remove or move text"
)
_SKILL_SHRINK = "{path} shrank to {size:,} characters, under its ceiling of {ceiling:,}: lower its SKILL_CEILINGS entry to {size:,} in scripts/check-rule-size.py"
_SKILL_WITHIN = "{path} is {size:,} characters, within the {limit:,}-character limit: remove its SKILL_CEILINGS entry"
_SKILL_MISSING = "{path} has a SKILL_CEILINGS entry but no file: remove the entry"
_CODEX_WARNING = (
    "Codex project instructions in {root} are {total:,} bytes, over the {warning:,}-byte default"
    " project_doc_max_bytes: a computer without the raised limit cuts their end"
)
_CODEX_FAILURE = (
    "Codex project instructions in {root} are {total:,} bytes, over {failure:,} bytes"
    " ({share:.0%} of project_doc_max_bytes {limit:,}), past which Codex cuts their end:"
    " shrink that project's AGENTS.md in its own session"
)
APPROVED_SIZES_NAME = "always-loaded-sizes.json"
RECORD_OPTION = "--record"
_ENCODING = "utf-8"
_CLAUDE_KEY = "claude"
_CODEX_GLOBAL_KEY = "codex_global"
_CLAUDE_PROJECT_KEY = "claude_project"
_SIZE_KEYS = (_CLAUDE_KEY, _CODEX_GLOBAL_KEY, _CLAUDE_PROJECT_KEY)
_APPROVED_SIZES_PATH = _ROOT / APPROVED_SIZES_NAME
_USAGE = "usage: check-rule-size.py [--record]"
_GROWTH_FAILURE = "{label} grew to {total:,} bytes, {difference:,} over the approved {approved:,} in {record}: remove or move text, or show the growth in the rule change's report and independent review and then run `python3 scripts/check-rule-size.py --record` and list the record with the rule files in the commit"
_SHRINK_FAILURE = "{label} shrank to {total:,} bytes, {difference:,} under the approved {approved:,} in {record}: run `python3 scripts/check-rule-size.py --record` and list the record with the rule files in the commit, so the freed room is not refilled without approval"
_RECORD_FAILURE = "the approved sizes in {record} cannot be used ({reason}): restore the file from the last commit, or create it with `python3 scripts/check-rule-size.py --record` only when the repository has none"
_RECORD_OVER_BUDGET = "{label} is {total:,} bytes, over its {budget:,}-byte budget"
_RECORD_UNUSABLE_REFUSAL = "{record} exists but cannot be used ({reason}): restore it from the last commit, keeping both sides' approved entries after a merge, instead of recording over it"
_RECORD_WRITE_FAILURE = "could not write {record} ({reason}); the previous record is unchanged"
_READ_PROBLEM = "cannot read it: {error}"
_NESTING_PROBLEM = "it is nested too deeply to read"
_REPEATED_KEY_PROBLEM = "repeated key {keys}"
_KEYS_PROBLEM = "it must be an object with exactly the keys {keys}"
_VALUES_PROBLEM = "no whole number from 0 to its budget for {keys}"
_RECORD_MODE = 0o644
_RECORD_DONE = "Recorded {record}. This records sizes only; run the size check and the commit check next."
_RECORD_CHANGE = "  {label}: {before} -> {total:,} bytes{note}"
_INCREASE_NOTE = " (an increase: the rule change's report and review must show it)"
_NO_PREVIOUS_SIZE = "none"
_APPROVED_SUMMARY = "Approved sizes in {record}: {sizes}"
_UNUSABLE_SUMMARY = "Approved sizes in {record}: cannot be used"
_LABELS = {
    _CLAUDE_KEY: "Claude always-loaded rules",
    _CODEX_GLOBAL_KEY: "Codex global instructions",
    _CLAUDE_PROJECT_KEY: "Claude project rules of this repository",
}
_BUDGETS = {
    _CLAUDE_KEY: CLAUDE_BUDGET_BYTES,
    _CODEX_GLOBAL_KEY: CODEX_GLOBAL_BUDGET_BYTES,
    _CLAUDE_PROJECT_KEY: CLAUDE_PROJECT_BUDGET_BYTES,
}
_EXIT_PASSED = 0
_EXIT_FAILED = 1


class _ProjectSize(NamedTuple):
    root: Path
    project_bytes: int


class _Approval(NamedTuple):
    sizes: dict[str, int]
    problem: str


def main(arguments: list[str]) -> int:
    if arguments == [RECORD_OPTION]:
        return _record_sizes(_measure_totals())
    elif arguments:
        print(_USAGE, file=sys.stderr)
        return _EXIT_FAILED
    else:
        return _run_size_check()


def _run_size_check() -> int:
    totals = _measure_totals()
    approval = _read_approval()
    limit = _read_codex_limit()
    failure_bytes = int(limit * CODEX_FAILURE_SHARE)
    folders = _collect_project_folders()
    codex_projects = _measure_projects(folders, _measure_codex_project)
    claude_projects = _measure_projects(folders, _measure_claude_project)
    skills = _measure_skill_files()
    failures = (
        _find_claude_failures(totals[_CLAUDE_KEY])
        + _find_codex_global_failures(totals[_CODEX_GLOBAL_KEY])
        + _find_claude_project_failures(totals[_CLAUDE_PROJECT_KEY])
        + _find_approval_failures(totals, approval)
        + _find_codex_project_failures(limit, failure_bytes, codex_projects)
        + _find_claude_chain_failures(failure_bytes, claude_projects)
        + _find_skill_failures(skills)
    )
    warnings = _find_codex_project_warnings(failure_bytes, codex_projects) + _find_claude_chain_warnings(
        failure_bytes, claude_projects
    )

    print(f"Claude always-loaded rules: {totals[_CLAUDE_KEY]:,} of {CLAUDE_BUDGET_BYTES:,} bytes")
    print(f"Codex global instructions: {totals[_CODEX_GLOBAL_KEY]:,} of {CODEX_GLOBAL_BUDGET_BYTES:,} bytes")
    print(f"{_LABELS[_CLAUDE_PROJECT_KEY]}: {totals[_CLAUDE_PROJECT_KEY]:,} of {CLAUDE_PROJECT_BUDGET_BYTES:,} bytes")
    print(_describe_approval(approval))
    print(f"Codex project instructions: largest {_find_largest(codex_projects):,} bytes, limit {limit:,}")
    print(f"Claude project instructions: largest {_find_largest(claude_projects):,} bytes, limit {failure_bytes:,}")
    print(f"Skill files: largest {max(skills.values(), default=0):,} characters, limit {SKILL_CHARACTER_LIMIT:,}")
    for warning in warnings:
        print(f"warning: {warning}")
    if failures:
        _print_failures("rule size check failed", failures)
        return _EXIT_FAILED
    else:
        return _EXIT_PASSED


def _measure_totals() -> dict[str, int]:
    return {
        _CLAUDE_KEY: _measure_claude_rules(),
        _CODEX_GLOBAL_KEY: _CODEX_AGENTS_PATH.stat().st_size,
        _CLAUDE_PROJECT_KEY: _measure_repository_claude_rules(),
    }


def _record_sizes(totals: dict[str, int]) -> int:
    approval = _read_approval()
    refusals = _find_record_refusals(totals, approval)

    if refusals:
        _print_failures("rule size record refused", refusals)
        return _EXIT_FAILED
    else:
        return _write_record(totals, approval.sizes)


def _find_record_refusals(totals: dict[str, int], approval: _Approval) -> list[str]:
    over = [
        _RECORD_OVER_BUDGET.format(label=_LABELS[key], total=totals[key], budget=_BUDGETS[key])
        for key in _SIZE_KEYS
        if totals[key] > _BUDGETS[key]
    ]

    return over + _find_unusable_record(approval)


def _find_unusable_record(approval: _Approval) -> list[str]:
    if approval.problem and _APPROVED_SIZES_PATH.exists():
        return [_RECORD_UNUSABLE_REFUSAL.format(record=APPROVED_SIZES_NAME, reason=approval.problem)]
    else:
        return []


def _write_record(totals: dict[str, int], previous: dict[str, int]) -> int:
    text = json.dumps(totals, indent=2, sort_keys=True) + "\n"

    try:
        _replace_text(_APPROVED_SIZES_PATH, text)
    except OSError as error:
        failure = _RECORD_WRITE_FAILURE.format(record=APPROVED_SIZES_NAME, reason=error)

        _print_failures("rule size record failed", [failure])
        return _EXIT_FAILED
    else:
        changes = [_describe_record_change(key, totals[key], previous.get(key)) for key in _SIZE_KEYS]

        print("\n".join([_RECORD_DONE.format(record=APPROVED_SIZES_NAME), *changes]))
        return _EXIT_PASSED


def _replace_text(path: Path, text: str) -> None:
    descriptor, name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)

    os.close(descriptor)
    try:
        temporary.write_text(text, encoding=_ENCODING)
        temporary.chmod(_RECORD_MODE)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _describe_record_change(key: str, total: int, before: int | None) -> str:
    shown = f"{before:,}" if before is not None else _NO_PREVIOUS_SIZE
    note = _INCREASE_NOTE if before is not None and total > before else ""

    return _RECORD_CHANGE.format(label=_LABELS[key], before=shown, total=total, note=note)


def _describe_approval(approval: _Approval) -> str:
    if approval.sizes:
        sizes = ", ".join(f"{_LABELS[key]} {approval.sizes[key]:,} bytes" for key in _SIZE_KEYS)

        return _APPROVED_SUMMARY.format(record=APPROVED_SIZES_NAME, sizes=sizes)
    else:
        return _UNUSABLE_SUMMARY.format(record=APPROVED_SIZES_NAME)


def _find_approval_failures(totals: dict[str, int], approval: _Approval) -> list[str]:
    if approval.sizes:
        return [
            failure
            for key in _SIZE_KEYS
            for failure in _compare_with_approved(key, totals[key], approval.sizes[key])
        ]
    else:
        return [_RECORD_FAILURE.format(record=APPROVED_SIZES_NAME, reason=approval.problem)]


def _read_approval() -> _Approval:
    try:
        sizes = _read_approved_sizes()
    except ValueError as error:
        return _Approval({}, str(error))
    else:
        return _Approval(sizes, "")


def _read_approved_sizes() -> dict[str, int]:
    """Return the recorded sizes, raising ValueError when the record cannot be trusted.

    The record is UTF-8 JSON without a byte order mark: an object holding each size key
    exactly once, each a whole number from 0 to that total's budget.
    """
    try:
        record: object = json.loads(
            _APPROVED_SIZES_PATH.read_text(encoding=_ENCODING),
            object_pairs_hook=_build_unique_object,
        )
    except OSError as error:
        raise ValueError(_READ_PROBLEM.format(error=error)) from error
    except RecursionError as error:
        raise ValueError(_NESTING_PROBLEM) from error
    else:
        return _parse_approved_sizes(record)


def _build_unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})

    if repeated:
        raise ValueError(_REPEATED_KEY_PROBLEM.format(keys=", ".join(repeated)))
    else:
        return dict(pairs)


def _parse_approved_sizes(record: object) -> dict[str, int]:
    if isinstance(record, dict) and set(record) == set(_SIZE_KEYS):
        return _parse_size_values(record)
    else:
        raise ValueError(_KEYS_PROBLEM.format(keys=", ".join(_SIZE_KEYS)))


def _parse_size_values(record: dict[str, object]) -> dict[str, int]:
    sizes = {
        key: value
        for key, value in record.items()
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _BUDGETS[key]
    }
    invalid = [key for key in _SIZE_KEYS if key not in sizes]

    if invalid:
        raise ValueError(_VALUES_PROBLEM.format(keys=", ".join(invalid)))
    else:
        return sizes


def _compare_with_approved(key: str, total: int, approved: int) -> list[str]:
    values = {
        "label": _LABELS[key],
        "total": total,
        "difference": abs(total - approved),
        "approved": approved,
        "record": APPROVED_SIZES_NAME,
    }

    if total > approved:
        return [_GROWTH_FAILURE.format(**values)]
    elif total < approved:
        return [_SHRINK_FAILURE.format(**values)]
    else:
        return []


def _print_failures(heading: str, failures: list[str]) -> None:
    print(f"{heading}:\n" + "\n".join(f"  - {failure}" for failure in failures), file=sys.stderr)


def _measure_claude_rules() -> int:
    rule_bytes = sum(path.stat().st_size for path in _CLAUDE_RULES_DIRECTORY.rglob("*.md"))

    return _CLAUDE_INSTRUCTION_PATH.stat().st_size + rule_bytes


def _read_codex_limit() -> int:
    settings = json.loads(_CODEX_SETTINGS_PATH.read_text(encoding="utf-8"))
    limit = settings.get("config", {}).get(CODEX_LIMIT_KEY, CODEX_DEFAULT_LIMIT_BYTES)

    return int(limit)


def _collect_project_folders() -> list[Path]:
    excluded = {_resolve_quietly(folder) for folder in (Path.home(), _find_claude_home(), _find_codex_home())}
    folders = {*_find_codex_folders(), *_find_claude_folders(), _ROOT}

    return sorted(folder for folder in folders if _resolve_quietly(folder) not in excluded)


def _measure_projects(folders: list[Path], measure: Callable[[Path], tuple[Path, _ProjectSize]]) -> list[_ProjectSize]:
    return _keep_largest(project for folder in folders for project in _measure_quietly(folder, measure))


def _measure_quietly(
    folder: Path, measure: Callable[[Path], tuple[Path, _ProjectSize]]
) -> list[tuple[Path, _ProjectSize]]:
    """Skip a folder whose files cannot be read or loop, so another project's files never stop this commit."""
    try:
        return [measure(folder)]
    except _PATH_ERRORS:
        return []


def _keep_largest(projects: Iterable[tuple[Path, _ProjectSize]]) -> list[_ProjectSize]:
    """Keep each repository's largest folder, so the worktrees of one repository count once."""
    largest: dict[Path, _ProjectSize] = {}

    for key, project in projects:
        if key not in largest or project.project_bytes > largest[key].project_bytes:
            largest[key] = project
    return sorted(largest.values(), key=lambda project: str(project.root))


def _find_largest(projects: list[_ProjectSize]) -> int:
    return max((project.project_bytes for project in projects), default=0)


def _measure_codex_project(folder: Path) -> tuple[Path, _ProjectSize]:
    root = _find_project_root(folder)
    project = _ProjectSize(root or folder, _measure_project_instructions(folder, root))

    return _find_repository_key(folder, root), project


def _measure_claude_project(folder: Path) -> tuple[Path, _ProjectSize]:
    files = _list_claude_instruction_files([folder, *folder.parents], _LOCAL_CLAUDE_NAMES)
    project = _ProjectSize(folder, _sum_imported_files(files))

    return _find_repository_key(folder, _find_project_root(folder)), project


def _measure_repository_claude_rules() -> int:
    """Only the files inside this repository, so a copy of it and the pull-request check measure the same total."""
    return _sum_imported_files(_list_claude_instruction_files([_ROOT], _SHARED_CLAUDE_NAMES), _ROOT.resolve())


def _find_repository_key(folder: Path, root: Path | None) -> Path:
    """A linked worktree's `.git` file leads to its main checkout's Git folder, so all its worktrees share one key."""
    marker = root / _PROJECT_ROOT_MARKER if root else None

    try:
        if marker is None:
            return folder.resolve()
        elif marker.is_file():
            git_directory = (marker.parent / _read_git_file(marker)).resolve()
            common = git_directory / _COMMON_DIRECTORY_NAME

            return _read_common_directory(git_directory, common) if common.is_file() else git_directory
        else:
            return marker.resolve()
    except _PATH_ERRORS:
        return folder


def _read_common_directory(git_directory: Path, common: Path) -> Path:
    return (git_directory / common.read_text(encoding=_ENCODING).strip()).resolve()


def _read_git_file(marker: Path) -> str:
    text = marker.read_text(encoding=_ENCODING).strip()

    return text.removeprefix(_GIT_FILE_PREFIX).strip()


def _list_claude_instruction_files(directories: list[Path], names: tuple[str, ...]) -> list[Path]:
    instructions = [directory / name for directory in directories for name in names if (directory / name).is_file()]
    rules = [path for directory in directories for path in _list_project_rules(directory)]
    agents = [directory / _AGENTS_NAME for directory in directories if (directory / _AGENTS_NAME).is_file()]
    has_claude_file = any(
        path.name == _CLAUDE_INSTRUCTION_NAME and not _is_claude_home_file(path) for path in instructions
    )
    reads_agents = _reads_agents_beside_claude() or not has_claude_file

    return instructions + rules + (agents if reads_agents else [])


def _list_project_rules(directory: Path) -> list[Path]:
    rules = directory / _PROJECT_RULES_PATH

    return [path for path in sorted(rules.rglob("*.md")) if path.is_file() and not _is_conditional_rule(path)]


def _is_conditional_rule(path: Path) -> bool:
    frontmatter = _FRONTMATTER.match(_read_text(path.read_bytes()))

    return bool(frontmatter and _PATHS_FIELD.search(frontmatter.group(1)))


def _reads_agents_beside_claude() -> bool:
    try:
        setting: Any = json.loads(_CLAUDE_SETTINGS_PATH.read_text(encoding=_ENCODING))
    except (OSError, ValueError):
        setting = None
    for key in _AGENTS_PLUGIN_PATH:
        setting = setting.get(key) if isinstance(setting, dict) else None
    return bool(setting == _AGENTS_BESIDE_CLAUDE)


def _sum_imported_files(files: list[Path], inside: Path | None = None) -> int:
    """Sum each file and the files it imports, once each by real path.

    Breadth first, so a file reached by two import paths is expanded at its fewest hops. A chain outside this
    repository leaves out Claude's own global rules, which the global total already counts; inside this
    repository nothing is left out, since its CLAUDE.md is that global file and Claude reads it here too.
    """
    sizes: dict[Path, int] = {}
    pending = deque((path, 0) for path in files)

    while pending:
        path, hops = pending.popleft()
        resolved = path.resolve()
        is_global_file = inside is None and _is_claude_home_file(path)
        is_in_scope = inside is None or resolved.is_relative_to(inside)

        if resolved not in sizes and is_in_scope and not is_global_file and resolved.is_file():
            data = resolved.read_bytes()

            sizes[resolved] = len(data)
            pending.extend(
                (target, hops + 1) for target in _find_imports(resolved, _read_text(data)) if hops < _IMPORT_HOPS
            )
    return sum(sizes.values())


def _find_imports(path: Path, text: str) -> list[Path]:
    references = (
        match.group(1).rstrip(_TRAILING_PUNCTUATION) for match in _IMPORT_REFERENCE.finditer(_CODE_TEXT.sub(" ", text))
    )
    targets = (Path(os.path.expanduser(reference)) for reference in references if reference)

    return [target if target.is_absolute() else path.parent / target for target in targets]


def _read_text(data: bytes) -> str:
    return data.decode(_ENCODING, errors="replace").replace("\r\n", "\n")


def _is_claude_home_file(path: Path) -> bool:
    """Checked by the path's own place and by the file a link leads to, since the Claude folder may hold links."""
    claude_home = _find_claude_home()
    global_files = {claude_home / _CLAUDE_INSTRUCTION_NAME, _resolve_quietly(claude_home / _CLAUDE_INSTRUCTION_NAME)}
    rule_folders = (claude_home / _RULES_DIRECTORY_NAME, _resolve_quietly(claude_home / _RULES_DIRECTORY_NAME))
    places = (path, _resolve_quietly(path))

    return any(
        place in global_files or any(place.is_relative_to(folder) for folder in rule_folders) for place in places
    )


def _resolve_quietly(path: Path) -> Path:
    try:
        return path.resolve()
    except _PATH_ERRORS:
        return path


def _is_directory_quietly(path: Path) -> bool:
    try:
        return path.is_dir()
    except _PATH_ERRORS:
        return False


def _find_claude_home() -> Path:
    if os.environ.get(CLAUDE_CONFIG_VARIABLE):
        return Path(os.environ[CLAUDE_CONFIG_VARIABLE])
    else:
        return Path.home() / _CLAUDE_FOLDER_NAME


def _find_claude_folders() -> set[Path]:
    transcripts = _find_claude_home() / CLAUDE_PROJECTS_DIRECTORY
    oldest = time.time() - SESSION_WINDOW_SECONDS
    folders = (_read_transcript_folder(transcript, oldest) for transcript in transcripts.glob("*/*.jsonl"))

    return {folder for folder in folders if folder and _is_directory_quietly(folder)}


def _read_transcript_folder(transcript: Path, oldest: float) -> Path | None:
    try:
        if transcript.is_file() and transcript.stat().st_mtime >= oldest:
            with transcript.open(encoding=_ENCODING, errors="replace") as stream:
                lines = (line for line in itertools.islice(stream, TRANSCRIPT_HEAD_LINES) if _CWD_FIELD in line)

                return next(filter(None, (_parse_transcript_folder(line) for line in lines)), None)
        else:
            return None
    except OSError:
        return None


def _parse_transcript_folder(line: str) -> Path | None:
    try:
        record: Any = json.loads(line)
    except (ValueError, RecursionError):
        record = None
    folder = record.get(_CWD_KEY) if isinstance(record, dict) else None

    if isinstance(folder, str) and folder:
        return Path(folder)
    else:
        return None


def _measure_skill_files() -> dict[str, int]:
    paths = sorted({path for pattern in _SKILL_FILE_PATTERNS for path in _ROOT.glob(pattern) if path.is_file()})

    return {path.relative_to(_ROOT).as_posix(): len(_read_text(path.read_bytes())) for path in paths}


def _find_skill_failures(skills: dict[str, int]) -> list[str]:
    missing = [_SKILL_MISSING.format(path=path) for path in SKILL_CEILINGS if path not in skills]

    return [failure for path, size in skills.items() for failure in _compare_skill_size(path, size)] + missing


def _compare_skill_size(path: str, size: int) -> list[str]:
    ceiling = SKILL_CEILINGS.get(path)
    values = {"path": path, "size": size, "ceiling": ceiling, "limit": SKILL_CHARACTER_LIMIT}

    if ceiling is None:
        return [_SKILL_OVER_LIMIT.format(**values)] if size > SKILL_CHARACTER_LIMIT else []
    elif size <= SKILL_CHARACTER_LIMIT:
        return [_SKILL_WITHIN.format(**values)]
    elif size > ceiling:
        return [_SKILL_GROWTH.format(**values)]
    elif size < ceiling:
        return [_SKILL_SHRINK.format(**values)]
    else:
        return []


def _find_codex_folders() -> set[Path]:
    sessions = _find_codex_home() / CODEX_SESSIONS_DIRECTORY
    oldest = time.time() - SESSION_WINDOW_SECONDS
    folders = (_read_session_folder(log, oldest) for log in sessions.rglob("*.jsonl"))

    return {folder for folder in folders if folder and _is_directory_quietly(folder)}


def _find_codex_home() -> Path:
    if os.environ.get(CODEX_HOME_VARIABLE):
        return Path(os.environ[CODEX_HOME_VARIABLE])
    else:
        return Path.home() / ".codex"


def _read_session_folder(log: Path, oldest: float) -> Path | None:
    try:
        if log.is_file() and log.stat().st_mtime >= oldest:
            with log.open(encoding="utf-8", errors="replace") as stream:
                return _parse_session_folder(stream.readline())
        else:
            return None
    except OSError:
        return None


def _parse_session_folder(first_line: str) -> Path | None:
    try:
        record: Any = json.loads(first_line)
    except ValueError:
        record = None
    payload = record.get("payload") if isinstance(record, dict) else None
    folder = payload.get("cwd") if isinstance(payload, dict) else None

    if isinstance(folder, str) and folder:
        return Path(folder)
    else:
        return None


def _measure_project_instructions(folder: Path, root: Path | None) -> int:
    files = (_find_instruction_file(directory) for directory in _list_project_directories(folder, root))

    return sum(path.stat().st_size for path in files if path)


def _list_project_directories(folder: Path, root: Path | None) -> list[Path]:
    if root:
        return [directory for directory in [folder, *folder.parents] if directory.is_relative_to(root)]
    else:
        return [folder]


def _find_project_root(folder: Path) -> Path | None:
    roots = (directory for directory in [folder, *folder.parents] if (directory / _PROJECT_ROOT_MARKER).exists())

    return next(roots, None)


def _find_instruction_file(directory: Path) -> Path | None:
    return next((directory / name for name in _PROJECT_INSTRUCTION_NAMES if (directory / name).is_file()), None)


def _find_claude_failures(total: int) -> list[str]:
    if total > CLAUDE_BUDGET_BYTES:
        return [_CLAUDE_FAILURE.format(total=total, budget=CLAUDE_BUDGET_BYTES)]
    else:
        return []


def _find_claude_project_failures(total: int) -> list[str]:
    if total > CLAUDE_PROJECT_BUDGET_BYTES:
        return [_CLAUDE_PROJECT_FAILURE.format(total=total, budget=CLAUDE_PROJECT_BUDGET_BYTES)]
    else:
        return []


def _find_claude_chain_failures(failure: int, projects: list[_ProjectSize]) -> list[str]:
    return [
        _CLAUDE_CHAIN_FAILURE.format(root=project.root, total=project.project_bytes, failure=failure)
        for project in projects
        if project.project_bytes > failure
    ]


def _find_claude_chain_warnings(failure: int, projects: list[_ProjectSize]) -> list[str]:
    warned = [project for project in projects if PROJECT_WARNING_BYTES < project.project_bytes <= failure]

    return [
        _CLAUDE_CHAIN_WARNING.format(root=project.root, total=project.project_bytes, warning=PROJECT_WARNING_BYTES)
        for project in warned
    ]


def _find_codex_global_failures(total: int) -> list[str]:
    if total > CODEX_GLOBAL_BUDGET_BYTES:
        return [_CODEX_GLOBAL_FAILURE.format(total=total, budget=CODEX_GLOBAL_BUDGET_BYTES)]
    else:
        return []


def _find_codex_project_failures(limit: int, failure: int, projects: list[_ProjectSize]) -> list[str]:
    over = [project for project in projects if project.project_bytes > failure]

    return [
        _CODEX_FAILURE.format(
            root=project.root,
            total=project.project_bytes,
            failure=failure,
            share=CODEX_FAILURE_SHARE,
            limit=limit,
        )
        for project in over
    ]


def _find_codex_project_warnings(failure: int, projects: list[_ProjectSize]) -> list[str]:
    warned = [project for project in projects if PROJECT_WARNING_BYTES < project.project_bytes <= failure]

    return [
        _CODEX_WARNING.format(root=project.root, total=project.project_bytes, warning=PROJECT_WARNING_BYTES)
        for project in warned
    ]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
