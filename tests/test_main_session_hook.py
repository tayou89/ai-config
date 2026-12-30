#!/usr/bin/env python3
"""Tests for scripts/main-session-hook.py.

Each test runs the hook as Claude Code would, with the hook input on stdin
and the home and Claude folders pointed at a temporary folder holding fake
app session records, a fake transcript, and a fake installed skill, so
nothing on this computer is read.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "main-session-hook.py"
RECORDS_PATH = Path("Library") / "Application Support" / "Claude" / "claude-code-sessions" / "account" / "org"
LEAD_SKILL = "session-management"
SKILL_PATH = Path("skills") / LEAD_SKILL / "SKILL.md"
ENCODING = "utf-8"
EVENT_KEY = "hook_event_name"
TOOL_NAME_KEY = "tool_name"
TOOL_INPUT_KEY = "tool_input"
HOST_SESSION_VARIABLE = "CLAUDE_CODE_HOST_SESSION_ID"
SWITCH_VARIABLE = "MAIN_SESSION_NOTICE"
NOTICE_TAG = "[MAIN SESSION]"
TOOL_NOTICE_TEXT = "file changes and long commands go to a subagent, or to a session of their own"
APPROVED_EXCEPTION_TEXT = "apart from an exception its project's rules record with the user's approval"
NOT_LOADED_TEXT = f"has not loaded the {LEAD_SKILL} skill"
SKILL_COMPACTED_TEXT = f"holds no whole text of the {LEAD_SKILL} skill that matches the installed file"
UNKNOWN_TEXT = f"last Skill tool load of {LEAD_SKILL} left no text this notice can read"
UNREADABLE_TEXT = f"The installed {LEAD_SKILL} skill file cannot be read"
SIZE_TEXT = "Its context is about"
MAIN_SESSION = "local_main"
TERMINAL_MAIN_SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
TERMINAL_OTHER_SESSION = "0a1b2c3d-0000-4000-8000-000000000002"
SESSION_START_STAMP = "2026-11-29T10:00:00Z"
SESSION_START_TIME = 1_795_946_400
# Above every system's largest process id (Linux 4,194,304, macOS 99,999), so no process has it.
ENDED_PID = 4_194_305
CONCURRENT_HOOKS = 3
STARTERS_RECORD = Path(".ai-config-install") / "lineage-starters-v1.json"
STARTED_ONE_TEXT = "started 1 other session and"
CHILD_SESSION = "local_child"
GRANDCHILD_SESSION = "local_grandchild"
OTHER_SESSION = "local_other"
ROLE_NOTICE_TAG = "[ROLE SESSION]"
SMALL_JOB_TEXT = "small jobs, a few brief calls that create or modify no file or setting"
ROLE_TOOL_NOTICE_TEXT = (
    f"which does itself only {SMALL_JOB_TEXT}; file or setting changes and long commands go to the task session of the "
    "step it is finishing"
)
ROLE_TOOL_NOTICE = f"{ROLE_NOTICE_TAG} This is a role session, {ROLE_TOOL_NOTICE_TEXT}, or to its master as new work."
LISTED_TEXT = "is not under another session and its project's role list names it"
TITLE_TAIL_LIMIT_BYTES = 8 << 20
TITLE_PIECE_BYTES = 1 << 20
FILLER_LINE_BYTES = 1_000
SKILL_CHANGED_TEXT = "skill file differs from the text this session last loaded with the Skill tool"
SKILL_NOTICE_TEXT = f"The installed {LEAD_SKILL} skill file"
SKILL_TEXT = "# skill\n\nCoordinate the sessions.\n"
OLD_SKILL_TEXT = "# skill\n\nCoordinate the sessions the old way.\n"
SKILL_FRONT_MATTER = f"---\nname: {LEAD_SKILL}\ndescription: Sessions.\n---\n"
OMITTED_BODY = (
    f"Skill /{LEAD_SKILL} was loaded earlier (see the invoked-skills reminder above); this is a NEW invocation."
)
CUT_SUFFIX = "\n\n[... skill content truncated for compaction; use Read on the skill path if you need the full text]"
MANAGEMENT_ROLE = "웹사이트 관리"
DESIGN_ROLE = "웹사이트 디자인"
DEVELOPMENT_ROLE = "웹사이트 개발"
AGENTS_FILE = "AGENTS.md"
CLAUDE_FILE = "CLAUDE.md"
MANAGEMENT_ITEM = f"- `{MANAGEMENT_ROLE}`: the main session."
DESIGN_ITEM = f"- `{DESIGN_ROLE}` (not main): design work, which opens short-lived sub-sessions."
DEVELOPMENT_ITEM = f"- `{DEVELOPMENT_ROLE}`: code, opened under the master."
ROLE_LIST = "\n".join(
    ["## Role sessions (user decisions, 2026-11-13)", "", MANAGEMENT_ITEM, DESIGN_ITEM, DEVELOPMENT_ITEM, ""]
)
MISPLACED_ROLE_LIST = "\n".join(["## Role sessions", "", MANAGEMENT_ITEM, "", "## Notes", "", DESIGN_ITEM, ""])
FIRST_REQUEST_TOKENS = 90_000
SKILL_LOADED_AT = "2026-11-11T09:28:44.763Z"
SKILL_LOADED_EPOCH = 1_794_389_324.763
SCRIPT_CALL_ID = "repl_2046913a-0000-4000-8000-000000000000"
USER_PROMPT_SUBMIT = "UserPromptSubmit"
PRE_TOOL_USE = "PreToolUse"
SESSION_START = "SessionStart"
OTHER_SIZE_TEXT = "This session's context is about"
COMPACTED_TEXT = "This session was just compacted"
MODEL = "claude-opus-5-5"
WINDOW_KEY = "autoCompactWindow"
WINDOW_VARIABLE = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
PERCENT_OVERRIDE_VARIABLE = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"
DISABLE_VARIABLE = "DISABLE_AUTO_COMPACT"
COMPACTION_VARIABLES = (WINDOW_VARIABLE, PERCENT_OVERRIDE_VARIABLE, DISABLE_VARIABLE)
TRIAL_WINDOW = 350_000
TRIAL_THRESHOLD = 297_500
PAST_TEXT = "past the 85% context threshold"
BELOW_TEXT = "below the 85% context threshold"
WRITING_TOOLS = ("Edit", "Write", "NotebookEdit", "Monitor", "mcp__terminal__run_in_terminal")
GIT_VARIABLE_PREFIX = "GIT_"
HANDED_TEXT = "handed on (맡김) for more than a day"
HANDED_FAILURE_TEXT = "could not finish"
GIT_SETTINGS = ("-c", "user.name=Test", "-c", "user.email=test@example.com")


def run_git(*arguments: str) -> None:
    """Git with the test's own identity and none of this computer's settings, since a Git location variable such as
    GIT_DIR would point `git init` at another repository."""
    inherited = {name: value for name, value in os.environ.items() if not name.startswith(GIT_VARIABLE_PREFIX)}
    environment = {**inherited, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

    subprocess.run(["git", *GIT_SETTINGS, *arguments], env=environment, capture_output=True, check=True)


def make_usage_record(total: int, sidechain: bool = False) -> dict[str, Any]:
    usage = {
        "input_tokens": min(total, 10),
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": max(total - 10, 0),
    }

    message = {"role": "assistant", "model": MODEL, "usage": usage}

    return {"type": "assistant", "isSidechain": sidechain, "message": message}


def make_compaction_record() -> dict[str, Any]:
    return {"type": "system", "subtype": "compact_boundary", "isSidechain": False}


def make_skill_load_records(
    body: str,
    tool_id: str = "toolu_skill",
    is_script: bool = False,
    is_error: bool = False,
    sidechain: bool = False,
    arguments: str | None = None,
) -> list[dict[str, Any]]:
    """A Skill tool call, its result, and the body Claude Code records; a script's call is recorded in the same form, a
    Skill call with a repl_ id, with the call and its result marked virtual (Claude Code 2.1.337, read from a session's
    transcript on 2026-12-07)."""
    tool_input = {"skill": LEAD_SKILL} if arguments is None else {"skill": LEAD_SKILL, "args": arguments}
    call = {"type": "tool_use", "id": tool_id, "name": "Skill", "input": tool_input}
    result = {"type": "tool_result", "tool_use_id": tool_id, "content": "Launching skill", "is_error": is_error}
    calling = {"role": "assistant", "content": [call]}
    ending = {"role": "user", "content": [result]}
    loading = {"role": "user", "content": [{"type": "text", "text": body}]}
    virtual = {"isVirtual": True} if is_script else {}

    return [
        {"type": "assistant", "isSidechain": sidechain, **virtual, "timestamp": SKILL_LOADED_AT, "message": calling},
        {"type": "user", "isSidechain": sidechain, **virtual, "message": ending},
        {"type": "user", "isSidechain": sidechain, "isMeta": True, "sourceToolUseID": tool_id, "message": loading},
    ]


def link_records(
    records: list[dict[str, Any]],
    parent: str | None = None,
    prefix: str = "node",
) -> list[dict[str, Any]]:
    """The records as Claude Code writes the main chain: each line opens with its parent's id and carries its own, each
    record the parent of the next, the first under `parent`."""
    linked: list[dict[str, Any]] = []

    for number, record in enumerate(records):
        own = f"{prefix}-{number}"

        linked.append({"parentUuid": linked[-1]["uuid"] if linked else parent, **record, "uuid": own})
    return linked


def make_restored_skill_record(body: str) -> dict[str, Any]:
    skill = {"name": LEAD_SKILL, "path": f"userSettings:{LEAD_SKILL}", "content": body}

    return {"type": "attachment", "isSidechain": False, "attachment": {"type": "invoked_skills", "skills": [skill]}}


def make_prompt_record(text: str) -> dict[str, Any]:
    return {"type": "user", "timestamp": SESSION_START_STAMP, "message": {"role": "user", "content": text}}


def make_starter_brief(session_id: str) -> str:
    return f"[STARTED BY SESSION {session_id}]\n\n# 작업\n조사합니다."


def make_top_level_brief(session_id: str) -> str:
    return f"[STARTED AS TOP-LEVEL BY SESSION {session_id}]\n마스터를 엽니다."


def make_title_record(title: str, session_id: str = TERMINAL_MAIN_SESSION) -> dict[str, Any]:
    return {"type": "custom-title", "customTitle": title, "sessionId": session_id}


class MainSessionHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name).resolve()
        self._home = self._root / "home"
        self._claude_home = self._root / "claude"
        self._records = self._home / RECORDS_PATH
        self._transcript = self._root / "transcript.jsonl"
        self._project = self._root / "project"
        self._records.mkdir(parents=True)
        self._claude_home.mkdir()
        run_git("init", "-q", str(self._project))

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_top_level_session_that_started_one_is_told_its_role_and_size(self) -> None:
        self._write_main_with_child()
        self._write_transcript(
            make_usage_record(FIRST_REQUEST_TOKENS),
            make_usage_record(FIRST_REQUEST_TOKENS + 120_000),
        )
        context = self._read_turn_context()

        self.assertTrue(context.startswith(NOTICE_TAG))
        self.assertIn(STARTED_ONE_TEXT, context)
        self.assertIn(APPROVED_EXCEPTION_TEXT, context)
        self.assertIn(
            "about 210k, 22% of the 967k automatic compaction point its settings give, below the 85% context threshold",
            context,
        )

    def test_size_past_the_threshold_says_so(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(
            make_usage_record(FIRST_REQUEST_TOKENS),
            make_usage_record(310_000),
        )

        self.assertIn("about 310k, 89% of the 350k automatic compaction point", self._read_turn_context())
        self.assertIn(PAST_TEXT, self._read_turn_context())

    def test_size_at_the_threshold_is_not_yet_past(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD))

        self.assertIn(BELOW_TEXT, self._read_turn_context())

    def test_size_just_over_the_threshold_is_past(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD + 1))

        self.assertIn(PAST_TEXT, self._read_turn_context())

    def test_window_variable_outranks_the_settings_files(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD + 1))
        context = self._read_context(
            MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment={WINDOW_VARIABLE: "500k"}
        )

        self.assertIn("of the 500k automatic compaction point", context)

    def test_window_variable_is_a_literal_token_count_raised_to_the_minimum(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(90_000))
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment={WINDOW_VARIABLE: "350"})

        self.assertIn("of the 100k automatic compaction point", context)

    def test_unusable_window_variable_falls_back_to_the_settings(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment={WINDOW_VARIABLE: "soon"})

        self.assertIn("of the 350k automatic compaction point", context)

    def test_project_settings_outrank_user_settings_and_local_outranks_project(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_settings(self._project / ".claude", {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 400k automatic compaction point", self._read_turn_context())
        self._write_settings(self._project / ".claude", {WINDOW_KEY: 450_000}, name="settings.local.json")
        self.assertIn("of the 450k automatic compaction point", self._read_turn_context())

    def test_model_value_outranks_the_top_level_value_in_the_same_file(self) -> None:
        self._write_main_with_child()
        model_settings = {MODEL: {WINDOW_KEY: 300_000}}
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW, "modelSettings": model_settings})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 300k automatic compaction point", self._read_turn_context())

    def test_model_value_matches_its_long_context_spelling(self) -> None:
        self._write_main_with_child()
        model_settings = {f"{MODEL}[1m]": {WINDOW_KEY: 300_000}}
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW, "modelSettings": model_settings})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 300k automatic compaction point", self._read_turn_context())

    def test_model_value_auto_gives_the_tuned_default_over_the_top_level_value(self) -> None:
        self._write_main_with_child()
        model_settings = {MODEL: {WINDOW_KEY: "auto"}}
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW, "modelSettings": model_settings})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 967k automatic compaction point", self._read_turn_context())

    def test_higher_file_top_level_value_outranks_a_lower_file_model_value(self) -> None:
        self._write_main_with_child()
        model_settings = {MODEL: {WINDOW_KEY: 300_000}}
        self._write_settings(self._claude_home, {"modelSettings": model_settings})
        self._write_settings(self._project / ".claude", {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 400k automatic compaction point", self._read_turn_context())

    def test_values_that_are_not_token_counts_are_skipped(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._project / ".claude", {WINDOW_KEY: "350k"})
        self._write_settings(self._claude_home, {WINDOW_KEY: True})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn("of the 967k automatic compaction point", self._read_turn_context())

    def test_window_is_kept_between_the_minimum_and_the_context_window(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        cases = [(50_000, "100k"), (2_000_000, "1,000k")]

        for window, shown in cases:
            with self.subTest(window=window):
                self._write_settings(self._claude_home, {WINDOW_KEY: window})

                self.assertIn(f"of the {shown} automatic compaction point", self._read_turn_context())

    def test_percent_override_lowers_the_point(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        context = self._read_context(
            MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment={PERCENT_OVERRIDE_VARIABLE: "50"}
        )

        self.assertIn("of the 200k automatic compaction point", context)

    def test_unusable_variable_values_are_skipped(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        cases = [{WINDOW_VARIABLE: "1e999"}, {WINDOW_VARIABLE: "inf"}, {PERCENT_OVERRIDE_VARIABLE: "²"}]

        for environment in cases:
            with self.subTest(environment=environment):
                context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment=environment)

                self.assertIn("of the 967k automatic compaction point", context)

    def test_lowered_point_below_the_minimum_still_warns_other_sessions(self) -> None:
        self._write_settings(self._claude_home, {WINDOW_KEY: 100_000})
        self._write_transcript(make_usage_record(60_000))
        context = self._read_context(None, USER_PROMPT_SUBMIT, extra_environment={PERCENT_OVERRIDE_VARIABLE: "50"})

        self.assertTrue(context.startswith(OTHER_SIZE_TEXT))
        self.assertIn("of the 50k automatic compaction point", context)

    def test_compaction_turned_off_is_said_instead_of_a_threshold(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        cases: list[tuple[dict[str, Any], dict[str, str]]] = [
            ({"autoCompactEnabled": False}, {}),
            ({}, {DISABLE_VARIABLE: "1"}),
        ]

        for settings, environment in cases:
            with self.subTest(settings=settings, environment=environment):
                self._write_settings(self._claude_home, settings)
                context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, extra_environment=environment)

                self.assertIn("about 90k, and its settings turn automatic compaction off", context)

    def test_worktree_reads_the_original_checkout_settings(self) -> None:
        original = self._root / "original"
        worktree = self._root / "worktree"
        run_git("init", "-q", str(original))
        run_git("-C", str(original), "commit", "-q", "--allow-empty", "-m", "start")
        run_git("-C", str(original), "worktree", "add", "-q", str(worktree))
        self._write_main_with_child()
        self._write_settings(original / ".claude", {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, cwd=str(worktree))

        self.assertIn("of the 400k automatic compaction point", context)

    def test_worktree_whose_git_folder_is_gone_shows_a_hook_error_instead_of_reading_its_own_settings(self) -> None:
        worktree = self._root / "worktree"
        worktree.mkdir()
        (worktree / ".git").write_text(f"gitdir: {self._root / 'gone'}\n", encoding=ENCODING)
        self._write_main_with_child()
        self._write_settings(worktree / ".claude", {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        hook_input = {"transcript_path": str(self._transcript), "cwd": str(worktree), EVENT_KEY: USER_PROMPT_SUBMIT}
        result = self._run_process(MAIN_SESSION, json.dumps(hook_input))

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("main-session-hook: GitReadError", result.stderr)

    def test_folder_outside_any_repository_reads_its_own_settings(self) -> None:
        folder = self._root / "plain"
        self._write_main_with_child()
        self._write_settings(folder / ".claude", {WINDOW_KEY: 400_000})
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, cwd=str(folder))

        self.assertIn("of the 400k automatic compaction point", context)

    def test_size_after_the_last_compaction_counts_and_none_before_a_request(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(340_000), make_compaction_record())

        self.assertNotIn(SIZE_TEXT, self._read_turn_context())
        self._write_transcript(
            make_usage_record(340_000),
            make_compaction_record(),
            make_usage_record(120_000),
            make_usage_record(330_000),
            make_compaction_record(),
            make_usage_record(115_000),
        )
        self.assertIn("about 115k, 33% of the 350k", self._read_turn_context())

    def test_quoted_boundary_text_in_a_message_is_not_a_compaction(self) -> None:
        self._write_main_with_child()
        quoted = {"type": "user", "message": {"content": 'grep shows "subtype":"compact_boundary"'}}
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS), quoted)

        self.assertIn("about 90k,", self._read_turn_context())

    def test_size_is_found_before_a_long_tail(self) -> None:
        self._write_main_with_child()
        filler = {"type": "user", "message": {"content": "x" * 1_500_000}}
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS), filler)

        self.assertIn("about 90k,", self._read_turn_context())

    def test_session_outside_the_app_past_the_threshold_gets_the_context_sentence(self) -> None:
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD + 1))
        context = self._read_context(None, USER_PROMPT_SUBMIT)

        self.assertTrue(context.startswith(f"{OTHER_SIZE_TEXT} 298k"))
        self.assertIn(PAST_TEXT, context)

    def test_task_session_past_the_threshold_gets_the_context_sentence(self) -> None:
        self._write_main_with_child()
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD + 1))

        self.assertTrue(self._read_context(CHILD_SESSION, USER_PROMPT_SUBMIT).startswith(OTHER_SIZE_TEXT))

    def test_session_outside_the_app_below_the_threshold_gets_nothing(self) -> None:
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD))

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_subagent_past_the_threshold_gets_nothing(self) -> None:
        self._write_settings(self._claude_home, {WINDOW_KEY: TRIAL_WINDOW})
        self._write_transcript(make_usage_record(TRIAL_THRESHOLD + 1))

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "agent_id": "agent"}), "")

    def test_lead_session_is_told_after_a_compaction(self) -> None:
        self._write_main_with_child()
        context = self._read_context(MAIN_SESSION, SESSION_START, source="compact")

        self.assertTrue(context.startswith(NOTICE_TAG))
        self.assertIn(COMPACTED_TEXT, context)

    def test_other_session_starts_get_nothing(self) -> None:
        self._write_main_with_child()
        cases = [(MAIN_SESSION, "startup"), (CHILD_SESSION, "compact"), (None, "compact")]

        for session_id, source in cases:
            with self.subTest(session_id=session_id, source=source):
                self.assertEqual(self._run_hook(session_id, {EVENT_KEY: SESSION_START, "source": source}), "")

    def test_sidechain_requests_do_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(
            make_usage_record(FIRST_REQUEST_TOKENS),
            make_usage_record(FIRST_REQUEST_TOKENS + 50_000),
            make_usage_record(900_000, sidechain=True),
        )

        self.assertIn("about 140k,", self._read_turn_context())

    def test_records_without_input_tokens_do_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(
            make_usage_record(0),
            make_usage_record(FIRST_REQUEST_TOKENS),
            make_usage_record(FIRST_REQUEST_TOKENS + 30_000),
        )

        self.assertIn("about 120k,", self._read_turn_context())

    def test_counts_every_session_it_started_including_archived(self) -> None:
        self._write_record(MAIN_SESSION)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)
        self._write_record(OTHER_SESSION, spawned_from=MAIN_SESSION, archived=True)

        self.assertIn("started 2 other sessions", self._read_turn_context())

    def test_terminal_session_that_briefed_one_is_told_its_role(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        output = self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})
        context = json.loads(output)["hookSpecificOutput"]["additionalContext"]

        self.assertTrue(context.startswith(NOTICE_TAG))
        self.assertIn(STARTED_ONE_TEXT, context)

    def test_terminal_session_briefed_by_another_is_not_main_even_with_its_own_sessions(self) -> None:
        self._write_transcript(make_prompt_record(make_starter_brief(TERMINAL_OTHER_SESSION)))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION}), "")

    def test_terminal_session_started_as_top_level_that_briefed_one_is_told_its_role(self) -> None:
        self._write_transcript(make_prompt_record(f"[STARTED AS TOP-LEVEL BY SESSION {TERMINAL_OTHER_SESSION}]\n마스터"))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        output = self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})

        self.assertTrue(json.loads(output)["hookSpecificOutput"]["additionalContext"].startswith(NOTICE_TAG))

    def test_other_starters_and_quoted_briefs_do_not_count(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        self._write_briefed_transcript("other", make_starter_brief(TERMINAL_OTHER_SESSION))
        self._write_briefed_transcript("quoted", f"인용: {make_starter_brief(TERMINAL_MAIN_SESSION)!r}")

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION}), "")

    def test_brief_with_a_file_time_before_the_session_still_counts(self) -> None:
        """The laptop clock stepped back after a child was written (2026-12-06), so file times cannot order them."""
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        child = self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))

        os.utime(child, (time.time(), SESSION_START_TIME - 60))
        output = self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})

        self.assertIn(STARTED_ONE_TEXT, json.loads(output)["hookSpecificOutput"]["additionalContext"])

    def test_transcript_rewritten_with_the_same_time_is_read_again(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        child = self._write_briefed_transcript("child", "설정을 정리합니다.")
        hook_input = {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION}

        os.utime(child, (time.time(), SESSION_START_TIME + 60))
        self.assertEqual(self._run_hook(None, hook_input), "")
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        os.utime(child, (time.time(), SESSION_START_TIME + 60))
        output = json.loads(self._run_hook(None, hook_input))

        self.assertIn(STARTED_ONE_TEXT, output["hookSpecificOutput"]["additionalContext"])

    def test_unreadable_starter_record_is_read_again_from_the_transcripts(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        record = self._claude_home / STARTERS_RECORD

        record.parent.mkdir(parents=True)
        record.write_text("{not json", encoding=ENCODING)
        output = self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})

        self.assertIn(STARTED_ONE_TEXT, json.loads(output)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(len(json.loads(record.read_text(encoding=ENCODING))), 1)

    def test_transcript_cut_and_written_again_with_the_same_size_and_time_is_read_again(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        brief = make_starter_brief(TERMINAL_MAIN_SESSION)
        child = self._write_briefed_transcript("child", "a" * (len(json.dumps(brief)) - 2))
        written = child.stat()

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION}), "")
        with child.open("r+b") as stream:
            stream.truncate(0)
            stream.write((json.dumps(make_prompt_record(brief)) + "\n").encode(ENCODING))
        os.utime(child, ns=(written.st_atime_ns, written.st_mtime_ns))
        rewritten = child.stat()

        self.assertEqual((rewritten.st_ino, rewritten.st_size), (written.st_ino, written.st_size))
        self.assertEqual(rewritten.st_mtime_ns, written.st_mtime_ns)
        self.assertIn(STARTED_ONE_TEXT, self._read_terminal_turn_context())

    def test_transcript_replaced_by_another_file_with_the_same_size_and_time_is_read_again(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        brief = make_starter_brief(TERMINAL_MAIN_SESSION)
        child = self._write_briefed_transcript("child", "a" * (len(json.dumps(brief)) - 2))
        replacement = self._root / "replacement.jsonl"
        written = child.stat()

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION}), "")
        replacement.write_text(json.dumps(make_prompt_record(brief)) + "\n", encoding=ENCODING)
        os.utime(replacement, ns=(written.st_atime_ns, written.st_mtime_ns))
        os.replace(replacement, child)
        replaced = child.stat()

        self.assertNotEqual(replaced.st_ino, written.st_ino)
        self.assertEqual((replaced.st_size, replaced.st_mtime_ns), (written.st_size, written.st_mtime_ns))
        self.assertIn(STARTED_ONE_TEXT, self._read_terminal_turn_context())

    def test_temporary_record_of_an_ended_hook_is_removed_and_a_running_ones_kept(self) -> None:
        """A hook stopped at its time limit leaves its temporary record, which nothing else removes."""
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        record = self._claude_home / STARTERS_RECORD
        ended = record.with_name(f"{record.name}.{ENDED_PID}.tmp")
        running = record.with_name(f"{record.name}.{os.getpid()}.tmp")

        record.parent.mkdir(parents=True)
        ended.write_text("{", encoding=ENCODING)
        running.write_text("{", encoding=ENCODING)

        self.assertIn(STARTED_ONE_TEXT, self._read_terminal_turn_context())
        self.assertFalse(ended.exists())
        self.assertTrue(running.exists())

    def test_hooks_writing_the_starter_record_at_once_leave_it_whole(self) -> None:
        """Each hook replaces the record whole; this runs them together but cannot force their writes to interleave."""
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        for number in range(CONCURRENT_HOOKS):
            self._write_briefed_transcript(f"child-{number}", make_starter_brief(TERMINAL_MAIN_SESSION))
        with ThreadPoolExecutor(max_workers=CONCURRENT_HOOKS) as pool:
            contexts = list(pool.map(lambda _: self._read_terminal_turn_context(), range(CONCURRENT_HOOKS)))
        record = json.loads((self._claude_home / STARTERS_RECORD).read_text(encoding=ENCODING))

        for context in contexts:
            self.assertIn(f"started {CONCURRENT_HOOKS} other sessions and", context)
        self.assertEqual(len(record), CONCURRENT_HOOKS)

    def test_session_under_another_is_not_main_even_with_its_own_sessions(self) -> None:
        self._write_main_with_child()
        self._write_record(GRANDCHILD_SESSION, spawned_from=CHILD_SESSION)

        self.assertEqual(self._run_hook(CHILD_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_detached_session_with_sessions_is_main(self) -> None:
        self._write_record(CHILD_SESSION, spawned_from=OTHER_SESSION, detached=True)
        self._write_record(GRANDCHILD_SESSION, spawned_from=CHILD_SESSION)

        self.assertIn(NOTICE_TAG, self._read_context(CHILD_SESSION, USER_PROMPT_SUBMIT))

    def test_top_level_session_without_sessions_is_not_main(self) -> None:
        self._write_record(MAIN_SESSION)
        self._write_record(OTHER_SESSION)

        self.assertEqual(self._run_hook(MAIN_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_role_marked_not_main_is_told_it_is_a_role_session(self) -> None:
        self._write_record(MAIN_SESSION, spawned_from=OTHER_SESSION, detached=True, title=DESIGN_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        turn_context = self._read_turn_context()
        tool_context = self._read_context(MAIN_SESSION, PRE_TOOL_USE, tool_name="Edit", tool_input={})

        self.assertTrue(turn_context.startswith(ROLE_NOTICE_TAG))
        self.assertIn(f"`{DESIGN_ROLE}`", turn_context)
        self.assertNotIn(NOTICE_TAG, turn_context)
        self.assertIn(ROLE_TOOL_NOTICE_TEXT, tool_context)

    def test_role_session_under_a_master_gets_role_size_and_skill_sentences(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DEVELOPMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        loading = make_skill_load_records(self._make_skill_body(OLD_SKILL_TEXT))

        self._write_transcript(*loading, make_usage_record(812_345))
        self._write_skill()
        context = self._read_context(CHILD_SESSION, USER_PROMPT_SUBMIT)

        self.assertTrue(context.startswith(ROLE_NOTICE_TAG))
        self.assertIn(
            "it takes no new work: it finishes the step it is on and hands its open items to its master", context
        )
        self.assertIn(f"doing itself only {SMALL_JOB_TEXT}", context)
        self.assertIn("file or setting changes, research, longer checks", context)
        self.assertIn(
            "belong to that step's task session or, as new work, to the master, other sessions' requests included",
            context,
        )
        self.assertIn("about 812k, 84% of the 967k automatic compaction point its settings give, below", context)
        self.assertIn(SKILL_CHANGED_TEXT, context)

    def test_role_session_under_a_master_gets_the_tool_notice(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DEVELOPMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        context = self._read_context(CHILD_SESSION, PRE_TOOL_USE, tool_name="Write", tool_input={})

        self.assertEqual(context, ROLE_TOOL_NOTICE)

    def test_role_session_foreground_command_gets_nothing(self) -> None:
        self._write_master_with_development_role()
        hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Bash", TOOL_INPUT_KEY: {"command": "git status"}}

        self.assertEqual(self._run_hook(CHILD_SESSION, hook_input), "")

    def test_role_session_background_server_start_gets_the_tool_notice(self) -> None:
        self._write_master_with_development_role()
        tool_input = {"command": "npm run dev", "run_in_background": True}
        context = self._read_context(CHILD_SESSION, PRE_TOOL_USE, tool_name="Bash", tool_input=tool_input)

        self.assertEqual(context, ROLE_TOOL_NOTICE)

    def test_task_session_outside_the_role_list_gets_nothing(self) -> None:
        self._write_master_with_development_role()
        self._write_record(GRANDCHILD_SESSION, spawned_from=CHILD_SESSION, title="결제 화면 고치기")

        self.assertEqual(self._run_hook(GRANDCHILD_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_task_session_with_a_role_title_gets_nothing(self) -> None:
        self._write_master_with_development_role()
        self._write_record(GRANDCHILD_SESSION, spawned_from=CHILD_SESSION, title=DEVELOPMENT_ROLE)
        hook_inputs: list[dict[str, Any]] = [
            {EVENT_KEY: USER_PROMPT_SUBMIT},
            {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Edit", TOOL_INPUT_KEY: {}},
        ]

        for hook_input in hook_inputs:
            with self.subTest(event=hook_input[EVENT_KEY]):
                self.assertEqual(self._run_hook(GRANDCHILD_SESSION, hook_input), "")

    def test_listed_master_before_its_first_session_is_main(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        turn_context = self._read_turn_context()
        tool_context = self._read_context(MAIN_SESSION, PRE_TOOL_USE, tool_name="Edit", tool_input={})
        compact_context = self._read_context(MAIN_SESSION, SESSION_START, source="compact")

        self.assertTrue(turn_context.startswith(NOTICE_TAG))
        self.assertIn(f"{LISTED_TEXT} `{MANAGEMENT_ROLE}`, so it is a main session", turn_context)
        self.assertIn(TOOL_NOTICE_TEXT, tool_context)
        self.assertTrue(compact_context.startswith(NOTICE_TAG))
        self.assertIn(COMPACTED_TEXT, compact_context)

    def test_listed_master_moved_to_the_top_level_is_main(self) -> None:
        self._write_record(MAIN_SESSION, spawned_from=OTHER_SESSION, detached=True, title=MANAGEMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        self.assertIn(LISTED_TEXT, self._read_turn_context())

    def test_set_apart_role_before_its_first_session_is_a_role_session(self) -> None:
        self._write_record(MAIN_SESSION, title=DESIGN_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        self.assertTrue(self._read_turn_context().startswith(ROLE_NOTICE_TAG))

    def test_listed_master_title_outside_the_role_list_is_not_main(self) -> None:
        self._write_record(MAIN_SESSION, title=DESIGN_ROLE)
        self._write_rules(AGENTS_FILE, MISPLACED_ROLE_LIST)

        self.assertEqual(self._run_hook(MAIN_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_terminal_master_named_by_its_title_is_main(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        briefs = {"started as top-level": make_top_level_brief(TERMINAL_OTHER_SESSION), "opened by the user": "안녕"}

        for name, brief in briefs.items():
            with self.subTest(brief=name):
                self._write_transcript(make_prompt_record(brief), make_title_record(MANAGEMENT_ROLE))
                context = self._read_terminal_turn_context()

                self.assertTrue(context.startswith(NOTICE_TAG))
                self.assertIn(f"{LISTED_TEXT} `{MANAGEMENT_ROLE}`", context)

    def test_terminal_master_gets_the_tool_notice(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION)),
            make_title_record(MANAGEMENT_ROLE),
        )
        hook_input = {
            EVENT_KEY: PRE_TOOL_USE,
            TOOL_NAME_KEY: "Write",
            TOOL_INPUT_KEY: {},
            "session_id": TERMINAL_MAIN_SESSION,
        }
        output = self._run_hook(None, hook_input)

        self.assertIn(TOOL_NOTICE_TEXT, json.loads(output)["hookSpecificOutput"]["additionalContext"])

    def test_terminal_sessions_that_are_not_a_listed_top_level_title_are_not_main(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        cases = {
            "started under another": [
                make_prompt_record(make_starter_brief(TERMINAL_OTHER_SESSION)),
                make_title_record(MANAGEMENT_ROLE),
            ],
            "unlisted title": [
                make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION)),
                make_title_record("결제"),
            ],
            "no title": [make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION))],
            "another session's title": [
                make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION)),
                make_title_record(MANAGEMENT_ROLE, TERMINAL_OTHER_SESSION),
            ],
            "renamed since": [
                make_prompt_record("안녕"),
                make_title_record(MANAGEMENT_ROLE),
                make_title_record("결제"),
            ],
            "quoted title record": [
                make_prompt_record(json.dumps(make_title_record(MANAGEMENT_ROLE), separators=(",", ":"))),
            ],
            "title record nested in a message": [
                {**make_prompt_record("안녕"), "nested": make_title_record(MANAGEMENT_ROLE)},
            ],
            "title cleared since": [
                make_prompt_record("안녕"),
                make_title_record(MANAGEMENT_ROLE),
                make_title_record(""),
            ],
        }

        for name, records in cases.items():
            with self.subTest(case=name):
                self._write_transcript(*records)

                self.assertEqual(self._run_terminal_turn(), "")

    def test_terminal_title_is_this_sessions_latest_in_any_case(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record("안녕"),
            make_title_record("결제"),
            make_title_record(MANAGEMENT_ROLE, TERMINAL_MAIN_SESSION.upper()),
        )

        self.assertIn(f"{LISTED_TEXT} `{MANAGEMENT_ROLE}`", self._read_terminal_turn_context())

    def test_terminal_title_is_not_read_without_a_session_id(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record("안녕"),
            make_title_record(MANAGEMENT_ROLE, TERMINAL_OTHER_SESSION),
            make_title_record(MANAGEMENT_ROLE),
        )

        for session_id in (None, 7, ""):
            with self.subTest(session_id=session_id):
                hook_input = {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": session_id}

                self.assertEqual(self._run_hook(None, hook_input), "")

    def test_terminal_title_is_found_behind_a_long_tail_and_across_a_piece_edge(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        tails = {"one and a half megabytes": 1_500_000, "cut by the first piece": TITLE_PIECE_BYTES - 40}

        for name, tail_size in tails.items():
            with self.subTest(tail=name):
                self._write_transcript(make_prompt_record("안녕"), make_title_record(MANAGEMENT_ROLE))
                self._append_filler(tail_size)

                self.assertIn(LISTED_TEXT, self._read_terminal_turn_context())

    def test_terminal_master_is_told_after_a_compaction_and_of_handed_rows(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(make_prompt_record("안녕"), make_title_record(MANAGEMENT_ROLE))
        self._write_overdue_notes_index()
        compact_input = {EVENT_KEY: SESSION_START, "source": "compact", "session_id": TERMINAL_MAIN_SESSION}
        compact_output = self._run_hook(None, compact_input)

        self.assertIn(COMPACTED_TEXT, json.loads(compact_output)["hookSpecificOutput"]["additionalContext"])
        self.assertIn(HANDED_TEXT, self._read_handed_turn_context(None, TERMINAL_MAIN_SESSION))

    def test_terminal_title_past_the_read_limit_is_not_read(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(make_prompt_record("안녕"), make_title_record(MANAGEMENT_ROLE))
        self._append_filler(TITLE_TAIL_LIMIT_BYTES)

        self.assertEqual(self._run_terminal_turn(), "")

    def test_terminal_title_is_not_read_without_a_role_list(self) -> None:
        self._write_transcript(make_prompt_record("안녕"), make_title_record(MANAGEMENT_ROLE))

        self.assertEqual(self._run_terminal_turn(), "")

    def test_terminal_set_apart_role_is_a_role_session(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION)),
            make_title_record(DESIGN_ROLE),
        )

        self.assertTrue(self._read_terminal_turn_context().startswith(ROLE_NOTICE_TAG))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        self.assertTrue(self._read_terminal_turn_context().startswith(ROLE_NOTICE_TAG))

    def test_terminal_set_apart_role_under_another_session_gets_nothing(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record(make_starter_brief(TERMINAL_OTHER_SESSION)),
            make_title_record(DESIGN_ROLE),
        )

        self.assertEqual(self._run_terminal_turn(), "")

    def test_app_session_whose_record_is_missing_is_not_judged_from_briefs(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(
            make_prompt_record(make_top_level_brief(TERMINAL_OTHER_SESSION)),
            make_title_record(MANAGEMENT_ROLE),
        )
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        output = self._run_hook(MAIN_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})

        self.assertEqual(output, "")

    def test_terminal_session_with_an_unusable_transcript_path_gets_nothing(self) -> None:
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        for transcript_path in (None, 7, str(self._root / "missing.jsonl")):
            with self.subTest(transcript_path=transcript_path):
                hook_input = {
                    EVENT_KEY: USER_PROMPT_SUBMIT,
                    "session_id": TERMINAL_MAIN_SESSION,
                    "transcript_path": transcript_path,
                }

                self.assertEqual(self._run_hook(None, hook_input), "")

    def test_listed_session_whose_parent_record_is_missing_gets_nothing(self) -> None:
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DEVELOPMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        self.assertEqual(self._run_hook(CHILD_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_role_title_outside_the_role_list_does_not_count(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DESIGN_ROLE)
        self._write_rules(AGENTS_FILE, MISPLACED_ROLE_LIST)

        self.assertEqual(self._run_hook(CHILD_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_subagent_of_a_role_session_gets_nothing(self) -> None:
        self._write_master_with_development_role()
        hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Edit", TOOL_INPUT_KEY: {}, "agent_id": "agent-1"}

        self.assertEqual(self._run_hook(CHILD_SESSION, hook_input), "")

    def test_other_role_in_the_same_list_is_still_main(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        self.assertIn(NOTICE_TAG, self._read_turn_context())

    def test_not_main_mark_outside_the_role_list_does_not_count(self) -> None:
        self._write_record(MAIN_SESSION, title=DESIGN_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)
        self._write_rules(AGENTS_FILE, MISPLACED_ROLE_LIST)

        self.assertIn(NOTICE_TAG, self._read_turn_context())

    def test_role_list_is_read_from_the_project_root_in_any_rules_file(self) -> None:
        folder = self._project / "src" / "pages"

        self._write_record(MAIN_SESSION, title=DESIGN_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)
        self._write_rules(CLAUDE_FILE, f"# Project\n\n#### Role sessions\n- `{DESIGN_ROLE}` (Not Main): design.\n")
        folder.mkdir(parents=True)
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, cwd=str(folder))

        self.assertTrue(context.startswith(ROLE_NOTICE_TAG))

    def test_session_without_a_title_is_still_main(self) -> None:
        self._write_main_with_child()
        self._write_rules(AGENTS_FILE, ROLE_LIST)

        self.assertIn(NOTICE_TAG, self._read_turn_context())

    def test_session_outside_the_app_gets_nothing(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertEqual(self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_session_without_its_own_record_gets_nothing(self) -> None:
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)

        self.assertEqual(self._run_hook(MAIN_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT}), "")

    def test_skill_never_loaded_is_named(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_skill_load_in_a_subagent_does_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(SKILL_TEXT), sidechain=True))
        self._write_skill()

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_installed_skill_that_differs_from_the_loaded_text_is_named_whatever_its_time(self) -> None:
        """The laptop clock stepped back (2026-12-06), so an install can carry a time before the load it follows."""
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(OLD_SKILL_TEXT)))
        self._write_skill(modified_at=SKILL_LOADED_EPOCH - 3_600)

        self.assertIn(SKILL_CHANGED_TEXT, self._read_turn_context())

    def test_loaded_text_equal_to_the_install_adds_no_skill_sentence_whatever_its_time(self) -> None:
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(SKILL_TEXT)))
        self._write_skill(modified_at=SKILL_LOADED_EPOCH + 3_600)
        context = self._read_turn_context()

        self.assertNotIn(SKILL_NOTICE_TEXT, context)
        self.assertNotIn(NOT_LOADED_TEXT, context)

    def test_skill_load_on_a_branch_a_rewind_left_does_not_count(self) -> None:
        """A rewind writes the new prompt beside the prompt it takes back, under the same record, and the load after the
        old prompt leaves the context."""
        first = link_records([make_prompt_record("첫 질문"), make_usage_record(FIRST_REQUEST_TOKENS)], prefix="first")
        old = link_records(
            [
                make_prompt_record("되돌릴 질문"),
                *make_skill_load_records(self._make_skill_body(SKILL_TEXT)),
                make_usage_record(FIRST_REQUEST_TOKENS),
            ],
            parent=first[-1]["uuid"],
            prefix="old",
        )
        new = link_records(
            [make_prompt_record("다시 묻습니다"), make_usage_record(FIRST_REQUEST_TOKENS)],
            parent=first[-1]["uuid"],
            prefix="new",
        )

        self._write_main_with_child()
        self._write_transcript(*first, *old, *new)
        self._write_skill()

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_skill_body_beside_the_chain_counts_and_a_later_side_record_keeps_the_chain(self) -> None:
        """A skill body can hang under a hook record beside the chain (2026-12-30: 94 of 1,007 on this Mac, with the
        copies a compaction restored), and records such as hook results are written after the last message under older
        ones."""
        calling, ending, loading = make_skill_load_records(self._make_skill_body(SKILL_TEXT))
        chain = link_records([make_prompt_record("질문"), calling, ending, make_usage_record(FIRST_REQUEST_TOKENS)])
        hook = {"parentUuid": chain[2]["uuid"], "type": "attachment", "attachment": {"type": "hook_success"}}
        side = link_records([loading], parent="side-hook", prefix="side")
        late = {"parentUuid": chain[0]["uuid"], "type": "attachment", "attachment": {"type": "hook_success"}}

        self._write_main_with_child()
        self._write_transcript(*chain[:3], {**hook, "uuid": "side-hook"}, *side, chain[3], {**late, "uuid": "late"})
        self._write_skill()
        context = self._read_turn_context()

        self.assertNotIn(SKILL_NOTICE_TEXT, context)
        self.assertNotIn(NOT_LOADED_TEXT, context)

    def test_record_added_beside_the_chain_last_keeps_the_conversation(self) -> None:
        """A record Claude Code adds, or a step a script ran inside a tool call, can be written last under an earlier
        message; the conversation after that message stays on the chain."""
        added = {"type": "user", "isMeta": True, "message": {"role": "user", "content": "알림"}}
        inner = {"type": "assistant", "isVirtual": True, "message": {"role": "assistant", "content": []}}

        self._write_main_with_child()
        self._write_skill()
        for side in (added, inner):
            with self.subTest(side=side["type"]):
                chain = link_records(
                    [
                        make_prompt_record("첫 질문"),
                        make_usage_record(FIRST_REQUEST_TOKENS),
                        make_prompt_record("다음 질문"),
                        *make_skill_load_records(self._make_skill_body(SKILL_TEXT)),
                        make_usage_record(FIRST_REQUEST_TOKENS),
                    ],
                )
                last = {"parentUuid": chain[1]["uuid"], **side, "uuid": "side"}

                self._write_transcript(*chain, last)
                self.assertNotIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_skill_load_after_a_first_prompt_a_rewind_took_back_does_not_count(self) -> None:
        """A rewind of the first prompt writes the new one with no parent, as the old one has none."""
        old = link_records(
            [make_prompt_record("되돌릴 질문"), *make_skill_load_records(self._make_skill_body(SKILL_TEXT))],
            prefix="old",
        )
        new = link_records([make_prompt_record("다시 묻습니다"), make_usage_record(FIRST_REQUEST_TOKENS)], prefix="new")

        self._write_main_with_child()
        self._write_transcript(*old, *new)
        self._write_skill()

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_load_under_a_parent_value_that_is_not_an_id_counts(self) -> None:
        """A record whose parent cannot be read is not taken for a first prompt a rewind left behind."""
        chain = link_records([make_prompt_record("질문"), make_usage_record(FIRST_REQUEST_TOKENS)])
        odd = link_records(
            [make_prompt_record("읽을 수 없는 부모"), *make_skill_load_records(self._make_skill_body(SKILL_TEXT))],
            prefix="odd",
        )

        self._write_main_with_child()
        self._write_transcript({**odd[0], "parentUuid": 123}, *odd[1:], *chain)
        self._write_skill()

        self.assertNotIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_reload_on_the_branch_after_a_rewind_counts(self) -> None:
        first = link_records([make_prompt_record("첫 질문"), make_usage_record(FIRST_REQUEST_TOKENS)], prefix="first")
        old = link_records(
            [
                make_prompt_record("되돌릴 질문"),
                *make_skill_load_records(self._make_skill_body(OLD_SKILL_TEXT), "toolu_old"),
            ],
            parent=first[-1]["uuid"],
            prefix="old",
        )
        new = link_records(
            [make_prompt_record("다시 묻습니다"), *make_skill_load_records(self._make_skill_body(SKILL_TEXT))],
            parent=first[-1]["uuid"],
            prefix="new",
        )

        self._write_main_with_child()
        self._write_transcript(*first, *old, *new)
        self._write_skill()
        context = self._read_turn_context()

        self.assertNotIn(SKILL_NOTICE_TEXT, context)
        self.assertNotIn(NOT_LOADED_TEXT, context)

    def test_skill_loaded_from_a_script_counts(self) -> None:
        records = make_skill_load_records(self._make_skill_body(SKILL_TEXT), SCRIPT_CALL_ID, is_script=True)

        self._write_main_with_child()
        self._write_transcript(*records)
        self._write_skill()
        context = self._read_turn_context()

        self.assertNotIn(SKILL_NOTICE_TEXT, context)
        self.assertNotIn(NOT_LOADED_TEXT, context)

    def test_body_of_a_failed_call_does_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(SKILL_TEXT), is_error=True))
        self._write_skill()

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_script_load_whose_body_names_another_folder_leaves_no_text_to_read(self) -> None:
        other = f"Base directory for this skill: {self._root / 'plugin' / LEAD_SKILL}\n\n{SKILL_TEXT}"

        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(other, SCRIPT_CALL_ID, is_script=True))
        self._write_skill()

        self.assertIn(UNKNOWN_TEXT, self._read_turn_context())

    def test_quoted_body_does_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_prompt_record(self._make_skill_body(SKILL_TEXT)))
        self._write_skill()

        self.assertIn(NOT_LOADED_TEXT, self._read_turn_context())

    def test_arguments_block_after_a_call_without_arguments_counts_as_a_change(self) -> None:
        body = f"{self._make_skill_body(SKILL_TEXT)}\n\nARGUMENTS: start a session"

        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(body))
        self._write_skill()

        self.assertIn(SKILL_CHANGED_TEXT, self._read_turn_context())

    def test_compaction_on_the_first_line_counts_as_one(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_compaction_record())
        self._write_skill()

        self.assertIn(SKILL_COMPACTED_TEXT, self._read_turn_context())

    def test_body_before_the_last_compaction_does_not_count(self) -> None:
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(SKILL_TEXT)), make_compaction_record())
        self._write_skill()

        self.assertIn(SKILL_COMPACTED_TEXT, self._read_turn_context())

    def test_whole_skill_restored_after_compaction_counts_for_a_shortened_reload(self) -> None:
        self._write_main_with_child()
        body = self._make_skill_body(SKILL_TEXT)
        reload = make_skill_load_records(OMITTED_BODY, tool_id="toolu_reload")

        self._write_transcript(
            *make_skill_load_records(body),
            make_compaction_record(),
            make_restored_skill_record(body),
            *reload,
        )
        self._write_skill()

        self.assertNotIn(SKILL_NOTICE_TEXT, self._read_turn_context())

    def test_skill_restored_cut_short_is_named(self) -> None:
        self._write_main_with_child()
        body = self._make_skill_body(SKILL_TEXT)

        self._write_transcript(
            *make_skill_load_records(body),
            make_compaction_record(),
            make_restored_skill_record(body + CUT_SUFFIX),
        )
        self._write_skill()

        self.assertIn(SKILL_COMPACTED_TEXT, self._read_turn_context())

    def test_whole_reload_after_a_restore_cut_short_clears_the_skill_sentence(self) -> None:
        """Claude Code 2.1.337 loads the whole text again when the restored copy was cut short."""
        self._write_main_with_child()
        body = self._make_skill_body(SKILL_TEXT)

        self._write_transcript(
            *make_skill_load_records(body),
            make_compaction_record(),
            make_restored_skill_record(body + CUT_SUFFIX),
            *make_skill_load_records(body, tool_id="toolu_reload"),
        )
        self._write_skill()
        context = self._read_turn_context()

        for text in (SKILL_NOTICE_TEXT, SKILL_COMPACTED_TEXT, UNKNOWN_TEXT):
            self.assertNotIn(text, context)

    def test_skill_loaded_with_arguments_matches_the_install(self) -> None:
        """Claude Code 2.1.337 adds the arguments after a blank line to a skill that has no place for them."""
        self._write_main_with_child()
        body = f"{self._make_skill_body(SKILL_TEXT)}\n\nARGUMENTS: start a session"

        self._write_transcript(*make_skill_load_records(body, arguments="start a session"))
        self._write_skill()
        context = self._read_turn_context()

        self.assertNotIn(SKILL_NOTICE_TEXT, context)
        self.assertNotIn(UNKNOWN_TEXT, context)

    def test_text_after_the_install_that_is_not_the_arguments_line_differs(self) -> None:
        self._write_main_with_child()
        body = f"{self._make_skill_body(SKILL_TEXT)}\nCoordinate them in a new way.\n"

        self._write_transcript(*make_skill_load_records(body))
        self._write_skill()

        self.assertIn(SKILL_CHANGED_TEXT, self._read_turn_context())

    def test_skill_tool_load_that_leaves_no_readable_text_is_named(self) -> None:
        """A changed record form must not read as a changed skill, which a reload would never clear."""
        body = f"Skill directory: {self._claude_home / SKILL_PATH.parent}\n\n{SKILL_TEXT}"
        cases = {
            "no body": make_skill_load_records(self._make_skill_body(SKILL_TEXT))[:2],
            "another first line": make_skill_load_records(body),
        }

        self._write_main_with_child()
        self._write_skill()

        for name, records in cases.items():
            with self.subTest(name):
                self._write_transcript(*records)
                context = self._read_turn_context()

                self.assertIn(UNKNOWN_TEXT, context)
                self.assertNotIn(SKILL_CHANGED_TEXT, context)

    def test_unreadable_install_is_named(self) -> None:
        self._write_main_with_child()
        self._write_transcript(*make_skill_load_records(self._make_skill_body(SKILL_TEXT)))

        self.assertIn(UNREADABLE_TEXT, self._read_turn_context())

    def test_lead_skill_holds_no_placeholder_the_loader_fills(self) -> None:
        """Claude Code 2.1.337 fills these, which would make every load differ from the installed file."""
        text = (REPOSITORY_ROOT / "skills" / LEAD_SKILL / "SKILL.md").read_text(encoding=ENCODING)

        self.assertEqual(re.findall(r"\$(?:\{|ARGUMENTS|\d)", text), [])

    def test_unreadable_transcript_gives_only_the_role(self) -> None:
        self._write_main_with_child()
        context = self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT, transcript_path=str(self._root / "missing"))

        self.assertIn("started 1 other session", context)
        self.assertNotIn(SIZE_TEXT, context)
        self.assertNotIn(NOT_LOADED_TEXT, context)

    def test_damaged_lines_are_skipped(self) -> None:
        self._write_main_with_child()
        (self._records / "local_broken.json").write_text("{not json", encoding=ENCODING)
        self._write_transcript(
            make_usage_record(FIRST_REQUEST_TOKENS), make_usage_record(FIRST_REQUEST_TOKENS + 40_000)
        )
        with self._transcript.open("a", encoding=ENCODING) as stream:
            stream.write('{"type":"assistant", broken\n')

        self.assertIn("about 130k,", self._read_turn_context())

    def test_file_changes_and_long_commands_in_a_main_session_get_the_tool_notice(self) -> None:
        self._write_main_with_child()
        for tool_name in WRITING_TOOLS:
            with self.subTest(tool=tool_name):
                context = self._read_context(MAIN_SESSION, PRE_TOOL_USE, tool_name=tool_name, tool_input={})

                self.assertIn(TOOL_NOTICE_TEXT, context)

    def test_background_command_gets_the_tool_notice(self) -> None:
        self._write_main_with_child()
        tool_input = {"command": "sleep 600", "run_in_background": True}
        context = self._read_context(MAIN_SESSION, PRE_TOOL_USE, tool_name="Bash", tool_input=tool_input)

        self.assertIn(TOOL_NOTICE_TEXT, context)

    def test_foreground_commands_and_odd_inputs_get_nothing(self) -> None:
        self._write_main_with_child()
        tool_inputs: list[Any] = [
            {"command": "git status"},
            {"command": "git status", "run_in_background": False},
        ]

        for tool_input in tool_inputs:
            with self.subTest(tool_input=tool_input):
                hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Bash", TOOL_INPUT_KEY: tool_input}

                self.assertEqual(self._run_hook(MAIN_SESSION, hook_input), "")

    def test_subagent_of_a_main_session_gets_nothing(self) -> None:
        self._write_main_with_child()
        hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Edit", TOOL_INPUT_KEY: {}, "agent_id": "agent-1"}

        self.assertEqual(self._run_hook(MAIN_SESSION, hook_input), "")

    def test_edit_in_a_session_under_the_main_gets_nothing(self) -> None:
        self._write_main_with_child()
        hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Write", TOOL_INPUT_KEY: {}}

        self.assertEqual(self._run_hook(CHILD_SESSION, hook_input), "")

    def test_switch_off_adds_nothing(self) -> None:
        self._write_main_with_child()
        hook_inputs: list[dict[str, Any]] = [
            {EVENT_KEY: USER_PROMPT_SUBMIT},
            {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: "Edit", TOOL_INPUT_KEY: {}},
        ]

        for hook_input in hook_inputs:
            with self.subTest(event=hook_input[EVENT_KEY]):
                output = self._run_hook(MAIN_SESSION, hook_input, extra_environment={SWITCH_VARIABLE: "off"})

                self.assertEqual(output, "")

    def test_empty_input_shows_a_hook_error_and_lets_the_call_through(self) -> None:
        result = self._run_process(MAIN_SESSION, "")

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("main-session-hook:", result.stderr)

    def test_main_session_is_told_of_decision_rows_handed_on_more_than_a_day_ago(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        self._write_overdue_notes_index()
        context = self._read_handed_turn_context(MAIN_SESSION, MAIN_SESSION)

        self.assertTrue(context.startswith(NOTICE_TAG))
        self.assertIn(HANDED_TEXT, context)

    def test_terminal_main_session_is_told_of_handed_rows(self) -> None:
        self._write_transcript(make_prompt_record("설정을 정리합니다."))
        self._write_briefed_transcript("child", make_starter_brief(TERMINAL_MAIN_SESSION))
        self._write_overdue_notes_index()

        self.assertIn(HANDED_TEXT, self._read_handed_turn_context(None, TERMINAL_MAIN_SESSION))

    def test_role_session_is_not_told_of_handed_rows(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DEVELOPMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        self._write_overdue_notes_index()
        context = self._read_handed_turn_context(CHILD_SESSION, CHILD_SESSION)

        self.assertTrue(context.startswith(ROLE_NOTICE_TAG))
        self.assertNotIn(HANDED_TEXT, context)

    def test_listed_master_that_started_none_is_told_of_handed_rows(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        self._write_overdue_notes_index()

        self.assertIn(HANDED_TEXT, self._read_handed_turn_context(MAIN_SESSION, MAIN_SESSION))

    def test_unlisted_top_level_session_that_started_none_gets_no_handed_rows(self) -> None:
        self._write_record(MAIN_SESSION)
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        self._write_overdue_notes_index()
        output = self._run_hook(MAIN_SESSION, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": MAIN_SESSION})

        self.assertNotIn(HANDED_TEXT, output)

    def test_handed_check_failure_keeps_the_role_and_size_sentences(self) -> None:
        self._write_main_with_child()
        self._write_transcript(make_usage_record(FIRST_REQUEST_TOKENS))
        self._write_overdue_notes_index()
        (self._claude_home / "handed-decisions-notice").write_text("not a folder", encoding=ENCODING)
        context = self._read_handed_turn_context(MAIN_SESSION, MAIN_SESSION)

        self.assertIn(STARTED_ONE_TEXT, context)
        self.assertIn(SIZE_TEXT, context)
        self.assertIn(HANDED_FAILURE_TEXT, context)

    def _run_terminal_turn(self) -> str:
        return self._run_hook(None, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": TERMINAL_MAIN_SESSION})

    def _read_terminal_turn_context(self) -> str:
        return str(json.loads(self._run_terminal_turn())["hookSpecificOutput"]["additionalContext"])

    def _read_handed_turn_context(self, host_session: str | None, session_id: str) -> str:
        output = self._run_hook(host_session, {EVENT_KEY: USER_PROMPT_SUBMIT, "session_id": session_id})

        return str(json.loads(output)["hookSpecificOutput"]["additionalContext"])

    def _write_overdue_notes_index(self) -> None:
        handed_on = datetime.date.today() - datetime.timedelta(days=2)
        index = self._home / "Documents" / "session-notes" / self._project.name / "INDEX.md"
        header = "| 정한 날 | 사용자 말과 날짜 | 맡은 세션 | 상태 | 하는 곳 |\n| --- | --- | --- | --- | --- |"
        row = f'| 11-29 | "네" | 깃 가지 정리 | 맡김 {handed_on:%m-%d} | 보고서 |'

        index.parent.mkdir(parents=True)
        index.write_text(f"## 결정\n\n{header}\n{row}\n", encoding=ENCODING)

    def _write_main_with_child(self) -> None:
        self._write_record(MAIN_SESSION)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION)

    def _write_master_with_development_role(self) -> None:
        self._write_record(MAIN_SESSION, title=MANAGEMENT_ROLE)
        self._write_record(CHILD_SESSION, spawned_from=MAIN_SESSION, title=DEVELOPMENT_ROLE)
        self._write_rules(AGENTS_FILE, ROLE_LIST)

    def _write_record(
        self,
        session_id: str,
        spawned_from: str | None = None,
        detached: bool = False,
        archived: bool = False,
        title: str | None = None,
    ) -> None:
        record: dict[str, Any] = {"sessionId": session_id, "isArchived": archived}

        if spawned_from is not None:
            record["spawnedFrom"] = {"sessionId": spawned_from, "sideSession": True}
        if detached:
            record["lineageDetached"] = True
        if title is not None:
            record["title"] = title
        (self._records / f"{session_id}.json").write_text(json.dumps(record), encoding=ENCODING)

    def _write_briefed_transcript(self, name: str, brief: str) -> Path:
        path = self._claude_home / "projects" / "project" / f"{name}.jsonl"

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(make_prompt_record(brief)) + "\n", encoding=ENCODING)
        return path

    def _write_rules(self, name: str, text: str) -> None:
        (self._project / name).write_text(text, encoding=ENCODING)

    def _write_settings(self, folder: Path, settings: dict[str, Any], name: str = "settings.json") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(settings), encoding=ENCODING)

    def _write_transcript(self, *records: dict[str, Any]) -> None:
        lines = [json.dumps(record, separators=(",", ":")) for record in records]

        self._transcript.write_text("\n".join(lines) + "\n", encoding=ENCODING)

    def _append_filler(self, size: int) -> None:
        line_count, rest = divmod(size, FILLER_LINE_BYTES)

        with self._transcript.open("a", encoding=ENCODING) as transcript:
            transcript.write(("x" * (FILLER_LINE_BYTES - 1) + "\n") * line_count + "y" * (rest - 1) + "\n")

    def _write_skill(self, modified_at: float | None = None) -> None:
        skill = self._claude_home / SKILL_PATH

        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL_FRONT_MATTER + SKILL_TEXT, encoding=ENCODING)
        if modified_at is not None:
            os.utime(skill, (time.time(), modified_at))

    def _make_skill_body(self, text: str) -> str:
        return f"Base directory for this skill: {self._claude_home / SKILL_PATH.parent}\n\n{text}"

    def _read_turn_context(self) -> str:
        return self._read_context(MAIN_SESSION, USER_PROMPT_SUBMIT)

    def _read_context(
        self,
        session_id: str | None,
        event: str,
        extra_environment: dict[str, str] | None = None,
        **fields: Any,
    ) -> str:
        output = self._run_hook(session_id, {EVENT_KEY: event, **fields}, extra_environment)
        hook_output = json.loads(output)["hookSpecificOutput"]

        self.assertEqual(hook_output["hookEventName"], event)
        return str(hook_output["additionalContext"])

    def _run_hook(
        self,
        session_id: str | None,
        hook_input: dict[str, Any],
        extra_environment: dict[str, str] | None = None,
    ) -> str:
        full_input = {"transcript_path": str(self._transcript), "cwd": str(self._project), **hook_input}
        result = self._run_process(session_id, json.dumps(full_input), extra_environment)

        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def _run_process(
        self,
        session_id: str | None,
        stdin_text: str,
        extra_environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        removed = (HOST_SESSION_VARIABLE, SWITCH_VARIABLE, *COMPACTION_VARIABLES)
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in removed and not key.startswith(GIT_VARIABLE_PREFIX)
        }

        environment.update({"HOME": str(self._home), "CLAUDE_CONFIG_DIR": str(self._claude_home)})
        if session_id is not None:
            environment[HOST_SESSION_VARIABLE] = session_id
        environment.update(extra_environment or {})
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )


if __name__ == "__main__":
    unittest.main()
