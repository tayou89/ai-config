"""Numbers that order the records separate processes on one computer write, whatever the computer's clock does.

Records that order themselves by the times their processes read go wrong when the clock steps back between two
readings, as the WSL laptop's did (kernel log "Time jumped backwards", 2026-12-06): a later record then reads as an
earlier one. A counter file gives each record a number instead. A take appends one byte to the file opened with
O_APPEND, which POSIX makes set the offset to the end of the file and write with no other change to the file in between
(write(), IEEE Std 1003.1-2017), so the offset after the write is a number no other take gets, and a take that starts
after another one ended gets a larger one. The byte is flushed to the disk, through the drive's own cache on macOS,
whose fsync() leaves it there, before its number is used, so a crash cannot give the number out again to a later record
while an earlier record already keeps it. A file cut short by hand behind an intact header is not noticed and would give
numbers out again.

The file starts with a header naming its generation. A counter made anew, because the file was missing, emptied, or
broken, starts a new generation, and numbers of two generations have no order: callers treat such records as of
unknown order, and never take a number of one generation as before or after one of another. Processes that find the
header broken at once make it anew one at a time, each checking it again first, so only one new generation starts.
"""

from __future__ import annotations

import fcntl
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

_HEADER_PREFIX = b"record-order 1 "
_HEADER_END = b"\n"
_GENERATION_LENGTH = 32
_HEADER_LENGTH = len(_HEADER_PREFIX) + _GENERATION_LENGTH + len(_HEADER_END)
_TICK = b"."
_COUNTER_MODE = 0o600
_GENERATION_KEY = "generation"
_NUMBER_KEY = "number"
_TEMPORARY_SUFFIX = ".tmp"
_LOCK_SUFFIX = ".lock"
_COUNTER_FLAGS = os.O_RDWR | os.O_APPEND


@dataclass(frozen=True)
class RecordOrder:
    """A number a counter gave out, with the generation of the counter that gave it."""

    generation: str
    number: int

    def is_before(self, other: RecordOrder) -> bool | None:
        """Whether this number was taken before the other, or None when the two come from different generations."""
        if self.generation == other.generation:
            return self.number < other.number
        else:
            return None


def take_order(counter: Path) -> RecordOrder:
    """The next number of a counter, made with a new generation when it is missing or its header is broken.

    Raises OSError when the counter cannot be made, read, written, or flushed.
    """
    descriptor = _open_counter(counter)
    generation = _read_generation_or_close(descriptor)

    return _take_number(descriptor, generation) if generation is not None else _take_from_new(counter, descriptor)


def try_take_order(counter: Path) -> RecordOrder | None:
    """The next number of a counter, or None when it cannot be taken, so a record still gets written without one."""
    try:
        return take_order(counter)
    except OSError:
        return None


def dump_order(order: RecordOrder | None) -> dict[str, object] | None:
    return {_GENERATION_KEY: order.generation, _NUMBER_KEY: order.number} if order is not None else None


def parse_order(value: object) -> RecordOrder | None:
    """A number as dump_order() keeps it, or None for anything else, so a broken one only leaves its record unordered."""
    generation = value.get(_GENERATION_KEY) if isinstance(value, dict) else None
    number = value.get(_NUMBER_KEY) if isinstance(value, dict) else None

    if isinstance(generation, str) and isinstance(number, int) and not isinstance(number, bool):
        return RecordOrder(generation, number)
    else:
        return None


def _open_counter(counter: Path) -> int:
    try:
        return os.open(counter, _COUNTER_FLAGS)
    except FileNotFoundError:
        _publish_new_counter(counter)
        return os.open(counter, _COUNTER_FLAGS)


def _take_from_new(counter: Path, broken: int) -> RecordOrder:
    """Replace a counter whose header is broken with one of a new generation, unless another process did meanwhile,
    and take the next number."""
    os.close(broken)
    lock = os.open(counter.with_name(f"{counter.name}{_LOCK_SUFFIX}"), os.O_RDWR | os.O_CREAT, _COUNTER_MODE)

    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _take_from_checked(counter)
    finally:
        os.close(lock)


def _take_from_checked(counter: Path) -> RecordOrder:
    """The next number of the counter as it is now, made anew first when its header is still broken."""
    descriptor = os.open(counter, _COUNTER_FLAGS)
    generation = _read_generation_or_close(descriptor)

    if generation is not None:
        return _take_number(descriptor, generation)
    else:
        os.close(descriptor)
        _replace_broken_counter(counter)
        return _take_from_made(counter)


def _take_from_made(counter: Path) -> RecordOrder:
    """The first number of a counter just made anew; one broken again meanwhile raises OSError."""
    descriptor = os.open(counter, _COUNTER_FLAGS)
    generation = _read_generation_or_close(descriptor)

    if generation is not None:
        return _take_number(descriptor, generation)
    else:
        os.close(descriptor)
        raise OSError(f"{counter} was changed while it was made anew")


def _take_number(descriptor: int, generation: str) -> RecordOrder:
    try:
        written = os.write(descriptor, _TICK)
        _flush(descriptor)
        end = os.lseek(descriptor, 0, os.SEEK_CUR)
    finally:
        os.close(descriptor)
    if written == len(_TICK):
        return RecordOrder(generation, end - _HEADER_LENGTH)
    else:
        raise OSError("the record counter took no byte")


def _flush(descriptor: int) -> None:
    """Put what was written on the disk itself: macOS keeps it in the drive's cache through fsync(), and only
    F_FULLFSYNC flushes that cache."""
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
    else:
        os.fsync(descriptor)


def _read_generation_or_close(descriptor: int) -> str | None:
    """The generation of an open counter (_read_generation()); the counter is closed when it cannot be read."""
    try:
        return _read_generation(descriptor)
    except OSError:
        os.close(descriptor)
        raise


def _read_generation(descriptor: int) -> str | None:
    """The generation the counter's header names, or None when the header is broken."""
    header = os.pread(descriptor, _HEADER_LENGTH, 0)
    generation = header[len(_HEADER_PREFIX) : -len(_HEADER_END)]
    is_header = (
        len(header) == _HEADER_LENGTH
        and header.startswith(_HEADER_PREFIX)
        and header.endswith(_HEADER_END)
        and all(character in b"0123456789abcdef" for character in generation)
    )

    return generation.decode() if is_header else None


def _publish_new_counter(counter: Path) -> None:
    """Put a counter of a new generation in place whole where none is, so no take reads a header half written, and
    keep one another process made meanwhile."""
    temporary = _write_new_counter(counter)

    try:
        os.link(temporary, counter)
    except FileExistsError:
        pass
    finally:
        temporary.unlink(missing_ok=True)


def _replace_broken_counter(counter: Path) -> None:
    """Put a counter of a new generation in place whole over a broken one."""
    temporary = _write_new_counter(counter)

    try:
        os.replace(temporary, counter)
    finally:
        temporary.unlink(missing_ok=True)


def _write_new_counter(counter: Path) -> Path:
    """A counter of a new generation in a file beside the counter, on the disk itself; the file is removed again when
    it cannot be written."""
    counter.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f"{counter.name}.", suffix=_TEMPORARY_SUFFIX, dir=counter.parent)
    temporary = Path(name)

    try:
        with os.fdopen(descriptor, "wb") as file:
            os.fchmod(file.fileno(), _COUNTER_MODE)
            file.write(_HEADER_PREFIX + uuid.uuid4().hex.encode() + _HEADER_END)
            file.flush()
            _flush(file.fileno())
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    else:
        return temporary
