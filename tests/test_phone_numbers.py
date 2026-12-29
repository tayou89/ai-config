"""Tests for the phone-number masking of the outside review's records, which go to another vendor."""

from __future__ import annotations

import functools
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import time_budget
from secret_fakes import MOBILE_PHONE, STORE_PHONE, make_phone

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))
sys.path.insert(0, str(REPOSITORY_ROOT / "skills" / "outside-review"))

from phone_numbers import (
    PHONE_MASK,
    has_phone_number,
    mask_phone_line,
    mask_phone_text,
    mask_review_output_line,
    split_record_lines,
)
from secret_text import DEEP_MASK, MASK_PREFIX

LONG_TEXT_SECONDS = 2.0
PHONE_SHAPES = {
    "landline": STORE_PHONE,
    "mobile": MOBILE_PHONE,
    "regional with dots": make_phone("031", "234", "5678", separator="."),
    "regional with spaces": make_phone("051", "2345", "6789", separator=" "),
    "internet phone": make_phone("070", "2345", "6789"),
    "safe number": make_phone("0505", "234", "5678"),
    "toll free": make_phone("080", "234", "5678"),
    "area code in brackets": "(02) " + make_phone("470", "1234"),
    "area code with a closing bracket": "02)" + make_phone("470", "1234"),
    "country code": "+82-" + make_phone("10", "2345", "6789"),
    "country code with spaces": "+82 " + make_phone("2", "470", "1234", separator=" "),
    "country code with a bracketed zero": "+82 (0)" + make_phone("2", "470", "1234"),
    "representative": make_phone("1588", "1234"),
    "representative just above its prefix after a phone word": make_phone("1588", "2000"),
    "representative with an en dash": make_phone("1588", "1234", separator="\u2013"),
    "representative with a fullwidth hyphen": make_phone("1644", "1234", separator="\uff0d"),
    "representative of a less common prefix": make_phone("1660", "1234"),
    "country code standing alone": "+82" + make_phone("10", "2345", "6789", separator=""),
    "safe number of twelve digits standing alone": make_phone("0507", "1345", "6789", separator=""),
    "standing alone": make_phone("02", "4701", "2345", separator=""),
    "mobile standing alone": make_phone("010", "2345", "6789", separator=""),
    "dash padded with spaces": make_phone("02", "470", "1234", separator=" - "),
    "two spaces after the area code's bracket": "(02)  " + make_phone("470", "1234"),
    "country code in the bracket": "(+82-2) " + make_phone("470", "1234"),
    "safe number with the country code standing alone": "+82" + make_phone("507", "1345", "6789", separator=""),
    "two spaces twice": make_phone("02", "470", "1234", separator="  "),
    "dash padded on one side only": make_phone("02 -470", "1234"),
    "padded dash then a plain one": make_phone("02 - 470", "1234"),
    "two spaces then a dash": make_phone("02  470", "1234"),
    "country code with padded dashes": "+82 - " + make_phone("2", "470", "1234", separator=" - "),
    "country code with a padded dash in the bracket": "(+82 - 2) " + make_phone("470", "1234"),
    "dash padded on one side after the bracket": "(02) " + make_phone("470 ", "1234"),
    "dash then two spaces": make_phone("02", "470", separator="-") + "  1234",
    "country code with a one-sided dash": "+82 -" + make_phone("2", "470", "1234"),
}
# The one shape a phone word decides: a 15xx pair whose second half is just above its first reads as a range alone.
PHONE_WORD_SHAPES = frozenset({"representative just above its prefix after a phone word"})
READABLE_TEXTS = {
    "date": "2026-12-28",
    "time and date": "2026-12-28T10:05:00.123+09:00",
    "version": "v1.20.3",
    "commit hash": "a1f9940 and 0212345abcde",
    "line range after a file name": "shell_command.py:1800-1850",
    "line range in a list": "lines 1544-1600 and 1200-1300",
    "wide line range": "lines 1544-2600",
    "page range": "pages 1588–1599",
    "close range with no number word": "the loop at 1800-1850, then 1860-1890",
    "year range": "1600-1700년",
    "line range after a colon": "install.py:1588-1234",
    "count under a loosely named field": '{"hp": 15000000} and hp: 15000000',
    "pull request": "PR #1588",
    "port": "port 5432 and 127.0.0.1:5173",
    "amount": "15,000원 and 15000000원",
    "dataset id": "data.go.kr/data/15012345/openapi.do",
    "coordinate": "127.0312345678",
    "management number": "3230000-101-2015-00123",
    "identifier": "cdddddcd-addc-dddf-dddd-050123456789".replace("d", "4"),
    "short number": "02-1234",
    "price range": "배달비 1500-3000원",
    "design link": "https://www.figma.com/design/x/Board?node-id=1588-1234",
    "path": "https://example.com/posts/1588-1234",
    "line range after a tool call": "[tool call Read] the call at 1580-1610",
    "line range after line-number words": "줄 번호 1580-1610",
    "range after a free plan": "무료 플랜 한도 1500-1600",
    "one-line range": "lines 1544-1544",
    "list of ranges": "lines 1500-1600, 1600-2700",
    "list of three ranges": "lines 1500-1600, 1601-1650, 1651-2700",
    "count in a loosely named tag": "<hp>15000000</hp>",
    "amount range in ten thousands": "1500-3000만원",
    "dollar range": "$1500-3000",
    "range with a unit and a particle": "1500-3000KB를 넘으면",
    "line numbers with a particle": "줄 번호가 1580-1610",
    "node number": "노드 번호 1580-1610",
    "range before a free plan": "한도 1500-1600 무료 제공",
    "spaced Korean unit": "배달비 1500-3000 원",
    "spaced Korean unit of ten thousands": "예산 1500-3000 만원",
    "spaced line unit": "1500-3000 줄",
    "seconds": "1500-3000s",
    "tab-separated columns": "010\t200\t2026 and 02\t1500-1600",
    "date before a range": "12/02 2025-2026 and 2026/12/02 0900-1800",
    "item number before a range": "#02 1500-1600 and 02 1500-3000원",
    "spaced dash before a short range": "02 100 - 2000",
    "product name": "iPhone16: 1500-2000만원",
    "line ranges joined by en dashes": "600, 1550\u20132900, 3140",
    "range joined by an em dash": "1600\u20142700",
    "code-quoted line range before a unit": "(`1850-5080`줄)",
    "trademark application number": "상표 출원번호 40-2024-0123456",
    "trademark registration number": "등록번호 40-1234567",
    "patent application number": "10-2016-0012345",
    "business registration number": "사업자등록번호 123-45-67890",
    "corporate registration number": "법인등록번호 110111-1234567",
    "mail-order business report number": "제2024-서울강남-01234호",
}


def mask(text: str) -> str:
    return mask_phone_text(text).text


def count(text: str) -> int:
    return mask_phone_text(text).numbers


def mask_line(line: str) -> str:
    return mask_phone_line(line).text


class PhoneNumbersTest(unittest.TestCase):
    def test_every_phone_shape_is_masked(self) -> None:
        for name, phone in PHONE_SHAPES.items():
            with self.subTest(name):
                self.assertEqual(mask(f"전화 {phone}로 문의"), f"전화 {PHONE_MASK}로 문의")
                self.assertEqual(count(f"전화 {phone}로 문의"), 1)

    def test_every_shape_but_a_close_pair_is_masked_without_a_phone_word(self) -> None:
        for name, phone in PHONE_SHAPES.items():
            if name not in PHONE_WORD_SHAPES:
                with self.subTest(name):
                    self.assertEqual(mask(f"see {phone} here"), f"see {PHONE_MASK} here")

    def test_dates_versions_ranges_and_identifiers_stay_readable(self) -> None:
        for name, text in READABLE_TEXTS.items():
            with self.subTest(name):
                self.assertEqual(mask(text), text)

    def test_digits_in_a_path_stay_readable_and_numbers_in_a_list_stay_masked(self) -> None:
        """Digits inside a path name a folder or a file, as the second-brain notes' temporary folders did on
        2026-12-29; a slash with no folder before it, a name of digits alone, a phone word, or a JSON escape before
        the slash may separate two numbers, so those stay masked."""
        digits = make_phone("031", "234", "5678", separator="")
        mobile = make_phone("010", "2345", "6789", separator="")
        representative = make_phone("1588", "1234")
        paths = [
            f"/private/tmp/claude-502/s/{digits}",
            f"/private/tmp/claude-502/{digits}",
            f"tmp/claude-502/s/{digits}",
            f"claude-502/s/{digits}",
            f"~/{digits}",
            f"./{digits}",
            f"C:\\Users\\me\\{digits}",
            f"https://example.com/posts/{digits}",
            f"Write {digits}/scratchpad/notes.md",
            f"Write {digits}/scratchpad/tscheck/new/mods",
            f"{digits}/notes.md",
            f"~/{representative}",
            f"https://example.com/v2/{representative}",
        ]
        lists = {
            f"{digits}/{mobile}": 2,
            f"전화 {digits} /{mobile}": 2,
            f"{digits} / {mobile}": 2,
            f"{digits}\\/{mobile}": 2,
            f'"{digits}"/{mobile}': 2,
            f"'{digits}'/{mobile}": 2,
            f'"본점"/{mobile}': 1,
            f"전화/{mobile}": 1,
            f"{mobile}/팩스": 1,
            f"tel/{mobile}": 1,
            f"Tel/Fax/{mobile}": 1,
            f"{mobile}/fax": 1,
            f"{mobile}/SMS/info": 1,
            f"{representative}/ARS": 1,
            f"{representative}/edit": 1,
            f"see {representative}/edit/1": 1,
            f"see tmp/123/{digits}": 1,
            f"/{mobile}": 1,
            f"s/{mobile}": 1,
            f"?q={mobile}/info": 1,
            f'"text": "{digits}\\n"': 1,
            f'"text": "{digits}\\n/{mobile}"': 2,
            json.dumps({"tel": f"/{digits}"}): 1,
            json.dumps({"note": f"가게/{mobile}"}): 1,
            json.dumps({"note": f"대표/{representative}"}): 1,
        }
        delta = json.dumps({"text_delta": f"/claude-502/s/{digits}"}) + "\n"
        chunk = json.dumps({"text_delta": f"/{mobile}"}) + "\n"

        for text in paths:
            with self.subTest(text):
                self.assertEqual(mask(text), text)
        for text, numbers in lists.items():
            with self.subTest(text):
                self.assertEqual(count(text), numbers)
                self.assertTrue(has_phone_number(text))
        self.assertEqual(mask_line(delta), delta)
        self.assertEqual(json.loads(mask_line(chunk)), {"text_delta": "/" + PHONE_MASK})

    def test_numbers_in_a_list_shaped_as_a_path_stay_masked(self) -> None:
        """Review of the path rule (2026-12-29): separated numbers, dates, labels, and phone words around a slash
        made a list of numbers read as a path, so a path needs a named folder and no phone word on either side."""
        digits = make_phone("031", "234", "5678", separator="")
        mobile = make_phone("010", "2345", "6789", separator="")
        landline = make_phone("02", "470", "1234")
        dotted = make_phone("010", "2345", "6789", separator=".")
        separated = make_phone("010", "2345", "6789")
        representative = make_phone("1588", "1234")
        texts = {
            f"전화 {mobile}/{landline}/팩스": 2,
            f"{representative}/{landline}/{mobile}": 3,
            f"{landline}/{separated}/{mobile}": 3,
            f"{landline}/{dotted}/{mobile}": 3,
            f"{mobile}/{representative}/{landline}": 3,
            f"/{landline}/{mobile}": 2,
            f"{mobile}/-/팩스": 1,
            f"-/{digits}/{mobile}": 2,
            f"2026-12-29/01/{mobile}": 1,
            f"{mobile}/2026-12-29/메모": 1,
            f"{digits}/H.P {separated}": 2,
            f"{mobile}/tel.no": 1,
            f"{mobile}/Mr.Kim": 1,
            f"{representative}/Co.Ltd": 1,
            f"{mobile}/a.m": 1,
            f"Tel./Fax./{mobile}": 1,
            f"tel1/tel2/{mobile}": 1,
            f"store_tel/main/{mobile}": 1,
            f"phones/main/{mobile}": 1,
            f"T/F/{mobile}": 1,
            f"B1/1F/{mobile}": 1,
            f"AM/PM/{representative}": 1,
            f"{mobile}/main/fax": 1,
            f"{mobile}/Mon/Fri": 1,
            f"{representative}/24h/365d": 1,
            f"tel/fax/{mobile}/H.P": 1,
            f"tel/fax/{mobile}/main/sub": 1,
            f"a/b/{mobile}/fax/info": 1,
            f"tel://kr/{mobile}": 1,
            f"tel:/a/{mobile}": 1,
            f"tel=a/b/{mobile}": 1,
            f"T:\\{mobile}": 1,
            f"P:\\{representative}": 1,
            json.dumps({"tel": f"/a/{mobile}"}): 1,
            json.dumps({"note": f"\\n/a/{mobile}"}): 1,
            f"전화 {digits}/index.html": 1,
            f"Tel {digits}/main.html": 1,
            f"call {digits}/a/b/": 1,
            f"연락처 ~/{digits}": 1,
            f"전화 /var/x/{digits}": 1,
        }

        for text, numbers in texts.items():
            with self.subTest(text):
                self.assertEqual(count(text), numbers)
                self.assertTrue(has_phone_number(text))

    def test_a_close_representative_pair_is_masked_only_near_a_phone_word_on_its_line(self) -> None:
        """Measured on 5.8 GB of conversations: a close 15xx to 18xx pair was a line range unless a phone word or a
        paid or free call note stood near it on its line, as on the support pages a review quotes."""
        close = make_phone("1588", "2000")
        far_word = "고객센터 운영 시간은 평일 아홉 시부터 여섯 시까지이며 주말에는 쉽니다 " + close
        masked_texts = [
            far_word,
            f"{close}(유료)",
            f"{close} (무료)",
            f"{close} (고객센터)",
            f"{close} (대표)",
            f"support phone number given on the page: {close}",
            f"고객센터 lines {close}",
        ]
        readable_texts = [
            f"the loop at {close} and the next",
            f"lines ~{close}",
            f"범위 ({close})",
            f"'tel: {make_phone('1588', '1234')}',\n 'year range': '1800-1900'",
            f"tel: {make_phone('1588', '1234')}\\n year range 1800-1900",
        ]

        self.assertGreater(far_word.index(close) - far_word.index("고객"), 30)
        for text in masked_texts:
            with self.subTest(text):
                self.assertEqual(count(text), 1)
        for text in readable_texts:
            with self.subTest(text):
                self.assertEqual(mask(text), text.replace(make_phone("1588", "1234"), PHONE_MASK))

    def test_a_number_after_a_phone_field_is_masked_without_separators(self) -> None:
        """A padded exchange or a 16xx pair written together is no phone number alone, so only the field's name
        before it, or the tag around it, can mask it."""
        padded = make_phone("02", "0470", "1234", separator="")
        representative = make_phone("1600", "1700", separator="")
        texts = {
            f'{{"TELNO":"{padded}"}}': f'{{"TELNO":"{PHONE_MASK}"}}',
            f'{{"TELNO": " {representative} "}}': f'{{"TELNO": " {PHONE_MASK} "}}',
            f"SITETEL = {representative}": f"SITETEL = {PHONE_MASK}",
            f"<TELNO>{padded}</TELNO>": f"<TELNO>{PHONE_MASK}</TELNO>",
            f"연락처: {representative}": f"연락처: {PHONE_MASK}",
            f"store_phone={representative}": f"store_phone={PHONE_MASK}",
            f"store_phone:{make_phone('1588', '1234')}": f"store_phone:{PHONE_MASK}",
            f"tel_1={representative}": f"tel_1={PHONE_MASK}",
            f"store1Phone: {representative}": f"store1Phone: {PHONE_MASK}",
            f"<BPLC_TELNO>{padded}</BPLC_TELNO>": f"<BPLC_TELNO>{PHONE_MASK}</BPLC_TELNO>",
            f"<tel1> {representative} </tel1>": f"<tel1> {PHONE_MASK} </tel1>",
        }

        self.assertEqual(mask(padded), padded)
        self.assertEqual(mask(representative), representative)

        for text, expected in texts.items():
            with self.subTest(text[:9]):
                self.assertEqual(mask(text), expected)

    def test_a_json_text_line_stays_valid_and_its_escaped_numbers_are_masked(self) -> None:
        """A tool result quoting a public-data response keeps it as JSON text inside a JSON string, so the number
        stands after an escaped quote, a line break, or a Korean letter written as an escape."""
        padded = make_phone("02", "0470", "1234", separator="")
        response = json.dumps({"TELNO": padded, "LOTNO_ADDR": "서울 삼전동"}, ensure_ascii=False)
        entry = {"content": f"{response}\n{MOBILE_PHONE}\t{STORE_PHONE}", "ascii": f"번호{STORE_PHONE}"}
        lines = [json.dumps(entry, ensure_ascii=False), json.dumps(entry)]

        for line in lines:
            with self.subTest(ascii=line.isascii()):
                masked = mask(line)
                value = json.loads(masked)

                self.assertEqual(masked.count(PHONE_MASK), 4)
                self.assertNotIn("1234", masked)
                self.assertIn("삼전동", value["content"])
                self.assertEqual(count(masked), 0)

    def test_another_masking_mark_stays_whole(self) -> None:
        mark = f"{MASK_PREFIX} secret: 40 chars, fingerprint {STORE_PHONE} {MOBILE_PHONE}>"
        text = f"{mark} {STORE_PHONE}"

        self.assertEqual(count(STORE_PHONE + MOBILE_PHONE.join("  ")), 2)
        self.assertEqual(mask(text), f"{mark} {PHONE_MASK}")
        self.assertFalse(has_phone_number(mark))
        self.assertTrue(has_phone_number(text))

    def test_brackets_and_labels_around_a_number_stay_as_written(self) -> None:
        self.assertEqual(mask(f"센터({STORE_PHONE})에"), f"센터({PHONE_MASK})에")
        self.assertEqual(mask(f"대표번호:{make_phone('1588', '1234')}"), f"대표번호:{PHONE_MASK}")
        self.assertEqual(mask(f"Tel. {make_phone('02)470', '1234')}"), f"Tel. {PHONE_MASK}")
        self.assertEqual(mask(f"abc(+82-2) {make_phone('470', '1234')}"), f"abc{PHONE_MASK}")
        self.assertEqual(mask(f"Tel(+82){make_phone('2', '470', '1234')}"), f"Tel{PHONE_MASK}")
        self.assertEqual(mask(f"Tel(+82){make_phone('10', '2345', '6789', separator='')}"), f"Tel{PHONE_MASK}")
        self.assertEqual(mask(f"(+82 (0)2) {make_phone('470', '1234')}"), PHONE_MASK)

    def test_a_number_on_its_own_line_after_a_phone_word_is_masked_before_ordinary_words(self) -> None:
        """A Korean unit after a range is written right after it, so a word that only starts like one ("회원",
        "원격", "시간:") does not make a number a range, and a word on the next line is not read with it."""
        number = make_phone("1588", "3333")
        texts = [
            f"{number}원격",
            f"{number}회원가입",
            f"{number}시간: 09:00",
            f"{number} S동",
            f"고객센터 {number}건의사항",
            f"대표번호 {number}\n시간: 09:00",
            f"tel로 {make_phone('1588', '2000')}",
            f"{make_phone('1588', '2000')} (ARS안내)",
        ]
        readable = [
            f"the loop at {make_phone('1800', '1850')}\n고객 목록",
            f"{number}원이",
            f"{number} 원",
            f"{number}회부터",
        ]

        for text in texts:
            with self.subTest(text):
                self.assertEqual(count(text), 1)
        for text in readable:
            with self.subTest(text):
                self.assertEqual(mask(text), text)

    def test_a_json_line_is_masked_in_its_parsed_values_and_stays_valid(self) -> None:
        """An escape before a number, a number stored as a JSON number, a Korean field name written as escapes, a
        key that ends in a field's name, words after the number, and JSON text inside a value all hide a number from
        a text pattern (reviews of the plan and the code, 2026-12-28)."""
        bare = STORE_PHONE.replace("-", "")
        padded = "02" + "0" + bare[2:]
        representative = make_phone("1588", "1234", separator="")
        nested = json.dumps({"tel": int(bare[1:]), "전화번호": padded})
        entries: list[dict[str, object]] = [
            {"tel": int(representative)},
            {"tel": int(make_phone("82", "10", "2345", "6789", separator=""))},
            {"tel": int(make_phone("10", "2345", "6789", separator=""))},
            {"전화번호": padded, "TELNO": f" {padded} ", "대표전화": representative},
            {"TELNO": f"{bare} (본점)", "가게전화": f"{make_phone('1588', '1234', separator=' ')} (평일)"},
            {"text": f"문의-{STORE_PHONE}, 문의:{STORE_PHONE}, 센터.{STORE_PHONE}", "list": f"목록:\n-{MOBILE_PHONE}"},
            {"type": "tool_result", "content": f"{nested}\nnext line\n  {nested}"},
        ]

        for index, entry in enumerate(entries):
            for is_ascii in (True, False):
                with self.subTest(entry=index, ascii=is_ascii):
                    line = json.dumps(entry, ensure_ascii=is_ascii) + "\n"
                    masked = mask_phone_line(line)
                    written = json.dumps(json.loads(masked.text), ensure_ascii=False)

                    self.assertTrue(masked.text.endswith("\n"))
                    self.assertGreater(masked.numbers, 0)
                    self.assertNotIn(bare[3:], written)
                    self.assertNotIn("1234", written)
                    self.assertNotIn("6789", written)
                    self.assertEqual(sorted(json.loads(masked.text)), sorted(entry))
        nested_entry = mask_phone_line(json.dumps(entries[-1]))
        inner_lines = json.loads(nested_entry.text)["content"].split("\n")

        self.assertEqual(nested_entry.numbers, 4)
        self.assertEqual(json.loads(inner_lines[0]), {"tel": PHONE_MASK, "전화번호": PHONE_MASK})
        self.assertEqual(json.loads(inner_lines[2]), {"tel": PHONE_MASK, "전화번호": PHONE_MASK})

    def test_a_phone_field_is_found_by_its_name_in_any_case_and_through_what_it_holds(self) -> None:
        """A data source writes the field's name in snake or camel case or numbered, and may hold the number in a
        list, an object, a JSON list as text, or a float (review of the fixes, 2026-12-28)."""
        stored = int(make_phone("2470", "1234", separator=""))
        padded = make_phone("02", "0470", "1234", separator="")
        country = int(make_phone("82", "0", "10", "2345", "6789", separator=""))
        entries: list[dict[str, object]] = [
            {"store_phone": stored},
            {"BPLC_TELNO": padded},
            {"storePhone": stored},
            {"tel1": stored},
            {"전화번호1": padded},
            {"tel_1": stored},
            {"전화번호 1": padded},
            {"BPLCTel": stored},
            {"SMSTel": stored},
            {"phone": {"mobile": int(make_phone("10", "2345", "6789", separator=""))}},
            {"tel": int(make_phone("507", "1345", "6789", separator=""))},
            {"tel": int(make_phone("82", "507", "1345", "6789", separator=""))},
            {"TELNO": int(make_phone("2", "0470", "1234", separator=""))},
            {"휴대폰번호": padded},
            {"cellphone": stored},
            {"TELNO": json.dumps([padded])},
            {"TELNO": f"[{make_phone('1588', '1234', separator='')}]"},
            {"TELNO": {"main": padded}},
            {"TELNO": float(stored)},
            {"tel": country},
            {"type": "document", "source": {"type": "text", "data": f"전화 {STORE_PHONE}"}},
            {"type": "document", "source": {"type": "content", "content": [{"type": "text", "text": STORE_PHONE}]}},
            {"type": "tool_result", "content": json.dumps({"tel": stored, "전화번호": padded}, indent=2)},
        ]
        readable = [
            '{"hp": 15000000}',
            '{"hotel": 24701234, "intel": 15881234}',
            '{"phone_count": 24701234}',
            '{"iPhone15": 15000000}',
            '{"phone": {"id": 15012345, "updated_at": 1798400000, "createdAt": 1735300000}}',
        ]

        for entry in entries:
            with self.subTest(str(entry)[:24]):
                masked = mask_phone_line(json.dumps(entry, ensure_ascii=False))

                self.assertGreaterEqual(masked.numbers, 1)
                self.assertNotIn("1234", masked.text)
                self.assertNotIn("6789", masked.text)
                self.assertEqual(sorted(json.loads(masked.text)), sorted(entry))
        for line in readable:
            with self.subTest(line):
                self.assertIs(mask_line(line), line)
        pretty = json.loads(mask_line(json.dumps(entries[-1])))["content"]

        self.assertEqual(json.loads(pretty), {"tel": PHONE_MASK, "전화번호": PHONE_MASK})
        self.assertIn("\n  ", pretty)

    def test_a_json_line_counts_each_number_and_keeps_every_key(self) -> None:
        """A key that meets a mark already there takes a number and never renames the mark's own entry, and a key
        written twice keeps both of its values."""
        lines = [
            json.dumps({PHONE_MASK: "old", STORE_PHONE: "new", MOBILE_PHONE: "other"}, ensure_ascii=False),
            json.dumps({STORE_PHONE: "new", MOBILE_PHONE: "other", PHONE_MASK: "old"}, ensure_ascii=False),
        ]
        repeated = f'{{"a": "{STORE_PHONE}", "a": "ok", "a 2": "keep"}}'
        stored = make_phone("2470", "1234", separator="")
        repeated_fields = [
            f'{{"tel": "clean", "tel": {stored}}}',
            f'{{"tel": {stored}, "tel": {make_phone("1588", "1234", separator="")}}}',
        ]

        for line in lines:
            with self.subTest(line[:4]):
                masked = mask_phone_line(line)
                value = json.loads(masked.text)

                self.assertEqual(masked.numbers, 2)
                self.assertEqual(sorted(value.values()), ["new", "old", "other"])
                self.assertEqual(value[PHONE_MASK], "old")
        self.assertEqual(json.loads(mask_line(repeated)), {"a": PHONE_MASK, "a 3": "ok", "a 2": "keep"})
        for line in repeated_fields:
            with self.subTest(line):
                self.assertNotIn("1234", mask_line(line))

    def test_a_json_line_holding_a_cut_character_pair_stays_valid_utf8_json(self) -> None:
        line = '{"text": "\\ud800 and \\udcea", "tel": "' + STORE_PHONE + '"}\n'
        masked = mask_line(line)

        self.assertEqual(json.loads(masked.encode("utf-8").decode("utf-8"))["tel"], PHONE_MASK)
        self.assertEqual(json.loads(masked)["text"], json.loads(line)["text"])

    def test_a_json_line_without_numbers_and_encoded_data_stay_as_written(self) -> None:
        unchanged = '{"a":  1, "b": "2026-12-28"}\n'
        encoded = "/" + STORE_PHONE.replace("-", "") + "/"
        pictures = [
            json.dumps({"type": "image", "source": {"type": "base64", "data": encoded}}),
            json.dumps({"type": "document", "source": {"type": "base64", "data": encoded}}),
            json.dumps({"type": "thinking", "signature": encoded}),
        ]

        self.assertEqual(count(encoded), 1)
        self.assertIs(mask_line(unchanged), unchanged)
        for picture in pictures:
            with self.subTest(picture[:20]):
                self.assertEqual(mask_line(picture), picture)
        self.assertEqual(mask_line(f"not json {STORE_PHONE}"), f"not json {PHONE_MASK}")
        self.assertEqual(mask_line(f'  "{STORE_PHONE}"\n'), f'  "{PHONE_MASK}"\n')
        self.assertEqual(mask_line(f'  {{"tel": "{STORE_PHONE}"}}\n'), f'  {{"tel": "{PHONE_MASK}"}}\n')

    def test_a_dash_of_ranges_keeps_a_phone_word_or_a_falling_pair_masked(self) -> None:
        """An en dash marks a rising range, so it leaves the pair readable only with no phone word near it and the
        second part above the first (old review records, 2026-12-28)."""
        texts = [
            "대표전화 " + make_phone("1588", "2000", separator="\u2013"),
            "see " + make_phone("1588", "1234", separator="\u2013"),
        ]

        for text in texts:
            with self.subTest(text[:4]):
                self.assertEqual(count(text), 1)

    def test_a_pair_repeating_a_line_link_anchor_stays_readable_beside_a_phone_word(self) -> None:
        """A reviewer's link to a line range of a file named for phones ("…/no-phone-archives.md#L…") put a phone
        word next to the range it repeated, so the range was masked (ttogallae review records, 2026-12-29)."""
        digits = make_phone("031", "234", "5678", separator="")
        texts = [
            "[r3](file:///Users/me/notes/no-phone-archives.md#L1655-L1993) (1655\u20131993줄만)",
            "(file:///Users/me/verify-no-phone-archives/transcript-verify-no-phone-archives.md#L1655-L1993) (1655\u20131993줄만)",
            "see phone.md#L1655-1993: 1655-1993",
            "(file:///Users/me/no-phone.md#L01655-L01993) (1655\u20131993줄만)",
            f"file:///private/tmp/claude-502/s/{digits}",
        ]
        close = make_phone("1588", "2000")
        masked_texts = {
            f"대표전화 {close} (no-phone.md#L1588-L2000)": 1,
            "no-phone.md#L1588-L2000 대표전화 " + make_phone("1588", "1999"): 1,
            f"no-phone.md#L1588-L20001 대표전화 {close}": 1,
            f"no-phone.md#L1588-L2000\n대표전화 {close}": 1,
            f"no-phone.md#L1588-L2000 대표전화 {close}": 1,
            f"no-phone.md#L1588-L2000 {close} (유료)": 1,
            f"no-phone.md#L1588-L2000 {close} 고객센터": 1,
            f"#L1588-2000 대표전화 {close}": 1,
            f"doc.md#L1588-2000-01 대표전화 {close}": 1,
            f"id=#L1588-2000abc 대표전화 {close}": 1,
            "no-phone.md#L1800-L1588 대표전화 " + make_phone("1800", "1588"): 1,
        }
        json_line = json.dumps({"text": texts[0]}) + "\n"

        for text in texts:
            with self.subTest(text):
                self.assertEqual(mask(text), text)
        for text, numbers in masked_texts.items():
            with self.subTest(text):
                self.assertEqual(count(text), numbers)
        self.assertEqual(mask_line(json_line), json_line)

    def test_a_phone_word_labelling_a_number_stays_a_label_near_a_path(self) -> None:
        """Three reviews (2026-12-29) of rules that dropped a phone word inside a path found real numbers let through
        each time, since a phone word in a path often labels the number after it; these stay masked."""
        close = make_phone("1588", "2000")
        wide = make_phone("1588", "9999")
        digits = make_phone("031", "234", "5678", separator="")
        mobile = make_phone("010", "2345", "6789", separator="")
        texts = {
            f"phone/{close}": 1,
            f"/Users/me/phone/{close}": 1,
            f"/Users/me/phone/plan.md and {close}": 1,
            f"see ~/notes/store-phone-list.md then {close}": 1,
            f"[click](https://company.example/phone/index.html) {close}": 1,
            f"https://example.com/docs/phone-guide.md {close}": 1,
            f"https://store.example/contact/phone: {close}": 1,
            f"https://store.example/contact/phone/: {close}": 1,
            f"https://store.example/contact/phone/ {digits}/co.kr": 1,
            f"/Users/me/phone {close}": 1,
            f"/Users/me/phone/ {close}": 1,
            f'"/Users/me/phone-notes/my store/{close}"': 1,
            f'"/Users/me/phone-notes/my store {close}"': 1,
            f'"/Users/me/phone-guide.md {close}"': 1,
            f'[x](/Users/me/phone-guide.md "{close}")': 1,
            f'"/Users/me/phone-notes/my a-1/b/{mobile}"': 1,
            f'"/Users/me/store-phone/a/ {mobile}/info.kr"': 1,
            f"/contact/phone/{STORE_PHONE} {close}": 2,
            f"/contact/store-phone/{STORE_PHONE}/info {close}": 2,
            f"phone.md {close}": 1,
            f"no-phone-archives.md {close}": 1,
            f"전화 /Users/me/plan.md {close}": 1,
            f"see /Users/me/plan.md tel {close}": 1,
            f"전화/example.com {close}": 1,
            f"가게전화/example.com {close}": 1,
            "전화/example.com " + make_phone("1588", "9999", separator="\u2013"): 1,
            f"전화/A/S/ {close}": 1,
            f"~/전화.txt {close}": 1,
            f"/Users/me/전화/ {close}": 1,
            f"전화/example.com {digits}/info.kr": 1,
            f"전화/example.com +82{mobile[1:]}/info.kr": 1,
            f"전화/example.com {make_phone('1588', '1234')}/info.kr": 1,
            f"tel/example.com {close}": 1,
            f"매장tel/example.com {close}": 1,
            f"Tel/Fax/H.P/CS/ {close}": 1,
            f"store-tel/fax/tel.no {close}": 1,
            f"tel/example.com {digits}/info.kr": 1,
            f"/Users/me/contact/store-phone.html {close}": 1,
            f"/Users/me/cs/phone-info.html {close}": 1,
            f"/Users/me/phone_number.html {close}": 1,
            f"/Users/me/tel_no.html {close}": 1,
            f"/Users/me/tel1.html {close}": 1,
            f"/Users/me/phone.co.kr {close}": 1,
            f"/Users/me/storePhone.html {mobile}/info.kr": 1,
            f"/Users/me/phone-notes.md/ {close}": 1,
            f"https://store.example/contact/phone_number.html {close}": 1,
            f"https://store.example/about/phone_number.html {mobile}/info.kr": 1,
            f"https://store.example/about/tel1.html https://store.kr/{mobile}": 1,
            f"tel: /a/phone_number.html {mobile}/info.kr": 1,
            f"store.co.kr/a/phone_number/b {close}": 1,
            "C:\\a\\n-phone.md " + close: 1,
            "C:\\a\\uac00-phone.md " + close: 1,
            f"C:\\Users\\me\\no-phone.md {close}": 1,
            f"https://store.example/phone/help-line {wide}": 1,
            f"https://store.example/phone-notes/help-line {wide}": 1,
            f"https://store.example/phone-notes.html#line {wide}": 1,
            f"https://store.example/phone-notes.html?page {wide}": 1,
            f"https://store.example/phone/index.html {wide} kb.co.kr": 1,
            f"///a/{digits}": 1,
            f"///store/{make_phone('1588', '1234')}": 1,
            f"C:///a/{digits}": 1,
            f"sms:///kr/{digits}": 1,
            f"sms://kr/{digits}": 1,
            f"callto:///kr/{digits}": 1,
            f"tel:{' ' * 30}file:///a/{digits}": 1,
            f"https://store.example/contact?next=/kr/phone-guide.html {close}": 1,
            f'<a href="/about/phone-guide.html"> {close}</a>': 1,
            f"contact:/about/phone-guide.html {close}": 1,
            f"/Users/me/phone-notes/contact/index.html {close}": 1,
            f"/Users/me/phone-guide.html(국민은행 {wide}": 1,
            f"/Users/me/phone-guide.html:본점 {close}": 1,
            f"/Users/me/1phone.html {close}": 1,
            f"/Users/me/phone_no.html {close}": 1,
            f"/Users/me/store-phones.html {close}": 1,
            f"/Users/me/phone-guide.html {wide} KB국민은행": 1,
            f"/Users/me/phone-notes/{STORE_PHONE}/info.html {close}": 2,
        }
        tab_lines = [
            json.dumps({"note": f"전화/example.com\t{close}"}, ensure_ascii=False),
            json.dumps({"note": f"https://store.example/contact/phone_number.html\t{close}"}),
        ]

        for text, numbers in texts.items():
            with self.subTest(text):
                self.assertEqual(count(text), numbers)
        for line in tab_lines:
            with self.subTest(line):
                self.assertEqual(mask_phone_line(line).numbers, 1)

    def test_a_type_key_holding_no_text_names_no_kind(self) -> None:
        """A tool's JSON result may hold "type" as an object or a list, which once stopped the re-masking of old
        records with an unhashable-type error (first re-mask run after the merge, 2026-12-28)."""
        for kind in ({"name": "store"}, ["image"], 3, None):
            record = {"type": kind, "source": {"tel": STORE_PHONE}}
            lines = [json.dumps(record), "[" * 70 + json.dumps(record) + "]" * 70]

            for line in lines:
                with self.subTest(kind=kind, depth=len(line) - len(json.dumps(record))):
                    masked = mask_phone_line(line)

                    self.assertEqual(masked.numbers, 1)
                    self.assertNotIn(STORE_PHONE, masked.text)
                    self.assertIsInstance(json.loads(masked.text), (list, dict))

    def test_a_json_line_nested_too_deep_stays_valid_and_leaves_no_number(self) -> None:
        """Past the shared masking's depth a value is checked by the same rules without recursion: a number under a
        phone field's name at the limit or past it, stored without its zero, or in a line too deep for the reader."""
        tel = int(make_phone("1588", "1234", separator=""))
        stored = int(make_phone("2470", "1234", separator=""))
        deep_lines = [
            '{"a":' * 64 + json.dumps({"tel": tel}) + "}" * 64,
            "[" * 70 + json.dumps({"tel": stored}) + "]" * 70,
            "[" * 70 + json.dumps({"TELNO": [make_phone("02", "0470", "1234", separator="")]}) + "]" * 70,
            json.dumps({"near": STORE_PHONE})[:-1]
            + ', "far": '
            + "[" * 600
            + json.dumps({"tel": tel})
            + "]" * 600
            + "}",
            "[" * 3000 + json.dumps({"tel": tel}) + "]" * 3000,
            "[" * 70
            + json.dumps({"content": json.dumps({"TELNO": [make_phone("02", "0470", "1234", separator="")]})})
            + "]" * 70,
            "[" * 70
            + json.dumps({"content": json.dumps({"전화번호": make_phone("02", "0470", "1234", separator="")})})
            + "]" * 70,
        ]
        long_number = '{"big": ' + "1" * 5000 + f', "tel": {tel}}}'
        signature = json.dumps({"type": "thinking", "signature": "/" + STORE_PHONE.replace("-", "") + "/"})
        clean_deep = "[" * 70 + json.dumps({"content": signature}) + "]" * 70
        plain = "1" * 5000 + " bytes\n"
        clean = "[" * 600 + json.dumps({"n": 1}) + "]" * 600

        for line in deep_lines:
            with self.subTest(len(line)):
                masked = mask_phone_line(line)

                self.assertGreaterEqual(masked.numbers, 1)
                self.assertIn(DEEP_MASK, masked.text)
                self.assertIsInstance(json.loads(masked.text), (list, dict))
                self.assertNotIn("1234", masked.text)
        self.assertIs(mask_line(clean), clean)
        self.assertEqual(count(json.loads(signature)["signature"]), 1)
        self.assertIs(mask_line(clean_deep), clean_deep)
        self.assertIs(mask_line(plain), plain)
        self.assertNotIn(str(tel), mask_line(long_number))
        self.assertIsInstance(json.loads(mask_line(long_number)), dict)

    def test_a_line_the_writer_cannot_write_is_left_out_as_valid_json(self) -> None:
        """A value can be read but nested too deep to write again; the line, or the JSON text in its string, is then
        left out whole rather than written half or not at all (review of the fixes, 2026-12-28)."""
        lines = [json.dumps({"tel": STORE_PHONE}), json.dumps({"content": json.dumps([STORE_PHONE])})]

        for line in lines:
            with self.subTest(line[:9]), mock.patch.object(json, "dumps", side_effect=RecursionError):
                masked = mask_phone_line(line)

            self.assertIn(DEEP_MASK, json.dumps(json.loads(masked.text)))
            self.assertNotIn("1234", masked.text)

    def test_a_reviewer_event_holding_a_numeric_password_and_a_number_stays_valid_json(self) -> None:
        tel = int(make_phone("1588", "1234", separator=""))
        line = json.dumps({"type": "event", "password": 123456, "tel": tel}) + "\n"
        listed = "[" + line.rstrip("\n") + "]\n"
        indented = '    {"a":  1, "b": "2026-12-28"}\n'
        clean = '{"a":  1}\n'
        cut = '{"text": "\\ud800", "password": 123456}\n'
        shadowed = '{"password": "mysecretpassword", "password": "ok"}\n'

        for event in (
            json.loads(mask_review_output_line(line, frozenset())),
            json.loads(mask_review_output_line(listed, frozenset()))[0],
        ):
            self.assertEqual(event["tel"], PHONE_MASK)
            self.assertNotEqual(event["password"], 123456)
        self.assertEqual(mask_review_output_line(indented, frozenset()), indented)
        self.assertNotIn(123456, json.loads(mask_review_output_line(cut, frozenset()).encode("utf-8")).values())
        self.assertEqual(mask_review_output_line(clean, frozenset()), clean)
        self.assertNotIn("mysecret", mask_review_output_line(shadowed, frozenset()))

    def test_record_lines_split_only_at_a_line_feed(self) -> None:
        line = json.dumps({"text": "a\u2028b\u2029c\rd"}, ensure_ascii=False)

        self.assertEqual(split_record_lines(f"{line}\n{line}"), [f"{line}\n", line])
        self.assertEqual(split_record_lines(f"{line}\n"), [f"{line}\n"])

    def test_long_runs_are_masked_in_linear_time(self) -> None:
        """A run of pieces that each start a number but never finish one, or of spaces after a field's name, must
        not make the patterns backtrack (review of the code, 2026-12-28: 20,000 spaces took 4 s)."""
        texts = [
            "1588-" * 40_000 + "(02" * 20_000 + "0" * 200_000 + f" {STORE_PHONE}",
            "phone:" + " " * 200_000 + f"x {STORE_PHONE}",
            "tel" + "\t" * 200_000 + f"x {STORE_PHONE}",
            "contact:" + " " * 200_000 + f"x {STORE_PHONE}",
            "02" + " - " * 100_000 + f"x {STORE_PHONE}",
            "a/" * 100_000 + STORE_PHONE.replace("-", ""),
            f"a/b-c/{STORE_PHONE} " * 20_000 + STORE_PHONE,
        ]
        keys = json.dumps({make_phone("010", "0000", f"{index:04d}"): index for index in range(30_000)})
        lines = json.dumps({"content": "{}\n" * 50_000 + STORE_PHONE})

        for text in texts:
            with self.subTest(text[:8]):
                masked = time_budget.run_within_processor_budget(self, functools.partial(mask, text), LONG_TEXT_SECONDS)

                self.assertTrue(masked.endswith(PHONE_MASK))
        for line in (keys, lines):
            with self.subTest(line[:8]):
                masked_line = time_budget.run_within_processor_budget(
                    self, functools.partial(mask_phone_line, line), LONG_TEXT_SECONDS
                )

                self.assertGreaterEqual(masked_line.numbers, 1)

    def test_masking_twice_changes_nothing_more(self) -> None:
        """A mark names a phone in English, which once made a range beside it read as a number on the second run
        over old review records (2026-12-29)."""
        texts = [
            f"{STORE_PHONE} {MOBILE_PHONE}",
            f'"{STORE_PHONE}", "{make_phone("1599", "2000")}", "{make_phone("1600", "2000")}"',
            f"TELNO: {STORE_PHONE}, see {make_phone('1588', '2000')}/{make_phone('1588', '2114')}",
            f"{STORE_PHONE} / 노드 번호 {make_phone('1580', '1610')}",
            f'"{STORE_PHONE}", "노드 번호 {make_phone("1580", "1610")}", "라인 번호 {make_phone("1580", "1610")}"',
            f'"{STORE_PHONE}", "{STORE_PHONE}", "{make_phone("1599", "2000")}", "{make_phone("1600", "2000")}"',
        ]

        for text in texts:
            with self.subTest(text[-9:]):
                once = mask(text)

                self.assertEqual(mask(once), once)
                self.assertEqual(count(once), 0)


if __name__ == "__main__":
    unittest.main()
