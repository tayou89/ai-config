"""Run one outside review read-only on a fixed model: Gemini through the Antigravity CLI by default, Codex on request.

Gemini runs as the read-only reviewer agent `gemini_review.py` describes, after this script reads its remaining share
and stops when it is low (decision 2026-12-07: reviews move from Codex to Gemini; when Gemini cannot run, Codex takes
over while the user subscribes to it, and a same-family reviewer otherwise; not subscribed since 2026-12-11). The
answer is the run's final reply; the log keeps its whole event stream, and a file list of the repository goes beside
the brief, since the reviewer can read a file only by its path.

The checkpoint review runs without asking (`decisions-and-collaboration` "Independent review"), and
the app's permission rules allow this one script. The script takes only the brief, the project
root, the reviewer, and whether Gemini runs on Carbon, so the allowed command can start nothing but this review: the brief goes
after `--` for Codex and as the prompt option's value for Gemini, so its text never becomes an
option, and the answer, log, and Gemini's file list are new files the script creates beside the
brief, refusing a name that already exists or is a link, so the command cannot overwrite any
other file. Codex's own command rules and connected tools (such as its browser tool) still apply
inside the run, as in any review. The script refuses a brief that holds a design-tool capture address or a phone
number, and writes the answer and log a line at a time through the shared masking for records and the phone-number
masking of phone_numbers.py, which the reviewer's own reads and quotes would otherwise copy into the synced notes
folder (2026-12-07; phone numbers, 2026-12-28).

Codex starts only after the budget tool marks the reservation on the brief's first line running:
it must be this session's own unused review reservation (`agent-usage/codex-budget.py`, decision
2026-12-06), and a run that never starts gives it up. `agent-usage/run-codex.py` starts the
approved non-review runs the same way through this script's functions.

Usage: python3 run-review.py --brief <folder>/review-brief-<topic>.md --root <project root> [--reviewer codex | --carbon]
The answer goes to <folder>/review-<topic>.md and the reviewer's progress to <folder>/review-<topic>.log.
"""

import argparse
import codecs
import contextlib
import importlib.util
import math
import os
import re
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Protocol, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import gemini_review as gemini
from phone_numbers import has_phone_number, mask_review_output_line, split_record_lines
from secret_reads import list_known_values
from secret_text import has_capture_address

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
CARBON_OPTION = "--carbon"
FILE_LIST_SUFFIX = ".files.txt"
MAXIMUM_READ_FIRST_PATHS = 12
# A file over this many bytes is paged through at 46,080 bytes a read, nearly half of all the week of 2026-12-21 read.
LARGE_READ_FIRST_BYTES = 100_000
READ_FIRST_HEADING = re.compile(r"^\s*(#{1,6})\s+\W*(read first\b|먼저 읽을)", re.IGNORECASE)
OPEN_WHEN_NEEDED_HEADING = re.compile(r"^\s*#{1,6}\s+\W*(open when needed\b|열어 볼)", re.IGNORECASE)
MARKDOWN_HEADING = re.compile(r"^\s*(#{1,6})\s+\S")
LARGE_BRIEF_LINE = gemini.build_filled_line_pattern("Large brief")
WHOLE_LARGE_FILE_LINE = gemini.build_filled_line_pattern("Whole large file")
# A home-relative path, which briefs use for installed copies; only the size check reads it.
HOME_PATH = re.compile(rf"(?<![\w.~/])~/{gemini.PATH_CHARACTERS}+")
# The review's own diff is read whole whatever its size.
DIFF_SUFFIXES = (".diff", ".patch")
CODE_FENCE = re.compile(r"^\s*(```|~~~)")
STOPPED_OUTPUT_WAIT_SECONDS = 30
GEMINI_REVIEWER = "gemini"
CODEX_REVIEWER = "codex"
FAILED_REVIEW_EXIT = 1
OUTPUT_INCOMPLETE_EXIT = 4
DRAIN_SECONDS = 30
WAIT_SECONDS = 1.0
READ_SIZE = 65536
# Windows has no SIGHUP.
STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))
OUTPUT_LEFT_OPEN = f"a program Codex started still held its output open {DRAIN_SECONDS} seconds after Codex ended"
OUTPUT_INCOMPLETE = "Codex exited {returncode}, but its answer or log is incomplete: {reason}."
MASKING_FAILURE_LINE = "[a line was left out: masking failed ({kind})]\n"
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


class ReviewerStart:
    """Whether the reviewer's process started: an error after it, closing the run's files included, keeps the files
    and a Codex reservation and is reported as incomplete output, while one before it removes what the run created
    (review of the code, 2026-12-23)."""

    def __init__(self) -> None:
        self.is_started = False

    def mark_started(self) -> None:
        self.is_started = True


class IncompleteOutputError(Exception):
    """An error after the reviewer started: the files it was writing and a Codex reservation's running state are
    kept, and the run is reported as failed with incomplete output, never as a run that did not start (review of the
    plan, 2026-12-23)."""

    def describe(self) -> str:
        """Names the error's kind only, since its message could quote what was being masked."""
        return type(self.__cause__ or self).__name__


class StartedReservation(Protocol):
    """What a run's command reads from the reservation the budget tool started, which reaches this script untyped
    because the tool is loaded from its file."""

    identifier: str
    worktree: str


class RunFileError(OSError):
    """The answer, log, or file list of a run could not be created or written."""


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
    """Create the file only if no file or link has that name, so no other file can be written through it. Any other
    failure raises `RunFileError`, so only a failure of the run's own files is reported as one (plan-guard-misreads-3,
    2026-12-21)."""
    try:
        descriptor = os.open(name, NEW_FILE_FLAGS, NEW_FILE_MODE, dir_fd=folder_descriptor)
    except FileExistsError:
        raise
    except OSError as error:
        raise RunFileError(error.errno, error.strerror, name) from error
    else:
        return _open_text_file(descriptor)


def _open_text_file(descriptor: int) -> TextIO:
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
    check_brief_not_empty(brief_text)
    check_brief_has_no_capture_address(brief_text)
    check_brief_has_no_phone_number(brief_text)


def check_brief_not_empty(brief_text: str) -> None:
    if brief_text.strip() in ("", STDIN_MARKER):
        raise ValueError("The brief is empty, so there is nothing to review.")


def check_brief_has_no_capture_address(brief_text: str) -> None:
    """The brief goes to another vendor and stays in the notes folder, and the design rules keep capture addresses out
    of both (user decision, 2026-11-18)."""
    if has_capture_address(brief_text):
        raise ValueError("The brief holds a design-tool capture address; name the saved capture file instead.")


def check_brief_has_no_phone_number(brief_text: str) -> None:
    """The brief goes to another vendor, and store phone numbers are kept nowhere (user decision, 2026-12-27)."""
    if has_phone_number(brief_text):
        raise ValueError("The brief holds a phone number; describe it by its shape, such as 02-XXX-XXXX, instead.")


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
    parser.add_argument(
        CARBON_OPTION,
        action="store_true",
        help="run Gemini on Carbon instead of Neon, only in the cases the outside-review skill lists",
    )
    arguments = parser.parse_args(argv)

    if arguments.carbon and arguments.reviewer != GEMINI_REVIEWER:
        parser.error(f"{CARBON_OPTION} chooses a Gemini model, so it cannot go with --reviewer {CODEX_REVIEWER}")
    else:
        return arguments


class MaskedLines:
    """Writes one of Codex's outputs to its file a line at a time through the shared masking for records and the
    phone-number masking, so a secret, a design-tool capture address, or a phone number the reviewer read or quoted
    never reaches the notes folder, which syncs to the other computer while a review runs (2026-12-07). After a failed
    write it keeps taking output without writing, so Codex never blocks on a full pipe. A private key's body lines
    are judged one line at a time, so only its first line is sure to be masked."""

    def __init__(self, target: TextIO, known_values: frozenset[str]) -> None:
        self._target = target
        self._known_values = known_values
        self._decoder = codecs.getincrementaldecoder(ENCODING)(errors="replace")
        self._pending: list[str] = []
        self.errors: list[Exception] = []

    def add(self, data: bytes) -> None:
        """The start of an unfinished line is kept in pieces and joined once its end arrives, so a long line costs
        no more than its length (review of the plan, 2026-12-23)."""
        text = self._decoder.decode(data)

        if "\n" in text:
            *lines, rest = "".join([*self._pending, text]).split("\n")
            self._pending = [rest]
            for line in lines:
                self._write(line + "\n")
        else:
            self._pending.append(text)

    def finish(self) -> None:
        rest = "".join([*self._pending, self._decoder.decode(b"", final=True)])

        self._pending = []
        if rest:
            self._write(rest)

    def _write(self, line: str) -> None:
        if not self.errors:
            try:
                self._target.write(mask_line(line, self._known_values))
                self._target.flush()
            except (OSError, ValueError) as error:
                self.errors.append(error)


def mask_line(line: str, known_values: frozenset[str]) -> str:
    """A line the masking cannot judge, such as one holding a value it cannot hash or nested too deep, is left out
    rather than written as it is, since any line written unmasked would stay in the synced notes folder; any other
    error stops the run as incomplete before the line is written."""
    try:
        return mask_review_output_line(line, known_values)
    except (ValueError, RecursionError) as error:
        return MASKING_FAILURE_LINE.format(kind=type(error).__name__)


def run_codex(command: list[str], answer: TextIO, log: TextIO, start: ReviewerStart) -> int:
    """A stop before Codex ends (Ctrl-C, SIGTERM, SIGHUP) stops Codex too, as subprocess.run does, keeping what the
    answer and log hold so far."""
    known_values = list_known_values()

    with contextlib.ExitStack() as resources:
        resources.enter_context(stop_on_signals())
        process = resources.enter_context(start_codex(command))

        start.mark_started()
        try:
            return copy_outputs(process, answer, log, known_values)
        except BaseException:
            process.kill()
            raise


def start_codex(command: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def copy_outputs(process: subprocess.Popen[bytes], answer: TextIO, log: TextIO, known_values: frozenset[str]) -> int:
    """A run whose answer or log is incomplete fails with its own exit code, naming Codex's, and keeps both files and
    its reservation's running state, since Codex did run."""
    streams = ((process.stdout, answer), (process.stderr, log))
    copies = {stream.fileno(): MaskedLines(target, known_values) for stream, target in streams if stream}
    reason = find_incomplete_reason(process, copies)
    returncode = process.wait()

    if reason:
        print(OUTPUT_INCOMPLETE.format(returncode=returncode, reason=reason), file=sys.stderr)
        return OUTPUT_INCOMPLETE_EXIT
    else:
        return returncode


def find_incomplete_reason(process: subprocess.Popen[bytes], copies: dict[int, MaskedLines]) -> str:
    """Why the answer or log is incomplete, or an empty text when both are whole; a read error stops Codex, whose
    output can no longer be taken."""
    try:
        is_left_open = read_outputs(process, copies)
    except OSError as error:
        process.kill()
        return f"its output could not be read ({type(error).__name__})"
    else:
        errors = [error for copy in copies.values() for error in copy.errors]

        if errors:
            return f"the file could not be written ({type(errors[0]).__name__})"
        elif is_left_open:
            return OUTPUT_LEFT_OPEN
        else:
            return ""


def read_outputs(process: subprocess.Popen[bytes], copies: dict[int, MaskedLines]) -> bool:
    """Reads both outputs in this thread, which a stop signal reaches at once, until each ends or DRAIN_SECONDS after
    Codex ends, since a program Codex started may hold an output open; says whether one was still open then."""
    deadline = math.inf

    with selectors.DefaultSelector() as selector:
        for descriptor in copies:
            selector.register(descriptor, selectors.EVENT_READ)
        while selector.get_map() and time.monotonic() < deadline:
            if deadline == math.inf and process.poll() is not None:
                deadline = time.monotonic() + DRAIN_SECONDS
            for key, _ in selector.select(WAIT_SECONDS):
                read_once(selector, key.fd, copies[key.fd])
        is_left_open = bool(selector.get_map())
    for copy in copies.values():
        copy.finish()
    return is_left_open


def read_once(selector: selectors.BaseSelector, descriptor: int, copy: MaskedLines) -> None:
    data = os.read(descriptor, READ_SIZE)

    if data:
        copy.add(data)
    else:
        selector.unregister(descriptor)


@contextlib.contextmanager
def stop_on_signals() -> Iterator[None]:
    """SIGTERM and SIGHUP stop the run as Ctrl-C does, so Codex stops with it rather than writing on into closed
    pipes; only the main thread may set them."""
    if threading.current_thread() is threading.main_thread():
        previous = {number: signal.signal(number, _stop_on_termination) for number in STOP_SIGNALS}

        try:
            yield
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
    else:
        yield


def report_result(returncode: int, files: RunFiles) -> int:
    answer_path = files.folder / files.answer
    log_path = files.folder / files.log

    if returncode == OUTPUT_INCOMPLETE_EXIT:
        print(
            f"{files.label} failed with exit {returncode} (incomplete output, or Codex's own exit); see {log_path}",
            file=sys.stderr,
        )
        return returncode
    elif returncode != 0:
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
    start = ReviewerStart()

    try:
        with open_new_file(folder_descriptor, answer_file) as answer:
            created.append(answer_file)
            with open_new_file(folder_descriptor, log_file) as log:
                created.append(log_file)
                return run_codex(command, answer, log, start)
    except Exception as error:
        if start.is_started:
            raise IncompleteOutputError(error) from error
        else:
            remove_created_files(folder_descriptor, created)
            raise


def remove_created_files(folder_descriptor: int, created: list[str]) -> None:
    """A file already gone or not removable leaves the error that stopped the run as the one reported."""
    for name in created:
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=folder_descriptor)


def run_on_reservation(brief_text: str, kind: str, files: RunFiles, make_command: CommandMaker) -> int:
    """Start the brief's reservation for this one run, then Codex with its answer and progress in new files."""
    folder_descriptor = os.open(files.folder, os.O_RDONLY)

    try:
        returncode = _run_started(brief_text, kind, folder_descriptor, files, make_command)
    except IncompleteOutputError as error:
        print(
            f"{files.label} stopped after Codex started ({error.describe()}); see {files.folder / files.log}",
            file=sys.stderr,
        )
        returncode = OUTPUT_INCOMPLETE_EXIT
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
    except IncompleteOutputError:
        raise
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


def run_review(brief: Path, root: Path, reviewer: str = GEMINI_REVIEWER, gemini_model: str = gemini.MODEL) -> int:
    brief_text = brief.read_text(encoding=ENCODING)

    check_brief_text(brief_text)
    check_reading_list(brief_text)
    if reviewer == GEMINI_REVIEWER:
        return run_gemini_review(brief, brief_text, Path(os.path.abspath(root)), gemini_model)
    else:
        return run_codex_review(brief, brief_text, root)


def run_codex_review(brief: Path, brief_text: str, root: Path) -> int:
    files = RunFiles(brief.parent, answer_name(brief), log_name(brief), REVIEW_LABEL)
    command = build_command(brief_text, root.resolve(), is_inside_repository(root))

    return run_on_reservation(brief_text, REVIEW_KIND, files, lambda _: command)


def run_gemini_review(brief: Path, brief_text: str, root: Path, model: str) -> int:
    """Gemini keeps no reservation: it runs only reviews, so one of this computer's review slots, its remaining share,
    and its read-only agent are checked before each start, and nothing is written when a check or the size of the
    command refuses, apart from the ledger line a refused start leaves; the slot stays held until the run ends."""
    check_read_first_sizes(brief_text)
    slot = gemini.take_review_slot(Path.home(), topic_of(brief))

    try:
        return _run_gemini_review_in_slot(brief, brief_text, root, slot, model)
    finally:
        slot.close()


def _run_gemini_review_in_slot(brief: Path, brief_text: str, root: Path, slot: gemini.ReviewSlot, model: str) -> int:
    folder = Path(os.path.abspath(brief.parent))
    file_list = folder / f"{ANSWER_PREFIX}{topic_of(brief)}{FILE_LIST_SUFFIX}"
    prompt = _add_reading_note(brief_text, root, file_list)

    gemini.check_argument_size(prompt, "brief")
    gemini.check_reviewer_agent(Path.home())
    limits = gemini.read_limits()
    entry = _start_ledger_entry(brief, model, limits, len(slot.others))

    _check_start(entry, brief_text)
    reviewed = [root, folder, *gemini.list_brief_folders(brief_text)]
    scanned = [*reviewed, *gemini.list_cut_path_folders(brief_text)]
    used = [str(root), str(folder), *gemini.list_brief_paths(brief_text)]
    settings = gemini.build_settings(gemini.list_denied_paths(scanned, used), reviewed)
    command = gemini.build_command(prompt, [root.resolve(), folder.resolve()], settings, model)

    gemini.check_argument_size(settings, "list of refused paths")
    files = RunFiles(folder, answer_name(brief), log_name(brief), REVIEW_LABEL)
    folder_descriptor = os.open(folder, os.O_RDONLY)

    try:
        outcome = _run_gemini_in_new_files(
            folder_descriptor,
            file_list.name,
            files,
            command,
            root,
            slot.list_inherited_descriptors(),
        )
    except IncompleteOutputError as error:
        print(
            f"{files.label} failed with exit {OUTPUT_INCOMPLETE_EXIT}: Gemini ran, but its answer or log could not be "
            f"written whole ({error.describe()}); see {files.folder / files.log}",
            file=sys.stderr,
        )
        _record_end(entry, gemini.LedgerResult.FAILED, gemini.TokenUsage())
        return OUTPUT_INCOMPLETE_EXIT
    except KeyboardInterrupt:
        _record_end(entry, gemini.LedgerResult.INTERRUPTED, gemini.TokenUsage())
        raise
    finally:
        os.close(folder_descriptor)
    returncode = _report_gemini_outcome(outcome, files)
    result = gemini.LedgerResult.ANSWERED if outcome.is_success() else gemini.LedgerResult.FAILED

    _record_end(entry, result, outcome.usage)
    return returncode


def _start_ledger_entry(brief: Path, model: str, limits: "gemini.Limits | None", others: int) -> gemini.LedgerEntry:
    """The ledger keeps each review's cost, as no review's cost had been kept when the week ran out in two days
    (2026-12-23). The line is written when a check refuses the start or the run ends; it starts as interrupted, which
    an interrupt while the file list is written, before agy starts, also leaves, with no tokens."""
    now = datetime.now(timezone.utc)
    started = _format_clock(now)

    return gemini.LedgerEntry(
        topic_of(brief),
        model,
        started,
        started,
        others,
        gemini.LedgerResult.INTERRUPTED,
        gemini.find_pace(limits, now),
        limits,
        gemini.TokenUsage(),
    )


def _check_start(entry: gemini.LedgerEntry, brief_text: str) -> None:
    """A start the share or the pace refuses is kept in the ledger too, so the week's record shows each floor refusal
    and each Carbon review that went to the fallback reviewer."""
    try:
        gemini.check_limits(entry.before, entry.others_running)
        gemini.check_carbon_pace(entry.pace, entry.model, brief_text)
    except gemini.GeminiRefusal as refusal:
        is_pace = isinstance(refusal, gemini.PaceRefusal)
        result = gemini.LedgerResult.REFUSED_BY_PACE if is_pace else gemini.LedgerResult.REFUSED_BY_SHARE

        gemini.record_review(Path.home(), replace(entry, result=result))
        raise
    gemini.warn_pace(entry.pace, entry.model)


def _record_end(entry: gemini.LedgerEntry, result: gemini.LedgerResult, usage: gemini.TokenUsage) -> None:
    """Recorded after the outcome is reported, and without reading the share again, so the ledger never delays or
    changes a finished review."""
    gemini.record_review(Path.home(), replace(entry, ended=_read_clock(), result=result, usage=usage))


def _read_clock() -> str:
    return _format_clock(datetime.now(timezone.utc))


def _format_clock(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _run_gemini_in_new_files(
    folder_descriptor: int,
    file_list: str,
    files: RunFiles,
    command: list[str],
    root: Path,
    inherited: tuple[int, ...],
) -> gemini.ReviewOutcome:
    """Remove the files this run created when Gemini never ran, so a failed start leaves no empty answer."""
    created: list[str] = []
    start = ReviewerStart()

    try:
        with open_new_file(folder_descriptor, file_list) as listing:
            created.append(file_list)
            listing.write(_read_file_names(root))
        with open_new_file(folder_descriptor, files.answer) as answer:
            created.append(files.answer)
            with open_new_file(folder_descriptor, files.log) as log:
                created.append(files.log)
                return _run_gemini(command, root, answer, log, inherited, start)
    except Exception as error:
        if start.is_started:
            raise IncompleteOutputError(error) from error
        else:
            remove_created_files(folder_descriptor, created)
            raise
    except BaseException:
        if not start.is_started:
            remove_created_files(folder_descriptor, created)
        raise


def _run_gemini(
    command: list[str],
    root: Path,
    answer: TextIO,
    log: TextIO,
    inherited: tuple[int, ...],
    start: ReviewerStart,
) -> gemini.ReviewOutcome:
    """agy runs in a process group of its own, stopped whole when it outlives its own print timeout or this script is
    interrupted, so a hung or abandoned run cannot keep spending the share; it also holds the review slot's lock, so a
    run this script could not stop still counts until it ends."""
    with subprocess.Popen(
        command,
        cwd=root.resolve(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=ENCODING,
        errors="replace",
        start_new_session=sys.platform != gemini.WINDOWS,
        pass_fds=inherited,
    ) as process:
        start.mark_started()
        try:
            output, errors = process.communicate(timeout=gemini.OUTER_TIMEOUT_SECONDS)
            is_timed_out = False
        except subprocess.TimeoutExpired:
            output, errors = _stop_run(process)
            errors += f"\nrun-review: stopped agy after {gemini.OUTER_TIMEOUT_SECONDS // 60} minutes\n"
            is_timed_out = True
        except BaseException:
            _stop_run(process)
            raise
    outcome = gemini.read_outcome(output.splitlines(), process.returncode, is_timed_out)
    known_values = list_known_values()

    write_masked(log, output, known_values)
    write_masked(log, errors, known_values)
    write_masked(answer, outcome.answer, known_values)
    return outcome


def write_masked(target: TextIO, text: str, known_values: frozenset[str]) -> None:
    """Gemini's answer and event stream reach this script whole, so they are masked a line at a time as Codex's are,
    before any of it is written to the synced notes folder (2026-12-23)."""
    target.writelines(mask_line(line, known_values) for line in split_record_lines(text))
    target.flush()


def _stop_run(process: subprocess.Popen[str]) -> tuple[str, str]:
    """Stop agy and every process in its group, then keep what they printed; a process that left the group and holds
    the output open gets a short wait, after which what was read so far is what the log keeps."""
    if sys.platform == gemini.WINDOWS:
        process.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    try:
        return process.communicate(timeout=STOPPED_OUTPUT_WAIT_SECONDS)
    except subprocess.TimeoutExpired as error:
        return _decode_partial_output(error.output), _decode_partial_output(error.stderr)


def _decode_partial_output(output: object) -> str:
    """What a timed-out wait read so far comes as bytes even when the run's output is text."""
    if isinstance(output, bytes):
        return output.decode(ENCODING, errors="replace")
    elif isinstance(output, str):
        return output
    else:
        return ""


def _stop_on_termination(signal_number: int, frame: object) -> None:
    """A stop request, such as a tool's time limit, ends this script through its cleanup, which stops the review run;
    the run sits in its own process group, so the request would not reach it."""
    raise KeyboardInterrupt(f"run-review got signal {signal_number}")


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
    """The reviewer has no folder listing, search, or Git, and the share counts what it newly reads, so the note keeps
    it to the brief's first part, read whole, and to line ranges of large files; it still opens what its judgment
    needs, as the user decided on 2026-11-25 (12-11: reviews that swept the project read 25 to 64 files in 68 to 204
    reads; 12-23: paging through files over 100 KB was 45% of all the week of 2026-12-21 read)."""
    note = (
        "Reading: you read files by absolute path and run no commands; you may ask for several files at once. Read "
        "the brief's 'Read first' files first, each whole rather than in line-range pieces unless the brief gives a "
        "range; one read returns at most 800 lines or 46,080 bytes, so ask for all parts of a 'Read first' file "
        "larger than that in the same turn, by line range or byte offset, and no range past its end. Of any other "
        "file over 100 KB read only the line ranges the brief or your judgment points to, never the whole file page "
        "by page, since every page counts against the share. Then open other files, from 'Open when "
        "needed' or paths you meet, only where your judgment needs them, and list in your answer what you opened and "
        "why. Do not read through the project to find other occurrences or history: use the search and history files "
        f"the brief gives, and name a missing one as a gap in the brief. The project root is {root}; its tracked files "
        f"are listed, relative to the root, in {file_list}, to open only to check a path. Put your whole review in "
        "your final reply."
    )

    return f"{note}\n\n{brief_text}"


def check_reading_list(brief_text: str) -> None:
    """Every file the reviewer reads first is new input the share counts before any judgment (2026-12-11: briefs
    naming 17 to 53 paths); 'Large brief: <reason>' lets a change that needs them all through."""
    paths, has_heading = list_read_first_paths(brief_text)

    if len(paths) > MAXIMUM_READ_FIRST_PATHS and not LARGE_BRIEF_LINE.search(brief_text):
        raise ValueError(
            f"{_describe_read_first(has_heading)} {len(paths)} files, more than {MAXIMUM_READ_FIRST_PATHS}; put the "
            "diff and the main changed files or sections under a 'Read first' heading, the rest under 'Open when "
            "needed', or add a line 'Large brief: <reason>' when the review needs them all"
        )


def check_read_first_sizes(brief_text: str) -> None:
    """Gemini pages a file over 100 KB named whole in 'Read first' through in full, as it cannot search (2026-12-23:
    nearly half of all the week of 2026-12-21 read); a line range, or a diff, which is the work itself, is read as
    named, and 'Whole large file: <reason>' lets a review that needs the whole file through."""
    names, has_heading = _list_read_first_names(brief_text)
    named = [*names, *_list_read_first_home_paths(brief_text)]
    whole = {name for name in named if _find_local_path(name) == name and not name.endswith(DIFF_SUFFIXES)}
    large = sorted(path for path in whole if os.path.isfile(path) and os.path.getsize(path) > LARGE_READ_FIRST_BYTES)

    if large and not WHOLE_LARGE_FILE_LINE.search(brief_text):
        raise ValueError(
            f"{_describe_read_first(has_heading)} {', '.join(large)} whole, over {LARGE_READ_FIRST_BYTES:,} bytes; put "
            "first only the parts the work turns on with their surroundings (that file's diff with 50 lines of "
            "context, an excerpt in the work-data folder, or line ranges written <path>:<first>-<last>) and the whole "
            "file under 'Open when needed', or add a line 'Whole large file: <reason>' when the review needs it whole"
        )


def _describe_read_first(has_heading: bool) -> str:
    return "the brief's 'Read first' part names" if has_heading else "the brief has no 'Read first' heading and names"


def list_read_first_paths(brief_text: str) -> tuple[set[str], bool]:
    """The local files under the 'Read first' heading, or in the whole brief when it has none, each once whatever line
    range or link form names it, and whether the heading was there."""
    names, has_heading = _list_read_first_names(brief_text)

    return _find_local_paths(names), has_heading


def _list_read_first_names(brief_text: str) -> tuple[list[str], bool]:
    """Each path the 'Read first' part names as written, with any line range."""
    lines, has_heading = _find_read_first_lines(brief_text.splitlines())

    return gemini.list_named_paths("\n".join(lines)), has_heading


def _list_read_first_home_paths(brief_text: str) -> list[str]:
    """Each `~/` path the 'Read first' part names, expanded, so a large installed copy named that way is counted too."""
    lines, _ = _find_read_first_lines(brief_text.splitlines())

    return [os.path.expanduser(path) for path in HOME_PATH.findall("\n".join(lines))]


def _find_local_paths(names: list[str]) -> set[str]:
    return {path for name in names if (path := _find_local_path(name))}


def _find_read_first_lines(lines: list[str]) -> tuple[list[str], bool]:
    """The part runs to the next heading at its level or above, or to the 'Open when needed' heading at any level."""
    headings = _mark_heading_lines(lines)

    for index, line in enumerate(lines):
        heading = READ_FIRST_HEADING.match(line) if headings[index] else None

        if heading:
            level = len(heading.group(1))
            ends = (
                later for later in range(index + 1, len(lines)) if headings[later] and _is_part_end(lines[later], level)
            )
            end = next(ends, len(lines))

            return lines[index + 1 : end], True
    return lines, False


def _mark_heading_lines(lines: list[str]) -> list[bool]:
    """Whether each line is a heading; a line inside a fenced code block, such as a shell comment, is not."""
    marks: list[bool] = []
    is_inside_code = False

    for line in lines:
        if CODE_FENCE.match(line):
            is_inside_code = not is_inside_code
        marks.append(not is_inside_code and bool(MARKDOWN_HEADING.match(line)))
    return marks


def _is_part_end(line: str, level: int) -> bool:
    heading = MARKDOWN_HEADING.match(line)

    return bool(OPEN_WHEN_NEEDED_HEADING.match(line)) or (heading is not None and len(heading.group(1)) <= level)


def _find_local_path(named: str) -> str:
    """The named path without its line range, or nothing for a one-part name such as a slash command."""
    path = gemini.LINE_REFERENCE.sub("", named)

    if "/" not in path[1:]:
        return ""
    else:
        return path


def main(argv: list[str]) -> int:
    arguments = parse_arguments(argv)

    try:
        check_arguments(arguments.brief, arguments.root)
        gemini_model = gemini.CARBON_MODEL if arguments.carbon else gemini.MODEL

        with stop_on_signals():
            return run_review(arguments.brief, arguments.root, arguments.reviewer, gemini_model)
    except (budget.RunRefusal, gemini.GeminiRefusal, OSError, ValueError) as error:
        print(f"run-review: {describe_failure(error, REVIEW_OUTCOME)}", file=sys.stderr)
        return REFUSED_EXIT


def describe_failure(error: Exception, outcome: str) -> str:
    """Why a run did not start or finish, for a failure raised before or around Codex; `outcome` names what did not
    happen, such as "the review did not run". Only a failure to create the run's own files is reported as one; any
    other names the file and the system's reason, since an unreadable file in the reviewed folder was once reported as
    an answer file that could not be written (plan-guard-misreads-3, 2026-12-21)."""
    if isinstance(error, budget.RunRefusal):
        return f"Codex did not start: {error}."
    elif isinstance(error, gemini.GeminiRefusal):
        return f"Gemini did not start: {error}."
    elif isinstance(error, RunFileError):
        return f"the answer and log files could not be written ({error.strerror}: {error.filename}), so {outcome}."
    elif isinstance(error, FileExistsError):
        return f"{error.filename} already exists, so {outcome}; give it a new topic."
    elif isinstance(error, FileNotFoundError):
        return f"{describe_missing(error.filename)}, so {outcome}."
    elif isinstance(error, UnicodeDecodeError):
        return "the brief is not UTF-8 text, so it cannot be sent."
    elif isinstance(error, OSError):
        return f"{error.filename or 'a file'} could not be read or written ({error.strerror or error}), so {outcome}."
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
