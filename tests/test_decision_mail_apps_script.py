#!/usr/bin/env python3
"""Tests for scripts/decision-mail.gs, the Apps Script web app of the morning mail, run in Node against stand-ins for
Google's services. They show what the code does with the answers those stand-ins give (signed digest bytes as Apps
Script returns them); they cannot show Google's own behavior, which the first test mail on the Mac checks."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPOSITORY_ROOT / "scripts" / "decision-mail.gs"
MANIFEST = REPOSITORY_ROOT / "scripts" / "decision-mail-appsscript.json"
ENCODING = "utf-8"
NODE = shutil.which("node")
SECRET = "k" * 43
OWNER = "owner@example.com"
PREFIX = "[아침 결정 보고 · 자동 발송] "
RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');
const source = fs.readFileSync(process.argv[2], 'utf8');
const scenario = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const properties = new Map(Object.entries(scenario.properties || {}));
const sent = [];
const context = {
    PropertiesService: {
        getScriptProperties: () => ({
            getProperty: (key) => (properties.has(key) ? properties.get(key) : null),
            setProperty: (key, value) => {
                if (scenario.countFails && key.startsWith('sent_')) {
                    throw new Error('Too many properties written.');
                }
                properties.set(key, value);
            },
            deleteProperty: (key) => properties.delete(key),
            getKeys: () => [...properties.keys()],
        }),
    },
    LockService: {
        getScriptLock: () => ({
            tryLock: () => {
                if (scenario.lockFails) {
                    throw new Error('Lock service unavailable.');
                }
                return !scenario.busy;
            },
            releaseLock: () => undefined,
        }),
    },
    Utilities: {
        DigestAlgorithm: { SHA_256: 'SHA_256' },
        Charset: { UTF_8: 'UTF_8' },
        computeDigest: (algorithm, text) => {
            const bytes = [...crypto.createHash('sha256').update(text, 'utf8').digest()];

            return bytes.map((value) => (value > 127 ? value - 256 : value));
        },
        formatDate: () => scenario.today || '2026-12-11',
    },
    Session: {
        getScriptTimeZone: () => 'Asia/Seoul',
        getEffectiveUser: () => ({ getEmail: () => scenario.owner }),
    },
    MailApp: {
        sendEmail: (message) => {
            if (scenario.mailFails) {
                throw new Error('Service invoked too many times for one day: email.');
            }
            sent.push(message);
        },
    },
    ContentService: {
        MimeType: { JSON: 'JSON' },
        createTextOutput: (text) => ({ text, type: '', setMimeType(type) { this.type = type; return this; } }),
    },
};
vm.createContext(context);
vm.runInContext(source, context);
const replies = scenario.requests.map((request) => {
    const contents = request.raw !== undefined ? request.raw : JSON.stringify(request.body);

    context.requestEvent = { postData: { contents } };
    const output = vm.runInContext(request.get ? 'doGet()' : 'doPost(requestEvent)', context);
    return { reply: JSON.parse(output.text), type: output.type };
});
process.stdout.write(JSON.stringify({ replies, sent, properties: Object.fromEntries(properties) }));
"""


def enroll(secret: str = SECRET) -> dict[str, Any]:
    return {"body": {"action": "enroll", "secret": secret}}


def send(subject: str = "12-11 결정 3건", body: str = "본문", secret: str = SECRET, **extra: Any) -> dict[str, Any]:
    return {"body": {"action": "send", "secret": secret, "subject": subject, "body": body, **extra}}


@unittest.skipUnless(NODE, "Node is not installed here, so the web app code cannot run")
class WebAppTest(unittest.TestCase):
    def run_scenario(self, requests: list[dict[str, Any]], **settings: Any) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as folder:
            runner = Path(folder) / "runner.js"
            scenario = Path(folder) / "scenario.json"

            runner.write_text(RUNNER, encoding=ENCODING)
            scenario.write_text(json.dumps({"requests": requests, "owner": OWNER, **settings}), encoding=ENCODING)
            result = subprocess.run(
                [str(NODE), str(runner), str(SCRIPT), str(scenario)],
                capture_output=True,
                text=True,
                check=True,
            )
        outcome: dict[str, Any] = json.loads(result.stdout)

        return outcome

    def errors(self, result: dict[str, Any]) -> list[Any]:
        return [entry["reply"].get("error", "ok") for entry in result["replies"]]

    def test_enrollment_stores_only_the_key_hash_and_happens_once(self) -> None:
        result = self.run_scenario([enroll(), enroll("x" * 40)])

        self.assertEqual(self.errors(result), ["ok", "already-enrolled"])
        self.assertEqual(result["properties"], {"secret_sha256": hashlib.sha256(SECRET.encode()).hexdigest()})
        self.assertEqual(result["replies"][0]["type"], "JSON")

    def test_a_short_key_is_not_enrolled(self) -> None:
        result = self.run_scenario([enroll("short")])

        self.assertEqual(self.errors(result), ["short-secret"])
        self.assertEqual(result["properties"], {})

    def test_mail_goes_only_to_the_owner_under_the_fixed_prefix_as_plain_text(self) -> None:
        result = self.run_scenario([enroll(), send(subject="12-11\n결정", to="someone@example.com", htmlBody="<b>")])
        message = result["sent"][0]

        self.assertEqual(self.errors(result), ["ok", "ok"])
        self.assertEqual(message["to"], OWNER)
        self.assertEqual(message["subject"], f"{PREFIX}12-11 결정")
        self.assertNotIn("htmlBody", message)
        self.assertEqual(sorted(message), ["body", "name", "subject", "to"])

    def test_a_wrong_or_missing_key_sends_nothing(self) -> None:
        result = self.run_scenario([send(), enroll(), send(secret="w" * 43), send(secret=SECRET[:-1])])

        self.assertEqual(self.errors(result), ["not-enrolled", "ok", "unauthorized", "unauthorized"])
        self.assertEqual(result["sent"], [])

    def test_three_mails_a_day_and_older_days_are_cleared(self) -> None:
        result = self.run_scenario([enroll(), send(), send(), send(), send()], properties={"sent_2026-12-10": "3"})

        self.assertEqual(self.errors(result), ["ok", "ok", "ok", "ok", "daily-limit"])
        self.assertEqual(len(result["sent"]), 3)
        self.assertEqual(result["properties"]["sent_2026-12-11"], "3")
        self.assertNotIn("sent_2026-12-10", result["properties"])

    def test_text_that_is_empty_or_too_long_is_refused(self) -> None:
        result = self.run_scenario([enroll(), send(subject=""), send(body="가" * 20001), send(subject="x" * 151)])

        self.assertEqual(self.errors(result), ["ok", "invalid-text", "too-long", "too-long"])

    def test_text_that_is_not_a_string_is_refused(self) -> None:
        result = self.run_scenario([enroll(), {"body": {**send()["body"], "body": ["가"]}}])

        self.assertEqual(self.errors(result), ["ok", "invalid-text"])
        self.assertEqual(result["sent"], [])

    def test_a_count_that_cannot_be_stored_does_not_turn_a_sent_mail_into_a_failure(self) -> None:
        result = self.run_scenario([enroll(), send()], countFails=True)

        self.assertEqual(self.errors(result), ["ok", "ok"])
        self.assertEqual(len(result["sent"]), 1)

    def test_requests_that_are_not_well_formed_are_refused(self) -> None:
        result = self.run_scenario([{"raw": "{not json"}, {"raw": "3"}, {"body": {"action": "delete"}}, {"get": True}])

        self.assertEqual(self.errors(result), ["bad-request", "bad-request", "unknown-action", "post-only"])

    def test_a_failing_google_service_answers_one_error_word(self) -> None:
        self.assertEqual(self.errors(self.run_scenario([enroll()], lockFails=True)), ["service-failed"])

    def test_a_key_longer_than_any_enrolled_key_is_refused_before_hashing(self) -> None:
        result = self.run_scenario([enroll("k" * 257), enroll(), send(secret="k" * 5000)])

        self.assertEqual(self.errors(result), ["short-secret", "ok", "unauthorized"])

    def test_no_owner_address_sends_nothing(self) -> None:
        result = self.run_scenario([enroll(), send()], owner="")

        self.assertEqual(self.errors(result), ["ok", "send-failed"])
        self.assertEqual(result["sent"], [])

    def test_a_damaged_count_is_read_as_the_limit(self) -> None:
        result = self.run_scenario([enroll(), send()], properties={"sent_2026-12-11": "many"})

        self.assertEqual(self.errors(result), ["ok", "daily-limit"])

    def test_a_held_lock_answers_busy(self) -> None:
        self.assertEqual(self.errors(self.run_scenario([enroll()], busy=True)), ["busy"])

    def test_a_failed_send_is_not_counted(self) -> None:
        result = self.run_scenario([enroll(), send()], mailFails=True)

        self.assertEqual(self.errors(result), ["ok", "send-failed"])
        self.assertNotIn("sent_2026-12-11", result["properties"])


class ManifestTest(unittest.TestCase):
    def test_the_manifest_asks_only_for_sending_and_the_owner_address(self) -> None:
        manifest = json.loads(MANIFEST.read_text(encoding=ENCODING))

        self.assertEqual(
            manifest["oauthScopes"],
            [
                "https://www.googleapis.com/auth/script.send_mail",
                "https://www.googleapis.com/auth/userinfo.email",
            ],
        )
        self.assertEqual(manifest["webapp"], {"executeAs": "USER_DEPLOYING", "access": "ANYONE_ANONYMOUS"})
        self.assertEqual(manifest["exceptionLogging"], "NONE")


if __name__ == "__main__":
    unittest.main()
