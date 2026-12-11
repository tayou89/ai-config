"""What a tool call names: the files it writes and the commands its shell line runs, for the hooks that judge calls.

The skill gate, the notes-place hook, and the report check read these, so they
agree on which tools write files and which run shell lines. Codex's apply_patch
tool writes the files its patch names, placed in the call's folder.
"""

from __future__ import annotations

import os
from typing import Any

from command_reading import join_cwd, join_folder
from patch_files import PATCH_TOOL, PatchFile, read_patch
from shell_command import CommandCall, expand_shell_command, join_directory
from skill_gate_records import get_config_directory

FILE_PATH_KEYS = {"Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
TERMINAL_TOOL = "mcp__terminal__run_in_terminal"
SHELL_TOOLS = frozenset({"Bash", "Monitor", TERMINAL_TOOL})
COMMAND_KEY = "command"
_TAB_KEY = "tab_id"
_TAB_FOLDER_KEY = "cwd"


def list_line_calls(command: str, cwd: str | None) -> list[CommandCall]:
    """The calls the command line makes itself, not what a script file on disk runs; a line too large raises."""
    return [call for call in expand_shell_command(command, cwd, get_config_directory()) if not call.is_from_script_file]


def read_call_folder(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> str | None:
    """The folder a shell call runs in: a new terminal tab's `cwd` placed in the session's folder, and none for an
    existing tab, which may have moved; the folder guard and the reader of its old gaps share this, since the reader
    once placed a tab's call in the session's folder (review, 2026-12-11)."""
    tab_folder = tool_input.get(_TAB_FOLDER_KEY)
    is_terminal = tool_name == TERMINAL_TOOL

    if cwd is None or (is_terminal and tool_input.get(_TAB_KEY)):
        return None
    elif is_terminal and isinstance(tab_folder, str) and tab_folder:
        return join_directory(cwd, tab_folder)
    else:
        return cwd


def list_written_files(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """Every file the call writes, deletes, or moves, each placed in the folder its call runs in. A patch Codex would
    refuse, or one the checks cannot read, raises PatchError, and a line too large raises as `list_line_calls`
    says."""
    file_path = tool_input.get(FILE_PATH_KEYS.get(tool_name, ""))

    if isinstance(file_path, str) and file_path:
        return [os.path.expanduser(file_path)]
    elif tool_name == PATCH_TOOL:
        return [
            join_folder(cwd, path) for patch_file in read_tool_patch(tool_input) for path in patch_file.list_paths()
        ]
    elif tool_name in SHELL_TOOLS:
        return [
            join_cwd(call, path)
            for call in list_line_calls(read_command(tool_input), cwd)
            for path in call.list_written_files()
        ]
    else:
        return []


def list_patch_results(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """The files a patch leaves written, from the patch tool or the patch programs a shell line runs, each placed in
    the folder its call runs in; a deleted file and a moved file's old place leave none. It raises as
    `list_written_files` does."""
    if tool_name == PATCH_TOOL:
        return _place_patch_results(read_tool_patch(tool_input), cwd)
    elif tool_name in SHELL_TOOLS:
        calls = list_line_calls(read_command(tool_input), cwd)

        return [path for call in calls for path in _place_patch_results(call.read_patch_files(), call.cwd)]
    else:
        return []


def read_tool_patch(tool_input: dict[str, Any]) -> list[PatchFile]:
    """The files the patch tool's call changes, raising PatchError as `read_patch` does."""
    return read_patch(read_command(tool_input))


def read_command(tool_input: dict[str, Any]) -> str:
    """The text a shell tool runs, or the patch the patch tool applies, which Codex sends under the same key."""
    return str(tool_input.get(COMMAND_KEY) or "")


def _place_patch_results(patch_files: list[PatchFile], folder: str | None) -> list[str]:
    return [join_folder(folder, path) for path in (patch_file.result_path for patch_file in patch_files) if path]
