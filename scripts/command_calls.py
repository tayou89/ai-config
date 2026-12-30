"""The calls a shell tool call may run, read the way the guards judge them: the command line's own calls, and those a
package runner starts or ssh runs on another machine, read as calls of their own.

Moved from bypass-guard-hook.py so the bypass guard and the secret read guard judge the same calls.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
import shlex
from collections.abc import Sequence
from typing import Any

from command_reading import (
    CODE_INTERPRETERS,
    INLINE_CODE_LETTERS,
    INLINE_CODE_LONG_OPTIONS,
    REMOTE_ORIGIN_PREFIX,
    VALUE_SEPARATOR,
    is_hidden,
    is_remote,
    is_short_option,
    is_unplaced_path,
    join_cwd,
    may_hand_gh_over,
    read_interpreter,
    read_program,
)
from remote_hosts import SSH_PROGRAM, read_ssh_host
from shell_command import (
    OPTION_END,
    OPTION_PREFIX,
    ORIGIN_SEPARATOR,
    RUNNER_ORIGIN_PREFIX,
    CommandCall,
    expand_bare_command,
    expand_shell_command,
    join_readings,
    list_snapshot_definitions,
    split_ssh_command,
)
from skill_gate_records import get_config_directory
from tool_calls import SHELL_TOOLS, read_command

_WINDOWS_PROGRAM_SUFFIX = ".exe"
INNER_DEPTH = 3
_UV_RUN_VALUE_OPTIONS = frozenset(
    {
        "--allow-insecure-host",
        "--cache-dir",
        "--color",
        "--config-file",
        "--config-setting",
        "--config-settings-package",
        "--default-index",
        "--directory",
        "--env-file",
        "--exclude-newer",
        "--exclude-newer-package",
        "--extra",
        "--extra-index-url",
        "--find-links",
        "--fork-strategy",
        "--group",
        "--index",
        "--index-strategy",
        "--index-url",
        "--keyring-provider",
        "--link-mode",
        "--no-binary-package",
        "--no-build-isolation-package",
        "--no-build-package",
        "--no-editable-package",
        "--no-extra",
        "--no-group",
        "--no-sources-package",
        "--only-group",
        "--package",
        "--prerelease",
        "--prerelease-package",
        "--project",
        "--python",
        "--python-platform",
        "--refresh-package",
        "--reinstall-package",
        "--resolution",
        "--upgrade-group",
        "--upgrade-package",
        "--with",
        "--with-editable",
        "--with-requirements",
        "-C",
        "-P",
        "-f",
        "-i",
        "-p",
        "-w",
    }
)
_UV_TOOL_RUN_VALUE_OPTIONS = frozenset(
    {
        "--allow-insecure-host",
        "--build-constraints",
        "--cache-dir",
        "--color",
        "--config-file",
        "--config-setting",
        "--config-settings-package",
        "--constraints",
        "--default-index",
        "--directory",
        "--env-file",
        "--exclude-newer",
        "--exclude-newer-package",
        "--extra-index-url",
        "--find-links",
        "--fork-strategy",
        "--from",
        "--index",
        "--index-strategy",
        "--index-url",
        "--keyring-provider",
        "--link-mode",
        "--no-binary-package",
        "--no-build-isolation-package",
        "--no-build-package",
        "--no-sources-package",
        "--overrides",
        "--prerelease",
        "--prerelease-package",
        "--project",
        "--python",
        "--python-platform",
        "--refresh-package",
        "--reinstall-package",
        "--resolution",
        "--torch-backend",
        "--upgrade-group",
        "--upgrade-package",
        "--with",
        "--with-editable",
        "--with-requirements",
        "-C",
        "-P",
        "-b",
        "-c",
        "-f",
        "-i",
        "-p",
        "-w",
    }
)
_UV_GLOBAL_VALUE_OPTIONS = frozenset(
    {"--cache-dir", "--color", "--allow-insecure-host", "--directory", "--project", "--config-file"}
)
_UV_ALL_VALUE_OPTIONS = _UV_RUN_VALUE_OPTIONS | _UV_TOOL_RUN_VALUE_OPTIONS | _UV_GLOBAL_VALUE_OPTIONS
_UV_PROGRAM = "uv"
_UVX_PROGRAM = "uvx"
_UV_PROGRAMS = frozenset({_UV_PROGRAM, _UVX_PROGRAM})
_UV_RUN = (_UV_PROGRAM, "run")
_UV_MODULE_OPTIONS = frozenset({"-m", "--module"})
_UV_DIRECTORY_OPTION = "--directory"
_UV_COMMAND_WORDS = frozenset({"run", "tool"})
_STDIN_OPERAND = "-"
_CONDA_VALUE_OPTIONS = frozenset({"-n", "--name", "-p", "--prefix", "--cwd"})
_PACKAGE_FETCH_VALUE_OPTIONS = frozenset({"-p", "--package"})
_PACKAGE_RUNNERS: dict[tuple[str, ...], frozenset[str]] = {
    _UV_RUN: _UV_RUN_VALUE_OPTIONS,
    ("uv", "tool", "run"): _UV_TOOL_RUN_VALUE_OPTIONS,
    (_UVX_PROGRAM,): _UV_TOOL_RUN_VALUE_OPTIONS,
    ("poetry", "run"): frozenset({"-C", "--directory", "-P", "--project"}),
    ("pipenv", "run"): frozenset(),
    ("pdm", "run"): frozenset({"-p", "--project"}),
    ("hatch", "run"): frozenset(),
    ("rye", "run"): frozenset(),
    ("conda", "run"): _CONDA_VALUE_OPTIONS,
    ("mamba", "run"): _CONDA_VALUE_OPTIONS,
    ("micromamba", "run"): _CONDA_VALUE_OPTIONS,
    ("npx",): _PACKAGE_FETCH_VALUE_OPTIONS,
    ("npm", "exec"): _PACKAGE_FETCH_VALUE_OPTIONS | frozenset({"-w", "--workspace"}),
    ("pnpm", "exec"): frozenset({"-C", "--dir", "--filter", "-F"}),
    ("pnpm", "dlx"): frozenset({"--package"}),
    ("yarn", "exec"): frozenset(),
    ("yarn", "dlx"): _PACKAGE_FETCH_VALUE_OPTIONS,
    ("bunx",): _PACKAGE_FETCH_VALUE_OPTIONS,
    ("bun", "x"): _PACKAGE_FETCH_VALUE_OPTIONS,
    ("mise", "exec"): frozenset(),
    ("mise", "x"): frozenset(),
}
_SEPARATED_RUNNERS = frozenset({("mise", "exec"), ("mise", "x")})
_UV_SCRIPT_OPTIONS = frozenset({"-s", "--script", "--gui-script"})
_PYTHON_SCRIPT_SUFFIXES = (".py", ".pyw")
PYTHON_PROGRAM = "python"
MODULE_OPTION = "-m"
_STDIN_SCRIPT_WORDS = frozenset({"-", "-s"})
_SHELL_CODE_LETTERS = frozenset("c")
_PROGRAM_READER_VALUE_OPTIONS = frozenset({"-o", "-O", "--rcfile", "--init-file", "-W", "-X"})
_INPUT_PROGRAM_READERS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "fish", "powershell", "pwsh", "cmd", *CODE_INTERPRETERS}
)
_CODE_SOURCE_OPTIONS = frozenset({"-c", "-e", "-E", "-m", "-p", "-r", "--eval", "--print"})
URL_PATTERN = re.compile(r"https?://[^\s\"'<>\x60)\]]+", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class ExpandedCalls:
    """The calls a tool call may run, and whether the commands they start were read to the end, since the reading
    stops a few levels deep and a check that must not pass what it could not read refuses then (review of plan v1,
    2026-12-06)."""

    calls: list[CommandCall]
    is_complete: bool


def expand_calls(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[CommandCall]:
    """The calls of every shell snapshot's reading joined, as `join_readings` sets, so this and the checks that count
    runs per reading read a line alike (review of the code, 2026-12-31)."""
    return join_readings(list_snapshot_readings(tool_name, tool_input, cwd))


def expand_command(command: str, cwd: str | None) -> list[CommandCall]:
    return expand_shell_command(command, cwd, get_config_directory())


def list_snapshot_readings(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[list[CommandCall]]:
    """The calls a tool call may run as each shell snapshot's shell alone would run it, for a check that counts the
    runs a line makes, since the calls of every reading together hold a run for each different definition a name has
    (review of plan-shell-snapshot-choice v1, 2026-12-31); a tool that runs no shell has one reading with no calls."""
    config_directory = get_config_directory()

    if tool_name in SHELL_TOOLS:
        command = read_command(tool_input)

        return [
            add_inner_calls(expand_shell_command(command, cwd, config_directory, definitions=definitions)).calls
            for definitions in list_snapshot_definitions(config_directory)
        ]
    else:
        return [[]]


def add_inner_calls(calls: list[CommandCall]) -> ExpandedCalls:
    """The calls with the commands a package runner starts and those ssh runs on the other machine, read like local
    ones so they meet the same checks, a few levels deep; the nesting check asks about anything deeper (user decision
    and review of the code, 2026-11-30)."""
    found = list(calls)
    pending = calls

    for _ in range(INNER_DEPTH):
        pending = [inner for call in pending for inner in _list_inner_calls(call)]
        found.extend(pending)
    return ExpandedCalls(found, not any(_list_inner_calls(call) for call in pending))


def _list_inner_calls(call: CommandCall) -> list[CommandCall]:
    """The calls a package runner starts and those ssh runs on the other machine, each given the text fed to the
    runner or to ssh, which the command it starts reads, as `uv run --script -` runs the script fed to it (review
    of the code, 2026-11-30)."""
    runner_words = read_runner_words(call)
    runner_calls = _expand_runner_command(shlex.join(runner_words), call) if runner_words else []
    remote_calls = [inner for text in list_remote_texts(call) for inner in expand_bare_command(text)]
    runner_label = f"{RUNNER_ORIGIN_PREFIX}{read_program(call)}"
    remote_label = f"{REMOTE_ORIGIN_PREFIX}{_read_remote_host(call)}"

    return [
        *(_mark_origin(_give_input(inner, call), call, runner_label) for inner in runner_calls),
        *(_mark_origin(_give_input(inner, call), call, remote_label) for inner in remote_calls),
    ]


def _give_input(inner: CommandCall, outer: CommandCall) -> CommandCall:
    """The texts the outer call gets reach the command it starts, with what is known about them, so a check that needs
    the exact text sees when they are only close to what the command reads (review of the code, 2026-12-01). A file
    the outer call's input comes from stays the outer call's own: the shell opens it in the outer call's folder, and
    listing it again on the inner call would place it in the inner one's and report it twice, so it only makes the
    inner call's texts approximate. An outer call read again, as a loop's later round, starts the same command again,
    so its inner calls are read again too (review of plan-shell-snapshot-choice v1, 2026-12-31)."""
    return dataclasses.replace(
        inner,
        stdin_texts=[*outer.stdin_texts, *inner.stdin_texts],
        hides_stdin=inner.hides_stdin or outer.hides_stdin,
        approximates_stdin=inner.approximates_stdin or outer.approximates_stdin or bool(outer.input_files),
        rereads_text=inner.rereads_text or outer.rereads_text,
    )


def read_runner_words(call: CommandCall) -> list[str]:
    """The command a package runner starts, after the runner's own options and the values they take; a runner that
    names its tools first takes the words after `--` (review of the code, 2026-11-30)."""
    argv = _read_command_words(call)
    runner = next((prefix for prefix in _PACKAGE_RUNNERS if tuple(argv[: len(prefix)]) == prefix), ())
    words = argv[len(runner) :]

    if not runner:
        return []
    elif runner in _SEPARATED_RUNNERS and OPTION_END in words:
        return words[words.index(OPTION_END) + 1 :]
    else:
        rest = _skip_runner_options(words, _PACKAGE_RUNNERS[runner])

        return _read_uv_run_command(words, rest) if runner == _UV_RUN else rest


def hands_gh_over(call: CommandCall, line: Sequence[CommandCall]) -> bool:
    """Whether a call may start gh where no gh check reads it, as `may_hand_gh_over` judges; a package runner's
    command is read as a call of its own, so it is left out here."""
    return may_hand_gh_over(call, line) and not read_runner_words(call)


def _read_command_words(call: CommandCall) -> list[str]:
    """The program's name and its words, without uv's global options before its command, since `uv --directory x
    run` runs as `uv run` does (`uv help`, uv 0.12.19, read 2026-11-30)."""
    words = [read_program(call), *call.argv[1:]] if call.argv else []

    if words[:1] == [_UV_PROGRAM]:
        return [_UV_PROGRAM, *_skip_runner_options(words[1:], _UV_GLOBAL_VALUE_OPTIONS)]
    else:
        return words


def _read_uv_run_command(words: Sequence[str], rest: Sequence[str]) -> list[str]:
    """What `uv run` starts: `python -m` with the module `--module` names, Python with a script it names, or the
    command itself (`uv help run`, uv 0.12.19, read 2026-11-30)."""
    options = words[: len(words) - len(rest)]

    if any(option in _UV_MODULE_OPTIONS for option in options):
        return [PYTHON_PROGRAM, MODULE_OPTION, *rest]
    elif _names_python_script(options, rest):
        return [PYTHON_PROGRAM, *rest]
    else:
        return list(rest)


def _names_python_script(options: Sequence[str], rest: Sequence[str]) -> bool:
    """Whether `uv run` hands its first word to Python: a file ending in .py, a web address, `-` for the script it
    is fed, or any path after --script or --gui-script, which it does not run as a program (`uv help run`, uv
    0.12.19, read 2026-11-30)."""
    first = rest[0] if rest else ""

    return (
        any(option in _UV_SCRIPT_OPTIONS for option in options)
        or first == _STDIN_OPERAND
        or first.endswith(_PYTHON_SCRIPT_SUFFIXES)
        or URL_PATTERN.match(first) is not None
    )


def _skip_runner_options(words: Sequence[str], value_options: frozenset[str]) -> list[str]:
    """The words after a runner's options and their values; a lone `-` names the input, not an option."""
    index = 0

    while (
        index < len(words)
        and words[index].startswith(OPTION_PREFIX)
        and words[index] not in (OPTION_END, _STDIN_OPERAND)
    ):
        index += 2 if words[index] in value_options else 1
    return list(words[index + 1 :] if words[index : index + 1] == [OPTION_END] else words[index:])


def _expand_runner_command(command: str, runner: CommandCall) -> list[CommandCall]:
    """A runner starts its command in its own folder here, or in the one uv's `--directory` names, and on the other
    machine when ssh runs the runner."""
    if is_remote(runner):
        return expand_bare_command(command)
    else:
        return expand_command(command, _read_runner_folder(runner))


def _read_runner_folder(runner: CommandCall) -> str | None:
    """The folder `--directory` names before uv's or uvx's command starts its program (`uv help`, `uvx --help`, uv
    0.12.19, read 2026-11-30), unknown when only the run decides it, or the runner's own folder."""
    folder = _read_uv_directory(runner.argv[1:]) if read_program(runner) in _UV_PROGRAMS else ""
    path = join_cwd(runner, folder)

    if not folder:
        return runner.cwd
    elif is_hidden(folder) or is_unplaced_path(path):
        return None
    else:
        return path


def _read_uv_directory(words: Sequence[str]) -> str:
    folder = ""
    index = 0

    while index < len(words) and words[index] != OPTION_END:
        option, separator, value = words[index].partition(VALUE_SEPARATOR)

        if option == _UV_DIRECTORY_OPTION:
            folder = value if separator else (words[index + 1] if index + 1 < len(words) else "")
            index += 1 if separator else 2
        elif words[index].startswith(OPTION_PREFIX) and words[index] != _STDIN_OPERAND:
            index += 2 if words[index] in _UV_ALL_VALUE_OPTIONS else 1
        elif words[index] in _UV_COMMAND_WORDS:
            index += 1
        else:
            break
    return folder


def _mark_origin(call: CommandCall, parent: CommandCall, label: str) -> CommandCall:
    parts = [part for part in (parent.origin, label, call.origin) if part]

    return dataclasses.replace(call, origin=ORIGIN_SEPARATOR.join(parts))


def list_remote_texts(call: CommandCall) -> list[str]:
    """What ssh runs on the other machine: its words after the destination, joined as ssh joins them, and the text
    fed to its input when the command there runs what it reads, as a shell given no code does, or a login shell when
    no command is given."""
    command = read_remote_command(call)
    fed = call.stdin_texts if read_program(call) == SSH_PROGRAM and reads_remote_program_input(command) else []

    return [text for text in [command, *fed] if text.strip()]


def read_remote_command(call: CommandCall) -> str:
    """What ssh runs on the other machine: its words after the destination and the options OpenSSH reads after it,
    joined as ssh joins them, so `ssh host -p 2222 rm x` runs `rm x` there (ssh.c, read 2026-12-16; review of the
    code, 2026-12-16)."""
    words = split_ssh_command(call.argv[1:]).command_words if read_program(call) == SSH_PROGRAM else ()

    return " ".join(words)


def _read_remote_host(call: CommandCall) -> str:
    destination = split_ssh_command(call.argv[1:]).destination

    return read_ssh_host(destination) if destination else ""


def reads_remote_program_input(command: str) -> bool:
    remote = expand_bare_command(command)

    return not remote or any(map(reads_program_from_stdin, remote))


def reads_program_from_stdin(call: CommandCall) -> bool:
    """A shell or interpreter given no script, code, or module, which runs what its input holds."""
    program = read_windows_program(read_interpreter(call))
    code_letters = INLINE_CODE_LETTERS.get(program, _SHELL_CODE_LETTERS)

    return program in _INPUT_PROGRAM_READERS and _reads_program_from_input(call.argv[1:], code_letters)


def _reads_program_from_input(words: Sequence[str], code_letters: frozenset[str]) -> bool:
    """No option that gives code or a module, and no script operand, or `-` or `-s` in its place."""
    before_end = list(itertools.takewhile(OPTION_END.__ne__, words))
    first_operand = _find_first_operand(before_end)
    options = before_end[:first_operand]
    gives_code = any(
        word in _CODE_SOURCE_OPTIONS
        or word.partition(VALUE_SEPARATOR)[0] in INLINE_CODE_LONG_OPTIONS
        or (is_short_option(word) and bool(code_letters.intersection(word[1:])))
        for word in options
    )
    names_input = any(word in _STDIN_SCRIPT_WORDS for word in before_end[: first_operand + 1])

    return not gives_code and (names_input or first_operand == len(before_end))


def _find_first_operand(words: Sequence[str]) -> int:
    """The position of the first word that is neither an option nor an option's value, or the number of words."""
    index = 0

    while index < len(words) and words[index].startswith(OPTION_PREFIX) and words[index] != _STDIN_OPERAND:
        index += 2 if words[index] in _PROGRAM_READER_VALUE_OPTIONS else 1
    return min(index, len(words))


def read_windows_program(name: str) -> str:
    lowered = name.lower()

    return lowered[: -len(_WINDOWS_PROGRAM_SUFFIX)] if lowered.endswith(_WINDOWS_PROGRAM_SUFFIX) else lowered
