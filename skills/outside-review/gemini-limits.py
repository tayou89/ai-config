#!/usr/bin/env python3
"""Print Gemini's remaining review share from the Antigravity CLI as one JSON line, for sessions and people; the usage
band reads `gemini_review` itself.

Usage: python3 gemini-limits.py [--running-only]
Prints {"known": true, "five_hour_percent": 84, "five_hour_reset": "<ISO time>", "weekly_percent": 98,
"weekly_reset": "<ISO time>", "model": "gemini-4-neon", "effort": "xhigh", "running_reviews": 1, "running":
["<topic> since <time>"], "five_hour_floor": 20, "weekly_floor": 4, "weekly_used": 2, "week_gone": 1, "ahead_of_pace":
false}, where the floors are the shares a new start needs with those reviews running, the last three compare the
week's share used with the part of the week gone (a Carbon start is refused while ahead), or "known": false with the
rest when `agy usage` cannot be read (not installed or not signed in). --running-only prints the model and running
reviews without asking `agy usage`, for a wait loop.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gemini_review as gemini

KNOWN_KEY = "known"
MODEL_KEY = "model"
EFFORT_KEY = "effort"
RUNNING_COUNT_KEY = "running_reviews"
RUNNING_KEY = "running"
FIVE_HOUR_FLOOR_KEY = "five_hour_floor"
WEEKLY_FLOOR_KEY = "weekly_floor"
WEEKLY_USED_KEY = "weekly_used"
WEEK_GONE_KEY = "week_gone"
AHEAD_KEY = "ahead_of_pace"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print Gemini's remaining review share as one JSON line.")

    parser.add_argument("--running-only", action="store_true", help="print only the running reviews, without agy")
    arguments = parser.parse_args(argv)
    running = gemini.list_running_reviews(Path.home())
    answer: dict[str, object] = {
        MODEL_KEY: gemini.MODEL_NAME,
        EFFORT_KEY: gemini.EFFORT,
        RUNNING_COUNT_KEY: len(running),
        RUNNING_KEY: running,
    }

    if not arguments.running_only:
        limits = gemini.read_limits()
        five_hour_floor, weekly_floor = gemini.find_start_floors(len(running))

        answer.update(
            {
                KNOWN_KEY: limits is not None,
                FIVE_HOUR_FLOOR_KEY: five_hour_floor,
                WEEKLY_FLOOR_KEY: weekly_floor,
            },
        )
        pace = gemini.find_pace(limits, datetime.now(timezone.utc))

        if limits is not None:
            answer.update(dataclasses.asdict(limits))
        if pace is not None:
            answer.update(
                {WEEKLY_USED_KEY: pace.used_percent, WEEK_GONE_KEY: pace.gone_percent, AHEAD_KEY: pace.is_ahead()}
            )
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
