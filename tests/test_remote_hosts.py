#!/usr/bin/env python3
"""Tests for scripts/remote_hosts.py: which machine and path an rsync, scp, or ssh target names, and whether that
machine is another computer.

A stand-in ssh first on PATH answers `ssh -G`, and HOME is a folder of the test's own, so neither this computer's ssh
settings nor its home folder decide a result.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from ssh_fakes import (
    FAILING_ALIAS,
    HERE_ALIAS,
    MAPPED_ALIAS,
    OTHER_ADDRESS,
    OTHER_ALIAS,
    PROXY_ALIAS,
    ROUTED_ALIAS,
    ROUTED_USER,
    SHARED_ALIAS,
    SSH_LOG_FILE_NAME,
    use_fake_ssh,
)

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
ENCODING = "utf-8"
SLOW_LOOKUP_SECONDS = 6.0
LOOKUP_LIMIT_SECONDS = 5.0
SYSTEM_SSH_PATHS = ("/usr/bin/ssh", "/bin/ssh")

if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from remote_hosts import (
    RSYNC_SCHEME,
    SECURE_COPY_SCHEME,
    SFTP_SCHEME,
    CopyTarget,
    forget_machine_answers,
    is_other_computer,
    place_copy_operand,
    read_copy_host,
    read_copy_target,
    read_login_host,
    read_ssh_target,
    split_ssh_setting,
)


class FakeSshTestCase(unittest.TestCase):
    """A stand-in ssh first on PATH and a home folder of the test's own, with the answers of earlier tests forgotten."""

    def setUp(self) -> None:
        self.fake = use_fake_ssh(self, forget_machine_answers)
        self.home = str(self.fake.home)

    def write_ssh_settings(self, name: str, text: str) -> None:
        folder = self.fake.home / ".ssh"

        folder.mkdir(exist_ok=True)
        (folder / name).write_text(text, encoding=ENCODING)


class CopyTargetTest(unittest.TestCase):
    def test_a_colon_before_any_slash_names_a_machine(self) -> None:
        """The login runs to the last `@` before the machine, and a second colon names an rsync module, which scp reads
        as part of the path (scp.c and rsync's options.c, read 2026-12-16; review of the code, 2026-12-16)."""
        cases = {
            "new-macbook:Desktop/x/": CopyTarget("new-macbook", "", "Desktop/x/", True),
            "me@Host.Example:/srv/x": CopyTarget("Host.Example", "me", "/srv/x", True),
            "a@b@host:x": CopyTarget("host", "a@b", "x", True),
            "[::1]:/tmp/x": CopyTarget("::1", "", "/tmp/x", True),
            "host:": CopyTarget("host", "", "", True),
            "./a:b": None,
            "/srv/a:b": None,
            "plain.txt": None,
        }

        for word, expected in cases.items():
            for scheme in (RSYNC_SCHEME, SECURE_COPY_SCHEME):
                with self.subTest(word=word, scheme=scheme):
                    self.assertEqual(read_copy_target(word, scheme), expected)
        self.assertEqual(read_copy_target("host::module/x", RSYNC_SCHEME), CopyTarget("host", "", None, False))
        self.assertEqual(
            read_copy_target("host::module/x", SECURE_COPY_SCHEME), CopyTarget("host", "", ":module/x", True)
        )

    def test_addresses_are_split_as_openssh_splits_them(self) -> None:
        """OpenSSH's parse_uri() takes the path after the slash that ends the machine, so one slash names a folder in
        the login's home and two name the root, and turns `+` and `%20` into spaces (misc.c, read 2026-12-16)."""
        cases = [
            ("scp://me;fingerprint=x@host:2222/rel/x", SECURE_COPY_SCHEME, CopyTarget("host", "me", "rel/x", True)),
            ("scp://host//srv/x", SECURE_COPY_SCHEME, CopyTarget("host", "", "/srv/x", True)),
            ("scp://u@h/a+b%20c", SECURE_COPY_SCHEME, CopyTarget("h", "u", "a b c", True)),
            ("sftp://[::1]/a%20b", SFTP_SCHEME, CopyTarget("::1", "", "a b", True)),
            ("rsync://host/module", RSYNC_SCHEME, CopyTarget("host", "", None, False)),
            ("RSYNC://me@host:873/module", RSYNC_SCHEME, CopyTarget("host", "me", None, False)),
        ]

        for word, scheme, expected in cases:
            with self.subTest(word=word):
                self.assertEqual(read_copy_target(word, scheme), expected)

    def test_each_program_reads_only_its_own_address_scheme(self) -> None:
        """scp reads only `scp://` in lower case and rsync only `rsync://` in any case, so any other scheme is a
        machine named like it, as each program reads it (OpenSSH's misc.c and rsync's options.c, read 2026-12-16;
        review of the code, 2026-12-16)."""
        cases = [
            ("SCP://host", SECURE_COPY_SCHEME, CopyTarget("SCP", "", "//host", True)),
            ("ssh://me@host:22", SECURE_COPY_SCHEME, CopyTarget("ssh", "", "//me@host:22", True)),
            ("rsync://host/m", SECURE_COPY_SCHEME, CopyTarget("rsync", "", "//host/m", True)),
            ("scp://host/x", RSYNC_SCHEME, CopyTarget("scp", "", "//host/x", True)),
        ]

        for word, scheme, expected in cases:
            with self.subTest(word=word, scheme=scheme):
                self.assertEqual(read_copy_target(word, scheme), expected)

    def test_an_ssh_destination_names_its_machine_and_login(self) -> None:
        cases = {
            OTHER_ALIAS: CopyTarget(OTHER_ALIAS, "", None, True),
            f"me@{OTHER_ALIAS}": CopyTarget(OTHER_ALIAS, "me", None, True),
            "a@b@host": CopyTarget("host", "a@b", None, True),
            "2406:da00::1": CopyTarget("2406:da00::1", "", None, True),
            "[2406:da00::1]": CopyTarget("2406:da00::1", "", None, True),
            "ssh://me@host:22": CopyTarget("host", "me", None, True),
        }

        for destination, expected in cases.items():
            with self.subTest(destination=destination):
                self.assertEqual(read_ssh_target(destination), expected)
        self.assertEqual(read_ssh_target("sftp://me@host/x", SFTP_SCHEME), CopyTarget("host", "me", "x", True))

    def test_a_login_names_its_machine_before_the_path(self) -> None:
        cases = {"host:x": "host", "[::1]:x": "::1", "::1": "::1", "2406:da00::1": "2406:da00::1", "host": "host"}

        for login, expected in cases.items():
            with self.subTest(login=login):
                self.assertEqual(read_login_host(login), expected)

    def test_the_bypass_guard_reads_the_same_machines(self) -> None:
        self.assertEqual(read_copy_host("user@Host:x", SECURE_COPY_SCHEME), "host")
        self.assertEqual(read_copy_host("rsync://[::1]/m", RSYNC_SCHEME), "::1")
        self.assertEqual(read_copy_host("./x", RSYNC_SCHEME), "")
        self.assertEqual(
            read_copy_host("rsync://other.example/drop/a@localhost", RSYNC_SCHEME), "other.example/drop/a@localhost"
        )


class PlacementTest(FakeSshTestCase):
    def test_a_target_on_another_computer_changes_nothing_here(self) -> None:
        words = [
            (f"{OTHER_ADDRESS}:x", RSYNC_SCHEME),
            (f"{OTHER_ALIAS}:Desktop/codes/x/", RSYNC_SCHEME),
            (f"me@{OTHER_ALIAS}:x", SECURE_COPY_SCHEME),
            (f"rsync://{OTHER_ADDRESS}/module", RSYNC_SCHEME),
            (f"scp://{OTHER_ALIAS}//srv/x", SECURE_COPY_SCHEME),
        ]

        for word, scheme in words:
            with self.subTest(word=word):
                self.assertIsNone(place_copy_operand(word, scheme, is_other_computer))

    def test_a_target_on_this_computer_lands_where_the_login_starts(self) -> None:
        cases = [
            ("localhost:Desktop/x", RSYNC_SCHEME, os.path.join(self.home, "Desktop/x")),
            ("127.0.0.1:/srv/x", RSYNC_SCHEME, "/srv/x"),
            ("[::1]:~/x", SECURE_COPY_SCHEME, os.path.join(self.home, "x")),
            ("no-such-login-here@localhost:x", RSYNC_SCHEME, os.path.join(self.home, "x")),
            (f"{HERE_ALIAS}:x", RSYNC_SCHEME, os.path.join(self.home, "x")),
            ("localhost:", RSYNC_SCHEME, os.path.join(self.home, "")),
            ("scp://localhost//srv/x", SECURE_COPY_SCHEME, "/srv/x"),
            ("scp://localhost/x", SECURE_COPY_SCHEME, os.path.join(self.home, "x")),
        ]

        for word, scheme, expected in cases:
            with self.subTest(word=word):
                self.assertEqual(place_copy_operand(word, scheme, is_other_computer), expected)

    def test_a_machine_the_guard_cannot_tell_counts_as_this_computer(self) -> None:
        for alias in (FAILING_ALIAS, PROXY_ALIAS, MAPPED_ALIAS, SHARED_ALIAS):
            with self.subTest(alias=alias):
                placed = place_copy_operand(f"{alias}:x", RSYNC_SCHEME, is_other_computer)

                self.assertEqual(placed, os.path.join(self.home, "x"))
        never = place_copy_operand(f"{OTHER_ALIAS}:x", RSYNC_SCHEME, _is_never_elsewhere)

        self.assertEqual(never, os.path.join(self.home, "x"))

    def test_an_address_that_is_not_clear_counts_as_this_computer(self) -> None:
        """An address whose machine, login, or port the program may read otherwise than the guard, or would refuse,
        keeps its whole text as the machine, which is no plain machine name, so the guard asks no program about it
        and judges the copy as one to this computer (review of the plan v2, 2026-12-16)."""
        words = [
            ("scp://h:ssh/x", SECURE_COPY_SCHEME),
            ("scp://@h/x", SECURE_COPY_SCHEME),
            ("scp://h/%zz", SECURE_COPY_SCHEME),
            (f"rsync://{OTHER_ALIAS}/drop/a@localhost", RSYNC_SCHEME),
            (f"rsync://a@b@{OTHER_ALIAS}/m", RSYNC_SCHEME),
            (f"rsync://{OTHER_ALIAS}:x/m", RSYNC_SCHEME),
        ]

        for word, scheme in words:
            with self.subTest(word=word):
                target = read_copy_target(word, scheme)

                self.assertIsNotNone(target)
                self.assertFalse(target is not None and is_other_computer(target))
        self.assertFalse(self.fake.has_run())

    def test_local_paths_and_folders_only_the_other_side_knows_stay_as_written(self) -> None:
        for word in ("./x", "/srv/a:b", "localhost::module/x", "rsync://localhost/module"):
            with self.subTest(word=word):
                self.assertEqual(place_copy_operand(word, RSYNC_SCHEME, is_other_computer), word)


class OtherComputerTest(FakeSshTestCase):
    def test_names_of_this_computer_are_never_another(self) -> None:
        names = ("localhost", "LOCALHOST", "127.0.0.5", "::1", "0.0.0.0", "box.localhost", socket.gethostname())

        for host in names:
            with self.subTest(host=host):
                self.assertFalse(is_other_computer(CopyTarget(host, "", None, False)))

    def test_a_name_ssh_leads_elsewhere_is_another_computer(self) -> None:
        self.assertTrue(is_other_computer(_ssh_target(OTHER_ALIAS)))
        self.assertTrue(is_other_computer(CopyTarget(OTHER_ADDRESS, "", None, False)))
        self.assertFalse(is_other_computer(_ssh_target(HERE_ALIAS)))
        self.assertFalse(is_other_computer(_ssh_target(FAILING_ALIAS)))

    def test_a_proxy_or_a_loopback_answer_counts_as_this_computer(self) -> None:
        """A proxy command or a machine on the way may lead back here, and an IPv4 loopback address written as IPv6
        reaches this computer (review of the plan, 2026-12-16)."""
        self.assertFalse(is_other_computer(_ssh_target(PROXY_ALIAS)))
        self.assertFalse(is_other_computer(_ssh_target(MAPPED_ALIAS)))

    def test_ssh_is_asked_with_the_login_and_the_name_as_typed(self) -> None:
        """ssh matches `Host` patterns to the name as typed and `Match user` to the login, so both reach `ssh -G`
        unchanged (`ssh -G` on this Mac, 2026-12-16)."""
        with mock.patch("remote_hosts.socket.getaddrinfo", side_effect=socket.gaierror):
            self.assertFalse(is_other_computer(_ssh_target("NEW-MACBOOK")))
        self.assertFalse(is_other_computer(CopyTarget(ROUTED_ALIAS, ROUTED_USER, None, True)))
        self.assertTrue(is_other_computer(_ssh_target(ROUTED_ALIAS)))
        self.assertEqual(self.fake.list_asked(), ["NEW-MACBOOK", f"{ROUTED_USER}@{ROUTED_ALIAS}", ROUTED_ALIAS])

    def test_words_that_are_not_plainly_machine_names_are_not_looked_up(self) -> None:
        for host in ("${...}", "-oProxyCommand=x", "", "a b"):
            with self.subTest(host=host):
                self.assertFalse(is_other_computer(_ssh_target(host)))
        self.assertFalse(self.fake.has_run())

    def test_settings_that_may_run_a_command_while_read_are_not_read(self) -> None:
        """`Match exec` runs its command whenever ssh reads the settings, `ssh -G` included (ssh_config(5)), and an
        `Include` the guard cannot follow may hold one, so the guard does not ask ssh and counts the name as this
        computer."""
        cases = [
            ("Include extra.conf\n", 'Match host other !exec "test -e /tmp/x"\n  User me\n'),
            ('Include "extra conf.conf"\n', "Match Host other EXEC true\n"),
            ("Include %d/extra.conf\n", ""),
            ("Include ${HOME}/extra.conf\n", ""),
            ("Include 'extra.conf\n", ""),
            ("Include extra.conf\n", 'Match host other "exec" "true"\n'),
            ("Include extra.conf\n", '"Match" exec "true"\n'),
            ("Include extra.conf\n", 'Ma"tch" exec true\n'),
            ("Include extra.conf\n", "Match sessiontype shell\n"),
            ("Include ~/.ssh/%h\n", ""),
            ("Include \\extra.conf\n", 'Match exec "true"\n'),
            ("Include extra.conf\n", 'Host x\n  User "me\n'),
        ]

        for config, extra in cases:
            with self.subTest(config=config):
                self.write_ssh_settings("config", config)
                self.write_ssh_settings("extra.conf", extra)
                self.write_ssh_settings("extra conf.conf", extra)
                forget_machine_answers()

                self.assertFalse(is_other_computer(_ssh_target(OTHER_ALIAS)))
                self.assertFalse(self.fake.has_run())

    def test_the_systems_settings_and_their_relative_includes_are_read(self) -> None:
        """`ssh -G` reads the system's settings too, where a relative Include names a file in the system's ssh folder
        (ssh_config(5)), which a test cannot write, so that folder is a test folder here; a `Match exec` in the file it
        names keeps ssh from being asked, and a plain one is read (review of the code, 2026-12-17)."""
        system = self.fake.home / "system-ssh"
        settings = system / "ssh_config"
        system_settings = _patch_system_ssh_settings(settings, system)

        system.mkdir()
        settings.write_text("Include extra.conf\n", encoding=ENCODING)
        (system / "extra.conf").write_text('Match exec "true"\n', encoding=ENCODING)
        with system_settings:
            self.assertFalse(is_other_computer(_ssh_target(OTHER_ALIAS)))
            self.assertFalse(self.fake.has_run())
            (system / "extra.conf").write_text("Host other\n  Port 2222\n", encoding=ENCODING)
            forget_machine_answers()
            self.assertTrue(is_other_computer(_ssh_target(OTHER_ALIAS)))

    def test_a_login_that_looks_like_an_option_reaches_ssh_after_the_option_end(self) -> None:
        """A login such as `-Efile` in `scp://-Efile@host/x` would make ssh write its log to that file where the guard
        runs if ssh read it as an option, so the guard asks `ssh -G -- <login>@<name>` (review of the code, 2026-12-16);
        the stand-in ssh records the words it got, and `OpenSshOptionEndTest` shows OpenSSH reads no option after
        `--` (follow-up of 2026-12-17)."""
        target = CopyTarget(OTHER_ALIAS, "-Efile", "x", True)

        self.assertEqual(read_copy_target(f"scp://-Efile@{OTHER_ALIAS}/x", SECURE_COPY_SCHEME), target)
        self.assertTrue(is_other_computer(target))
        self.assertEqual(self.fake.list_arguments(), [["-G", "--", f"-Efile@{OTHER_ALIAS}"]])

    def test_settings_that_only_name_files_are_read(self) -> None:
        """`Match host exec` names the machine `exec`, and criteria such as `final` and `localnetwork` give `ssh -G`
        the same answer as the call, so such settings are read (ssh_config(5); readconf.c, read 2026-12-16)."""
        extras = [
            "Host other\n  Port 2222\n",
            "Match host exec\n  User me\n",
            "Match final host other\n  User me\n",
            "Match localnetwork 10.0.0.0/8 user bob\n  Port 22\n",
        ]

        self.write_ssh_settings("config", 'Include "extra conf.conf"\nHost x\n  User me\n')
        for extra in extras:
            with self.subTest(extra=extra):
                self.write_ssh_settings("extra conf.conf", extra)
                forget_machine_answers()

                self.assertTrue(is_other_computer(_ssh_target(OTHER_ALIAS)))

    def test_settings_lines_are_split_as_ssh_splits_them(self) -> None:
        """ssh takes the first word in any case, ending at a blank, a quote, or `=`, and its arguments split at blanks
        outside quotes, with a backslash escaping a quote, a backslash, or a blank, and a `#` starting a comment; it
        skips a line whose first word's quote does not close and refuses one whose argument's quote does not close or
        a word with no argument (readconf.c and misc.c, read 2026-12-16)."""
        cases = {
            '"Match" exec "x"': ["match", "exec", "x"],
            'Ma"tch" exec x': ["match", "exec", "x"],
            "  Host = a b": ["host", "a", "b"],
            'Host "a b" c\\ d': ["host", "a b", "c d"],
            "ProxyCommand ssh -W %h:%p j #c": ["proxycommand", "ssh", "-W", "%h:%p", "j"],
            '"Hostx': [],
            "# c": [],
            "": [],
            'Host "open': None,
            "Host": None,
        }

        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(split_ssh_setting(line), expected)

    def test_a_target_reached_without_ssh_is_looked_up_by_its_own_name(self) -> None:
        self.assertTrue(is_other_computer(CopyTarget(OTHER_ADDRESS, "", None, False)))
        self.assertFalse(self.fake.has_run())

    def test_an_ssh_that_does_not_answer_in_time_counts_as_this_computer(self) -> None:
        timeout = subprocess.TimeoutExpired(cmd="ssh", timeout=3)

        with mock.patch("remote_hosts.subprocess.run", side_effect=timeout):
            self.assertFalse(is_other_computer(_ssh_target(OTHER_ALIAS)))

    def test_a_slow_lookup_counts_as_this_computer(self) -> None:
        start = time.monotonic()

        with mock.patch("remote_hosts.socket.getaddrinfo", side_effect=_wait_and_answer_elsewhere):
            self.assertFalse(is_other_computer(CopyTarget("slow.example", "", None, False)))
        self.assertLess(time.monotonic() - start, LOOKUP_LIMIT_SECONDS)


class OpenSshOptionEndTest(FakeSshTestCase):
    def test_a_login_that_looks_like_an_option_writes_no_file_with_the_real_ssh(self) -> None:
        """The whole lookup against the real OpenSSH, with the user's and the system's settings replaced by none: a
        stand-in first on PATH records that it ran and runs the system's ssh with `-F /dev/null`, and a login written
        as `-E<file>` leaves no log file where the lookup runs (OpenSSH 10.5 on this Mac ended that call with an error,
        2026-12-28); ssh connects nowhere with `-G` (follow-up of 2026-12-17)."""
        ssh = next((path for path in SYSTEM_SSH_PATHS if os.path.isfile(path)), None)

        if ssh is None:
            self.skipTest("this computer has no ssh in a system folder")
        else:
            folder = Path(tempfile.mkdtemp())
            work = folder / "work"
            marker = folder / "ran"
            wrapper = folder / "bin" / "ssh"
            system_settings = _patch_system_ssh_settings(folder / "no-system-config", folder / "no-system-folder")
            path = mock.patch.dict(os.environ, {"PATH": f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}"})

            self.addCleanup(shutil.rmtree, folder)
            work.mkdir()
            wrapper.parent.mkdir()
            wrapper.write_text(f'#!/bin/sh\necho ran >> "{marker}"\nexec {ssh} -F /dev/null "$@"\n', encoding=ENCODING)
            wrapper.chmod(0o755)
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(work)
            with system_settings, path:
                is_elsewhere = is_other_computer(CopyTarget(OTHER_ALIAS, f"-E{SSH_LOG_FILE_NAME}", "x", True))
            self.assertEqual((is_elsewhere, os.listdir(work), marker.exists()), (False, [], True))


def _ssh_target(host: str) -> CopyTarget:
    return CopyTarget(host, "", None, True)


def _is_never_elsewhere(_target: CopyTarget) -> bool:
    return False


def _wait_and_answer_elsewhere(*_: Any, **__: Any) -> list[Any]:
    time.sleep(SLOW_LOOKUP_SECONDS)
    return [(socket.AF_INET, socket.SOCK_DGRAM, 0, "", (OTHER_ADDRESS, 0))]


def _patch_system_ssh_settings(settings_file: Path, settings_folder: Path) -> mock._patch_dict:
    """Point the system's ssh settings at test places, in the globals the host reader's functions use, since another
    test module may load it again under the same name, leaving `mock.patch("remote_hosts...")` on a module these
    functions do not use (full test run, 2026-12-28)."""
    places = {"_SYSTEM_SSH_CONFIG_FILE": str(settings_file), "_SYSTEM_SSH_CONFIG_FOLDER": str(settings_folder)}

    return mock.patch.dict(is_other_computer.__globals__, places)


if __name__ == "__main__":
    unittest.main()
