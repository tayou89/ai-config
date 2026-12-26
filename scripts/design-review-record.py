#!/usr/bin/env python3
"""Mark a task's independent review of protected design pages as finished, so the page guard lifts for this agent.

    design-review-record.py --file-key <design file key> --packet <review packet file>

The page guard hook keeps design-tool writes off a project's protected design
pages until the agent that writes has a review record for the file
(`design_pages.py`). This tool checks its input and prints a marker line; the
hook reads that line after a Bash tool call that ran this tool for the same
file key (a shell call inside a REPL script counts, a terminal tab does not)
and writes the record for the session and the agent that ran the command,
which this tool cannot tell, so a review recorded by one subagent does not lift
the guard for another. The hook's notice after the call says whether it wrote
the record. The record is the agent's own statement that the review it names is
finished: the packet must be an existing file, and a record whose packet is
later removed no longer counts, but nothing checks what the packet says.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from design_pages import FILE_KEY_PATTERN, ReviewClaim, is_review_packet, make_record_line

_EXIT_MARKED = 0
_EXIT_INVALID = 1
_MESSAGE_PREFIX = "design-review-record: "


class _RecordInputError(Exception):
    pass


def main(arguments: Sequence[str] | None = None) -> int:
    parsed = _parse_arguments(arguments)

    try:
        packet = Path(parsed.packet).expanduser().resolve()

        _check_record_input(parsed.file_key, packet)
    except (_RecordInputError, OSError) as error:
        print(f"{_MESSAGE_PREFIX}{error}", file=sys.stderr)
        return _EXIT_INVALID
    else:
        print(make_record_line(ReviewClaim(parsed.file_key, packet)))
        return _EXIT_MARKED


def _parse_arguments(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Mark a finished review of protected design pages.")

    parser.add_argument("--file-key", required=True, help="the design file's key, as in its web link")
    parser.add_argument("--packet", required=True, help="the review packet file of the finished review")
    return parser.parse_args(arguments)


def _check_file_key(file_key: str) -> None:
    if not FILE_KEY_PATTERN.fullmatch(file_key):
        raise _RecordInputError(f"{file_key!r} is not a design file key (22 to 128 letters and digits)")


def _check_packet(packet: Path) -> None:
    if not is_review_packet(packet):
        raise _RecordInputError(f"{packet} is not a non-empty file; name the packet of the finished review")


def _check_record_input(file_key: str, packet: Path) -> None:
    _check_file_key(file_key)
    _check_packet(packet)


if __name__ == "__main__":
    sys.exit(main())
