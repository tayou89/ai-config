"""Write a Claude transcript as plain conversation text for a reviewer, and a masked copy of the transcript itself.

Keeps user and assistant text and one line per tool call. Tool results, images,
system reminders, and meta messages become markers that give their size and their
line number, so the reviewer opens that line only when it needs the detail. Thinking
blocks are left out. Every text it writes goes through the shared secret masking for
records, which also hides design-tool capture addresses, since the text goes to
another vendor and stays in the work-data folder (2026-12-07), and then through the
phone-number masking of phone_numbers.py, since a tool's result can quote a store's
number that the user decided to keep nowhere (2026-12-27). The markers' line
numbers point into the copy of the transcript it writes beside the text, with the
same lines and the same masking, so the reviewer never needs the original. Prints one JSON line with the sizes.
Usage: transcript-text.py <transcript.jsonl> <output.md>
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

from phone_numbers import mask_review_record_line, mask_review_text
from secret_reads import list_known_values
from secret_text import MASK_MARK_PATTERN

CONVERSATION_TYPES = ('user', 'assistant')
REMINDER_PATTERN = re.compile(r'<system-reminder>.*?</system-reminder>', re.DOTALL)
TOOL_INPUT_KEYS = ('command', 'file_path', 'pattern', 'url', 'query', 'prompt', 'description')
TOOL_INPUT_LIMIT = 200
USAGE = 'usage: transcript-text.py <transcript.jsonl> <output.md>'
ENCODING = 'utf-8'
COPY_SUFFIX = '.masked.jsonl'
# A cut that split a character pair leaves half of it, which UTF-8 cannot hold; its JSON escape stays valid.
UNPAIRED_SURROGATES = 'backslashreplace'
MASKING_FAILURE_TEXT = '[left out: the masking could not judge this text]'
MASKING_FAILURE_ENTRY = json.dumps({'type': 'left-out', 'reason': MASKING_FAILURE_TEXT}) + '\n'

Mask = Callable[[str], str]


def parse_entry(line: str) -> Any:
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def mask_copy_line(line: str, known_values: frozenset[str]) -> str:
    """The copy keeps one valid JSON line for each line of the transcript, a line it cannot mask included."""
    try:
        return mask_review_record_line(line, known_values)
    except (ValueError, RecursionError):
        return MASKING_FAILURE_ENTRY


def replace_reminders(text: str) -> str:
    return REMINDER_PATTERN.sub(lambda match: f'[system reminder: {len(match.group(0)):,} chars]', text)


def cut_masked(text: str) -> str:
    """Cut after masking, so a cut never leaves part of a secret; a cut that falls inside a mask moves before it."""
    crossing = [found for found in MASK_MARK_PATTERN.finditer(text) if found.start() < TOOL_INPUT_LIMIT < found.end()]

    return text[: crossing[0].start()] if crossing else text[:TOOL_INPUT_LIMIT]


def describe_tool_use(block: dict[str, Any], mask: Mask) -> str:
    tool_input = block.get('input') or {}
    detail = next((str(tool_input[key]) for key in TOOL_INPUT_KEYS if tool_input.get(key)), '')

    return f'[tool call {block.get("name")}: {cut_masked(mask(detail))}]'


def render_block(block: dict[str, Any], line_number: int, mask: Mask) -> str:
    kind = block.get('type')

    if kind == 'text':
        return replace_reminders(block.get('text', ''))
    elif kind == 'tool_use':
        return describe_tool_use(block, mask)
    elif kind == 'tool_result':
        size = len(json.dumps(block.get('content'), ensure_ascii=False))

        return f'[tool result: {size:,} chars, line {line_number}]'
    elif kind == 'image':
        return f'[image, line {line_number}]'
    else:
        return ''


def render_body(entry: dict[str, Any], line_number: int, mask: Mask) -> str:
    content = (entry.get('message') or {}).get('content')

    if entry.get('isMeta'):
        return f'[meta message: {len(json.dumps(content, ensure_ascii=False)):,} chars, line {line_number}]'
    elif isinstance(content, str):
        return replace_reminders(content)
    else:
        parts = (render_block(block, line_number, mask) for block in content or [])

        return '\n'.join(part for part in parts if part.strip())


def find_speaker(entry: dict[str, Any]) -> str | None:
    content = (entry.get('message') or {}).get('content')
    is_tool_result_only = isinstance(content, list) and all(block.get('type') == 'tool_result' for block in content)

    return 'assistant' if is_tool_result_only else entry.get('type')


def make_copy_path(target: str) -> Path:
    return Path(target).with_suffix(COPY_SUFFIX)


def check_paths_apart(source: str, target: str) -> None:
    """Opening the text or the copy for writing empties it first, so neither may be the transcript itself, through a
    link or a hard link included, nor the two the same file."""
    outputs = [Path(target), make_copy_path(target)]

    if any(is_same_file(Path(source), output) for output in outputs) or is_same_file(*outputs):
        raise ValueError(f'The output would overwrite the transcript or itself: {target}')


def is_same_file(first: Path, second: Path) -> bool:
    if first.resolve() == second.resolve():
        return True
    else:
        return first.exists() and second.exists() and os.path.samefile(first, second)


def convert_transcript(source: str, target: str) -> int:
    known_values = list_known_values()
    copy_path = make_copy_path(target)
    speaker, entry_count = None, 0

    def mask(text: str) -> str:
        """A text the masking cannot judge, such as JSON nested deeper than Python can parse, is left out rather
        than written as it is (review of the code, 2026-12-23)."""
        try:
            return mask_review_text(text, known_values)
        except (ValueError, RecursionError):
            return MASKING_FAILURE_TEXT

    with contextlib.ExitStack() as files:
        reader = files.enter_context(open(source, encoding=ENCODING, errors='replace'))
        writer = files.enter_context(open(target, 'w', encoding=ENCODING, errors=UNPAIRED_SURROGATES))
        copy = files.enter_context(open(copy_path, 'w', encoding=ENCODING, errors=UNPAIRED_SURROGATES))

        writer.write(f'Line numbers point into {copy_path.name}, the transcript with the same masking.\n')
        for line_number, line in enumerate(reader, start=1):
            entry = parse_entry(line)

            copy.write(mask_copy_line(line, known_values))
            if isinstance(entry, dict) and entry.get('type') in CONVERSATION_TYPES:
                body = render_body(entry, line_number, mask)

                if body:
                    current = find_speaker(entry)

                    if current != speaker:
                        writer.write(f'\n## L{line_number} {current} {entry.get("timestamp", "")}\n')
                        speaker = current
                    writer.write(mask(body) + '\n')
                    entry_count += 1
    return entry_count


def main() -> int:
    if len(sys.argv) == 3:
        source, target = sys.argv[1], sys.argv[2]

        try:
            check_paths_apart(source, target)
        except ValueError as error:
            print(f'transcript-text: {error}', file=sys.stderr)
            return 2
        else:
            entry_count = convert_transcript(source, target)
            summary = {
                'source_bytes': os.path.getsize(source),
                'text_bytes': os.path.getsize(target),
                'masked_copy': str(make_copy_path(target)),
                'entries': entry_count,
            }

            print(json.dumps(summary))
            return 0
    else:
        print(USAGE, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
