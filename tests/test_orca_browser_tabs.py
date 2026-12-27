#!/usr/bin/env python3
"""Tests for scripts/orca-browser-tabs.py against a stand-in Orca that keeps its tabs in a file: which tabs one topic's
pages reuse, open, and close, and which they never touch (user correction, 2026-12-27). The stand-in answers as Orca
1.4.323 did on 2026-12-27 (`--json` answers with ok and result; a created tab's browserPageId; each listed tab's
browserPageId, url, and worktreeId; `tab show` and `tab annotations` under result.tab and result.annotations), and
closes a tab at once, while real Orca may still list it a moment after. It cannot show where Orca draws a tab, whether
the user saw it, or how a real page redirects; the live run in the plan covers opening, reusing, and closing."""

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

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPOSITORY_ROOT / "scripts" / "orca-browser-tabs.py"
ENCODING = "utf-8"
HANDLE = "term_test-handle"
FOLDER = "/work/site"
OTHER_FOLDER = "/work/other"
PROJECT_ID = "project-1"
PAGE_A = "http://localhost/a"
PAGE_B = "http://localhost/b"
PAGE_C = "http://localhost/c"
FAKE_ORCA = r"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

folder = Path(__file__).resolve().parent
world_path = folder / "world.json"
world = json.loads(world_path.read_text())
arguments = [argument for argument in sys.argv[1:] if argument != "--json"]
with (folder / "calls.log").open("a") as log:
    log.write(json.dumps(arguments) + "\n")


def value(option):
    return arguments[arguments.index(option) + 1] if option in arguments else None


def answer(result):
    world_path.write_text(json.dumps(world))
    print(json.dumps({"ok": True, "result": result}))
    sys.exit(0)


def refuse(message):
    print(json.dumps({"ok": False, "error": {"message": message}}))
    sys.exit(1)


def find(page):
    return next((tab for tab in world["tabs"] if tab["browserPageId"] == page), None)


if " ".join(arguments[:3]) in world.get("fail", []) or " ".join(arguments[:2]) in world.get("fail", []):
    refuse("failed on purpose")
if arguments[:2] == ["worktree", "show"]:
    answer({"worktree": {"path": world["current"] if value("--worktree") == "current" else value("--worktree")}})
elif arguments[:3] == ["browser", "tab", "list"]:
    answer({"tabs": world["tabs"]})
elif arguments[:3] == ["browser", "tab", "create"]:
    url = value("--url")
    if url in world.get("refuse", []):
        refuse("could not open " + url)
    world["next"] += 1
    page = "page-" + str(world["next"])
    shown = world.get("redirect", {}).get(url, url)
    tab = {"browserPageId": page, "url": shown, "worktreeId": "project-1::" + value("--worktree").split(":", 1)[1]}
    world["tabs"].append(tab)
    answer({"browserPageId": page})
elif arguments[:3] == ["browser", "tab", "close"]:
    world["tabs"] = [tab for tab in world["tabs"] if tab["browserPageId"] != value("--page")]
    answer({"closed": True})
elif arguments[:3] == ["browser", "tab", "show"]:
    tab = find(value("--page"))
    moved = world.get("moved_on_show", {}).get(value("--page"))
    answer({"tab": {**tab, "url": moved} if tab is not None and moved else tab})
elif arguments[:3] == ["browser", "tab", "annotations"]:
    answer({"tab": find(value("--page")), "annotations": world.get("notes", {}).get(value("--page"), [])})
elif arguments[:2] == ["browser", "reload"]:
    tab = find(value("--page"))
    if tab is None or tab["url"] != value("--expect-url"):
        refuse("the page is not at " + str(value("--expect-url")))
    answer({"browserPageId": value("--page")})
elif arguments[:2] == ["browser", "wait"]:
    answer({"waited": True})
elif arguments[:2] == ["terminal", "list"]:
    answer({"terminals": world.get("terminals", [])})
else:
    refuse("unknown command " + " ".join(arguments))
"""


class OrcaWorld:
    """A temporary home and a stand-in orca program on PATH, with the tabs it shows."""

    def __init__(self, folder: Path) -> None:
        self.bin = folder / "bin"
        self.home = folder / "home"
        self.bin.mkdir()
        self.home.mkdir()
        program = self.bin / "orca"
        program.write_text(FAKE_ORCA, encoding=ENCODING)
        program.chmod(0o755)
        self.save({"current": FOLDER, "next": 0, "tabs": []})

    @property
    def record(self) -> Path:
        return self.home / ".local" / "state" / "orca-browser-tabs" / f"{HANDLE}.json"

    def save(self, world: dict[str, Any]) -> None:
        (self.bin / "world.json").write_text(json.dumps(world), encoding=ENCODING)

    def load(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((self.bin / "world.json").read_text(encoding=ENCODING))

        return loaded

    def add_tab(self, page: str, url: str, folder: str = FOLDER) -> None:
        world = self.load()

        world["tabs"].append({"browserPageId": page, "url": url, "worktreeId": f"{PROJECT_ID}::{folder}"})
        self.save(world)

    def set_tab(self, page: str, **changes: Any) -> None:
        world = self.load()

        for tab in world["tabs"]:
            if tab["browserPageId"] == page:
                tab.update(changes)
        self.save(world)

    def change(self, **changes: Any) -> None:
        self.save({**self.load(), **changes})

    def urls(self) -> list[str]:
        return sorted(tab["url"] for tab in self.load()["tabs"])

    def calls(self) -> list[list[str]]:
        log = self.bin / "calls.log"

        return [json.loads(line) for line in log.read_text(encoding=ENCODING).splitlines()] if log.exists() else []

    def run(self, *arguments: str, handle: str | None = HANDLE) -> tuple[int, Any]:
        environment = {key: value for key, value in os.environ.items() if key != "ORCA_TERMINAL_HANDLE"}

        environment.update({"HOME": str(self.home), "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}"})
        if handle is not None:
            environment["ORCA_TERMINAL_HANDLE"] = handle
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        try:
            return completed.returncode, json.loads(completed.stdout)
        except ValueError:
            return completed.returncode, completed.stdout + completed.stderr


class OrcaWorldTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.world = OrcaWorld(Path(self.temporary.name))


class ShowTest(OrcaWorldTest):
    def test_a_newer_reply_on_the_topic_reuses_its_page_and_closes_the_rest(self) -> None:
        code, first = self.world.run("show", "--topic", "menu", PAGE_A, PAGE_B)
        self.assertEqual((code, first["opened"]), (0, [PAGE_A, PAGE_B]))
        code, second = self.world.run("show", "--topic", "menu", PAGE_B, PAGE_C)
        self.assertEqual(
            (code, second["reused"], second["opened"], second["closed"]), (0, [PAGE_B], [PAGE_C], [PAGE_A])
        )
        self.assertEqual(self.world.urls(), [PAGE_B, PAGE_C])
        self.assertEqual(second["pages"], {PAGE_B: "page-2", PAGE_C: "page-3"})
        self.assertIn(["browser", "reload", "--page", "page-2", "--expect-url", PAGE_B], self.world.calls())

    def test_another_topic_is_never_touched(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "photos", PAGE_B)
        self.assertEqual((code, outcome["closed"]), (0, []))
        self.assertEqual(self.world.urls(), [PAGE_A, PAGE_B])

    def test_the_same_page_twice_in_one_reply_opens_once(self) -> None:
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A, PAGE_A)
        self.assertEqual((code, outcome["opened"]), (0, [PAGE_A]))
        self.assertEqual(len(self.world.urls()), 1)

    def test_a_tab_the_user_opened_is_never_reloaded_or_closed(self) -> None:
        self.world.add_tab("user-1", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A)
        self.assertEqual((code, outcome["users_tabs"], outcome["opened"]), (0, [PAGE_A], []))
        self.world.run("close", "--all")
        self.assertEqual(self.world.urls(), [PAGE_A])
        self.assertFalse(any("user-1" in call for call in self.world.calls()))

    def test_a_tab_the_user_moved_elsewhere_is_forgotten_not_closed(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.set_tab("page-1", url="https://example.org/user-reading")
        code, outcome = self.world.run("close", "--all")
        self.assertEqual(
            (code, outcome["forgotten_moved"], outcome["closed"]), (0, ["https://example.org/user-reading"], [])
        )
        self.world.set_tab("page-1", url=PAGE_A)
        code, outcome = self.world.run("close", "--all")
        self.assertEqual((code, outcome["closed"]), (0, []))
        self.assertEqual(self.world.urls(), [PAGE_A])

    def test_a_tab_holding_the_users_unsent_notes_is_kept(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.change(notes={"page-1": [{"text": "too dark"}]})
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_B)
        self.assertEqual((code, outcome["kept_with_notes"], outcome["closed"]), (0, [PAGE_A], []))
        self.assertEqual(self.world.urls(), [PAGE_A, PAGE_B])

    def test_a_redirected_page_still_counts_as_this_sessions(self) -> None:
        self.world.change(redirect={PAGE_A: "http://localhost/a/landing"})
        self.world.run("show", "--topic", "menu", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A)
        self.assertEqual((code, outcome["reused"], outcome["opened"]), (0, [PAGE_A], []))
        code, outcome = self.world.run("close", "--topic", "menu")
        self.assertEqual((code, outcome["closed"]), (0, [PAGE_A]))

    def test_a_trailing_slash_is_the_same_page(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A + "/")
        self.assertEqual((code, outcome["reused"], outcome["opened"]), (0, [PAGE_A], []))

    def test_a_tab_the_user_closed_is_forgotten(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.change(tabs=[])
        code, listing = self.world.run("list")
        self.assertEqual((code, [page["state"] for page in listing["pages"]]), (0, ["closed"]))
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A)
        self.assertEqual((code, outcome["opened"]), (0, [PAGE_A]))
        self.assertEqual(len(json.loads(self.world.record.read_text(encoding=ENCODING))["pages"]), 1)

    def test_a_failed_open_keeps_the_topics_earlier_tabs(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.change(refuse=[PAGE_B])
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_B, PAGE_C)
        self.assertEqual((code, outcome["opened"], outcome["closed"]), (1, [PAGE_C], []))
        self.assertIn("could not open " + PAGE_B, outcome["failed"][0])
        self.assertEqual(self.world.urls(), [PAGE_A, PAGE_C])

    def test_beside_opens_in_the_pane_and_replaces_the_topics_old_tab(self) -> None:
        self.world.run("show", "--topic", "board", "--beside", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "board", "--beside", PAGE_A)
        creates = [call for call in self.world.calls() if call[:3] == ["browser", "tab", "create"]]
        self.assertEqual((code, len(creates), outcome["closed"]), (0, 2, [PAGE_A]))
        self.assertTrue(all(call[call.index("--split") + 1] == "right" for call in creates))
        self.assertEqual(self.world.urls(), [PAGE_A])

    def test_a_tab_moved_while_the_call_runs_is_forgotten_not_closed(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.change(moved_on_show={"page-1": "https://example.org/user-reading"})
        code, outcome = self.world.run("close", "--topic", "menu")
        self.assertEqual(
            (code, outcome["closed"], outcome["forgotten_moved"]), (0, [], ["https://example.org/user-reading"])
        )
        self.assertEqual(self.world.urls(), [PAGE_A])

    def test_a_frame_selected_in_the_address_is_still_the_page(self) -> None:
        self.world.run("show", "--topic", "board", PAGE_A)
        self.world.set_tab("page-1", url=PAGE_A + "?node-id=2-5#frame")
        code, outcome = self.world.run("close", "--topic", "board")
        self.assertEqual((code, outcome["closed"]), (0, [PAGE_A]))

    def test_a_driven_tab_closes_wherever_the_session_took_it(self) -> None:
        code, outcome = self.world.run("show", "--topic", "console", "--driven", PAGE_A)
        self.assertEqual((code, outcome["pages"]), (0, {PAGE_A: "page-1"}))
        self.world.set_tab("page-1", url="https://example.org/settings")
        code, outcome = self.world.run("close", "--topic", "console")
        self.assertEqual((code, outcome["closed"]), (0, [PAGE_A]))
        self.assertEqual(self.world.urls(), [])

    def test_a_failed_notes_read_keeps_the_tab(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.change(fail=["browser tab annotations"])
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_B)
        self.assertEqual((code, outcome["kept_with_notes"], outcome["closed"]), (1, [PAGE_A], []))
        self.assertEqual(self.world.urls(), [PAGE_A, PAGE_B])

    def test_a_refused_reload_closes_nothing(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A, PAGE_B)
        self.world.change(fail=["browser reload"])
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A, PAGE_C)
        self.assertEqual((code, outcome["closed"]), (1, []))
        self.assertEqual(self.world.urls(), [PAGE_A, PAGE_B, PAGE_C])

    def test_a_page_slow_to_load_is_named_not_failed(self) -> None:
        self.world.change(fail=["browser wait"])
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A)
        self.assertEqual((code, outcome["opened"], outcome["failed"]), (0, [PAGE_A], []))
        self.assertEqual(outcome["unsettled"], ["not loaded in time: " + PAGE_A])

    @unittest.skipUnless(hasattr(os, "chflags"), "needs a file flag that refuses replacing the record")
    def test_a_record_that_cannot_be_written_is_named(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        os.chflags(self.world.record, stat.UF_IMMUTABLE)
        self.addCleanup(os.chflags, self.world.record, 0)
        code, outcome = self.world.run("show", "--topic", "photos", PAGE_B)
        self.assertEqual(code, 1)
        self.assertTrue(any("could not write the record" in failure for failure in outcome["failed"]))

    def test_show_names_the_next_step(self) -> None:
        code, outcome = self.world.run("show", "--topic", "menu", PAGE_A)
        self.assertEqual(code, 0)
        self.assertIn("close --topic", outcome["next"])

    def test_another_workspace_opens_its_own_tab(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        code, outcome = self.world.run("show", "--topic", "menu", "--worktree", OTHER_FOLDER, PAGE_A)
        self.assertEqual((code, outcome["opened"], outcome["closed"]), (0, [PAGE_A], [PAGE_A]))


class OwnerTest(OrcaWorldTest):
    def test_each_terminal_owns_only_its_own_tabs(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A, handle="term_one")
        code, outcome = self.world.run("close", "--all", handle="term_two")
        self.assertEqual((code, outcome["closed"]), (0, []))
        code, outcome = self.world.run("close", "--all", "--handle", "term_one", handle="term_two")
        self.assertEqual((code, outcome["closed"]), (0, [PAGE_A]))

    def test_a_live_terminals_record_stays_its_own(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A, handle="term_one")
        self.world.change(terminals=[{"handle": "term_one"}])
        code, message = self.world.run("close", "--all", "--handle", "term_one", handle="term_two")
        self.assertEqual(code, 2)
        self.assertIn("still runs", str(message))
        self.assertEqual(self.world.urls(), [PAGE_A])

    def test_close_page_closes_a_tab_the_user_named_unless_it_holds_notes(self) -> None:
        self.world.add_tab("user-1", PAGE_A)
        self.world.add_tab("user-2", PAGE_B)
        self.world.change(notes={"user-2": [{"text": "keep"}]})
        code, outcome = self.world.run("close", "--page", "user-1", "user-2", "user-9")
        self.assertEqual((code, outcome["closed"], outcome["kept_with_notes"]), (1, [PAGE_A], [PAGE_B]))
        self.assertEqual(outcome["failed"], ["no open tab user-9"])
        self.assertEqual(self.world.urls(), [PAGE_B])

    def test_outside_orca_nothing_runs(self) -> None:
        code, message = self.world.run("show", "--topic", "menu", PAGE_A, handle=None)
        self.assertEqual(code, 2)
        self.assertIn("Not in an Orca terminal", str(message))
        self.assertEqual(self.world.calls(), [])

    def test_a_malformed_handle_runs_nothing(self) -> None:
        code, _ = self.world.run("close", "--all", "--handle", "../escape")
        self.assertEqual((code, self.world.calls()), (2, []))

    def test_an_unreadable_record_is_left_as_it_is(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        self.world.record.write_text("not json", encoding=ENCODING)
        code, outcome = self.world.run("close", "--all")
        self.assertEqual(code, 1)
        self.assertIn("is not a record", outcome["failed"][0])
        self.assertEqual((self.world.record.read_text(encoding=ENCODING), self.world.urls()), ("not json", [PAGE_A]))

    def test_the_record_is_private(self) -> None:
        self.world.run("show", "--topic", "menu", PAGE_A)
        folder = self.world.record.parent
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.world.record.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
