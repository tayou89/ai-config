#!/usr/bin/env python3
"""Tell a new session when this computer and the shared AI configuration differ.

A SessionStart hook. It runs `install.py --check --catch-up-checkout` from the
checkout that the last install recorded, which first brings that checkout up to
the commit installed here, never past it, and adds the report to the session's
context. When the checkout is not at the installed commit, or install.py names
a state this hook does not know, the notice says so first, then the scheduled
install's last check (auto-install.py), used only when the job installs into
this Claude folder and checked the commit installed now, and only then the
comparison with the checkout's older files, which need not mean the installed
setup is wrong. A check that cannot run is
reported too, since a silent failure would hide every later difference; one
skipped because an install held the install lock says so. The same notice is
shown again only after a day, so sessions that start together do not all
repeat it, and times in it do not count as a change. The hook never blocks or
fails the session start.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

from tool_protocol import ToolProtocol, print_answer, select_protocol


class _Notice(NamedTuple):
    heading: str
    report: str
    # Shown after the report but left out of the comparison with the last notice, such as the time of a check.
    stamp: str = ""


_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_STATE_DIRECTORY = ".ai-config-install"
_CHECKOUT_RECORD = "checkout"
_NOTICE_RECORD = "last-notice.json"
_INSTALL_SCRIPT = Path("scripts") / "install.py"
_CHECK_FLAG = "--check"
_CATCH_UP_FLAG = "--catch-up-checkout"
# install.py exits with these codes when --check found differences, and when an install held the install lock.
_EXIT_DIFFERENCES_FOUND = 7
_EXIT_INSTALL_LOCKED = 8
# argparse's exit code for an option it does not know, as in an install.py from before --catch-up-checkout.
_EXIT_USAGE = 2
_CATCH_UP_LINE = re.compile(r"^Checkout catch-up \(([a-z-]+)\): ")
# The catch-up states install.py names; any other is read as a checkout not at the installed commit, since a newer
# installer may add one this hook does not know.
_KNOWN_STATES = frozenset({"current", "caught-up", "ahead", "apart", "left", "no-record"})
_AHEAD_STATE = "ahead"
_NOT_AT_INSTALLED_STATES = frozenset({"apart", "left", "no-record"})
_JOB_STATE = Path(".ai-config-install") / "auto-install" / "state.json"
_INSTALLED_RECORD = Path(".ai-config-install") / "installed.json"
_INSTALLED_FORMAT = 1
_JOB_MODE_KEY = "mode"
_JOB_STOP_REASON_KEY = "stop_reason"
_JOB_ENVIRONMENT_KEY = "environment"
_JOB_CLAUDE_HOME_KEY = "claude_home"
_CHECKING_MODES = frozenset({"on", "stopped"})
_STOPPED_MODE = "stopped"
_RECORD_FORMAT_KEY = "format"
_RECORD_CLAUDE_HOME_KEY = "claude_home"
_JOB_CHECK_KEY = "check"
_CHECK_COMMIT_KEY = "commit"
_CHECK_AT_KEY = "at"
_CHECK_VERDICT_KEY = "verdict"
_CHECK_LINES_KEY = "lines"
_OLD_INSTALLER_NOTE = (
    "The checkout's install.py does not know --catch-up-checkout yet, so the checkout was not brought up to the "
    "installed commit; install once by hand with `install.py --from-upstream --apply`."
)
_NO_JOB_NOTE = (
    "No scheduled install has checked the installed commit for this Claude folder (auto-install.py status), so the "
    "installed setup itself was not checked."
)
_OLDER_FILES_NOTE = (
    "Compared with the checkout's files, which are not the installed commit's, install.py --check also found the "
    "lines below; they need not mean the installed setup is wrong:"
)
_CHECK_TIMEOUT_SECONDS = 25
_NOTICE_REPEAT_SECONDS = 24 * 60 * 60
_REPORT_LIMIT = 4000
_DIGEST_KEY = "digest"
_SHOWN_AT_KEY = "shown_at"
_HOOK_EVENT = "SessionStart"
_DIFFERENCES_HEADING = (
    "[CONFIG SYNC] This computer and the shared AI configuration repository differ (install.py --check below). "
    "Tell the user once, in one line, in your first reply. Resolve it only when your task is the shared "
    'configuration; otherwise leave it to such a session (`rule-writing` "Changing the shared configuration").'
)
_CHECKOUT_HEADING = (
    "[CONFIG SYNC] The original checkout of the shared AI configuration repository is not at the commit installed "
    "on this computer (details below), so files read from it may be older or newer than the installed setup. Tell "
    "the user once, in one line, in your first reply. Resolve it only when your task is the shared configuration; "
    'otherwise leave it to such a session (`rule-writing` "Changing the shared configuration").'
)
_LOCKED_HEADING = (
    "[CONFIG SYNC] An install was running on this computer, so this session's comparison with the shared AI "
    "configuration repository was skipped; the next session start checks again. No action is needed."
)
_FAILURE_HEADING = (
    "[CONFIG SYNC] The check that compares this computer with the shared AI configuration repository could not run "
    "(details below), so differences would go unnoticed. Tell the user once, in one line, in your first reply. Fix it "
    "only when your task is the shared configuration; otherwise leave it to such a session "
    '(`rule-writing` "Changing the shared configuration").'
)


def main() -> int:
    try:
        protocol = select_protocol(sys.argv[1:])
        config_directory = Path(
            os.path.expanduser(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY)
        )

        _add_notice(protocol, config_directory)
    except Exception as error:
        # The check is advisory: a failure must not delay or break the session it runs for.
        print(f"config-sync-hook: {error}", file=sys.stderr)
    return 0


def _add_notice(protocol: ToolProtocol, config_directory: Path) -> None:
    record = config_directory / _STATE_DIRECTORY / _NOTICE_RECORD
    notice = _run_check(config_directory)
    digest = hashlib.sha256(f"{notice.heading}\n{notice.report}".encode()).hexdigest() if notice else ""
    now = time.time()

    if notice and _is_new_report(record, digest, now):
        print_answer(protocol, _HOOK_EVENT, _make_hook_output(notice))
        _record_notice(record, digest, now)


def _run_check(config_directory: Path) -> _Notice | None:
    """Return the notice to show, or None when the computer matches or nothing was ever installed here."""
    checkout = _find_checkout(config_directory)

    if checkout is None:
        return None
    elif (checkout / _INSTALL_SCRIPT).is_file():
        return _read_check_result(checkout, config_directory)
    else:
        missing_script = f"The checkout the last install recorded, {checkout}, has no {_INSTALL_SCRIPT}."

        return _Notice(_FAILURE_HEADING, missing_script)


def _read_check_result(checkout: Path, config_directory: Path) -> _Notice | None:
    deadline = time.monotonic() + _CHECK_TIMEOUT_SECONDS

    try:
        result = _run_install_check(checkout, [_CHECK_FLAG, _CATCH_UP_FLAG], deadline)

        if result.returncode == _EXIT_USAGE and _CATCH_UP_FLAG in result.stderr:
            return _judge_old_check(_run_install_check(checkout, [_CHECK_FLAG], deadline), config_directory)
        else:
            return _judge_check(result, config_directory)
    except subprocess.TimeoutExpired:
        return _Notice(_FAILURE_HEADING, f"install.py --check did not finish within {_CHECK_TIMEOUT_SECONDS} seconds.")


def _run_install_check(checkout: Path, options: list[str], deadline: float) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}

    return subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(checkout / _INSTALL_SCRIPT), *options],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=max(deadline - time.monotonic(), 0.1),
        env=environment,
        check=False,
    )


def _judge_check(result: subprocess.CompletedProcess[str], config_directory: Path) -> _Notice | None:
    """A checkout not at the installed commit is said even when the check found nothing, since sessions read it, and
    then the lines its check printed compare older files, so they follow the installed setup's own last check."""
    report = result.stdout.strip()
    state = _read_catch_up_state(report)
    found = result.returncode == _EXIT_DIFFERENCES_FOUND

    if result.returncode == _EXIT_INSTALL_LOCKED:
        return _Notice(_LOCKED_HEADING, report)
    elif result.returncode not in (0, _EXIT_DIFFERENCES_FOUND):
        return _Notice(_FAILURE_HEADING, _describe_failure(result))
    elif state is not None and (state in _NOT_AT_INSTALLED_STATES or state not in _KNOWN_STATES):
        return _make_checkout_notice(report, found, config_directory)
    elif state == _AHEAD_STATE and found:
        return _make_ahead_notice(report, config_directory)
    elif found:
        return _Notice(_DIFFERENCES_HEADING, report)
    else:
        return None


def _judge_old_check(result: subprocess.CompletedProcess[str], config_directory: Path) -> _Notice | None:
    if result.returncode in (0, _EXIT_DIFFERENCES_FOUND):
        report = f"{_OLD_INSTALLER_NOTE}\n{result.stdout.strip()}"

        return _make_checkout_notice(report, result.returncode == _EXIT_DIFFERENCES_FOUND, config_directory)
    else:
        return _Notice(_FAILURE_HEADING, _describe_failure(result))


def _read_catch_up_state(report: str) -> str | None:
    match = _CATCH_UP_LINE.match(report)

    return match.group(1) if match else None


def _make_checkout_notice(report: str, found: bool, config_directory: Path) -> _Notice:
    """The report's first line says where the checkout stands; the installed setup's last check comes next, so the
    report limit cannot cut it, and the older files' comparison last, under a line that says what it compares."""
    first_line, _, rest = report.partition("\n")
    summary, stamp = _describe_installed_check(config_directory)
    older = f"\n{_OLDER_FILES_NOTE}\n{rest}" if found and rest else ""

    return _Notice(_CHECKOUT_HEADING, f"{first_line}\n{summary}{older}", stamp)


def _make_ahead_notice(report: str, config_directory: Path) -> _Notice:
    """A checkout ahead of the installed commit holds files not installed yet, which the check rightly lists."""
    first_line, _, rest = report.partition("\n")
    summary, stamp = _describe_installed_check(config_directory)

    return _Notice(_DIFFERENCES_HEADING, f"{first_line}\n{summary}\n{rest}", stamp)


def _describe_installed_check(config_directory: Path) -> tuple[str, str]:
    """The scheduled install's last check, used only when it checked the commit installed now for this Claude folder;
    its time goes apart, out of the notice's comparison."""
    state = _read_json(Path.home() / _JOB_STATE)
    check = state.get(_JOB_CHECK_KEY)
    installed = _read_installed_commit(Path.home() / _INSTALLED_RECORD, config_directory)
    environment = state.get(_JOB_ENVIRONMENT_KEY)
    job_folder = environment.get(_JOB_CLAUDE_HOME_KEY) if isinstance(environment, dict) else None
    mode = state.get(_JOB_MODE_KEY)

    if mode not in _CHECKING_MODES or not isinstance(check, dict) or job_folder != str(config_directory):
        return _NO_JOB_NOTE, ""
    elif installed is None or check.get(_CHECK_COMMIT_KEY) != installed:
        checked = str(check.get(_CHECK_COMMIT_KEY, ""))[:12] or "no commit"
        now = installed[:12] if installed else "not recorded"

        return (
            f"The scheduled install last checked {checked}, not the commit installed now ({now}), so the installed setup has not been checked since it was installed.",
            "",
        )
    else:
        return _summarize_job_check(check, mode, state.get(_JOB_STOP_REASON_KEY))


def _summarize_job_check(check: dict[str, Any], mode: object, stop_reason: object) -> tuple[str, str]:
    lines = check.get(_CHECK_LINES_KEY)
    found = "; ".join(str(line) for line in lines) if isinstance(lines, list) and lines else "nothing"
    stopped = f" The scheduled install is stopped: {stop_reason}" if mode == _STOPPED_MODE else ""
    summary = (
        f"The scheduled install's last check of the installed commit {str(check.get(_CHECK_COMMIT_KEY))[:12]}: "
        f"{check.get(_CHECK_VERDICT_KEY)}, found {found}.{stopped}"
    )

    return summary, f"(checked {check.get(_CHECK_AT_KEY)})"


def _read_installed_commit(path: Path, config_directory: Path) -> str | None:
    """The commit the last finished install recorded for this Claude folder, in the record's first format only."""
    record = _read_json(path)
    is_known_format = (
        type(record.get(_RECORD_FORMAT_KEY)) is int and record.get(_RECORD_FORMAT_KEY) == _INSTALLED_FORMAT
    )
    commit = record.get(_CHECK_COMMIT_KEY)

    if is_known_format and isinstance(commit, str) and record.get(_RECORD_CLAUDE_HOME_KEY) == str(config_directory):
        return commit
    else:
        return None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    else:
        return document if isinstance(document, dict) else {}


def _describe_failure(result: subprocess.CompletedProcess[str]) -> str:
    output = (result.stderr or result.stdout).strip()

    return f"install.py --check stopped with exit code {result.returncode}: {output}"


def _find_checkout(config_directory: Path) -> Path | None:
    """The Claude folder itself when it is a checkout, else the checkout the last install recorded."""
    record = config_directory / _STATE_DIRECTORY / _CHECKOUT_RECORD

    if (config_directory / _INSTALL_SCRIPT).is_file():
        return config_directory
    elif record.is_file():
        return Path(record.read_text(encoding="utf-8").strip())
    else:
        return None


def _make_hook_output(notice: _Notice) -> dict[str, Any]:
    stamp = f" {notice.stamp}" if notice.stamp else ""
    context = f"{notice.heading}\n{notice.report[:_REPORT_LIMIT]}{stamp}"

    return {"hookSpecificOutput": {"hookEventName": _HOOK_EVENT, "additionalContext": context}}


def _record_notice(record: Path, digest: str, now: float) -> None:
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({_DIGEST_KEY: digest, _SHOWN_AT_KEY: now}), encoding="utf-8")


def _read_notice_record(record: Path) -> dict[str, Any]:
    """An unreadable record counts as none, so a half-written file cannot silence the notice for good."""
    try:
        previous = json.loads(record.read_text(encoding="utf-8"))

        return previous if isinstance(previous, dict) else {}
    except (OSError, ValueError):
        return {}


def _is_new_report(record: Path, digest: str, now: float) -> bool:
    previous = _read_notice_record(record)
    shown_at = previous.get(_SHOWN_AT_KEY)
    # Recent only within a day either way: a notice shown before the clock stepped back would otherwise stay muted
    # for as long as the step.
    is_recent = isinstance(shown_at, (int, float)) and abs(now - shown_at) <= _NOTICE_REPEAT_SECONDS

    return previous.get(_DIGEST_KEY) != digest or not is_recent


if __name__ == "__main__":
    sys.exit(main())
