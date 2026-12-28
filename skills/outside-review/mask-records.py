"""Mask the design-tool capture addresses and phone numbers that review records written before the review tools masked
them still hold.

The review tools mask capture addresses as they write (2026-12-23), and phone numbers from 2026-12-28; records written
earlier, such as conversation texts and review logs in the notes and work-data folders, still hold them. This finds,
under each folder given, the regular text files that hold one, or reads each record file given by itself, and masks only
those values, with the same functions the tools use, so a JSON line stays one valid JSON line and no other text changes. Phone numbers are masked only in what
the tools wrote for or from a reviewer (conversation texts and their masked copies, the reviewers' answers and logs),
the records that carried store numbers from tool results to another vendor, so a report or rule that names a public
office's number on purpose keeps it. Bytes that are not UTF-8, as in a record cut into fixed-size chunks, stay as
they are. It never follows a link and leaves alone a file changed in the last ten minutes, which a running session may
still write, or one that changes while it is masked, naming and counting each, and counts a folder it cannot read as
a failure. A file is written through a temporary
file in its own folder and a rename, keeping its permissions and line endings, so no unmasked copy is kept. It prints
counts only, never a value. Without --apply it changes nothing and prints what it would change.

Usage: mask-records.py [--apply] <folder or record file> [<folder or record file> ...]
"""

import argparse
import contextlib
import os
import re
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from phone_numbers import PhoneMask, mask_phone_line, mask_phone_text, split_record_lines
from secret_text import count_capture_addresses, mask_capture_addresses

ENCODING = "utf-8"
# Keeps bytes that are not UTF-8 through the read and the write unchanged.
UNDECODABLE_BYTES = "surrogateescape"
RECORD_SUFFIXES = frozenset({".md", ".log", ".txt", ".jsonl", ".json"})
# The names the review tools write: transcript-text.py's text, transcript-<topic>.md, and its masked copy; the
# runners' answer and log, review-<topic>.md and .log, and codex-result-<topic>.md and .log.
CONVERSATION_TEXT_PREFIX = "transcript-"
REVIEWER_OUTPUT_PREFIXES = ("review-", "codex-result-")
TEXT_SUFFIX = ".md"
LOG_SUFFIX = ".log"
MASKED_COPY_SUFFIX = ".masked.jsonl"
LINE_RECORD_SUFFIXES = (".jsonl", LOG_SUFFIX)
# transcript-text.py opens its text with this line, and texts written before it did open with the first entry's
# heading ("## L3 user 2026-11-13T…"); a note someone named transcript-<topic>.md opens with neither.
CONVERSATION_TEXT_OPENING = re.compile(r"\A\s*(?:Line numbers point into |## L\d+ )")
RECENT_SECONDS = 600
TEMPORARY_PREFIX = ".mask-records-"
REFUSED_EXIT = 2
FAILED_EXIT = 1
LINK_REASON = "a link, not followed"
NOT_REGULAR_REASON = "not a regular file"
RECENT_REASON = "changed in the last ten minutes"
CHANGED_REASON = "changed while it was masked"
WRITE_FAILED_REASON = "could not be read or written"
DRY_RUN_NOTE = " (dry run; add --apply to write)"


@dataclass(frozen=True)
class FileState:
    """What tells a file apart from the one read: another writer that replaces or appends to it changes one of them."""

    inode: int
    modified: int
    size: int


@dataclass(frozen=True)
class RecordMask:
    """A record's text with its values masked, and how many of each it held."""

    text: str
    addresses: int
    phone_numbers: int

    def has_values(self) -> bool:
        return self.addresses > 0 or self.phone_numbers > 0


@dataclass
class TargetTotals:
    target: Path
    files: int = 0
    addresses: int = 0
    phone_numbers: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def add_skip(self, path: Path, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        print(f"{path}: skipped, {reason}")

    def has_failure(self) -> bool:
        return WRITE_FAILED_REASON in self.skipped or CHANGED_REASON in self.skipped


def list_candidate_files(folder: Path, totals: TargetTotals) -> Iterator[Path]:
    """A link to a folder is never entered, and is named and counted as a link to a file is; a folder that cannot be
    read is counted as a failure rather than passed over."""

    def count_unreadable(error: OSError) -> None:
        totals.add_skip(Path(error.filename or folder), WRITE_FAILED_REASON)

    for directory, folders, names in os.walk(folder, onerror=count_unreadable):
        for name in sorted(folders):
            if (Path(directory) / name).is_symlink():
                totals.add_skip(Path(directory) / name, LINK_REASON)
        for name in sorted(names):
            path = Path(directory) / name

            if path.suffix in RECORD_SUFFIXES:
                yield path


def read_state(path: Path) -> FileState:
    details = path.lstat()

    return FileState(details.st_ino, details.st_mtime_ns, details.st_size)


def read_text(path: Path) -> str:
    with open(path, encoding=ENCODING, errors=UNDECODABLE_BYTES, newline="") as reader:
        return reader.read()


def replace_file(path: Path, text: str, state: FileState) -> bool:
    """Writes only when the file is still the one read, and says whether it did; the temporary file is removed when
    the write fails or the file changed, so either leaves the record as it was."""
    mode = stat.S_IMODE(path.lstat().st_mode)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=TEMPORARY_PREFIX)

    try:
        with os.fdopen(descriptor, "w", encoding=ENCODING, errors=UNDECODABLE_BYTES, newline="") as writer:
            writer.write(text)
        os.chmod(temporary, mode)
        if read_state(path) == state:
            os.replace(temporary, path)
            return True
        else:
            os.unlink(temporary)
            return False
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def mask_target(target: Path, is_applied: bool, now: float) -> TargetTotals:
    """A folder is walked for its record files; a record file given by itself is masked alone, so a project can mask
    one record without the others beside it."""
    totals = TargetTotals(target)
    paths = list_candidate_files(target, totals) if is_plain_folder(target) else iter([target])

    for path in paths:
        try:
            mask_file(path, is_applied, now, totals)
        except OSError:
            totals.add_skip(path, WRITE_FAILED_REASON)
    return totals


def mask_file(path: Path, is_applied: bool, now: float, totals: TargetTotals) -> None:
    """A link or a special file such as a pipe is never opened, so the walk neither leaves the folder nor waits on
    one."""
    details = path.lstat()

    if stat.S_ISLNK(details.st_mode):
        totals.add_skip(path, LINK_REASON)
    elif not stat.S_ISREG(details.st_mode):
        totals.add_skip(path, NOT_REGULAR_REASON)
    elif now - details.st_mtime < RECENT_SECONDS:
        if mask_record(path, read_text(path)).has_values():
            totals.add_skip(path, RECENT_REASON)
    else:
        mask_regular_file(path, is_applied, totals)


def mask_regular_file(path: Path, is_applied: bool, totals: TargetTotals) -> None:
    state = read_state(path)
    masked = mask_record(path, read_text(path))

    if masked.has_values():
        if is_applied and not replace_file(path, masked.text, state):
            totals.add_skip(path, CHANGED_REASON)
        else:
            totals.files += 1
            totals.addresses += masked.addresses
            totals.phone_numbers += masked.phone_numbers
            print(f"{path}: {describe_counts(masked.addresses, masked.phone_numbers)} {make_verb(is_applied)}")


def mask_record(path: Path, text: str) -> RecordMask:
    """Capture addresses in every record, and phone numbers only in what the tools wrote for or from a reviewer, a
    line at a time in a JSON-lines copy or a log, so each JSON line is masked in its parsed strings and stays valid."""
    addresses = count_capture_addresses(text)
    without_addresses = mask_capture_addresses(text) if addresses else text
    masked = (
        mask_review_phone_numbers(path, without_addresses)
        if is_reviewer_record(path, text)
        else PhoneMask(without_addresses, 0)
    )

    return RecordMask(masked.text, addresses, masked.numbers)


def mask_review_phone_numbers(path: Path, text: str) -> PhoneMask:
    if path.name.endswith(LINE_RECORD_SUFFIXES):
        lines = [mask_phone_line(line) for line in split_record_lines(text)]

        return PhoneMask("".join(line.text for line in lines), sum(line.numbers for line in lines))
    else:
        return mask_phone_text(text)


def describe_counts(addresses: int, phone_numbers: int) -> str:
    return f"{addresses} addresses, {phone_numbers} phone numbers"


def make_verb(is_applied: bool) -> str:
    return "masked" if is_applied else "to mask"


def describe_totals(totals: TargetTotals, is_applied: bool) -> str:
    verb = make_verb(is_applied) + ("" if is_applied else DRY_RUN_NOTE)
    skipped = "".join(f", {count} skipped ({reason})" for reason, count in sorted(totals.skipped.items()))

    return f"{totals.target}: {totals.files} files, {describe_counts(totals.addresses, totals.phone_numbers)} {verb}{skipped}"


def is_reviewer_record(path: Path, text: str) -> bool:
    """A masked copy, a conversation text written beside its masked copy or named and opened as transcript-text.py
    writes one, a runner's log, or a runner's answer, which is written beside its log; a brief or packet has no log
    beside it."""
    if path.name.endswith(MASKED_COPY_SUFFIX):
        return True
    elif path.suffix == LOG_SUFFIX:
        return path.name.startswith(REVIEWER_OUTPUT_PREFIXES)
    elif path.suffix == TEXT_SUFFIX:
        return (
            (path.name.startswith(CONVERSATION_TEXT_PREFIX) and CONVERSATION_TEXT_OPENING.match(text) is not None)
            or is_plain_file(path.with_suffix(MASKED_COPY_SUFFIX))
            or (path.name.startswith(REVIEWER_OUTPUT_PREFIXES) and is_plain_file(path.with_suffix(LOG_SUFFIX)))
        )
    else:
        return False


def is_plain_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def is_plain_folder(path: Path) -> bool:
    """A link to a folder is not one, so the walk never leaves the folder it was given."""
    return stat.S_ISDIR(read_mode(path))


def check_targets(targets: list[Path]) -> None:
    """A folder or file given as a link is refused too, since the walk would follow it, and so is a file whose name
    no record has, as the walk passes it over."""
    refused = [str(target) for target in targets if not is_target(target)]

    if refused:
        raise ValueError(f"Not a folder or a record file: {', '.join(refused)}")


def is_target(path: Path) -> bool:
    mode = read_mode(path)

    return stat.S_ISDIR(mode) or (stat.S_ISREG(mode) and path.suffix in RECORD_SUFFIXES)


def read_mode(path: Path) -> int:
    """A path that cannot be read, or whose folder cannot be, reads as nothing there, so it is refused or skipped
    rather than stopping the run; a link is read as a link, never followed."""
    try:
        return path.lstat().st_mode
    except OSError:
        return 0


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Mask capture addresses and phone numbers left in review records.")

    parser.add_argument("--apply", action="store_true", help="write the masked files; without it nothing changes")
    parser.add_argument(
        "targets",
        nargs="+",
        type=Path,
        help="folders to look through and record files to mask alone, links not followed",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    arguments = parse_arguments(argv)
    now = time.time()

    try:
        check_targets(arguments.targets)
    except ValueError as error:
        print(f"mask-records: {error}", file=sys.stderr)
        return REFUSED_EXIT
    else:
        totals = [mask_target(target, arguments.apply, now) for target in arguments.targets]

        print("\n".join(describe_totals(target_totals, arguments.apply) for target_totals in totals))
        return FAILED_EXIT if any(target_totals.has_failure() for target_totals in totals) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
