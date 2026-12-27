#!/usr/bin/env python3
"""Find the user's past answers before asking, and record an answer once its meaning is clear.

Usage:
  past-answers.py find <words> [--limit N]
  past-answers.py add --target T --answer A --relation R --scope S --source SOURCE [--conditions C] [--reading R]
  past-answers.py export
  past-answers.py remask [--apply] [files ...]

The question log, every notes index's table rows, and memory are searched by
shared words. A decision recorded with `add` is the only kind of match that
may be acted on as given; the rest are leads whose source must be read. `add`
and `export` also refresh this computer's copy of its decisions in the notes
folder, kept there for the knowledge vault to collect once it registers it.
`remask` counts the entries the current masking would change in the question
log's records, or in the files given, and writes them with --apply.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import question_log

_DEFAULT_LIMIT = 8
_FIND_COMMAND = question_log.FIND_COMMAND
_ADD_COMMAND = "add"
_EXPORT_COMMAND = "export"
_REMASK_COMMAND = "remask"
_FIND_MINIMUM_SCORE = 2
_EXIT_INCOMPLETE = 3
_READING_NOTE = "a reading holds only what the answer leaves open; a matter the answer settles, the target's or another, gets its own add and is not asked again"


def main(arguments: list[str]) -> int:
    parsed = _make_parser().parse_args(arguments)

    if parsed.command == _FIND_COMMAND:
        return _print_matches(" ".join(parsed.words), parsed.limit)
    elif parsed.command == _EXPORT_COMMAND:
        return _export()
    elif parsed.command == _REMASK_COMMAND:
        return _remask(parsed.files, parsed.apply)
    else:
        reading = parsed.reading.strip()
        failure = question_log.add_decision(
            parsed.target,
            parsed.answer,
            parsed.relation,
            parsed.scope,
            parsed.source,
            parsed.conditions,
            reading,
        )

        return _report_added(failure, bool(reading))


def _export() -> int:
    try:
        print(f"copied to {question_log.export_decisions()}")
        return 0
    except FileNotFoundError:
        print("no decisions are recorded on this computer yet, so nothing was copied")
        return 0
    except question_log.EXPORT_ERRORS as error:
        print(f"the notes copy failed ({error.__class__.__name__}: {error}); the decisions here are unchanged")
        return _EXIT_INCOMPLETE


def _remask(files: list[str], apply: bool) -> int:
    """Prints each file's count of changed entries and a total; a file left as it is says why and makes the exit 3,
    so a caller runs again for it."""
    paths = [Path(name) for name in files] or question_log.list_remask_files()
    results = [question_log.remask_file(path, apply) for path in paths]
    verb = "masked again" if apply else "to mask again"

    for result in results:
        note = f" ({result.note})" if result.note else ""

        print(f"{result.path}: {result.changed} entries {verb}{note}")
    print(f"total: {sum(result.changed for result in results)} entries {verb} in {len(results)} files")
    return _EXIT_INCOMPLETE if any(result.note for result in results) else 0


def _report_added(failure: str | None, has_reading: bool) -> int:
    """The decision is kept either way, so the exit stays 0 and a caller never adds it twice by retrying. A reading
    gets a note because on 2026-12-23 one turned the user's hedged choice into a question to ask again."""
    if failure is None:
        print("recorded")
    else:
        print(f"recorded here, but the notes copy failed ({failure}); run past-answers.py export once it is fixed")
    if has_reading:
        print(_READING_NOTE)
    return 0


def _print_matches(text: str, limit: int) -> int:
    search = question_log.find_matches(text, _FIND_MINIMUM_SCORE, limit)

    for match in search.matches:
        print(
            f"[{match.source}] {match.date or 'undated'} score {match.score}: {match.terms} "
            f"{question_log.mask_secrets(match.text)[:400]}\n  from {match.place}"
        )
    if search.failures:
        print(f"search incomplete, so a missing answer is not no answer: {'; '.join(search.failures)}")
        return _EXIT_INCOMPLETE
    elif not search.matches:
        print("no match (a search with other words may still find one)")
        return 0
    else:
        return 0


def _make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Find or record the user's past answers.")
    commands = parser.add_subparsers(dest="command", required=True)
    finder = commands.add_parser(_FIND_COMMAND)
    adder = commands.add_parser(_ADD_COMMAND)

    remasker = commands.add_parser(_REMASK_COMMAND)

    commands.add_parser(_EXPORT_COMMAND)
    finder.add_argument("words", nargs="+")
    finder.add_argument("--limit", type=int, default=_DEFAULT_LIMIT)
    adder.add_argument("--target", required=True)
    adder.add_argument("--answer", required=True, help="the user's words, quoted")
    adder.add_argument("--relation", required=True, choices=question_log.RELATIONS)
    adder.add_argument("--scope", required=True, choices=question_log.SCOPES)
    adder.add_argument(
        "--source",
        required=True,
        help="session or transcript and line where the user answered",
    )
    adder.add_argument("--conditions", default="", help="only limits the user stated")
    adder.add_argument("--reading", default="", help="your own narrower reading of the answer, shown apart from it")
    remasker.add_argument("files", nargs="*", help="record files; the question log's own records when none are given")
    remasker.add_argument("--apply", action="store_true", help="write the changes; without it only counts")
    return parser


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
