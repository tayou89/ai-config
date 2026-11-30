#!/usr/bin/env python3
from __future__ import annotations

import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from typing import Any

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

CYAN, GREEN, YELLOW, RED, DIM, RESET = "\033[36m", "\033[32m", "\033[33m", "\033[31m", "\033[90m", "\033[0m"
SEPARATOR = " | "
# Claude Code keeps two columns of spacing on each side and cuts a longer line with an ellipsis.
EDGE_COLUMNS = 4
# Without a width from Claude Code, every line stays whole.
UNLIMITED_COLUMNS = 10_000
ESCAPE_SEQUENCE = re.compile(r"\033\[[0-9;]*m")
VARIATION_SELECTOR = "\ufe0f"


def _read_account() -> tuple[str, str]:
    email = ""
    method = ""
    try:
        config_dir = os.environ.get("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))
        with open(os.path.join(os.path.dirname(config_dir), ".claude.json"), encoding="utf-8") as config_file:
            config = json.load(config_file)
        oauth = (config.get("oauthAccount") if isinstance(config, dict) else None) or {}
        email = oauth.get("emailAddress", "")
        if oauth.get("billingType", "") == "stripe_subscription":
            method = "Subscription"
        elif oauth:
            method = "Claude"
    except (OSError, ValueError):
        pass
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK"):
        method = "Bedrock"
    elif os.environ.get("CLAUDE_CODE_USE_VERTEX"):
        method = "Vertex"
    elif os.environ.get("CLAUDE_CODE_USE_FOUNDRY"):
        method = "Foundry"
    elif os.environ.get("ANTHROPIC_API_KEY"):
        method = "API Console"
    return email, method


def _find_git() -> str | None:
    found = shutil.which("git")

    if found:
        return found
    else:
        return next((path for path in ["/usr/local/bin/git", "/usr/bin/git", "/bin/git"] if os.path.isfile(path)), None)


def _count_changes(porcelain: str) -> str:
    staged = modified = untracked = 0

    for line in porcelain.splitlines():
        if len(line) >= 2:
            if line[0] == "?":
                untracked += 1
            else:
                staged += 1 if line[0] in "MADRC" else 0
                modified += 1 if line[1] in "MD" else 0
    parts = []

    if staged:
        parts.append(f"{GREEN}+{staged}{RESET}")
    if modified:
        parts.append(f"{YELLOW}~{modified}{RESET}")
    if untracked:
        parts.append(f"{RED}?{untracked}{RESET}")
    return " ".join(parts) if parts else f"{RED}*{RESET}"


def _read_branch(cwd: str) -> str:
    git = _find_git()

    if git and cwd:
        try:
            name = subprocess.check_output(
                [git, "-C", cwd, "--no-optional-locks", "branch", "--show-current"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            porcelain = subprocess.check_output(
                [git, "-C", cwd, "--no-optional-locks", "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if name and porcelain:
            return f"🌿 {GREEN}{name}{RESET} {_count_changes(porcelain)}"
        elif name:
            return f"🌿 {GREEN}{name}{RESET}"
        else:
            return ""
    else:
        return ""


def _format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    elif count >= 1_000:
        return f"{count / 1_000:.0f}k"
    else:
        return str(count)


def _format_limits(data: dict[str, Any]) -> str:
    parts = []

    for key, label in [("five_hour", "5h"), ("seven_day", "7d")]:
        limit = (data.get("rate_limits") or {}).get(key)
        if limit:
            percent = int(limit.get("used_percentage", 0))
            resets_at = limit.get("resets_at")
            color = RED if percent >= 80 else YELLOW if percent >= 50 else DIM
            reset = f" -> {datetime.datetime.fromtimestamp(resets_at).strftime('%H:%M')}" if resets_at else ""
            parts.append(f"{color}[{label}: {percent}%{reset}]{RESET}")
    return " ".join(parts)


def _make_segments(data: dict[str, Any]) -> dict[str, str]:
    email, method = _read_account()
    window = data.get("context_window") or {}
    usage = window.get("current_usage", {}) or {}
    cache_read = usage.get("cache_read_input_tokens", 0) or 0
    cache_total = cache_read + (usage.get("cache_creation_input_tokens", 0) or 0)
    cache = f" C:{cache_read * 100 // cache_total}%" if cache_total > 0 else ""
    percent = int(window.get("used_percentage", 0) or 0)
    bar_color = RED if percent >= 80 else YELLOW if percent >= 50 else GREEN
    bar = "\u2588" * (percent // 10) + "\u2591" * (10 - percent // 10)
    duration_ms = (data.get("cost") or {}).get("total_duration_ms", 0) or 0
    cwd = (data.get("workspace") or {}).get("current_dir", "") or data.get("cwd", "")
    method_text = f" {DIM}({method}){RESET}" if method else ""
    total_in = _format_tokens(window.get("total_input_tokens", 0) or 0)
    total_out = _format_tokens(window.get("total_output_tokens", 0) or 0)

    return {
        "account": f"👤 {DIM}{email}{RESET}{method_text}" if email else method_text.strip(),
        "folder": f"📁 {os.path.basename(cwd)}" if cwd else "",
        "branch": _read_branch(cwd),
        "model": f"{CYAN}[{(data.get('model') or {}).get('display_name', '')}]{RESET}",
        "context": f"{bar_color}{bar}{RESET} {percent}%",
        "tokens": f"🔤 {DIM}in:{total_in} out:{total_out}{cache}{RESET}",
        "cost": f"💰 {YELLOW}${(data.get('cost') or {}).get('total_cost_usd', 0) or 0:.2f}{RESET}",
        "duration": f"⏱️ {duration_ms // 60000}m{(duration_ms % 60000) // 1000}s",
        "limits": _format_limits(data),
    }


def _measure(text: str) -> int:
    width = 0
    previous = 0

    for character in ESCAPE_SEQUENCE.sub("", text):
        if character == VARIATION_SELECTOR:
            width += 1 if previous == 1 else 0
            previous = 2
        elif unicodedata.combining(character):
            previous = 0
        else:
            previous = 2 if unicodedata.east_asian_width(character) in "WF" else 1
            width += previous
    return width


def _wrap(segments: list[str], limit: int) -> list[str]:
    lines: list[str] = []

    for segment in (piece for piece in segments if piece):
        if lines and _measure(lines[-1] + SEPARATOR + segment) <= limit:
            lines[-1] += SEPARATOR + segment
        else:
            lines.append(segment)
    return lines


def _make_lines(data: dict[str, Any], limit: int) -> list[str]:
    parts = _make_segments(data)
    place = [parts["account"], parts["folder"], parts["branch"]]
    figures = [
        f"{parts['model']} {parts['context']}",
        parts["tokens"],
        parts["cost"],
        parts["duration"],
        parts["limits"],
    ]

    return _wrap(place, limit) + _wrap(figures, limit)


def _read_columns() -> int:
    try:
        return int(os.environ.get("COLUMNS", "0") or 0)
    except ValueError:
        return 0


def main() -> None:
    data = json.load(sys.stdin)
    columns = _read_columns()
    limit = columns - EDGE_COLUMNS if columns > EDGE_COLUMNS else UNLIMITED_COLUMNS

    for line in _make_lines(data, limit):
        print(line)


if __name__ == "__main__":
    main()
