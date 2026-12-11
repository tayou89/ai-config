#!/usr/bin/env python3
"""Print Gemini's remaining review share from the Antigravity CLI as one JSON line, for the usage band and for people.

Usage: python3 gemini-limits.py
Prints {"known": true, "five_hour_percent": 84, "five_hour_reset": "<ISO time>", "weekly_percent": 98,
"weekly_reset": "<ISO time>"}, or {"known": false} when `agy usage` cannot be read (not installed or not signed in).
"""

import dataclasses
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gemini_review as gemini

KNOWN_KEY = "known"


def main() -> int:
    limits = gemini.read_limits()
    answer = {KNOWN_KEY: True, **dataclasses.asdict(limits)} if limits is not None else {KNOWN_KEY: False}

    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
