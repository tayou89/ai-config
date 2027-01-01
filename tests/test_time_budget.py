"""Tests for tests/time_budget.py: a budget scales with the computer's speed, tolerates a slower moment, and still
fails work that became slower, on any computer; and every test file times its budgets through it."""

from __future__ import annotations

import ast
import unittest
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from unittest import mock

import time_budget

TESTS_DIRECTORY = Path(__file__).resolve().parent
HELPER_FILE = Path(time_budget.__file__).name
REFERENCE_RUNS_OF_WORK = 6
# A budget of half or twice what the work takes on any computer, as work and reference scale alike
TIGHT_SHARE = 0.5
LOOSE_SHARE = 2.0
BUDGET_SECONDS = 1.0
OVER_SECONDS = 2.5
SLOW_MOMENT_SECONDS = 4.0
FIT_SECONDS = 0.5
REFERENCE_SPEED = 1.0
SLOWER_CORE_FACTOR = 3.6
RUNNER_FACTOR = 3.0
SPEED_FACTORS = (1.0, 3.0, 20.0, 0.4)
CLOCKS = frozenset(
    {
        "clock_gettime",
        "clock_gettime_ns",
        "getrusage",
        "monotonic",
        "monotonic_ns",
        "perf_counter",
        "perf_counter_ns",
        "process_time",
        "process_time_ns",
        "thread_time",
        "thread_time_ns",
        "time",
        "time_ns",
        "times",
        "timeit",
    }
)
MEASURING_FUNCTIONS = frozenset(
    function.__name__
    for function in (
        time_budget.measure_processor_time,
        time_budget.measure_children_processor_time,
        time_budget.measure_reference_seconds,
    )
)
COMPARING_ASSERTIONS = frozenset({"assertGreater", "assertGreaterEqual", "assertLess", "assertLessEqual"})
TRUTH_ASSERTIONS = frozenset({"assertFalse", "assertTrue"})
ADDING_METHODS = frozenset({"add", "append", "extend", "insert"})
SELF_NAME = "self"
NAME_SEPARATOR = "."
ENCODING = "utf-8"
# Tests and their helpers that compare a clock with a waiting limit (that a timeout or a stop cut a wait short) or
# with another clock, where the wall clock is what they guard and a slower processor changes little
WAITING_LIMIT_TESTS = {
    ("test_check_commit.py", "ParallelTestsTest.test_a_file_past_its_limit_is_stopped_with_the_programs_it_started"): (
        "a 4 s stop against a 60 s limit"
    ),
    ("test_check_commit.py", "ParallelTestsTest.test_a_program_a_test_leaves_running_does_not_hold_the_run"): (
        "a program left running against a 60 s limit"
    ),
    ("test_command_deadline.py", "RunWithinTest.test_a_command_past_its_limit_is_stopped"): (
        "a 0.5 s limit against a 5 s limit"
    ),
    ("test_command_deadline.py", "RunWithinTest.test_a_limit_passed_during_sleep_ends_at_the_next_wait"): (
        "a skipped clock against a 5 s limit"
    ),
    ("test_hook_replay.py", "SandboxTest.test_a_hook_past_its_timeout_ends_with_what_it_started"): (
        "a 2 s timeout against a 30 s sleep, under a 20 s limit"
    ),
    ("test_install.py", "ClaudeShellSnapshotTest.test_a_process_the_snapshot_leaves_gets_no_lock_and_is_ended"): (
        "a process left running against a 10 s limit"
    ),
    ("test_install.py", "ClaudeShellSnapshotTest.test_a_snapshot_that_runs_too_long_is_not_checked_and_is_ended"): (
        "a 0.5 s timeout against a 10 s limit"
    ),
    ("test_install.py", "DeadlineTest.test_a_real_command_past_the_limit_counts_as_failed"): (
        "a 0.5 s limit against a 10 s limit"
    ),
    ("test_install.py", "ReadCommandTest.test_a_process_left_past_the_limit_is_ended"): (
        "a 1 s timeout against a 10 s limit"
    ),
    (
        "test_outside_review_run.py",
        "MaskedOutputTest.test_a_program_holding_the_output_open_fails_the_run_after_the_wait",
    ): "a 1 s wait against a 30 s limit",
    (
        "test_preloaded_python.py",
        "PreloadedPythonTest.test_a_timeout_holds_after_the_outputs_close_or_the_process_ends",
    ): "a 1 s timeout against a 10 s limit",
    ("test_pr_merge.py", "MergeTest.wait_for_gh_call"): "a deadline for a stand-in's call",
    ("test_remote_hosts.py", "OtherComputerTest.test_a_slow_lookup_counts_as_this_computer"): (
        "a slow lookup against a 5 s limit"
    ),
    ("test_shell_guard.py", "CommitWrapperHeadTest.wait_for_output"): "a deadline for a child's output",
    ("test_steady_clock.py", "SteadyClockTest.test_a_started_process_reads_the_fixture_clock"): "clock against clock",
    ("test_steady_clock.py", "SteadyClockTest.test_a_process_started_without_the_clock_keeps_the_computer_clock"): (
        "clock against clock"
    ),
    ("test_steady_clock.py", "SteadyClockTest.test_the_test_process_reads_the_clock_until_it_stops"): (
        "clock against clock"
    ),
}
OLD_BUDGET_SOURCE = """
from time import perf_counter as tick

def time_hook():
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    run_hook()
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before.ru_utime

def time_fastest():
    durations = []
    for _ in range(2):
        started = time.perf_counter()
        work()
        durations.append(time.perf_counter() - started)
    return min(durations)

class Budgets(unittest.TestCase):
    def setUp(self):
        self.started = time.monotonic()

    def test_wall(self):
        started = time.monotonic()
        work()
        self.assertLess(time.monotonic() - started, 1.0)

    def test_hook(self):
        seconds = time_hook()
        self.assertLess(seconds, 10)

    def test_fastest(self):
        self.assertLess(time_fastest(), 1.0)

    def test_renamed(self):
        start = tick()
        work()
        self.assertTrue(tick() - start < 1.0)

    def test_measurement(self):
        self.assertLess(time_budget.measure_processor_time(work).seconds, 1.0)

    def test_plain_assert(self):
        start = time.process_time_ns()
        work()
        assert time.process_time_ns() - start < 10**9

    def test_from_set_up(self):
        work()
        self.assertLess(time.monotonic() - self.started, 1.0)

    def test_in_lambda(self):
        check = lambda: self.assertLess(time.monotonic(), 1.0)
        check()
"""
OLD_BUDGET_FUNCTIONS = [
    "Budgets.test_wall",
    "Budgets.test_hook",
    "Budgets.test_fastest",
    "Budgets.test_renamed",
    "Budgets.test_measurement",
    "Budgets.test_plain_assert",
    "Budgets.test_from_set_up",
    "Budgets.test_in_lambda",
]
NEW_BUDGET_SOURCE = """
import datetime

class Budgets(unittest.TestCase):
    def test_budget(self):
        result = time_budget.run_within_processor_budget(self, work, 1.0)
        self.assertLess(len(result), 10)
        self.assertTrue(len(result) < 10)

    def test_unrelated_reading(self):
        moment = datetime.time(1)
        self.assertLess(self.clock.read_time(), 2)
"""


class ScaledBudgetTest(unittest.TestCase):
    def test_work_twice_its_budget_fails_on_every_computer(self) -> None:
        reference = min(time_budget.REFERENCE_SECONDS, time_budget.measure_reference_seconds())
        seconds = reference * REFERENCE_RUNS_OF_WORK * TIGHT_SHARE

        with self.assertRaises(AssertionError):
            time_budget.run_within_processor_budget(self, _run_reference_work, seconds)

    def test_work_half_its_budget_passes_on_every_computer(self) -> None:
        reference = max(time_budget.REFERENCE_SECONDS, time_budget.measure_reference_seconds())
        seconds = reference * REFERENCE_RUNS_OF_WORK * LOOSE_SHARE
        result = time_budget.run_within_processor_budget(self, _run_reference_work, seconds)

        self.assertEqual(result, REFERENCE_RUNS_OF_WORK)

    def test_a_slower_computer_stretches_the_budget(self) -> None:
        result = _run_with_factors(self, [OVER_SECONDS], [RUNNER_FACTOR, RUNNER_FACTOR])

        self.assertEqual(result, OVER_SECONDS)

    def test_a_slower_reading_after_the_work_alone_does_not_stretch_the_budget(self) -> None:
        """Work on a faster core with the reference after it on a slower one, as on a computer of mixed cores."""
        factors = [REFERENCE_SPEED, SLOWER_CORE_FACTOR, REFERENCE_SPEED, SLOWER_CORE_FACTOR]

        with self.assertRaises(AssertionError):
            _run_with_factors(self, [OVER_SECONDS] * time_budget.ATTEMPTS, factors)

    def test_a_slower_moment_passes_on_a_later_attempt(self) -> None:
        result = _run_with_factors(self, [SLOW_MOMENT_SECONDS, FIT_SECONDS], [REFERENCE_SPEED] * 2)

        self.assertEqual(result, FIT_SECONDS)

    def test_overrunning_every_attempt_fails_with_each_attempt_named(self) -> None:
        measurements = [SLOW_MOMENT_SECONDS] * time_budget.ATTEMPTS

        with self.assertRaises(AssertionError) as raised:
            _run_with_factors(self, measurements, [REFERENCE_SPEED] * (time_budget.ATTEMPTS + 1))
        self.assertEqual(str(raised.exception).count(" against "), time_budget.ATTEMPTS)

    @mock.patch.object(time_budget, "measure_speed_factor", return_value=REFERENCE_SPEED)
    def test_an_attempt_past_every_factor_fails_at_once(self, _: mock.Mock) -> None:
        past = BUDGET_SECONDS * time_budget.SLOWEST_FACTOR
        measure = mock.Mock(return_value=time_budget.Measurement(past, past))

        with self.assertRaises(AssertionError):
            time_budget.run_within_budget(self, measure, BUDGET_SECONDS)
        self.assertEqual(measure.call_count, 1)

    def test_speed_factor_stays_between_one_and_the_slowest(self) -> None:
        for factor in SPEED_FACTORS:
            with self.subTest(factor=factor):
                seconds = time_budget.REFERENCE_SECONDS * factor

                with mock.patch.object(time_budget, "measure_reference_seconds", return_value=seconds):
                    measured = time_budget.measure_speed_factor()
                self.assertEqual(measured, min(max(factor, 1.0), time_budget.SLOWEST_FACTOR))


class BudgetClockTest(unittest.TestCase):
    def test_budget_tests_time_through_the_shared_helper(self) -> None:
        found = [
            finding
            for path in sorted(TESTS_DIRECTORY.glob("*.py"))
            if path.name != HELPER_FILE
            for finding in _list_clock_comparisons(path.name, path.read_text(encoding=ENCODING))
            if finding[:2] not in WAITING_LIMIT_TESTS
        ]

        self.assertEqual(found, [], "time a budget with tests/time_budget.py, or list a waiting limit")

    def test_old_budget_forms_are_found(self) -> None:
        found = sorted({function for _, function, _ in _list_clock_comparisons("old.py", OLD_BUDGET_SOURCE)})

        self.assertEqual(found, sorted(OLD_BUDGET_FUNCTIONS))

    def test_budgets_through_the_helper_are_not_found(self) -> None:
        self.assertEqual(_list_clock_comparisons("new.py", NEW_BUDGET_SOURCE), [])

    def test_listed_waiting_limits_still_compare_a_clock(self) -> None:
        listed = {
            finding[:2]
            for file_name, _ in WAITING_LIMIT_TESTS
            for finding in _list_clock_comparisons(file_name, (TESTS_DIRECTORY / file_name).read_text(ENCODING))
        }

        self.assertEqual(listed, set(WAITING_LIMIT_TESTS))


def _run_with_factors(test: unittest.TestCase, measurements: list[float], factors: list[float]) -> float:
    """Attempts that take the given seconds, with the speed factors read in the given order."""
    readings = iter(measurements)

    with mock.patch.object(time_budget, "measure_speed_factor", side_effect=factors):
        return time_budget.run_within_budget(test, partial(_next_measurement, readings), BUDGET_SECONDS)


def _run_reference_work() -> int:
    for _ in range(REFERENCE_RUNS_OF_WORK):
        time_budget.run_reference_workload()
    return REFERENCE_RUNS_OF_WORK


def _next_measurement(readings: Iterator[float]) -> time_budget.Measurement[float]:
    seconds = next(readings)

    return time_budget.Measurement(seconds, seconds)


def _list_clock_comparisons(file_name: str, source: str) -> list[tuple[str, str, int]]:
    """Each comparison an assertion makes on a clock reading: a clock or measuring call, also under another name, a
    name or attribute holding one, or a call of a function of the file that returns one; as the file, the function
    (Class.method) holding it, and the line."""
    tree = ast.parse(source)
    functions = _list_functions(tree.body, "")
    clocks = CLOCKS | MEASURING_FUNCTIONS | _find_clock_aliases(tree)
    timing = _find_timing_functions(functions, clocks)
    held = {name: _find_held_readings(function, clocks | timing) for name, function in functions}

    return [
        (file_name, name, line)
        for name, function in functions
        for line, expressions in _list_comparisons(function)
        if _has_clock_reading(expressions, clocks | timing, held[name] | _find_class_readings(name, held))
    ]


def _list_functions(body: list[ast.stmt], prefix: str) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function with its qualified name, as Class.method and outer.inner."""
    functions: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append((prefix + node.name, node))
            functions.extend(_list_functions(node.body, prefix + node.name + NAME_SEPARATOR))
        elif isinstance(node, ast.ClassDef):
            functions.extend(_list_functions(node.body, prefix + node.name + NAME_SEPARATOR))
    return functions


def _find_clock_aliases(tree: ast.Module) -> set[str]:
    """Names a clock goes by in this file: a renamed import, or a module name bound to the clock itself."""
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in CLOCKS
    }
    bound = {
        name
        for node in tree.body
        if isinstance(node, ast.Assign) and _read_last_name(node.value) in CLOCKS
        for target in node.targets
        for name in _list_assigned_names(target)
    }

    return imported | bound


def _find_timing_functions(
    functions: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]], clocks: frozenset[str] | set[str]
) -> set[str]:
    """The functions whose return value holds a clock reading, through each other until no more are found."""
    timing: set[str] = set()
    count = -1

    while count != len(timing):
        count = len(timing)
        timing |= {
            function.name
            for _, function in functions
            if any(
                isinstance(node, ast.Return)
                and node.value is not None
                and _has_clock_reading([node.value], clocks | timing, _find_held_readings(function, clocks | timing))
                for node in ast.walk(function)
            )
        }
    return timing


def _find_held_readings(
    function: ast.FunctionDef | ast.AsyncFunctionDef, clocks: frozenset[str] | set[str]
) -> set[str]:
    """The names and attributes (self.started) this function sets from a clock reading, or adds one to as a list's
    append does, through each other until no more are found."""
    sources = [(target, value) for node in ast.walk(function) for target, value in _list_settings(node)]
    held: set[str] = set()
    count = -1

    while count != len(held):
        count = len(held)
        held |= {
            name
            for target, values in sources
            if _has_clock_reading(values, clocks, held)
            for name in _list_assigned_names(target)
        }
    return held


def _list_settings(node: ast.AST) -> list[tuple[ast.expr, list[ast.expr]]]:
    """What a statement or expression sets, with the values it sets it from."""
    if isinstance(node, ast.Assign):
        return [(target, [node.value]) for target in node.targets]
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value is not None:
        return [(node.target, [node.value])]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ADDING_METHODS:
        return [(node.func.value, list(node.args))]
    else:
        return []


def _find_class_readings(name: str, held: dict[str, set[str]]) -> set[str]:
    """The attributes of self that any method of the function's class sets from a clock reading."""
    owner = _read_owner(name)

    return {
        reading
        for other, readings in held.items()
        if owner and _read_owner(other) == owner
        for reading in readings
        if reading.startswith(SELF_NAME + NAME_SEPARATOR)
    }


def _list_assigned_names(target: ast.expr) -> list[str]:
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _list_assigned_names(element)]
    elif isinstance(target, (ast.Starred, ast.Subscript)):
        return _list_assigned_names(target.value)
    else:
        return [_read_name(target)] if _read_name(target) else []


def _list_comparisons(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[int, list[ast.expr]]]:
    """The values each assertion in the function's own body compares, leaving functions defined inside it to their
    own entry; lambdas have none, so theirs count here."""
    comparisons: list[tuple[int, list[ast.expr]]] = []
    pending: list[ast.AST] = list(function.body)

    while pending:
        node = pending.pop()

        comparisons.extend(_read_comparison(node))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))
    return comparisons


def _read_comparison(node: ast.AST) -> list[tuple[int, list[ast.expr]]]:
    """A comparing assertion's arguments, or the comparison a truth assertion or an assert statement checks."""
    if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare):
        return [(node.lineno, [node.test])]
    elif isinstance(node, ast.Call) and _read_last_name(node.func) in COMPARING_ASSERTIONS:
        return [(node.lineno, [*node.args, *(keyword.value for keyword in node.keywords)])]
    elif (
        isinstance(node, ast.Call)
        and _read_last_name(node.func) in TRUTH_ASSERTIONS
        and node.args
        and isinstance(node.args[0], ast.Compare)
    ):
        return [(node.lineno, [node.args[0]])]
    else:
        return []


def _has_clock_reading(
    expressions: list[ast.expr], clocks: frozenset[str] | set[str], held: frozenset[str] | set[str]
) -> bool:
    return any(
        (isinstance(node, ast.Call) and _read_last_name(node.func) in clocks)
        or (isinstance(node, (ast.Name, ast.Attribute)) and _read_name(node) in held)
        for expression in expressions
        for node in ast.walk(expression)
    )


def _read_name(node: ast.AST) -> str:
    """A name or a dotted attribute of a name (self.started), or nothing for any other expression."""
    if isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Attribute) and _read_name(node.value):
        return _read_name(node.value) + NAME_SEPARATOR + node.attr
    else:
        return ""


def _read_last_name(node: ast.AST) -> str:
    """The last part of a dotted name (monotonic of time.monotonic)."""
    return _read_name(node).rpartition(NAME_SEPARATOR)[2]


def _read_owner(name: str) -> str:
    """The class or function a qualified name is defined in (Class of Class.method)."""
    return name.rpartition(NAME_SEPARATOR)[0]


if __name__ == "__main__":
    unittest.main()
