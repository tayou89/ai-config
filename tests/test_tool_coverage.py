#!/usr/bin/env python3
"""Tests for tool-coverage.json, the table of what each hook check does in each AI tool.

The table must name every hook settings.json runs, describe how each script reads
its input with names that exist in its code, and back every "applied" row with
evidence of a kind its environment accepts: a repository test that exists, or a
live result file that names the same environment, check, path, version, system,
and date. A "missing" row must say why, and the check must name for that tool the
restrictions that limit the risk meanwhile, each confirmed by a test or a dated
observation, or say that none does.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, Optional
from unittest import mock

from codex_live_checks import FINGERPRINT_KEY, LIVE_EVIDENCE, make_fingerprint

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
COVERAGE_PATH = REPOSITORY_ROOT / "tool-coverage.json"
SETTINGS_PATH = REPOSITORY_ROOT / "settings.json"
SCRIPT_COMMAND = re.compile(r'/scripts/([a-z_-]+\.py)"')
ACTIONS = frozenset({"block", "ask", "mask", "record", "answer-check", "notice"})
PASSED = "passed"
RUN_HOOK_CALL = "run_hook("
OBSERVED_CHECK = "observed"
OWN_MAIN_ENTRY = "own main"
TEST_ID_SEPARATOR = "::"
TEST_PREFIX = "test"
ANY_TOOL = "*"
CODEX = "codex"
CLAUDE = "claude"
CODEX_MACOS = "codex-macos"
CODEX_LINUX = "codex-linux"
CODEX_VERSION = "0.163.0"
CLAUDE_CODE_LINE = "Claude Code (installed "
CODEX_LINE = "Codex CLI (installed "
ANTIGRAVITY_LINE = "Antigravity CLI (installed "
INSTALLED_TOOL_COUNT = 3
PRE_TOOL_USE = "PreToolUse"
DEFAULT_ON_FAILURE = "default"
FAILURE_POLICY_PATTERN = re.compile(r"FailurePolicy\.(\w+)\(")
BLOCKING_POLICIES = frozenset({"blocking", "blocking_by_error_kind"})
OWN_ERROR_REFUSES = "refuses"
OWN_ERROR_EXITS = "exits 1"
OWN_ERROR_PRINTS = "prints it and exits 0"
OWN_ERROR_SEE_NOTE = "see note"
# Transcript record keys a script reads that share a name with a hook input field, so they do not count as input.
TRANSCRIPT_KEYS = "transcript_keys"
STALE_RESULT_MESSAGE = (
    "{result} was made with other Codex lines or other check code than these, so it no longer shows they work there:"
    " run `python3 tests/codex_live_checks.py --record` on a computer with that Codex version and commit the result"
    " with tool-coverage.json"
)
ON_FAILURE_PATTERN = re.compile(r"^own error: (.+); failed run: (\w+)$")
HOOK_INPUT_FIELDS = frozenset(
    {
        "session_id",
        "transcript_path",
        "cwd",
        "hook_event_name",
        "permission_mode",
        "tool_name",
        "tool_input",
        "tool_response",
        "tool_use_id",
        "agent_id",
        "agent_type",
        "stop_hook_active",
        "last_assistant_message",
        "expansion_type",
        "command_name",
    }
)

Runner = Callable[[Sequence[str], Optional[float]], "subprocess.CompletedProcess[str]"]


def load_install() -> ModuleType:
    specification = importlib.util.spec_from_file_location("install", SCRIPTS_DIRECTORY / "install.py")

    if specification is not None and specification.loader is not None:
        module = importlib.util.module_from_spec(specification)

        sys.modules[specification.name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise AssertionError("cannot load scripts/install.py")


install = load_install()


def load_coverage() -> dict[str, Any]:
    coverage: dict[str, Any] = json.loads(COVERAGE_PATH.read_text(encoding="utf-8"))

    return coverage


def list_settings_handlers() -> list[tuple[str, dict[str, Any]]]:
    settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))

    return [
        (event, handler)
        for event, entries in settings["hooks"].items()
        for entry in entries
        for handler in entry["hooks"]
    ]


def list_settings_commands() -> list[tuple[str, str]]:
    return [(event, handler["command"]) for event, handler in list_settings_handlers()]


def map_settings_on_failure() -> dict[tuple[str, str], set[str]]:
    found: dict[tuple[str, str], set[str]] = {}

    for event, handler in list_settings_handlers():
        match = SCRIPT_COMMAND.search(handler["command"])

        if match:
            found.setdefault((match.group(1), event), set()).add(handler.get("onFailure", DEFAULT_ON_FAILURE))
    return found


def list_local_modules(path: Path, seen: set[Path] | None = None) -> set[Path]:
    found = set() if seen is None else seen

    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        else:
            names = []
        for name in names:
            module = SCRIPTS_DIRECTORY / f"{name.split('.')[0]}.py"

            if module.is_file() and module not in found:
                found.add(module)
                list_local_modules(module, found)
    return found


def list_string_literals(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))

    return {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}


def list_reachable_literals(script: str) -> set[str]:
    path = SCRIPTS_DIRECTORY / script

    return set().union(*(list_string_literals(module) for module in (path, *list_local_modules(path))))


def map_script_events() -> dict[str, set[str]]:
    events: dict[str, set[str]] = {}

    for event, command in list_settings_commands():
        match = SCRIPT_COMMAND.search(command)

        if match:
            events.setdefault(match.group(1), set()).add(event)
    return events


def answer_version(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(arguments), 0, stdout=f"codex-cli {CODEX_VERSION}\n", stderr="")


def fail_version(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    raise subprocess.TimeoutExpired(list(arguments), 5)


def find_every_tool(name: str) -> str:
    return f"/usr/local/bin/{name}"


def make_installer(system_name: str, run: Runner = answer_version) -> Any:
    home = Path(tempfile.gettempdir())
    platform = install.Platform(
        system_name=system_name,
        home=home,
        claude_home=home / ".claude",
        codex_home=home / ".codex",
        application_paths=(),
        hook_commands=("python3",),
        links_ego_skill=False,
        git_ignore_default=home / ".config" / "git" / "ignore",
    )
    options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)

    return install.Installer(platform, options, run, find_every_tool)


def list_test_names(path: Path) -> set[str]:
    """Each test class of a file that holds test methods, and each of those methods as `Class.method`, so an id
    naming a helper or an empty class is not a test."""
    names: set[str] = set()

    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ClassDef):
            methods = [
                item.name
                for item in node.body
                if isinstance(item, ast.FunctionDef) and item.name.startswith(TEST_PREFIX)
            ]
            names.update({node.name} if methods else set())
            names.update(f"{node.name}.{method}" for method in methods)
    return names


def list_tool_environments(coverage: dict[str, Any], tool: str) -> set[str]:
    return {name for name, entry in coverage["environments"].items() if entry["tool"] == tool}


def expect_own_error(script: str, entry: dict[str, Any], event: str) -> str:
    """Read from the script's own code, not from the table it is compared with."""
    policies = set(FAILURE_POLICY_PATTERN.findall((SCRIPTS_DIRECTORY / script).read_text(encoding="utf-8")))

    if entry["entry"].startswith(OWN_MAIN_ENTRY):
        return OWN_ERROR_PRINTS
    elif len(policies) != 1:
        return OWN_ERROR_SEE_NOTE
    elif policies <= BLOCKING_POLICIES and event == PRE_TOOL_USE:
        return OWN_ERROR_REFUSES
    else:
        return OWN_ERROR_EXITS


def list_rows() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [(feature, row) for feature in load_coverage()["features"] for row in feature["rows"]]


class ScriptsTest(unittest.TestCase):
    def test_every_hook_script_is_listed_with_the_events_settings_json_runs_it_on(self) -> None:
        scripts = load_coverage()["scripts"]

        self.assertEqual(
            {name: set(entry["events"]) for name, entry in scripts.items()},
            map_script_events(),
        )

    def test_every_other_hook_command_is_a_listed_inline_entry(self) -> None:
        inline = load_coverage()["inline_entries"]

        for event, command in list_settings_commands():
            if not SCRIPT_COMMAND.search(command):
                with self.subTest(command=command):
                    self.assertTrue(any(entry["match"] in command and entry["event"] == event for entry in inline))

    def test_each_script_reads_its_input_the_way_the_table_says(self) -> None:
        for name, entry in load_coverage()["scripts"].items():
            text = (SCRIPTS_DIRECTORY / name).read_text(encoding="utf-8")

            with self.subTest(script=name):
                self.assertEqual(RUN_HOOK_CALL in text, not entry["entry"].startswith(OWN_MAIN_ENTRY))

    def test_inputs_and_variables_the_table_lists_are_names_the_code_uses(self) -> None:
        for name, entry in load_coverage()["scripts"].items():
            literals = list_reachable_literals(name)

            for listed in [*entry["inputs"], *entry["environment"], *entry.get(TRANSCRIPT_KEYS, [])]:
                with self.subTest(script=name, name=listed):
                    self.assertTrue(set(listed.split(".")) <= literals)

    def test_hook_input_fields_a_script_names_itself_are_listed(self) -> None:
        for name, entry in load_coverage()["scripts"].items():
            own = list_string_literals(SCRIPTS_DIRECTORY / name) & HOOK_INPUT_FIELDS
            listed = {item.split(".")[0] for item in [*entry["inputs"], *entry.get(TRANSCRIPT_KEYS, [])]}

            with self.subTest(script=name):
                self.assertEqual(own - listed, set())

    def test_on_failure_matches_the_script_policy_and_settings_json(self) -> None:
        settings = map_settings_on_failure()

        for name, entry in load_coverage()["scripts"].items():
            self.assertEqual(set(entry["on_failure"]), set(entry["events"]), name)
            for event, text in entry["on_failure"].items():
                with self.subTest(script=name, event=event):
                    match = ON_FAILURE_PATTERN.match(text)

                    self.assertIsNotNone(match, text)
                    own, failed_run = match.groups() if match else ("", "")
                    self.assertEqual(own, expect_own_error(name, entry, event))
                    self.assertEqual({failed_run}, settings[(name, event)])
                    self.assertTrue(own != OWN_ERROR_SEE_NOTE or entry.get("on_failure_note"))

    def test_each_script_has_a_feature_and_each_feature_a_listed_script(self) -> None:
        coverage = load_coverage()
        entries = {feature["entry"] for feature in coverage["features"]}

        self.assertEqual(entries, set(coverage["scripts"]))


class FeaturesTest(unittest.TestCase):
    def test_feature_ids_are_unique_and_actions_known(self) -> None:
        features = load_coverage()["features"]
        ids = [feature["id"] for feature in features]

        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(feature["action"] in ACTIONS for feature in features))

    def test_each_feature_has_rows_for_each_tested_environment_and_none_for_others(self) -> None:
        environments = load_coverage()["environments"]
        tested = {name for name, environment in environments.items() if environment["tested"]}

        for feature in load_coverage()["features"]:
            with self.subTest(feature=feature["id"]):
                named = {row["environment"] for row in feature["rows"]}

                self.assertEqual(named, tested)

    def test_each_path_appears_once_and_any_path_stands_alone(self) -> None:
        for feature in load_coverage()["features"]:
            for environment in {row["environment"] for row in feature["rows"]}:
                paths = [row["path"] for row in feature["rows"] if row["environment"] == environment]

                with self.subTest(feature=feature["id"], environment=environment):
                    self.assertEqual(len(paths), len(set(paths)))
                    self.assertTrue(install.ANY_PATH not in paths or paths == [install.ANY_PATH])

    def test_environments_say_what_their_evidence_covers(self) -> None:
        for name, environment in load_coverage()["environments"].items():
            with self.subTest(environment=name):
                self.assertTrue(environment["tested_as"])
                self.assertTrue(set(environment["evidence_kinds"]) <= {install.SUITE_EVIDENCE, LIVE_EVIDENCE})
                self.assertTrue(not environment["tested"] or environment["evidence_scope"])

    def test_live_results_were_made_with_the_current_lines_and_checks(self) -> None:
        coverage = load_coverage()
        results = {
            (row["evidence"]["result"], row["environment"])
            for feature in coverage["features"]
            for row in feature["rows"]
            if row["status"] == install.APPLIED_STATUS and row["evidence"]["kind"] == LIVE_EVIDENCE
        }

        for path, environment in sorted(results):
            recorded = json.loads((REPOSITORY_ROOT / path).read_text(encoding="utf-8"))[FINGERPRINT_KEY]

            with self.subTest(result=path):
                self.assertEqual(
                    recorded, make_fingerprint(coverage, environment), STALE_RESULT_MESSAGE.format(result=path)
                )

    def test_a_missing_check_names_its_restrictions_for_that_tool(self) -> None:
        coverage = load_coverage()

        for feature in coverage["features"]:
            tools = {
                coverage["environments"][row["environment"]]["tool"]
                for row in feature["rows"]
                if row["status"] == install.MISSING_STATUS
            }
            for tool in tools:
                with self.subTest(feature=feature["id"], tool=tool):
                    names = feature["restrictions"][tool]

                    self.assertTrue(set(names) <= set(coverage["restrictions"]))
                    for name in names:
                        self.assertTrue({tool, ANY_TOOL} & set(coverage["restrictions"][name]["tools"]), name)

    def test_each_restriction_says_what_it_limits_and_how_it_is_confirmed(self) -> None:
        for name, restriction in load_coverage()["restrictions"].items():
            with self.subTest(restriction=name):
                self.assertTrue(restriction["summary"] and restriction["limits"] and restriction["remains"])
                self._check_restriction_check(restriction["check"])

    def test_untested_environments_say_why(self) -> None:
        for name, environment in load_coverage()["environments"].items():
            with self.subTest(environment=name):
                self.assertTrue(environment["tested"] or environment.get("reason"))

    def test_rows_applied_outside_claude_code_name_the_hooks_that_run_them(self) -> None:
        coverage = load_coverage()
        script_events = map_script_events()

        for feature, row in list_rows():
            tool = coverage["environments"][row["environment"]]["tool"]

            with self.subTest(feature=feature["id"], environment=row["environment"]):
                self.assertEqual("hooks" in row, row["status"] == install.APPLIED_STATUS and tool != CLAUDE)
                for hook in row.get("hooks", []):
                    self._check_codex_hook(hook, script_events[feature["entry"]])

    def test_settings_json_runs_each_script_once_per_event(self) -> None:
        matches = [(SCRIPT_COMMAND.search(command), event) for event, command in list_settings_commands()]
        scripts = [(match.group(1), event) for match, event in matches if match]

        self.assertEqual(len(scripts), len(set(scripts)))

    def test_the_install_finds_the_settings_json_hook_of_each_applied_codex_row(self) -> None:
        coverage = load_coverage()
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))

        for name in list_tool_environments(coverage, CODEX):
            with self.subTest(environment=name):
                hooks = install.make_codex_hooks(settings, coverage, name, install.CLAUDE_HOME_COMMAND_TEXT)

                self.assertTrue(all(install.CODEX_TOOL_ARGUMENTS in hook.command for hook in hooks))

    def test_rows_have_a_known_status_and_what_it_needs(self) -> None:
        for feature, row in list_rows():
            with self.subTest(feature=feature["id"], environment=row["environment"]):
                self.assertIn(row["status"], install.COVERAGE_STATUSES)
                self.assertTrue(row["path"])
                self._check_status_fields(feature, row)

    def _check_codex_hook(self, hook: dict[str, Any], events: set[str]) -> None:
        """A Codex event the script runs on; tools only on tool events, as plain names the matcher lists exactly."""
        tools = hook.get("tools")

        self.assertLessEqual(set(hook), {"event", "tools"})
        self.assertIn(hook["event"], events & install.CODEX_HOOK_EVENTS)
        if tools is not None:
            self.assertIn(hook["event"], install.CODEX_TOOL_EVENTS)
            self.assertTrue(tools)
            self.assertTrue(all(install.CODEX_PLAIN_TOOL_NAME.match(tool) for tool in tools), tools)

    def _check_test_ids(self, tests: Sequence[str]) -> None:
        self.assertTrue(tests)
        for test in tests:
            path, name = test.split(TEST_ID_SEPARATOR)

            self.assertIn(name, list_test_names(REPOSITORY_ROOT / path), test)

    def _check_restriction_check(self, check: dict[str, Any]) -> None:
        if check["kind"] == install.SUITE_EVIDENCE:
            self._check_test_ids(check["tests"])
        else:
            self.assertEqual(check["kind"], OBSERVED_CHECK)
            self.assertTrue(check["how"] and check["date"])

    def _check_live_result(self, feature: dict[str, Any], row: dict[str, Any], environment: dict[str, Any]) -> None:
        """A live result counts only for the environment, check, path, version, system, and date it records."""
        evidence = row["evidence"]
        result = json.loads((REPOSITORY_ROOT / evidence["result"]).read_text(encoding="utf-8"))
        recorded = result["tests"][evidence["test"]]

        self.assertEqual(recorded["status"], PASSED)
        self.assertEqual(
            (recorded["environment"], recorded["feature"], recorded["path"]),
            (row["environment"], feature["id"], row["path"]),
        )
        self.assertEqual((result["version"], result["date"]), (evidence["version"], evidence["date"]))
        self.assertIn(result["system"], environment["systems"])

    def _check_evidence(self, feature: dict[str, Any], row: dict[str, Any]) -> None:
        evidence = row["evidence"]
        environment = load_coverage()["environments"][row["environment"]]

        self.assertNotEqual(row["path"], install.ANY_PATH)
        self.assertIn(evidence["kind"], environment["evidence_kinds"])
        if evidence["kind"] == install.SUITE_EVIDENCE:
            self._check_test_ids(evidence["tests"])
            for test in evidence["tests"]:
                path = test.split(TEST_ID_SEPARATOR)[0]

                self.assertIn(feature["entry"], (REPOSITORY_ROOT / path).read_text(encoding="utf-8"), test)
        else:
            self.assertEqual(evidence["kind"], LIVE_EVIDENCE)
            self._check_live_result(feature, row, environment)

    def _check_status_fields(self, feature: dict[str, Any], row: dict[str, Any]) -> None:
        if row["status"] == install.APPLIED_STATUS:
            self._check_evidence(feature, row)
        else:
            self.assertTrue(row["reason"])


class ReportTest(unittest.TestCase):
    def test_an_untested_environment_counts_each_check_missing_unless_the_tool_cannot_have_it(self) -> None:
        coverage = load_coverage()
        untested = [name for name, environment in coverage["environments"].items() if not environment["tested"]]

        for name in untested:
            rows = install.list_coverage_rows(coverage, name)

            with self.subTest(environment=name):
                self.assertEqual(len(rows), len(coverage["features"]))
                self.assertTrue(
                    {row["status"] for row in rows} <= {install.MISSING_STATUS, install.NOT_APPLICABLE_STATUS}
                )
                self.assertIn(install.MISSING_STATUS, {row["status"] for row in rows})

    def test_counts_take_each_check_once_over_its_paths(self) -> None:
        applied, missing = install.APPLIED_STATUS, install.MISSING_STATUS
        rows = [
            {"feature": "a", "path": "p1", "status": applied},
            {"feature": "a", "path": "p2", "status": missing, "reason": "r1"},
            {"feature": "b", "path": "*", "status": missing, "reason": "r1"},
            {"feature": "c", "path": "p1", "status": applied},
        ]

        self.assertEqual(
            install.format_coverage_counts(rows),
            "applied 1, partly applied 1, missing 1, not applicable 0 of 3 checks",
        )

    def test_missing_checks_are_listed_once_per_reason_with_their_restrictions(self) -> None:
        missing = install.MISSING_STATUS
        coverage = {
            "restrictions": {
                "x": {
                    "summary": "S.",
                    "limits": "L",
                    "remains": "R",
                    "check": {"kind": OBSERVED_CHECK, "how": "H", "date": "D"},
                }
            },
            "features": [
                {"id": "a", "restrictions": {CODEX: ["x"]}},
                {"id": "b", "restrictions": {CODEX: []}},
                {"id": "c"},
            ],
        }
        rows = [
            {"feature": "a", "path": "p1", "status": missing, "reason": "r1"},
            {"feature": "b", "path": "*", "status": missing, "reason": "r1"},
            {"feature": "c", "path": "*", "status": install.APPLIED_STATUS},
        ]

        self.assertEqual(
            install.describe_missing_rows(coverage, CODEX, rows),
            [
                "missing: a (p1), b. r1",
                "restriction: S. It limits L; still open: R (confirmed by H, read D)",
                "nothing limits the risk of these yet: b",
            ],
        )

    def test_each_tool_is_found_by_its_system(self) -> None:
        coverage = load_coverage()

        self.assertEqual(install.find_coverage_environment(coverage, CODEX, install.SYSTEM_MACOS), CODEX_MACOS)
        self.assertEqual(install.find_coverage_environment(coverage, CODEX, install.SYSTEM_LINUX), CODEX_LINUX)
        self.assertIsNone(install.find_coverage_environment(coverage, CODEX, install.SYSTEM_WINDOWS))

    def test_each_installed_tool_gets_a_line_with_its_version_place_and_what_was_tested(self) -> None:
        entries = make_installer(install.SYSTEM_LINUX).list_hook_coverage()
        summaries = [summary for summary, _ in entries]

        codex = next(summary for summary in summaries if summary.startswith(CODEX_LINE))

        self.assertEqual(len(summaries), INSTALLED_TOOL_COUNT)
        self.assertTrue(any(summary.startswith(CLAUDE_CODE_LINE) for summary in summaries), summaries)
        self.assertTrue(any(summary.startswith(ANTIGRAVITY_LINE) for summary in summaries), summaries)
        self.assertTrue(codex.startswith(f"{CODEX_LINE}{CODEX_VERSION}; {CODEX_LINUX}): applied 0,"), summaries)
        self.assertTrue(codex.endswith("; tested as: not tested yet"), summaries)

    def test_a_system_no_environment_covers_still_gets_a_line_with_every_check_missing(self) -> None:
        entries = make_installer(install.SYSTEM_WINDOWS).list_hook_coverage()
        summaries = [summary for summary, _ in entries]

        self.assertEqual(len(summaries), INSTALLED_TOOL_COUNT)
        for summary in summaries:
            with self.subTest(summary=summary):
                self.assertIn(install.UNLISTED_SYSTEM_PLACE.format(system=install.SYSTEM_WINDOWS), summary)
                self.assertIn("applied 0, partly applied 0,", summary)

    def test_the_install_summary_lists_what_a_tool_misses_and_what_limits_it(self) -> None:
        details = [detail for _, lines in make_installer(install.SYSTEM_MACOS).list_hook_coverage() for detail in lines]

        self.assertTrue(any(detail.startswith("missing: ") for detail in details), details)
        self.assertTrue(any(detail.startswith("restriction: ") for detail in details), details)
        self.assertTrue(any(detail.startswith("nothing limits the risk of these yet: ") for detail in details))

    def test_a_version_that_cannot_be_read_leaves_the_line(self) -> None:
        summaries = [summary for summary, _ in make_installer(install.SYSTEM_MACOS, fail_version).list_hook_coverage()]

        self.assertEqual(len(summaries), INSTALLED_TOOL_COUNT)
        self.assertTrue(all(f"installed {install.UNKNOWN_VERSION};" in summary for summary in summaries), summaries)

    def test_a_table_that_cannot_be_read_becomes_a_line_instead_of_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(install, "REPOSITORY_ROOT", Path(folder)):
            entries = make_installer(install.SYSTEM_MACOS).list_hook_coverage()

        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0][0].startswith(install.COVERAGE_UNREADABLE), entries)

    def test_one_tools_broken_part_leaves_the_other_tools_line(self) -> None:
        coverage = load_coverage()
        broken = {**coverage, "environments": {**coverage["environments"]}}
        codex = coverage["environments"][CODEX_MACOS]
        broken["environments"][CODEX_MACOS] = {key: value for key, value in codex.items() if key != "tested_as"}
        installer = make_installer(install.SYSTEM_MACOS)

        with mock.patch.object(install, "load_json", return_value=broken):
            summaries = [summary for summary, _ in installer.list_hook_coverage()]

        self.assertTrue(any(summary.startswith(CLAUDE_CODE_LINE) for summary in summaries), summaries)
        self.assertTrue(any(summary.startswith(f"{CODEX}: {install.COVERAGE_UNREADABLE}") for summary in summaries))


if __name__ == "__main__":
    unittest.main()
