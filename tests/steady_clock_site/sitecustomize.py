"""Start the steady clock in a Python process a clock-holding test starts, then run the sitecustomize this one hides.

Python imports the first sitecustomize on its path, so putting this folder first hides the one a Python build may
ship (Debian's and Homebrew's do). Importing that one afterwards by name, with this folder off the path, lets the
import system load and register it as it would without the clock.
"""

import importlib
import os
import sys
from importlib.machinery import PathFinder, SourceFileLoader
from types import ModuleType

_NAME = "sitecustomize"
_HELPER_NAME = "steady_clock"
_SITE_DIRECTORY = os.path.realpath(os.path.dirname(__file__))
_HELPER = os.path.join(os.path.dirname(_SITE_DIRECTORY), "steady_clock.py")


def _install_steady_clock() -> None:
    """Load the helper without importing it by name, so the process's own modules stay as they were."""
    loader = SourceFileLoader(_HELPER_NAME, _HELPER)
    helper = ModuleType(_HELPER_NAME)

    helper.__file__ = _HELPER
    loader.exec_module(helper)
    helper.install_from_environment()


def _run_hidden_sitecustomize() -> None:
    """The import that runs this file then keeps whatever sitecustomize sys.modules holds when it ends."""
    ours = sys.modules.pop(_NAME)

    sys.path[:] = [path for path in sys.path if os.path.realpath(path or os.curdir) != _SITE_DIRECTORY]
    if PathFinder.find_spec(_NAME) is None:
        sys.modules[_NAME] = ours
    else:
        importlib.import_module(_NAME)


_install_steady_clock()
_run_hidden_sitecustomize()
