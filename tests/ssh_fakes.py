"""A stand-in ssh for the tests of rsync, scp, and ssh targets: it answers `ssh -G` with a fixed machine for a few names,
so the tests do not depend on this computer's ssh settings, and writes beside itself each destination it is asked about.

`OTHER_ADDRESS` is a documentation address (RFC 5737) that no computer holds, so binding a socket to it fails everywhere.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

OTHER_ADDRESS = "192.0.2.10"
OTHER_ALIAS = "new-macbook"
HERE_ALIAS = "here-alias"
FAILING_ALIAS = "broken-alias"
PROXY_ALIAS = "proxied-alias"
SHARED_ALIAS = "shared-alias"
MAPPED_ALIAS = "mapped-alias"
ROUTED_ALIAS = "routed-alias"
ROUTED_USER = "localadmin"
SSH_ASKED_FILE = "ssh-asked"
# A file name a test passes as ssh's log option inside a login, to show no ssh writes it.
SSH_LOG_FILE_NAME = "probe.log"
_SSH_ARGUMENTS_FILE = "ssh-arguments"
_ARGUMENT_SEPARATOR = "\t"
_ENCODING = "utf-8"
_RSYNC_SHELL_VARIABLE = "RSYNC_RSH"
_FAKE_SSH = f"""#!/bin/sh
for word in "$@"; do last="$word"; done
printf '%s\\n' "$last" >> "$(dirname "$0")/{SSH_ASKED_FILE}"
printf '%s{_ARGUMENT_SEPARATOR}' "$@" >> "$(dirname "$0")/{_SSH_ARGUMENTS_FILE}"
printf '\\n' >> "$(dirname "$0")/{_SSH_ARGUMENTS_FILE}"
case "$last" in
  {ROUTED_USER}@{ROUTED_ALIAS}) printf 'user {ROUTED_USER}\\nhostname 127.0.0.1\\n' ;;
  {OTHER_ALIAS}|*@{OTHER_ALIAS}|{ROUTED_ALIAS}|*@{ROUTED_ALIAS}) printf 'user someone\\nhostname {OTHER_ADDRESS}\\n' ;;
  {HERE_ALIAS}) printf 'user someone\\nhostname 127.0.0.1\\n' ;;
  {MAPPED_ALIAS}) printf 'user someone\\nhostname ::ffff:127.0.0.1\\n' ;;
  {PROXY_ALIAS}) printf 'user someone\\nhostname {OTHER_ADDRESS}\\nproxycommand nc %%h %%p\\n' ;;
  {SHARED_ALIAS}) printf 'user someone\\nhostname {OTHER_ADDRESS}\\ncontrolpath /tmp/ssh-shared\\n' ;;
  {FAILING_ALIAS}) exit 255 ;;
  *) printf 'user someone\\nhostname %s\\n' "${{last##*@}}" ;;
esac
"""


@dataclass(frozen=True)
class FakeSsh:
    bin: Path
    home: Path

    def has_run(self) -> bool:
        return (self.bin / SSH_ASKED_FILE).exists()

    def list_asked(self) -> list[str]:
        """The destinations ssh was asked about, in order, as the guard passed them."""
        asked = self.bin / SSH_ASKED_FILE

        return asked.read_text(encoding=_ENCODING).splitlines() if asked.exists() else []

    def list_arguments(self) -> list[list[str]]:
        """Every word ssh got, one list per run, so a test sees what the guard passed before the destination."""
        arguments = self.bin / _SSH_ARGUMENTS_FILE
        lines = arguments.read_text(encoding=_ENCODING).splitlines() if arguments.exists() else []

        return [line.split(_ARGUMENT_SEPARATOR)[:-1] for line in lines]


def use_fake_ssh(case: unittest.TestCase, forget_answers: Callable[[], None]) -> FakeSsh:
    """For one test: the stand-in ssh first on PATH, a home folder of the test's own, no inherited rsync remote shell,
    and `forget_answers` run before and after, so no machine answer carries over between tests."""
    folder = tempfile.TemporaryDirectory()
    root = Path(folder.name).resolve()
    fake = FakeSsh(root / "bin", root / "home")
    environment = mock.patch.dict(os.environ, {"PATH": f"{fake.bin}{os.pathsep}{os.environ.get('PATH', '')}"})

    case.addCleanup(folder.cleanup)
    fake.home.mkdir()
    write_fake_ssh(fake.bin)
    environment.start()
    case.addCleanup(environment.stop)
    os.environ["HOME"] = str(fake.home)
    os.environ.pop(_RSYNC_SHELL_VARIABLE, None)
    forget_answers()
    case.addCleanup(forget_answers)
    return fake


def write_fake_ssh(folder: Path) -> Path:
    """Put the stand-in ssh in `folder`, which the caller puts first on PATH."""
    program = folder / "ssh"

    folder.mkdir(parents=True, exist_ok=True)
    program.write_text(_FAKE_SSH, encoding=_ENCODING)
    program.chmod(0o755)
    return program
