#!/usr/bin/env python3
"""Before a shell command, refuse a direct `orca tab create` or `orca tab close` (with or without `browser` before
them) and point to orca-browser-tabs.py, which keeps the record of the tabs a session opened.

A master that opened every link of every reply with `orca tab create` left 46 tabs open in one day, and the user asked
that no project do that again (user correction, 2026-12-27). Orca records no owner for a tab and `tab create` always
adds one, so only a session that opens its tabs through the script can reuse and close its own later, and a direct
`tab close` can close a tab the user opened and is reading. Orca's own command guide tells every session to open pages
with `tab create`, so a rule in a skill alone would not reach the sessions that never load it. A `--headless` tab is
refused too, since on this Mac Orca listed one like any other tab (checked 2026-12-27); `--help` stays allowed. The
hook reads the command words with the shared Orca reader in `orca_calls.py` (two words, so the action after
`browser tab` is read from the later words), a word known only when the line runs counting as any word, only when the line's text names orca and tab, and its own error lets the call
through with a hook error notice (`hook_failure.py`).
"""

from __future__ import annotations

import sys
from typing import Any

from hook_failure import TOOL_INPUT_KEY, Decision, FailurePolicy, make_decision, run_hook
from orca_calls import find_orca_subcommands, is_any_orca_command
from shell_command import CommandCall, expand_bare_command

_COMMAND_KEY = "command"
_ORCA_WORD = "orca"
_TAB_WORD = "tab"
_CREATE_WORD = "create"
_CLOSE_WORD = "close"
_BROWSER_WORD = "browser"
_HELP_OPTIONS = frozenset({"--help", "-h"})
_REFUSED_COMMANDS = frozenset({(_TAB_WORD, _CREATE_WORD), (_TAB_WORD, _CLOSE_WORD)})
_BROWSER_TAB_COMMANDS = frozenset({(_BROWSER_WORD, _TAB_WORD)})
_REFUSED_ACTIONS = frozenset({_CREATE_WORD, _CLOSE_WORD})
_OPTION_PREFIX = "-"
_REASON = "Orca browser tabs open and close through python3 ~/.claude/scripts/orca-browser-tabs.py (show --topic <topic> <url>..., then close --topic <topic>; close --page <id> for a tab the user asked to close), which records the tabs this session opened so it reuses them and closes only its own, and gives each page's id for the session's own browser work (--driven). A direct tab create or tab close is refused; --help stays allowed. The ux-design skill's browser-tabs reference says which pages to open."
FAILURE_POLICY = FailurePolicy.notice("browser-tab-hook")


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    command = str((hook_input.get(TOOL_INPUT_KEY) or {}).get(_COMMAND_KEY) or "")

    if _names_tab_command(command) and any(_is_refused(call) for call in expand_bare_command(command)):
        return make_decision(Decision.DENY, [_REASON])
    else:
        return None


def _names_tab_command(command: str) -> bool:
    return _ORCA_WORD in command and _TAB_WORD in command


def _is_refused(call: CommandCall) -> bool:
    readings = find_orca_subcommands(call)

    if is_any_orca_command(readings, _REFUSED_COMMANDS):
        return _HELP_OPTIONS.isdisjoint(call.argv)
    elif is_any_orca_command(readings, _BROWSER_TAB_COMMANDS):
        return _names_refused_action(call) and _HELP_OPTIONS.isdisjoint(call.argv)
    else:
        return False


def _names_refused_action(call: CommandCall) -> bool:
    """The shared reader reads two command words, so after `browser tab` any later word that is create or close, or is
    known only when the line runs, counts as the action; an option value spelled exactly create or close is refused
    too, which no Orca option takes."""
    start = call.argv.index(_TAB_WORD) if _TAB_WORD in call.argv else 1

    return any(
        word in _REFUSED_ACTIONS or index in call.dynamic_words
        for index, word in enumerate(call.argv)
        if index > start and not word.startswith(_OPTION_PREFIX)
    )


if __name__ == "__main__":
    sys.exit(main())
