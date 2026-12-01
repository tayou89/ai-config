#!/usr/bin/env python3
"""Remind a new session when its project has not recorded a goal.

A SessionStart hook. The Completeness check in CLAUDE.md asks each task to
say how it serves the project's goal, recorded in one or two sentences under
a goal heading in the project rules (user decision, 2026-11-12), with security
and failure-handling goals for a product other people use (user decision,
2026-11-13). When the
session's folder belongs to a project whose rules files exist but hold no
such heading, the hook adds a short notice to the session's context. It is
silent outside a project: a folder with no git repository, a repository
with no rules file, the Claude and Codex configuration folders, the shared
configuration checkout the last install recorded, and the home folder. It
stays silent after a compaction, which keeps the session's earlier notice,
and it never blocks or fails the session start.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from project_rules import find_project_root, list_headings, list_rules_files
from tool_protocol import ToolProtocol, print_answer, select_protocol

_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_CODEX_HOME_VARIABLE = "CODEX_HOME"
_DEFAULT_CODEX_HOME = "~/.codex"
_CHECKOUT_RECORD = Path(".ai-config-install") / "checkout"
_GOAL_HEADINGS = ("goal", "goals", "project goal", "project goals", "목표", "프로젝트 목표")
_SILENT_SOURCES = ("compact",)
_HOOK_EVENT = "SessionStart"
_NOTICE = (
    '[PROJECT GOAL] The project rules in {root} ({files}) have no goal section: a "## Goal" heading with one or two '
    "sentences on what the project is for and, for a product other people use, its security and failure-handling "
    "goals. The Completeness check in CLAUDE.md asks the user for that goal before the first task and records the "
    "answer under that heading."
)


def main() -> int:
    try:
        protocol = select_protocol(sys.argv[1:])

        _add_notice(protocol, _read_hook_input(protocol))
    except Exception as error:
        # The reminder is advisory: a failure must not delay or break the session it runs for.
        print(f"project-goal-hook: {error}", file=sys.stderr)
    return 0


def _read_hook_input(protocol: ToolProtocol) -> dict[str, Any]:
    text = sys.stdin.read()

    return protocol.read_input(text) if text.strip() else {}


def _add_notice(protocol: ToolProtocol, hook_input: dict[str, Any]) -> None:
    folder = Path(hook_input.get("cwd") or os.getcwd()).resolve()
    root = find_project_root(folder)

    if hook_input.get("source") not in _SILENT_SOURCES and root and root not in _list_excluded_folders():
        rules_files = list_rules_files(root)

        if rules_files and not any(_has_goal(path) for path in rules_files):
            print_answer(protocol, _HOOK_EVENT, _make_hook_output(root, rules_files))


def _list_excluded_folders() -> list[Path]:
    config_directory = _expand(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY)
    codex_home = _expand(os.environ.get(_CODEX_HOME_VARIABLE) or _DEFAULT_CODEX_HOME)
    record = config_directory / _CHECKOUT_RECORD
    checkout = record.read_text(encoding="utf-8").strip() if record.is_file() else ""
    excluded = [config_directory, codex_home, Path.home().resolve()]

    if checkout:
        excluded.append(_expand(checkout))
    return excluded


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(path)).resolve()


def _has_goal(path: Path) -> bool:
    headings = list_headings(path.read_text(encoding="utf-8", errors="replace"))

    return any(heading.casefold() in _GOAL_HEADINGS for heading in headings)


def _make_hook_output(root: Path, rules_files: list[Path]) -> dict[str, Any]:
    files = ", ".join(str(path.relative_to(root)) for path in rules_files)
    context = _NOTICE.format(root=root, files=files)

    return {"hookSpecificOutput": {"hookEventName": _HOOK_EVENT, "additionalContext": context}}


if __name__ == "__main__":
    sys.exit(main())
