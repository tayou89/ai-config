#!/usr/bin/env python3
"""Tests for scripts/workflow_rerun.py: the workflow shapes it accepts, and its judgment against the gh stand-in."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, REPOSITORY_ROOT, WorkflowWorld, load_script

workflow_rerun = load_script("workflow_rerun")
shell_command = load_script("shell_command")

CHECKS_FILE = ".github/workflows/checks.yml"
REAL_WORKFLOW = (REPOSITORY_ROOT / CHECKS_FILE).read_text(encoding="utf-8")
RUN_ID = "100"
JOB_ID = "200"
OTHER_RUN_ID = "300"
RERUN_LINE = f"gh run rerun {RUN_ID}"
OWN_REPOSITORY = "owner/repo"
OWN_REPOSITORY_PATH = f"repos/{OWN_REPOSITORY}/"
NOT_OWNED = "does not own"
NOT_OWNED_BY_LOGIN = "the account gh is signed in to does not own"
NOT_PICKED = "but the origin remote is owner/repo"
UNREAD_NAME = "does not read as OWNER/REPO"
OTHER_PATH = "a path other than the one PATH finds it at"
OTHER_GH = "not the one this check finds on PATH"
OWN_ORIGIN = "https://github.com/owner/repo.git"
API_READ_KINDS = (
    "/actions/runs/",
    "/actions/jobs/",
    "/actions/runners",
    "/git/ref/heads/",
    "/contents/",
    "/commits?sha=",
    "/compare/",
    "/pulls",
)
HIDDEN_WORD = "hidden-word"
NOT_PLAIN = "more than one re-run in plain words"
UNREAD_OPTION = "option this check does not read"
REPEATS = "repeats"
GITHUB_READ_SECONDS_LEFT = 1
SLOW_ANSWER_SECONDS = 3
JUDGE_SECONDS = 30.0
TEST_CLOCK_START_SECONDS = 1000.0
GITHUB_READ_FAILED = "could not read the workflows on GitHub: gh api "
GITHUB_TIME_RAN_OUT = "could not read the workflows on GitHub: the time for reading GitHub ran out"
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


DEPLOY = """on:
  push:
    branches: [main]
    paths:
      - "site/**"
  workflow_dispatch:
permissions: {}
concurrency:
  group: pages
  cancel-in-progress: false
jobs:
  deploy:
    if: ${{ github.ref == 'refs/heads/main' }}
    runs-on: ubuntu-latest
    permissions:
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    env:
      KEY: ${{ secrets.DEPLOY_KEY }}
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/deploy-pages@v5
"""
DEPLOY_FILE = ".github/workflows/pages.yml"


class JudgeClock:
    """Stands in for the judge's time module: its monotonic clock moves only when a test moves it, so the time the
    reads before a slow one take on a slow computer never uses up the judgment's shared time and decides which limit a
    test reaches (GitHub checks of pull requests #219, #221, #224, and #228 and of main, 2026-12-26 and 12-27).
    subprocess keeps the real clock, so a read longer than the time left is still cut off in real time. It starts at a
    fixed number, as SleepClock in test_pr_merge.py does."""

    def __init__(self) -> None:
        self.now = TEST_CLOCK_START_SECONDS

    def monotonic(self) -> float:
        return self.now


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
            "schedule": replace_line("  pull_request:", "  schedule:\n    - cron: '0 3 * * *'"),
            "schedule alone": replace_line(
                "on:\n  pull_request:\n  push:\n    branches: [main]",
                "on:\n  schedule:\n    - cron: '0 3 * * *'\n  workflow_dispatch:",
            ),
            "mac and windows": replace_line("ubuntu-24.04", "macos-15") + "  win:\n    runs-on: windows-2025\n",
            "comment after a value": replace_line("ubuntu-24.04", "ubuntu-24.04 # the default"),
            "permissions none": replace_line("  contents: read", "  contents: none"),
            "two steps with the same keys": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5"),
            "job permissions read": replace_line("    runs-on: ubuntu-24.04", "    permissions:\n      checks: read\n    runs-on: ubuntu-24.04"),
            "checkout without the token": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        with:\n          persist-credentials: false"),
            "token kept out after another option": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        with:\n          fetch-depth: 0\n          persist-credentials: false"),
            "backslash in a plain value": replace_line("      - run: |\n          echo {a: 1} &anchor", "      - run: echo a\\b"),
            "backslash in a single-quoted value": replace_line("      - run: |\n          echo {a: 1} &anchor", "      - run: 'echo a\\b'"),
            "quotes and a backslash inside a plain value": replace_line("      - run: |\n          echo {a: 1} &anchor", "      - run: echo \"a\" 'b' \\c"),
            "closed double-quoted value": replace_line("      - run: |\n          echo {a: 1} &anchor", '      - run: "echo a"'),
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
            "escape in a nested list": replace_line("    runs-on: ubuntu-24.04", '    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          - - "${{ v\\x61rs.X }}"'),
            "escape in a widely nested list": replace_line("    runs-on: ubuntu-24.04", '    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          -  -   - "\\x61"'),
            "tag in a nested list": replace_line("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          - - !!str x"),
            "escaped key value in a nested list": replace_line("    runs-on: ubuntu-24.04", '    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          - - y: "\\x61"'),
            "flow list in a nested list": replace_line("    runs-on: ubuntu-24.04", '    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          - - ["\\x61"]'),
            "run block in a nested list": replace_line("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        x:\n          - - run: |\n              go()"),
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
            "token kept with a comment": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        with:\n          persist-credentials: false # keep"),
            "token kept outside with": replace_line("    runs-on: ubuntu-24.04", "    persist-credentials: false\n    runs-on: ubuntu-24.04"),
            "token kept in": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        with:\n          persist-credentials: true"),
            "token kept out in quotes": replace_line("      - uses: actions/checkout@v4", "      - uses: actions/checkout@v4\n        with:\n          persist-credentials: 'false'"),
            "tagged value": replace_line("      - run: |\n          echo {a: 1} &anchor", '      - run: !!str "echo"'),
            "local tag": replace_line("  contents: read", "  contents: !level read"),
            "tag in a flow sequence": replace_line("    runs-on: ubuntu-24.04", "    runs-on: [!!str ubuntu-24.04]"),
            "trigger list at the top level": replace_line("on:\n  pull_request:\n  push:\n    branches: [main]", "on:\n- pull_request_target"),
            "line separator ending permissions early": replace_line("  contents: read", "  contents: read #\x0crun: |\n  pull-requests: write"),
            "anchor with a dot": replace_line("    runs-on: ubuntu-24.04", "    env: &.j\n      A: b\n    runs-on: ubuntu-24.04"),
            "alias with a dot": replace_line("    runs-on: ubuntu-24.04", "    env: *.j\n    runs-on: ubuntu-24.04"),
            "anchor with a letter outside ASCII": replace_line("    runs-on: ubuntu-24.04", "    env: &잡\n      A: b\n    runs-on: ubuntu-24.04"),
            "escape behind an unread list key": replace_line("    runs-on: ubuntu-24.04", '    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        include:\n          - a/b: "${{ secr\\u0065ts.X }}"'),
            "double-quoted value over two lines": replace_line("      - run: |\n          echo {a: 1} &anchor", '      - run: "echo\n          \\x41"'),
            "double-quoted value with an escape on a continued line": replace_line("      - run: |\n          echo {a: 1} &anchor", '      - run: "echo a\n          b"'),
            "single-quoted value over two lines": replace_line("      - run: |\n          echo {a: 1} &anchor", "      - run: 'echo\n          a'"),
        }

        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(workflow_rerun.find_shape_problems(text), [], text)


class StartShapeTest(unittest.TestCase):
    """Another workflow than the run's own is read only for whether a re-run may start it."""

    def test_files_that_start_only_on_their_own_triggers_pass(self) -> None:
        cases = {
            "deploy on push": DEPLOY,
            "simple": SIMPLE,
            "flow trigger list": "on: [push, workflow_dispatch]\njobs:\n  a:\n    runs-on: self-hosted\n",
            "empty flow mapping after a comment": DEPLOY.replace("permissions: {}", "permissions: {} # none"),
        }

        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(workflow_rerun.find_start_problems(text), [])

    def test_files_a_rerun_may_start_or_it_cannot_read_are_refused(self) -> None:
        on_push = "on:\n  push:\n"
        cases = {
            "follows a workflow": DEPLOY.replace("  workflow_dispatch:", "  workflow_run:\n    workflows: [checks]"),
            "check run": DEPLOY.replace("  workflow_dispatch:", "  check_run:"),
            "check suite in a flow list": "on: [push, check_suite]\njobs:\n",
            "called workflow": DEPLOY.replace("  workflow_dispatch:", "  workflow_call:"),
            "trigger in a flow mapping": "on: {workflow_run: {}}\njobs:\n",
            "flow mapping with content": DEPLOY.replace("permissions: {}", "permissions: {on: workflow_run}"),
            "empty flow mapping with an anchor": DEPLOY.replace("permissions: {}", "permissions: &none {}"),
            "trigger by alias": "x: &start\n  workflow_run:\non: *start\njobs:\n",
            "merge key": "<<: {}\n" + on_push,
            "quoted on": '"on":\n  workflow_run:\n' + on_push,
            "on written twice": on_push + "on:\n  workflow_run:\n",
            "no on": "jobs:\n  a:\n    runs-on: ubuntu-latest\n",
            "tab": on_push.replace("  push:", "\tpush:"),
            "tagged on": "on: !!str push\n",
            "multi-line value outside run": DEPLOY.replace("permissions: {}", "description: |\n  on: push"),
            "nothing under on": "on:\njobs:\n  a:\n    runs-on: ubuntu-latest\n",
            "a value and lines under on": "on: push\n  - check_suite\njobs:\n",
            "empty flow mapping as a top-level list item": "on: push\n- {}\njobs:\n",
        }

        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(workflow_rerun.find_start_problems(text), [], text)

    def test_each_new_line_rule_refuses_on_its_own(self) -> None:
        """Each case passes every other check, so only the named rule refuses it (second review, 2026-12-31)."""
        follower = "on:\n  push:\n  check_suite:\njobs:\n"
        cases = {
            "trigger list at the top level": ("on: push\n- check_suite\njobs:\n", "a list at the top level"),
            "unread key in a list item": ("on: push\njobs:\n  a:\n    steps:\n      - a b: c\n", "a key it does not read"),
            "line separator in a comment": (follower.replace("  push:", "  push: #\u2028env:"), "line-separator"),
            "form feed in a comment": (follower.replace("  push:", "  push: #\x0cenv:"), "line-separator"),
            "next line mark in a comment": (follower.replace("  push:", "  push: #\x85env:"), "line-separator"),
        }

        for name, (text, reason) in cases.items():
            with self.subTest(name):
                self.assertIn(reason, " ".join(workflow_rerun.find_start_problems(text)))


class WorldTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld({"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]})
        self.addCleanup(self.world.close)
        self.clock = JudgeClock()
        environment = mock.patch.dict(os.environ, self.world.environment)
        clock = mock.patch.object(workflow_rerun, "time", self.clock)

        environment.start()
        self.addCleanup(environment.stop)
        clock.start()
        self.addCleanup(clock.stop)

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


class JudgeTest(WorldTestCase):
    def judge(self) -> Any:
        """A workflow_rerun.RerunJudgment; the script is loaded at run time, so its type is not known statically."""
        return workflow_rerun.judge_rerun(RUN_ID, self.world.original, TEST_CLOCK_START_SECONDS + JUDGE_SECONDS)

    def test_allows_a_run_of_a_repository_whose_workflows_all_fit(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, ".github/workflows/lint.yaml": SIMPLE})
        self.record_run(head)
        judgment = self.judge()

        self.assertTrue(judgment.allowed, judgment.reasons)

    def test_allows_a_run_beside_a_workflow_that_deploys_only_on_its_own_triggers(self) -> None:
        """A re-run repeats only its own run, so a deploy that starts on a push stays out of it (personal-website,
        2026-12-31)."""
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, DEPLOY_FILE: DEPLOY})
        self.record_run(head)
        judgment = self.judge()

        self.assertTrue(judgment.allowed, judgment.reasons)

    def test_refuses_beside_a_workflow_a_rerun_may_start(self) -> None:
        follower = DEPLOY.replace("  workflow_dispatch:", "  workflow_run:\n    workflows: [checks]")
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, DEPLOY_FILE: follower})
        self.record_run(head)
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn(f"{DEPLOY_FILE}: it starts on workflow_run", judgment.reasons)

    def test_refuses_a_rerun_of_the_deploying_workflow_itself(self) -> None:
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, DEPLOY_FILE: DEPLOY})
        self.record_run(head, DEPLOY_FILE)
        judgment = self.judge()

        self.assertFalse(judgment.allowed)
        self.assertIn(f"{DEPLOY_FILE}: it mentions environment", judgment.reasons)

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
            side_effect=lambda path, github: (
                listing if path.endswith(f"workflows?ref={head}") else real_read(path, github)
            ),
        ):
            judgment = self.judge()
        self.assertFalse(judgment.allowed)
        self.assertIn("something other than an object", " ".join(judgment.reasons))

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
        self.assertFalse(workflow_rerun.judge_rerun(RUN_ID, self.world.original, TEST_CLOCK_START_SECONDS).allowed)


class CommandTest(WorldTestCase):
    def setUp(self) -> None:
        super().setUp()
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW})

        self.record_run(head)
        self.world.update_state(jobs={JOB_ID: {"id": int(JOB_ID), "run_id": int(RUN_ID)}})
        self.point_origin_at(OWN_ORIGIN)

    def point_origin_at(self, address: str) -> None:
        """The origin the judge reads names `address`, while pushes still go to the world's local stand-in."""
        stand_in = self.world.git(self.world.original, "remote", "get-url", "--push", "origin")

        self.world.git(self.world.original, "remote", "set-url", "origin", address)
        self.world.git(self.world.original, "remote", "set-url", "--push", "origin", stand_in)

    def expand(self, line: str) -> list[Any]:
        return shell_command.expand_shell_command(line, str(self.world.original), self.world.home / ".claude")

    def judge_line(self, line: str, environment: dict[str, str] | None = None) -> list[Any]:
        """Judged in the environment the test runs in, as the guards pass theirs, with `environment` added."""
        return workflow_rerun.judge_rerun_calls(line, self.expand(line), {**os.environ, **(environment or {})})

    def test_allows_a_rerun_beside_a_workflow_that_deploys_only_on_its_own_triggers(self) -> None:
        """The guards' own path for personal-website's case of 2026-12-31: a check re-run beside a Pages deploy."""
        head = self.push_files({CHECKS_FILE: REAL_WORKFLOW, DEPLOY_FILE: DEPLOY})

        self.record_run(head)
        self.assert_allowed(RERUN_LINE)

    def assert_allowed(self, line: str) -> None:
        judgments = self.judge_line(line)

        self.assertEqual(len(judgments), 1)
        self.assertTrue(judgments[0].judgment.allowed, judgments[0].judgment.reasons)

    def list_api_paths(self) -> list[str]:
        return [call[1] for call in self.world.list_gh_calls() if call[:1] == ["api"]]

    def assert_refused(self, line: str, reason: str, environment: dict[str, str] | None = None) -> None:
        judgments = [item.judgment for item in self.judge_line(line, environment)]
        reasons = " ".join(text for judgment in judgments for text in judgment.reasons)

        self.assertTrue(judgments)
        self.assertFalse(any(judgment.allowed for judgment in judgments), reasons)
        self.assertIn(reason, reasons)

    @contextlib.contextmanager
    def move_clock_on_api_reads(self, elapsed_seconds: float) -> Iterator[None]:
        """Moves the judge's clock when a read of GitHub's API starts, so the reads before it keep the guard's whole
        time whatever they take, and that read gets exactly the time the test leaves it."""
        real_read = workflow_rerun._read_api

        def read_api(path: str, github: Any) -> Any:
            self.clock.now = TEST_CLOCK_START_SECONDS + elapsed_seconds
            return real_read(path, github)

        with mock.patch.object(workflow_rerun, "_read_api", read_api):
            yield

    def test_allows_a_rerun_by_run_or_job_in_a_safe_repository(self) -> None:
        lines = [
            RERUN_LINE,
            f"gh run rerun --job {JOB_ID}",
            f"  {RERUN_LINE} --failed -d ",
            f"gh run rerun -j {JOB_ID}",
            f"gh run rerun {OTHER_RUN_ID} --job {JOB_ID}",
        ]

        for line in lines:
            with self.subTest(line=line):
                judgments = self.judge_line(line)

                self.assertEqual(len(judgments), 1)
                self.assertTrue(judgments[0].judgment.allowed, judgments[0].judgment.reasons)

    def test_allows_a_rerun_after_one_folder_change_to_its_checkout(self) -> None:
        """A script's working-folder setting writes `cd '<folder>' && ` before the line (git-asks report, 2026-12-27);
        the checkout check then reads that folder (user decision, 2026-12-22)."""
        lines = [
            f"cd {self.world.original} && {RERUN_LINE}",
            f"cd '{self.world.original}' && {RERUN_LINE} --failed",
            f"  cd {self.world.original}/  &&  {RERUN_LINE}",
        ]

        for line in lines:
            with self.subTest(line=line):
                self.assert_allowed(line)

    def test_reads_github_from_the_repository_server(self) -> None:
        self.judge_line(RERUN_LINE)
        api_calls = [call for call in self.world.list_gh_calls() if call[:1] == ["api"]]

        self.assertTrue(api_calls)
        self.assertTrue(all(call[2:4] == ["--hostname", "github.com"] for call in api_calls), api_calls)

    def test_refuses_a_repository_on_another_server(self) -> None:
        self.world.update_state(repositoryUrl="https://example.invalid/owner/repo")

        self.assert_refused(RERUN_LINE, "not github.com")

    def test_refuses_a_line_that_is_more_than_the_rerun_itself(self) -> None:
        """Each of these can change how often, as whom, or where gh runs (outside and checklist reviews, 2026-12-01)."""
        lines = [
            f"{RERUN_LINE} -R https://github.com/owner/repo",
            f"cd {self.world.original}; {RERUN_LINE}",
            f"cd {self.world.original} || {RERUN_LINE}",
            f'cd "{self.world.original}" && {RERUN_LINE}',
            f"cd -P {self.world.original} && {RERUN_LINE}",
            f"cd {os.path.basename(self.world.original)} && {RERUN_LINE}",
            f"cd {self.world.original}/missing && {RERUN_LINE}",
            f"cd {self.world.original}/.git/.. && {RERUN_LINE}",
            f"cd {self.world.original} && cd {self.world.original} && {RERUN_LINE}",
            f"cd {self.world.original} && {RERUN_LINE} | tail -1",
            f"GH_REPO=someone/else {RERUN_LINE}",
            f"export PATH=/tmp/elsewhere:$PATH; {RERUN_LINE}",
            f"export GIT_DIR=/tmp/elsewhere; {RERUN_LINE}",
            f"gh repo set-default someone/else && {RERUN_LINE}",
            f"{RERUN_LINE}; {RERUN_LINE}",
            f"while true; do {RERUN_LINE}; done",
            f"watch -n 2 {RERUN_LINE}",
            f"sudo -u other {RERUN_LINE}",
            f"env -i {RERUN_LINE}",
            "gh run rerun $RUN_NUMBER_FROM_ELSEWHERE",
            f"gh run rerun $'{RUN_ID}\\n'",
            f"{RERUN_LINE}\n",
        ]

        for line in lines:
            with self.subTest(line=line):
                self.assert_refused(line, NOT_PLAIN)

    def test_refuses_words_it_cannot_tie_to_one_run(self) -> None:
        cases = {
            "gh run rerun": "names no run",
            f"gh run rerun --job={JOB_ID}": UNREAD_OPTION,
            f"{RERUN_LINE} -R{OWN_REPOSITORY}": UNREAD_OPTION,
            f"{RERUN_LINE} --repo elsewhere": UNREAD_NAME,
            f"{RERUN_LINE} -R elsewhere": UNREAD_NAME,
            f"{RERUN_LINE} -R": "no value",
            f"{RERUN_LINE} --failed --failed": REPEATS,
            f"{RERUN_LINE} --debug -d": REPEATS,
            f"{RERUN_LINE} {RUN_ID}": REPEATS,
            f"{RERUN_LINE} --job": "no value",
            "gh run rerun first": "not a number",
            "gh run rerun 0100": "not a number",
            f"gh run rerun --job {OTHER_RUN_ID}": "could not read the run",
        }

        for line, reason in cases.items():
            with self.subTest(line=line):
                self.assert_refused(line, reason)

    def test_refuses_where_the_shell_would_run_other_words(self) -> None:
        """A session's alias or function can turn the line's words into others, which the expanded call shows."""
        calls = self.expand(f"{RERUN_LINE} --failed")
        judgments = workflow_rerun.judge_rerun_calls(RERUN_LINE, calls, dict(os.environ))

        self.assertIn("other words than the line's", " ".join(judgments[0].judgment.reasons))

    def test_refuses_where_the_environment_points_gh_at_another_repository(self) -> None:
        self.assert_refused(RERUN_LINE, "points gh at another repository", {"GH_REPO": "someone/else"})

    def test_refuses_a_checkout_that_asks_before_each_push(self) -> None:
        self.world.git(self.world.original, "config", "shellGuard.askBeforePush", "true")

        self.assert_refused(RERUN_LINE, "asks before each push")

    def test_refuses_when_the_time_for_reading_has_run_out(self) -> None:
        call = self.expand(RERUN_LINE)[0]
        reasons = workflow_rerun.judge_rerun_call(call, os.environ, TEST_CLOCK_START_SECONDS).reasons

        self.assertIn("ran out", " ".join(reasons))

    def test_refuses_without_reading_github_when_earlier_reads_leave_too_little_time(self) -> None:
        elapsed_seconds = workflow_rerun.GUARD_SECONDS - workflow_rerun.MIN_CALL_SECONDS / 2

        with self.move_clock_on_api_reads(elapsed_seconds):
            self.assert_refused(RERUN_LINE, GITHUB_TIME_RAN_OUT)
        self.assertEqual(self.list_api_paths(), [])

    def test_refuses_when_github_answers_too_slowly_for_the_guard(self) -> None:
        self.world.update_state(apiDelaySeconds=SLOW_ANSWER_SECONDS)
        with self.move_clock_on_api_reads(workflow_rerun.GUARD_SECONDS - GITHUB_READ_SECONDS_LEFT):
            judgments = [item.judgment for item in self.judge_line(RERUN_LINE)]
        reasons = [reason for judgment in judgments for reason in judgment.reasons]

        self.assertFalse(any(judgment.allowed for judgment in judgments), reasons)
        self.assertEqual(len(reasons), 1, reasons)
        self.assertTrue(reasons[0].startswith(GITHUB_READ_FAILED), reasons)
        self.assertIn("timed out", reasons[0])

    def test_a_failure_inside_the_judge_leaves_the_line_unjudged(self) -> None:
        with mock.patch.object(workflow_rerun, "_list_line_problems", side_effect=RuntimeError("broken")):
            self.assertEqual(self.judge_line(RERUN_LINE), [])

    def test_leaves_other_gh_calls_to_the_guards(self) -> None:
        self.assertEqual(self.judge_line("gh run cancel 1; gh run view 1; gh workflow run checks.yml"), [])

    def test_allows_the_folder_s_repository_by_name_and_names_it_in_every_read(self) -> None:
        """Every read names the repository gh picked, so a renamed repository's placeholder cannot point elsewhere
        (review of the plan, 2026-12-22); GitHub names do not depend on case."""
        lines = [
            RERUN_LINE,
            f"{RERUN_LINE} -R {OWN_REPOSITORY}",
            f"gh run rerun --repo={OWN_REPOSITORY} {RUN_ID}",
            f"{RERUN_LINE} --repo github.com/{OWN_REPOSITORY}",
            f"{RERUN_LINE} -R Owner/Repo",
        ]

        for line in lines:
            with self.subTest(line=line):
                self.assert_allowed(line)
        self.record_run(self.open_task(), event="pull_request")
        self.assert_allowed(f"gh run rerun --job {JOB_ID} -R {OWN_REPOSITORY}")
        paths = self.list_api_paths()
        read_kinds = {kind for path in paths for kind in API_READ_KINDS if kind in path}

        self.assertEqual(read_kinds, set(API_READ_KINDS), paths)
        self.assertTrue(all(f"{path}/".startswith(OWN_REPOSITORY_PATH) for path in paths), paths)

    def test_the_stand_in_answers_no_placeholder_on_a_named_server(self) -> None:
        """So a read that kept gh's placeholder, or names another server, fails here (code review, 2026-12-22)."""
        for path, host in (("repos/{owner}/{repo}", "github.com"), (f"repos/{OWN_REPOSITORY}", "example.invalid")):
            with self.subTest(path=path, host=host):
                command = ["gh", "api", path, "--hostname", host]
                result = subprocess.run(command, cwd=self.world.original, capture_output=True, text=True, check=False)

                self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_refuses_another_owner_s_repository_before_reading_github(self) -> None:
        self.assert_refused(f"{RERUN_LINE} -R someone/else", NOT_OWNED)
        self.assertEqual([call for call in self.world.list_gh_calls() if call[:1] in (["api"], ["repo"])], [])

    def test_refuses_names_it_does_not_tie_to_the_folder_s_repository(self) -> None:
        cases = {
            f"{RERUN_LINE} -R owner/other": NOT_PICKED,
            f"{RERUN_LINE} -R gitlab.com/{OWN_REPOSITORY}": UNREAD_NAME,
            f"{RERUN_LINE} -R www.github.com/{OWN_REPOSITORY}": UNREAD_NAME,
            f"{RERUN_LINE} -R {OWN_REPOSITORY}.git": UNREAD_NAME,
            f"{RERUN_LINE} -R owner/..": UNREAD_NAME,
            f"{RERUN_LINE} -R ./repo": UNREAD_NAME,
            f"{RERUN_LINE} -R {OWN_REPOSITORY} -R {OWN_REPOSITORY}": "more than once",
        }

        for line, reason in cases.items():
            with self.subTest(line=line):
                self.assert_refused(line, reason)
        self.assert_refused(
            f"{RERUN_LINE} -R {OWN_REPOSITORY}",
            "points gh at another repository",
            {"GH_HOST": "github.com"},
        )

    def test_refuses_a_named_repository_whose_checkout_asks_before_each_push(self) -> None:
        self.world.git(self.world.original, "config", "shellGuard.askBeforePush", "true")

        self.assert_refused(f"{RERUN_LINE} -R {OWN_REPOSITORY}", "asks before each push")

    def test_requires_gh_s_repository_to_be_the_origin_remote(self) -> None:
        """gh may pick another repository than the checkout's, whose deploy mark the judge reads (review of the plan,
        2026-12-22); a fork whose upstream is another owner's still judges its own origin."""
        cases = {
            OWN_ORIGIN: "",
            "git@github.com:Owner/repo.git": "",
            "git@github.com:owner/fork.git": "the origin remote is owner/fork",
            "https://github.com/someone/repo": "the origin remote is someone/repo",
            "https://gitlab.com/owner/repo.git": "is not a github.com repository: it is on gitlab.com",
            f"https://reader:{HIDDEN_WORD}@gitlab.com/owner/repo.git": "it is on gitlab.com",
        }

        self.world.git(self.world.original, "remote", "add", "upstream", "https://github.com/someone/else.git")
        for origin, reason in cases.items():
            with self.subTest(origin=origin):
                self.point_origin_at(origin)
                if reason:
                    self.assert_refused(RERUN_LINE, reason)
                    self.assertNotIn(HIDDEN_WORD, " ".join(self.judge_line(RERUN_LINE)[0].judgment.reasons))
                else:
                    self.assert_allowed(RERUN_LINE)

    def test_refuses_a_checkout_without_a_github_origin(self) -> None:
        """gh may pick another remote's repository, past the deploy mark of this checkout, when origin names none on
        GitHub (code review, 2026-12-22)."""
        cases = {
            str(self.world.remote): "is a local path",
            f"file://{self.world.remote}": "is a local path",
            "../elsewhere.git": "is a local path",
        }

        self.world.git(self.world.original, "remote", "add", "github", OWN_ORIGIN)
        for origin, reason in cases.items():
            with self.subTest(origin=origin):
                self.point_origin_at(origin)
                self.assert_refused(RERUN_LINE, reason)
        self.world.git(self.world.original, "remote", "remove", "origin")
        self.assert_refused(RERUN_LINE, "has no origin remote")

    def test_refuses_another_owner_s_origin_before_reading_github(self) -> None:
        self.point_origin_at("https://github.com/someone/repo.git")

        self.assert_refused(RERUN_LINE, f"the origin remote is someone/repo, which {NOT_OWNED_BY_LOGIN}")
        self.assertEqual([call for call in self.world.list_gh_calls() if call[:1] in (["api"], ["repo"])], [])

    def test_refuses_where_gh_reads_its_settings_from_the_call_s_folder(self) -> None:
        """A relative settings folder is read from the folder the line runs in, which the hook's own read may not share
        (reviews of the code, 2026-12-17 and 2026-12-22)."""
        for variable in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
            with self.subTest(variable=variable):
                self.assert_refused(RERUN_LINE, NOT_OWNED, {variable: "relative/gh"})

    def test_refuses_a_path_that_looks_in_the_call_s_folder_before_gh(self) -> None:
        for entry in ("relative-bin", ""):
            path = os.pathsep.join([entry, os.environ["PATH"]])

            with self.subTest(entry=entry), mock.patch.dict(os.environ, {"PATH": path}):
                self.assert_refused(RERUN_LINE, OTHER_GH)

    def test_refuses_where_gh_s_repository_belongs_to_another_owner(self) -> None:
        self.world.update_state(repositoryUrl="https://github.com/someone/repo")

        self.assert_refused(RERUN_LINE, "gh picks someone/repo, which the account gh is signed in to does not own")

    def test_judges_gh_called_by_the_path_path_finds_it_at(self) -> None:
        """A link on PATH and the file it links to both name the gh PATH finds; a link elsewhere could be swapped while
        the judge reads GitHub, and a line whose PATH finds another gh runs another program."""
        shim = Path(shutil.which("gh") or "")
        linked = Path(self.world.root) / "linked"
        elsewhere = Path(self.world.root) / "elsewhere"
        path = os.pathsep.join([str(linked), os.environ["PATH"]])

        for folder in (linked, elsewhere):
            folder.mkdir()
            (folder / "gh").symlink_to(shim)
        with mock.patch.dict(os.environ, {"PATH": path}):
            for program in (linked / "gh", shim):
                with self.subTest(program=program):
                    self.assert_allowed(f"{program} run rerun {RUN_ID}")
            self.assert_refused(f"{elsewhere / 'gh'} run rerun {RUN_ID}", OTHER_PATH)
            self.assert_refused(f"{linked}/../linked/gh run rerun {RUN_ID}", OTHER_PATH)
            self.assert_refused(RERUN_LINE, OTHER_GH, {"PATH": str(elsewhere)})


if __name__ == "__main__":
    unittest.main()
