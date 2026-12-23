"""Processor-time budgets that hold on computers of any speed and fail when the code under test became slower.

A budget is the number of seconds the work may take on the reference computer below, with the Python the pull-request
check runs. Work within the written budget passes at once; work past it passes only within the budget scaled by how
many times as long as on the reference computer a fixed reference workload took, read just before and just after the
work, the smaller of the two, never below the written budget. GitHub's Mac runner ran the same tests 2 to 3.2 times
as long as the reference computer, and its speed changed by about 1.6 times between runs of the same code an hour
apart (2026-12-23), so a budget in fixed seconds failed only in its slower runs. An attempt past the scaled budget
measures again, up to ATTEMPTS times, and the check fails only when every attempt ran over, as Python's timeit takes
the fastest of its repeats: a busy moment passes on a later attempt, while code that became slower runs over on each
one. An attempt past what the largest factor allows fails at once. Work whose first run costs more than later ones,
as one that fills a cache, passes on a later attempt, so time such a first run on its own.

Measure every budget through this module: test_time_budget.py fails a test file whose assertion compares a clock
reading, or a measurement of this module, outside it. Write a budget as the seconds the work takes on the reference
computer, with the Python the check runs, times the headroom the test allows; elsewhere divide the seconds measured
by the factor `python3 tests/time_budget.py` prints there.
"""

from __future__ import annotations

import resource
import time
import unittest
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Generic, TypeVar

_Result = TypeVar("_Result")

# Apple M5 Max, /usr/bin/python3 3.9.6 (what the pull-request check runs), 2026-12-23: the median of 40 measurements,
# each the faster of two runs, read twice (0.0545 and 0.0574 seconds)
REFERENCE_SECONDS = 0.055
ATTEMPTS = 3
# Above the slowest seen (the runner at 3.2 times, the reference computer's slower cores at 3.6 times), so a faster
# core running the work while slower ones run the reference cannot stretch a budget further than this
SLOWEST_FACTOR = 5.0
_REFERENCE_LOOPS = 450_000
_REFERENCE_KEYS = 997
_REFERENCE_RUNS = 2
_PAST_EVERY_FACTOR_NOTE = " (past every speed factor, so not measured again)"


@dataclass(frozen=True)
class Measurement(Generic[_Result]):
    result: _Result
    seconds: float
    detail: str = ""


def measure_processor_time(work: Callable[[], _Result]) -> Measurement[_Result]:
    """The processor time of this process alone, so other processes' load does not count."""
    start = time.process_time()
    result = work()

    return Measurement(result, time.process_time() - start)


def measure_children_processor_time(work: Callable[[], _Result]) -> Measurement[_Result]:
    """The processor time of the programs the work started and waited for, as for a hook run as its own process."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = work()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)

    return Measurement(result, (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime))


def run_within_processor_budget(test: unittest.TestCase, work: Callable[[], _Result], seconds: float) -> _Result:
    """The work's result once its own processor time kept within the budget (run_within_budget)."""
    return run_within_budget(test, partial(measure_processor_time, work), seconds)


def run_within_budget(test: unittest.TestCase, measure: Callable[[], Measurement[_Result]], seconds: float) -> _Result:
    """The result of the first attempt within the written budget, or within it scaled by the smaller of the speed
    factors read just before and just after that attempt; fails the test when none did. Each attempt runs the
    measurement again, so it starts from the same state each time, as a fresh folder or a fresh output."""
    overruns: list[str] = []
    factor_before = measure_speed_factor()
    is_past_every_factor = False

    while len(overruns) < ATTEMPTS and not is_past_every_factor:
        measurement = measure()

        if measurement.seconds < seconds:
            return measurement.result
        else:
            factor_after = measure_speed_factor()
            factor = min(factor_before, factor_after)

            if measurement.seconds < seconds * factor:
                return measurement.result
            else:
                overruns.append(_describe_overrun(measurement, seconds, factor))
                is_past_every_factor = measurement.seconds >= seconds * SLOWEST_FACTOR
                factor_before = factor_after
    raise test.failureException(
        f"over the time budget{_PAST_EVERY_FACTOR_NOTE if is_past_every_factor else ''}: {'; '.join(overruns)}"
    )


def measure_speed_factor() -> float:
    """How many times as long as on the reference computer the reference workload takes here now, from 1 to
    SLOWEST_FACTOR."""
    return min(max(measure_reference_seconds() / REFERENCE_SECONDS, 1.0), SLOWEST_FACTOR)


def measure_reference_seconds() -> float:
    """The fastest of a few runs of the reference workload, in processor seconds."""
    return min(measure_processor_time(run_reference_workload).seconds for _ in range(_REFERENCE_RUNS))


def run_reference_workload() -> None:
    """Pure Python work of the kind the budgeted code does (string building and dictionary updates), whose time
    tracked the budgeted work within 6% between the reference computer's faster and slower cores on Python 3.9
    (2026-12-23); its ratio to other work changes between Python versions (up to half for the masking), so the
    reference stays measured with the Python the pull-request check runs."""
    table: dict[str, int] = {}

    for index in range(_REFERENCE_LOOPS):
        key = f"k{index % _REFERENCE_KEYS}"

        table[key] = table.get(key, 0) + len(key)


def _describe_overrun(measurement: Measurement[_Result], seconds: float, factor: float) -> str:
    scaled = seconds * factor

    return f"{measurement.seconds:.2f} s against {seconds:g} s x {factor:.2f} = {scaled:.2f} s {measurement.detail}".strip()


if __name__ == "__main__":
    print(f"speed factor here: {measure_reference_seconds() / REFERENCE_SECONDS:.2f}")
