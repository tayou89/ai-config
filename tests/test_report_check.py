"""Tests for the report shape checks and the hook that runs them after a write to the notes folder."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
HOOK_SCRIPT = SCRIPTS_DIRECTORY / "report-check-hook.py"
CHECK_SCRIPT = SCRIPTS_DIRECTORY / "report_check.py"
HOME = "/Users/someone"
NOTES = f"{HOME}/Library/Application Support/Claude/side-session-notes"
PROJECT_NOTES = f"{HOME}/Documents/session-notes"
MEMORY_LINE = "- [a](a.md) — x\n"
CUT_NOTE = "loads only"


def load_module(name: str, path: Path) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.path.insert(0, str(SCRIPTS_DIRECTORY))
        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"Cannot load {path}")


report_check = load_module("report_check", CHECK_SCRIPT)
report_check_hook = load_module("report_check_hook", HOOK_SCRIPT)
GOOD_REPORT = """---
상태: 결정 대기
---

# 보고서는 짧은 첫 화면으로 씁니다

> [!abstract] 한눈에
> **결론.** 첫 화면에 결론과 할 일을 둡니다.
>
> | 안 | 정확성 |
> | --- | --- |
> | 가 | 높음 |

## 무엇이 문제인가

[[#부록]]에 자세한 것이 있습니다. 파일은 [보고서](file:///Users/someone/a%20b/r.md) line 3에 있습니다.

```
## 요약 (코드 안의 제목은 세지 않음)
7절
```

## 부록

> [!note]- 바뀐 과정
> 1판 요약은 12장에 있었습니다.
"""
LONG_CELL = "가" * 120
BAD_REPORT = f"""# 옛 보고서

작성: {"세션 기록 " * 300}

## 2판 요약

| 하나 | 둘 | 셋 | 넷 | 다섯 | 여섯 | 일곱 |
| --- | --- | --- | --- | --- | --- | --- |
| {LONG_CELL} | b | c | d | e | f | g |

## 1판 요약

7절과 10.1장을 보세요. 경로는 /Users/someone/x.md 입니다.
"""


SHORTENING_HEADER = "| 지우거나 고친 의무 | 남는 문장 | 자리와 읽는 경로 | 사례 |\n| --- | --- | --- | --- |"
SHORTENING_MARKER = "<!-- shortening-rows abc1234..worktree {count} -->"
GOOD_SHORTENING_ROW = (
    '| 1 · 폴더 밖 파일은 절대 경로 | "by its absolute path" | 협업 규칙 "Handing over work", 늘 읽힘 '
    "| 노트 폴더의 노트 → 절대 링크; 임시 폴더 캡처 → 절대 링크 |"
)
BATCH_TWO_DRAFT_ROWS = """\
| 링크는 답 안에 누를 수 있게 | "put every file … in the reply as a clickable link" | 협업 규칙 19줄, 늘 읽힘 | 보고서 넘길 때 같음 |
| 결과는 가장 가벼운 꼴로 | 그림·웹 링크·파일 링크 셋 그대로 | 협업 규칙 21줄, 늘 읽힘 | 비교판은 웹 링크 같음 |
| 자동 병합 금지 | "Never enable GitHub auto-merge" | 변경 요청 만든 뒤 절, 양쪽 사본 | 만든 뒤 단계에서 읽힘 |"""
BATCH_ONE_FIRST_DRAFT = """\
| 지운 글 | 남는 자리 |
| --- | --- |
| 날짜 괄호의 "user decision" | 같은 줄 날짜, 규칙 쓰기의 표기 뜻 |
| 규칙 쓰기 "기록한 곳 한 줄 알림" | 협업 규칙 결정 기록 줄 |
| 화면 목차 줄의 스킬별 시점 | 디자인 규칙 7·9·10·12줄 |
| 코드 스타일 "표준 먼저" 첫 줄 | 작업 원칙 "사용 기간에 맞게" |
| 코드 스타일 "같은 코드 빼기" 절 | 같은 파일 "No Duplicate Logic" |
| 코드 스타일 "여러 축 비교" | 결정 스킬 다섯 축 비교 |
| 타입스크립트 "승인 없이 빌드 금지" | 같은 절 4·5단계, 코드 스타일 |
| 타입스크립트 "같은 커밋" 줄 | 바로 위 줄에 합침 |
| 실행 시험 기동 실패 첫 문장 | 작업 원칙 10 |
| 실행 시험 운영 모드 첫 문장 | 작업 원칙 11 |"""
STRUCTURE_TRIAL_ROWS = """\
| 분야 하나면 마스터 따로 안 둠 | 같은 문장, 까닭만 고침 | 세션 규칙 마스터 절 | 분야 하나 새 프로젝트 때 같음 |
| 관리 세션은 시작 값 때문에 직접 안 함 | 같은 문장, 까닭만 고침 | 세션 규칙 경계 절 | 몇 줄짜리 어림 때 같음 |
| 관리 세션은 어림을 새로 만들지 않음 | 표로 말하기만 예외 | 세션 규칙 경계 절 | 새 측정은 여전히 작업 세션 |
| 깃 역할 11-30 뒤 옮김 | 시험 동안 미룸, 되돌리면 다시 기다림 | 저장소 규칙 역할 목록 | 11-30 지나도 안 옮김 |
| 역할 세션이 분야 일을 맡김 | 시험 동안 마스터가 맡김 | 저장소 규칙 시험 절 | 깃 고침도 마스터가 엶 |
| 역할끼리 서로 검토 | 독립 검토자가 다른 분야도 봄 | 저장소 규칙 시험 절 | 커밋 검사 고침 때 깃 규칙 봄 |
| 관리 세션 직접 조사 금지·도우미 승인 | 마스터만, 시험 동안, 새 보고서 하나 | 저장소 규칙 시험 절 | 역할·다른 마스터는 그대로 |
| 설정 일은 두 역할 세션으로 | 시험 중이면 저장소 규칙을 따름 | 세션 규칙 영역 절 | 또갈래 세션의 설정 요청 때 |"""
BEFORE_AND_AFTER_HEADER = "| 지우거나 고친 의무 | 전 | 후 |\n| --- | --- | --- |"
LESSONS_HEADING_LINE = "## 보관함에 올릴 교훈"
LESSONS_TABLE_HEADER = "| 교훈 | 범위와 한계 | 근거 |\n| --- | --- | --- |"
LESSONS_CHECK = "lessons-section"
NOTES_DOCUMENT = f"{PROJECT_NOTES}/ai-config/plans/plan-a.md"
MISSING_HEADING = f"no `{LESSONS_HEADING_LINE}` heading"


def list_lessons_checks(body: str) -> list[str]:
    text = f"# 제목\n\n## 요약\n\n짧음\n\n{body}"

    return [finding.check for finding in report_check._check_lessons_section(text)]


def list_checks(text: str) -> list[str]:
    return [finding.check for finding in report_check.check_report(text)]


def make_shortening_report(rows: str, count: int = 1, header: str = SHORTENING_HEADER, heading: str = "대조표") -> str:
    marker = SHORTENING_MARKER.format(count=count)

    return f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## {heading}\n\n{marker}\n{header}\n{rows}\n"


class ReportCheckTest(unittest.TestCase):
    def test_report_in_the_new_shape_passes(self) -> None:
        self.assertEqual(report_check.check_report(GOOD_REPORT), [])

    def test_old_shape_problems_are_found(self) -> None:
        self.assertEqual(
            list_checks(BAD_REPORT),
            ["preamble", "opening", "table-cell", "table-columns", "history", "section-number", "bare-path"],
        )

    def test_long_cells_after_the_opening_use_the_body_limit(self) -> None:
        body_row = "| " + "나" * 80 + " | b |"
        text = f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 본문\n\n| 가 | 나 |\n| --- | --- |\n{body_row}\n"

        self.assertEqual(list_checks(text), [])
        self.assertEqual(list_checks(text.replace("나" * 80, "나" * 101)), ["table-cell"])

    def test_link_targets_do_not_count_toward_cell_length(self) -> None:
        link = "[원본](file:///" + "a" * 200 + ".md)"
        text = f"# 제목\n\n> [!abstract] 요약\n>\n> | 원본 |\n> | --- |\n> | {link} |\n"

        self.assertEqual(list_checks(text), [])

    def test_opening_with_many_code_spans_is_found(self) -> None:
        text = "# 제목\n\n> [!abstract] 요약\n> `a` `b` `c` `d` 를 씁니다.\n"

        self.assertEqual(list_checks(text), ["opening-code"])

    def test_title_does_not_count_toward_the_preamble(self) -> None:
        title = "# " + "제" * 60
        preamble = "작" * 395
        text = f"---\n상태: 대기\n---\n\n{title}\n\n{preamble}\n\n## 요약\n\n짧음\n"

        self.assertEqual(list_checks(text), [])
        self.assertEqual(list_checks(text.replace(preamble, preamble + "가" * 10)), ["preamble"])

    def test_escaped_pipes_stay_inside_their_cell(self) -> None:
        text = "# 제목\n\n> [!abstract] 요약\n>\n> | 링크 | 뜻 |\n> | --- | --- |\n> | [[#가\\|나]] | 다 |\n"

        self.assertEqual(report_check._list_table_rows(text), [["링크", "뜻"], ["[[#가\\|나]]", "다"]])

    def test_only_second_level_summary_headings_count_as_history(self) -> None:
        text = "# 요약 보고: 결론\n\n> [!abstract] 요약\n> 짧음\n\n## 결론\n\n### 비교 요약\n\n본문\n"

        self.assertEqual(list_checks(text), [])

    def test_plain_paths_in_markdown_links_are_found(self) -> None:
        text = "# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 본문\n\n[보고서](/Users/someone/r.md)\n"

        self.assertEqual(list_checks(text), ["bare-path"])

    def test_windows_line_ends_read_like_unix_ones(self) -> None:
        self.assertEqual(report_check.check_report(GOOD_REPORT.replace("\n", "\r\n")), [])

    def test_fenced_code_inside_a_callout_is_left_out(self) -> None:
        text = "# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 부록\n\n> ```\n> ## 요약\n> ## 결론\n> ```\n"

        self.assertEqual(list_checks(text), [])

    def test_notes_reports_are_files_inside_a_session_folder(self) -> None:
        self.assertTrue(report_check.is_notes_report(f"{NOTES}/local_1/report.md"))
        self.assertTrue(report_check.is_notes_report(f"{NOTES}/local_1/sub/report.MD"))
        self.assertFalse(report_check.is_notes_report(f"{NOTES}/bulletin.md"))
        self.assertFalse(report_check.is_notes_report(f"{NOTES}/local_1/script.py"))
        self.assertFalse(report_check.is_notes_report("/a/README.md"))

    def test_project_notes_folders_hold_notes_reports_but_their_copies_do_not(self) -> None:
        self.assertTrue(report_check.is_notes_report(f"{PROJECT_NOTES}/ai-config/report.md"))
        self.assertTrue(report_check.is_notes_report(f"{PROJECT_NOTES}/ai-config/reviews/review.md"))
        self.assertFalse(report_check.is_notes_report(f"{PROJECT_NOTES}/top-level.md"))
        self.assertFalse(report_check.is_notes_report(f"{PROJECT_NOTES}-backup/app-notes/local_1/report.md"))
        self.assertFalse(report_check.is_notes_report(f"{PROJECT_NOTES}/ai-config/data.json"))

    def test_app_session_folder_files_are_only_inside_session_named_folders(self) -> None:
        home = Path(HOME)

        self.assertTrue(report_check.is_app_session_folder_file(f"{NOTES}/local_1/report.md", home))
        self.assertTrue(report_check.is_app_session_folder_file(f"{NOTES}/local_1/sub/data.json", home))
        self.assertTrue(report_check.is_app_session_folder_file(f"{HOME}/x/../{NOTES[len(HOME) + 1:]}/local_1/r.md", home))
        self.assertFalse(report_check.is_app_session_folder_file(f"{NOTES}/bulletin.md", home))
        self.assertFalse(report_check.is_app_session_folder_file(f"{NOTES}/.obsidian/workspace.json", home))
        self.assertFalse(report_check.is_app_session_folder_file(f"{PROJECT_NOTES}/ai-config/report.md", home))
        self.assertFalse(
            report_check.is_app_session_folder_file(
                f"{PROJECT_NOTES}-backup/2026-11-23/side-session-notes/local_1/report.md",
                home,
            ),
        )
        self.assertFalse(report_check.is_app_session_folder_file(f"/Users/other/{NOTES[len(HOME) + 1:]}/local_1/r.md", home))

    def test_command_line_reports_and_sets_its_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / "good.md"
            bad = Path(directory) / "bad.md"

            good.write_text(GOOD_REPORT, encoding="utf-8")
            bad.write_text(BAD_REPORT, encoding="utf-8")
            passing = self._run_check(good)
            failing = self._run_check(bad)
        self.assertEqual((passing.returncode, passing.stdout.strip()), (0, "good.md: no findings"))
        self.assertEqual(failing.returncode, 1)
        self.assertIn("[history]", failing.stdout)

    def test_command_line_needs_a_file_and_reports_unreadable_ones(self) -> None:
        missing = self._run_check(Path("/nonexistent/report.md"))
        empty = subprocess.run([sys.executable, str(CHECK_SCRIPT)], check=False, capture_output=True, text=True)

        self.assertEqual((missing.returncode, missing.stdout), (1, ""))
        self.assertIn("report.md: cannot be read", missing.stderr)
        self.assertEqual(empty.returncode, 2)
        self.assertIn("usage:", empty.stderr)

    def _run_check(self, path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), str(path)], check=False, capture_output=True, text=True
        )


class ShorteningTableCheckTest(unittest.TestCase):
    def test_a_table_written_per_requirement_passes(self) -> None:
        self.assertEqual(list_checks(make_shortening_report(GOOD_SHORTENING_ROW)), [])

    def test_surviving_words_must_be_quoted_and_not_called_unchanged(self) -> None:
        unquoted = GOOD_SHORTENING_ROW.replace('"by its absolute path"', "같은 문장")
        unchanged = GOOD_SHORTENING_ROW.replace('"by its absolute path"', '"by its absolute path" 그대로')

        self.assertEqual(list_checks(make_shortening_report(unquoted)), ["shortening-quote"])
        self.assertEqual(list_checks(make_shortening_report(unchanged)), ["shortening-quote"])

    def test_unchanged_words_inside_a_quote_belong_to_the_rule(self) -> None:
        quoted = GOOD_SHORTENING_ROW.replace('"by its absolute path"', '"keep the same action"')

        self.assertEqual(list_checks(make_shortening_report(quoted)), [])

    def test_the_case_needs_an_arrow_and_an_action(self) -> None:
        no_arrow = GOOD_SHORTENING_ROW.replace("노트 폴더의 노트 → 절대 링크; 임시 폴더 캡처 → 절대 링크", "노트 폴더의 노트")
        unchanged = GOOD_SHORTENING_ROW.replace("임시 폴더 캡처 → 절대 링크", "임시 폴더 캡처 → 같음")

        self.assertEqual(list_checks(make_shortening_report(no_arrow)), ["shortening-case"])
        self.assertEqual(list_checks(make_shortening_report(unchanged)), ["shortening-case"])

    def test_the_first_recorded_failure_is_named_by_its_header(self) -> None:
        header = "| 지운 글 | 남는 자리 |\n| --- | --- |"
        text = make_shortening_report("| 링크 규칙 | 협업 규칙 넘기기 절 |", header=header)

        self.assertEqual(list_checks(text), ["shortening-header"])

    def test_the_second_recorded_failure_is_found(self) -> None:
        findings = report_check.check_report(make_shortening_report(BATCH_TWO_DRAFT_ROWS, count=3))

        self.assertEqual(
            [finding.check for finding in findings],
            ["shortening-quote", "shortening-case", "shortening-numbers", "shortening-numbers"],
        )
        self.assertIn("rows that do not quote the surviving words, or call them unchanged: 1", findings[0].detail)
        self.assertIn("case: 3 (first:", findings[1].detail)
        self.assertTrue(all(finding.detail.endswith("see rule-writing") for finding in findings))

    def test_a_requirement_table_of_another_kind_is_left_alone(self) -> None:
        header = "| Requirement | Status |\n| --- | --- |"

        self.assertEqual(list_checks(make_shortening_report("| Login | Done |", header=header)), [])

    def test_the_english_header_is_checked_too(self) -> None:
        header = "| Requirement | Surviving text | Place and reading path | Case |\n| --- | --- | --- | --- |"
        row = "| 1 · Absolute path | kept | collaboration rules | note → link |"

        self.assertEqual(list_checks(make_shortening_report(row, header=header)), ["shortening-quote"])

    def test_tables_in_the_appendix_or_in_fenced_code_are_left_alone(self) -> None:
        old_table = f"{SHORTENING_HEADER}\n| 옛 의무 | 그대로 | 같은 줄 | 같음 |"
        folded_table = "\n".join(f"> {line}" for line in old_table.splitlines())
        appendix = f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 부록\n\n> [!note]- 11-25 대조표\n{folded_table}\n"
        fenced = f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 쓰는 법\n\n```\n{old_table}\n```\n"

        self.assertEqual(list_checks(appendix), [])
        self.assertEqual(list_checks(fenced), [])

    def test_each_table_gets_its_own_findings(self) -> None:
        first = make_shortening_report(GOOD_SHORTENING_ROW.replace('"by its absolute path"', "그대로"), heading="첫 표")
        second = f"\n## 둘째 표\n\n{SHORTENING_HEADER}\n{GOOD_SHORTENING_ROW}\n"
        findings = report_check.check_report(first + second)

        self.assertEqual([finding.check for finding in findings], ["shortening-quote", "shortening-source"])
        self.assertIn('"첫 표"', findings[0].detail)
        self.assertIn('"둘째 표"', findings[1].detail)

    def test_two_tables_without_a_blank_line_between_are_two_tables(self) -> None:
        text = "| 가 | 나 |\n| --- | --- |\n| 1 | 2 |\n| 다 | 라 |\n| --- | --- |\n| 3 | 4 |\n"
        expected = [[["가", "나"], ["1", "2"]], [["다", "라"], ["3", "4"]]]

        self.assertEqual([list(table.rows) for table in report_check._list_tables(text)], expected)

    def test_clause_numbers_are_matched_with_the_marker(self) -> None:
        rows = "\n".join(
            [
                GOOD_SHORTENING_ROW,
                GOOD_SHORTENING_ROW.replace("| 1 · ", "| 3-4, 6 · "),
                GOOD_SHORTENING_ROW.replace("| 1 · ", "| "),
            ],
        )
        findings = report_check.check_report(make_shortening_report(rows, count=6))

        self.assertEqual([finding.check for finding in findings], ["shortening-numbers", "shortening-numbers"])
        self.assertIn("rows that do not start with clause numbers: 1", findings[0].detail)
        self.assertIn("no row under this heading covers clause numbers 2, 5 of 6", findings[1].detail)

    def test_a_table_without_the_marker_is_named(self) -> None:
        report = make_shortening_report(GOOD_SHORTENING_ROW).replace(SHORTENING_MARKER.format(count=1), "표는 아래와 같습니다.")

        self.assertEqual(list_checks(report), ["shortening-source"])

    def test_the_marker_format_is_the_one_the_check_reads(self) -> None:
        marker = report_check.SHORTENING_MARKER.format(source="abc1234..worktree", count=1)
        report = make_shortening_report(GOOD_SHORTENING_ROW)

        self.assertEqual(list_checks(report.replace(SHORTENING_MARKER.format(count=1), marker)), [])

    def test_the_recorded_first_draft_and_structure_trial_tables_are_found(self) -> None:
        first_draft = f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 지운 의무와 남는 자리\n\n{BATCH_ONE_FIRST_DRAFT}\n"
        findings = report_check.check_report(make_shortening_report(STRUCTURE_TRIAL_ROWS, count=0))

        self.assertEqual(list_checks(first_draft), ["shortening-header"])
        self.assertEqual(
            [finding.check for finding in findings],
            ["shortening-quote", "shortening-case", "shortening-numbers"],
        )
        self.assertIn("quote the surviving words, or call them unchanged: 8", findings[0].detail)
        self.assertIn("case: 8 (first:", findings[1].detail)

    def test_a_before_and_after_table_under_the_same_heading_covers_its_numbers(self) -> None:
        before_and_after = f"{BEFORE_AND_AFTER_HEADER}\n| 2 · 링크 규칙 | 답 안에 링크 | 답과 파일 보내기 |"
        same_heading = make_shortening_report(GOOD_SHORTENING_ROW, count=2) + f"\n{before_and_after}\n"
        other_heading = make_shortening_report(GOOD_SHORTENING_ROW, count=2) + f"\n## 뜻이 바뀐 의무\n\n{before_and_after}\n"

        self.assertEqual(list_checks(same_heading), [])
        self.assertEqual(list_checks(other_heading), ["shortening-numbers"])

    def test_a_marked_table_in_the_appendix_is_still_checked(self) -> None:
        marked = f"{SHORTENING_MARKER.format(count=1)}\n{SHORTENING_HEADER}\n| 1 · 링크 | 같은 문장 | 협업 규칙 | 같음 |"
        report = f"# 제목\n\n> [!abstract] 요약\n> 짧음\n\n## 부록\n\n{marked}\n"

        self.assertEqual(list_checks(report), ["shortening-quote", "shortening-case"])

    def test_an_english_like_header_is_named(self) -> None:
        header = "| Requirement | Remaining text |\n| --- | --- |"
        report = make_shortening_report("| Links | collaboration rules |", header=header)

        self.assertEqual(list_checks(report), ["shortening-header"])

    def test_a_glued_second_table_does_not_inherit_the_marker(self) -> None:
        report = make_shortening_report(GOOD_SHORTENING_ROW) + f"{SHORTENING_HEADER}\n{GOOD_SHORTENING_ROW}\n"

        self.assertEqual(list_checks(report), ["shortening-source"])

    def test_a_row_of_single_hyphens_stays_a_row(self) -> None:
        text = "| 가 | 나 |\n| --- | --- |\n| 1 | 2 |\n| - | - |\n| 3 | 4 |\n"
        expected = [[["가", "나"], ["1", "2"], ["-", "-"], ["3", "4"]]]

        self.assertEqual([list(table.rows) for table in report_check._list_tables(text)], expected)

    def test_numbers_above_the_marker_count_and_en_dash_ranges(self) -> None:
        rows = "\n".join(
            [
                GOOD_SHORTENING_ROW.replace("| 1 · ", "| 1–2 · "),
                GOOD_SHORTENING_ROW.replace("| 1 · ", "| 3 · "),
            ],
        )
        findings = report_check.check_report(make_shortening_report(rows, count=2))

        self.assertEqual([finding.check for finding in findings], ["shortening-numbers"])
        self.assertIn("clause numbers 3 are above the marker's 2", findings[0].detail)


class LessonsSectionTest(unittest.TestCase):
    def test_a_section_with_lessons_or_none_passes(self) -> None:
        """What the vault takes for items: a bare list marker and a table it does not read as one count as text."""
        cases = (
            f"{LESSONS_HEADING_LINE}\n\n{LESSONS_TABLE_HEADER}\n| 교훈 하나 | 범위 | 확인한 사실 |\n",
            f"{LESSONS_HEADING_LINE}\n\n- 교훈 하나\n",
            f"{LESSONS_HEADING_LINE}\n\n없음 — 다른 프로젝트에 쓸 교훈이 없습니다.\n\n## 부록\n",
            f"{LESSONS_HEADING_LINE}\n\n```\n예시\n```\n",
            "### 보관함에 올릴 교훈 ##\n\n교훈 하나\n",
            f"{LESSONS_HEADING_LINE}\n\n## 부록\n\n{LESSONS_HEADING_LINE}\n\n교훈 둘\n",
            f"{LESSONS_HEADING_LINE}\n\n{LESSONS_TABLE_HEADER}\n| {{교훈}} | <범위> |  |\n\n표 밖의 교훈\n",
            f"{LESSONS_HEADING_LINE}\r\n\r\n- 교훈 하나\r\n",
            f"{LESSONS_HEADING_LINE}\n\n- \n",
            f"{LESSONS_HEADING_LINE}\n\n    | 교훈 |\n    | --- |\n",
        )

        for body in cases:
            self.assertEqual(list_lessons_checks(body), [], body)

    def test_a_missing_heading_is_named(self) -> None:
        cases = (
            "## 부록\n\n교훈 하나\n",
            f"```\n{LESSONS_HEADING_LINE}\n교훈\n```\n",
            f"```diff\n바뀜\n``` 뒤 글\n\n{LESSONS_HEADING_LINE}\n\n교훈\n",
            f"~~~~\n~~~\n{LESSONS_HEADING_LINE}\n\n교훈\n",
            "## 보관함에 올릴 교훈들\n\n교훈\n",
        )

        for body in cases:
            findings = report_check._check_lessons_section(body)

            self.assertEqual([finding.check for finding in findings], [LESSONS_CHECK], body)
            self.assertIn("heading outside code fences", findings[0].detail)

    def test_a_section_without_lessons_is_named(self) -> None:
        cases = (
            f"{LESSONS_HEADING_LINE}\n\n## 부록\n\n교훈은 부록에\n",
            f"{LESSONS_HEADING_LINE}\n\n{LESSONS_TABLE_HEADER}\n",
            f"{LESSONS_HEADING_LINE}\n\n| 교훈 | 근거\n| --- | ---\n",
            f"{LESSONS_HEADING_LINE}\n\n{LESSONS_TABLE_HEADER}\n| {{교훈}} | <범위> |  |\n",
            f"{LESSONS_HEADING_LINE}\n\n<!-- 교훈을\n적으세요 -->\n",
            f"{LESSONS_HEADING_LINE}\n\n#### 아래 제목만\n",
        )

        for body in cases:
            findings = report_check._check_lessons_section(body)

            self.assertEqual([finding.check for finding in findings], [LESSONS_CHECK], body)
            self.assertIn("holds only headings", findings[0].detail)

    def test_the_vault_documents_are_selected_as_its_sources_select_them(self) -> None:
        home = Path(HOME)
        read = (
            NOTES_DOCUMENT,
            f"{PROJECT_NOTES}/ai-config/reviews/review-packet-a.md",
            f"{PROJECT_NOTES}/new-project/lessons.md",
            f"{PROJECT_NOTES}/ai-config/plans/../plan.md",
            f"{PROJECT_NOTES}/ai-config/backups/../plan.md",
        )
        skipped = (
            f"{PROJECT_NOTES}/ai-config/INDEX.md",
            f"{PROJECT_NOTES}/ai-config/reviews/review-gemini-a.md",
            f"{PROJECT_NOTES}/ai-config/transcript-a.md",
            f"{PROJECT_NOTES}/ai-config/.hidden.md",
            f"{PROJECT_NOTES}/ai-config/report-backup.md",
            f"{PROJECT_NOTES}/ai-config/extracted/a.md",
            f"{PROJECT_NOTES}/ai-config/backups/a.md",
            f"{PROJECT_NOTES}/.question-log/a.md",
            f"{PROJECT_NOTES}/top.md",
            f"{PROJECT_NOTES}/ai-config/data.txt",
            f"{PROJECT_NOTES}/ai-config/plan.MD",
            f"{PROJECT_NOTES}/ai-config/../../README.md",
            "/elsewhere/copy/Documents/session-notes/ai-config/handover.md",
            f"{NOTES}/local_1/report.md",
        )

        for path in read:
            self.assertTrue(report_check._is_vault_notes_document(path, home), path)
        for path in skipped:
            self.assertFalse(report_check._is_vault_notes_document(path, home), path)
        with mock.patch.dict(os.environ, {"HOME": HOME}):
            self.assertTrue(report_check._is_vault_notes_document("~/Documents/session-notes/ai-config/a.md", None))

    def test_a_lessons_file_skips_only_the_first_screen(self) -> None:
        table = f"| {LONG_CELL} | b |\n| --- | --- |\n| c | d |\n"
        long_opening = f"# 교훈 모음\n\n{'가' * 2000}\n\n{LESSONS_HEADING_LINE}\n\n{table}"
        lessons_file = f"{PROJECT_NOTES}/ai-config/lessons.md"
        home = Path(HOME)

        def list_file_checks(path: str, text: str) -> list[str]:
            return [finding.check for finding in report_check.check_report_file(path, text, home)]

        self.assertEqual(list_file_checks(lessons_file, long_opening), ["table-cell"])
        self.assertEqual(list_file_checks(NOTES_DOCUMENT, long_opening), ["preamble", "opening", "table-cell"])
        self.assertEqual(list_file_checks(NOTES_DOCUMENT, BAD_REPORT)[-1], LESSONS_CHECK)
        self.assertNotIn(LESSONS_CHECK, list_file_checks("/elsewhere/report.md", BAD_REPORT))
        self.assertEqual(list_file_checks(lessons_file, ""), [LESSONS_CHECK])


class ReportCheckHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.folder = Path(self.directory.name) / "side-session-notes" / "local_1"
        self.folder.mkdir(parents=True)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_a_report_with_problems_gets_a_notice(self) -> None:
        report = self._write("old.md", BAD_REPORT)
        output = report_check_hook.make_output({"tool_input": {"file_path": str(report)}})
        context = output["hookSpecificOutput"]["additionalContext"] if output else ""

        self.assertTrue(context.startswith("[REPORT CHECK] old.md: "), context)
        self.assertIn("[history]", context)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"] if output else None, "PostToolUse")

    def test_each_report_a_patch_leaves_written_gets_its_notice(self) -> None:
        self._write("old.md", BAD_REPORT)
        self._write("gone.md", BAD_REPORT)
        self._write("good.md", GOOD_REPORT)
        (self.folder / "moved.md").write_text(BAD_REPORT, encoding="utf-8")
        patch = (
            "*** Begin Patch\n*** Update File: old.md\n*** Move to: moved.md\n-x\n+y\n*** Delete File: gone.md\n"
            "*** Update File: good.md\n-x\n+y\n*** End Patch"
        )
        hook_input = {"tool_name": "apply_patch", "tool_input": {"command": patch}, "cwd": str(self.folder)}
        output = report_check_hook.make_output(hook_input)
        context = output["hookSpecificOutput"]["additionalContext"] if output else ""

        self.assertTrue(context.startswith("[REPORT CHECK] moved.md: "), context)
        self.assertNotIn("gone.md", context)
        self.assertNotIn("good.md", context)
        self.assertEqual(context.count("[REPORT CHECK]"), 1)

    def test_a_report_a_shell_patch_program_writes_gets_its_notice(self) -> None:
        """Codex may run apply_patch as a program of a shell line rather than as its patch tool."""
        self._write("old.md", BAD_REPORT)
        command = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: old.md\n-x\n+y\n*** End Patch\nEOF\necho done"
        hook_input = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.folder)}
        output = report_check_hook.make_output(hook_input)
        context = output["hookSpecificOutput"]["additionalContext"] if output else ""

        self.assertTrue(context.startswith("[REPORT CHECK] old.md: "), context)

    def test_a_shortening_table_notice_points_to_rule_writing(self) -> None:
        report = self._write("merge.md", make_shortening_report(BATCH_TWO_DRAFT_ROWS, count=3))
        output = report_check_hook.make_output({"tool_input": {"file_path": str(report)}})
        context = output["hookSpecificOutput"]["additionalContext"] if output else ""

        self.assertIn("see rule-writing [shortening-quote]", context)

    def test_good_reports_indexes_and_other_files_stay_silent(self) -> None:
        cases = (
            self._write("good.md", GOOD_REPORT),
            self._write("INDEX.md", BAD_REPORT),
            Path(self.directory.name) / "elsewhere.md",
            self.folder / "missing.md",
        )
        (Path(self.directory.name) / "elsewhere.md").write_text(BAD_REPORT, encoding="utf-8")

        for path in cases:
            self.assertIsNone(report_check_hook.make_output({"tool_input": {"file_path": str(path)}}), path)
        self.assertIsNone(report_check_hook.make_output({"tool_input": {}}))

    def test_a_notes_document_without_lessons_gets_a_notice_by_hook_and_by_hand(self) -> None:
        home = Path(self.directory.name)
        project = home / "Documents" / "session-notes" / "p"
        report = project / "plan.md"
        lessons_file = project / "lessons.md"
        reviewer_text = project / "review-gemini.md"

        project.mkdir(parents=True)
        for path in (report, lessons_file, reviewer_text):
            path.write_text(GOOD_REPORT, encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            outputs = [
                report_check_hook.make_output({"tool_input": {"file_path": str(path)}})
                for path in (report, lessons_file)
            ]
            quiet = [
                report_check_hook.make_output({"tool_input": {"file_path": str(path)}})
                for path in (reviewer_text, self._write("app.md", GOOD_REPORT))
            ]
        contexts = [output["hookSpecificOutput"]["additionalContext"] if output else "" for output in outputs]
        completed = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), "plan.md"],
            check=False,
            capture_output=True,
            text=True,
            cwd=project,
            env={**os.environ, "HOME": str(home)},
        )

        self.assertTrue(
            contexts[0].startswith(f"[REPORT CHECK] plan.md: {MISSING_HEADING}"), contexts[0]
        )
        self.assertTrue(
            contexts[1].startswith(f"[REPORT CHECK] lessons.md: {MISSING_HEADING}"), contexts[1]
        )
        self.assertIn(f"[{LESSONS_CHECK}]", contexts[0])
        self.assertEqual(quiet, [None, None])
        self.assertEqual(completed.returncode, 1)
        self.assertIn(f"[{LESSONS_CHECK}]", completed.stdout)

    def test_a_patch_path_with_parent_steps_is_judged_where_it_lands(self) -> None:
        """Codex places a patch path in its call's folder as written, `..` included."""
        home = Path(self.directory.name)
        notes = home / "Documents" / "session-notes"
        elsewhere = home / "Documents" / "other"

        for folder in (notes / "p", elsewhere):
            folder.mkdir(parents=True)
        (notes / "p" / "plan.md").write_text(GOOD_REPORT, encoding="utf-8")
        (notes / "top.md").write_text(BAD_REPORT, encoding="utf-8")
        reaching = "*** Begin Patch\n*** Update File: ../session-notes/p/plan.md\n-x\n+y\n*** End Patch"
        leaving = "*** Begin Patch\n*** Update File: ../top.md\n-x\n+y\n*** End Patch"
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            reached = report_check_hook.make_output(
                {"tool_name": "apply_patch", "tool_input": {"command": reaching}, "cwd": str(elsewhere)}
            )
            left = report_check_hook.make_output(
                {"tool_name": "apply_patch", "tool_input": {"command": leaving}, "cwd": str(notes / "p")}
            )
        context = reached["hookSpecificOutput"]["additionalContext"] if reached else ""

        self.assertIn(f"plan.md: {MISSING_HEADING}", context)
        self.assertIsNone(left)

    def test_an_oversized_memory_index_gets_a_notice(self) -> None:
        home = Path(self.directory.name) / "home"
        index = home / ".claude" / "projects" / "-work-project" / "memory" / "MEMORY.md"
        small = home / ".claude" / "projects" / "-work-other" / "memory" / "MEMORY.md"
        note = home / ".claude" / "projects" / "-work-project" / "memory" / "state.md"

        for path, text in ((index, MEMORY_LINE * 101), (small, MEMORY_LINE), (note, "x" * 20_000)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        with mock.patch.dict(
            os.environ, {"HOME": str(home), report_check.CLAUDE_CONFIG_VARIABLE: str(home / ".claude")}
        ):
            output = report_check_hook.make_output({"tool_input": {"file_path": str(index)}})
            quiet = [report_check_hook.make_output({"tool_input": {"file_path": str(path)}}) for path in (small, note)]
        context = output["hookSpecificOutput"]["additionalContext"] if output else ""

        self.assertTrue(context.startswith("[REPORT CHECK] MEMORY.md: the memory index is"), context)
        self.assertIn("101 lines", context)
        self.assertNotIn(CUT_NOTE, context)
        self.assertEqual(quiet, [None, None])

    def test_memory_index_check_measures_bytes_lines_and_the_loaded_part(self) -> None:
        self.assertEqual(report_check.check_memory_index(MEMORY_LINE * 100), [])
        self.assertEqual(len(report_check.check_memory_index("x" * 12_289)), 1)
        self.assertIn(CUT_NOTE, report_check.check_memory_index("x\n" * 201)[0].detail)
        self.assertIn(CUT_NOTE, report_check.check_memory_index("x" * 25_001)[0].detail)
        self.assertEqual(report_check.check_memory_index("x" * 12_288), [])
        self.assertNotIn(CUT_NOTE, report_check.check_memory_index("x\n" * 200)[0].detail)
        self.assertNotIn(CUT_NOTE, report_check.check_memory_index("x" * 25_000)[0].detail)
        claude_folder = Path("/home/.claude")
        self.assertFalse(report_check.is_memory_index("/elsewhere/.claude/projects/p/memory/MEMORY.md", claude_folder))
        self.assertFalse(report_check.is_memory_index("/home/.claude/projects/p/memory/sub/MEMORY.md", claude_folder))
        self.assertTrue(report_check.is_memory_index("/home/.claude/projects/p/memory/MEMORY.md", claude_folder))
        self.assertTrue(report_check.is_memory_index("/home/.claude/projects/q/../p/memory/MEMORY.md", claude_folder))

    def test_memory_index_follows_the_claude_config_folder_and_runs_by_hand(self) -> None:
        claude_folder = Path(self.directory.name) / "config"
        index = claude_folder / "projects" / "p" / "memory" / "MEMORY.md"

        index.parent.mkdir(parents=True)
        index.write_text(MEMORY_LINE * 101, encoding="utf-8")
        with mock.patch.dict(os.environ, {report_check.CLAUDE_CONFIG_VARIABLE: str(claude_folder)}):
            found = report_check.is_memory_index(str(index))
        completed = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), str(index)],
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, report_check.CLAUDE_CONFIG_VARIABLE: str(claude_folder)},
        )

        self.assertTrue(found)
        self.assertEqual(completed.returncode, 1)
        self.assertIn("MEMORY.md: the memory index is", completed.stdout)
        self.assertIn("[memory-index]", completed.stdout)

    def test_hook_script_prints_the_notice_and_survives_bad_input(self) -> None:
        report = self._write("old.md", BAD_REPORT)
        written = self._run_hook(json.dumps({"tool_input": {"file_path": str(report)}}))
        broken = self._run_hook("not json")

        self.assertIn("[REPORT CHECK]", json.loads(written.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual((broken.returncode, broken.stdout), (0, ""))

    def _write(self, name: str, text: str) -> Path:
        path = self.folder / name

        path.write_text(text, encoding="utf-8")
        return path

    def _run_hook(self, stdin: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)], check=False, input=stdin, capture_output=True, text=True
        )


if __name__ == "__main__":
    unittest.main()
