#!/usr/bin/env python3
"""Tests for scripts/master_tabs.py and daily-decisions.py masters: which tab each master's notice goes to while a
title changes (decision 2026-12-23)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import load_script

orca_calls = load_script("orca_calls")
master_tabs = load_script("master_tabs")

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DAILY_DECISIONS = REPOSITORY_ROOT / "scripts" / "daily-decisions.py"
ENCODING = "utf-8"
OLD_TITLE = "설정 관리 마스터"
NEW_TITLE = "ai-config master"
REMOTE = "laptop"
FAKE_ORCA = """#!/bin/sh
folder=$(dirname "$0")
if [ "$3" = "--environment" ]; then listing="$folder/terminals-$4.json"; else listing="$folder/terminals.json"; fi
if [ -f "$listing" ]; then cat "$listing"; else echo "no runtime" >&2; exit 1; fi
"""


def make_entry(**changes: Any) -> Any:
    fields: dict[str, Any] = {
        "project": "ai-config",
        "master": NEW_TITLE,
        "earlier_titles": (OLD_TITLE,),
        "environment": None,
        "notes_root": "/notes",
        "whole_note": True,
    }

    return master_tabs.MasterEntry(**{**fields, **changes})


def make_terminal(handle: str, title: str, is_connected: bool = True) -> Any:
    return orca_calls.OrcaTerminal(handle, title, None, None, False, is_connected)


def find_one(terminals: list[Any], entry: Any = None) -> Any:
    [tab] = master_tabs.find_master_tabs([entry or make_entry()], lambda environment: terminals)

    return tab


class ChooseTabTest(unittest.TestCase):
    def test_an_earlier_title_finds_a_tab_not_renamed_yet(self) -> None:
        tab = find_one([make_terminal("term_old", OLD_TITLE), make_terminal("term_task", "task")])

        self.assertEqual((tab.handle, tab.tab_title, tab.miss), ("term_old", OLD_TITLE, None))

    def test_the_current_title_finds_a_renamed_tab(self) -> None:
        self.assertEqual(find_one([make_terminal("term_new", NEW_TITLE)]).handle, "term_new")

    def test_the_current_title_wins_over_an_earlier_one(self) -> None:
        tab = find_one([make_terminal("term_old", OLD_TITLE), make_terminal("term_new", NEW_TITLE)])

        self.assertEqual((tab.handle, tab.tab_count), ("term_new", 1))

    def test_a_connected_tab_wins_over_a_gone_one_with_the_same_title(self) -> None:
        tab = find_one(
            [make_terminal("term_gone", NEW_TITLE, is_connected=False), make_terminal("term_new", NEW_TITLE)]
        )

        self.assertEqual(tab.handle, "term_new")

    def test_two_connected_tabs_with_the_same_title_find_none(self) -> None:
        tab = find_one([make_terminal("term_a", NEW_TITLE), make_terminal("term_b", NEW_TITLE)])

        self.assertEqual((tab.handle, tab.tab_count, tab.miss), (None, 2, master_tabs.TabMiss.SEVERAL_TABS))

    def test_two_gone_tabs_with_the_same_title_find_none(self) -> None:
        terminals = [make_terminal("term_a", OLD_TITLE, False), make_terminal("term_b", OLD_TITLE, False)]
        tab = find_one(terminals)

        self.assertEqual((tab.handle, tab.tab_count), (None, 2))

    def test_no_tab_with_either_title_finds_none(self) -> None:
        tab = find_one([make_terminal("term_task", "task")])

        self.assertEqual((tab.handle, tab.tab_count, tab.miss), (None, 0, master_tabs.TabMiss.NO_TAB))

    def test_a_lone_gone_tab_is_still_chosen(self) -> None:
        self.assertEqual(find_one([make_terminal("term_gone", OLD_TITLE, is_connected=False)]).handle, "term_gone")

    def test_a_connected_earlier_title_wins_over_gone_current_ones(self) -> None:
        terminals = [
            make_terminal("term_gone_a", NEW_TITLE, is_connected=False),
            make_terminal("term_gone_b", NEW_TITLE, is_connected=False),
            make_terminal("term_old", OLD_TITLE),
        ]

        self.assertEqual(find_one(terminals).handle, "term_old")

    def test_the_count_is_the_deciding_group(self) -> None:
        terminals = [
            make_terminal("term_a", NEW_TITLE),
            make_terminal("term_b", NEW_TITLE),
            make_terminal("term_gone", NEW_TITLE, is_connected=False),
        ]

        self.assertEqual(find_one(terminals).tab_count, 2)

    def test_titles_match_without_outer_spaces_only(self) -> None:
        self.assertEqual(find_one([make_terminal("term_new", f" {NEW_TITLE} ")]).handle, "term_new")
        self.assertIsNone(find_one([make_terminal("term_new", "ai-config  master")]).handle)

    def test_each_environment_is_listed_once_and_a_failure_stays_with_its_entries(self) -> None:
        calls: list[str | None] = []

        def list_terminals(environment: str | None) -> list[Any]:
            calls.append(environment)
            if environment == REMOTE:
                raise orca_calls.OrcaLookupError("remote runtime unavailable")
            else:
                return [make_terminal("term_new", NEW_TITLE), make_terminal("term_two", "second-brain master")]

        entries = [
            make_entry(),
            make_entry(project="second-brain", master="second-brain master", earlier_titles=()),
            make_entry(project="ttogallae", master="또갈래 master", environment=REMOTE),
        ]
        tabs = master_tabs.find_master_tabs(entries, list_terminals)

        self.assertEqual(calls, [None, REMOTE])
        self.assertEqual([tab.handle for tab in tabs], ["term_new", "term_two", None])
        self.assertEqual(tabs[2].miss, master_tabs.TabMiss.LISTING_FAILED)
        self.assertIn("remote runtime unavailable", tabs[2].error)


class ReadEntriesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "masters.json"

    def tearDown(self) -> None:
        self.folder.cleanup()

    def test_an_entry_without_earlier_titles_reads_as_empty(self) -> None:
        entry = {"project": "p", "master": "p master", "environment": None, "notes_root": "/n", "whole_note": False}

        self.path.write_text(json.dumps([entry]), encoding=ENCODING)
        self.assertEqual(master_tabs.read_master_entries(self.path)[0].earlier_titles, ())

    def test_wrong_shapes_are_refused(self) -> None:
        good = {"project": "p", "master": "p master", "environment": None, "notes_root": "/n", "whole_note": False}
        wrong = [
            {"not": "a list"},
            [{**good, "master": " "}],
            [{**good, "earlier_titles": "old"}],
            [{**good, "earlier_titles": [""]}],
            [{**good, "earlier_titles": ""}],
            [{**good, "earlier_titles": {}}],
            [{**good, "whole_note": "yes"}],
            [{**good, "environment": 3}],
        ]

        for data in wrong:
            self.path.write_text(json.dumps(data), encoding=ENCODING)
            with self.subTest(data=data), self.assertRaises(master_tabs.MasterListError):
                master_tabs.read_master_entries(self.path)

    def test_a_missing_or_broken_file_is_refused(self) -> None:
        with self.assertRaises(master_tabs.MasterListError):
            master_tabs.read_master_entries(self.path)
        self.path.write_text("[", encoding=ENCODING)
        with self.assertRaises(master_tabs.MasterListError):
            master_tabs.read_master_entries(self.path)


class MastersCommandTest(unittest.TestCase):
    """The command as the morning run calls it, with a stand-in orca on PATH."""

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.bin = self.root / "bin"
        self.notes = self.root / "notes"
        orca = self.bin / "orca"

        self.bin.mkdir()
        (self.notes / "daily-decisions").mkdir(parents=True)
        orca.write_text(FAKE_ORCA, encoding=ENCODING)
        orca.chmod(orca.stat().st_mode | stat.S_IXUSR)

    def tearDown(self) -> None:
        self.folder.cleanup()

    def write_listing(self, terminals: list[dict[str, Any]], environment: str | None = None, **extra: Any) -> None:
        name = f"terminals-{environment}.json" if environment else "terminals.json"
        payload = {"ok": True, "result": {"terminals": terminals, **extra}}

        (self.bin / name).write_text(json.dumps(payload, ensure_ascii=False), encoding=ENCODING)

    def write_masters(self, entries: list[dict[str, Any]]) -> None:
        path = self.notes / "daily-decisions" / "masters.json"

        path.write_text(json.dumps(entries, ensure_ascii=False), encoding=ENCODING)

    def run_masters(self) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(DAILY_DECISIONS), "masters", "--notes", str(self.notes)]
        environment = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"}

        return subprocess.run(command, capture_output=True, text=True, encoding=ENCODING, check=False, env=environment)

    def test_finds_masters_under_old_and_new_titles_and_reports_the_rest(self) -> None:
        entry = {"environment": None, "notes_root": "/n", "whole_note": False}

        self.write_masters(
            [
                {
                    **entry,
                    "project": "ai-config",
                    "master": NEW_TITLE,
                    "earlier_titles": [OLD_TITLE],
                    "whole_note": True,
                },
                {**entry, "project": "ttogallae", "master": "또갈래 master", "earlier_titles": ["또갈래 마스터"]},
                {**entry, "project": "startup", "master": "business master", "earlier_titles": ["비즈니스 마스터"]},
                {**entry, "project": "remote", "master": "remote master", "environment": REMOTE},
            ],
        )
        self.write_listing(
            [
                {"handle": "term_a", "title": NEW_TITLE, "connected": True},
                {"handle": "term_t", "title": "또갈래 마스터", "connected": True},
                {"handle": "term_x", "title": "작업", "connected": True},
            ],
        )
        result = self.run_masters()
        tabs = json.loads(result.stdout)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([tab["handle"] for tab in tabs], ["term_a", "term_t", None, None])
        self.assertEqual(tabs[1]["tab_title"], "또갈래 마스터")
        self.assertEqual((tabs[2]["tab_count"], tabs[2]["miss"]), (0, "no_tab"))
        self.assertEqual(tabs[3]["miss"], "listing_failed")
        self.assertEqual(tabs[0]["earlier_titles"], [OLD_TITLE])

    def test_a_cut_short_list_finds_no_master(self) -> None:
        self.write_masters(
            [{"project": "p", "master": NEW_TITLE, "environment": None, "notes_root": "/n", "whole_note": True}]
        )
        self.write_listing([{"handle": "term_a", "title": NEW_TITLE}], truncated=True)
        tabs = json.loads(self.run_masters().stdout)

        self.assertEqual((tabs[0]["handle"], tabs[0]["miss"]), (None, "listing_failed"))
        self.assertIn("only part", tabs[0]["error"])

    def test_a_remote_entry_is_listed_on_its_environment(self) -> None:
        self.write_masters(
            [{"project": "p", "master": NEW_TITLE, "environment": REMOTE, "notes_root": "/n", "whole_note": True}]
        )
        self.write_listing([{"handle": "term_r", "title": NEW_TITLE, "executionHostId": "remote"}], environment=REMOTE)

        self.assertEqual(json.loads(self.run_masters().stdout)[0]["handle"], "term_r")

    def test_an_unreadable_master_list_exits_2(self) -> None:
        result = self.run_masters()

        self.assertEqual(result.returncode, 2)
        self.assertIn("No master was looked up", result.stderr)


class ListOrcaTerminalsTest(unittest.TestCase):
    def test_passes_the_environment_and_reads_the_rows(self) -> None:
        answer = subprocess.CompletedProcess([], 0, json.dumps({"result": {"terminals": [{"handle": "term_a"}]}}), "")

        with mock.patch.object(orca_calls.subprocess, "run", return_value=answer) as run:
            terminals = orca_calls.list_orca_terminals(REMOTE)
        self.assertEqual(run.call_args.args[0], ["orca", "terminal", "list", "--environment", REMOTE, "--json"])
        self.assertIsNone(run.call_args.kwargs["cwd"])
        self.assertEqual([terminal.handle for terminal in terminals], ["term_a"])

    def test_this_computer_needs_no_environment(self) -> None:
        answer = subprocess.CompletedProcess([], 0, json.dumps({"result": {"terminals": []}}), "")

        with mock.patch.object(orca_calls.subprocess, "run", return_value=answer) as run:
            orca_calls.list_orca_terminals(None)
        self.assertEqual(run.call_args.args[0], ["orca", "terminal", "list", "--json"])


if __name__ == "__main__":
    unittest.main()
