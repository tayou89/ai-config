#!/usr/bin/env python3
"""Tests for scripts/workflow_rerun.py: the workflow shapes it accepts, and its judgment against the gh stand-in."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, REPOSITORY_ROOT, WorkflowWorld, load_script

workflow_rerun = load_script("workflow_rerun")

CHECKS_FILE = ".github/workflows/checks.yml"
REAL_WORKFLOW = (REPOSITORY_ROOT / CHECKS_FILE).read_text(encoding="utf-8")
RUN_ID = "100"
JUDGE_SECONDS = 30.0
SIMPLE = """on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - run: |
          echo {a: 1} &anchor
"""


def replace_line(old: str, new: str) -> str:
    """The simple workflow with one line changed, so each case differs from an accepted file by that line alone."""
    if old in SIMPLE:
        return SIMPLE.replace(old, new)
    else:
        raise AssertionError(f"{old!r} is not in the simple workflow")


class ShapeTest(unittest.TestCase):
    def test_this_repository_workflow_and_the_simple_shape_pass(self) -> None:
        self.assertEqual(workflow_rerun.find_shape_problems(REAL_WORKFLOW), [])
        self.assertEqual(workflow_rerun.find_shape_problems(SIMPLE), [])

    def test_accepted_variants_pass(self) -> None:
        cases = {
            "flow trigger list": replace_line("on:\n  pull_request:\n  push:\n    branches: [main]", "on: [push, pull_request]"),
            "single trigger": replace_line("on:\n  pull_request:\n  push:\n    branches: [main]", "on: workflow_dispatch"),
            "read-all": replace_line("permissions:\n  contents: read", "permissions: read-all"),
            "merge queue": replace_line("  pull_request:", "  merge_group:"),
            "mac and windows": replace_line("ubuntu-24.04", "macos-15") + "  win:\n    runs-on: windows-2025\n",
            "comment after a value": replace_line("ubuntu-24.04", "ubuntu-24.04 # the default"),
            "permissions none": replace_line("  contents: read", "  contents: none"),
            "two steps with the same keys": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5"),
            "job permissions read": replace_line("    runs-on: ubuntu-24.04", "    permissions:\n      checks: read\n    runs-on: ubuntu-24.04"),
        }

        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(workflow_rerun.find_shape_problems(text), [])

    def test_shapes_it_cannot_vouch_for_are_refused(self) -> None:
        cases = {
            "secrets by index": replace_line("echo {a: 1}", "echo ${{ secrets['TOKEN'] }}"),
            "secrets in a comment": "# uses no secrets\n" + SIMPLE,
            "environment": replace_line("    runs-on: ubuntu-24.04", "    environment: prod\n    runs-on: ubuntu-24.04"),
            "pull_request_target": replace_line("  pull_request:", "  pull_request_target:"),
            "schedule": replace_line("  pull_request:", "  schedule:"),
            "target in a flow list": replace_line("on:\n  pull_request:\n  push:\n    branches: [main]", "on: [push, pull_request_target]"),
            "flow mapping": replace_line("permissions:\n  contents: read", "permissions: {contents: write}"),
            "empty flow mapping": replace_line("permissions:\n  contents: read", "permissions: {}"),
            "quoted flow list": replace_line("[main]", "['main']"),
            "anchor": replace_line("  contents: read", "  contents: &level read"),
            "alias": replace_line("    runs-on: ubuntu-24.04", "    runs-on: *image"),
            "merge key": replace_line("    runs-on: ubuntu-24.04", "    <<: {}\n    runs-on: ubuntu-24.04"),
            "quoted key": replace_line("on:", '"on":'),
            "document marker": "---\n" + SIMPLE,
            "multi-line value outside run": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/github-script@v7\n        with:\n          script: |\n            go()"),
            "no permissions": replace_line("permissions:\n  contents: read\n", ""),
            "write permission": replace_line("  contents: read", "  contents: write"),
            "write-all": replace_line("permissions:\n  contents: read", "permissions: write-all"),
            "job write permission": replace_line("    runs-on: ubuntu-24.04", "    permissions:\n      packages: write\n    runs-on: ubuntu-24.04"),
            "self-hosted": replace_line("ubuntu-24.04", "self-hosted"),
            "custom label with a hosted prefix": replace_line("ubuntu-24.04", "ubuntu-private-prod"),
            "retired image": replace_line("ubuntu-24.04", "macos-13"),
            "escaped write": replace_line("  contents: read", '  contents: "wr\\u0069te"'),
            "escaped secrets": replace_line("echo {a: 1}", "echo"). replace("      - run: |\n          echo &anchor\n", '      - run: "echo ${{ secr\\u0065ts.TOKEN }}"\n'),
            "unknown level": replace_line("  contents: read", "  contents: banana"),
            "nested permissions": replace_line("  contents: read", "  contents:\n    write: true"),
            "empty permissions": replace_line("permissions:\n  contents: read", "permissions:"),
            "repository variable": replace_line("echo {a: 1}", "echo ${{ vars.DEPLOY_TOKEN }}"),
            "dispatch inputs": replace_line("  pull_request:", "  workflow_dispatch:\n    inputs:\n      token:\n        type: string"),
            "container login": replace_line("    steps:", "    container:\n      image: registry.example.invalid/app\n      credentials:\n        username: u\n    steps:"),
            "tab indent": replace_line("  contents: read", "\tcontents: read"),
            "duplicate top-level key": SIMPLE + "permissions:\n  contents: write\n",
            "trigger list item": replace_line("  pull_request:\n  push:\n    branches: [main]", "  - push\n  - release"),
            "step keys after a run block": SIMPLE + "        env: {A: b}\n        with: &x\n",
            "duplicate key in a step": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        uses: org/deploy@v1"),
            "runner list": replace_line("ubuntu-24.04", "[self-hosted, linux]"),
            "runner by expression": replace_line("ubuntu-24.04", "${{ matrix.os }}"),
            "reusable workflow": replace_line("    runs-on: ubuntu-24.04\n    steps:", "    uses: org/repo/.github/workflows/deploy.yml@main\n  other:\n    runs-on: ubuntu-24.04\n    steps:"),
            "no on": replace_line("on:\n  pull_request:\n  push:\n    branches: [main]\n", ""),
            "no jobs": SIMPLE.split("jobs:")[0],
        }

        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(workflow_rerun.find_shape_problems(text), [], text)


class JudgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld({"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]})
        self.addCleanup(self.world.close)
        patcher = mock.patch.dict(os.environ, self.world.environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def push_files(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            (self.world.original / name).parent.mkdir(parents=True, exist_ok=True)
            (self.world.original / name).write_text(text, encoding="utf-8")
        self.world.git(self.world.original, "add", "-A")
        self.world.git(self.world.original, "commit", "-q", "-m", "Chore: workflows")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        return self.world.git(self.world.original, "rev-parse", "HEAD")

    def record_run(self, head: str, path: str = CHECKS_FILE, event: str = "push") -> None:
        run = {"id": int(RUN_ID), "run_attempt": 1, "head_sha": head, "path": path, "event": event}

        self.world.update_state(runs={RUN_ID: run})

    def open_task(self, base: str = BASE) -> str:
        worktree = self.world.add_worktree("task-a")
        head = self.world.commit_file(worktree, "a.txt", "a\n", "Feat: add a")

        self.world.open_pull_request(1, "task-a", worktree)
        state = self.world.load_state()
        state["pulls"]["1"]["base"] = base
        self.world.save_state(state)
        return head

    def judge(self) -> Any:
        """A workflow_rerun.RerunJudgment; the script is loaded at run time, so its type is not known statically."""
        return workflow_rerun.judge_rerun(RUN_ID, self.world.original, time.monotonic() + JUDGE_SECONDS)

    def test_allows_a_run_of_a_repository_whose_workflows_all_fit(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, ".github/workflows/lint.yaml": SIMPLE})
        self.record_run(head)
        judgment = self.judge()

        self.assertTrue(judgment.allowed, judgment.reasons)

    def test_refuses_when_another_workflow_of_the_repository_does_not_fit(self) -> None:
        deploy = replace_line("  contents: read", "  contents: write")
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, ".github/workflows/deploy.yml": deploy})
        self.record_run(head)
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn("deploy.yml", " ".join(judgment.reasons))

    def test_refuses_when_the_run_file_differs_from_the_default_branch(self) -> None:
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        worktree = self.world.add_worktree("task-a")
        head = self.world.commit_file(worktree, CHECKS_FILE, SIMPLE, "Chore: change the check")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        self.record_run(head)
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn("differs", " ".join(judgment.reasons))

    def test_refuses_a_run_whose_file_is_not_on_the_default_branch(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(head, ".github/workflows/gone.yml")
        self.assertFalse(self.judge().allowed)

    def test_refuses_more_workflow_files_than_it_reads(self) -> None:
        files = {f".github/workflows/w{index}.yml": SIMPLE for index in range(workflow_rerun.MAX_WORKFLOW_FILES)}
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, **files})
        self.record_run(head)
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn("more than", " ".join(judgment.reasons))

    def test_allows_a_pull_request_run_whose_file_has_not_changed_on_the_base_since_it_branched(self) -> None:
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(self.open_task(), event="pull_request")
        judgment = self.judge()

        self.assertTrue(judgment.allowed, judgment.reasons)

    def test_refuses_a_pull_request_run_whose_merge_may_have_held_another_file(self) -> None:
        """The base changed the file after the head branched off and changed it back, so the merge may have run either."""
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        head = self.open_task()
        self.push_files({CHECKS_FILE: REAL_WORKFLOW + "# changed\n"})
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(head, event="pull_request")
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn("after the run's commit branched off", " ".join(judgment.reasons))

    def test_refuses_a_pull_request_run_into_another_branch(self) -> None:
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(self.open_task("release"), event="pull_request")
        self.assertFalse(self.judge().allowed)

    def test_refuses_where_a_runner_of_the_repository_s_own_may_take_the_jobs(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(head)

        for state in ({"selfHostedRunners": 1}, {"ownerType": "Organization"}):
            with self.subTest(state):
                self.world.update_state(**{"selfHostedRunners": 0, "ownerType": "User", **state})
                self.assertFalse(self.judge().allowed)

    def test_refuses_an_entry_of_the_workflow_listing_it_does_not_know(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        listing = [{"path": CHECKS_FILE, "type": "file"}, None]
        real_read = workflow_rerun._read_api

        self.record_run(head)
        with mock.patch.object(
            workflow_rerun,
            "_read_api",
            side_effect=lambda path, cwd, deadline: listing if path.endswith(f"workflows?ref={head}") else real_read(path, cwd, deadline),
        ):
            judgment = self.judge()
        self.assertFalse(judgment.allowed)

    def test_refuses_when_github_cannot_be_read(self) -> None:
        self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn("could not read", judgment.reasons[0])

    def test_refuses_without_raising_when_gh_is_missing_or_time_is_up(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW})
        self.record_run(head)
        with mock.patch.dict(os.environ, {"PATH": str(Path(self.world.root) / "nothing")}):
            self.assertFalse(self.judge().allowed)
        self.assertFalse(workflow_rerun.judge_rerun(RUN_ID, self.world.original, time.monotonic()).allowed)


if __name__ == "__main__":
    unittest.main()
