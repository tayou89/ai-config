"""Run one outside review read-only on a fixed model: Gemini through the Antigravity CLI by default, Codex on request.

Gemini runs as the read-only reviewer agent `gemini_review.py` describes, after this script reads its remaining share
and stops when it is low (decision 2026-12-07: reviews move from Codex to Gemini; Codex takes over when Gemini cannot
run). The answer is the run's final reply; the log keeps its whole event stream, and a file list of the repository goes
beside the brief, since the reviewer can read a file only by its path.

The checkpoint review runs without asking (`decisions-and-collaboration` "Independent review"), and
the app's permission rules allow this one script. The script takes only the brief, the project
root, and the reviewer, so the allowed command can start nothing but this review: the brief goes
after `--` for Codex and as the prompt option's value for Gemini, so its text never becomes an
option, and the answer, log, and Gemini's file list are new files the script creates beside the
brief, refusing a name that already exists or is a link, so the command cannot overwrite any
other file. Codex's own command rules and connected tools (such as its browser tool) still apply
inside the run, as in any review.

Codex starts only after the budget tool marks the reservation on the brief's first line running:
it must be this session's own unused review reservation (`agent-usage/codex-budget.py`, decision
2026-12-06), and a run that never starts gives it up. `agent-usage/run-codex.py` starts the
approved non-review runs the same way through this script's functions.

Usage: python3 run-review.py --brief <folder>/review-brief-<topic>.md --root <project root> [--reviewer codex]
The answer goes to <folder>/review-<topic>.md and the reviewer's progress to <folder>/review-<topic>.log.
"""

import argparse
import contextlib
import importlib.util
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Protocol, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gemini_review as gemini

CODEX_PROGRAM = "codex"
MODEL = "gpt-6-astra"
EFFORT = "xhigh"
ENCODING = "utf-8"
BRIEF_PREFIX = "review-brief-"
ANSWER_PREFIX = "review-"
MARKDOWN_SUFFIX = ".md"
LOG_SUFFIX = ".log"
STDIN_MARKER = "-"
REFUSED_EXIT = 2
EMPTY_ANSWER_EXIT = 3
NEW_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
NEW_FILE_MODE = 0o600
REVIEW_LABEL = "Review"
REVIEW_OUTCOME = "the review did not run"
READ_ONLY = "read-only"
SEARCH_OPTION = "--search"
FILE_LIST_SUFFIX = ".files.txt"
GEMINI_REVIEWER = "gemini"
CODEX_REVIEWER = "codex"
FAILED_REVIEW_EXIT = 1
_BUDGET_SCRIPT = Path(__file__).resolve().parent.parent / "agent-usage" / "codex-budget.py"
_BUDGET_MODULE = "codex_budget"


@dataclass(frozen=True)
class RunFiles:
    folder: Path
    answer: str
    log: str
    label: str


@dataclass(frozen=True)
class CodexSettings:
    """The model, effort, and sandbox a run gets; only a research run may search the web."""

    model: str
    effort: str
    sandbox: str
    searches: bool = False


class StartedReservation(Protocol):
    """What a run's command reads from the reservation the budget tool started, which reaches this script untyped
    because the tool is loaded from its file."""

    identifier: str
    worktree: str


CommandMaker = Callable[[StartedReservation], list[str]]
REVIEW_SETTINGS = CodexSettings(MODEL, EFFORT, READ_ONLY)


def load_budget() -> ModuleType:
    """The budget tool that keeps the reservation ledger, loaded from its file, whose name is not a module name."""
    specification = importlib.util.spec_from_file_location(_BUDGET_MODULE, _BUDGET_SCRIPT)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[_BUDGET_MODULE] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {_BUDGET_SCRIPT}")


budget = load_budget()
REVIEW_KIND: str = budget.KIND_REVIEW


def build_command(
    brief_text: str,
    root: Path,
    is_repository: bool,
    settings: CodexSettings = REVIEW_SETTINGS,
) -> list[str]:
    """`--search` goes before `exec`, which rejects it; the brief goes after `--`, so its text is never an option."""
    command = [
        CODEX_PROGRAM,
        *([SEARCH_OPTION] if settings.searches else []),
        "exec",
        "-m",
        settings.model,
        "-c",
        f'model_reasoning_effort="{settings.effort}"',
        "-s",
        settings.sandbox,
    ]

    if not is_repository:
        command.append("--skip-git-repo-check")
    command.extend(["-C", str(root), "--", brief_text])
    return command


def topic_of(brief: Path, prefix: str = BRIEF_PREFIX) -> str:
    return brief.name[len(prefix) : -len(MARKDOWN_SUFFIX)]


def answer_name(brief: Path) -> str:
    return f"{ANSWER_PREFIX}{topic_of(brief)}{MARKDOWN_SUFFIX}"


def log_name(brief: Path) -> str:
    return f"{ANSWER_PREFIX}{topic_of(brief)}{LOG_SUFFIX}"


def is_inside_repository(root: Path) -> bool:
    """A failed `git` call also counts as outside, since Codex then needs the repository check skipped."""
    answer = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
    )

    return answer.returncode == 0 and answer.stdout.strip() == "true"


def open_new_file(folder_descriptor: int, name: str) -> TextIO:
    """Create the file only if no file or link has that name, so no other file can be written through it."""
    descriptor = os.open(name, NEW_FILE_FLAGS, NEW_FILE_MODE, dir_fd=folder_descriptor)

    try:
        return os.fdopen(descriptor, "w", encoding=ENCODING)
    except Exception:
        os.close(descriptor)
        raise


def check_brief_name(brief: Path, prefix: str = BRIEF_PREFIX) -> None:
    is_brief_name = brief.name.startswith(prefix) and brief.suffix == MARKDOWN_SUFFIX

    if not is_brief_name or not topic_of(brief, prefix):
        raise ValueError(f"The brief must be named {prefix}<topic>{MARKDOWN_SUFFIX}: {brief.name}")


def check_brief_is_plain_file(brief: Path) -> None:
    if brief.is_symlink() or not brief.is_file():
        raise ValueError(f"The brief must be a plain file: {brief}")


def check_brief_text(brief_text: str) -> None:
    if brief_text.strip() in ("", STDIN_MARKER):
        raise ValueError("The brief is empty, so there is nothing to review.")


def check_root(root: Path) -> None:
    if not root.is_dir():
        raise ValueError(f"The project folder does not exist: {root}")


def check_arguments(brief: Path, root: Path) -> None:
    check_brief_name(brief)
    check_brief_is_plain_file(brief)
    check_root(root)


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one read-only outside review on Gemini, or on Codex.")

    parser.add_argument("--brief", required=True, type=Path, help="the review brief, review-brief-<topic>.md")
    parser.add_argument("--root", required=True, type=Path, help="the project root the reviewer reads")
    parser.add_argument(
        "--reviewer",
        choices=(GEMINI_REVIEWER, CODEX_REVIEWER),
        default=GEMINI_REVIEWER,
        help="Codex runs on the brief's own reservation",
    )
    return parser.parse_args(argv)


def run_codex(command: list[str], answer: TextIO, log: TextIO) -> int:
    finished = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=answer, stderr=log, check=False)

    return finished.returncode


def report_result(returncode: int, files: RunFiles) -> int:
    answer_path = files.folder / files.answer
    log_path = files.folder / files.log

    if returncode != 0:
        print(f"{files.label} failed: Codex exited {returncode}; see {log_path}", file=sys.stderr)
        return returncode
    elif answer_path.stat().st_size == 0:
        print(f"{files.label} failed: Codex wrote no answer; see {log_path}", file=sys.stderr)
        return EMPTY_ANSWER_EXIT
    else:
        print(f"exit 0; answer {answer_path}; log {log_path}")
        return 0


def run_in_new_files(folder_descriptor: int, answer_file: str, log_file: str, command: list[str]) -> int:
    """Remove the files this run created when Codex never started, so a failed start leaves no empty answer."""
    created: list[str] = []

    try:
        with open_new_file(folder_descriptor, answer_file) as answer:
            created.append(answer_file)
            with open_new_file(folder_descriptor, log_file) as log:
                created.append(log_file)
                return run_codex(command, answer, log)
    except Exception:
        for name in created:
            os.unlink(name, dir_fd=folder_descriptor)
        raise


def run_on_reservation(brief_text: str, kind: str, files: RunFiles, make_command: CommandMaker) -> int:
    """Start the brief's reservation for this one run, then Codex with its answer and progress in new files."""
    folder_descriptor = os.open(files.folder, os.O_RDONLY)

    try:
        returncode = _run_started(brief_text, kind, folder_descriptor, files, make_command)
    finally:
        os.close(folder_descriptor)
    return report_result(returncode, files)


def _run_started(
    brief_text: str,
    kind: str,
    folder_descriptor: int,
    files: RunFiles,
    make_command: CommandMaker,
) -> int:
    """A run that fails before Codex starts gives its reservation up, so a later run needs a new one."""
    reservation: StartedReservation = budget.start_run(brief_text, budget.RunKind(kind))

    try:
        return run_in_new_files(folder_descriptor, files.answer, files.log, make_command(reservation))
    except Exception:
        give_up(reservation.identifier)
        raise


def give_up(identifier: str) -> None:
    """Say so when the reservation of a run that never started stays open, since its share stays held until it
    expires; the error that stopped the run is still the one reported (review of the code, 2026-12-06)."""
    try:
        budget.abandon_run(identifier)
    except budget.RunRefusal as refusal:
        print(f"Warning: {refusal}; its share stays held until it expires.", file=sys.stderr)


def run_review(brief: Path, root: Path, reviewer: str = GEMINI_REVIEWER) -> int:
    brief_text = brief.read_text(encoding=ENCODING)

    check_brief_text(brief_text)
    if reviewer == GEMINI_REVIEWER:
        return run_gemini_review(brief, brief_text, Path(os.path.abspath(root)))
    else:
        return run_codex_review(brief, brief_text, root)


def run_codex_review(brief: Path, brief_text: str, root: Path) -> int:
    files = RunFiles(brief.parent, answer_name(brief), log_name(brief), REVIEW_LABEL)
    command = build_command(brief_text, root.resolve(), is_inside_repository(root))

    return run_on_reservation(brief_text, REVIEW_KIND, files, lambda _: command)


def run_gemini_review(brief: Path, brief_text: str, root: Path) -> int:
    """Gemini keeps no reservation: it runs only reviews, so its remaining share and its read-only agent are checked
    before each start, and nothing is written when either check or the size of the command refuses."""
    folder = Path(os.path.abspath(brief.parent))
    file_list = folder / f"{ANSWER_PREFIX}{topic_of(brief)}{FILE_LIST_SUFFIX}"
    prompt = _add_reading_note(brief_text, root, file_list)

    gemini.check_argument_size(prompt, "brief")
    gemini.check_reviewer_agent(Path.home())
    gemini.check_limits(gemini.read_limits())
    scanned = [root, folder, *gemini.list_brief_folders(brief_text)]
    settings = gemini.build_settings(gemini.list_denied_paths(scanned))
    command = gemini.build_command(prompt, [root.resolve(), folder.resolve()], settings)

    gemini.check_argument_size(settings, "list of refused paths")
    files = RunFiles(folder, answer_name(brief), log_name(brief), REVIEW_LABEL)
    folder_descriptor = os.open(folder, os.O_RDONLY)

    try:
        outcome = _run_gemini_in_new_files(folder_descriptor, file_list.name, files, command, root)
    finally:
        os.close(folder_descriptor)
    return _report_gemini_outcome(outcome, files)


def _run_gemini_in_new_files(
    folder_descriptor: int,
    file_list: str,
    files: RunFiles,
    command: list[str],
    root: Path,
) -> gemini.ReviewOutcome:
    """Remove the files this run created when Gemini never ran, so a failed start leaves no empty answer."""
    created: list[str] = []

    try:
        with open_new_file(folder_descriptor, file_list) as listing:
            created.append(file_list)
            listing.write(_read_file_names(root))
        with open_new_file(folder_descriptor, files.answer) as answer:
            created.append(files.answer)
            with open_new_file(folder_descriptor, files.log) as log:
                created.append(files.log)
                return _run_gemini(command, root, answer, log)
    except BaseException:
        for name in created:
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=folder_descriptor)
        raise


def _run_gemini(command: list[str], root: Path, answer: TextIO, log: TextIO) -> gemini.ReviewOutcome:
    finished = subprocess.run(
        command,
        cwd=root.resolve(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding=ENCODING,
        errors="replace",
        check=False,
    )
    outcome = gemini.read_outcome(finished.stdout.splitlines(), finished.returncode)

    log.write(finished.stdout)
    log.write(finished.stderr)
    answer.write(outcome.answer)
    return outcome


def _report_gemini_outcome(outcome: gemini.ReviewOutcome, files: RunFiles) -> int:
    answer_path = files.folder / files.answer
    log_path = files.folder / files.log

    if outcome.refused_reads:
        print(f"Warning: the reviewer could not read {', '.join(outcome.refused_reads)}", file=sys.stderr)
    if outcome.is_success():
        print(f"exit 0; answer {answer_path}; log {log_path}")
        return 0
    else:
        print(
            f"{files.label} failed: Gemini gave no usable answer ({outcome.describe_failure()}); see {log_path}",
            file=sys.stderr,
        )
        return FAILED_REVIEW_EXIT


def _read_file_names(root: Path) -> str:
    """Untracked files are listed too, since a change that adds a file would otherwise hide it from the reviewer."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding=ENCODING,
        errors="replace",
        check=False,
    )

    return listed.stdout if listed.returncode == 0 else ""


def _add_reading_note(brief_text: str, root: Path, file_list: Path) -> str:
    """The reviewer has no folder listing, search, or Git, and reads only absolute paths."""
    note = (
        f"Reading: you can read files only by absolute path, one at a time, and run no commands. The project root is "
        f"{root}; its tracked files are listed, relative to the root, in {file_list}. Put your whole review in your "
        "final reply."
    )

    return f"{note}\n\n{brief_text}"


def main(argv: list[str]) -> int:
    arguments = parse_arguments(argv)

    try:
        check_arguments(arguments.brief, arguments.root)
        return run_review(arguments.brief, arguments.root, arguments.reviewer)
    except (budget.RunRefusal, gemini.GeminiRefusal, OSError, ValueError) as error:
        print(f"run-review: {describe_failure(error, REVIEW_OUTCOME)}", file=sys.stderr)
        return REFUSED_EXIT


def describe_failure(error: Exception, outcome: str) -> str:
    """Why a run did not start or finish, for a failure raised before or around Codex; `outcome` names what did not
    happen, such as "the review did not run"."""
    if isinstance(error, budget.RunRefusal):
        return f"Codex did not start: {error}."
    elif isinstance(error, gemini.GeminiRefusal):
        return f"Gemini did not start: {error}."
    elif isinstance(error, FileExistsError):
        return f"{error.filename} already exists, so {outcome}; give it a new topic."
    elif isinstance(error, FileNotFoundError):
        return f"{describe_missing(error.filename)}, so {outcome}."
    elif isinstance(error, UnicodeDecodeError):
        return "the brief is not UTF-8 text, so it cannot be sent."
    elif isinstance(error, OSError):
        return f"the answer and log files could not be written ({error.strerror}: {error.filename})."
    else:
        return str(error)


def describe_missing(filename: object) -> str:
    if filename == CODEX_PROGRAM:
        return "Codex is not installed"
    elif filename == gemini.PROGRAM:
        return "the Antigravity CLI (agy) is not installed"
    else:
        return f"{filename} was not found"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
