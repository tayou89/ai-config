"""Tests for masked-read.py: only what can be told safe is shown, and no other value reaches the output."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from secret_fakes import FAKE, FAKE_SHORT, make_fake
from workflow_world import SCRIPTS_DIRECTORY, load_script

masked_read = load_script("masked-read")

SCRIPT = SCRIPTS_DIRECTORY / "masked-read.py"
HIDDEN = "<masked: "
ENCODING = "utf-8"
NO_KNOWN_VALUES: frozenset[str] = frozenset()
KEY_BLOCK_START = "-----BEGIN OPENSSH PRIVATE KEY-----"
KEY_BLOCK_END = "-----END OPENSSH PRIVATE KEY-----"
SECRET_WORD = "hunter2"
SECRET_NUMBER = "4821"
PATH_VARIABLE = "PATH"
HOME_VARIABLE = "HOME"


def render(text: str, name: str) -> str:
    return str(masked_read.render_content(text.encode(ENCODING), name, NO_KNOWN_VALUES))


class RenderTest(unittest.TestCase):
    def test_json_shows_only_the_allowed_fields(self) -> None:
        layout = {
            "version": "1.4.2",
            "port": 6768,
            "host": "127.0.0.1",
            "enabled": True,
            "authToken": FAKE,
            "devices": [{"name": "laptop", "deviceId": FAKE_SHORT, "lastSeen": 1764500000}],
            "url": f"ws://127.0.0.1:6768/?token={FAKE_SHORT}",
            "path": f"/tmp/{FAKE}",
            "pin": 4821,
            "note": "plain words",
        }
        shown = json.loads(render(json.dumps(layout), "runtime.json"))
        safe_fields = {key: shown[key] for key in ("version", "port", "host", "enabled")}

        self.assertEqual(safe_fields, {"version": "1.4.2", "port": 6768, "host": "127.0.0.1", "enabled": True})
        self.assertEqual(shown["devices"][0]["name"], "laptop")
        self.assertEqual(shown["devices"][0]["lastSeen"], 1764500000)
        for key in ("authToken", "url", "path", "pin", "note"):
            with self.subTest(key=key):
                self.assertTrue(str(shown[key]).startswith(HIDDEN))
        self.assertTrue(shown["devices"][0]["deviceId"].startswith(HIDDEN))

    def test_config_lines_keep_names_and_safe_values(self) -> None:
        text = "\n".join(
            [
                "# hooks",
                "[server]",
                "HOOK_PORT=51234",
                f"HOOK_TOKEN={FAKE}",
                'export SOME_SECRET="hunter2"',
                "debug: true",
                f"- {FAKE_SHORT}",
                FAKE_SHORT,
            ]
        )
        lines = render(text, ".env").splitlines()

        self.assertTrue(lines[0].startswith(f"# {HIDDEN}"))
        self.assertEqual(lines[1:3], ["[server]", "HOOK_PORT=51234"])
        self.assertTrue(lines[3].startswith(f"HOOK_TOKEN={HIDDEN}"))
        self.assertTrue(lines[4].startswith(f"export SOME_SECRET={HIDDEN}"))
        self.assertEqual(lines[5], "debug: true")
        self.assertTrue(lines[6].startswith(f"- {HIDDEN}"))
        self.assertTrue(lines[7].startswith(HIDDEN))

    def test_commented_fields_keep_names_and_other_comments_are_hidden(self) -> None:
        lines = render(f"# password = {SECRET_WORD}\n; rotate it on Monday", ".env").splitlines()

        self.assertTrue(lines[0].startswith(f"# password = {HIDDEN}"))
        self.assertTrue(lines[1].startswith(f"; {HIDDEN}"))
        self.assertNotIn(SECRET_WORD, "\n".join(lines))

    def test_values_under_a_secret_field_are_hidden(self) -> None:
        text = "\n".join(
            [
                "password:",
                f"  - {SECRET_WORD}",
                f"  - {SECRET_NUMBER}",
                "database:",
                "  password:",
                f"    value: {SECRET_NUMBER}",
                "  port: 5432",
            ]
        )
        shown = render(text, "config.yml")

        self.assertNotIn(SECRET_WORD, shown)
        self.assertNotIn(SECRET_NUMBER, shown)
        self.assertEqual(shown.splitlines()[-1], "  port: 5432")

    def test_key_blocks_show_only_their_armor(self) -> None:
        body = make_fake(64, 3)
        lines = render("\n".join([KEY_BLOCK_START, body, KEY_BLOCK_END]), ".env").splitlines()

        self.assertEqual([lines[0], lines[2]], [KEY_BLOCK_START, KEY_BLOCK_END])
        self.assertTrue(lines[1].startswith(HIDDEN))
        self.assertNotIn(body, lines[1])

    def test_free_text_is_hidden_whole(self) -> None:
        text = f"pushed with ghp_{make_fake(36, 5)} today\nmy passphrase is correct horse battery staple"
        lines = render(text, "notes.txt").splitlines()

        self.assertTrue(all(line.startswith(HIDDEN) for line in lines))
        self.assertNotIn("correct horse", "\n".join(lines))

    def test_known_values_are_hidden_in_free_text(self) -> None:
        shown = masked_read.render_content(f"value {FAKE_SHORT}x".encode(ENCODING), "log.txt", frozenset({FAKE_SHORT}))

        self.assertNotIn(FAKE_SHORT, shown)

    def test_names_holding_a_known_value_are_hidden(self) -> None:
        text = f"[profile {FAKE_SHORT}]\nport=1\n{FAKE_SHORT}_name=laptop"
        shown = masked_read.render_content(text.encode(ENCODING), ".env", frozenset({FAKE_SHORT}))

        self.assertNotIn(FAKE_SHORT, shown)

    def test_json_hides_everything_under_a_secret_field_and_secret_names(self) -> None:
        layout = {"password": {"value": int(SECRET_NUMBER), "history": [SECRET_WORD]}, FAKE: "laptop"}
        shown = render(json.dumps(layout), "store.json")

        self.assertNotIn(SECRET_NUMBER, shown)
        self.assertNotIn(SECRET_WORD, shown)
        self.assertNotIn(FAKE, shown)

    def test_deep_json_is_hidden_past_the_nesting_limit(self) -> None:
        depth = 200
        shown = render("[" * depth + SECRET_NUMBER + "]" * depth, "deep.json")

        self.assertNotIn(SECRET_NUMBER, shown)

    def test_binary_files_are_not_read(self) -> None:
        shown = masked_read.render_content(b"\0\1" + FAKE.encode(ENCODING), "store.sealed", NO_KNOWN_VALUES)

        self.assertNotIn(FAKE, shown)
        self.assertIn("binary", shown)


class CommandTest(unittest.TestCase):
    def test_prints_each_file_and_fails_on_a_missing_one(self) -> None:
        """The script runs with a made-up home and no other environment, so it reads no real store for known values
        (review of the code, 2026-12-01)."""
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "runtime.json"
            arguments = [sys.executable, str(SCRIPT), str(store), str(Path(folder) / "missing.json")]
            environment = {PATH_VARIABLE: os.environ.get(PATH_VARIABLE, ""), HOME_VARIABLE: folder}

            store.write_text(json.dumps({"authToken": FAKE, "port": 6768}), encoding=ENCODING)
            result = subprocess.run(arguments, capture_output=True, text=True, check=False, env=environment)

        self.assertEqual(result.returncode, 1)
        self.assertIn('"port": 6768', result.stdout)
        self.assertNotIn(FAKE, result.stdout + result.stderr)
        self.assertIn("missing.json", result.stderr)


if __name__ == "__main__":
    unittest.main()
