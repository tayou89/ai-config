#!/usr/bin/env python3
"""Hook that keeps the content of secret files out of the conversation record.

Claude Code saves everything a tool reads in the session's transcript, reads made from Code Mode scripts included, and
attaches recently read files again after compaction, so an app's connection keys stayed in the record five times on
2026-11-30 although each session meant to hide them (plan v2, checked with fake values on Claude Code 2.1.332). In
every permission mode this hook therefore refuses, before the call (PreToolUse), a read that would show a secret file:

  - Read, Edit, NotebookEdit, and LSP on a secret file, and Write over an existing one
  - Grep in a secret file or inside a credential folder the store list gives whole
  - shell commands whose programs would show a secret file, read through the shared command reader with the calls
    a package runner starts or ssh runs, and commands that print stored credentials; the same check runs before the
    shell commands a skill runs as it loads (PreSkillShellCommand, Claude Code 2.1.332 or later), which no
    PreToolUse hook sees
  - connector (MCP) calls whose input names a secret file by an absolute, `~/`, `$HOME/`, or `file://` path, or
    by any path under a field named for one

secret_reads.py decides what is secret: the listed credential stores, credential file names, and a settings file's
own content. The refusal points to masked-read.py, which shows a file's layout with every value it cannot show safely
hidden. After a successful call (PostToolUse) it replaces secret values in the result before the record keeps it,
leaving the result's shape as it is, since Claude Code drops a replacement of another shape and keeps the original; a
masking error hides every text field instead. No hook can replace a failed call's output, which the record keeps as
it was, also for a call made inside a Code Mode script (checked 2026-12-01), and a hook that cannot start lets the
call through, so the settings also refuse reading the Orca connection files directly.

It also refuses a write that would put masking marks a file does not hold now (Write, Edit, NotebookEdit, Codex's
apply_patch, and shell lines that write `echo` or `printf` words, a program's fed text, or a patch to a file): inside
a Code Mode script the masked result is the value the script gets, so a script that rewrote a file it had read saved a
regular expression as a mark (2026-12-01). Edit, and edit() in a script, work on the file itself and change its other
lines safely. A patch shows nothing of the files it changes, so it gets no read refusal.

A shell line that runs a credential file or a secret-looking variable's value as code is refused with the shared
parser's own fixed reason, which names neither the file nor the value and points to the program's own option for
loading such a file (plan-secret-mask-v2, 2026-12-01). Any other call this hook cannot finish judging is refused
(FAILURE_POLICY, and the settings entry blocks on failure), naming
only the error's kind, since its message may quote what it read; README "Hooks" says how to recover from a terminal
when the hook itself breaks.
"""

from __future__ import annotations

import os
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Any

from command_calls import INNER_DEPTH, add_inner_calls, expand_calls, expand_command
from command_reading import join_cwd, join_folder
from hook_failure import (
    OUTPUT_KEY,
    TOOL_INPUT_KEY,
    TOOL_NAME_KEY,
    Decision,
    FailurePolicy,
    make_decision,
    run_hook,
)
from patch_files import PATCH_TOOL, PatchFile, PatchFileKind
from secret_paths import clear_resolved_stores
from secret_reads import (
    list_certain_secrets,
    list_known_values,
    list_secret_reads,
    read_file_url_path,
)
from secret_text import (
    MASK_MARK_PATTERN,
    hide_text_fields,
    is_config_name,
    mask_tool_response,
    split_key,
)
from secret_walks import FolderRead, GlobFilter, clear_walks, list_walked_secrets
from shell_command import PIPE_TEXT_COMMANDS, CommandCall, SecretCodeError
from tool_calls import FILE_PATH_KEYS, SHELL_TOOLS, read_command, read_tool_patch

_HOOK_NAME = "secret-read-guard-hook"
_EVENT_KEY = "hook_event_name"
_OUTPUT_EVENT_KEY = "hookEventName"
_POST_TOOL_USE = "PostToolUse"
_CWD_KEY = "cwd"
_TOOL_RESPONSE_KEY = "tool_response"
_UPDATED_OUTPUT_KEY = "updatedToolOutput"
_READ_TOOL = "Read"
_WRITE_TOOL = "Write"
_EDIT_TOOL = "Edit"
_NOTEBOOK_TOOL = "NotebookEdit"
_GREP_TOOL = "Grep"
_PATH_KEY = "path"
_OUTPUT_MODE_KEY = "output_mode"
_GLOB_KEY = "glob"
_FILES_MODE = "files_with_matches"
_COUNT_MODE = "count"
_NAMES_ONLY_MODES = frozenset({_FILES_MODE, _COUNT_MODE})
# The Grep tool skips these version-control folders before the call's own globs, which a later glob such as "*"
# overrides (checked with the Grep tool on this Mac, 2026-12-29)
_GREP_SKIPPED_FOLDERS = (".git", ".svn", ".hg", ".bzr", ".jj", ".sl")
# Spaces, and commas outside braces, separate the Grep tool's globs, and "!" before one skips what it matches (the
# tool's own description in Claude Code 2.1.357, and its answers on this Mac, 2026-12-29)
_GREP_GLOB_SEPARATOR_PATTERN = re.compile(r"\s+|,(?![^{}]*\})")
_GREP_GLOB_NEGATION = "!"
_READ_PATH_KEYS = {**FILE_PATH_KEYS, _READ_TOOL: "file_path", "LSP": "filePath"}
_CONNECTOR_PREFIX = "mcp__"
_PATH_STARTS = ("/", "~/")
_HOME_VARIABLE_PATTERN = re.compile(r"\$(?:HOME\b|\{HOME\})")
_HOME_FOLDER = "~"
_PATH_FIELD_WORDS = frozenset({"path", "paths", "file", "files", "filename", "filepath", "dir", "directory", "folder"})
_REFUSAL_START = "The secret read guard refused this call, since it would show a secret:"
_REFUSAL_ADVICE = (
    "Claude Code keeps whatever a tool reads in the conversation record and attaches recently read files again after "
    "compaction, so this is refused in every permission mode. To see such a file's layout with its values hidden, run "
    "`python3 ~/.claude/scripts/masked-read.py <path>`; to use a value, hand the file to the program that needs it "
    "(such as an --env-file option) instead of printing it."
)
_FAILURE_REASON = (
    "The secret read guard could not finish judging this call ({error}), so it refuses it rather than let a secret "
    "through. Retry it; if it keeps failing, tell the user."
)
_NESTING_START = "The secret read guard refused this call, since it holds commands it does not read:"
_NESTING_REASON = (
    f"commands nested more than {INNER_DEPTH} levels deep in ssh and package runners such as npx, so a secret one of "
    "them shows would pass unseen; run the inner command with fewer levels around it"
)
_MASKING_FAILURE_NOTICE = "[hidden: the secret masking hook failed on this result]"
_MARK_PATTERN = re.compile(f"{MASK_MARK_PATTERN.pattern}|{re.escape(_MASKING_FAILURE_NOTICE)}")
_NEW_TEXT_KEYS = {_WRITE_TOOL: "content", _EDIT_TOOL: "new_string", _NOTEBOOK_TOOL: "new_source"}
_OLD_TEXT_KEY = "old_string"
_TEXT_ENCODING = "utf-8"
_DECODE_ERRORS = "replace"
_MARK_WRITE_START = (
    "The secret read guard refused this write, since it would put masking marks in place of a file's own text:"
)
_MARK_WRITE_ADVICE = (
    "Tool results in this session come back with secret-looking values masked, also the text a Code Mode script reads "
    "with file() or a shell command, so writing a read result back replaces those values with the marks. Change only "
    "the text you mean with Edit, or edit() in a script, which work on the file itself; to write about a mark, describe "
    "it rather than copy it."
)
FAILURE_POLICY = FailurePolicy.blocking_by_error_kind(_HOOK_NAME, Decision.DENY, _FAILURE_REASON)


def main() -> int:
    return run_hook(make_output, FAILURE_POLICY)


def make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    """Judge a call before it runs and mask its result after; a result with nothing to mask gets no answer."""
    if hook_input.get(_EVENT_KEY) == _POST_TOOL_USE:
        return _make_masked_output(hook_input)
    else:
        return _make_refusal(hook_input)


def _make_refusal(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return _judge_call(hook_input)
    except SecretCodeError as error:
        return make_decision(Decision.DENY, [str(error)])


def _judge_call(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    """Each call is judged afresh: the store list and the folder walks one judgment keeps are cleared first."""
    clear_resolved_stores()
    clear_walks()
    tool_name = str(hook_input[TOOL_NAME_KEY])
    tool_input = hook_input[TOOL_INPUT_KEY]
    cwd = hook_input.get(_CWD_KEY)
    reads = _list_secret_reads(tool_name, tool_input, cwd)
    mark_writes = _list_mark_writes(tool_name, tool_input, cwd)

    if reads == [_NESTING_REASON]:
        return make_decision(Decision.DENY, [_NESTING_START, _NESTING_REASON])
    elif reads:
        return make_decision(Decision.DENY, [_REFUSAL_START, *reads, _REFUSAL_ADVICE])
    elif mark_writes:
        return make_decision(Decision.DENY, [_MARK_WRITE_START, *mark_writes, _MARK_WRITE_ADVICE])
    else:
        return None


def _list_secret_reads(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """The connector check comes last, since the terminal connector runs shell commands and is read as one."""
    if tool_name in SHELL_TOOLS:
        return _list_shell_reads(read_command(tool_input), cwd)
    elif tool_name in _READ_PATH_KEYS:
        return _list_file_tool_reads(tool_name, tool_input, cwd)
    elif tool_name == _GREP_TOOL:
        return _list_grep_reads(tool_input, cwd)
    elif tool_name.startswith(_CONNECTOR_PREFIX):
        return _describe_secrets(list(_list_input_paths(tool_input)), cwd)
    else:
        return []


def _list_shell_reads(command: str, cwd: str | None) -> list[str]:
    """The secrets a shell line shows, and the commands it nests too deep to read: the guard refuses those rather
    than pass a read it did not see, as the shell guard does for Codex (review of plan v1, 2026-12-17, after a loop's
    names handed through four levels of `ssh` to `xargs cat` passed)."""
    expanded = add_inner_calls(expand_command(command, cwd))
    nesting = [] if expanded.is_complete else [_NESTING_REASON]

    return [*list_secret_reads(expanded.calls), *nesting]


def _list_file_tool_reads(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """Write shows nothing of a file it creates, since its content is the call's own."""
    path = str(tool_input.get(_READ_PATH_KEYS[tool_name]) or "")
    is_new = tool_name == _WRITE_TOOL and not os.path.lexists(os.path.join(cwd or "", os.path.expanduser(path)))

    return _describe_secrets([path], cwd) if path and not is_new else []


def _list_grep_reads(tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """The Grep tool runs ripgrep: a search that prints lines reads every file under a folder it gets, hidden ones
    included and the ones Git's ignore rules list left out, unless its glob keeps them, which overrides those rules
    for the paths it matches (checked on this Mac, 2026-12-29); the modes that print names or counts show no
    content. A mode this hook does not know counts as printing lines, and a file type keeps every file, since its
    table is ripgrep's own."""
    path = str(tool_input.get(_PATH_KEY) or cwd or os.getcwd())
    mode = str(tool_input.get(_OUTPUT_MODE_KEY) or _FILES_MODE)
    skipped = tuple((name, False) for name in _GREP_SKIPPED_FOLDERS)
    globs = _read_grep_globs(str(tool_input.get(_GLOB_KEY) or ""))
    full_path = os.path.join(cwd or "", os.path.expanduser(path))
    read = FolderRead(
        folders=(path,),
        reads_hidden=True,
        follows_ignore_files=True,
        follows_links=False,
        max_depth=None,
        path_filter=GlobFilter((*skipped, *globs)),
    )
    walks = mode not in _NAMES_ONLY_MODES and os.path.isdir(full_path)

    return [*_describe_secrets([path], cwd), *(list_walked_secrets(read, cwd) if walks else [])]


def _read_grep_globs(text: str) -> tuple[tuple[str, bool], ...]:
    """Each glob the Grep tool's glob text gives, with whether it keeps what it matches."""
    globs = [glob for glob in _GREP_GLOB_SEPARATOR_PATTERN.split(text) if glob]

    return tuple(
        (glob.removeprefix(_GREP_GLOB_NEGATION), not glob.startswith(_GREP_GLOB_NEGATION))
        for glob in globs
        if glob != _GREP_GLOB_NEGATION
    )


def _describe_secrets(paths: list[str], cwd: str | None) -> list[str]:
    return [finding.describe() for finding in list_certain_secrets(paths, cwd, True)]


def _list_input_paths(value: Any, key: str = "") -> Iterator[str]:
    """Every string in a connector's input that is an absolute, `~/`, `$HOME/`, or `file://` path, and any string
    under a field named for a path, which a connector may take from the folder it runs in (review of the code,
    2026-12-01)."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _list_input_paths(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from _list_input_paths(item, key)
    elif isinstance(value, str):
        path = read_file_url_path(value) or _HOME_VARIABLE_PATTERN.sub(_HOME_FOLDER, value, count=1)
        parts = split_key(key)
        is_path_field = bool(parts) and parts[-1] in _PATH_FIELD_WORDS

        yield from ([path] if path.startswith(_PATH_STARTS) or (is_path_field and path) else [])


def _list_mark_writes(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """Writes that would put masking marks a file does not hold now: a read result written back loses the values the
    masking replaced, and inside a Code Mode script the masked result is the value the script gets, so a script that
    rewrote a file it had read saved a regular expression as a mark (2026-12-01)."""
    if tool_name in SHELL_TOOLS:
        return [line for call in expand_calls(tool_name, tool_input, cwd) for line in _describe_shell_marks(call)]
    elif tool_name == PATCH_TOOL:
        return _describe_patch_marks(read_tool_patch(tool_input), cwd)
    elif tool_name in _NEW_TEXT_KEYS:
        return _describe_tool_marks(tool_name, tool_input, cwd)
    else:
        return []


def _describe_tool_marks(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[str]:
    """The replaced text is read only when the new text holds a mark."""
    path = str(tool_input.get(FILE_PATH_KEYS[tool_name]) or "")
    marks = Counter(_MARK_PATTERN.findall(str(tool_input.get(_NEW_TEXT_KEYS[tool_name]) or "")))
    replaced = (
        Counter(_MARK_PATTERN.findall(_read_replaced_text(tool_name, tool_input, path, cwd))) if marks else Counter()
    )
    count = sum((marks - replaced).values())

    return [_describe_mark_write(path, count)] if count else []


def _read_replaced_text(tool_name: str, tool_input: dict[str, Any], path: str, cwd: str | None) -> str:
    """What the new text replaces: an edit's old text, or the whole file as it is now."""
    if tool_name == _EDIT_TOOL:
        return str(tool_input.get(_OLD_TEXT_KEY) or "")
    else:
        return _read_current_text(path, cwd)


def _describe_shell_marks(call: CommandCall) -> list[str]:
    patch_files = call.read_patch_files()

    if patch_files:
        return _describe_patch_marks(patch_files, call.cwd)
    else:
        return _describe_line_text_marks(call)


def _describe_line_text_marks(call: CommandCall) -> list[str]:
    """The text a call writes from its own line: `echo` and `printf` words, and text fed to the program's input; other
    programs' words are patterns or code, such as a search for the marks, and pass."""
    program = os.path.basename(call.argv[0]) if call.argv else ""
    texts = [*(call.argv[1:] if program in PIPE_TEXT_COMMANDS else []), *call.stdin_texts]
    count = sum(len(_MARK_PATTERN.findall(text)) for text in texts)
    paths = [join_cwd(call, path) for path in call.list_written_files()]

    return [_describe_mark_write(path, count) for path in paths] if count else []


def _describe_patch_marks(patch_files: list[PatchFile], folder: str | None) -> list[str]:
    """A patch's added lines against the text they replace: an update's removed and context lines, or the whole file an
    added file overwrites; a deleted file gets none."""
    counts = [(patch_file, _count_new_patch_marks(patch_file, folder)) for patch_file in patch_files]

    return [
        _describe_mark_write(join_folder(folder, patch_file.result_path or patch_file.path), count)
        for patch_file, count in counts
        if count
    ]


def _count_new_patch_marks(patch_file: PatchFile, folder: str | None) -> int:
    """The replaced text is read only when the added lines hold a mark."""
    marks = _count_marks(patch_file.added_lines)
    replaced = _count_marks(_list_patch_replaced_lines(patch_file, folder)) if marks else Counter()

    return sum((marks - replaced).values())


def _list_patch_replaced_lines(patch_file: PatchFile, folder: str | None) -> list[str]:
    if patch_file.kind == PatchFileKind.ADD:
        return _read_current_text(join_folder(folder, patch_file.path), None).splitlines()
    else:
        return list(patch_file.removed_lines)


def _count_marks(lines: Iterable[str]) -> Counter[str]:
    return Counter(mark for line in lines for mark in _MARK_PATTERN.findall(line))


def _read_current_text(path: str, cwd: str | None) -> str:
    """A new file holds no marks; a file that cannot be read raises, so the call is refused rather than judged."""
    try:
        full_path = os.path.join(cwd or "", os.path.expanduser(path))

        with open(full_path, encoding=_TEXT_ENCODING, errors=_DECODE_ERRORS) as current:
            return current.read()
    except FileNotFoundError:
        return ""


def _describe_mark_write(path: str, count: int) -> str:
    return f"{path} would get {count} masking mark(s) it does not hold now"


def _make_masked_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    response = hook_input.get(_TOOL_RESPONSE_KEY)
    masked = _mask_response(response, _reads_settings_file(hook_input))

    if masked != response:
        return {OUTPUT_KEY: {_OUTPUT_EVENT_KEY: _POST_TOOL_USE, _UPDATED_OUTPUT_KEY: masked}}
    else:
        return None


def _mask_response(response: Any, literal: bool) -> Any:
    """A masking error hides every text field rather than let the record keep the result as it is (plan v2); only the
    error's kind is reported, since its message may quote the text."""
    try:
        return mask_tool_response(response, list_known_values(), literal)
    except Exception as error:
        print(f"{_HOOK_NAME}: {type(error).__name__}", file=sys.stderr)
        return hide_text_fields(response, _MASKING_FAILURE_NOTICE)


def _reads_settings_file(hook_input: dict[str, Any]) -> bool:
    """A settings file read whole is judged by its fields' names alone, as `NAME=value` lines are."""
    tool_input = hook_input.get(TOOL_INPUT_KEY)
    path = tool_input.get(_READ_PATH_KEYS[_READ_TOOL]) if isinstance(tool_input, dict) else None

    return hook_input.get(TOOL_NAME_KEY) == _READ_TOOL and isinstance(path, str) and is_config_name(path)


if __name__ == "__main__":
    sys.exit(main())
