"""Tests for the read-time secret rules: masking a tool's result, the values known to be secret, and file content."""

from __future__ import annotations

import functools
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secret_fakes import FAKE, FAKE_SHORT, make_fake
from workflow_world import SCRIPTS_DIRECTORY, load_script

secret_paths = load_script("secret_paths")
secret_reads = load_script("secret_reads")
secret_text = load_script("secret_text")
command_calls = load_script("command_calls")
shell_command = sys.modules["shell_command"]
SETTINGS_FILE = SCRIPTS_DIRECTORY.parent / "settings.json"
READ_RULE_PREFIX = "Read("
ENCODING = "utf-8"

MASK_START = "<masked secret: "
NOTICE = "hidden by the masking hook"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
MASKED_READER = "masked-read.py"
SECRET_NAME = "API_TOKEN"
TYPED_VALUE = "placeholder-typed-value"
SHORT_TYPED_VALUE = "main"
_EMPTY_CONFIG = tempfile.TemporaryDirectory()
_EMPTY_CONFIG_PATCH = mock.patch.dict(os.environ, {CONFIG_VARIABLE: _EMPTY_CONFIG.name})


def setUpModule() -> None:
    """Every test reads an empty settings folder unless it sets its own, so this computer's deny rules change none."""
    _EMPTY_CONFIG_PATCH.start()


def tearDownModule() -> None:
    _EMPTY_CONFIG_PATCH.stop()
    _EMPTY_CONFIG.cleanup()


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
            "rg -e .env notes.txt",
            "diff --label .env notes.txt notes.txt",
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

    def test_refuses_commands_that_print_stored_credentials_but_not_their_help(self) -> None:
        self.assertEqual(self.list_reads("gh auth token"), ["`gh auth token` prints stored credentials"])
        self.assertTrue(self.list_reads("security find-generic-password -s service -w"))
        self.assertEqual(self.list_reads("gh auth token --help"), [])

    def test_the_bypass_guard_shares_the_masked_reader_exception(self) -> None:
        with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(self.config)}):
            reader = command_calls.expand_calls("Bash", {"command": f"python3 {self.reader} .env"}, self.folder)
            shown = command_calls.expand_calls("Bash", {"command": "cat .env"}, self.folder)

            self.assertEqual([secret_reads.uses_secret(call) for call in reader], [False])
            self.assertEqual([secret_reads.uses_secret(call) for call in shown], [True])


if __name__ == "__main__":
    unittest.main()
