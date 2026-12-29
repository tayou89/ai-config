"""Find where a write, a brief, or a command sets a motion's length or easing.

The skill gate asks for the motion skills before such a call. The caller says
what kind of text it is; this module finds the pieces of motion in it (a
declaration, a call, a block, a token line, or a sentence) and compares two
versions: a write counts when the motion it leaves differs from the motion it
found, or when the range an edit changes falls inside a piece of motion, so a
changed duration counts and motion left as it was does not. A time counts only
when it belongs to motion: near a word that names motion, in the clause of a
word that also has other senses, not labeled as a measurement, and in a token
file under keys that name motion or in a value that reads as such a sentence.
It is a text heuristic, not a parser: it reads nothing a command would compute,
and a sentence such as "서버 전환 후 5초" still counts.
"""

from __future__ import annotations

import bisect
import functools
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

# A time starts only where no digit or point stands before it, so a long run of digits is tried once, not at each digit.
_CODE_TIME = r"(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)m?s\b"
# English names are bounded by ASCII characters only, so a Korean particle right after one ("ease-out으로") ends it.
_SHARED_CODE = (
    r"@keyframes\b|cubic-bezier\(|steps\(\d|::view-transition|startViewTransition\s*\(|\.animate\s*\("
    r"|(?<![A-Za-z0-9_.$])animate\s*\(\s*[\w$.\[\]'\"]+\s*,"
    r"|\bgsap\.(?:to|from|fromTo|set|timeline)\s*\(|\banime\s*\(\s*\{"
    r"|<motion\.[A-Za-z]+|\btransition=\{\{|\banimate=\{\{|<animate(?:Transform|Motion)?\b|\bdur=[\"']"
    r"|(?<![A-Za-z0-9_-])(?:duration|delay)-(?:\d{2,4}|\[)"
    r"|(?<![A-Za-z0-9_-])ease-(?:in-out|in|out|linear)(?![A-Za-z0-9_-])"
    r"|(?<![A-Za-z0-9_-])animate-(?:spin|ping|pulse|bounce|none|\[)"
    r"|(?:transition|animation)(?:Duration|Delay|TimingFunction)[\"']?\s*[:=]\s*['\"`\d]"
    r"|(?<![A-Za-z0-9_-])transition\s*:\s*\{\s*(?:duration|delay|ease|type|stiffness)"
    r"|(?<![A-Za-z0-9_-])(?:transition|animation)(?:-[a-z-]+)?\s*:\s*[^;\n{}]*?"
    rf"(?:{_CODE_TIME}|ease|cubic-bezier|linear|steps)"
    rf"|(?<![A-Za-z0-9_-])(?:transition|animation)\s*=\s*['\"`][^'\"`\n]*?(?:{_CODE_TIME}|ease)"
)
# A style sheet's `transition:` is always motion; in a script it is as often a type annotation or a state field.
_STYLE_PROPERTY = r"(?<![A-Za-z0-9_-])(?:transition|animation)(?:-[a-z-]+)?\s*:"
# A word that names visual motion in every sense it has, a compound naming a screen part included; an animation frame
# is a rendering tick, not an animation.
_PLAIN_MOTION_WORDS = (
    r"애니메이션|움직임|(?<!프로)모션|트랜지션|이징|페이드|(?:화면|페이지|장면|모달|메뉴|카드|탭|시트|목록|요소)\s?(?:전환|등장)"
    r"|(?<![A-Za-z])(?:animations?(?!\s*frames?(?![A-Za-z])(?!\s+by\s+frame))"
    r"|animate[ds]?|motion|easing|ease-(?:in-out|in|out)"
    r"|fade(?:-in|-out)?|keyframes|(?:page|view|screen|route|modal|sheet)\s+transitions?|slide[- ](?:in|out|up|down))"
    r"(?![A-Za-z])"
)
# A word as often about other things (전환 a plan switch, 움직이는 시계 a test clock, 사라지면 a test step, a state
# transition, a slide deck), so a time counts for it only inside its own clause, close by, or when the time states a
# length (2026-12-28: "Pro 전환으로 …, 서버 거점 0.02~0.03초").
_SHARED_SENSE_MOTION_WORDS = (
    r"전환|움직이|등장(?!인물)|나타나|사라지|슬라이드|(?<![A-Za-z])(?:transitions?|slides?)(?![A-Za-z])"
)
_MOTION_WORDS = f"{_PLAIN_MOTION_WORDS}|{_SHARED_SENSE_MOTION_WORDS}"
# 초 right after a number is seconds; after a space it may start a word
# (초안 a draft, 초과 excess, 초대 an invitation).
_TIME_VALUE = (
    r"(?<![A-Za-z0-9_.])(?:\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s?(?:ms|밀리초|milliseconds?|seconds?|secs?)(?![A-Za-z])|s(?![A-Za-z])|초|\s초(?!안(?![에쪽으])|과|기|대|점|록))"
)
_EASING_VALUE = (
    r"(?<![A-Za-z0-9_-])"
    r"(?:ease-(?:in-out|in|out)|ease|linear|cubic-bezier|spring|ease[A-Z][A-Za-z]*|power\d(?:\.[A-Za-z]+)?)"
    r"(?![A-Za-z0-9_-])"
)
_DURATION_KEY = r"(?<![A-Za-z0-9_-])[\"']?(?:duration|delay|easing)[\"']?\s*[:=]\s*[\"']?[\w.]"
# A time whose own label names what was measured or allowed (a response, a timeout, a run that took it) is not a
# motion's length; the label must stand right before the time, joined only by particles, numbers, and the like, so
# "응답 후 0.3초 페이드" still counts.
_MEASUREMENT_WORDS = (
    r"(?<![A-Za-z])(?:latency|timeouts?|timed out|time-?out|elapsed|took|ran in|finished in|completed in|passed|failed"
    r"|response time|ping|rtt|p\d{2}|lcp|fcp|ttfb|inp|first\s?paint)(?![A-Za-z])"
    r"|응답\s?(?:시간|속도)|서버\s?응답|타임아웃|시간\s?제한|제한\s?시간|소요(?:된|됐|되었)|측정|걸린|걸렸"
)
_LABEL_JOINERS = (
    r"(?<![A-Za-z])(?:time|of|about|after|in|was|is|now|to|dropped|fell|rose|went|under|at|average|median)(?![A-Za-z])"
    r"|시간|값|평균|중간값|[은는이가을를:=(\"'“‘~]|약"
    r"|(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)(?![\d.])\s?(?:ms|s|m|min|h|분|초)?(?![A-Za-z])\s*(?:[~–-]|→|->|에서)?"
)
_MEASUREMENT_LABEL = rf"(?:{_MEASUREMENT_WORDS})(?:\s*(?:{_LABEL_JOINERS}))*\s*$"
# Korean puts the verb after the time: "3.2초 걸렸다", "3.2초 만에 통과", while "0.3초 만에 사라지게" is a length.
_MEASUREMENT_AFTER = r"\s*(?:[이가은는]\s*)?(?:걸렸|걸림|걸린|걸려|만에\s*(?:통과|끝|완료|성공|실패|마침|마쳤))"
# A time that states a length ("0.35초 동안", "길이는 0.3초", "over 300ms") belongs to the motion its sentence names.
_LENGTH_BEFORE = r"(?:길이|(?<![A-Za-z])(?:duration|over|lasting|lasts)(?![A-Za-z]))\s*(?:[은는이가:=]\s*)?(?:약\s*)?$"
_LENGTH_AFTER = r"\s*(?:동안|간(?![가-힣])|에\s?걸쳐|으?로\s?(?:한다|합니다|하고|하며|맞|줄|늘|바꾸|바꿈|정|잡))"
_LABEL_REACH = 48
# A word of shared sense keeps a time a few characters away even past a comma, as in "등장, 퇴장 0.3초".
_SHARED_SENSE_REACH = 12
# A test runner's result line: its mark and a test path or "›" (Playwright, Vitest, Jest), or a TAP line, so a note
# that only starts with a check mark is still read.
_RUNNER_RESULT_LINE = r"\s*(?:(?:[✓✔✘✗×✕]|PASS|FAIL)\s[^\n]*?(?:›|\.(?:spec|test|e2e)\.[cm]?[jt]sx?(?![A-Za-z]))|(?:not )?ok \d+(?:\s+-|\s*$))"
# A comma or semicolon ends a clause in prose, where a space follows it; in quoted code ("opacity,.7s") it does not.
_CLAUSE_BREAK = r"[,;]\s|[，；›]"
# A key a token file gives the value itself, so the time it holds is a token: the W3C design tokens format.
_TOKEN_VALUE_KEY = r"\$value"
# A TOML table starts at the line's first column, which a JSON array inside an object does not.
_TOML_HEADER = r"\[\[?[\w\"'.$ -]+\]\]?[ \t]*(?:#[^\r\n]*)?\r?"
_BARE_KEY = r"[ \t]*(?:-[ \t]+)?([\w$.-]+)[ \t]*[:=]"
_KEY_VALUE_SEPARATOR = r"[ \t]*[:=]"
_CAMEL_BOUNDARY = r"(?<=[a-z0-9])(?=[A-Z])"
_JSON_OPENERS = ("{", "[")
_JSON_CLOSERS = "}]"
_TABLE_DEPTH = -1
_SEQUENCE_ITEM = "- "
# An in-place edit names an easing only by a function or keyword, since `linear` there is as often a gradient.
_IN_PLACE_DETAIL = rf"{_TIME_VALUE}|(?<![A-Za-z0-9_-])ease-(?:in-out|in|out)(?![A-Za-z0-9_-])|cubic-bezier|steps\("
_SENTENCE_BREAK = r"(?<=[.!?])\s+|\n"
_LINE = r"[^\n]+"
# A character that opens a quoted string when it comes after one of these, so "it's" does not.
_QUOTE_OPENERS = " \t:=,[{("
_QUOTE_MARKS = "\"'"
_ENTRY_SEPARATORS = ",{["
# Box drawing, block, and braille spinner characters, which a terminal capture holds and a token value does not.
_TERMINAL_DRAWING = r"[\u2500-\u259f\u2800-\u28ff]"
_TIMING_KEYS = r"duration|delay|easing|timing|speed|tempo"
_SPACES = re.compile(r"\s+")
_SPACE = " "
_MOTION_WINDOW = 80
_UNIT_LIMIT = 4000
_BRACKET_DEPTHS = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
_BLOCK_CLOSE = "}"
_QUOTES = frozenset("\"'`")
_UNIT_STOPS = frozenset(";\"'`>")
_ESCAPE = "\\"
_LINE_END = "\n"
_CONTINUATIONS = (":", "：", ",")
_LINE_PADDING = " \t"


class TextKind(Enum):
    """How the caller's text is read: by its file kind, or as prose for briefs and prompts."""

    STYLE = "style"
    SCRIPT = "script"
    TOKENS = "tokens"
    PROSE = "prose"


@dataclass(frozen=True)
class _Unit:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class _Patterns:
    """The compiled expressions, built on first use: the hook runs on every tool call, and most never read motion."""

    script_motion: re.Pattern[str]
    style_motion: re.Pattern[str]
    motion_words: re.Pattern[str]
    shared_sense_words: re.Pattern[str]
    time_detail: re.Pattern[str]
    measurement_label: re.Pattern[str]
    measurement_key: re.Pattern[str]
    measurement_after: re.Pattern[str]
    length_before: re.Pattern[str]
    length_after: re.Pattern[str]
    runner_result_line: re.Pattern[str]
    clause_break: re.Pattern[str]
    in_place_detail: re.Pattern[str]
    sentence_break: re.Pattern[str]
    line: re.Pattern[str]
    terminal_drawing: re.Pattern[str]
    easing: re.Pattern[str]
    motion_scope: re.Pattern[str]
    token_value_key: re.Pattern[str]
    toml_header: re.Pattern[str]
    bare_key: re.Pattern[str]
    key_value_separator: re.Pattern[str]
    camel_boundary: re.Pattern[str]


@functools.cache
def _get_patterns() -> _Patterns:
    return _Patterns(
        script_motion=re.compile(_SHARED_CODE),
        style_motion=re.compile(f"{_SHARED_CODE}|{_STYLE_PROPERTY}"),
        motion_words=re.compile(_MOTION_WORDS, re.IGNORECASE),
        shared_sense_words=re.compile(_SHARED_SENSE_MOTION_WORDS, re.IGNORECASE),
        time_detail=re.compile(f"{_TIME_VALUE}|{_DURATION_KEY}"),
        measurement_label=re.compile(_MEASUREMENT_LABEL, re.IGNORECASE),
        measurement_key=re.compile(_MEASUREMENT_WORDS, re.IGNORECASE),
        measurement_after=re.compile(_MEASUREMENT_AFTER),
        length_before=re.compile(_LENGTH_BEFORE, re.IGNORECASE),
        length_after=re.compile(_LENGTH_AFTER),
        runner_result_line=re.compile(_RUNNER_RESULT_LINE),
        clause_break=re.compile(_CLAUSE_BREAK),
        in_place_detail=re.compile(_IN_PLACE_DETAIL),
        sentence_break=re.compile(_SENTENCE_BREAK),
        line=re.compile(_LINE),
        terminal_drawing=re.compile(_TERMINAL_DRAWING),
        easing=re.compile(_EASING_VALUE),
        motion_scope=re.compile(f"{_MOTION_WORDS}|{_TIMING_KEYS}", re.IGNORECASE),
        token_value_key=re.compile(_TOKEN_VALUE_KEY),
        toml_header=re.compile(_TOML_HEADER),
        bare_key=re.compile(_BARE_KEY),
        key_value_separator=re.compile(_KEY_VALUE_SEPARATOR),
        camel_boundary=re.compile(_CAMEL_BOUNDARY),
    )


def is_motion_change(kind: TextKind, before: str, after: str, changed: Sequence[tuple[int, int]] = ()) -> bool:
    """Whether `after` holds motion `before` did not, or a changed range of `after` falls inside a piece of motion."""
    after_units = _list_units(kind, after)
    added = Counter(unit.text for unit in after_units) - Counter(unit.text for unit in _list_units(kind, before))
    is_touched = any(start < unit.end and unit.start < end for unit in after_units for start, end in changed)

    return bool(added) or is_touched


def has_motion_text(text: str) -> bool:
    """Read as prose, since a brief or a prompt may quote code and describe motion in words alike."""
    return bool(_list_units(TextKind.PROSE, text))


def has_in_place_motion(kind: TextKind, expression: str, existing: str) -> bool:
    """Whether an in-place edit writes motion, or changes a time or easing in a style sheet or a motion file."""
    has_detail = bool(_get_patterns().in_place_detail.search(expression))
    is_motion_file = kind is TextKind.STYLE or bool(_list_units(kind, existing))

    return bool(_list_units(kind, expression)) or (has_detail and is_motion_file)


def _list_units(kind: TextKind, text: str) -> list[_Unit]:
    patterns = _get_patterns()

    if kind is TextKind.STYLE:
        return _list_code_units(patterns.style_motion, text, False)
    elif kind is TextKind.SCRIPT:
        return _list_code_units(patterns.script_motion, text, True)
    elif kind is TextKind.TOKENS:
        return [*_list_code_units(patterns.script_motion, text, True), *_list_token_units(text)]
    else:
        return [*_list_code_units(patterns.script_motion, text, True), *_list_sentence_units(text)]


def _list_code_units(pattern: re.Pattern[str], text: str, stops_at_line_end: bool) -> list[_Unit]:
    return [_read_code_unit(text, match, stops_at_line_end) for match in pattern.finditer(text)]


def _read_code_unit(text: str, match: re.Match[str], stops_at_line_end: bool) -> _Unit:
    """The motion code a match starts: the rest of its declaration, or the call or block it opens until that closes.

    A style declaration goes on over line breaks to its `;`; quoted text
    inside open brackets is skipped, so brackets in a selector string do not count.
    """
    depth = sum(_BRACKET_DEPTHS.get(character, 0) for character in match.group())
    opens_brackets = depth > 0
    index = match.end()
    limit = min(len(text), match.end() + _UNIT_LIMIT)

    while index < limit and not (depth <= 0 and _is_unit_end(text, index, stops_at_line_end)):
        character = text[index]
        depth += _BRACKET_DEPTHS.get(character, 0)
        index = _skip_quoted(text, index, limit) if depth > 0 and character in _QUOTES else index + 1

        if depth == 0 and _BRACKET_DEPTHS.get(character, 0) < 0 and (opens_brackets or character == _BLOCK_CLOSE):
            break
    return _Unit(match.start(), index, _normalize_spaces(text[match.start() : index]))


def _is_unit_end(text: str, index: int, stops_at_line_end: bool) -> bool:
    """Outside brackets a unit ends at a separator, a quote, an unmatched closer, or a line that does not go on."""
    character = text[index]
    is_line_end = stops_at_line_end and character == _LINE_END and not _follows_continuation(text, index)

    return character in _UNIT_STOPS or _BRACKET_DEPTHS.get(character, 0) < 0 or is_line_end


def _skip_quoted(text: str, index: int, limit: int) -> int:
    """The index just past the quoted text that starts at the index, or the limit when it does not close."""
    quote = text[index]
    position = index + 1

    while position < limit and text[position] != quote:
        position += 2 if text[position] == _ESCAPE else 1
    return min(position + 1, limit)


def _follows_continuation(text: str, index: int) -> bool:
    line = text[max(0, index - _UNIT_LIMIT) : index].rstrip(_LINE_PADDING)

    return line.endswith(_CONTINUATIONS)


def _list_token_units(text: str) -> list[_Unit]:
    """In a token file that names motion anywhere, each line whose time or easing belongs to motion by its keys or
    its value's own text, outside free text."""
    patterns = _get_patterns()

    if patterns.motion_words.search(_split_camel_case(text)):
        lines = [
            line for line, is_motion_key in _list_keyed_lines(text) if _has_token_motion(line.group(), is_motion_key)
        ]

        return [_Unit(line.start(), line.end(), line.group().strip()) for line in lines]
    else:
        return []


def _list_keyed_lines(text: str) -> list[tuple[re.Match[str], bool]]:
    """Each line with whether a key it sits under, or one it names, names motion or timing.

    A time in a token file is a motion's length only by the keys that name it: a measurement file that names
    motion once holds run times under keys of its own (2026-12-23, 2026-12-29). A line's level is its bracket depth
    in JSON and its indentation elsewhere, a list item one step deeper; only a line that names a key opens a level,
    so a comment or a lone brace leaves the keys above it in place.
    """
    patterns = _get_patterns()
    is_json = _is_json_text(text)
    parents: list[tuple[int, bool]] = []
    keyed_lines = []
    depth = 0

    for line in patterns.line.finditer(text):
        content = line.group().lstrip(_LINE_PADDING)
        keys = _read_line_keys(content)

        if not is_json and patterns.toml_header.fullmatch(line.group()):
            is_table_motion = _has_motion_key([content])

            parents = [(_TABLE_DEPTH, is_table_motion)]
            keyed_lines.append((line, is_table_motion))
        else:
            level = depth - _count_leading_closers(content) if is_json else _measure_indent(line.group(), content)
            is_motion_key = _is_under_motion_key(parents, level) or _has_motion_key(keys)

            if keys:
                while parents and parents[-1][0] >= level:
                    parents.pop()
                parents.append((level, is_motion_key))
            keyed_lines.append((line, is_motion_key))
        depth += _count_bracket_change(content) if is_json else 0
    return keyed_lines


def _is_json_text(text: str) -> bool:
    """JSON starts with an object or an array; a TOML file may start with a table header in brackets."""
    first_line = text.lstrip().split(_LINE_END, 1)[0]

    return first_line.startswith(_JSON_OPENERS) and not _get_patterns().toml_header.fullmatch(first_line)


def _count_leading_closers(content: str) -> int:
    return len(content) - len(content.lstrip(_JSON_CLOSERS))


def _count_bracket_change(content: str) -> int:
    """The brackets a JSON line opens less those it closes, outside its quoted strings."""
    unquoted = _blank_spans(content, _find_quoted_spans(content))

    return sum(_BRACKET_DEPTHS.get(character, 0) for character in unquoted)


def _measure_indent(line: str, content: str) -> int:
    return len(line) - len(content) + int(content.startswith(_SEQUENCE_ITEM))


def _is_under_motion_key(parents: Sequence[tuple[int, bool]], level: int) -> bool:
    """Whether the nearest key above this level names motion, itself or through its own parents."""
    return next((is_motion_key for parent_level, is_motion_key in reversed(parents) if parent_level < level), False)


def _has_motion_key(keys: Sequence[str]) -> bool:
    """Whether a key names motion or timing, camel case read as words ("motionFast"), or is a token's value key."""
    patterns = _get_patterns()

    return any(
        patterns.motion_scope.search(_split_camel_case(key)) or patterns.token_value_key.fullmatch(key) for key in keys
    )


def _read_line_keys(content: str) -> list[str]:
    key_spans, _ = _split_line_spans(content)

    return [content[start:end] for start, end in key_spans]


def _split_line_spans(content: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """A line's key spans, each quoted key without its quotes and a bare key that starts it, and its value spans."""
    patterns = _get_patterns()
    key_spans = []
    value_spans = []
    bare = patterns.bare_key.match(content)

    for start, end in _find_quoted_spans(content):
        if patterns.key_value_separator.match(content, end):
            key_spans.append((start + 1, end - 1))
        else:
            value_spans.append((start, end))
    return ([*key_spans, (bare.start(1), bare.end(1))] if bare else key_spans), value_spans


def _has_token_motion(line: str, is_motion_key: bool) -> bool:
    """Whether an easing stands outside a captured screen line, a time under a key that names motion, or a value
    whose text names motion as a sentence does (a board's caption).

    A quoted string is a captured screen line, as in measurement data (2026-12-07), when the key just before it names
    no motion or timing and the string holds terminal drawing characters and no easing or motion word. The key is
    the text after the last entry separator, or the one string just before, so the scan stays linear.
    """
    patterns = _get_patterns()
    free_text_spans = []
    previous_start = previous_end = 0

    for start, end in _find_quoted_spans(line):
        gap = line[previous_end:start]
        cut = max(gap.rfind(separator) for separator in _ENTRY_SEPARATORS)
        key = gap[cut + 1 :] if cut >= 0 else line[previous_start:start]

        if not _has_motion_key([key]) and _is_free_text(line[start:end]):
            free_text_spans.append((start, end))
        previous_start, previous_end = start, end
    detail_text = _blank_spans(line, free_text_spans)
    is_measured = any(patterns.measurement_key.fullmatch(_split_camel_case(key)) for key in _read_line_keys(line))
    is_keyed_time = is_motion_key and not is_measured and bool(patterns.time_detail.search(detail_text))

    return (
        bool(patterns.easing.search(detail_text))
        or is_keyed_time
        or any(map(_has_motion_detail, _list_value_texts(detail_text)))
    )


def _list_value_texts(line: str) -> list[str]:
    """Each quoted value read apart, then the rest of the line without its keys."""
    key_spans, value_spans = _split_line_spans(line)
    values = [line[start + 1 : end - 1] for start, end in value_spans]

    return [*values, _blank_spans(line, [*key_spans, *value_spans])]


def _find_quoted_spans(line: str) -> list[tuple[int, int]]:
    """Closed quoted strings in one pass, so a line of many escapes or an unclosed quote stays linear."""
    spans = []
    start: int | None = None
    is_escaped = False

    for index, character in enumerate(line):
        if start is None:
            if character in _QUOTE_MARKS and (index == 0 or line[index - 1] in _QUOTE_OPENERS):
                start = index
        elif is_escaped:
            is_escaped = False
        elif character == _ESCAPE:
            is_escaped = True
        elif character == line[start]:
            spans.append((start, index + 1))
            start = None
    return spans


def _blank_spans(line: str, spans: list[tuple[int, int]]) -> str:
    pieces = []
    previous_end = 0

    for start, end in spans:
        pieces += [line[previous_end:start], _SPACE * (end - start)]
        previous_end = end
    return "".join([*pieces, line[previous_end:]])


def _is_free_text(quoted: str) -> bool:
    patterns = _get_patterns()

    return (
        bool(patterns.terminal_drawing.search(quoted))
        and not patterns.easing.search(quoted)
        and not patterns.motion_words.search(quoted)
    )


def _list_sentence_units(text: str) -> list[_Unit]:
    units = [_Unit(start, end, _normalize_spaces(text[start:end])) for start, end in _split_sentences(text)]

    return [unit for unit in units if _has_motion_detail(unit.text)]


def _normalize_spaces(text: str) -> str:
    return _SPACES.sub(_SPACE, text).strip()


def _split_sentences(text: str) -> list[tuple[int, int]]:
    """Sentence and line ranges; a line ending in a colon or a comma goes on, as in "전환 길이:" then "0.8초"."""
    spans: list[tuple[int, int]] = []
    start = 0

    for match in _get_patterns().sentence_break.finditer(text):
        is_continued = match.group() == _LINE_END and _follows_continuation(text, match.start())

        if not is_continued:
            spans.append((start, match.start()))
            start = match.end()
    return [*spans, (start, len(text))]


def _has_motion_detail(sentence: str) -> bool:
    """Whether a motion word stands near an easing, or near a time or duration key that belongs to it.

    A test runner's result line holds run times only, and a time labeled as a measurement is not a motion's length.
    """
    patterns = _get_patterns()

    if patterns.runner_result_line.match(sentence):
        return False
    else:
        times = [time for time in patterns.time_detail.finditer(sentence) if not _is_measurement(sentence, time)]
        starts = [time.start() for time in times]

        return any(_has_word_detail(sentence, word, times, starts) for word in patterns.motion_words.finditer(sentence))


def _has_word_detail(sentence: str, word: re.Match[str], times: Sequence[re.Match[str]], starts: Sequence[int]) -> bool:
    patterns = _get_patterns()
    start = max(0, word.start() - _MOTION_WINDOW)
    end = word.end() + _MOTION_WINDOW
    nearby = times[bisect.bisect_left(starts, start) : bisect.bisect_left(starts, end)]
    is_shared_sense = bool(patterns.shared_sense_words.fullmatch(word.group()))

    return bool(patterns.easing.search(sentence, start, end)) or any(
        time.end() <= end and (not is_shared_sense or _is_bound(sentence, word, time)) for time in nearby
    )


def _is_measurement(sentence: str, time: re.Match[str]) -> bool:
    patterns = _get_patterns()

    return bool(
        patterns.measurement_label.search(sentence, _find_label_start(time), time.start())
        or patterns.measurement_after.match(sentence, time.end())
    )


def _is_bound(sentence: str, word: re.Match[str], time: re.Match[str]) -> bool:
    """A time belongs to a word of shared sense in its clause, close by, or when the time states a length."""
    patterns = _get_patterns()
    is_after_word = word.end() <= time.start()
    between = sentence[word.end() : time.start()] if is_after_word else sentence[time.end() : word.start()]
    states_length = bool(
        patterns.length_before.search(sentence, _find_label_start(time), time.start())
        or patterns.length_after.match(sentence, time.end())
    )

    return len(between) <= _SHARED_SENSE_REACH or not patterns.clause_break.search(between) or states_length


def _split_camel_case(text: str) -> str:
    return _get_patterns().camel_boundary.sub(_SPACE, text)


def _find_label_start(time: re.Match[str]) -> int:
    return max(0, time.start() - _LABEL_REACH)
