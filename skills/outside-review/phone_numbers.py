"""Find and mask Korean phone numbers in what a reviewer from another vendor reads: a conversation text, its masked
JSON copy, and the reviewer's own answer and log. It finds landline, mobile, 070, 050x, 080, and 15xx, 16xx, and
18xx representative numbers, written with separators, standing alone as one run of digits, after a phone field's
name, or with +82. A store's number in a public-data response stays out of what goes to Google, since the user
decided on 2026-12-27 that store phone numbers are kept nowhere ("가게 사장님의 개인번호인경우가 있어? 그럼 저장하지
않는게 낫겠는데"). The rules follow the ttogallae project's phone check (dev/app/src/lib/domain/phone-numbers.ts): a
value that continues a longer one (a hash, a date, a decimal, a version, an identifier joined by hyphens) does not
count. Two rules go further, since a miss here sends the number to another vendor: a run of digits standing alone
counts when its prefix is in use, and a 15xx, 16xx, or 18xx number written with a dash counts in free text unless
its words read as a range. A JSON line is masked in its parsed values, keys, and the JSON text a value holds, so the
line stays valid JSON. This module stays apart from scripts/secret_text.py, which the guards import, so no guard
reads it.
"""

from __future__ import annotations

import bisect
import json
import math
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

_SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"

if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from secret_text import DEEP_MASK, MASK_MARK_PATTERN, MASK_PREFIX, MAX_NESTING, mask_record_line, mask_record_text

PHONE_MASK = f"{MASK_PREFIX} phone number>"
_LINE_END = "\n"
_LINE_ENDINGS = "\r\n"
_NUMBER_GROUP = "number"
_FIRST_GROUP = "first"
_SECOND_GROUP = "second"
_SEPARATOR_GROUP = "separator"
_TAG_GROUP = "tag"
_VALUE_GROUP = "value"
_SEPARATOR = r"[-. \u00A0\u2012-\u2015\u2212\uFF0D]"
_DASH = r"[-\u2012-\u2015\u2212\uFF0D]"
# Fixed-width public-data columns pad a dash with spaces ("02 - XXX - XXXX") or write two spaces after a bracket.
# A tab separates a table's columns, so only spaces pad a number.
_DASH_GAP = rf" {{0,2}}{_DASH} {{0,2}}"
_SPACE_GAP = r" {1,2}"
_GAP = rf"(?:{_DASH_GAP}| {{2}}|{_SEPARATOR})"
_PREFIX = r"(?:2|3[1-3]|4[1-4]|5[1-5]|6[0-4]|70|1[016-9]|50\d?|80)"
_COUNTRY = rf"(?:\(\+82\)|\+82){_GAP}?"
_PLAIN_START = rf"(?:{_COUNTRY}(?:\(0\){_SEPARATOR}?|0)?|0)"
_OPEN_START = rf"(?:{_COUNTRY}\(0?|\(\+82{_GAP}?(?:\(0\){_GAP}?|0)?|\(0)"
# A JSON string written into a text keeps a line break or a non-ASCII letter before a number as an escape
# ("\n02-…", "\uc11c-02-…"), so a letter or digit there, with or without a mark after it, ends an escape, not a
# longer value.
_AFTER_ESCAPE = r"(?<=\\[nrtbf])|(?<=\\u[0-9A-Fa-f]{4})|(?<=\\[nrtbf][-.:])|(?<=\\u[0-9A-Fa-f]{4}[-.:])"
# An opening bracket is a boundary of its own ("Tel(+82)2-XXX-XXXX").
_NUMBER_BEFORE = rf"(?:{_AFTER_ESCAPE}|(?=\()|(?<![A-Za-z0-9_+])(?<!\d[.:])(?<![A-Za-z0-9]-))"
_NUMBER_AFTER = r"(?![A-Za-z0-9_]|[-.]\d)"
_SUBSCRIBER_DIGITS = rf"\d{{3,4}}{_GAP}\d{{4}}"
# Separators that differ or carry spaces also join a date and a range ("12/02 2025-2026", "02 1500-1600"), so
# there the number must not follow a slash and its exchange must start with 2 to 9, as exchanges do.
_MIXED_START = rf"(?<!/){_PLAIN_START}{_PREFIX}"
_EXCHANGE = r"[2-9]\d{2,3}"
# An opening bracket is a boundary of its own and counts only with the closing one after the prefix, so
# "센터(02-XXX-XXXX)" and "(+82-2) XXX-XXXX" keep both brackets.
_BRACKETED_NUMBER = rf"{_OPEN_START}{_PREFIX}\){_GAP}?{_SUBSCRIBER_DIGITS}"
_SEPARATED_NUMBER = (
    rf"{_PLAIN_START}{_PREFIX}\){_GAP}?{_SUBSCRIBER_DIGITS}"
    rf"|{_PLAIN_START}{_PREFIX}(?P<{_SEPARATOR_GROUP}>{_SEPARATOR})\d{{3,4}}(?P={_SEPARATOR_GROUP})\d{{4}}"
    rf"|{_MIXED_START}{_DASH_GAP}{_EXCHANGE}(?:{_DASH_GAP}|{_SPACE_GAP})\d{{4}}"
    rf"|{_MIXED_START}{_SPACE_GAP}{_EXCHANGE}(?:{_SPACE_GAP}|{_DASH_GAP})\d{{4}}"
)
_FIELD_DIGITS = rf"{_GAP}?\d{{3,4}}{_GAP}?\d{{4}}"
_AREA_NUMBER = rf"{_OPEN_START}{_PREFIX}\){_FIELD_DIGITS}|{_PLAIN_START}{_PREFIX}\)?{_FIELD_DIGITS}"
# 15YY, 16YY, and 18YY are the representative numbers' ranges in the Korean numbering plan (Korean Wikipedia
# "대한민국의 전화번호 체계", read 2026-12-28); carriers sell numbers across them, so no list of prefixes is kept.
_REPRESENTATIVE_FIRST = r"1[568]\d{2}"
# Under a phone field's own name, a run of digits that starts with 0 is a number even with a padded exchange
# ("02" + "0470" + "1234" in public data).
# A number a data source stored as a number has lost its leading zero, or kept the country code in place of it.
_STORED_NUMBER = rf"(?:820?)?(?:{_PREFIX}\d{{7,8}}|50\d{{9}})|{_REPRESENTATIVE_FIRST}\d{{4}}"
_FIELD_NUMBER = rf"{_AREA_NUMBER}|{_REPRESENTATIVE_FIRST}{_GAP}?\d{{4}}|0\d{{8,11}}|{_STORED_NUMBER}"
# A field named loosely (mobile, contact, hp) can hold a count or a score, so a representative number there needs
# its separator.
_LOOSE_FIELD_NUMBER = rf"{_AREA_NUMBER}|{_REPRESENTATIVE_FIRST}{_GAP}\d{{4}}"
_FIELD_NAMES = (
    "telno|sitetel|site_tel|phone|phone_number|phonenumber|tel|tel_no|telephone|전화|전화번호|소재지전화|소재지전화번호|"
    "연락처|휴대전화|휴대전화번호|휴대폰|휴대폰번호|핸드폰|핸드폰번호|cellphone|handphone|fax|faxno|fax_no|fax_number|faxnumber|"
    "팩스|팩스번호"
)
_LOOSE_FIELD_NAMES = "mobile|contact|hp"
# A name ending in a phone field's name ("대표전화", "store_phone", "storePhone", "BPLC_TELNO", "tel1") names one too.
# A word starts after a lower-case letter or digit ("storePhone", "store1Phone") or ends an acronym ("SMSTel"), but
# "iPhone" names a product.
_WORD_START = r"(?<=[a-z0-9])(?<!(?<![A-Za-z0-9])i)(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
_NAME_BEFORE = rf"(?:(?<=\\[nrtbf])|(?<=\\u[0-9A-Fa-f]{{4}})|(?<![A-Za-z0-9])|(?-i:{_WORD_START}))"
_NAME_NUMBER = r"(?:[_ -]?\d{1,3})?"
_KEY_WORD_START = re.compile(_WORD_START)
_KEY_WORD_SEPARATOR = "_"
_FIELD_KEY_PATTERN = re.compile(rf"(?<![a-z0-9])(?:{_FIELD_NAMES}){_NAME_NUMBER}\Z")
_LOOSE_FIELD_KEY_PATTERN = re.compile(rf"(?<![a-z0-9])(?:{_LOOSE_FIELD_NAMES}){_NAME_NUMBER}\Z")
_FIELD_VALUE_PATTERN = re.compile(rf"{_NUMBER_BEFORE}(?P<{_NUMBER_GROUP}>{_FIELD_NUMBER}){_NUMBER_AFTER}")
_LOOSE_FIELD_VALUE_PATTERN = re.compile(rf"{_NUMBER_BEFORE}(?P<{_NUMBER_GROUP}>{_LOOSE_FIELD_NUMBER}){_NUMBER_AFTER}")
_STORED_NUMBER_PATTERN = re.compile(_STORED_NUMBER)
_STORED_NUMBER_LIMITS = (10**6, 10**14)
# The opening quote takes the spaces after it, so no two runs of spaces stand side by side for the engine to split
# both ways (review of the code, 2026-12-28: 20,000 spaces after "phone:" took 4 s).
_CLOSE_QUOTE = r"""(?:\\*["'])?"""
_OPEN_QUOTE = r"""(?:\\*["'][ \t]*)?"""
_PAIR_SEPARATOR = r"(?:[ \t]*[:=.][ \t]*|\t+)"
_BRACKETED_PATTERN = re.compile(rf"(?P<{_NUMBER_GROUP}>{_BRACKETED_NUMBER}){_NUMBER_AFTER}")
_SEPARATED_PATTERN = re.compile(rf"{_NUMBER_BEFORE}(?P<{_NUMBER_GROUP}>{_SEPARATED_NUMBER}){_NUMBER_AFTER}")
# A representative number in free text needs a dash. One right after a file name and a colon is a line range
# ("shell_command.py:1800-1850"), one after a parameter's "=" is part of an address ("node-id=1588-1234"), one inside
# a path names a page (_is_inside_path), and one whose words read as a range stays readable (_is_range).
_REPRESENTATIVE_PATTERN = re.compile(
    rf"{_NUMBER_BEFORE}(?<![A-Za-z0-9_./)\]]:)(?<![A-Za-z0-9_-]=)"
    rf"(?P<{_NUMBER_GROUP}>(?P<{_FIRST_GROUP}>{_REPRESENTATIVE_FIRST}){_DASH}(?P<{_SECOND_GROUP}>\d{{4}}))"
    rf"{_NUMBER_AFTER}"
)
# A run of digits without separators, standing alone: a prefix in use and a subscriber number that starts with 2 to
# 9, or a 050x safe number of twelve digits, written with 0 or +82; one inside a path names a folder or a file
# (_is_inside_path).
_BARE_PATTERN = re.compile(
    rf"{_NUMBER_BEFORE}(?P<{_NUMBER_GROUP}>(?:(?:\+82|\(\+82\))0?|0)(?:{_PREFIX}[2-9]\d{{6,7}}|50\d{{9}}))"
    rf"{_NUMBER_AFTER}"
)
_PAIR_PATTERN = re.compile(
    rf"{_NAME_BEFORE}(?:{_FIELD_NAMES}){_NAME_NUMBER}{_CLOSE_QUOTE}{_PAIR_SEPARATOR}{_OPEN_QUOTE}"
    rf"(?P<{_NUMBER_GROUP}>{_FIELD_NUMBER}){_NUMBER_AFTER}",
    re.IGNORECASE,
)
_LOOSE_PAIR_PATTERN = re.compile(
    rf"{_NAME_BEFORE}(?:{_LOOSE_FIELD_NAMES}){_NAME_NUMBER}{_CLOSE_QUOTE}{_PAIR_SEPARATOR}{_OPEN_QUOTE}"
    rf"(?P<{_NUMBER_GROUP}>{_LOOSE_FIELD_NUMBER}){_NUMBER_AFTER}",
    re.IGNORECASE,
)
# An XML element is read by its tag as a JSON key is read by its name ("<BPLC_TELNO>", "<tel1>").
_TAG_PATTERN = re.compile(
    rf"<(?P<{_TAG_GROUP}>[^\W\d][\w-]{{0,40}})>(?P<{_VALUE_GROUP}>[^<]{{1,60}})</(?P={_TAG_GROUP})>"
)
_PATTERNS = (
    _PAIR_PATTERN,
    _LOOSE_PAIR_PATTERN,
    _BRACKETED_PATTERN,
    _SEPARATED_PATTERN,
)
# A run of digits standing alone, or a representative number, inside a path names a folder or a file, as the
# second-brain notes' temporary folders did on 2026-12-29 ("/private/tmp/claude-502/s/<digits>"). Since a miss sends a
# number to another vendor, a path is read only where its shape leaves no list of numbers or labels: a root ("/",
# "//", "file:///", "C:\\") and a folder named with a letter before the digits, or "~/", "./", "../" alone; two
# folders before them, one of them named as files are ("claude-502", "my_notes", "plan.md"), not as words or labels
# ("T/F", "AM/PM"); two folders after them, or a file with a lower-case extension. A slash with nothing named before
# it ("/<number>", "<number> / <number>"), a name of digits, dashes, or dots ("<number>/<number>", "2026-12-29/01"),
# and a phone word or field name on either side ("tel/fax/<number>", "<number>/tel.no", "sms://kr/<number>") leave
# the number masked. A backslash separates folders only after a drive letter, since JSON text writes escapes with it
# ("\\uac8c/").
_PATH_CONTEXT = 160
_PATH_CHARACTER = r"[A-Za-z0-9_.~-]"
_PATH_SEGMENT = rf"{_PATH_CHARACTER}{{1,128}}"
_PATH_START = r"""(?:\A|(?<=[\s"'`(\[<=:,]))"""
# A file link writes three slashes after its scheme ("file:///Users/…"), as the notes write every link.
_FILE_ROOT = "(?i:file):///"
_PATH_BEFORE_PATTERN = re.compile(
    rf"{_PATH_START}(?:"
    rf"(?P<rooted>(?:{_FILE_ROOT}|(?:[A-Za-z]:)?/{{1,2}})(?:{_PATH_SEGMENT}/)+|[A-Za-z]:\\(?:{_PATH_SEGMENT}\\)+)"
    rf"|(?P<home>(?:~|\.{{1,2}})/(?:{_PATH_SEGMENT}/)*)"
    rf"|(?P<relative>(?:{_PATH_SEGMENT}/){{2,}})"
    rf")\Z"
)
_PATH_EXTENSION = r"\.[a-z][a-z0-9]{1,7}"
_PATH_AFTER_PATTERN = re.compile(
    rf"(?:/{_PATH_SEGMENT}){{2,}}/|/(?:{_PATH_SEGMENT}/)*{_PATH_SEGMENT}{_PATH_EXTENSION}(?!{_PATH_CHARACTER})"
)
_PATH_ROOTED_GROUP = "rooted"
_PATH_HOME_GROUP = "home"
_PATH_SEPARATORS = re.compile(r"[/\\]+")
_PATH_LETTER = re.compile(r"[A-Za-z]")
_PATH_FILE_NAME = re.compile(rf"[A-Za-z][A-Za-z0-9]*[-_]|[-_][A-Za-z]|{_PATH_EXTENSION}\Z")
_PATH_WORD_SPLIT = re.compile(r"[._~-]+")
_EXTRA_PHONE_WORDS = "faxes|sms|ars|call|callto|cs"
_PATH_PHONE_WORDS = frozenset(f"{_FIELD_NAMES}|{_LOOSE_FIELD_NAMES}|phones|{_EXTRA_PHONE_WORDS}|h|p".split("|"))
_PATH_FIELD_BEFORE = re.compile(
    rf"{_NAME_BEFORE}(?:{_FIELD_NAMES}|{_LOOSE_FIELD_NAMES}){_NAME_NUMBER}{_CLOSE_QUOTE}"
    rf"(?:{_PAIR_SEPARATOR}{_OPEN_QUOTE}|[ \t]*[:=])\Z",
    re.IGNORECASE,
)
# Measured 2026-12-28 on 5.8 GB of conversations: 15xx to 18xx pairs with the second just above the first were
# mostly line, page, or list ranges, and the real numbers among them stood near words such as 대표번호, 상담, or
# (유료) on the same line, so a close pair counts as a number only near such a word, and any pair next to range or
# unit words does not. These are companies' numbers, not the store owners' own numbers the user's decision protects,
# so a close pair with no phone word nearby is left readable rather than masking every line range a review names.
_RANGE_WORDS_BEFORE = re.compile(
    r"(?:(?<![A-Za-z])(?:lines?|pages?|pp?\.|vol\.)|줄|행|범위|구간|(?:줄|행|쪽|페이지)\s*번호|[$₩])[\s~(:]{0,3}"
    r"(?:[\d\u2013-]+(?:,|\s+and|\s*및)\s*)*\Z",
    re.IGNORECASE,
)
# A Korean unit is written right after the number and ends there or takes a particle, so "1588-XXXX 회원가입" or
# "1588-XXXX원격" is not a range of won or of times.
_KOREAN_PARTICLES = (
    "이|가|은|는|을|를|의|에|로|으로|와|과|도|만|씩|쯤|대|간|내|부터|까지|이상|이하|미만|초과|짜리|정도|입니다|이고"
)
# Under a phone field's object, a timestamp, id, or count keeps its own meaning.
_METADATA_KEY_WORDS = frozenset(
    {"id", "ids", "count", "total", "size", "length", "version", "status", "code", "timestamp", "at", "date", "time"}
)
_KEY_WORD_SPLIT = re.compile(r"[_\s-]+")
_KOREAN_UNIT_END = rf"(?=$|[^가-힣]|(?:{_KOREAN_PARTICLES})(?![가-힣]))"
_RANGE_WORDS_AFTER = re.compile(
    rf"`?[ \t]?(?:줄|행|년|쪽|페이지|번째|[만천억]?원|명|건|개|회|자|글자|바이트|초|분|시간(?![ \t]*:)){_KOREAN_UNIT_END}"
    r"|[ \t]?(?:lines?|pages?|px|ms|kb|mb|gb|bytes?|chars?|tokens?)(?![A-Za-z])"
    r"|s(?![A-Za-z가-힣/-])",
    re.IGNORECASE,
)
_PHONE_WORDS = re.compile(
    r"전화|대표|문의|상담|고객|콜센터|국번|연락|예약|주문|팩스|(?<![A-Za-z])(?:tel|phones?|fax)(?![A-Za-z])",
    re.IGNORECASE,
)
_PHONE_WORDS_AFTER = re.compile(
    r"[ \t]*(?:\((?:유료|무료)|\(?(?:\d번|고객|대표|문의|상담|콜센터|ARS(?![A-Za-z])))", re.IGNORECASE
)
# A phone word shortly before the path on its line ("전화 <number>/index.html", "tel://kr/<number>") makes the
# path a number's value.
_PATH_WORD_CONTEXT = 24
_PATH_WORDS_BEFORE = re.compile(
    rf"{_PHONE_WORDS.pattern}|{_FIELD_NAMES}"
    rf"|(?<![A-Za-z])(?:{_LOOSE_FIELD_NAMES}|{_EXTRA_PHONE_WORDS})(?![A-Za-z])",
    re.IGNORECASE,
)
# An en or em dash is the typesetting mark for a range of numbers, not a separator printed in phone numbers.
_RANGE_DASHES = "\u2013\u2014"
# A link to lines of a file ends in an anchor of its first and last line ("…/no-phone-archives.md#L1655-L1993"), so
# a pair after it on its line repeating that anchor is that range, whatever words the link before the anchor holds.
_LINE_ANCHOR_PATTERN = re.compile(
    r"(?<=[A-Za-z0-9_.~/-])#L0*(?P<first>\d{1,6})-L?0*(?P<second>\d{1,6})(?![A-Za-z0-9_.-])"
)
_ANCHOR_CONTEXT = 160
_RANGE_CONTEXT = 36
_MASK_PHONE_WORD_OFFSET = PHONE_MASK.index("phone")
_PHONE_WORD_CONTEXT = 48
_CLOSE_RANGE_LIMIT = 1000
_ESCAPED_LINE_END = "\\n"
_JSON_STARTS = ("{", "[")
_JSON_LINE_START = re.compile(r"(?:\A|\n)[ \t]*[\[{]")
_DIGITS_PATTERN = re.compile(r"\d{4}")
_SURROGATE_PATTERN = re.compile("[\ud800-\udfff]")
_TYPE_KEY = "type"
# JSON text written over several lines is written back with the indent jq and json.dumps use.
_PRETTY_INDENT = 2
_BASE64_TYPE = "base64"
# A picture's or a document's data given as base64, and a thinking block's signature, are encoded, not text, and
# stay whole; a document given as text or as content blocks is read.
_ENCODED_SOURCES = frozenset({("image", "source"), ("document", "source")})
_SIGNATURE_FIELD = ("thinking", "signature")
# Written once, so a line the writer cannot write is still replaced by valid JSON.
_LEFT_OUT_TEXT = json.dumps({_TYPE_KEY: "left-out", "reason": DEEP_MASK})


class PhoneMask(NamedTuple):
    text: str
    numbers: int


class _Span(NamedTuple):
    start: int
    end: int


class _Field(NamedTuple):
    """Which pattern a value under a phone field's name is read with: the strict one, the loose one, or none."""

    value_pattern: re.Pattern[str] | None


class _Masked(NamedTuple):
    value: Any
    numbers: int


_NO_FIELD = _Field(None)
_STRICT_FIELD = _Field(_FIELD_VALUE_PATTERN)
_LOOSE_FIELD = _Field(_LOOSE_FIELD_VALUE_PATTERN)


def mask_review_text(text: str, known_values: frozenset[str]) -> str:
    """A text for a reviewer from another vendor with its secrets, capture addresses, and phone numbers masked."""
    return mask_phone_text(mask_record_text(text, known_values)).text


def mask_review_record_line(line: str, known_values: frozenset[str]) -> str:
    """One line of a conversation record for a reviewer, masked as mask_review_text masks text and kept one valid
    JSON line."""
    return mask_phone_line(_escape_surrogates(mask_record_line(line, known_values))).text


def mask_review_output_line(line: str, known_values: frozenset[str]) -> str:
    """One line a reviewer wrote (its answer or its event log), masked as mask_review_text masks text. A JSON event,
    which starts the line, is masked in its parsed values, so it stays valid JSON: the text masking writes a mark in
    place of a password given as a number, which ends the JSON (review of the code, 2026-12-28). An event the shared
    masking leaves unchanged keeps its own spacing."""
    if line.startswith(_JSON_STARTS):
        record = mask_record_line(line, known_values)
        kept = line if _is_same_json(record, line) else _escape_surrogates(record)
    else:
        kept = mask_record_text(line, known_values)
    return mask_phone_line(kept).text


def split_record_lines(text: str) -> list[str]:
    """The lines of a record, each with its line end, split only at a line feed: splitlines() also splits at the
    separators U+2028 and U+2029, which a JSON string may hold unescaped, and would cut one JSON line in two."""
    lines = text.split(_LINE_END)

    return [line + _LINE_END for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])


def mask_phone_text(text: str) -> PhoneMask:
    """The text with each phone number replaced by one fixed mark that holds no digit of it, and how many it
    replaced; a mark another masking wrote stays whole."""
    return _mask_spans(text, _list_phone_spans(text, _NO_FIELD))


def mask_phone_line(line: str) -> PhoneMask:
    """A JSON line masked in its parsed values and keys, so an escape before a number ("\\uc11c-02-…") or a number
    value never hides one or breaks the line; a line that is not a JSON object or list is masked as text. A line
    nested too deep for the reader, or holding a number too long to read, is left out as the shared masking leaves
    it out when it holds digits, since text masking would end its JSON."""
    indent = line[: len(line) - len(line.lstrip())]
    ending = line[len(line.rstrip(_LINE_ENDINGS)) :]

    if line.lstrip().startswith(_JSON_STARTS):
        try:
            entry = _read_json(line)
        except json.JSONDecodeError:
            return mask_phone_text(line)
        except (ValueError, RecursionError):
            is_left_out = _DIGITS_PATTERN.search(line) is not None

            return PhoneMask(indent + _LEFT_OUT_TEXT + ending, 1) if is_left_out else PhoneMask(line, 0)
        else:
            if isinstance(entry, (dict, list)):
                return _write_masked_line(_mask_structure(entry, _NO_FIELD, 0), line, indent, ending)
            else:
                return mask_phone_text(line)
    else:
        return mask_phone_text(line)


def has_phone_number(text: str) -> bool:
    marks = _list_mark_spans(text)

    return any(not _is_inside_mark(span, marks) for span in _find_numbers(text, _NO_FIELD))


def _write_masked_line(masked: _Masked, line: str, indent: str, ending: str) -> PhoneMask:
    if masked.numbers:
        return PhoneMask(indent + _dump_json(masked.value) + ending, masked.numbers)
    else:
        return PhoneMask(line, 0)


def _is_same_json(first: str, second: str) -> bool:
    """Read keeping every pair, so a line whose repeated key the shared masking dropped is not taken as unchanged."""
    try:
        return bool(_read_json(first) == _read_json(second))
    except (ValueError, RecursionError):
        return False


def _read_json(text: str) -> Any:
    """Every entry of an object is kept, a repeated key under a number after it, so a number under the first of two
    equal keys is not dropped unread."""
    return json.loads(text, object_pairs_hook=_keep_every_pair)


def _keep_every_pair(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """The first of equal keys and every other key keep their names; a repeated key takes a number after a space,
    which a phone field's name still reads through ("tel 2")."""
    names = [name for name, _ in pairs]
    firsts = {name: index for index, name in reversed(list(enumerate(names)))}

    if len(firsts) == len(names):
        return dict(pairs)
    else:
        unique = _make_unique_names(names, [firsts[name] == index for index, name in enumerate(names)])

        return dict(zip(unique, (value for _, value in pairs)))


def _dump_json(value: Any, indent: int | None = None) -> str:
    """A lone surrogate from a cut character pair is written as its escape, so the line stays valid UTF-8 JSON; a
    value the writer cannot write for its depth is left out whole."""
    try:
        return _escape_surrogates(json.dumps(value, ensure_ascii=False, indent=indent))
    except RecursionError:
        return _LEFT_OUT_TEXT


def _escape_surrogates(text: str) -> str:
    """The shared masking writes a JSON line's lone surrogate as it is, which a UTF-8 file cannot hold; inside a
    JSON line it can stand only in a string, where its escape means the same."""
    return _SURROGATE_PATTERN.sub(_escape_surrogate, text)


def _escape_surrogate(found: re.Match[str]) -> str:
    return f"\\u{ord(found.group()):04x}"


def _mask_structure(value: Any, field: _Field, depth: int) -> _Masked:
    if depth > MAX_NESTING:
        return _mask_deep_value(value, field)
    elif isinstance(value, str):
        return _mask_string(value, field, depth)
    elif isinstance(value, list):
        items = [_mask_structure(item, field, depth + 1) for item in value]

        return _Masked([item.value for item in items], sum(item.numbers for item in items))
    elif isinstance(value, dict):
        return _mask_object(value, field, depth)
    elif _is_stored_number(field, value):
        return _Masked(PHONE_MASK, 1)
    else:
        return _Masked(value, 0)


def _mask_deep_value(value: Any, field: _Field) -> _Masked:
    """A value nested deeper than the shared masking walks is checked without recursion by the same rules, kept when
    it holds no number, and left out whole, as the shared masking leaves it out, when it holds one."""
    pending = [(value, field)]

    while pending:
        item, item_field = pending.pop()

        if isinstance(item, str):
            parts = _split_json_text(item)

            if _list_phone_spans(parts.plain, item_field):
                return _Masked(DEEP_MASK, 1)
            else:
                pending.extend((entry, item_field) for entry in parts.entries)
        elif isinstance(item, list):
            pending.extend((child, item_field) for child in item)
        elif isinstance(item, dict):
            if any(_list_phone_spans(str(name), _NO_FIELD) for name in item):
                return _Masked(DEEP_MASK, 1)
            else:
                pending.extend(
                    (child, _read_child_field(str(name), item_field))
                    for name, child in item.items()
                    if not _is_encoded(_read_kind(item), str(name), child)
                )
        elif _is_stored_number(item_field, item):
            return _Masked(DEEP_MASK, 1)
    return _Masked(value, 0)


class _JsonText(NamedTuple):
    """The JSON objects and lists a string holds, whole or a line at a time, and the rest of its text."""

    entries: list[Any]
    plain: str


def _split_json_text(value: str) -> _JsonText:
    if _JSON_LINE_START.search(value):
        whole = _read_json_container(value)

        if whole is not None:
            return _JsonText([whole], "")
        else:
            lines = [(line, _read_json_container(line)) for line in split_record_lines(value)]

            return _JsonText(
                [entry for _, entry in lines if entry is not None],
                "".join(line for line, entry in lines if entry is None),
            )
    else:
        return _JsonText([], value)


def _mask_object(value: dict[str, Any], field: _Field, depth: int) -> _Masked:
    kind = _read_kind(value)
    keys = [mask_phone_text(str(name)) for name in value]
    names = _make_unique_names([key.text for key in keys], [not key.numbers for key in keys])
    entries = [
        _Masked(item, 0)
        if _is_encoded(kind, str(name), item)
        else _mask_structure(item, _read_child_field(str(name), field), depth + 1)
        for name, item in value.items()
    ]

    return _Masked(
        dict(zip(names, (entry.value for entry in entries))),
        sum(key.numbers for key in keys) + sum(entry.numbers for entry in entries),
    )


def _make_unique_names(names: list[str], kept: list[bool]) -> list[str]:
    """Names left unchanged keep their place; a name that meets one already given takes the next free number after
    it, so no entry is dropped and the work grows with the number of names."""
    taken = {name for name, is_kept in zip(names, kept) if is_kept}
    next_numbers: dict[str, int] = {}
    unique: list[str] = []

    for name, is_kept in zip(names, kept):
        if is_kept:
            unique.append(name)
        else:
            number = next_numbers.get(name, 1)
            candidate = name

            while candidate in taken:
                number += 1
                candidate = f"{name} {number}"
            next_numbers[name] = number
            taken.add(candidate)
            unique.append(candidate)
    return unique


def _read_kind(value: dict[str, Any]) -> str | None:
    """A record's kind is its "type" text; a "type" key holding any other value, such as an object in a tool's JSON
    result, names no kind."""
    kind = value.get(_TYPE_KEY)

    return kind if isinstance(kind, str) else None


def _is_encoded(kind: str | None, name: str, item: Any) -> bool:
    if (kind, name) in _ENCODED_SOURCES:
        return isinstance(item, dict) and item.get(_TYPE_KEY) == _BASE64_TYPE
    else:
        return (kind, name) == _SIGNATURE_FIELD and isinstance(item, str)


def _mask_string(value: str, field: _Field, depth: int) -> _Masked:
    """A tool's result often holds JSON text (a public-data response, a file, a log's lines), which is read and
    masked as JSON, whole or a line at a time, so a number stored as a number or a key written as an escape in it is
    found as in the line itself."""
    if _JSON_LINE_START.search(value):
        return _mask_json_text(value, field, depth)
    else:
        masked = _mask_plain([value], field)

        return _Masked(masked.text, masked.numbers)


def _mask_json_text(value: str, field: _Field, depth: int) -> _Masked:
    whole = _read_json_container(value)

    if whole is not None:
        masked = _mask_structure(whole, field, depth + 1)
        indent = _PRETTY_INDENT if _LINE_END in value.strip() else None

        return _write_json_text(value, masked, indent)
    else:
        return _mask_json_lines(value, field, depth)


def _write_json_text(value: str, masked: _Masked, indent: int | None) -> _Masked:
    if masked.numbers:
        start = value[: len(value) - len(value.lstrip())]
        end = value[len(value.rstrip()) :]

        return _Masked(start + _dump_json(masked.value, indent) + end, masked.numbers)
    else:
        return _Masked(value, 0)


def _mask_json_lines(value: str, field: _Field, depth: int) -> _Masked:
    pieces: list[str] = []
    plain: list[str] = []
    numbers = 0

    for line in split_record_lines(value):
        entry = _read_json_container(line)

        if entry is not None:
            before = _mask_plain(plain, field)
            masked = _mask_structure(entry, field, depth + 1)
            written = _write_json_text(line, masked, None)

            pieces.extend([before.text, written.value])
            plain = []
            numbers += before.numbers + written.numbers
        else:
            plain.append(line)
    rest = _mask_plain(plain, field)

    return _Masked("".join([*pieces, rest.text]), numbers + rest.numbers)


def _mask_plain(lines: list[str], field: _Field) -> PhoneMask:
    text = "".join(lines)

    return _mask_spans(text, _list_phone_spans(text, field)) if text else PhoneMask(text, 0)


def _read_json_container(text: str) -> Any:
    """The object or list a text holds as JSON, or None for any other text."""
    if text.lstrip().startswith(_JSON_STARTS):
        try:
            entry = _read_json(text)
        except (ValueError, RecursionError):
            return None
        else:
            return entry if isinstance(entry, (dict, list)) else None
    else:
        return None


def _read_child_field(name: str, field: _Field) -> _Field:
    """A value inside a phone field's object or list is read as the field's value, a strict field never weakened by a
    loose child name, and a timestamp, id, or count under it keeps its meaning."""
    named = _read_field(name)

    if named is _STRICT_FIELD or (field is _STRICT_FIELD and named is _LOOSE_FIELD):
        return _STRICT_FIELD
    elif named is _LOOSE_FIELD:
        return _LOOSE_FIELD
    elif _is_metadata_name(name):
        return _NO_FIELD
    else:
        return field


def _is_metadata_name(name: str) -> bool:
    words = _KEY_WORD_SPLIT.split(_KEY_WORD_START.sub(_KEY_WORD_SEPARATOR, name).lower())

    return not _METADATA_KEY_WORDS.isdisjoint(words)


def _read_field(name: str) -> _Field:
    words = _KEY_WORD_START.sub(_KEY_WORD_SEPARATOR, name).lower()

    if _FIELD_KEY_PATTERN.search(words):
        return _STRICT_FIELD
    elif _LOOSE_FIELD_KEY_PATTERN.search(words):
        return _LOOSE_FIELD
    else:
        return _NO_FIELD


def _is_stored_number(field: _Field, value: Any) -> bool:
    """A whole number, or a float holding one as a spreadsheet export writes it, of a phone number's size."""
    is_whole_float = isinstance(value, float) and math.isfinite(value) and value.is_integer()
    is_whole = (isinstance(value, int) and not isinstance(value, bool)) or is_whole_float
    is_sized = is_whole and _STORED_NUMBER_LIMITS[0] <= value < _STORED_NUMBER_LIMITS[1]

    return field is _STRICT_FIELD and is_sized and _STORED_NUMBER_PATTERN.fullmatch(str(int(value))) is not None


def _mask_spans(text: str, spans: list[_Span]) -> PhoneMask:
    pieces = [
        piece
        for previous, span in zip([_Span(0, 0), *spans], spans)
        for piece in (text[previous.end : span.start], PHONE_MASK)
    ]
    tail = text[spans[-1].end :] if spans else text

    return PhoneMask("".join([*pieces, tail]), len(spans))


def _list_phone_spans(text: str, field: _Field) -> list[_Span]:
    """A number inside a mark another masking wrote, such as digits of its hash, is left to that mark."""
    marks = _list_mark_spans(text)
    found = sorted({span for span in _find_numbers(text, field) if not _is_inside_mark(span, marks)})
    merged: list[_Span] = []

    for span in found:
        if merged and span.start < merged[-1].end:
            merged[-1] = _Span(merged[-1].start, max(merged[-1].end, span.end))
        else:
            merged.append(span)
    return merged


def _list_mark_spans(text: str) -> list[_Span]:
    return [_Span(found.start(), found.end()) for found in MASK_MARK_PATTERN.finditer(text)]


def _find_numbers(text: str, field: _Field) -> Iterator[_Span]:
    patterns = _PATTERNS if field.value_pattern is None else (*_PATTERNS, field.value_pattern)

    for pattern in patterns:
        for found in pattern.finditer(text):
            yield _Span(found.start(_NUMBER_GROUP), found.end(_NUMBER_GROUP))
    for found in _BARE_PATTERN.finditer(text):
        bare = _Span(found.start(_NUMBER_GROUP), found.end(_NUMBER_GROUP))

        if not _is_inside_path(text, bare):
            yield bare
    for found in _TAG_PATTERN.finditer(text):
        tag_pattern = _read_field(found.group(_TAG_GROUP)).value_pattern
        value = found.group(_VALUE_GROUP)
        start = found.start(_VALUE_GROUP) + len(value) - len(value.lstrip())

        if tag_pattern is not None and tag_pattern.fullmatch(value.strip()):
            yield _Span(start, start + len(value.strip()))
    for found in _REPRESENTATIVE_PATTERN.finditer(text):
        representative = _Span(found.start(_NUMBER_GROUP), found.end(_NUMBER_GROUP))

        if not _is_range(found, text) and not _is_inside_path(text, representative):
            yield representative


def _is_inside_path(text: str, span: _Span) -> bool:
    window_start = max(0, span.start - _PATH_CONTEXT)
    before = _PATH_BEFORE_PATTERN.search(text, window_start, span.start)
    after = _PATH_AFTER_PATTERN.match(text, span.end, span.end + _PATH_CONTEXT)
    names = [found.group() for found in (before, after) if found is not None]
    is_named_before = before is not None and _is_folder_chain(before)
    is_named_after = after is not None and _has_letter_name(after.group())
    path_start = span.start if before is None else before.start()
    has_field_before = _PATH_FIELD_BEFORE.search(text, window_start, path_start) is not None

    return (
        (is_named_before or is_named_after)
        and not has_field_before
        and not _has_path_word_before(text, path_start)
        and not any(map(_has_phone_name, names))
    )


def _is_folder_chain(before: re.Match[str]) -> bool:
    """A rooted path needs a folder named with a letter; one without a root needs a folder named as files are."""
    if before.group(_PATH_HOME_GROUP) is not None:
        return True
    elif before.group(_PATH_ROOTED_GROUP) is not None:
        return _has_letter_name(before.group())
    else:
        return any(_PATH_FILE_NAME.search(part) for part in _list_path_names(before.group()))


def _has_letter_name(path: str) -> bool:
    return any(_PATH_LETTER.search(part) for part in _list_path_names(path))


def _has_path_word_before(text: str, path_start: int) -> bool:
    window_start = max(0, path_start - _PATH_WORD_CONTEXT)
    line_start = path_start - len(_cut_line_start(text[window_start:path_start]))

    return _has_unmasked_word(_PATH_WORDS_BEFORE, text, line_start, path_start)


def _has_phone_name(path: str) -> bool:
    """Labels are written with dots, numbers, and joined words ("tel1", "store_tel", "H.P"), so a part counts when
    any word in it names a phone."""
    return any(
        _read_field(part) is not _NO_FIELD
        or not _PATH_PHONE_WORDS.isdisjoint(word.lower() for word in _PATH_WORD_SPLIT.split(part))
        for part in _list_path_names(path)
    )


def _list_path_names(path: str) -> list[str]:
    return [part for part in _PATH_SEPARATORS.split(path) if part and not part.endswith(":")]


def _is_range(found: re.Match[str], text: str) -> bool:
    """A pair next to words of lines, pages, units, or years, a rising pair joined by an en or em dash, or a close
    rising pair, with no phone word near it on its own line ("support phone number given on the page: 1588-…" is a number); a line written into JSON text ends
    with an escape, so the line before or after never counts. A mark left by an earlier masking names no phone, so
    masking a text again masks nothing more. A rising pair repeating a line link's anchor before it on its line is
    that range, and only phone words after the anchor count, as a file named for phones holds one."""
    first, second = int(found.group(_FIRST_GROUP)), int(found.group(_SECOND_GROUP))
    start, end = found.span(_NUMBER_GROUP)
    before = _cut_line_start(text[max(0, start - _RANGE_CONTEXT) : start])
    after = _cut_line_end(text[end : end + _RANGE_CONTEXT])
    line_before = _cut_line_start(text[max(0, start - _PHONE_WORD_CONTEXT) : start])
    anchor_end = _find_line_anchor_end(text, start, first, second)
    phone_word_start = max(start - len(line_before), anchor_end)
    has_range_words = _RANGE_WORDS_BEFORE.search(before) is not None or _RANGE_WORDS_AFTER.match(after) is not None
    has_phone_words = _has_phone_word(text, phone_word_start, start) or _PHONE_WORDS_AFTER.match(after) is not None
    is_typeset = text[found.end(_FIRST_GROUP)] in _RANGE_DASHES
    is_close = first < second < first + _CLOSE_RANGE_LIMIT
    is_rising = first <= second

    return not has_phone_words and is_rising and (has_range_words or is_typeset or is_close or anchor_end >= 0)


def _find_line_anchor_end(text: str, start: int, first: int, second: int) -> int:
    """Where the last anchor of this pair's lines ends on the line before it, or -1 with none."""
    window_start = start - len(_cut_line_start(text[max(0, start - _ANCHOR_CONTEXT) : start]))
    ends = [
        anchor.end()
        for anchor in _LINE_ANCHOR_PATTERN.finditer(text, window_start, start)
        if (int(anchor.group(_FIRST_GROUP)), int(anchor.group(_SECOND_GROUP))) == (first, second)
    ]

    return ends[-1] if ends else -1


def _has_phone_word(text: str, start: int, end: int) -> bool:
    """The word in a mark left by an earlier masking names no phone, also where the context cuts the mark."""
    return _has_unmasked_word(_PHONE_WORDS, text, start, end)


def _has_unmasked_word(words: re.Pattern[str], text: str, start: int, end: int) -> bool:
    return any(not _is_mask_word(text, found.start()) for found in words.finditer(text, start, end))


def _is_mask_word(text: str, position: int) -> bool:
    mark_start = position - _MASK_PHONE_WORD_OFFSET

    return mark_start >= 0 and text.startswith(PHONE_MASK, mark_start)


def _cut_line_start(text: str) -> str:
    return text.split(_LINE_END)[-1].split(_ESCAPED_LINE_END)[-1]


def _cut_line_end(text: str) -> str:
    return text.split(_LINE_END)[0].split(_ESCAPED_LINE_END)[0]


def _is_inside_mark(span: _Span, marks: list[_Span]) -> bool:
    """Marks never overlap one another, so only the last mark starting before the span's end can reach into it."""
    index = bisect.bisect_left(marks, _Span(span.end, span.end)) - 1

    return index >= 0 and marks[index].end > span.start
