"""What the merge, integration, cleanup, and commit tools share: running commands, reading Git state, the
processes working in a worktree, and exit codes."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, overload

from command_deadline import run_group_within, run_within

EXIT_DONE = 0
EXIT_NOT_READY = 2
EXIT_NO_POLICY = 3
EXIT_COMMAND_FAILED = 4
EXIT_LOCK_TIMEOUT = 5
COMMAND_TIMEOUT_SECONDS = 120
ENCODING = "utf-8"
REMOTE = "origin"
REMOTE_REF_PREFIX = "refs/remotes/origin/"
BRANCH_REF_PREFIX = "refs/heads/"
PULL_HEAD_REF = "refs/pull/{number}/head"
_PROCESS_FIELD = "p"
_NAME_FIELD = "n"
_SHELL_PROGRAMS = frozenset({"bash", "dash", "fish", "sh", "zsh"})
# Helpers that live beside a terminal's shell or a session's Git and hold no work of their own: the prompt's Git status
# daemon (gitstatusd, which Powerlevel10k starts) and Git's file-change monitor, which Git starts again when it needs
# it (both seen in an idle child's terminal on the Mac, where they made its close ask, 2026-12-14). Claude Code 2.1.351
# starts the monitor with dozens of `-c` settings between `git` and its command, one holding spaces, so the command
# is matched at the end of the line after Git's own options only (2026-12-17: the earlier pattern matched none of 20
# such monitors on the Mac; review, 2026-12-21: a commit message ending in the monitor's words matched too).
_HELPER_PROGRAM_PREFIXES = ("gitstatusd",)
_GIT_PROGRAM = "git"
_HELPER_COMMAND_PATTERN = re.compile(
    r"^(?:\S*/)?git(?:\s+(?:-c\s+[A-Za-z][\w.-]*=.*?|-C\s+\S+|--[a-z][\w-]*(?:=\S*)?))*\s+fsmonitor--daemon\s+run"
    r"(?:\s+--[a-z][\w-]*(?:=\S+|\s+\d+)?)*\s*$"
)
_LOGIN_SHELL_MARK = "-"
# The options a shell waiting at its prompt runs with: none, or only those that make it a login or interactive shell
# (Orca 1.4.323 on the Mac starts `-/bin/zsh -l`, 2026-12-29); a shell given a script or a command runs that program.
_PROMPT_SHELL_OPTIONS = frozenset({"-l", "-i", "-il", "-li", "--login", "--interactive"})
# The program a terminal host starts at the head of each terminal on macOS, which starts the user's shell and waits for
# it (Orca 1.4.323: its terminal host, then `/usr/bin/login -flpq <user> ...`, then zsh, 8 of 8 terminals,
# 2026-12-29).
_TERMINAL_LOGIN_PROGRAM = "login"
# What `ps -o tty=` shows for a process with no terminal: "??" on macOS, "?" on Linux.
_NO_TERMINAL_DEVICES = frozenset({"??", "?", ""})
_PROCESS_FOLDER = Path("/proc")
_ENVIRONMENT_FILE = "environ"
_ENVIRONMENT_SEPARATOR = b"\0"
_VARIABLE_SEPARATOR = "="
_DELETED_TIP = re.compile(r"\(was ([0-9a-f]+)\)")
_LARGEST_PROCESS_ID = 2**31 - 1
_RUN_ERRORS = (subprocess.TimeoutExpired, OSError, UnicodeDecodeError)


class CommandError(Exception):
    """A gh or git command failed, could not start, or answered something the tool cannot use."""


class CommandStartError(CommandError):
    """A command could not start, so it did nothing."""


class CommandStoppedError(CommandError):
    """A command was stopped before it answered, past its time limit or by a signal, so what it did is not known; a
    caller whose command changes something says so (pr-merge.send_merge)."""


class NotReadyError(Exception):
    """The step cannot go ahead yet, for the reasons listed; nothing was changed."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


def run_command(arguments: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command and return its result whatever its exit code; a command that cannot start or hangs is an error."""
    return _run_process(arguments, cwd, text=True)


def run_script(arguments: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """run_command for a script that starts commands of its own: past the limit its whole process group is ended, so no
    command it started outlives it holding a lock (review, 2027-01-01)."""
    try:
        return run_group_within(
            arguments,
            COMMAND_TIMEOUT_SECONDS,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            encoding=ENCODING,
        )
    except _RUN_ERRORS as error:
        raise _make_run_error(arguments, error) from error


def run_binary_command(arguments: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    """Like run_command with the output left as bytes, since text mode turns a carriage return into a newline."""
    return _run_process(arguments, cwd, text=False)


def run_required(arguments: Sequence[str], cwd: Path | None = None) -> str:
    result = run_command(arguments, cwd)

    if result.returncode == 0:
        return result.stdout.strip()
    elif result.returncode < 0:
        raise CommandStoppedError(
            f"`{' '.join(arguments)}` was stopped before it answered: {_describe_failure(result)}",
        )
    else:
        raise CommandError(f"`{' '.join(arguments)}` failed: {_describe_failure(result)}")


def read_json(arguments: Sequence[str], cwd: Path | None = None) -> Any:
    """A command's JSON output; output that is not JSON is the command's failure, not a crash of the tool."""
    output = run_required(arguments, cwd)

    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise CommandError(f"`{' '.join(arguments)}` did not answer JSON: {error}") from error


def git(root: Path, *arguments: str) -> str:
    return run_required(["git", "-C", str(root), *arguments])


def read_worktree_root() -> Path:
    return Path(run_required(["git", "rev-parse", "--show-toplevel"]))


def read_current_branch(root: Path) -> str:
    """The checked-out branch, or "" when HEAD is detached."""
    return run_command(["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"]).stdout.strip()


def print_problems(heading: str, problems: Sequence[str]) -> None:
    print(f"{heading}:\n" + "\n".join(f"  - {problem}" for problem in problems), file=sys.stderr)


def announce_wait() -> None:
    print("Another commit or integration in this checkout is running; waiting for it to finish.", flush=True)


def has_tracked_changes(root: Path) -> bool:
    return bool(git(root, "status", "--porcelain", "--untracked-files=no"))


def is_ancestor(root: Path, commit: str, ref: str) -> bool:
    return _run_ancestry(root, commit, ref).returncode == 0


def is_ancestor_checked(root: Path, commit: str, ref: str) -> bool:
    """Like is_ancestor, but only Git's answer 1 means no: any other failure raises CommandError, so a tool that removes
    work never reads a lookup that failed as "not integrated" and passes on to a weaker proof (review, 2026-12-05)."""
    result = _run_ancestry(root, commit, ref)

    if result.returncode == 0:
        return True
    elif result.returncode == 1:
        return False
    else:
        raise CommandError(f"Git could not tell whether {commit[:12]} is in {ref}: {_describe_failure(result)}")


def delete_local_branch(root: Path, branch: str, tip: str) -> str:
    """Delete a branch the caller saw at `tip` and return the commit Git removed. `git branch -D` refuses a branch a
    worktree uses, rebases, or bisects, as `update-ref -d` does not (Git 2.54.0, 2026-11-30); a branch that moved after
    the caller looked is put back where Git found it, so no commit is lost. LC_ALL=C keeps Git's "(was <commit>)"
    readable, and a message without it counts as the caller's tip."""
    result = run_command(["env", "LC_ALL=C", "git", "-C", str(root), "branch", "-D", branch])
    match = _DELETED_TIP.search(result.stdout)
    removed = match.group(1) if match is not None else tip

    if result.returncode == 0:
        return _check_deleted_tip(root, branch, tip, removed)
    else:
        raise CommandError(_describe_failure(result))


def _check_deleted_tip(root: Path, branch: str, tip: str, removed: str) -> str:
    if tip.startswith(removed):
        return removed
    else:
        git(root, "branch", branch, removed)
        raise CommandError(f"{branch} moved to {removed} while it was being deleted, so it was put back there")


def list_worktree_users(worktree: Path) -> list[int]:
    """Processes whose current folder is inside the worktree, other than the calling session and what it started.

    The calling session's process, and the helpers it started there, may sit
    in the worktree it works in; another session's processes there mean the
    worktree is in use by someone else. A process that ended between the two
    listings, such as lsof itself, no longer uses it. A program that only
    holds files open in the worktree, without working in it, is not seen.
    Raises CommandError when the processes cannot be listed.
    """
    listed = run_required(["lsof", "-a", "-d", "cwd", "-F", "pn"])
    parents = _parse_parent_processes(run_required(["ps", "-axo", "pid=,ppid="]))
    running = set(parents)
    inside = {pid for pid, folder in _parse_process_folders(listed) if pid in running and _is_inside(folder, worktree)}

    return sorted(inside - _list_own_processes(parents, inside))


@dataclass(frozen=True)
class ProcessTable:
    """The processes running at one moment, each with its parent, its program name, its command line, and the terminal
    device it runs on as `ps` shows it."""

    parents: dict[int, int]
    programs: dict[int, str]
    commands: dict[int, str] = field(default_factory=dict)
    terminals: dict[int, str] = field(default_factory=dict)

    def list_ancestors(self, pid: int) -> list[int]:
        """The process and its ancestors, nearest first."""
        return _list_ancestors(self.parents, pid)

    def list_tree(self, roots: Collection[int]) -> set[int]:
        """The running processes among the roots and every process under them, however deep."""
        children = self._list_children()
        found = {pid for pid in roots if pid in self.parents}
        waiting = list(found)

        while waiting:
            below = [child for child in children.get(waiting.pop(), []) if child not in found]

            found.update(below)
            waiting.extend(below)
        return found

    def list_terminal_processes(self, holders: Collection[int]) -> set[int]:
        """What closing a terminal ends: the processes holding its handle, the processes on the terminal devices they
        run on whose parent runs on no terminal device, as the login a terminal host starts and a shell left behind
        when its parent ended, and every process under them. macOS hides the handle of Apple-signed programs such as
        login and zsh from `ps -E` while it shows a helper's, such as gitstatusd's, on the same device, under a shell
        whose parent ended, so the terminal's own processes are found by its device (8 of 8 Orca terminals on the Mac,
        2026-12-29). A device that a program on another device opened, as `script` or ssh does, adds none of its
        processes, since its head's parent runs on a terminal device, so a holder there is judged as before."""
        devices = {self.terminals[pid] for pid in holders if self._is_on_terminal(pid)}
        heads = {pid for pid, device in self.terminals.items() if device in devices and self._is_terminal_head(pid)}

        return self.list_tree({*holders, *heads})

    def list_busy(self, pids: Collection[int], resting: Collection[int] = ()) -> set[int]:
        """The running processes among these other than resting ones: a resident helper, one the caller names as
        resting, or a shell with nothing but resting processes under it, such as the prompt a terminal shows once its
        program ended, runs nothing that closing its terminal would end."""
        children = self._list_children()
        named = set(resting)

        return {pid for pid in pids if pid in self.parents and not self._is_resting(pid, children, named)}

    def is_shell(self, pid: int) -> bool:
        return _is_shell_program(self.programs.get(pid, ""))

    def has_non_helper(self, pids: Collection[int]) -> bool:
        """Whether a running process among these is other than a resident helper: macOS hides the terminal handle of
        an Apple-signed shell from `ps -E` while it shows a helper's, such as gitstatusd's, so a terminal whose only
        seen processes are helpers has a shell, and maybe programs under it, that cannot be seen (review, 2026-12-14)."""
        return any(pid in self.parents and not self._is_helper(pid) for pid in pids)

    def _list_children(self) -> dict[int, list[int]]:
        children: dict[int, list[int]] = {}

        for pid, parent in self.parents.items():
            children.setdefault(parent, []).append(pid)
        return children

    def _is_resting(self, pid: int, children: dict[int, list[int]], named: set[int]) -> bool:
        is_waiting_parent = self._is_waiting_shell(pid) or self._is_terminal_login(pid)

        return (
            pid in named
            or self._is_helper(pid)
            or (is_waiting_parent and all(self._is_resting(child, children, named) for child in children.get(pid, [])))
        )

    def _is_waiting_shell(self, pid: int) -> bool:
        """A shell that waits on what runs under it: on a terminal, among the shells the terminal itself runs, only one
        at its prompt, by its options, since one given a script or a command runs that program, as a script waiting in
        `read` does (review, 2026-12-29); a shell a program started, as Claude Code starts its helpers' shells (Mac,
        2026-12-17), or one on no terminal, by its name as before."""
        words = self.commands.get(pid, "").split()
        is_prompt = bool(words) and _PROMPT_SHELL_OPTIONS.issuperset(words[1:])

        return _is_shell_program(self.programs.get(pid, "")) and (is_prompt or self._is_started_by_program(pid))

    def _is_started_by_program(self, pid: int) -> bool:
        """Whether the process is on no terminal, or a program other than a shell or a login stands between it and the
        head of its terminal."""
        for ancestor in self.list_ancestors(pid):
            program = self.programs.get(ancestor, "")

            if not self._is_on_terminal(ancestor):
                return ancestor == pid
            elif ancestor != pid and not (_is_shell_program(program) or _is_login_program(program)):
                return True
        return False

    def _is_terminal_login(self, pid: int) -> bool:
        """The login a terminal host starts at a terminal's head; one started below another program is at work."""
        return _is_login_program(self.programs.get(pid, "")) and self._is_terminal_head(pid)

    def _is_on_terminal(self, pid: int) -> bool:
        return self.terminals.get(pid, "") not in _NO_TERMINAL_DEVICES

    def _is_terminal_head(self, pid: int) -> bool:
        """On a terminal device while its parent is on none, as a terminal host's child or one whose parent ended."""
        return self._is_on_terminal(pid) and not self._is_on_terminal(self.parents.get(pid, 0))

    def _is_helper(self, pid: int) -> bool:
        program = os.path.basename(self.programs.get(pid, ""))
        is_monitor = program == _GIT_PROGRAM and bool(_HELPER_COMMAND_PATTERN.match(self.commands.get(pid, "")))

        return program.startswith(_HELPER_PROGRAM_PREFIXES) or is_monitor


@dataclass(frozen=True)
class _ProgramRow:
    pid: int
    parent: int
    terminal: str
    program: str


def read_process_table() -> ProcessTable:
    """Raises CommandError when the processes cannot be listed."""
    table = [_parse_program_line(line) for line in run_required(["ps", "-axo", "pid=,ppid=,tty=,comm="]).splitlines()]
    rows = _read_command_lines()

    return ProcessTable(
        {row.pid: row.parent for row in table},
        {row.pid: row.program for row in table},
        {pid: command for pid, _, command in rows},
        {row.pid: row.terminal for row in table},
    )


def list_processes_naming(pattern: re.Pattern[str]) -> list[int]:
    """The running processes, other than this one and those above it, whose command line the pattern finds. Raises
    CommandError when the processes cannot be listed."""
    rows = _read_command_lines()
    own = _list_ancestors({pid: parent for pid, parent, _ in rows}, os.getpid())

    return [pid for pid, _, command in rows if pid not in own and pattern.search(command)]


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_process_running(pid: int) -> bool:
    """Whether a process with this id runs, by a signal-0 check that sends nothing (kill(2)). Only ESRCH, no such
    process, reads as ended; any other refusal, such as EPERM for another user's process, reads as running, since
    taking a running process for an ended one lets another session take over its conversation or folder (review,
    2026-12-07: the folder owner, the session lineage, and the session states each judged it in their own copy). A
    number that is no process id runs no process."""
    if is_process_id(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        else:
            return True
    else:
        return False


def is_process_id(pid: int) -> bool:
    """Whether kill(2) reads this number as one process's id: 0 and negative numbers name process groups or every
    process, so the check would find the caller's own, a JSON true reads as 1, and a number past pid_t, a signed
    32-bit integer on macOS and Linux, makes Python raise OverflowError (review, 2026-12-29)."""
    return not isinstance(pid, bool) and 0 < pid <= _LARGEST_PROCESS_ID


def read_process_variable(name: str) -> dict[int, str]:
    """Each process's value of one environment variable as the process started with it, for the processes this user
    may read that have it: Linux's /proc/<pid>/environ, and elsewhere `ps -E`, which adds the environment to the
    command it shows (macOS, need to verify there). A process that ended or that belongs to another user is left out.
    Raises CommandError when `ps` cannot list the processes."""
    if is_linux():
        return _read_proc_variable(name.encode(ENCODING) + _VARIABLE_SEPARATOR.encode(ENCODING))
    else:
        return _read_ps_variable(re.compile(rf"(?:^|\s){re.escape(name)}{_VARIABLE_SEPARATOR}(\S+)"))


def _read_command_lines() -> list[tuple[int, int, str]]:
    return [_parse_command_line(line) for line in run_required(["ps", "-axww", "-o", "pid=,ppid=,args="]).splitlines()]


def _read_proc_variable(prefix: bytes) -> dict[int, str]:
    found = {}

    for folder in _PROCESS_FOLDER.iterdir():
        value = _read_environment_value(folder / _ENVIRONMENT_FILE, prefix) if folder.name.isdigit() else None

        if value is not None:
            found[int(folder.name)] = value
    return found


def _read_environment_value(path: Path, prefix: bytes) -> str | None:
    try:
        entries = path.read_bytes().split(_ENVIRONMENT_SEPARATOR)
    except OSError:
        return None
    else:
        values = [entry[len(prefix) :] for entry in entries if entry.startswith(prefix)]

        return values[0].decode(ENCODING, errors="replace") if values else None


def _read_ps_variable(pattern: re.Pattern[str]) -> dict[int, str]:
    """`ps -E` adds the environment after the command's own words, so the last match is the environment's rather than
    a word of the command that only looks like it (review, 2026-12-08)."""
    found = {}

    for line in run_required(["ps", "-axww", "-E", "-o", "pid=,command="]).splitlines():
        process, _, command = line.strip().partition(" ")
        matches = pattern.findall(command)

        if matches:
            found[_parse_process_id(process)] = matches[-1]
    return found


def _parse_program_line(line: str) -> _ProgramRow:
    """A `ps -o pid=,ppid=,tty=,comm=` line as the process, its parent, its terminal device, and its program name,
    which may hold spaces."""
    fields = line.split(maxsplit=3)

    if len(fields) == 4:
        return _ProgramRow(_parse_process_id(fields[0]), _parse_process_id(fields[1]), fields[2], fields[3])
    else:
        raise CommandError(
            f"a process listing holds {line!r} where a process, its parent, its terminal, and its program belong"
        )


def _is_shell_program(program: str) -> bool:
    """A login shell shows its name with a leading dash, and macOS shows the program's path."""
    return program.lstrip(_LOGIN_SHELL_MARK).rsplit("/", 1)[-1] in _SHELL_PROGRAMS


def _is_login_program(program: str) -> bool:
    return program.rsplit("/", 1)[-1] == _TERMINAL_LOGIN_PROGRAM


def _parse_process_folders(output: str) -> list[tuple[int, Path]]:
    """Pairs of process ID and current folder from `lsof -F pn`, whose lines start with their field letter."""
    pairs = []
    pid = 0

    for line in output.splitlines():
        if line.startswith(_PROCESS_FIELD):
            pid = _parse_process_id(line[1:])
        elif line.startswith(_NAME_FIELD) and pid:
            pairs.append((pid, Path(line[1:])))
    return pairs


def _parse_parent_processes(output: str) -> dict[int, int]:
    return dict(_parse_parent_line(line) for line in output.splitlines())


def _parse_command_line(line: str) -> tuple[int, int, str]:
    """A `ps -o pid=,ppid=,args=` line as the process, its parent, and its command line."""
    fields = line.split(maxsplit=2)

    if len(fields) >= 2:
        return _parse_process_id(fields[0]), _parse_process_id(fields[1]), fields[2] if len(fields) > 2 else ""
    else:
        raise CommandError(f"a process listing holds {line!r} where a process and its command belong")


def _parse_parent_line(line: str) -> tuple[int, int]:
    """A `ps -o pid=,ppid=` line as the process and its parent."""
    fields = line.split()

    if len(fields) == 2:
        return _parse_process_id(fields[0]), _parse_process_id(fields[1])
    else:
        raise CommandError(f"a process listing holds {line!r} where a process and its parent belong")


def _parse_process_id(text: str) -> int:
    try:
        return int(text)
    except ValueError as error:
        raise CommandError(f"a process listing holds {text!r} where a process ID belongs") from error


def _list_own_processes(parents: dict[int, int], inside: set[int]) -> set[int]:
    """This process's ancestors, plus everything the highest of them working in the worktree started."""
    ancestors = _list_ancestors(parents, os.getpid())
    owners = [pid for pid in ancestors if pid in inside]
    session = owners[-1] if owners else os.getpid()
    descendants = {pid for pid in parents if session in _list_ancestors(parents, pid)}

    return set(ancestors) | descendants


def _list_ancestors(parents: dict[int, int], pid: int) -> list[int]:
    """The process and its ancestors, nearest first."""
    chain = []

    while pid > 1 and pid not in chain:
        chain.append(pid)
        pid = parents.get(pid, 0)
    return chain


@overload
def _run_process(
    arguments: Sequence[str],
    cwd: Path | None,
    text: Literal[True],
) -> subprocess.CompletedProcess[str]: ...


@overload
def _run_process(
    arguments: Sequence[str],
    cwd: Path | None,
    text: Literal[False],
) -> subprocess.CompletedProcess[bytes]: ...


def _run_process(arguments: Sequence[str], cwd: Path | None, text: bool) -> subprocess.CompletedProcess[Any]:
    """Text output is decoded as UTF-8, and output that is not raises CommandError, so the caller asks rather than the
    hook failing (review, 2026-12-11); bytes output stays as the command wrote it."""
    try:
        return run_within(arguments, COMMAND_TIMEOUT_SECONDS, text=text, cwd=cwd, encoding=ENCODING if text else None)
    except _RUN_ERRORS as error:
        raise _make_run_error(arguments, error) from error


def _make_run_error(
    arguments: Sequence[str], error: subprocess.TimeoutExpired | OSError | UnicodeDecodeError
) -> CommandError:
    command = " ".join(arguments)

    if isinstance(error, subprocess.TimeoutExpired):
        return CommandStoppedError(
            f"`{command}` got no answer within {COMMAND_TIMEOUT_SECONDS} seconds, counting any time this computer slept, so it was stopped",
        )
    elif isinstance(error, OSError):
        return CommandStartError(f"`{command}` could not run: {error}")
    else:
        return CommandError(f"`{command}` wrote output that is not {ENCODING}: {error}")


def _describe_failure(result: subprocess.CompletedProcess[str]) -> str:
    """What a failed command said; one that said nothing still leaves its exit code or signal (2027-01-01: `failed: `
    with nothing after)."""
    said = result.stderr.strip() or result.stdout.strip()

    if said:
        return said
    elif result.returncode < 0:
        return f"stopped by signal {-result.returncode} with no message"
    else:
        return f"exit {result.returncode} with no message"


def _is_inside(folder: Path, worktree: Path) -> bool:
    resolved = folder.resolve()

    return resolved == worktree or worktree in resolved.parents


def _run_ancestry(root: Path, commit: str, ref: str) -> subprocess.CompletedProcess[str]:
    return run_command(["git", "-C", str(root), "merge-base", "--is-ancestor", commit, ref])
