#!/usr/bin/env python3
"""orca-tab-sweep.py — list the Orca tabs a coordinating session has to act on, here and on saved computers.

Read only. For this computer and each saved environment named, it runs `orca agent list`, `orca terminal list`,
and `orca worktree ps`, joins agents and terminals by pane on both sides, and sorts every pane: waiting on a person
(a blocked or waiting agent, an interrupted turn, a finished turn whose message asks, or a confirmation dialog in
the preview or on the screen), not known to be fine (anything not working recently or finished recently without
asking), finished and idle, a terminal with no agent, and a workspace with no live terminal. A coordinating session
learned a tab's state only from that tab's messages, and a tab stopped at a dialog cannot send one (user
correction, 2026-12-07). A list Orca cut short, a host it left out, or a command that failed names its environment
under "Could not read".

Usage:
    orca-tab-sweep.py [--environment <name>]... [--idle-minutes <n>] [--stale-minutes <n>] [--json]

Exit 0 when every list was read, 2 when some could not be.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any

_ORCA_COMMAND = "orca"
LOCAL_ENVIRONMENT = "local"
_LIST_TIMEOUT_SECONDS = 90
_SCREEN_TIMEOUT_SECONDS = 30
_DEFAULT_IDLE_MINUTES = 30
_DEFAULT_STALE_MINUTES = 10
_MILLISECONDS_PER_MINUTE = 60_000
EXIT_PARTIAL = 2
_DETAIL_LIMIT = 120
_ROW_LIMIT = "100000"

_AGENTS = ("agent", "list", "--json")
_TERMINALS = ("terminal", "list", "--limit", _ROW_LIMIT, "--json")
_WORKTREES = ("worktree", "ps", "--limit", _ROW_LIMIT, "--json")
_SCREEN = ("terminal", "read", "--screen", "--json")
_LIST_KEYS = {_AGENTS: "agents", _TERMINALS: "terminals", _WORKTREES: "worktrees"}
_WAITING_STATES = frozenset({"blocked", "waiting"})
_DONE_STATE = "done"
_WORKING_STATE = "working"
_PANE_SEPARATOR = ":"
_QUESTION_MARKS = ("?", "\uff1f")
# Wording of a finished turn that waits on the user without a question mark; listing a tab for a look costs little.
_ASKING_WORDS = re.compile(
    r"답을 기다리|주세요|주시면|주실 수|let me know|should I|waiting (?:for|on) your? ", re.IGNORECASE
)
# Words of the confirmation dialogs Claude Code, Codex, and the guards show (Claude Code 2.1.337, Codex 0.163.0).
_DIALOG_WORDS = re.compile(
    r"Do you want to (?:proceed|make this edit|create|run)|requires confirmation|Allow (?:once|always)"
    r"|\u276f ?1\. Yes|Yes, and don't ask again|No, and tell Claude what to do differently"
    r"|Would you like to run the following command|Yes, proceed|\(y/n\)|Press Enter to continue",
)


@dataclass(frozen=True)
class _Tab:
    environment: str
    handle: str
    title: str
    workspace_path: str
    state: str
    minutes_since_change: int | None
    detail: str


@dataclass(frozen=True)
class _Workspace:
    environment: str
    name: str
    repository: str
    path: str
    agents: list[str]


@dataclass
class _Sweep:
    needs_person: list[_Tab] = field(default_factory=list)
    unknown: list[_Tab] = field(default_factory=list)
    idle: list[_Tab] = field(default_factory=list)
    without_agent: list[_Tab] = field(default_factory=list)
    without_terminal: list[_Workspace] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


@dataclass
class _Lists:
    agents: list[dict[str, Any]] = field(default_factory=list)
    terminals: list[dict[str, Any]] = field(default_factory=list)
    worktrees: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Pane:
    terminal: dict[str, Any] | None
    agent: dict[str, Any] | None


@dataclass(frozen=True)
class _Limits:
    now_milliseconds: float
    idle_minutes: int
    stale_minutes: int


class _ListError(Exception):
    pass


def main(arguments: Sequence[str]) -> int:
    options = _parse_options(arguments)
    environments = [LOCAL_ENVIRONMENT, *(name for name in options.environment if name != LOCAL_ENVIRONMENT)]
    limits = _Limits(time.time() * 1000, options.idle_minutes, options.stale_minutes)
    sweep = _Sweep()

    with ThreadPoolExecutor(max_workers=len(environments)) as pool:
        for environment, lists in zip(environments, pool.map(_read_lists, environments)):
            _add_environment(sweep, environment, lists, limits)
    print(json.dumps(asdict(sweep), ensure_ascii=False, indent=1) if options.json else _format_sweep(sweep))
    return EXIT_PARTIAL if sweep.unread else 0


def _parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="List Orca tabs that need a coordinating session's action.")
    parser.add_argument("--environment", action="append", default=[], help="a saved Orca environment besides this one")
    parser.add_argument("--idle-minutes", type=int, default=_DEFAULT_IDLE_MINUTES, help="finished this long is idle")
    parser.add_argument("--stale-minutes", type=int, default=_DEFAULT_STALE_MINUTES, help="working unchanged this long")
    parser.add_argument("--json", action="store_true", help="print the lists as JSON")
    return parser.parse_args(arguments)


def _read_lists(environment: str) -> _Lists:
    """Each list that could be read in full, and why any other could not."""
    with ThreadPoolExecutor(max_workers=len(_LIST_KEYS)) as pool:
        (agents, agent_problem), (terminals, terminal_problem), (worktrees, worktree_problem) = pool.map(
            lambda command: _read_list(command, environment), _LIST_KEYS
        )
    problems = [problem for problem in (agent_problem, terminal_problem, worktree_problem) if problem]

    return _Lists(agents, terminals, worktrees, [f"{environment}: {problem}" for problem in problems])


def _read_list(command: tuple[str, ...], environment: str) -> tuple[list[dict[str, Any]], str | None]:
    name = " ".join(command[:2])

    try:
        result = _run_orca(command, environment)
    except _ListError as error:
        return [], f"{name}: {error}"
    rows = result.get(_LIST_KEYS[command])
    omitted = (result.get("hostScope") or {}).get("omittedHostIds") or []

    if not isinstance(rows, list):
        return [], f"{name} gave no list"
    elif result.get("truncated") or omitted:
        return rows, f"{name} left rows out (cut short: {bool(result.get('truncated'))}, hosts not covered: {omitted})"
    else:
        return rows, None


def _run_orca(command: tuple[str, ...], environment: str, timeout: int = _LIST_TIMEOUT_SECONDS) -> dict[str, Any]:
    selector = () if environment == LOCAL_ENVIRONMENT else ("--environment", environment)

    try:
        completed = subprocess.run(
            [_ORCA_COMMAND, *command, *selector],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _ListError(f"did not finish: {error}") from error
    return _read_result(completed)


def _read_result(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Orca answers on standard output, its error included, and exits 1 on an error."""
    try:
        answer = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise _ListError(f"exited {completed.returncode} with no JSON: {completed.stderr.strip()[:200]}") from error
    if isinstance(answer, dict) and answer.get("ok") and isinstance(answer.get("result"), dict):
        result: dict[str, Any] = answer["result"]

        return result
    else:
        failure = answer.get("error") if isinstance(answer, dict) else None
        reason = failure.get("message") if isinstance(failure, dict) else None
        raise _ListError(f"exited {completed.returncode}: {reason or 'no result'}")


def _add_environment(sweep: _Sweep, environment: str, lists: _Lists, limits: _Limits) -> None:
    sweep.unread.extend(lists.problems)
    for pane in _join_panes(environment, lists, sweep.unread).values():
        _add_pane(sweep, environment, pane, limits)
    sweep.without_terminal.extend(_find_workspaces_without_terminal(environment, lists))


def _join_panes(environment: str, lists: _Lists, unread: list[str]) -> dict[str, _Pane]:
    """Every pane a terminal or an agent names, with the agent's rows from `agent list` and `worktree ps` merged;
    a row without a pane is named under unread and skipped, so it does not hide the other rows."""
    agents: dict[str, dict[str, Any]] = {}
    terminals: dict[str, dict[str, Any]] = {}
    nested = [agent for worktree in lists.worktrees for agent in worktree.get("agents") or []]

    for agent in [*nested, *lists.agents]:
        key = agent.get("paneKey") if isinstance(agent, dict) else None
        if isinstance(key, str):
            agents[key] = {**agents.get(key, {}), **agent}
        else:
            unread.append(f"{environment}: an agent row without a pane: {str(agent)[:_DETAIL_LIMIT]}")
    for terminal in lists.terminals:
        key = _make_pane_key(terminal) if isinstance(terminal, dict) else None
        if key:
            terminals[key] = terminal
        else:
            unread.append(f"{environment}: a terminal row without a pane: {str(terminal)[:_DETAIL_LIMIT]}")
    return {key: _Pane(terminals.get(key), agents.get(key)) for key in [*terminals, *agents]}


def _add_pane(sweep: _Sweep, environment: str, pane: _Pane, limits: _Limits) -> None:
    tab = _make_tab(environment, pane, limits.now_milliseconds)
    agent = pane.agent or {}
    program_state = (agent.get("programStatus") or {}).get("state")
    minutes = tab.minutes_since_change

    if pane.agent is None and pane.terminal is not None and not pane.terminal.get("agentIdentity"):
        sweep.without_agent.append(tab)
    elif (
        tab.state in _WAITING_STATES
        or program_state in _WAITING_STATES
        or agent.get("interrupted")
        or _DIALOG_WORDS.search(tab.detail)
        or (tab.state == _DONE_STATE and _is_asking(agent.get("lastAssistantMessage")))
    ):
        sweep.needs_person.append(tab)
    elif tab.state == _DONE_STATE and minutes is not None and minutes >= limits.idle_minutes:
        sweep.idle.append(tab)
    elif _is_known_fine(tab, limits):
        pass
    elif pane.terminal is not None and _shows_dialog(environment, tab.handle):
        sweep.needs_person.append(tab)
    else:
        sweep.unknown.append(tab)


def _is_known_fine(tab: _Tab, limits: _Limits) -> bool:
    """Finished recently without asking, or working with a change within the stale minutes."""
    minutes = tab.minutes_since_change

    return minutes is not None and (
        tab.state == _DONE_STATE or (tab.state == _WORKING_STATE and minutes < limits.stale_minutes)
    )


def _is_asking(message: object) -> bool:
    """Whether a finished turn's message asks the user anything, its question often coming first (reply rules)."""
    text = str(message or "")

    return bool(_ASKING_WORDS.search(text)) or any(mark in text for mark in _QUESTION_MARKS)


def _shows_dialog(environment: str, handle: str) -> bool:
    """Whether the terminal's rendered screen shows a confirmation dialog; a screen that cannot be read does not."""
    try:
        result = _run_orca((*_SCREEN, "--terminal", handle), environment, _SCREEN_TIMEOUT_SECONDS)
    except _ListError:
        return False
    lines = (result.get("terminal") or {}).get("tail") or []

    return bool(_DIALOG_WORDS.search("\n".join(str(line) for line in lines)))


def _make_tab(environment: str, pane: _Pane, now_milliseconds: float) -> _Tab:
    terminal = pane.terminal or {}
    agent = pane.agent or {}
    changed: object = agent.get("updatedAt") or terminal.get("lastOutputAt")
    # clock-order: shown to a person and compared with minutes they chose; a step back reads as a recent change
    minutes = (
        int((now_milliseconds - changed) // _MILLISECONDS_PER_MINUTE) if isinstance(changed, (int, float)) else None
    )
    detail = terminal.get("preview") or agent.get("lastAssistantMessage") or ""

    return _Tab(
        environment=environment,
        handle=terminal.get("handle") or agent.get("address") or "",
        title=terminal.get("title") or agent.get("title") or agent.get("conversationName") or "",
        workspace_path=terminal.get("worktreePath") or agent.get("workspace") or "",
        state=agent.get("state", ""),
        minutes_since_change=minutes,
        detail=" ".join(str(detail).split())[-_DETAIL_LIMIT:],
    )


def _make_pane_key(terminal: dict[str, Any]) -> str | None:
    tab_id, leaf_id = terminal.get("tabId"), terminal.get("leafId")

    return f"{tab_id}{_PANE_SEPARATOR}{leaf_id}" if tab_id and leaf_id else None


def _find_workspaces_without_terminal(environment: str, lists: _Lists) -> list[_Workspace]:
    open_workspaces = {terminal.get("worktreeId") for terminal in lists.terminals}

    return [
        _Workspace(
            environment=environment,
            name=worktree.get("displayName", ""),
            repository=worktree.get("repo", ""),
            path=worktree.get("path", ""),
            agents=[agent.get("conversationName") or "" for agent in worktree.get("agents") or []],
        )
        for worktree in lists.worktrees
        if not worktree.get("isArchived") and worktree.get("worktreeId") not in open_workspaces
    ]


def _format_sweep(sweep: _Sweep) -> str:
    sections = [
        ("Waiting on a person (dialog, blocked, interrupted, or asked)", _format_tabs(sweep.needs_person)),
        ("Not known to be fine (silent, not reported, or unmatched)", _format_tabs(sweep.unknown)),
        ("Finished and idle", _format_tabs(sweep.idle)),
        ("Terminals with no agent", _format_tabs(sweep.without_agent)),
        ("Workspaces with no live terminal", [_format_workspace(workspace) for workspace in sweep.without_terminal]),
        ("Could not read", sweep.unread),
    ]

    return "\n".join(
        f"{title} ({len(lines)}):\n" + "".join(f"  {line}\n" for line in lines) for title, lines in sections
    )


def _format_tabs(tabs: list[_Tab]) -> list[str]:
    return [
        f"[{tab.environment}] {tab.title} · {tab.state or '-'} · {_format_age(tab)} · {tab.handle} · "
        f"{tab.workspace_path} · {tab.detail}"
        for tab in tabs
    ]


def _format_age(tab: _Tab) -> str:
    return "?" if tab.minutes_since_change is None else f"{tab.minutes_since_change}m"


def _format_workspace(workspace: _Workspace) -> str:
    agents = f" · {', '.join(workspace.agents)}" if workspace.agents else ""

    return f"[{workspace.environment}] {workspace.repository}/{workspace.name} · {workspace.path}{agents}"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
