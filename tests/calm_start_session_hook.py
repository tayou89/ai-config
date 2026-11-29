"""Run scripts/start-session-hook.py as a hook process on a calm computer.

The hook reads this computer's load and adds a notice when the computer is
overloaded. Tests that check its other answers run it through this file, so a
busy test run cannot add that notice to their answer.
"""

from __future__ import annotations

import os
from unittest import mock

from workflow_world import load_script


def read_calm_load() -> tuple[float, int]:
    return 0.0, os.cpu_count() or 1


def main() -> int:
    hook = load_script("start-session-hook")

    with mock.patch.object(hook, "_read_load", read_calm_load):
        return int(hook.main())


if __name__ == "__main__":
    raise SystemExit(main())
