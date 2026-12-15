#!/usr/bin/env python3
"""Run a hook script from a compiled copy that is checked against the script's content.

Python compiles a script it is given by path on every start and keeps no compiled copy of it (Python tutorial,
"Compiled Python files", read 2026-12-06). A hook runs as a new process for each tool call, and on the laptop on
2026-12-06 the four largest hooks spent 0.02 to 0.08 processor seconds compiling themselves each time, so
settings.json starts each Python hook through this file.

The compiled copy is a checked hash-based file (PEP 552) in the hook's `__pycache__`: it is used only when the hash
it records equals the hash of the script's bytes read on this start and it was compiled under the path given now.
Python's default copies are checked by modification time in whole seconds and size instead, which can keep running old
code after an edit of the same size in the same second (independent review, 2026-12-06), and a hook script must never
answer with code it no longer has. This covers the hook script only: the modules it imports keep Python's default
copies, as they did before this runner. The script is read before anything else, so a hook file that cannot be read
ends as Python ends for a missing script, with its message and exit code 2, which Claude Code reads as a block on
every entry (README "Hooks", failure handling). A copy that is missing, of another kind, for other content or another
path, or damaged is replaced by compiling the script; the new copy is written to a file of its own and renamed over
the old one, and a copy that cannot be written leaves the next start to compile again.

The hook then runs as `__main__` with what a direct run gives it (`__file__`, `sys.argv`, and, unless Python was told
to keep a script's folder off the path, the hook's folder first on `sys.path`), so a hook decides the same either way
and its tests may still run it directly; an uncaught error's traceback also shows the runner's frames. settings.json
also starts Python with `-S`, which skips the `site` module and the packages installed beside Python: the hooks
import only the standard library and their own folder, which tests/test_hook_runner.py keeps true.
"""

from __future__ import annotations

import builtins
import marshal
import os
import sys
from contextlib import suppress
from importlib.machinery import SourceFileLoader
from importlib.util import MAGIC_NUMBER, cache_from_source, source_hash
from types import CodeType, ModuleType

_MAIN_MODULE = "__main__"
_MISSING_SCRIPT_EXIT = 2
_CHECKED_HASH_FLAGS = (0b11).to_bytes(4, "little")
_PARTIAL_SUFFIX = ".partial"
_PARTIAL_NAME_BYTES = 4
_PARTIAL_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL
_DAMAGED_COPY_ERRORS = (OSError, EOFError, ValueError, TypeError)


def main() -> None:
    hook_path = sys.argv[1]

    try:
        source = _read_source(hook_path)
    except OSError as error:
        message = f"{_get_program_name()}: can't open file {hook_path!r}: [Errno {error.errno}] {error.strerror}"

        print(message, file=sys.stderr)
        sys.exit(_MISSING_SCRIPT_EXIT)
    else:
        _run_as_main(hook_path, _load_code(hook_path, source))


def _get_program_name() -> str:
    """The interpreter as it was typed, which Python names when it cannot open a script; 3.9 keeps only its path."""
    return sys.orig_argv[0] if hasattr(sys, "orig_argv") else sys.executable


def _read_source(hook_path: str) -> bytes:
    with open(hook_path, "rb") as hook_file:
        return hook_file.read()


def _load_code(hook_path: str, source: bytes) -> CodeType:
    header = MAGIC_NUMBER + _CHECKED_HASH_FLAGS + source_hash(source)
    copy_path = cache_from_source(hook_path)
    copied = _read_copy(copy_path, header, hook_path)

    if copied is None:
        code = compile(source, hook_path, "exec", dont_inherit=True)

        if not sys.dont_write_bytecode:
            _write_copy(copy_path, header + marshal.dumps(code))
        return code
    else:
        return copied


def _read_copy(copy_path: str, header: bytes, hook_path: str) -> CodeType | None:
    """The copy compiled from these bytes under this path, or None when it is missing, for others, or damaged."""
    try:
        with open(copy_path, "rb") as copy_file:
            data = copy_file.read()
        code = marshal.loads(data[len(header) :]) if data[: len(header)] == header else None
    except _DAMAGED_COPY_ERRORS:
        return None
    else:
        return code if isinstance(code, CodeType) and code.co_filename == hook_path else None


def _write_copy(copy_path: str, data: bytes) -> None:
    """Writes the copy whole or not at all, as Python does, so a hook starting meanwhile never reads half a copy."""
    partial_path = f"{copy_path}.{os.getpid()}.{os.urandom(_PARTIAL_NAME_BYTES).hex()}{_PARTIAL_SUFFIX}"
    descriptor = _open_partial(partial_path)

    if descriptor is not None:
        _replace_copy(descriptor, partial_path, copy_path, data)


def _open_partial(partial_path: str) -> int | None:
    """A new file that only this start writes, or None when it or its folder cannot be made."""
    try:
        os.makedirs(os.path.dirname(partial_path), exist_ok=True)
        return os.open(partial_path, _PARTIAL_FLAGS, 0o666)
    except OSError:
        return None


def _replace_copy(descriptor: int, partial_path: str, copy_path: str, data: bytes) -> None:
    try:
        with open(descriptor, "wb") as partial:
            partial.write(data)
        os.replace(partial_path, copy_path)
    except OSError:
        with suppress(OSError):
            os.unlink(partial_path)


def _run_as_main(hook_path: str, code: CodeType) -> None:
    module = ModuleType(_MAIN_MODULE)
    hook_globals = {
        "__file__": os.path.abspath(hook_path),
        "__loader__": SourceFileLoader(_MAIN_MODULE, hook_path),
        "__cached__": None,
        "__annotations__": {},
        "__builtins__": builtins,
    }

    vars(module).update(hook_globals)
    sys.argv = sys.argv[1:]
    if _is_script_folder_on_path():
        sys.path[0] = os.path.dirname(os.path.realpath(hook_path))
    sys.modules[_MAIN_MODULE] = module
    exec(code, vars(module))


def _is_script_folder_on_path() -> bool:
    """Whether Python put this runner's folder first on sys.path, as it does for a script unless told -P or -I."""
    return not (getattr(sys.flags, "safe_path", False) or sys.flags.isolated)


if __name__ == "__main__":
    main()
