"""Tests for the read-time secret rules: masking a tool's result, the values known to be secret, and file content."""

from __future__ import annotations

import errno
import functools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import gh_command_classes
import time_budget
from secret_fakes import (
    CAPTURE_ADDRESS,
    CAPTURE_ID,
    CAPTURE_PATH,
    DESIGN_LINK,
    FAKE,
    FAKE_SHORT,
    make_fake,
)
from workflow_world import SCRIPTS_DIRECTORY, load_script

secret_paths = load_script("secret_paths")
secret_files = sys.modules["secret_files"]
secret_reads = load_script("secret_reads")
secret_text = load_script("secret_text")
secret_walks = sys.modules["secret_walks"]
command_calls = load_script("command_calls")
shell_command = sys.modules["shell_command"]
SETTINGS_FILE = SCRIPTS_DIRECTORY.parent / "settings.json"
READ_RULE_PREFIX = "Read("
ENCODING = "utf-8"
SLOW_SECONDS = 1.0

MASK_START = "<masked secret: "
NOTICE = "hidden by the masking hook"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
MASKED_READER = "masked-read.py"
SECRET_NAME = "API_TOKEN"
TYPED_VALUE = "placeholder-typed-value"
SHORT_TYPED_VALUE = "main"
CONFIG_NAME = "config.json"
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY
LONG_PATH_LENGTH = 4096
SEARCH_ONLY_MODE = 0o311
MANY_PATHS = 300
OPEN_FOLDER_MODE = 0o755
FILE_MODE = 0o600
UNREADABLE_MODE = 0
OPEN_FILES_FOLDER = "/dev/fd"
LARGE_FOLDER_COUNT = 20_000
LARGE_FOLDER_PARTS = 40
# 20,000 files took 0.13 seconds on Python 3.9 on the reference computer (2026-12-29); reading the store list and deny
# rules again for each file took about ten times that
LARGE_FOLDER_SECONDS = 0.5
_EMPTY_CONFIG = tempfile.TemporaryDirectory()
_EMPTY_CONFIG_PATCH = mock.patch.dict(os.environ, {CONFIG_VARIABLE: _EMPTY_CONFIG.name})


def setUpModule() -> None:
    """Every test reads an empty settings folder unless it sets its own, so this computer's deny rules change none."""
    _EMPTY_CONFIG_PATCH.start()


def tearDownModule() -> None:
    _EMPTY_CONFIG_PATCH.stop()
    _EMPTY_CONFIG.cleanup()


def count_open_files() -> int:
    return len(os.listdir(OPEN_FILES_FOLDER))


def make_close_failing_once() -> Callable[[int], None]:
    """A close that releases the number and then reports a failure the first time, as Linux does on an input error."""
    close = os.close
    failures = [errno.EIO]

    def close_failing_once(number: int) -> None:
        close(number)
        if failures:
            failure = failures.pop()

            raise OSError(failure, os.strerror(failure))

    return close_failing_once


class MaskSecretsTest(unittest.TestCase):
    def mask(self, text: str, literal: bool = False, known: frozenset[str] = frozenset()) -> str:
        return secret_text.mask_secrets(text, known, literal).text

    def test_masks_secret_fields_by_context(self) -> None:
        cases = [
            (f'api_key = "{FAKE}"', True, True),
            (f'api_key = "{FAKE}"', False, True),
            ("TOKEN_ENCODING = 'utf-8'", False, False),
            ('password = "hunter2"', True, True),
            ('password = "hunter2"', False, False),
            (f"password: {FAKE_SHORT}", True, True),
            ("api_key = ${API_KEY}", True, False),
            ("api_key = <your key>", True, False),
            (f"token = fake{FAKE_SHORT}", True, False),
            (f"token = test{FAKE_SHORT}", True, True),
            ('password = "1.2SuperSecret!"', True, True),
            ('password = "/AbCdEf123456!"', True, True),
            ("password: this/isnot.aPath", True, True),
            ("APP_PASSWORD=hunter2", False, True),
            ("cache_path = /usr/local/share/app", True, False),
            ('TOKEN_SPLIT_PATTERN = re.compile(r"[^A-Za-z0-9]+")', False, False),
            ('TOKEN_SPLIT_PATTERN = re.compile(r"[^A-Za-z0-9]+")', True, True),
            (f'TOKEN_ID = "{FAKE}"', False, True),
        ]

        for text, literal, masked in cases:
            with self.subTest(text=text, literal=literal):
                self.assertEqual(MASK_START in self.mask(text, literal), masked)

    def test_masks_values_without_a_field_name(self) -> None:
        cases = [
            f"Authorization: Bearer {FAKE}",
            f"https://person:{FAKE_SHORT}@example.com/x",
            f"-----BEGIN OPENSSH PRIVATE KEY-----\n{FAKE}\n-----END OPENSSH PRIVATE KEY-----",
            f"pushed with ghp_{make_fake(36, 5)}",
        ]

        for text in cases:
            with self.subTest(text=text[:30]):
                self.assertNotIn(FAKE_SHORT if "@" in text else text[-20:], self.mask(text))

    def test_masks_a_known_value_anywhere(self) -> None:
        text = f"the hook said {FAKE} and stopped"

        self.assertEqual(self.mask(text), text)
        self.assertNotIn(FAKE, self.mask(text, known=frozenset({FAKE})))

    def test_masking_twice_changes_nothing_more(self) -> None:
        text = f'{{"authToken": "{FAKE}", "port": 6768}}\nAuthorization: Bearer {FAKE_SHORT}9'
        once = self.mask(text, True)

        self.assertEqual(self.mask(once, True), once)

    def test_numbers_count_only_under_password_fields(self) -> None:
        self.assertIn(MASK_START, self.mask(json.dumps({"password": 123456})))
        self.assertNotIn(MASK_START, self.mask(json.dumps({"max_tokens": 4096, "input_tokens": 12})))

    def test_hash_prefix_only_from_twenty_characters(self) -> None:
        self.assertNotIn("sha256", secret_text.make_mask(FAKE_SHORT))
        self.assertIn("sha256", secret_text.make_mask(FAKE))


class RecordTextTest(unittest.TestCase):
    """Texts kept in records, such as a review's conversation text and log, also hide design-tool capture addresses."""

    def mask(self, text: str, known: frozenset[str] = frozenset()) -> str:
        return secret_text.mask_record_text(text, known)

    def test_masks_capture_addresses_in_each_form(self) -> None:
        cases = [
            f"saved {CAPTURE_ADDRESS} to a file",
            f"curl -sS '{CAPTURE_ADDRESS}' -o board.png",
            f"see www.{CAPTURE_PATH}.png, then",
            f"cut off: {CAPTURE_PATH[:-29]}",
            f"[image]({CAPTURE_ADDRESS})",
        ]

        for text in cases:
            with self.subTest(text=text[:24]):
                masked = self.mask(text)

                self.assertNotIn(CAPTURE_ID[:7], masked)
                self.assertIn(MASK_START, masked)

    def test_keeps_design_links_and_plain_text(self) -> None:
        cases = [
            f"board: {DESIGN_LINK}",
            "the rule names figma.com/api/mcp/asset/ addresses as secrets",
            "plain review text with no address",
        ]

        for text in cases:
            with self.subTest(text=text[:24]):
                self.assertEqual(self.mask(text), text)

    def test_masks_other_secrets_and_known_values_too(self) -> None:
        token = f"ghp_{make_fake(36, 5)}"
        masked = self.mask(f"pushed with {token}, the hook said {FAKE}", frozenset({FAKE}))

        self.assertNotIn(token, masked)
        self.assertNotIn(FAKE, masked)

    def test_masking_twice_changes_nothing_more(self) -> None:
        once = self.mask(f"saved {CAPTURE_ADDRESS} and Authorization: Bearer {FAKE}")

        self.assertEqual(self.mask(once), once)

    def test_text_right_after_an_address_stays_outside_the_mask(self) -> None:
        cases = {
            f"saved {CAPTURE_ADDRESS}에서 받음": "에서 받음",
            f"| {CAPTURE_ADDRESS}|next |": "|next |",
            f"see {CAPTURE_ADDRESS}.": ".",
            f"see {CAPTURE_ADDRESS}/{CAPTURE_ID[:16]}.png, then": ", then",
            f"see {CAPTURE_ADDRESS}?token={CAPTURE_ID[:8]}&expires=1== now": " now",
            f"{{{CAPTURE_ADDRESS}}}": "}",
        }

        for text, tail in cases.items():
            with self.subTest(tail=tail):
                masked = self.mask(text)

                self.assertNotIn(CAPTURE_ID[:7], masked)
                self.assertTrue(masked.endswith(tail))

    def test_a_mask_hashes_half_a_character_pair_as_it_is(self) -> None:
        self.assertIn("sha256", secret_text.make_mask(FAKE + "\ud83d"))

    def test_upper_case_hosts_count_too(self) -> None:
        self.assertNotIn(CAPTURE_ID[:7], self.mask(f"see HTTPS://WWW.FIGMA.COM/api/mcp/asset/{CAPTURE_ID}"))

    def test_a_long_line_masks_quickly(self) -> None:
        """An unanchored pattern took seconds on 20 KB and timed out at 80 KB (review of the plan, 2026-12-07)."""
        masking = functools.partial(secret_text.mask_capture_addresses, "a." * 100_000 + CAPTURE_ADDRESS)

        time_budget.run_within_processor_budget(self, masking, SLOW_SECONDS)

    def test_the_raw_record_copy_masks_only_addresses_and_stays_valid_json(self) -> None:
        line = json.dumps({"text": f"saved {CAPTURE_ADDRESS}\nnext", "note": f"Authorization: Bearer {FAKE}"})
        masked = secret_text.mask_capture_addresses(line)

        self.assertNotIn(CAPTURE_ID[:7], masked)
        self.assertIn(FAKE, masked)
        self.assertTrue(json.loads(masked)["text"].endswith("\nnext"))
        self.assertTrue(secret_text.has_capture_address(line))
        self.assertFalse(secret_text.has_capture_address(masked))

    def test_a_record_line_masks_every_secret_and_stays_one_json_entry(self) -> None:
        entry = {"type": "user", "message": {"content": [{"type": "text", "text": f"Bearer {FAKE} {CAPTURE_ADDRESS}"}]}}
        masked = secret_text.mask_record_line(json.dumps(entry) + "\n", frozenset())

        self.assertTrue(masked.endswith("}\n"))
        self.assertEqual(masked.count("\n"), 1)
        self.assertNotIn(FAKE, masked)
        self.assertNotIn(CAPTURE_ID[:7], masked)
        self.assertEqual(json.loads(masked)["type"], "user")

    def test_a_record_line_that_is_not_json_is_masked_as_text(self) -> None:
        masked = secret_text.mask_record_line(f"cut {{ {CAPTURE_ADDRESS}", frozenset())

        self.assertNotIn(CAPTURE_ID[:7], masked)

    def test_tool_results_keep_the_address_the_session_downloads_from(self) -> None:
        response = {"content": [{"type": "text", "text": f"Image: {CAPTURE_ADDRESS}"}]}

        self.assertEqual(secret_text.mask_tool_response(response, frozenset(), False), response)


class ToolResponseTest(unittest.TestCase):
    def test_keeps_the_shape_and_masks_text(self) -> None:
        response = {
            "type": "text",
            "file": {"filePath": "/tmp/x.env", "content": f"API_KEY={FAKE}\n", "numLines": 1},
            "isImage": False,
        }
        masked = secret_text.mask_tool_response(response, frozenset(), True)

        self.assertEqual(masked["type"], "text")
        self.assertEqual(masked["file"]["numLines"], 1)
        self.assertIs(masked["isImage"], False)
        self.assertNotIn(FAKE, json.dumps(masked))

    def test_masks_a_secret_named_field_as_one_value(self) -> None:
        masked = secret_text.mask_tool_response({"deviceToken": FAKE, "name": "laptop"}, frozenset(), False)

        self.assertTrue(masked["deviceToken"].startswith(MASK_START))
        self.assertEqual(masked["name"], "laptop")

    def test_leaves_images_whole(self) -> None:
        image = {"type": "image", "source": {"data": FAKE}}

        self.assertEqual(secret_text.mask_tool_response([image], frozenset({FAKE}), False), [image])

    def test_hiding_keeps_kinds_numbers_and_shape(self) -> None:
        response = [{"type": "text", "text": FAKE}, {"mode": "content", "numLines": 3, "content": FAKE}]
        hidden = secret_text.hide_text_fields(response, NOTICE)

        self.assertEqual(
            hidden, [{"type": "text", "text": NOTICE}, {"mode": "content", "numLines": 3, "content": NOTICE}]
        )
        self.assertEqual(secret_text.hide_text_fields(FAKE, NOTICE), NOTICE)

    def test_masks_numbers_under_secret_fields(self) -> None:
        masked = secret_text.mask_tool_response({"password": 4821, "port": 6768}, frozenset(), False)

        self.assertNotIn("4821", json.dumps(masked))
        self.assertEqual(masked["port"], 6768)

    def test_deep_results_are_cut_at_the_nesting_limit(self) -> None:
        depth = 600
        deep = json.loads("[" * depth + "4821" + "]" * depth)

        self.assertNotIn("4821", json.dumps(secret_text.mask_tool_response(deep, frozenset(), False)))
        self.assertNotIn("4821", json.dumps(secret_text.hide_text_fields(deep, NOTICE)))


class KnownValuesTest(unittest.TestCase):
    def test_reads_secret_variables_and_store_fields(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "runtime.json"
            env_store = Path(folder) / "endpoint.env"
            store.write_text(json.dumps({"authToken": FAKE, "port": 6768, "host": "127.0.0.1"}), encoding=ENCODING)
            env_store.write_text(f"HOOK_PORT=51234\nHOOK_TOKEN={make_fake(36, 9)}\n", encoding=ENCODING)
            variables = {"ORCA_AGENT_HOOK_TOKEN": make_fake(36, 1), "SSH_AUTH_SOCK": "/private/tmp/x", "HOME": folder}

            with (
                mock.patch.object(secret_paths, "CREDENTIAL_STORES", (str(store), str(env_store), f"{folder}/*")),
                mock.patch.dict(os.environ, variables, clear=True),
            ):
                known = secret_reads.list_known_values()

        self.assertEqual(known, frozenset({FAKE, make_fake(36, 9), make_fake(36, 1)}))

    def test_short_secret_values_are_known(self) -> None:
        variables = {"APP_PASSWORD": "hunter2", "DB_TOKEN": "letters", "HOME": "/no/such/home"}

        with (
            mock.patch.object(secret_paths, "CREDENTIAL_STORES", ()),
            mock.patch.dict(os.environ, variables, clear=True),
        ):
            self.assertEqual(secret_reads.list_known_values(), frozenset({"hunter2", "letters"}))

    def test_an_unreadable_store_adds_nothing(self) -> None:
        unreadable = mock.patch.object(secret_paths, "CREDENTIAL_STORES", ("/no/such/store.json",))

        with unreadable, mock.patch.dict(os.environ, {"HOME": "/no/such/home"}, clear=True):
            self.assertEqual(secret_reads.list_known_values(), frozenset())


class FileContentTest(unittest.TestCase):
    def test_judges_json_by_its_keys(self) -> None:
        settings = json.dumps({"authToken": FAKE, "port": 6768})
        package = json.dumps({"scripts": {"auth:check": "node check.js", "token": "npm run token"}})

        self.assertTrue(secret_text.find_content_secrets(settings, "orca-runtime.json"))
        self.assertEqual(secret_text.find_content_secrets(package, "package.json"), [])

    def test_sample_copies_hold_no_secret(self) -> None:
        self.assertEqual(secret_text.find_content_secrets(f"API_KEY={FAKE}", ".env.example"), [])
        self.assertTrue(secret_text.find_content_secrets(f"API_KEY={FAKE}", ".env"))

    def test_stores_match_without_case(self) -> None:
        store = os.path.expanduser("~/Library/Application Support/Orca/orca-runtime.json")

        self.assertTrue(secret_reads.is_credential_store(store))
        self.assertFalse(secret_reads.is_credential_store(os.path.expanduser("~/Documents/notes.json")))


class CredentialStoreTest(unittest.TestCase):
    def test_credential_stores_match_the_read_deny_list(self) -> None:
        """The guards judge as stores exactly the files the app's settings refuse to read, so a command cannot copy,
        send, or print what the read tool may not open."""
        settings = json.loads(SETTINGS_FILE.read_text(encoding=ENCODING))
        read_rules = {rule for rule in settings["permissions"]["deny"] if rule.startswith(READ_RULE_PREFIX)}
        stores = (f"/{store}" if store.startswith("/") else store for store in secret_paths.CREDENTIAL_STORES)

        self.assertEqual(read_rules, {f"{READ_RULE_PREFIX}{store})" for store in stores})

    def test_the_stores_are_resolved_once_for_each_home_folder(self) -> None:
        """A long shell line judged each path against every store resolved again, 125,852 resolutions in one judgment
        (2026-12-29); they are now resolved once while the home folder and the store list stay the same, and anew
        for another home folder."""
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            secret_paths.clear_resolved_stores()
            with mock.patch.dict(os.environ, {"HOME": first}):
                found = [secret_paths.is_credential_store(f"{first}/notes-{index}.txt") for index in range(MANY_PATHS)]

                self.assertFalse(any(found))
                self.assertTrue(secret_paths.is_credential_store(f"{first}/.netrc"))
            with mock.patch.dict(os.environ, {"HOME": second}):
                self.assertFalse(secret_paths.is_credential_store(f"{first}/.netrc"))
                self.assertTrue(secret_paths.is_credential_store(f"{second}/.netrc"))
        self.assertEqual(secret_paths._compile_resolved_stores.cache_info().misses, 2)
        secret_paths.clear_resolved_stores()


class ComputerDenyRuleTest(unittest.TestCase):
    """A read deny rule in this computer's own settings.json counts as a store, so the shell cannot show what the read
    tool may not open."""

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.folder = os.path.realpath(self._directory.name)
        self.config = Path(self.folder, "config-home")
        self.private = Path(self.folder, "app-server")
        self.reader = self.config / "scripts" / MASKED_READER
        self.reader.parent.mkdir(parents=True)
        self.private.mkdir()
        self.reader.write_text("", encoding=ENCODING)
        (self.private / "values.txt").write_text("plain words", encoding=ENCODING)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def write_deny_rules(self, rules: list[object]) -> None:
        settings = {"permissions": {"deny": rules}}

        (self.config / "settings.json").write_text(json.dumps(settings), encoding=ENCODING)

    def list_reads(self, command: str) -> list[str]:
        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            calls = command_calls.expand_calls("Bash", {"command": command}, self.folder)

            return list(secret_reads.list_secret_reads(calls))

    def test_rules_from_home_or_root_become_stores(self) -> None:
        self.write_deny_rules(
            [
                "Edit(~/.config/app-server/**)",
                "Read(~/.config/app-server/**)",
                f"Read(/{self.private}/**)",
                "Read(./notes.txt)",
            ]
        )

        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            stores = secret_reads.list_credential_stores()

            self.assertTrue(secret_reads.is_credential_store(str(self.private / "values.txt")))
        self.assertEqual(
            stores[len(secret_paths.CREDENTIAL_STORES) :], ("~/.config/app-server/**", f"{self.private}/**")
        )

    def test_shell_reads_of_a_denied_folder_are_refused(self) -> None:
        commands = [
            "cat app-server/values.txt",
            "head -1 app-server/values.txt",
            "grep -r word app-server",
            "grep -r word .",
            "python3 -c \"print(open('app-server/values.pub').read())\"",
        ]

        (self.private / "values.pub").write_text("plain words", encoding=ENCODING)
        self.write_deny_rules([])
        self.assertEqual(self.list_reads(commands[0]), [])
        self.write_deny_rules([f"Read(/{self.private}/**)"])
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        self.assertEqual(self.list_reads("ls app-server"), [])

    def test_a_folder_above_a_denied_folder_counts_only_where_its_content_is_shown(self) -> None:
        """Moving into, measuring, or naming in code a folder that only holds a denied folder deeper down, as the home
        folder and the root do, shows nothing of it, while a search from there or code naming the denied folder, also
        by its last name alone, still counts (user decision 2026-12-20, "2. 추천대로 해줘": 좁혀서 빼기)."""
        other = Path(self.folder, "other")
        python = "python3 -c"
        cases = [
            (f"cd {self.folder}", False),
            (f"pushd {self.folder}", False),
            ("popd", False),
            ("pwd", False),
            (f"df -h {self.folder}", False),
            (f"{python} \"import os; print(os.path.join('{self.folder}', 'x'))\"", False),
            (f"{python} \"print(open('{other}/a.txt').read())\"", False),
            (f"{python} \"print('a/b'.split('/'))\"", False),
            (f"grep -r word {self.folder}", True),
            (f"cd {self.folder} && grep -r word .", True),
            ("cd app-server && cat values.txt", True),
            (f"{python} \"print(open('{self.folder}' + '/app-server/values.txt').read())\"", True),
            (f"{python} \"import os; print(open(os.path.join('{self.folder}', 'app-server', 'v.txt')).read())\"", True),
            (f"{python} \"print(open('{self.private}').read())\"", True),
        ]

        other.mkdir()
        self.write_deny_rules([f"Read(/{self.private}/**)"])
        for command, is_refused in cases:
            with self.subTest(command=command):
                self.assertEqual(bool(self.list_reads(command)), is_refused)

    def test_code_strings_meet_file_rules_and_store_ends_without_naming_the_home_folder(self) -> None:
        """A rule on files directly in a folder gives no folder name to match, so a home-folder rule does not refuse
        every path holding the user's name; a string that ends as a store's path does, its leading `/` left out, also
        under a folder rule written without `/**`; a rule on the root reads without failing (review of the code,
        2026-12-21). An end written with `./` or `//`, a store folder named alone, the folder of a rule on some of its
        files, and a file named as a home-folder rule names it count too, while the home folder alone does not (second
        review of the code, 2026-12-22)."""
        python = "python3 -c"
        own_path = Path(self.folder, "work", "a.txt")
        cases = [
            ([f"Read(/{self.folder}/secret-*.key)"], f"{python} \"print(open('{own_path}').read())\"", False),
            ([f"Read(/{self.folder}/secret-*.key)"], f"{python} \"print(open('/' + 'secret-1.key').read())\"", True),
            ([f"Read(/{self.private})"], f"{python} \"print(open('/app-server/values.txt').read())\"", True),
            ([f"Read(/{self.private})"], f"{python} \"import os; print(os.path.join('{self.folder}', 'x'))\"", False),
            ([], f"{python} \"print(open('/.config/gh/hosts.yml').read())\"", True),
            ([], f"{python} \"print(open('/.ssh/id_ed25519.pub').read())\"", False),
            ([], f"{python} \"print(open('./.config/gh/hosts.yml').read())\"", True),
            ([], f"{python} \"print(open('/.config//gh/hosts.yml').read())\"", True),
            ([], f"{python} \"import os; print(os.listdir('/.gnupg'))\"", True),
            (
                [f"Read(/{self.private}/*.key)"],
                f"{python} \"import os; print(os.path.join('x', '{self.private.name}', 'prod.key'))\"",
                True,
            ),
        ]

        for rules, command, is_refused in cases:
            self.write_deny_rules(rules)
            with self.subTest(rules=rules, command=command):
                self.assertEqual(bool(self.list_reads(command)), is_refused)
        self.write_deny_rules(["Read(~/secret-*.key)"])
        with mock.patch.dict(os.environ, {"HOME": self.folder}):
            home_file = f"{python} \"from pathlib import Path; print(Path.home() / 'secret-1.key')\""

            self.assertTrue(self.list_reads(home_file))
            self.assertFalse(self.list_reads(f"{python} \"import os; print(os.path.expanduser('~'))\""))
        self.write_deny_rules(["Read(//*)"])
        root_rule_command = f"{python} \"import os; print(os.path.join('{self.folder}', 'x'))\""

        self.assertIsInstance(self.list_reads(root_rule_command), list)

    def test_rules_read_as_claude_code_reads_them(self) -> None:
        outside = Path(self.folder, "outside.txt")
        cases = [
            ("x/**/*.txt", "x/a.txt", True),
            ("x/**/*.txt", "x/deep/a.txt", True),
            ("x/**/*.txt", "x/a.json", False),
            ("plain", "plain/inner/a.txt", True),
            ("plain", "plainer/a.txt", False),
            ("keys/*", "keys/a", True),
            ("keys/*", "keys/sub/a", False),
        ]

        outside.write_text("plain words", encoding=ENCODING)
        (self.private / "link.txt").symlink_to(outside)
        for rule, path, denied in cases:
            self.write_deny_rules([f"Read(/{self.private}/{rule})"])
            with self.subTest(rule=rule, path=path), mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
                self.assertEqual(secret_reads.is_denied_here(str(self.private / path)), denied)
        self.write_deny_rules([f"Read(/{self.private}/**)"])
        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            self.assertTrue(secret_reads.is_denied_here(str(self.private / "link.txt")))
            self.assertTrue(secret_reads.is_denied_here(self.folder))
            self.assertFalse(secret_reads.is_denied_here(str(outside)))

    def test_settings_of_the_wrong_shape_raise(self) -> None:
        wrong = [
            "{",
            "[]",
            '{"permissions": []}',
            '{"permissions": {"deny": "Read(~/x)"}}',
            '{"permissions": {"deny": [7]}}',
        ]

        for text in wrong:
            (self.config / "settings.json").write_text(text, encoding=ENCODING)
            with self.subTest(text=text), mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
                self.assertRaises(ValueError, secret_reads.list_credential_stores)

    def test_settings_without_deny_rules_add_none(self) -> None:
        for text in ["{}", '{"permissions": {}}']:
            (self.config / "settings.json").write_text(text, encoding=ENCODING)
            with self.subTest(text=text), mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
                self.assertEqual(secret_reads.list_credential_stores(), secret_paths.CREDENTIAL_STORES)


class MaskCommandTextTest(unittest.TestCase):
    def test_masks_every_copy_of_a_typed_value(self) -> None:
        """A hook's reason quotes the whole line, which may use the typed value again (review of the commit,
        2026-12-01)."""
        for text in [
            f'{SECRET_NAME}={TYPED_VALUE}; curl -H "x: {TYPED_VALUE}" https://example.invalid',
            f"export {SECRET_NAME}+={TYPED_VALUE}",
        ]:
            with self.subTest(text=text):
                self.assertNotIn(TYPED_VALUE, secret_text.mask_command_text(text))

    def test_a_short_typed_value_is_masked_only_where_it_is_typed(self) -> None:
        """A value of a few letters also appears as other words, such as a branch name."""
        masked = secret_text.mask_command_text(
            f"{SECRET_NAME}={SHORT_TYPED_VALUE}; git push origin {SHORT_TYPED_VALUE}"
        )

        self.assertNotIn(f"{SECRET_NAME}={SHORT_TYPED_VALUE}", masked)
        self.assertTrue(masked.endswith(f"git push origin {SHORT_TYPED_VALUE}"))


class SecretFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.folder = os.path.realpath(self._directory.name)
        self.write(".env", f"API_KEY={FAKE}\n")
        self.write("config.json", json.dumps({"authToken": FAKE, "port": 6768}))
        self.write("package.json", json.dumps({"scripts": {"auth:check": "node check.js", "token": "npm run t"}}))
        self.write("notes.txt", "plain words")
        self.write(".env.example", f"API_KEY={FAKE}\n")
        self.write("id_ed25519.pub", "ssh-ed25519 public")
        self.write(
            "package-lock.json", json.dumps({"packages": {"node_modules/auth": {"bin": {"auth": "dist/index.mjs"}}}})
        )
        self.write("server.json", json.dumps({"key": "./certs/server.key", "cert": "certs/server.crt"}))
        self.write("docker.json", json.dumps({"auths": {"registry": {"auth": f"{FAKE[:20]}/{FAKE[20:]}"}}}))

    def tearDown(self) -> None:
        self._directory.cleanup()

    def write(self, name: str, text: str) -> None:
        Path(self.folder, name).write_text(text, encoding=ENCODING)

    def find_kind(self, path: str, is_local: bool = True) -> str | None:
        finding = secret_reads.find_secret_file(path, self.folder, is_local)

        return finding.kind.name if finding else None

    def test_judges_names_content_and_samples(self) -> None:
        cases = {
            ".env": "NAME",
            "config.json": "CONTENT",
            "package.json": None,
            "package-lock.json": None,
            "server.json": None,
            "docker.json": "CONTENT",
            "notes.txt": None,
            ".env.example": None,
            "id_ed25519.pub": None,
            "orca-runtime.json": "NAME",
            "device.token": "NAME",
            "missing.json": None,
        }

        for name, kind in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.find_kind(name), kind)

    def test_the_read_guard_and_the_shell_parser_judge_a_file_alike(self) -> None:
        """Both judge a local file through secret_paths.find_file_secret, so a file the read guard hides is a file the
        shell parser refuses to run (review of the commit, 2026-12-01)."""
        for name in ["config.json", ".env", "device.token", "package.json", "id_ed25519.pub", "missing.json"]:
            path = os.path.join(self.folder, name)
            read_content = functools.partial(secret_paths.read_file_bytes, path)

            with self.subTest(name=name):
                self.assertEqual(
                    secret_reads.find_secret_file(path, self.folder, True),
                    secret_paths.find_file_secret(path, read_content),
                )

    def test_judges_both_ends_of_a_link(self) -> None:
        os.symlink(".env", Path(self.folder, "plain.txt"))
        os.symlink("notes.txt", Path(self.folder, "linked.env"))

        self.assertEqual(self.find_kind("plain.txt"), "NAME")
        self.assertEqual(self.find_kind("linked.env"), "NAME")

    def test_other_machines_are_judged_by_name_alone(self) -> None:
        finding = secret_reads.find_secret_file(".env", None, False)

        self.assertEqual((finding.kind.name, finding.path), ("NAME", ".env"))
        self.assertEqual(self.find_kind("config.json", False), "POSSIBLE")
        self.assertFalse(secret_reads.find_secret_file("config.json", None, False).is_certain())
        self.assertIsNone(secret_reads.find_secret_file("https://example.com/.env", self.folder, True))

    def test_devices_binary_files_and_folders_outside_stores_are_skipped(self) -> None:
        Path(self.folder, "store.json").write_bytes(b"\0" + f'{{"authToken": "{FAKE}"}}'.encode(ENCODING))

        self.assertIsNone(self.find_kind("/dev/stdout"))
        self.assertIsNone(self.find_kind("store.json"))
        self.assertIsNone(self.find_kind("."))

    def test_a_store_folder_counts_whole(self) -> None:
        inner = Path(self.folder, "keys", "private")
        inner.mkdir(parents=True)

        with mock.patch.object(secret_paths, "CREDENTIAL_STORES", (f"{self.folder}/keys/**",)):
            self.assertEqual(self.find_kind(str(inner)), "STORE")
            self.assertEqual(self.find_kind("keys"), "STORE")
            self.assertIsNone(self.find_kind("."))

    def test_a_name_too_long_for_the_system_names_no_file(self) -> None:
        """A long argument that only looks like a name, such as a search pattern, is no file rather than a failure,
        whether one part or the whole path is too long, in the bypass guard's secret check and the commit check
        alike (the bypass guard's error lines, 2026-12-05)."""
        pattern = "def _expand|" * 40
        deep = "/".join(["folder" * 40] * 30)

        for name in [f"{pattern}.json", f"{deep}/config.json", f"{self.folder}/{deep}/{pattern}.json"]:
            with self.subTest(length=len(name)):
                self.assertIsNone(self.find_kind(name))
                self.assertIsNone(secret_files.read_file_head(name))

    def test_a_file_deeper_than_the_path_limit_is_still_read(self) -> None:
        """A file whose whole path is longer than the system takes in one call, which a program in a nearby folder
        can still open, is judged by its content like any other."""
        path = self.make_deep_file("deep")

        self.assertGreater(len(path), LONG_PATH_LENGTH)
        self.assertEqual(self.find_kind(path), "CONTENT")

    def test_a_long_path_that_ends_in_a_slash_or_holds_only_slashes_names_no_file(self) -> None:
        """A path that ends in a slash names a folder, so a file there is no file, as for `open`; one made of slashes
        alone is the top folder."""
        path = self.make_deep_file("slash")

        for name in [f"{path}/", "/" * (LONG_PATH_LENGTH + 100), f"{os.path.dirname(path)}/"]:
            with self.subTest(name=name[-20:]):
                self.assertIsNone(secret_paths.read_file_bytes(name))

    def test_a_link_that_makes_the_path_too_long_is_not_read_as_no_file(self) -> None:
        """A short name whose link target makes the path too long while it is followed still names a file (POSIX
        `open`, ENAMETOOLONG; macOS counts the link and the rest of the path together), so the read raises or reads
        the file and never reports it missing (review of the code, 2026-12-05)."""
        real = Path(self.folder, "real")

        real.mkdir()
        (real / CONFIG_NAME).write_text(json.dumps({"authToken": FAKE}), encoding=ENCODING)
        os.symlink("./" * 500 + "real", Path(self.folder, "b"))
        os.symlink("./" * 400 + "b/" + "./" * 100 + CONFIG_NAME, Path(self.folder, "a"))
        path = self.folder + "/." * (LONG_PATH_LENGTH // 2) + "/a"

        try:
            content = secret_paths.read_file_bytes(path)
        except OSError:
            content = b"raised"
        self.assertIsNotNone(content)

    def test_a_folder_it_may_only_search_still_leads_to_the_file(self) -> None:
        """Following a path needs only search permission on each folder, so a folder whose list cannot be read still
        leads to a file there (POSIX `open`, O_SEARCH)."""
        path = self.make_deep_file("search-only")
        locked = Path(self.folder, "search-only")

        locked.chmod(SEARCH_ONLY_MODE)
        try:
            self.assertEqual(self.find_kind(path), "CONTENT")
        finally:
            locked.chmod(OPEN_FOLDER_MODE)

    def test_a_long_path_raises_any_other_failure(self) -> None:
        path = self.make_deep_file("unreadable", UNREADABLE_MODE)

        with self.assertRaises(PermissionError):
            secret_paths.read_file_bytes(path)

    def test_a_long_path_leaves_no_folder_open(self) -> None:
        """Every folder opened on the way is closed, also when closing one of them fails (review of the code,
        2026-12-05)."""
        path = self.make_deep_file("closing")
        before = count_open_files()

        for name in [path, f"{path}.missing", os.path.dirname(path), f"{path}/"]:
            secret_paths.read_file_bytes(name)
        self.assertEqual(count_open_files(), before)
        with mock.patch.object(os, "close", side_effect=make_close_failing_once()):
            with self.assertRaises(OSError):
                secret_paths.read_file_bytes(path)
        self.assertEqual(count_open_files(), before)

    def make_deep_file(self, top: str, mode: int = FILE_MODE) -> str:
        """A secret-holding config file under `top` whose whole path is longer than the system takes in one call."""
        parts = [top, *["d" * 200] * 25]
        folder = os.open(self.folder, FOLDER_FLAGS)

        try:
            for part in parts:
                os.mkdir(part, dir_fd=folder)
                previous, folder = folder, os.open(part, FOLDER_FLAGS, dir_fd=folder)

                os.close(previous)
            handle = os.open(CONFIG_NAME, os.O_WRONLY | os.O_CREAT, mode, dir_fd=folder)

            with os.fdopen(handle, "w", encoding=ENCODING) as file:
                file.write(json.dumps({"authToken": FAKE}))
        finally:
            os.close(folder)
        return os.path.join(self.folder, *parts, CONFIG_NAME)

    def test_a_file_it_cannot_read_raises(self) -> None:
        secret = Path(self.folder, "settings.json")
        secret.write_text("{}", encoding=ENCODING)
        secret.chmod(0)

        try:
            with self.assertRaises(PermissionError):
                secret_reads.find_secret_file(str(secret), self.folder, True)
        finally:
            secret.chmod(0o600)


class ShellReadTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.folder = os.path.realpath(self._directory.name)
        self.config = Path(self.folder, "config-home")
        self.reader = self.config / "scripts" / MASKED_READER
        self.reader.parent.mkdir(parents=True)
        self.reader.write_text("", encoding=ENCODING)
        Path(self.folder, ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        Path(self.folder, "config.json").write_text(json.dumps({"authToken": FAKE}), encoding=ENCODING)
        Path(self.folder, "notes.txt").write_text("plain words", encoding=ENCODING)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def list_reads(self, command: str) -> list[str]:
        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            calls = command_calls.expand_calls("Bash", {"command": command}, self.folder)

            return list(secret_reads.list_secret_reads(calls))

    def test_refuses_programs_that_show_a_secret_file(self) -> None:
        commands = [
            "cat .env",
            "head -3 config.json",
            "grep -i token .env",
            "rg -n API_KEY .env",
            "sed -n 1p .env",
            "awk -F= '{print $1}' .env",
            "jq -r .authToken config.json",
            "cat < .env",
            "cp .env /dev/stdout",
            "git diff .env",
            """python3 -c "print(open('.env').read())\"""",
            "ssh laptop cat .env",
            "python3 scripts/masked-read.py .env",
            "cut -d= -f2 .en*",
            'F=.env; cat < "$F"',
            "unzip -p backup.zip .env",
            "tar -xOf backup.tar .env",
            "perl -i.bak -ne 'warn $_' .env",
            "git show HEAD:.env",
            f"curl file://{self.folder}/.env",
            "ssh laptop cat /home/alice/.npmrc",
            f"python3 -c'print(1)' {self.reader} .env",
            "find . -name .env -exec cat {} +",
            "ssh laptop \"find ~ -name '.env*' -not -path '*/node_modules/*' -exec cat {} +\"",
            "wc --files0-from=.env",
            "du --files0-from .env",
            "du --files0=.env",
            "file -f .env",
            "file --files-from .env",
            "file -m .env notes.txt",
            "find -files0-from .env -print",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_a_line_that_runs_a_secret_file_is_not_followed(self) -> None:
        """The parser refuses to follow a credential file a line runs as shell code, so the guard's failure policy
        refuses the line instead of passing it (plan-secret-mask-v2, 2026-12-01)."""
        for command in ["source .env", ". ./.env", "bash .env"]:
            with self.subTest(command=command), self.assertRaises(shell_command.SecretCodeError):
                self.list_reads(command)

    def test_passes_programs_that_use_move_or_edit_a_secret_file(self) -> None:
        commands = [
            "grep .env notes.txt",
            "docker run --env-file .env image",
            "docker run --env-file=.env image",
            "docker run -it --env-file .env image",
            "docker run --rm -it --env-file=.env image",
            "curl -s --netrc-file .netrc https://example.com",
            "kubectl get pods -A --kubeconfig .kube/config",
            "uv run -q --env-file .env python x.py",
            "grep -rC2 --exclude=.env KEY .",
            "grep -rnC2 --exclude=.env KEY .",
            "curl -K .env https://example.com",
            "cp .env backup.env",
            "sed -i '' s/a/b/ .env",
            "git add .env",
            "ls -la .env",
            "env",
            "git commit -m 'load the .env file'",
            "ssh -i ~/.ssh/id_ed25519 laptop true",
            f"python3 {self.reader} .env",
            "ssh laptop python3 ~/.claude/scripts/masked-read.py .env",
            "echo 'x < .env'",
            "wc -l < .env",
            "grep -e .env notes.txt",
            "grep -e.env notes.txt",
            "grep -ve.env -A3 -m5 notes.txt",
            "rg -e .env notes.txt",
            "sed -e.env notes.txt",
            "diff --label .env notes.txt notes.txt",
            "diff -L.env notes.txt notes.txt",
            'for f in .env; do mv "$f" /tmp/x; done',
            "find . -name .env",
            "find ~ -name '*.jsonl' -not -path '*/node_modules/*'",
            "ssh laptop \"find ~ -name '*.jsonl' -not -path '*/node_modules/*'\"",
            "ssh laptop \"find ~ -name '*.jsonl' ! -name '.env*' -exec wc -l {} +\"",
            "find . -path '*/.e*' -prune -o -name '*.txt' -exec cat {} +",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_passes_searches_that_leave_a_secret_file_out(self) -> None:
        """The values of options that skip files, the globs ripgrep and ugrep skip, and Git's excluding pathspecs name
        no file the call shows (2026-12-17, after a search that left `.env` out was refused)."""
        commands = [
            "grep -r --exclude=.env KEY .",
            "grep -r --exclude .env KEY .",
            "grep -rn --exclude=.env --exclude=config.json KEY .",
            "ggrep -r --exclude=.env KEY .",
            "ugrep -r --exclude=.env KEY .",
            "ag --ignore .env KEY",
            "ack --ignore-file=is:.env --ignore-file=is:config.json KEY",
            "rg -g '!.env' KEY",
            "rg --glob='!.env' --glob '!config.json' KEY .",
            "ugrep -r -g '^.env,!config.json' KEY .",
            "diff -r -x .env a b",
            "diff -r --exclude=.env a b",
            "git grep KEY -- . ':!.env'",
            "git grep KEY -- . ':(exclude).env' ':^config.json'",
            "tree -a -I .env",
            "tree -a -I .env -- notes.txt",
            'ssh laptop "grep -r --exclude=.env KEY ~/project"',
            "grep -C 3 --exclude=.env KEY .",
            "diff -rux .env a b",
            "rg -ig '!.env' KEY .",
            "ack --ignore-file=is:.env KEY",
            "find . -name .env -prune -o -exec cat {} +",
            "find . \\( -name .env -prune \\) -o -type f -exec cat {} +",
            "find . -type f ! -name .env -exec cat {} +",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_refuses_searches_that_keep_or_read_a_secret_file(self) -> None:
        commands = [
            "grep -r --include=.env KEY .",
            "grep -f .env notes.txt",
            "grep --exclude-from=.env KEY notes.txt",
            "grep --exclude=notes.txt KEY .env",
            "ggrep KEY .env",
            "diff -X .env notes.txt notes.txt",
            "diff -x notes.txt .env notes.txt",
            "rg -g .env KEY .",
            "rg --glob=.env KEY .",
            "ugrep -r -g 'notes.txt,.env' KEY .",
            "git grep KEY -- .env",
            "GIT_LITERAL_PATHSPECS=1 git grep KEY -- ':!.env'",
            "git --literal-pathspecs grep KEY -- ':!.env'",
            "tree --fromfile .env",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_passes_loops_and_shell_words_that_show_no_file(self) -> None:
        """A loop's list shows nothing when every call of the line keeps names only, and shell words that set, test,
        or leave names show no file (2026-12-17, after a size count over `.gemini/*` was refused)."""
        commands = [
            'for d in .e*; do du -sk "$d"; done',
            'for d in .e* notes.txt; do echo "$d"; done',
            'for d in .e*; do wc -l < "$d"; done',
            'for d in .e*; do s=$(du -sk "$d"); echo "$s"; done',
            'cd ~ && for d in .e*; do [ -f "$d" ] && echo "$d" | cut -c1-3; done | head -5',
            "ssh laptop 'for d in .gemini/*; do du -sk \"$d\"; done'",
            "export ENV_FILE=.env",
            "declare -r ENV_FILE=.env",
            "readonly ENV_FILE=.env",
            "f() { local name=.env; }; f",
            "case .env in *.env) true;; esac",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_refuses_loops_that_show_a_secret_file(self) -> None:
        """A loop over a wildcard still counts when a call of the line may show what its names hold: one that reads
        them as input, runs them, or takes names from its own input (2026-12-17)."""
        commands = [
            'for d in .e*; do cat "$d"; done',
            'for d in notes.txt .env; do cat "$d"; done',
            "ssh laptop 'for d in .gemini/*; do cat \"$d\"; done'",
            "cat .e*",
            'for d in .e*; do echo "$(< "$d")"; done',
            'for d in .e*; do x=$(<"$d"); echo "$x"; done',
            'for d in .e*; do while read l; do echo "$l"; done < "$d"; done',
            'for d in .e*; do source "$d"; done',
            'for d in .e*; do echo "$d"; done | xargs cat',
            'for d in notes.txt .env; do echo "$d"; done | xargs cat',
            'for d in .e*; do echo "$d"; done | xargs head',
            'for d in .e*; do echo "$d"; done | xargs uniq',
            'for d in .e*; do echo "$d"; done | xargs cut -c1-200',
            "ssh laptop 'for d in ~/.ssh/*; do find \"$d\" -type f | xargs uniq; done'",
            'for d in .e*; do du --files0-from="$d"; done',
            'for d in .e*; do file -f "$d"; done',
            'for d in .e*; do echo "$d"; done | python3 -c "import sys"',
            'for d in .e*; do rm "$d"; done',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_refuses_a_secret_file_read_by_input_redirections_alone(self) -> None:
        """A command of input redirections alone reads them: bash's `$(< file)` is `$(cat file)`, and zsh shows a lone
        `< file` through `more` (2026-12-17)."""
        commands = ['echo "$(< .env)"', "x=$(<.env)", "< .env"]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        self.assertEqual(self.list_reads('echo "$(< notes.txt)"'), [])

    def test_refuses_a_file_after_an_option_end_or_a_repeated_option(self) -> None:
        """An option takes the next word as its value whatever it looks like, also one in a group of short letters or
        holding its value, the words after "--" are files, and a file a short option holds after its letter counts as
        one given in two words, so each of these shows .env (reviews of plan v1 and of the code, 2026-12-17)."""
        commands = [
            "grep -s -e . -- --exclude .env",
            "ugrep -e . -- --exclude .env",
            "ag . -- --ignore .env",
            "grep -e . --exclude --exclude .env",
            "rg -e . -g -g .env",
            "ugrep -e . -g -g .env",
            "diff -x -x .env notes.txt",
            "ag . --ignore --ignore .env",
            "ack . --ignore-dir --ignore-dir .env",
            "export GIT_LITERAL_PATHSPECS=1; git grep KEY -- ':!.env'",
            "grep -v -e --exclude .env",
            "ugrep -v -e --exclude .env",
            "grep -ve --exclude .env",
            "grep -v -e --exclude=.env .env",
            "grep -v --label --exclude KEY .env",
            "grep -v -efoo .env",
            "grep -v -- -x .env",
            "rg -v -e -g .env",
            "rg -v -e '-g!.env' .env",
            "rg -v -- -x .env",
            "rg --hidden -g .env KEY .",
            "rg --hidden -ig .env KEY .",
            "rg --hidden -g=.env KEY .",
            "diff -u -L -x .env /dev/null",
            "ack -v --match --ignore-dir .env",
            "sed -e -n .env",
            "grep -f.env notes.txt",
            "grep -vf.env notes.txt",
            "rg -f.env notes.txt",
            "sed -f.env notes.txt",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_refuses_tree_and_function_forms_that_show_a_file(self) -> None:
        """tree copies a file into its HTML or prints comments from one, also with a shortened option, and a function
        definition's input redirection reads on each call (review of plan v1, 2026-12-17)."""
        commands = [
            "tree -H . --hintro=.env",
            "tree -H . --houtro=.env",
            "tree --infofile=.env",
            "tree -H . --hin=.env",
            'for d in .e*; do tree -H . --hintro="$d"; done',
            "f() { cat; } < .env; f",
            'for d in .e*; do true() { head; } < "$d"; true; done',
            "tree --fromfile=.env",
            "tree --from=.env",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        self.assertEqual(self.list_reads("tree -a -I .env"), [])
        self.assertEqual(self.list_reads("tree -a -I .env -- --info"), [])

    def test_refuses_find_tests_that_leave_nothing_out(self) -> None:
        """A negated test that is the value of the test before it, a `-prune` without `-o`, which is true and lets a
        later `-exec` run on what it matched, a test after the `-exec`, and any test before GNU find's `,` list,
        which runs what follows it on every file, leave out nothing (review of the code, 2026-12-17)."""
        commands = [
            "find . -name ! -name .env -exec cat {} +",
            "find . -name .env -prune -exec cat {} +",
            "find . -exec cat {} + -name .env -prune -o -print",
            "find . ! ! -name .env -exec cat {} +",
            "find . ! -name .env -o -exec cat {} +",
            "find . ! -name .env -prune -o -exec cat {} +",
            "find . -fprintf /dev/null ! -name .env -exec cat {} +",
            "find . \\( -name .env -prune -o -true \\) -exec cat {} +",
            "find . ! -name .env -exec cat {} \\; -name .env -exec cat {} \\;",
            "find . -name .env -prune -o -print , -exec cat {} +",
            "find . \\( -name .env -o -name x \\) -prune -o -type f , -exec cat {} +",
            "find . ! -name .env , -exec cat {} +",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_passes_find_expressions_that_leave_a_secret_file_out(self) -> None:
        """find's expression is read from the left: tests `-prune -o` cuts off at its start, alone or in one group,
        and tests an odd number of negations turns around in an expression joined by "and" leave the file out
        (review of the code, 2026-12-17)."""
        commands = [
            "find . -name .env -prune -o -type f -exec grep X {} +",
            "find . -type f ! -name .env -exec cat {} +",
            "find . \\( -name .env -o -name '*.pem' \\) -prune -o -exec cat {} +",
            "find . \\( -name .env -prune \\) -o -exec cat {} +",
            "find . -not -name .env -type f -exec cat {} +",
            "find -L . -maxdepth 2 ! -name .env ! -name '*.pem' -exec cat {} +",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_reads_options_as_every_build_of_the_program_does(self) -> None:
        """A letter one build of grep reads as a flag and another with a value, as macOS grep's `-O` and ugrep's,
        keeps the next word, a lone "-" is grep's pattern, and a long option's value may look like an option, so the
        file each line searches stays (review of the code, 2026-12-17)."""
        commands = [
            "grep -v -e PAT -Oe --exclude .env",
            "grep -v -e PAT -Je --exclude .env",
            "grep -v - .env",
            "grep -- - .env",
            "rg -v - .env",
            "rg -v --replace --config KEY .env",
        ]
        left_out = [
            "grep -r -O --exclude=.env KEY .",
            "grep -r -m 3 --exclude .env KEY .",
            "ugrep -r -O py --exclude .env KEY .",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        for command in left_out:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_store_ends_are_compiled_once_for_many_paths(self) -> None:
        """Paths on another machine are matched to the ends of the stores' paths; matching each end alone compiled it
        again for every path once there were more ends than fnmatch keeps compiled, which made uv's installer take
        35 seconds to judge (2026-12-17)."""
        compile_ends = secret_reads._compile_store_ends
        command = "ssh laptop cat " + " ".join(f"file{index}.txt" for index in range(MANY_PATHS))

        compile_ends.cache_clear()
        self.list_reads(command)
        self.assertEqual(compile_ends.cache_info().misses, 1)

    def test_text_for_another_machine_is_read_once(self) -> None:
        """The guard's read check and its mark check each read the text a call hands `ssh`; reading it again for each
        made uv's installer take a third longer to judge when the reading's cache sat on the wrong function
        (2026-12-17)."""
        read_bare = shell_command.expand_bare_command
        command = "ssh laptop cat notes.txt"

        read_bare.cache_clear()
        self.list_reads(command)
        self.list_reads(command)
        self.assertEqual(read_bare.cache_info().misses, 1)

    def test_refuses_commands_that_print_stored_credentials_but_not_their_help(self) -> None:
        self.assertEqual(self.list_reads("gh auth token"), ["`gh auth token` prints stored credentials"])
        self.assertTrue(self.list_reads("security find-generic-password -s service -w"))
        self.assertEqual(self.list_reads("gh auth token --help"), [])

    def test_every_form_of_a_gh_credential_print_counts(self) -> None:
        """`--show-token` with a value, a bundle such as `-at`, `config get oauth_token`, a key known only when the
        line runs, and the hidden `auth git-credential` print the token too (follow-up of 2026-12-22, after they
        passed); `-ht` gives `-h` the value `t`, so it shows none."""
        for command in gh_command_classes.CREDENTIAL_PRINTING_LINES:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        for command in gh_command_classes.CREDENTIAL_SAFE_LINES:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_the_bypass_guard_shares_the_masked_reader_exception(self) -> None:
        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            reader = command_calls.expand_calls("Bash", {"command": f"python3 {self.reader} .env"}, self.folder)
            shown = command_calls.expand_calls("Bash", {"command": "cat .env"}, self.folder)

            self.assertEqual([secret_reads.uses_secret(call) for call in reader], [False])
            self.assertEqual([secret_reads.uses_secret(call) for call in shown], [True])


class FolderReadTest(unittest.TestCase):
    """A call that reads every file under a folder shows the secret files there, which no word of it names
    (follow-up of 2026-12-17: `find . -exec cat {} +` passed in a folder holding `.env`), unless the program's own
    rules leave them out or it shows only names."""

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.folder = os.path.realpath(self._directory.name)
        Path(self.folder, "sub", "deeper").mkdir(parents=True)
        Path(self.folder, ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        Path(self.folder, "sub", ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        Path(self.folder, "notes.txt").write_text("plain words", encoding=ENCODING)
        Path(self.folder, "sub", "deeper", "notes.txt").write_text("plain words", encoding=ENCODING)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def list_reads(self, command: str, folder: str | None = None) -> list[str]:
        calls = command_calls.expand_calls("Bash", {"command": command}, folder or self.folder)

        return list(secret_reads.list_secret_reads(calls))

    def make_clean_folder(self) -> Path:
        clean = Path(self.folder, "clean")
        clean.mkdir()
        Path(clean, "notes.txt").write_text("plain words", encoding=ENCODING)

        return clean

    def test_refuses_reads_of_every_file_under_a_folder_holding_a_secret(self) -> None:
        commands = [
            "find . -exec cat {} +",
            "find . -type f -exec cat {} +",
            "find sub -exec head {} +",
            "find . -execdir cat {} +",
            "find . -exec cp {} /dev/stdout ';'",
            "find . -exec wc -l {} + -exec cat {} +",
            "find . -name '*.txt' -o -exec cat {} +",
            "find s* -exec cat {} +",
            "find . -maxdepth 1 -exec cat {} +",
            "grep -r KEY .",
            "grep -r KEY",
            "grep -R KEY sub",
            "grep -d recurse KEY .",
            "grep --directories recurse KEY .",
            "grep --dir=recurse KEY .",
            "grep -drecurse KEY .",
            "grep -r -e KEY sub notes.txt",
            "grep -r --exclude-dir=.env KEY .",
            "grep -r --exclude=.env --include='.*' KEY .",
            "grep -r KEY *",
            "rgrep KEY .",
            "egrep -rn KEY .",
            "ugrep -r KEY .",
            "rg --hidden KEY",
            "rg -uu KEY .",
            "rg -. KEY",
            "rg -g '.env' KEY",
            "rg -g '!.env' -g '*' KEY .",
            "ag --hidden KEY",
            "ag -u KEY .",
            "ack KEY",
            "ack --ignore-dir=.env KEY",
            "diff -r . sub",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_passes_reads_that_leave_the_secrets_out_or_show_only_names(self) -> None:
        commands = [
            "grep -rl KEY .",
            "grep -rc KEY .",
            "grep -rq KEY .",
            "grep -r --files-with-matches KEY .",
            "grep -r --exclude=.env KEY .",
            "grep -r --exclude='.*' KEY .",
            "grep -r --include='*.txt' KEY .",
            "grep -r KEY notes.txt",
            "grep -r -e -l KEY notes.txt",
            "grep KEY notes.txt",
            "rg KEY",
            "rg -l --hidden KEY .",
            "rg --files --hidden",
            "rg --hidden -g '!.env' KEY .",
            "rg --hidden -g '*.txt' KEY .",
            "git log | rg KEY",
            "rg KEY < notes.txt",
            "ag KEY",
            "ack --ignore-file=is:.env KEY .",
            "find . -name '*.txt' -exec cat {} +",
            "find . ! -name .env -exec cat {} +",
            "find . -not -name '.env' -exec cat {} +",
            "find . -path '*/.env' -prune -o -exec cat {} +",
            "find . -exec grep -l KEY {} +",
            "find . -exec wc -l {} +",
            "find . -exec rm {} +",
            "find . -name '*.txt' -print",
            "find sub/deeper -exec cat {} +",
            "diff -rq . sub",
            "diff -r -x .env . sub",
            'ssh laptop "grep -r KEY ~/project"',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])

    def test_a_grep_with_its_own_pattern_option_lets_a_dash_word_be_the_pattern(self) -> None:
        """`-e -l` gives `-l` as the pattern, so the search prints lines, and `--` ends the options."""
        self.assertTrue(self.list_reads("grep -r -e -l ."))
        self.assertTrue(self.list_reads("grep -r -- -l ."))

    def test_finds_a_key_by_its_head_and_a_store_by_its_place(self) -> None:
        clean = self.make_clean_folder()
        key_text = "-----BEGIN " + "PRIVATE KEY-----\n" + make_fake(64) + "\n"
        Path(clean, "server.key").write_text(key_text, encoding=ENCODING)

        self.assertEqual(len(self.list_reads("grep -r KEY .", str(clean))), 1)
        Path(clean, "server.key").write_text("plain words", encoding=ENCODING)
        self.assertEqual(self.list_reads("grep -r KEY .", str(clean)), [])

    def test_a_link_counts_only_for_a_program_that_follows_it(self) -> None:
        clean = self.make_clean_folder()
        outside = Path(self.folder, "sub")
        Path(clean, "linked").symlink_to(outside, target_is_directory=True)
        Path(clean, "loop").symlink_to(clean, target_is_directory=True)

        self.assertTrue(self.list_reads("grep -R KEY .", str(clean)))
        self.assertTrue(self.list_reads("find -L . -exec cat {} +", str(clean)))
        self.assertTrue(self.list_reads("diff -r . ../sub", str(clean)))
        self.assertEqual(self.list_reads("grep -r KEY .", str(clean)), [])
        self.assertEqual(self.list_reads("find . -exec cat {} +", str(clean)), [])

    def test_a_linked_secret_file_counts_by_where_it_leads_for_a_program_that_opens_it(self) -> None:
        """grep and ripgrep skip a link to a file unless told to follow links, while the program find runs opens the
        link (checked on this Mac, 2026-12-29); judging every link by where it leads refused `rg -n KEY` across the
        notes folder, whose links lead to settings files (7-day replay, 2026-12-29)."""
        clean = self.make_clean_folder()
        Path(clean, "settings-copy").symlink_to(Path(self.folder, ".env"))

        self.assertTrue(self.list_reads("find . -exec cat {} +", str(clean)))
        self.assertTrue(self.list_reads("rg -L --hidden KEY .", str(clean)))
        self.assertTrue(self.list_reads("grep -rS KEY .", str(clean)))
        self.assertEqual(self.list_reads("grep -r KEY .", str(clean)), [])
        self.assertEqual(self.list_reads("rg --hidden KEY .", str(clean)), [])

    def test_a_folder_reached_by_two_links_is_walked_under_each(self) -> None:
        """A folder walked once by its identity was skipped where a second link led to it, so a glob that skipped
        the first path hid the second (review of the code, 2026-12-29); only a link back to a folder above stops."""
        clean = self.make_clean_folder()
        Path(clean, "real").mkdir()
        Path(clean, "real", ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        Path(clean, "zlink").symlink_to(Path(clean, "real"), target_is_directory=True)
        Path(clean, "real", "loop").symlink_to(clean, target_is_directory=True)

        self.assertTrue(self.list_reads("rg -L --hidden -g '!real/**' KEY .", str(clean)))
        self.assertEqual(self.list_reads("rg -L --hidden -g '!real/**' -g '!zlink/**' KEY .", str(clean)), [])

    def test_a_link_beyond_which_git_answers_nothing_leaves_the_ignore_rules_in_force(self) -> None:
        """Git refuses a whole check-ignore question holding a path beyond a link, as `linked/inner/` is here, which
        left the ignored folder asked beside it walked and its files read (review of the code, 2026-12-29)."""
        clean = self.make_clean_folder()
        outside = Path(self.folder, "sub", "deeper")
        Path(outside, "inner", "innermost").mkdir(parents=True)
        Path(clean, "package", "vendor").mkdir(parents=True)
        Path(clean, "package", "vendor", ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        Path(clean, ".gitignore").write_text("vendor/\n", encoding=ENCODING)
        Path(clean, "linked").symlink_to(outside, target_is_directory=True)
        subprocess.run(["git", "init", "-q", str(clean)], check=True)

        self.assertEqual(self.list_reads("rg -L --hidden KEY .", str(clean)), [])
        self.assertTrue(self.list_reads("rg -L --hidden --no-ignore KEY .", str(clean)))

    def test_patterns_are_matched_as_the_program_reads_them(self) -> None:
        """find and grep read a pattern with fnmatch(3), where "\\" makes the next character plain and "[^" turns a
        class around, which Python's fnmatch reads otherwise; an include pattern holding "/" keeps every file here,
        and ag's depth counts the folders below the one searched (review of the code, 2026-12-29)."""
        refused = [
            "find . -name '\\.e*' -exec cat {} +",
            "find . -name '[^n]*' -exec cat {} +",
            "find . -name '[!n]*' -exec cat {} +",
            "grep -r --include='sub/*' KEY .",
            "grep -r --include='\\.env' KEY .",
        ]

        for command in refused:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))
        self.assertEqual(self.list_reads("find . -name '[^.]*' -exec cat {} +"), [])
        for command in ["find . -name '[!]' -exec cat {} +", "grep -r --include='[^]' KEY .", "rg -g '[!]' KEY ."]:
            with self.subTest(command=command):
                self.assertEqual(self.list_reads(command), [])
        self.assertEqual(secret_reads._read_max_depth("ag", ["--depth", "0", "KEY"]), 1)
        self.assertEqual(secret_reads._read_max_depth("rg", ["--max-depth", "1", "KEY"]), 1)

    def test_names_ack_and_rgrep_take_are_judged_as_before(self) -> None:
        """ack and rgrep take the pattern first, which counts for the folders they search only: counting it for the
        words they name too would pass `ack .env notes.txt`, a change the user decides (review of the code,
        2026-12-29)."""
        for command in [
            "ack .env notes.txt",
            "ack -i .env notes.txt",
            "rgrep .env notes.txt",
            "rgrep -e .env notes.txt",
        ]:
            with self.subTest(command=command):
                self.assertTrue(self.list_reads(command))

    def test_a_search_that_reads_ignored_files_says_which_searches_skip_them(self) -> None:
        clean = self.make_clean_folder()
        Path(clean, ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)

        self.assertIn("Grep tool", " ".join(self.list_reads("grep -r KEY .", str(clean))))
        self.assertNotIn("Grep tool", " ".join(self.list_reads("rg --hidden KEY .", str(clean))))

    def test_a_pipe_named_as_a_key_is_not_opened(self) -> None:
        """Opening a named pipe waits for a writer, which would hold the guard past its time limit."""
        pipe = Path(self.folder, "server.key")
        os.mkfifo(pipe)

        self.assertIsNone(secret_walks._read_regular_file_start(str(pipe)))

    def test_a_program_that_skips_ignored_files_skips_them_here(self) -> None:
        """ripgrep and the Grep tool skip what Git's ignore rules list, folders included, unless a glob keeps a
        path (checked with ripgrep on this Mac, 2026-12-29)."""
        clean = self.make_clean_folder()
        Path(clean, "vendor").mkdir()
        Path(clean, "vendor", "id_rsa").write_text("plain words", encoding=ENCODING)
        Path(clean, "id_ed25519").write_text("plain words", encoding=ENCODING)
        Path(clean, ".gitignore").write_text("vendor/\nid_ed25519\n", encoding=ENCODING)
        subprocess.run(["git", "init", "-q", str(clean)], check=True)

        self.assertEqual(self.list_reads("rg KEY .", str(clean)), [])
        self.assertEqual(len(self.list_reads("rg --no-ignore KEY .", str(clean))), 2)
        self.assertEqual(len(self.list_reads("rg --no-ignore-vcs KEY .", str(clean))), 2)
        self.assertEqual(len(self.list_reads("rg -u KEY .", str(clean))), 2)
        globbed = self.list_reads("rg -g 'id_*' KEY .", str(clean))

        self.assertTrue(globbed)
        self.assertFalse([line for line in globbed if "vendor" in line])
        self.assertEqual(len(self.list_reads("grep -r KEY .", str(clean))), 2)

    def test_ripgrep_settings_may_turn_the_ignore_rules_off(self) -> None:
        clean = self.make_clean_folder()
        Path(clean, "id_ed25519").write_text("plain words", encoding=ENCODING)
        Path(clean, ".gitignore").write_text("id_ed25519\n", encoding=ENCODING)
        subprocess.run(["git", "init", "-q", str(clean)], check=True)

        self.assertTrue(self.list_reads("RIPGREP_CONFIG_PATH=rg.conf rg KEY .", str(clean)))
        self.assertEqual(self.list_reads("RIPGREP_CONFIG_PATH=rg.conf rg --no-config KEY .", str(clean)), [])

    def test_a_folder_too_large_to_walk_or_unopened_is_refused(self) -> None:
        clean = self.make_clean_folder()
        locked = Path(clean, "locked")
        locked.mkdir()

        with mock.patch.object(secret_walks, "_WALK_ENTRY_LIMIT", 1):
            self.assertTrue(self.list_reads("grep -r KEY .", str(clean)))
        with mock.patch.object(secret_walks, "_WALK_SECONDS", 0):
            self.assertTrue(self.list_reads("grep -r KEY .", str(clean)))
        if os.geteuid() != 0:
            locked.chmod(UNREADABLE_MODE)

            try:
                self.assertTrue(self.list_reads("grep -r KEY .", str(clean)))
                self.assertEqual(self.list_reads("grep -r --exclude-dir=locked KEY .", str(clean)), [])
            finally:
                locked.chmod(OPEN_FOLDER_MODE)

    def test_a_folder_left_unlisted_at_a_limit_leaves_the_walk_unknown(self) -> None:
        """A limit reached while listing one folder of a level left its sibling folders unlisted, and with no folder
        below them the walk counted as complete, so a secret file there passed (checklist review, 2026-12-29)."""
        clean = self.make_clean_folder()
        Path(clean, "first").mkdir()
        Path(clean, "first", "notes.txt").write_text("plain words", encoding=ENCODING)
        Path(clean, "second").mkdir()
        Path(clean, "second", ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)

        with mock.patch.object(secret_walks, "_WALK_ENTRY_LIMIT", 3):
            reads = self.list_reads("grep -r --exclude=notes.txt --exclude=.env KEY .", str(clean))

        self.assertTrue(reads)

    def test_a_large_folder_is_judged_within_its_budget(self) -> None:
        """Judging each file of a folder with the store list and deny rules read again took 5.7 seconds for 83,000
        entries (2026-12-29); read once for the walk, 75,000 files took 0.6 seconds."""
        large = Path(self.folder, "large")

        for index in range(LARGE_FOLDER_COUNT):
            part = large / f"part-{index % LARGE_FOLDER_PARTS}"
            part.mkdir(parents=True, exist_ok=True)
            (part / f"notes-{index}.txt").touch()
        reads = time_budget.run_within_processor_budget(
            self,
            functools.partial(self.list_reads, "grep -r KEY large"),
            LARGE_FOLDER_SECONDS,
        )

        self.assertEqual(reads, [])

    def test_each_judgment_walks_afresh(self) -> None:
        clean = self.make_clean_folder()

        self.assertEqual(self.list_reads("grep -r KEY .", str(clean)), [])
        Path(clean, ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        self.assertTrue(self.list_reads("grep -r KEY .", str(clean)))


if __name__ == "__main__":
    unittest.main()
