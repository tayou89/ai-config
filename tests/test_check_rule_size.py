"""Tests for scripts/check-rule-size.py.

Each test copies the real script into a small repository with stand-in
rule files, and a Codex home whose session logs name project folders, then
runs it the way the commit check does.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SIZE_SCRIPT = REPOSITORY_ROOT / "scripts" / "check-rule-size.py"
SIZE_SPECIFICATION = importlib.util.spec_from_file_location("check_rule_size", SIZE_SCRIPT)
assert SIZE_SPECIFICATION is not None and SIZE_SPECIFICATION.loader is not None
check_rule_size = importlib.util.module_from_spec(SIZE_SPECIFICATION)
SIZE_SPECIFICATION.loader.exec_module(check_rule_size)
LIMIT = 65536
FAILURE_BYTES = int(LIMIT * check_rule_size.CODEX_FAILURE_SHARE)
CLAUDE_BYTES = 2_000
RULE_BYTES = 1_000
GLOBAL_SOURCE_NAME = "global-instructions.md"
GLOBAL_BYTES = 10_000
OLD_SECONDS = check_rule_size.SESSION_WINDOW_SECONDS + 24 * 60 * 60
RECORD_NAME = check_rule_size.APPROVED_SIZES_NAME
RECORD_OPTION = check_rule_size.RECORD_OPTION
CLAUDE_KEY = "claude"
CODEX_GLOBAL_KEY = "codex_global"
CLAUDE_PROJECT_KEY = "claude_project"
REPOSITORY_CLAUDE_BYTES = 1_000
SEED_RECORD = {CLAUDE_KEY: CLAUDE_BYTES, CODEX_GLOBAL_KEY: GLOBAL_BYTES, CLAUDE_PROJECT_KEY: REPOSITORY_CLAUDE_BYTES}
UNUSABLE_RECORDS = {
    "not JSON": b"not json",
    "a list": b"[2000, 10000]",
    "a missing key": b'{"claude": 2000}',
    "an extra key": b'{"claude": 2000, "codex_global": 10000, "claude_project": 1000, "extra": 1}',
    "a repeated key": b'{"claude": 2000, "claude": 2000, "codex_global": 10000, "claude_project": 1000}',
    "a boolean": b'{"claude": true, "codex_global": 10000, "claude_project": 1000}',
    "a fraction": b'{"claude": 2000.0, "codex_global": 10000, "claude_project": 1000}',
    "a string": b'{"claude": "2000", "codex_global": 10000, "claude_project": 1000}',
    "a negative size": b'{"claude": -1, "codex_global": 10000, "claude_project": 1000}',
    "a size over the budget": b'{"claude": 40000, "codex_global": 10000, "claude_project": 1000}',
    "a byte order mark": b'\xef\xbb\xbf{"claude": 2000, "codex_global": 10000, "claude_project": 1000}',
    "invalid UTF-8": b'{"claude": 2000, "codex_global": 10000, "claude_project": 1000, "\xff": 1}',
    "deep nesting": b'{"claude": '
    + b"[" * 1_100
    + b"0"
    + b"]" * 1_100
    + b', "codex_global": 10000, "claude_project": 1000}',
}
GLOBAL_BUDGET_RECORD = {**SEED_RECORD, CODEX_GLOBAL_KEY: check_rule_size.CODEX_GLOBAL_BUDGET_BYTES}
OLD_RECORD_TEXT = "old record\n"


class RuleSizeFixture:
    def __init__(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.repository = self.root / "repository"
        self.codex_home = self.root / "codex-home"
        self.claude_home = self.root / "claude-home"
        self.session_count = 0

    def create(self) -> None:
        (self.repository / "scripts").mkdir(parents=True)
        shutil.copy2(SIZE_SCRIPT, self.repository / "scripts" / SIZE_SCRIPT.name)
        self.write_bytes(GLOBAL_SOURCE_NAME, CLAUDE_BYTES - RULE_BYTES)
        self.write_bytes("CLAUDE.md", REPOSITORY_CLAUDE_BYTES)
        self.write_bytes("rules/collaboration-core.md", RULE_BYTES)
        self.write_bytes("codex/global-instructions.md", GLOBAL_BYTES)
        settings = {"config": {check_rule_size.CODEX_LIMIT_KEY: LIMIT}}
        (self.repository / "codex" / "settings.json").write_text(json.dumps(settings))
        self.write_record(SEED_RECORD)
        (self.codex_home / check_rule_size.CODEX_SESSIONS_DIRECTORY).mkdir(parents=True)
        (self.claude_home / check_rule_size.CLAUDE_PROJECTS_DIRECTORY).mkdir(parents=True)

    def write_bytes(self, path: str, size: int) -> None:
        target = self.repository / path

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x" * size)

    def write_record(self, record: dict[str, int]) -> None:
        self.write_record_bytes(json.dumps(record).encode())

    def write_record_bytes(self, data: bytes) -> None:
        (self.repository / RECORD_NAME).write_bytes(data)

    def read_record_bytes(self) -> bytes:
        return (self.repository / RECORD_NAME).read_bytes()

    def add_project(self, name: str, sizes: dict[str, int]) -> Path:
        project = self.root / name

        (project / ".git").mkdir(parents=True)
        for relative, size in sizes.items():
            (project / relative).parent.mkdir(parents=True, exist_ok=True)
            (project / relative).write_text("x" * size)
        return project

    def add_session(self, folder: Path, age_seconds: int = 0) -> None:
        first_line = json.dumps({"type": "session_meta", "payload": {"cwd": str(folder)}})
        log = self.add_log(first_line)
        modified = time.time() - age_seconds

        os.utime(log, (modified, modified))

    def add_log(self, first_line: str) -> Path:
        self.session_count += 1
        log: Path = self.codex_home / check_rule_size.CODEX_SESSIONS_DIRECTORY / f"rollout-{self.session_count}.jsonl"

        log.write_text(first_line + "\n" + json.dumps({"type": "event"}) + "\n")
        return log

    def add_transcript(self, folder: Path, age_seconds: int = 0, leading_lines: int = 1) -> None:
        self.session_count += 1
        transcripts = self.claude_home / check_rule_size.CLAUDE_PROJECTS_DIRECTORY / "project"
        transcript = transcripts / f"{self.session_count}.jsonl"
        lines = [json.dumps({"type": "summary"})] * leading_lines + [json.dumps({"type": "user", "cwd": str(folder)})]
        modified = time.time() - age_seconds

        transcripts.mkdir(parents=True, exist_ok=True)
        transcript.write_text("\n".join(lines) + "\n")
        os.utime(transcript, (modified, modified))

    def write_text(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            check_rule_size.CODEX_HOME_VARIABLE: str(self.codex_home),
            check_rule_size.CLAUDE_CONFIG_VARIABLE: str(self.claude_home),
        }

        return subprocess.run(
            [sys.executable, str(self.repository / "scripts" / SIZE_SCRIPT.name), *arguments],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )


class RuleSizeTestCase(unittest.TestCase):
    fixture: RuleSizeFixture

    def setUp(self) -> None:
        self.fixture = RuleSizeFixture()
        self.fixture.create()

    def tearDown(self) -> None:
        self.fixture.directory.cleanup()


class CheckRuleSizeTest(RuleSizeTestCase):
    def test_passes_within_budgets(self) -> None:
        project = self.fixture.add_project("small", {"AGENTS.md": 5_000})
        self.fixture.add_session(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("warning", result.stdout)

    def test_claude_total_over_budget_fails(self) -> None:
        self.fixture.write_bytes("rules/writing.md", check_rule_size.CLAUDE_BUDGET_BYTES)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Claude always-loaded rules", result.stderr)

    def test_codex_project_over_default_limit_warns(self) -> None:
        project = self.fixture.add_project("medium", {"AGENTS.md": check_rule_size.CODEX_DEFAULT_LIMIT_BYTES + 1})
        self.fixture.add_session(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"warning: Codex project instructions in {project}", result.stdout)

    def test_codex_project_over_failure_share_fails(self) -> None:
        project = self.fixture.add_project("large", {"AGENTS.md": FAILURE_BYTES + 1})
        self.fixture.add_session(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"Codex project instructions in {project}", result.stderr)

    def test_codex_global_is_not_added_to_the_project_limit(self) -> None:
        self.fixture.write_bytes("codex/global-instructions.md", check_rule_size.CODEX_GLOBAL_BUDGET_BYTES)
        self.fixture.write_record(GLOBAL_BUDGET_RECORD)
        project = self.fixture.add_project("beside", {"AGENTS.md": check_rule_size.CODEX_DEFAULT_LIMIT_BYTES})
        self.fixture.add_session(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("warning", result.stdout)

    def test_codex_global_over_budget_fails(self) -> None:
        self.fixture.write_bytes("codex/global-instructions.md", check_rule_size.CODEX_GLOBAL_BUDGET_BYTES + 1)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Codex global instructions", result.stderr)

    def test_counts_one_file_per_directory_from_root_to_folder(self) -> None:
        sizes = {
            "CLAUDE.md": 10,
            "AGENTS.md": FAILURE_BYTES,
            "AGENTS.override.md": 1_000,
            "app/AGENTS.md": 1_000,
            "app/web/AGENTS.md": 1_000,
            "other/AGENTS.md": FAILURE_BYTES,
        }
        project = self.fixture.add_project("nested", sizes)
        self.fixture.add_session(project / "app" / "web")
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("largest 3,000 bytes", result.stdout)

    def test_ignores_old_sessions_and_missing_folders(self) -> None:
        project = self.fixture.add_project("old", {"AGENTS.md": FAILURE_BYTES})
        self.fixture.add_session(project, age_seconds=OLD_SECONDS)
        self.fixture.add_session(self.fixture.root / "removed")
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("largest 0 bytes", result.stdout)

    def test_reports_each_project_once(self) -> None:
        project = self.fixture.add_project(
            "shared", {"CLAUDE.md": 10, "AGENTS.md": check_rule_size.CODEX_DEFAULT_LIMIT_BYTES + 1}
        )
        (project / "a").mkdir()
        (project / "b").mkdir()
        self.fixture.add_session(project / "a")
        self.fixture.add_session(project / "b")
        result = self.fixture.run()

        self.assertEqual(result.stdout.count("warning:"), 1, result.stdout)

    def test_skips_logs_it_cannot_read_or_parse(self) -> None:
        project = self.fixture.add_project("counted", {"AGENTS.md": 5_000})
        sessions = self.fixture.codex_home / check_rule_size.CODEX_SESSIONS_DIRECTORY
        self.fixture.add_session(project)
        for first_line in ("[1]", '{"payload": "text"}', '{"payload": {"cwd": 5}}', "not json"):
            self.fixture.add_log(first_line)
        (sessions / "broken.jsonl").symlink_to(sessions / "missing.jsonl")
        (sessions / "folder.jsonl").mkdir()
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("largest 5,000 bytes", result.stdout)

    @unittest.skipIf(os.geteuid() == 0, "root can read a file without read permission")
    def test_skips_a_log_without_read_permission(self) -> None:
        log = self.fixture.add_log("{}")
        log.chmod(0)
        try:
            result = self.fixture.run()
        finally:
            log.chmod(0o600)

        self.assertEqual(result.returncode, 0, result.stderr)


class ClaudeProjectChainTest(RuleSizeTestCase):
    def test_counts_every_claude_file_from_the_folder_up_with_imports_once(self) -> None:
        project = self.fixture.add_project("chain", {"CLAUDE.md": 10_000, "app/.claude/CLAUDE.md": 10_000})
        folder = project / "app"
        self.fixture.write_text(folder / "CLAUDE.local.md", "x" * 10_000)
        self.fixture.write_text(folder / ".claude" / "rules" / "always.md", "x" * 10_000)
        self.fixture.write_text(folder / ".claude" / "rules" / "web.md", "---\npaths: web/**\n---\n" + "x" * 40_000)
        self.fixture.write_text(project / "shared.md", "@CLAUDE.md\n" + "x" * 10_000)
        self.fixture.write_text(folder / "CLAUDE.md", "@../shared.md @../shared.md `@../big.md`\n")
        self.fixture.write_text(project / "big.md", "x" * 40_000)
        self.fixture.add_transcript(folder)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"warning: Claude project instructions in {folder} are 50,", result.stdout)

    def test_fails_past_the_share_of_the_codex_limit(self) -> None:
        project = self.fixture.add_project("large-claude", {"CLAUDE.md": FAILURE_BYTES + 1})
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"Claude project instructions in {project} are", result.stderr)

    def test_reads_agents_beside_claude_only_when_the_setting_says_so(self) -> None:
        project = self.fixture.add_project("agents", {"CLAUDE.md": 1_000, "AGENTS.md": FAILURE_BYTES})
        self.fixture.add_transcript(project)
        without_setting = self.fixture.run()
        options = {"instructionFiles": "claude-md-and-agents-md"}
        setting = {"pluginConfigs": {"cc-plugin-agents-md@builtin": {"options": options}}}
        self.fixture.write_text(self.fixture.repository / "settings.json", json.dumps(setting))
        with_setting = self.fixture.run()

        self.assertEqual(without_setting.returncode, 0, without_setting.stderr)
        self.assertEqual(with_setting.returncode, 1)
        self.assertIn(f"Claude project instructions in {project}", with_setting.stderr)

    def test_reads_agents_alone_when_no_claude_file_is_in_the_chain(self) -> None:
        project = self.fixture.add_project("agents-only", {"AGENTS.md": FAILURE_BYTES + 1})
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertIn(f"Claude project instructions in {project}", result.stderr)

    def test_leaves_out_claudes_own_global_rules_and_import_cycles(self) -> None:
        project = self.fixture.add_project("home-like", {"CLAUDE.md": 1_000})
        self.fixture.write_text(self.fixture.claude_home / "CLAUDE.md", "x" * FAILURE_BYTES)
        self.fixture.write_text(self.fixture.claude_home / "rules" / "core.md", "x" * FAILURE_BYTES)
        self.fixture.write_text(project / "a.md", "@b.md\n")
        self.fixture.write_text(project / "b.md", "@a.md\n@" + str(self.fixture.claude_home / "CLAUDE.md") + "\n")
        self.fixture.write_text(project / ".claude" / "CLAUDE.md", "@../a.md\n")
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reads_the_first_folder_in_a_transcripts_head_and_skips_old_ones(self) -> None:
        late = self.fixture.add_project("late", {"CLAUDE.md": FAILURE_BYTES + 1})
        old = self.fixture.add_project("old", {"CLAUDE.md": FAILURE_BYTES + 1})
        self.fixture.add_transcript(late, leading_lines=check_rule_size.TRANSCRIPT_HEAD_LINES + 50)
        self.fixture.add_transcript(old, age_seconds=OLD_SECONDS)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reports_the_worktrees_of_one_repository_once(self) -> None:
        project = self.fixture.add_project("checkout", {"CLAUDE.md": check_rule_size.CODEX_DEFAULT_LIMIT_BYTES + 1})
        for name in ("first", "second"):
            worktree = project / ".claude" / "worktrees" / name
            git_directory = project / ".git" / "worktrees" / name
            self.fixture.write_text(git_directory / "commondir", "../..\n")
            self.fixture.write_text(worktree / ".git", f"gitdir: {git_directory}\n")
            self.fixture.write_text(worktree / "CLAUDE.md", "x" * (1_000 if name == "first" else 2_000))
            self.fixture.add_transcript(worktree)
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.stdout.count("warning: Claude project instructions"), 1, result.stdout)
        self.assertIn(str(project / ".claude" / "worktrees" / "second"), result.stdout)

    def test_expands_a_file_at_its_fewest_hops_and_stops_after_five(self) -> None:
        project = self.fixture.add_project("hops", {})
        self.fixture.write_text(project / "CLAUDE.md", "@a.md @d1.md @h1.md\n")
        self.fixture.write_text(project / "a.md", "@deep.md\n")
        self.fixture.write_text(project / "deep.md", "x" * 33_000)
        for index in range(1, 4):
            self.fixture.write_text(project / f"d{index}.md", f"@d{index + 1}.md\n")
        self.fixture.write_text(project / "d4.md", "@a.md\n")
        for index in range(1, 6):
            self.fixture.write_text(project / f"h{index}.md", f"@h{index + 1}.md\n")
        self.fixture.write_text(project / "h6.md", "x" * FAILURE_BYTES)
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"warning: Claude project instructions in {project} are 33,", result.stdout)

    def test_ignores_imports_in_code_and_trims_punctuation_and_reads_crlf_headers(self) -> None:
        project = self.fixture.add_project("code", {"big.md": FAILURE_BYTES, "small.md": 33_000})
        fenced = "```\n@big.md\n```\n~~~\n@big.md\n~~~\n``@big.md`` and `@big.md`\nSee @small.md.\n"
        self.fixture.write_text(project / "CLAUDE.md", fenced)
        rule = project / ".claude" / "rules" / "web.md"
        rule.parent.mkdir(parents=True)
        rule.write_bytes(b"---\r\npaths: web/**\r\n---\r\n" + b"x" * FAILURE_BYTES)
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"warning: Claude project instructions in {project} are 33,", result.stdout)

    def test_counts_bytes_as_stored(self) -> None:
        project = self.fixture.add_project("crlf", {})
        (project / "CLAUDE.md").write_bytes(b"x\r\n" * 11_000)
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertIn(f"Claude project instructions in {project} are 33,000 bytes", result.stdout)

    def test_a_folder_it_cannot_measure_is_skipped(self) -> None:
        project = self.fixture.add_project("broken", {})
        (project / "loop.md").symlink_to(project / "loop.md")
        self.fixture.write_text(project / "CLAUDE.md", "@loop.md @" + "x" * 300 + "\n")
        (project / ".git").rmdir()
        (project / ".git").write_bytes(b"\xff\xfe gitdir")
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_leaves_out_the_global_rules_reached_by_walking_up_from_home(self) -> None:
        home = self.fixture.root / "home"
        self.fixture.claude_home = home / ".claude"
        (self.fixture.claude_home / check_rule_size.CLAUDE_PROJECTS_DIRECTORY).mkdir(parents=True)
        self.fixture.write_text(self.fixture.claude_home / "CLAUDE.md", "x" * FAILURE_BYTES)
        self.fixture.write_text(self.fixture.claude_home / "rules" / "core.md", "x" * FAILURE_BYTES)
        project = home / "work"
        self.fixture.write_text(project / "CLAUDE.md", "x" * 1_000)
        self.fixture.add_transcript(project)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("warning: Claude", result.stdout)

    def test_counts_this_repositorys_claude_file_when_it_is_the_claude_folder(self) -> None:
        self.fixture.claude_home = self.fixture.repository
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Claude project rules of this repository: 1,000 of", result.stdout)


class RepositoryClaudeRulesTest(RuleSizeTestCase):
    def test_global_source_counts_only_in_the_claude_total(self) -> None:
        self.fixture.write_bytes(GLOBAL_SOURCE_NAME, CLAUDE_BYTES - RULE_BYTES + 100)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Claude always-loaded rules grew to 2,100 bytes", result.stderr)
        self.assertNotIn("Claude project rules of this repository grew", result.stderr)
        self.assertIn("Claude project rules of this repository: 1,000 of", result.stdout)

    def test_this_layout_counts_the_project_files_and_a_root_claude_file_grows_them(self) -> None:
        loader = "@../AGENTS.md\n"

        self.fixture.write_text(self.fixture.repository / ".claude" / "CLAUDE.md", loader)
        self.fixture.write_bytes("AGENTS.md", REPOSITORY_CLAUDE_BYTES - len(loader))
        (self.fixture.repository / "CLAUDE.md").unlink()
        without_root_file = self.fixture.run()
        self.fixture.write_bytes("CLAUDE.md", 100)
        with_root_file = self.fixture.run()

        self.assertEqual(without_root_file.returncode, 0, without_root_file.stderr)
        self.assertEqual(with_root_file.returncode, 1)
        self.assertIn("Claude project rules of this repository grew to 1,100 bytes", with_root_file.stderr)

    def test_growth_past_the_record_fails_and_record_takes_it(self) -> None:
        self.fixture.write_text(self.fixture.repository / ".claude" / "CLAUDE.md", "@../AGENTS.md\n@../CLAUDE.md\n")
        self.fixture.write_bytes("AGENTS.md", 500)
        grown = self.fixture.run()
        recorded = self.fixture.run(RECORD_OPTION)

        self.assertEqual(grown.returncode, 1)
        self.assertIn("Claude project rules of this repository grew to 1,528 bytes", grown.stderr)
        self.assertEqual(json.loads(self.fixture.read_record_bytes())[CLAUDE_PROJECT_KEY], 1_528)
        self.assertEqual(self.fixture.run().returncode, 0, recorded.stdout)

    def test_counts_only_files_inside_the_repository(self) -> None:
        outside = self.fixture.write_text(self.fixture.root / "outside.md", "x" * 5_000)
        self.fixture.write_text(self.fixture.repository / "CLAUDE.local.md", "x" * 5_000)
        self.fixture.write_text(self.fixture.repository / ".claude" / "CLAUDE.md", f"@{outside}\n")
        result = self.fixture.run()

        self.assertIn("grew to 1,", result.stderr)
        self.assertIn("Claude project rules of this repository: 1,0", result.stdout)

    def test_over_its_budget_fails(self) -> None:
        rules = self.fixture.repository / ".claude" / "rules"

        self.fixture.write_text(rules / "big.md", "x" * check_rule_size.CLAUDE_PROJECT_BUDGET_BYTES)
        result = self.fixture.run()

        self.assertIn("over the 32,768-byte budget", result.stderr)


class SkillSizeTest(RuleSizeTestCase):
    def test_a_skill_over_the_limit_fails_in_either_tool(self) -> None:
        self.fixture.write_bytes("skills/new/SKILL.md", check_rule_size.SKILL_CHARACTER_LIMIT + 1)
        self.fixture.write_bytes("codex/skills/large/SKILL.md", check_rule_size.SKILL_CHARACTER_LIMIT + 1)
        self.fixture.write_bytes("codex/skills/small/SKILL.md", check_rule_size.SKILL_CHARACTER_LIMIT)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("skills/new/SKILL.md is 20,001 characters, over the 20,000-character limit", result.stderr)
        self.assertIn(
            "codex/skills/large/SKILL.md is 20,001 characters, over the 20,000-character limit", result.stderr
        )
        self.assertNotIn("small", result.stderr)

    def test_counts_characters_not_bytes(self) -> None:
        self.fixture.write_text(self.fixture.repository / "skills" / "korean" / "SKILL.md", "가" * 15_000)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)


class ApprovedSizeTest(RuleSizeTestCase):
    def test_sizes_that_match_the_record_pass(self) -> None:
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(RECORD_NAME, result.stdout)

    def test_claude_growth_past_the_record_fails(self) -> None:
        self.fixture.write_bytes("rules/added.md", 100)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Claude always-loaded rules grew to 2,100 bytes, 100 over the approved 2,000", result.stderr)
        self.assertIn(RECORD_OPTION, result.stderr)

    def test_codex_global_growth_past_the_record_fails(self) -> None:
        self.fixture.write_bytes("codex/global-instructions.md", GLOBAL_BYTES + 50)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Codex global instructions grew to 10,050 bytes, 50 over the approved 10,000", result.stderr)

    def test_shrink_below_the_record_fails(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 900)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Claude always-loaded rules shrank to 1,900 bytes, 100 under the approved 2,000", result.stderr)
        self.assertIn(RECORD_OPTION, result.stderr)

    def test_shrink_with_a_lowered_record_passes(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 900)
        self.fixture.write_record({**SEED_RECORD, CLAUDE_KEY: 1_900})
        result = self.fixture.run()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_growth_after_a_lowered_record_fails(self) -> None:
        self.fixture.write_record({**SEED_RECORD, CLAUDE_KEY: 1_900})
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("grew to 2,000 bytes, 100 over the approved 1,900", result.stderr)

    def test_reports_each_direction_apart(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 900)
        self.fixture.write_bytes("codex/global-instructions.md", GLOBAL_BYTES + 1)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Claude always-loaded rules shrank", result.stderr)
        self.assertIn("Codex global instructions grew", result.stderr)

    def test_merged_growth_from_two_branches_fails(self) -> None:
        self.fixture.write_bytes("rules/from-one-branch.md", 100)
        self.fixture.write_bytes("rules/from-another-branch.md", 100)
        self.fixture.write_record({**SEED_RECORD, CLAUDE_KEY: CLAUDE_BYTES + 100})
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("grew to 2,200 bytes, 100 over the approved 2,100", result.stderr)

    def test_merged_shrinks_from_two_branches_pass_once_recorded(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 800)
        self.fixture.write_record({**SEED_RECORD, CLAUDE_KEY: 1_900})
        merged = self.fixture.run()
        recorded = self.fixture.run(RECORD_OPTION)
        checked = self.fixture.run()

        self.assertEqual(merged.returncode, 1)
        self.assertIn("shrank to 1,800 bytes, 100 under the approved 1,900", merged.stderr)
        self.assertIn("1,900 -> 1,800 bytes", recorded.stdout)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_missing_record_fails(self) -> None:
        (self.fixture.repository / RECORD_NAME).unlink()
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"the approved sizes in {RECORD_NAME} cannot be used", result.stderr)
        self.assertIn("restore the file from the last commit", result.stderr)

    def test_unusable_records_fail(self) -> None:
        for case, data in UNUSABLE_RECORDS.items():
            with self.subTest(case):
                self.fixture.write_record_bytes(data)
                result = self.fixture.run()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("cannot be used", result.stderr)
                self.assertIn("restore the file from the last commit", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_shared_totals_are_checked_without_codex_logs(self) -> None:
        shutil.rmtree(self.fixture.codex_home)
        self.fixture.write_bytes("rules/added.md", 10)
        result = self.fixture.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("grew to 2,010 bytes", result.stderr)

    def test_record_writes_the_current_sizes(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 900)
        recorded = self.fixture.run(RECORD_OPTION)
        checked = self.fixture.run()
        expected = {**SEED_RECORD, CLAUDE_KEY: 1_900}

        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        self.assertEqual(json.loads(self.fixture.read_record_bytes()), expected)
        self.assertIn("2,000 -> 1,900 bytes", recorded.stdout)
        self.assertNotIn("an increase", recorded.stdout)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_record_marks_an_increase(self) -> None:
        self.fixture.write_bytes("rules/added.md", 100)
        result = self.fixture.run(RECORD_OPTION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2,000 -> 2,100 bytes (an increase", result.stdout)

    def test_record_marks_only_the_total_that_grew(self) -> None:
        self.fixture.write_bytes("rules/collaboration-core.md", 900)
        self.fixture.write_bytes("codex/global-instructions.md", GLOBAL_BYTES + 5)
        result = self.fixture.run(RECORD_OPTION)
        lines = result.stdout.splitlines()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("  Claude always-loaded rules: 2,000 -> 1,900 bytes", lines)
        self.assertIn("Codex global instructions: 10,000 -> 10,005 bytes (an increase", result.stdout)

    def test_record_creates_a_missing_record(self) -> None:
        (self.fixture.repository / RECORD_NAME).unlink()
        result = self.fixture.run(RECORD_OPTION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("none -> 2,000 bytes", result.stdout)
        self.assertEqual(json.loads(self.fixture.read_record_bytes()), SEED_RECORD)

    def test_record_refuses_to_overwrite_an_unusable_record(self) -> None:
        self.fixture.write_record_bytes(b"{")
        result = self.fixture.run(RECORD_OPTION)

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{RECORD_NAME} exists but cannot be used", result.stderr)
        self.assertEqual(self.fixture.read_record_bytes(), b"{")

    def test_record_twice_writes_the_same_file(self) -> None:
        first_run = self.fixture.run(RECORD_OPTION)
        first = self.fixture.read_record_bytes()
        second_run = self.fixture.run(RECORD_OPTION)

        self.assertEqual(first_run.returncode, 0, first_run.stderr)
        self.assertEqual(second_run.returncode, 0, second_run.stderr)
        self.assertEqual(self.fixture.read_record_bytes(), first)
        self.assertTrue(first.endswith(b"\n"))

    def test_record_refuses_a_total_over_its_budget(self) -> None:
        before = self.fixture.read_record_bytes()

        self.fixture.write_bytes("codex/global-instructions.md", check_rule_size.CODEX_GLOBAL_BUDGET_BYTES + 1)
        result = self.fixture.run(RECORD_OPTION)

        self.assertEqual(result.returncode, 1)
        self.assertIn("over its 32,768-byte budget", result.stderr)
        self.assertEqual(self.fixture.read_record_bytes(), before)

    @unittest.skipIf(os.geteuid() == 0, "root can write into a read-only folder")
    def test_record_write_failure_keeps_the_previous_record(self) -> None:
        before = self.fixture.read_record_bytes()

        self.fixture.write_bytes("rules/added.md", 100)
        self.fixture.repository.chmod(0o555)
        try:
            result = self.fixture.run(RECORD_OPTION)
        finally:
            self.fixture.repository.chmod(0o755)

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"could not write {RECORD_NAME}", result.stderr)
        self.assertEqual(self.fixture.read_record_bytes(), before)
        self.assertEqual(list(self.fixture.repository.glob("*.tmp")), [])

    def test_unknown_argument_fails(self) -> None:
        before = self.fixture.read_record_bytes()
        result = self.fixture.run("--recrd")

        self.assertEqual(result.returncode, 1)
        self.assertIn("usage:", result.stderr)
        self.assertEqual(self.fixture.read_record_bytes(), before)


class ReplaceTextTest(unittest.TestCase):
    directory: tempfile.TemporaryDirectory[str]
    path: Path

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / RECORD_NAME
        self.path.write_text(OLD_RECORD_TEXT)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_replace_writes_the_text_readable_by_everyone(self) -> None:
        check_rule_size._replace_text(self.path, "new record\n")

        self.assertEqual(self.path.read_text(), "new record\n")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.list_temporary_files(), [])

    def test_failed_replace_keeps_the_old_record_and_no_temporary_file(self) -> None:
        with mock.patch.object(check_rule_size.os, "replace", side_effect=OSError("no room")):
            with self.assertRaises(OSError):
                check_rule_size._replace_text(self.path, "new record\n")

        self.assertEqual(self.path.read_text(), OLD_RECORD_TEXT)
        self.assertEqual(self.list_temporary_files(), [])

    def test_interrupted_write_keeps_the_old_record_and_no_temporary_file(self) -> None:
        with mock.patch.object(check_rule_size.Path, "write_text", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                check_rule_size._replace_text(self.path, "new record\n")

        self.assertEqual(self.path.read_text(), OLD_RECORD_TEXT)
        self.assertEqual(self.list_temporary_files(), [])

    def list_temporary_files(self) -> list[Path]:
        return sorted(Path(self.directory.name).glob("*.tmp"))


if __name__ == "__main__":
    unittest.main()
