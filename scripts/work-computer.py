#!/usr/bin/env python3
"""Say where a new session would open now and why, in one line.

Usage:
  work-computer.py           the line
  work-computer.py --json    the decision and both readings
  work-computer.py --read    this computer's own values, which the main computer reads over ssh

Settings: <Claude settings folder>/work-computer.json names the remote computer on the main computer, for example
{"label": "맥", "remote": {"label": "노트북", "ssh_host": "laptop-linux", "orca_environment": "laptop-linux"}};
a computer without it measures only itself. Only the user or the master session changes "enforce".
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

import work_computer

_JSON_OPTION = "--json"
_EXIT_DONE = 0
_EXIT_FAILED = 1


def main(arguments: list[str]) -> int:
    try:
        return _run(arguments)
    except (work_computer.SettingsError, OSError) as error:
        print(f"열 곳 도구가 재지 못했습니다: {error}", file=sys.stderr)
        return _EXIT_FAILED


def _run(arguments: list[str]) -> int:
    if work_computer.READ_OPTION in arguments:
        print(work_computer.reading_to_json(work_computer.read_this_computer()))
    else:
        _print_placement(work_computer.place_session(work_computer.read_settings()), _JSON_OPTION in arguments)
    return _EXIT_DONE


def _print_placement(placement: work_computer.Placement, as_json: bool) -> None:
    if as_json:
        print(json.dumps(asdict(placement), ensure_ascii=False, indent=2))
    else:
        print(placement.line)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
