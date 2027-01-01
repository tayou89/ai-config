#!/usr/bin/env python3
"""install.py — install or refresh the Claude Code and Codex setup from this repository.

Usage:
    install.py [--apply | --check[=json]] [--prune] [--allow-dirty] [--first-merge {keep-local,use-repository}]
               [--from-upstream [--revision COMMIT]] [--checkout PATH]
    install.py --remove-codex-hooks [--apply]

Without --apply nothing is written: the script prints what it would change.
With --apply it first copies every file it replaces into a backups folder,
then writes. Running it again changes nothing. --apply installs only reviewed
work: a clean original checkout at the tip of origin's default branch, or a
copy --from-upstream made of a commit that branch holds; elsewhere it stops
and says why (decision 2026-12-17). Origin is followed through local clones,
bare ones included, to the first repository whose origin is a network address
or a bare repository with no local origin of its own, and every local origin on
the way must be there, so a clone of a task worktree, kept or deleted, is
judged by the real default branch. A checkout that passes is installed, and
previewed, from a clone of its commit, so files only on disk, such as ones Git
ignores or edits hidden from it, stay out. --allow-dirty is the way to install
other files on purpose, from disk.

With --from-upstream it installs the commit the default branch of origin
points at, as last fetched, instead of the files here: it clones that commit
into a temporary folder, runs the clone's own install.py with the same
options, and removes the clone, so work here that is not merged and pushed
stays out. It reads the remote's default branch, not this checkout's own
upstream, so a run from a task branch or its worktree never installs work
that is not merged (user decision, 2026-11-13). With --revision it installs
that commit instead, only when the default branch holds it, such as the
merge just before one that broke a hook; it installs that whole version.
Each file is copied beside its place and renamed into it, so a hook that
starts during the install reads a whole file, old or new.

With --apply, once every file is written without a conflict, it
fast-forwards the recorded checkout to the commit it installed, never past
it, when the checkout is its repository's original checkout, has origin's
default branch checked out with no uncommitted change to a tracked file, and
that branch on origin holds the commit (fetching once when it does not yet,
a dry run included); the fast-forward never overwrites a file Git ignores
or does not track. Otherwise, and after an --allow-dirty install, whose files may match no
commit, it notes why it left the checkout. The merge tool fast-forwards the
original checkout only on the computer that merged, and the worktree guard
keeps sessions from doing it by hand, so this is how another computer's
checkout, which sessions read and --check compares with, catches up with a
merge (2026-12-06). A --revision run that installs an older commit leaves a
newer checkout where it is. Trouble here is a note, not a failed install:
the files are in place, and --check keeps listing the commits not pulled.

Only one run that writes installs at a time on a computer, since two
installs that interleave could leave files from two commits, and a
scheduled install runs beside the ones sessions start: --apply,
and --remove-codex-hooks --apply, hold ~/.ai-config-install/install.lock,
waiting up to ten minutes for another holder and then exiting with 8,
every installed file left as it was. Every command a run starts gets the
held lock too, so a plugin command still writing after its installer was
killed keeps the next install waiting. With --from-upstream the run here
holds it and hands it to the copy, so a copy of an older commit, whose
installer has no lock, still installs inside it. A job that runs several
installs and checks as one, such as a scheduled install, may
hold the lock itself and name the descriptor in
AI_CONFIG_INSTALL_LOCK_DESCRIPTOR; the variable only says which descriptor
to lock, so a run whose descriptor does not hold the lock still waits.
Such a job holds it only when the installer it starts hands it on, since
an older installer closes the descriptor before the copy starts, and the
copy would then wait for the job's own lock. A dry run takes no lock, and
--check takes it without waiting, exiting with 8 while an install holds it,
since it would compare files an install is half way through writing; it
never creates the lock file. Windows has no such lock here, so an install
there notes that it is not kept apart.

Files the repository owns (rules, skills, scripts, mods) are copied as they
are, execute permission included; an installed copy whose content matches
but whose execute permission differs only has its permission set.
settings.json is merged key by key so lines only this computer has are
kept, and its hooks one handler at a time: the repository's hook groups
are installed as they are, hooks it installed before and has dropped
since are removed, and every other hook, such as one another app added,
stays. The repository's settings.json is recorded at each install, and
until that record exists every hook a committed settings.json held counts
as the repository's. CLAUDE.md, from global-instructions.md, and the Codex AGENTS.md are merged three
ways against the copy installed last time, so lines added on this computer
survive and lines the repository removed disappear. When no earlier copy is recorded and the
installed file differs, --first-merge says whether the differences are this
computer's own lines (keep-local) or stale lines to replace (use-repository).

Codex's hooks.json gets a line for each check tool-coverage.json marks
applied in this computer's Codex environment, built from that check's
settings.json hook. Codex knows a line by its event and position, so ours
go after the lines other apps added, and the install stops rather than move
one. It records our lines so the next run, and --remove-codex-hooks, which
takes only them out and installs nothing else, handle only those. It never
writes Codex's trust records: you trust each line in Codex's /hooks screen.

With --check it writes nothing and skips the plugin commands, which take
seconds, and lists what differs in both directions: work in this checkout
that is not committed, pushed, or pulled, repository changes not installed
here, settings and files only this computer has, and our Codex lines that
Codex will not run as tested (untrusted, changed, or turned off lines, an
untested Codex version, a login shell that gets in the way). The
session-start hook config-sync-hook.py runs it. Its text, with the hook
counts per AI tool after it, is for people and may change; programs that
judge the result, such as a scheduled install job, read
--check=json instead: {"differences": [{"kind": ..., "text": ...}]}, one entry
per difference, with the kinds DifferenceKind lists, and the same exit code.
Since an install puts the checked-out commit from a clone, the check compares
that commit too: a check in a checkout clones its commit and runs the clone's
own install.py, which lists the checkout's uncommitted and unpushed work from
the folder it was cloned from, so files only on disk are never a difference.
A program reads another install.py's JSON line from its standard output only,
so a warning on standard error after it cannot take its place.

Plugins named in settings.json and codex/settings.json are installed with
the claude and codex commands. Sign-ins stay manual and are listed at the end.

It records the working checkout in .ai-config-install/checkout inside the
Claude folder, where the session-start hook runs --check, and points that
checkout's shared Git folder at .githooks/pre-commit through a link in its
hooks/ folder, so every commit there, in any of its worktrees, runs that
worktree's scripts/check-commit.py on the content being committed; it
removes a core.hooksPath there, which would hide the link. A run from another
copy of the repository keeps a recorded checkout that still has
scripts/install.py; --checkout names the one to record instead.
--leave-checkout reads and writes nothing in the recorded checkout: no
record, no commit-check link, no fast-forward, and --check compares only the
installed setup. The scheduled install (auto-install.py) runs this way from
a clone in the home folder, since macOS keeps background jobs out of the
Desktop folder the checkout lives in.

Every --apply that writes all its files from one commit records that commit
in ~/.ai-config-install/installed.json, with the Claude and Codex folders it
wrote, after the plugin commands and before the checkout moves; it removes
the record before its first write, so an install that stops partway names no
commit. An install straight from a checkout records only when the checkout
held one commit, with nothing uncommitted, from start to end. With
--from-upstream --unattended --apply the run is the scheduled install's:
under the lock it checks this computer against the recorded commit, installs
the default branch's tip from a clone, checks again, and puts the recorded
commit back when that fails, ending with one JSON line the job reads (format,
outcome, notice, writers_unknown, text, selected, previous, installed,
check). --check --catch-up-checkout first fast-forwards this original
checkout to the recorded commit, never past it, as an install does, within
ten seconds, so the session-start hook compares the files sessions read.

Exit codes:
    0  done, or nothing to change
    1  the repository has uncommitted changes, is behind its upstream, or, with
       --apply, is not reviewed work (above)
    2  an instruction file could not be merged
    3  a repository entry is not registered in this script
    4  an external command failed
    5  a command the hooks need is missing
    6  this operating system is not supported
    7  --check found differences
    8  another install on this computer held the lock for too long, or held
       it at all for --check
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import filecmp
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import cached_property
from pathlib import Path, PurePath, PurePosixPath
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    Protocol,
    Sequence,
    Set,
    TextIO,
    Tuple,
    TypeVar,
)

if sys.platform != "win32":
    import fcntl


class Runner(Protocol):
    def __call__(self, arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]: ...


Executor = Callable[[Sequence[str], "int | None"], int]

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CODEX_SOURCE_DIRECTORY = REPOSITORY_ROOT / "codex"
CODEX_SETTINGS_PATH = CODEX_SOURCE_DIRECTORY / "settings.json"
# A name neither tool loads as project rules, so a session in this repository reads each global file once.
GLOBAL_INSTRUCTION_SOURCE_NAME = "global-instructions.md"
CLAUDE_INSTRUCTION_FILE = "CLAUDE.md"
CLAUDE_INSTRUCTION_SOURCE = REPOSITORY_ROOT / GLOBAL_INSTRUCTION_SOURCE_NAME
CODEX_INSTRUCTION_FILE = "AGENTS.md"
CODEX_INSTRUCTION_SOURCE = CODEX_SOURCE_DIRECTORY / GLOBAL_INSTRUCTION_SOURCE_NAME
GEMINI_SOURCE_DIRECTORY = REPOSITORY_ROOT / "gemini"
GEMINI_HOME_NAME = ".gemini"
SETTINGS_FILE = "settings.json"
STATUS_LINE_FILE = "statusline-command.sh"
# The Monday vault check's instructions, which an unattended run follows, so they come only from reviewed commits.
WEEKLY_CHECK_INSTRUCTION_FILE = "scheduled-tasks/second-brain-weekly/SKILL.md"
CODEX_CONFIG_FILE = "config.toml"
RULES_DIRECTORY = "rules"
SKILLS_DIRECTORY = "skills"
SCRIPTS_DIRECTORY = "scripts"
MODS_DIRECTORY = "mods"
BACKUPS_DIRECTORY = "backups"
STATE_DIRECTORY = ".ai-config-install"
INSTALL_LOCK_FILE = "install.lock"
INSTALL_LOCK_VARIABLE = "AI_CONFIG_INSTALL_LOCK_DESCRIPTOR"
INTEGRATION_LOCK_VARIABLE = "AI_CONFIG_INTEGRATION_LOCK_DESCRIPTOR"
NAMED_FILE_SEPARATOR = ":"
GIT_CONFIG_COUNT_VARIABLE = "GIT_CONFIG_COUNT"
GIT_CONFIG_KEY_PREFIX = "GIT_CONFIG_KEY_"
GIT_CONFIG_VALUE_PREFIX = "GIT_CONFIG_VALUE_"
GIT_SETTINGS_UNDER_LOCK = (("gc.auto", "0"), ("maintenance.auto", "false"))
INSTALL_LOCK_WAIT_SECONDS = 600
INSTALL_LOCK_POLL_SECONDS = 1.0
INSTALL_LOCK_WAIT_MESSAGE = "Waiting for another install on this computer to finish ({path} is held)."
INSTALL_LOCK_TIMEOUT_MESSAGE = "Another install on this computer held {path} for more than {minutes} minutes, so nothing was installed; run this again once it has ended."
INSTALL_LOCK_FAILED_MESSAGE = "Could not use the install lock {path} ({error}), so nothing was installed."
INSTALL_RUNNING_MESSAGE = "An install on this computer holds {path} right now, so this check was skipped; it would compare files the install is half way through writing."
UNLOCKED_PLATFORM_NOTE = "Windows has no install lock here, so make sure no other install runs at the same time."
SECONDS_PER_MINUTE = 60
BASE_DIRECTORY = "base"
BACKUP_PREFIX = "ai-config-install-"
MOD_MARKETPLACE_FILE = Path(".claude-plugin") / "marketplace.json"
MOD_PRESERVED_PATHS = ("claude-plans", ".claude-plugin/types")
IGNORED_NAMES = ("__pycache__", ".DS_Store", ".mypy_cache", ".ruff_cache", ".pytest_cache")
EXECUTE_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
# Installed in this order, each script after the scripts it imports, so a hook that starts while an install is copying
# finds the modules it needs at least as new as itself; tests/test_install.py keeps the order.
RUNTIME_SCRIPTS = (
    "plain_files.py",
    "patch_files.py",
    "tool_protocol.py",
    "command_deadline.py",
    "hook_failure.py",
    "back-reference-hook.py",
    "bulletin_lines.py",
    "bulletin-hook.py",
    "skill_gate_records.py",
    "secret_files.py",
    "secret_text.py",
    "secret_prose.py",
    "secret_paths.py",
    "secret_walks.py",
    "remote_hosts.py",
    "shell_command.py",
    "integration_commands.py",
    "question_log.py",
    "session_lineage.py",
    "dialog_relay.py",
    "orca_calls.py",
    "command_reading.py",
    "secret_reads.py",
    "tool_calls.py",
    "command_calls.py",
    "workflow_rerun.py",
    "commit_arguments.py",
    "own_lines.py",
    "path_listing.py",
    "workflow_policy.py",
    "bypass-guard-hook.py",
    "integration_lock.py",
    "record_order.py",
    "folder_owner.py",
    "harmless_calls.py",
    "session_writes.py",
    "session_commits.py",
    "claude-commit.py",
    "config-sync-hook.py",
    "atomic_write.py",
    "cache_folders.py",
    "launch_agents.py",
    "auto-install.py",
    "handed_decisions.py",
    "decision_mail.py",
    "project_rules.py",
    "master_tabs.py",
    "daily-decisions.py",
    "daily-decisions-brief.md",
    "decision-mail.gs",
    "decision-mail-appsscript.json",
    "main-session-hook.py",
    "compaction-instructions.txt",
    "session_states.py",
    "sub-session-question-hook.py",
    "project-goal-hook.py",
    "recommendation-change-hook.py",
    "user-step-hook.py",
    "report_check.py",
    "report-check-hook.py",
    "shortening_rows.py",
    "session-notes-hook.py",
    "motion_values.py",
    "choice-shown.py",
    "shell-guard-hook.py",
    "secret-read-guard-hook.py",
    "masked-read.py",
    "reply-language-hook.py",
    "plain_words.py",
    "plain-words-hook.py",
    "question-log-hook.py",
    "past-answers.py",
    "session-writes-hook.py",
    "skill-gate-hook.py",
    "start-session-hook.py",
    "reverted_lines.py",
    "pr-merge.py",
    "branch_sweep.py",
    "local-integrate.py",
    "worktree_links.py",
    "worktree-cleanup.py",
    "worktree-guard-hook.py",
    "notes-place-hook.py",
    "plan-reminder-hook.py",
    "pipe-status-hook.py",
    "design-page-guard.js",
    "design_pages.py",
    "design-review-record.py",
    "design-page-guard-hook.py",
    "tab-revive.py",
    "orca-tab-sweep.py",
    "scheduled-jobs.py",
    "vault-weekly.py",
    "notes-snapshot.py",
)
MAINTENANCE_SCRIPTS = (
    "install.py",
    "sync-shared-rules.py",
    "check-commit.py",
    "check-references.py",
    "check-rule-size.py",
    "check-codex-skills.py",
    "check-time-comparisons.py",
    "hook_replay.py",
)
HOOKS_PATH_KEY = "core.hooksPath"
EXCLUDES_FILE_KEY = "core.excludesFile"
# The write record (session_writes.py) keeps file contents as objects no commit reaches. A Git whose automatic upkeep
# is gc alone leaves such young objects loose, stops that upkeep past 6,700 of them, and tells the user to run git
# prune, which would drop the record's contents (laptop Git 2.43, 2026-12-08; this Mac's Git 2.54 packs them by
# default). This task packs every loose object and runs before gc in the upkeep a commit starts, so nothing is dropped
# and the warning never comes (Git 2.43 builtin/gc.c; tried on Git 2.54 with the gc-only upkeep, 2026-12-30).
LOOSE_OBJECTS_KEY = "maintenance.loose-objects.enabled"
MAINTENANCE_STRATEGY_KEY = "maintenance.strategy"
MAINTENANCE_STRATEGY_NONE = "none"
GIT_TRUE = "true"
GIT_UPKEEP_LOOKUP_PREFIX = "ai-config-git-upkeep-"
# Each line every repository must ignore, with the paths Git checks to confirm it: claude-plans/ for the plans the
# worktree guard lets sessions write in an original checkout, the folder Claude Code stages its file writes in, at a
# repository's top and below it, and the caches that Python tools and macOS make again on their own, so a task folder
# holding only them reads as clean to the cleanup and the commit check (decision 2026-12-06).
GLOBAL_GIT_IGNORE = {
    "claude-plans/": ("claude-plans/plan-example.md",),
    "**/.claude/.cc-writes/": (".claude/.cc-writes/staged-file", "project/.claude/.cc-writes/staged-file"),
    "__pycache__/": ("__pycache__/module.cpython-312.pyc", "package/__pycache__/module.cpython-312.pyc"),
    ".mypy_cache/": (".mypy_cache/CACHEDIR.TAG", "package/.mypy_cache/CACHEDIR.TAG"),
    ".ruff_cache/": (".ruff_cache/CACHEDIR.TAG", "package/.ruff_cache/CACHEDIR.TAG"),
    ".pytest_cache/": (".pytest_cache/CACHEDIR.TAG", "package/.pytest_cache/CACHEDIR.TAG"),
    ".DS_Store": (".DS_Store", "folder/.DS_Store"),
}
GLOBAL_GIT_IGNORE_HEADER = "# Paths every repository ignores, from ai-config scripts/install.py; lines below this block can override them"
GLOBAL_GIT_IGNORE_BACKUP = "global-git-ignore"
GIT_LOOKUP_PREFIX = "ai-config-git-ignore-"
GIT_LOOKUP_REPOSITORY = "repository"
GIT_CONFIG_UNSET_EXIT = 1
GIT_NOT_IGNORED_EXIT = 1
XDG_CONFIG_HOME_VARIABLE = "XDG_CONFIG_HOME"
XDG_DATA_HOME_VARIABLE = "XDG_DATA_HOME"
DEFAULT_DATA_HOME = Path(".local") / "share"
# A Git folder moved under its own name to the top of these makes the whole trash one Git working tree. macOS keeps
# the Trash in ~/.Trash; the freedesktop.org Trash specification keeps $XDG_DATA_HOME/Trash with the items in files/,
# where a file manager puts them and where `mv` into Trash/ does not. The Windows Recycle Bin renames what it holds.
MACOS_TRASH_NAME = ".Trash"
FREEDESKTOP_TRASH_NAME = "Trash"
FREEDESKTOP_TRASH_ITEMS = "files"
HOME_VARIABLE = "HOME"
HOME_DRIVE_VARIABLE = "HOMEDRIVE"
HOME_PATH_VARIABLE = "HOMEPATH"
GIT_DEFAULT_IGNORE_FILE = Path("git") / "ignore"
CONFIG_FOLDER = ".config"
UTF8_BYTE_ORDER_MARK = "\ufeff"
IGNORE_COMMENT_MARK = "#"
WINDOWS_SYSTEM_FOLDER = ("windows", "system32")
WINDOWS_NEWLINE = "\r\n"
UNIX_NEWLINE = "\n"
COMMIT_HOOKS_DIRECTORY = ".githooks"
COMMIT_HOOK_NAME = "pre-commit"
GIT_HOOKS_DIRECTORY = "hooks"
COMMIT_HOOK_MARK = "# Written by ai-config scripts/install.py"
# Git looks for hooks in the shared Git folder when core.hooksPath is unset and runs them from the top of the working
# tree being committed (githooks), so this one file runs each worktree's own commit check. A relative core.hooksPath did
# the same until Claude Code, making a worktree, rewrote it into an absolute path to the original checkout in the shared
# config (reproduced with 2.1.317 on 2026-11-24 and 2.1.357 on 2026-12-27), so every worktree ran the original's hook.
COMMIT_HOOK_TEXT = f"""#!/bin/sh
{COMMIT_HOOK_MARK}: runs the commit check of the working tree being committed.
if [ -f {COMMIT_HOOKS_DIRECTORY}/{COMMIT_HOOK_NAME} ]; then
    exec {COMMIT_HOOKS_DIRECTORY}/{COMMIT_HOOK_NAME} "$@"
else
    echo "{COMMIT_HOOK_NAME}: $(pwd) has no {COMMIT_HOOKS_DIRECTORY}/{COMMIT_HOOK_NAME}, so this commit is refused." >&2
    exit 1
fi
"""
MERGE_BY_NAME_KEYS = ("enabledPlugins", "extraKnownMarketplaces", "env")
PLUGIN_CONFIGS_KEY = "pluginConfigs"
PLUGIN_OPTIONS_KEY = "options"
CLAUDE_COMMAND = "claude"
INSTRUCTIONS_PLUGIN = "cc-plugin-agents-md@builtin"
LEGACY_INSTRUCTIONS_PLUGIN = "agents-md@builtin"
AGENTS_MD_SUPPORT_VERSION = (2, 1, 277)
INSTRUCTIONS_PLUGIN_NAME_VERSION = (2, 1, 285)
CLAUDE_VERSION_PATTERN = re.compile(r"(\d+)\.(\d+)\.(\d+)")
HOOKS_KEY = "hooks"
PERMISSIONS_KEY = "permissions"
DENY_KEY = "deny"
HOOK_HANDLERS_KEY = "hooks"
HOOK_COMMAND_KEY = "command"
HOOK_PREVIEW_CHARACTERS = 80
CODEX_HOOKS_FILE = "hooks.json"
CODEX_DESCRIPTION_KEY = "description"
# The top-level keys Codex 0.163.0 reads in hooks.json (codex-rs/config/src/hook_config.rs `HooksFile`); another one
# fails the whole file, and Codex then skips every line in it.
CODEX_HOOKS_FILE_KEYS = frozenset({CODEX_DESCRIPTION_KEY, HOOKS_KEY})
DEFAULT_CLAUDE_HOME = ".claude"
# How settings.json hook commands name the Claude folder; a Codex line names it by its path instead when
# CLAUDE_CONFIG_DIR moves it.
CLAUDE_HOME_COMMAND_TEXT = "$HOME/.claude"
DOUBLE_QUOTED_SPECIAL = re.compile(r'(["$`\\])')
# --check counts these apps' hooks on one line per app, since each adds many; matched by a text their handlers hold.
APP_HOOK_MARKERS = {"Orca": "/.orca/agent-hooks/", "Paseo": "PASEO_HOOK_CLI"}
CODEX_TOOL = "codex"
CODEX_TOOL_ARGUMENTS = "--tool codex"
CODEX_HOOKS_RECORD = "codex-hooks.json"
CODEX_RECORD_LINES_KEY = "lines"
CODEX_RECORD_EVENT_KEY = "event"
CODEX_RECORD_CHECK_KEY = "check"
CODEX_RECORD_COMMAND_KEY = "command"
CODEX_RECORD_FIELDS = (CODEX_RECORD_EVENT_KEY, CODEX_RECORD_CHECK_KEY, CODEX_RECORD_COMMAND_KEY)
HOOK_TYPE_KEY = "type"
HOOK_COMMAND_TYPE = "command"
HOOK_TIMEOUT_KEY = "timeout"
HOOK_MATCHER_KEY = "matcher"
HOOK_ON_FAILURE_KEY = "onFailure"
BLOCKING_ON_FAILURE = "block"
HOOK_SCRIPT_PATTERN = re.compile(r"/scripts/([A-Za-z0-9_.-]+\.py)\b")
CODEX_BLOCKING_EXIT = 2
CODEX_FAILED_CHECK_MESSAGE = "The {check} check could not run, so Codex refuses this call; tell the user."
LOGIN_SHELL_OPTION = "-lc"
LOGIN_SHELL_TIMEOUT_SECONDS = 5
# What a Codex line needs from the login shell it runs in: a check's answer on stdout as printed, a variable set on the
# command line, and a failed check's reason on stderr with exit 2, each passed on.
LOGIN_SHELL_PROBE_ANSWER = "ai-config-probe-answer"
LOGIN_SHELL_PROBE_REASON = "ai-config-probe-reason"
LOGIN_SHELL_PROBE = f"printf %s {LOGIN_SHELL_PROBE_ANSWER}; AI_CONFIG_SHELL_PROBE=1 false || {{ echo {LOGIN_SHELL_PROBE_REASON} >&2; exit 2; }}"
# Claude Code runs each shell command after a snapshot of the user's shell setup; the probe runs that snapshot in a shell
# that read no startup file, then each needed command that is a function or an alias there with harmless arguments,
# in a subshell so an `exit` in it ends only that trial, through eval so an alias expands as it would when typed, and
# reports one that fails while the command itself works. python3 runs `-c pass`, since the hooks start it to run code.
# The probe's own steps are defined before the snapshot is read (bash reads a command substitution only when it runs, so
# those start with a backslash) and their variables carry a prefix, so the snapshot's aliases, positional parameters,
# read-only variables, and traps cannot change them; each line it reports is tagged and
# read back field by field (code review of 2026-12-22).
CLAUDE_SHELL_SNAPSHOTS_DIRECTORY = "shell-snapshots"
CLAUDE_SHELL_TIMEOUT_SECONDS = 2.0
CLAUDE_SHELL_PROBE_PROBLEM = "ai-config-snapshot-probe-problem"
CLAUDE_SHELL_PROBE_DONE = "ai-config-snapshot-probe-done"
CLAUDE_SHELL_PROBE_UNREADABLE = "ai-config-snapshot-probe-unreadable"
CLAUDE_SHELL_UNCHECKED = "Could not check Claude Code's {shell} shell snapshot: {reason}"
SNAPSHOT_KIND_NAMES = {"function": "a function", "alias": "an alias"}
CLAUDE_SHELL_PROBE = (
    """__ai_config_probe_run() {
  case "${ZSH_VERSION:-}" in ?*) builtin setopt aliases ;; *) builtin shopt -s expand_aliases ;; esac
  for __ai_config_name in "$@"; do
    case "$__ai_config_name" in *[!A-Za-z0-9_.-]*) continue ;; esac
    case "${ZSH_VERSION:-}" in
      ?*) __ai_config_kind=$(\\builtin whence -w -- "$__ai_config_name" 2>/dev/null); __ai_config_kind=${__ai_config_kind##*: } ;;
      *) __ai_config_kind=$(\\builtin type -t -- "$__ai_config_name" 2>/dev/null) ;;
    esac
    case "$__ai_config_kind" in function|alias) ;; *) continue ;; esac
    case "$__ai_config_name" in python3) __ai_config_trial='-c pass' ;; *) __ai_config_trial='--version' ;; esac
    ( builtin eval "$__ai_config_name $__ai_config_trial" ) </dev/null >/dev/null 2>&1
    __ai_config_code=$?
    case "$__ai_config_code" in
      0) ;;
      *) if ( builtin eval '\\command "$__ai_config_name" '"$__ai_config_trial" ) </dev/null >/dev/null 2>&1; then
           builtin printf '%s\\t%s\\t%s\\t%s\\n' """
    + CLAUDE_SHELL_PROBE_PROBLEM
    + """ "$__ai_config_name" "$__ai_config_kind" "$__ai_config_code"
         fi ;;
    esac
  done
  builtin printf '%s\\n' """
    + CLAUDE_SHELL_PROBE_DONE
    + """
}
__ai_config_snapshot=$1
shift
__ai_config_commands=("$@")
set --
if [ ! -r "$__ai_config_snapshot" ]; then
  builtin printf '%s\\n' """
    + CLAUDE_SHELL_PROBE_UNREADABLE
    + """
  exit 3
fi
{ source "$__ai_config_snapshot" || true; builtin set +e +u; builtin unsetopt err_return; builtin trap - EXIT DEBUG ERR; builtin trap - RETURN; } </dev/null >/dev/null 2>&1
__ai_config_probe_run "${__ai_config_commands[@]}"
"""
)
# A command run apart from this run's locks starts without them and without the variables that name them or mark a
# scheduled install, so a process it leaves behind never passes for an install still writing; the name matches
# RUN_VARIABLE in auto-install.py.
AUTO_INSTALL_RUN_VARIABLE = "AI_CONFIG_AUTO_INSTALL_RUN"
ISOLATED_LEFT_OUT_VARIABLES = frozenset({INSTALL_LOCK_VARIABLE, INTEGRATION_LOCK_VARIABLE, AUTO_INSTALL_RUN_VARIABLE})
ISOLATED_END_GRACE_SECONDS = 0.5
DEFAULT_SHELL = "/bin/sh"
SHELL_VARIABLE = "SHELL"
CODEX_HOOK_EVENTS = frozenset(
    {
        "PreToolUse",
        "PermissionRequest",
        "PostToolUse",
        "SessionStart",
        "SessionEnd",
        "SubagentStart",
        "SubagentStop",
        "PreCompact",
        "PostCompact",
        "UserPromptSubmit",
        "Stop",
        "Interrupt",
    }
)
CODEX_TOOL_EVENTS = frozenset({"PreToolUse", "PermissionRequest", "PostToolUse"})
CODEX_PLAIN_TOOL_NAME = re.compile(r"^[A-Za-z0-9_]+$")
ANY_MATCHERS = ("", "*")
# Codex 0.163.0 trusts a hook line by a hash of the line in a normal form (codex-rs/hooks/src/engine/discovery.rs
# `hook_hash`, events/common.rs `matcher_pattern_for_event`); its app server's hooks/list gave the same hashes.
CODEX_MATCHERLESS_EVENTS = frozenset({"UserPromptSubmit", "Stop", "Interrupt"})
CODEX_SHORT_TIMEOUT_EVENTS = frozenset({"SessionEnd", "Interrupt"})
CODEX_SHORT_TIMEOUT_DEFAULT = 1
CODEX_SHORT_TIMEOUT_MAXIMUM = 3
CODEX_TIMEOUT_DEFAULT = 600
CODEX_TIMEOUT_MINIMUM = 1
CODEX_CONTEXT_LIMIT_EVENTS = frozenset(
    {"PreToolUse", "PostToolUse", "SessionStart", "UserPromptSubmit", "SubagentStart"}
)
CODEX_CONTEXT_LIMIT_DEFAULT = 2500
CODEX_ASYNC_KEY = "async"
CODEX_STATUS_MESSAGE_KEY = "statusMessage"
CODEX_CONTEXT_LIMIT_KEY = "additionalContextLimit"
CODEX_EVENT_NAME_KEY = "event_name"
CODEX_HASH_PREFIX = "sha256:"
CODEX_ENABLED_KEY = "enabled"
CODEX_TRUSTED_HASH_KEY = "trusted_hash"
CODEX_HOOKS_TABLE = "hooks"
CODEX_STATE_TABLE = "hooks.state"
CODEX_HOOK_STATE_HEADER = re.compile(
    r"""^\s*\[\s*hooks\s*\.\s*state\s*\.\s*("(?:[^"\\]|\\.)*"|'[^']*')\s*\]\s*(?:#.*)?$"""
)
TOML_ASSIGNMENT = re.compile(r"""^\s*((?:[^=\s"'#\[]|"(?:[^"\\]|\\.)*"|'[^']*'|[ \t])+?)\s*=\s*(.*)$""")
TOML_SCALAR = re.compile(r"""^("(?:[^"\\]|\\.)*"|'[^']*'|[^\s#"'\[{]+)\s*(?:#.*)?$""")
TOML_SPACE = re.compile(r"\s+")
TOML_QUOTES = ('"', "'")
TOML_BOOLEANS = {"true": True, "false": False}
# What read_toml_scalar gives for a value it does not follow, such as one over several lines.
UNREAD_TOML_VALUE = object()
WORD_START = re.compile(r"(?<!^)(?=[A-Z])")
ENABLED_PLUGINS_KEY = "enabledPlugins"
MARKETPLACES_KEY = "extraKnownMarketplaces"
ENVIRONMENT_KEY = "env"
PLUGIN_DIRECTORIES_VARIABLE = "CLAUDE_CODE_PLUGIN_DIRS"
OFFICIAL_MARKETPLACE = "claude-plugins-official"
OFFICIAL_MARKETPLACE_SOURCE = "anthropics/claude-plugins-official"
DIRECTORY_SOURCE = "directory"
SOURCE_ARGUMENT_FIELDS = {"github": "repo", "git": "url", "url": "url", DIRECTORY_SOURCE: "path", "file": "path"}
USER_SCOPE = "user"
FIRST_MERGE_KEEP_LOCAL = "keep-local"
FIRST_MERGE_USE_REPOSITORY = "use-repository"
SYSTEM_MACOS = "Darwin"
SYSTEM_WINDOWS = "Windows"
SYSTEM_LINUX = "Linux"
REQUIRED_COMMANDS = ("claude", CODEX_TOOL, "git", "gh", "node")
HOOK_COMMANDS = ("python3",)
WINDOWS_HOOK_COMMANDS = ("python3", "bash")
MACOS_APPLICATIONS_DIRECTORY = Path("/Applications")
MACOS_APPLICATIONS = ("Claude", "ChatGPT", "Figma", "Google Chrome", "ego lite")
EGO_SKILL_NAME = "ego-browser"
# Added by the Aside app on the computers that have it; the shared rules decide when it is used.
ASIDE_SKILL_NAME = "aside-browser"
EGO_SKILL_SOURCE = Path(".local") / "share" / "ego" / "ego-skills"
CODEX_INSTALLED_STATUS = "installed"
CODEX_PLUGIN_LINE = re.compile(r"^(\S+@\S+)\s+(not installed|installed)")
MARKETPLACE_OPTION = "--marketplace"
# Commands that only read another tool's state answered within 0.6 s here on 2026-12-27; one still running past its
# limit waits on something outside this computer, as `codex plugin list` waited on Codex's remote marketplaces for over
# 300 seconds that day and cut off the scheduled install's preview. A plugin list or a sign-in check runs only in an
# install, inside a step's 300 or more seconds; a version read also runs in --check, which has 12 seconds after a
# catch-up and 25 in the session-start hook, so it gets the login shell probe's 5.
TOOL_READ_SECONDS = 30.0
TOOL_VERSION_SECONDS = 5.0
# A fetch or ls-remote of this repository's remote gets integration_commands.COMMAND_TIMEOUT_SECONDS, the merge
# tools' limit for the same GitHub reads.
GIT_NETWORK_SECONDS = 120.0
WAIT_SLICE_SECONDS = 2.0
STOP_GRACE_SECONDS = 2.0
_GROUP_POLL_SECONDS = 0.05
_REAP_SECONDS = 5.0
_PROCESS_LIST_COMMAND = ("ps", "-A", "-o", "pid=,ppid=,lstart=")
# Reading the process table takes milliseconds; a ps past this is killed, and ending goes on without it.
_PROCESS_LIST_SECONDS = 5.0
_PROCESS_LIST_ENCODING = "utf-8"
_PROCESS_LIST_ERRORS = "replace"
_PROCESS_LIST_LOCALE = {"LC_ALL": "C"}
_SLEEP_COUNTING_CLOCK: int | None = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
_Output = TypeVar("_Output", str, bytes)
TOML_TOP_LEVEL_KEY = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=")
DIFF_PREVIEW_LINES = 40
CODEX_RULES_DIRECTORY = "rules"
CHECKOUT_RECORD = Path(STATE_DIRECTORY) / "checkout"
INSTALLED_RECORD_FILE = "installed.json"
INSTALLED_RECORD_FORMAT = 1
RECORD_FORMAT_KEY = "format"
RECORD_COMMIT_KEY = "commit"
RECORD_INSTALLED_AT_KEY = "installed_at"
RECORD_CLAUDE_HOME_KEY = "claude_home"
RECORD_CODEX_HOME_KEY = "codex_home"
AUTO_INSTALL_DIRECTORY = "auto-install"
APPROVED_LOCAL_ONLY_FILE = "approved-local-only"
# The merge tools' lock file (integration_lock.py LOCK_FILE_NAME), named here rather than imported, so the installer
# reads no other module of the checkout; tests/test_install.py keeps the two names equal.
INTEGRATION_LOCK_FILE = "agent-integration.lock"
INTEGRATION_LOCK_POLL_SECONDS = 0.2
INSTALL_SCRIPT = Path(SCRIPTS_DIRECTORY) / "install.py"
DEFAULT_REMOTE = "origin"
REMOTE_HEAD_REF = "refs/remotes/origin/HEAD"
REMOTE_BRANCH_PREFIX = "refs/remotes/origin/"
SYMBOLIC_REF_PREFIX = "ref: refs/heads/"
UPSTREAM_COPY_PREFIX = "ai-config-upstream-"
SOURCE_HOP_LIMIT = 10
FILE_URL_PREFIX = "file://"
URL_SCHEME_SEPARATOR = "://"
WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:[\\/]")
BARE_REPOSITORY_ANSWER = "true"
BRANCH_CHECKED_OUT_EXIT_CODE = 0
DETACHED_HEAD_EXIT_CODE = 1
FROM_UPSTREAM_STEP = "install.py --from-upstream --apply"
TRY_ON_PURPOSE_STEP = (
    f"Install what is merged with `{FROM_UPSTREAM_STEP}`, or pass --allow-dirty to try these files on purpose"
)
NO_SOURCE_FOUND = "so no reviewed branch is found"
APPLY_FLAG = "--apply"
PRUNE_FLAG = "--prune"
FIRST_MERGE_FLAG = "--first-merge"
CHECKOUT_FLAG = "--checkout"
REVISION_FLAG = "--revision"
REMOVE_CODEX_HOOKS_FLAG = "--remove-codex-hooks"
LEAVE_CHECKOUT_FLAG = "--leave-checkout"
UNATTENDED_FLAG = "--unattended"
CATCH_UP_FLAG = "--catch-up-checkout"
CHECK_FLAG = "--check"
CHECK_JSON_FLAG = "--check=json"
# Seconds the session-start catch-up may take in all, how long of it the merge tools' lock may be waited for, and the
# least left before a fast-forward starts, since a fast-forward is never cut short: Git stopped partway leaves a half
# changed work tree. The hook allows the whole check 25 seconds.
CATCH_UP_SECONDS = 10.0
CATCH_UP_LOCK_SECONDS = 3.0
CATCH_UP_MOVE_MARGIN_SECONDS = 5.0
# A check another install.py makes for this run, the moved checkout's after a catch-up or a clone's of the checked-out
# commit, clone included, ends within this many seconds, so the catch-up and that check stay inside the hook's 25; a
# check's fetch of the checkout gets at most CHECK_FETCH_SECONDS of them.
CHILD_CHECK_SECONDS = 12.0
CHECK_FETCH_SECONDS = 8.0
# A recorded commit must be a full commit name, SHA-1 or SHA-256, since it becomes a folder name and a Git revision.
COMMIT_NAME = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
# The same for the fast-forward an --apply ends with, which nobody waits on.
MANUAL_MOVE_SECONDS = 300.0
MANUAL_LOCK_SECONDS = 60.0
# Step limits of an unattended run: each about three to six times its slowest measured run (a check 1 second, an
# install 105 seconds, 2026-12-06), and ten seconds for a step's processes to end before they are killed.
CLONE_SECONDS = 120.0
COPY_CHECK_SECONDS = 120.0
PREVIEW_SECONDS = 300.0
COPY_INSTALL_SECONDS = 600.0
END_GRACE_SECONDS = 10.0
GROUP_POLL_SECONDS = 0.2
REAP_SECONDS = 5.0
TIMED_OUT_EXIT = 124
RESULT_FORMAT = 1
STEP_OUTPUT_LINES = 40
CHECK_LINES_KEPT = 20
PARTIAL_COPY_SUFFIX = ".partial"
NEW_FILE_MODE = 0o666
FETCH_HEAD_FILE = "FETCH_HEAD"
FETCH_INTERVAL_SECONDS = 3600
GIT_DIRECTORY_NAME = ".git"
UPSTREAM_REVISION = "@{upstream}"
SHORT_COMMIT_LENGTH = 12
PER_COMPUTER_SETTINGS = (
    "enabledPlugins.discord@claude-plugins-official",
    "env.KNOWLEDGE_VAULT_DIR",
    "skipDangerousModePermissionPrompt",
)
VAULT_FOLDER_VARIABLE = "KNOWLEDGE_VAULT_DIR"
# Signs, under the install's home, that this computer runs the knowledge vault's weekly check: the agent and the state
# folders scheduled-jobs.py and vault-weekly.py write, and the vault's default place.
VAULT_COMPUTER_MARKERS = (
    "Library/LaunchAgents/local.ai-config.vault-weekly.plist",
    ".local/state/ai-config-jobs/vault-weekly",
    ".local/state/vault-weekly",
    "Desktop/project/second-brain",
)
ACCOUNT_SKILLS_NAME = "synced"
CODEX_SYSTEM_SKILLS_NAME = ".system"
# Claude Code moves skills a sync removed into skills/.trash at its next start and deletes them after
# cleanupPeriodDays (Claude Code 2.1.337, read 2026-12-05), so the folder is the app's, not a local setting.
CLAUDE_TRASH_NAME = ".trash"
CLAUDE_CONFIG_DIRECTORIES = (SKILLS_DIRECTORY, SCRIPTS_DIRECTORY, "agents", "commands", "output-styles")
CLAUDE_CONFIG_FILES = ("keybindings.json",)
CLAUDE_PER_COMPUTER_FILES = ("keybindings.json",)
CODEX_CONFIG_DIRECTORIES = (SKILLS_DIRECTORY, "prompts", CODEX_RULES_DIRECTORY)
CODEX_APP_KEYS = (
    "notify",
    "service_tier",
    "features",
    "shell_environment_policy",
    "desktop",
    "projects",
    "mcp_servers",
    "hooks.state",
    "tui.model_availability_nux",
    "tui.screen_reader_detection_done",
)
CODEX_APP_MARKETPLACE_PREFIX = "openai-"
CODEX_MARKETPLACES_TABLE = "marketplaces"
CODEX_PLUGINS_TABLE = "plugins"
TOML_TABLE_HEADER = re.compile(r"""^\s*\[((?:[^\[\]"']|"[^"]*"|'[^']*')+)\]\s*(?:#.*)?$""")
TOML_ARRAY_TABLE_HEADER = re.compile(r"""^\s*\[\[((?:[^\[\]"']|"[^"]*"|'[^']*')+)\]\]\s*(?:#.*)?$""")
TOML_KEY = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=")
TOML_LONG_STRING_QUOTES = ('"""', "'''")
TOML_QUOTES = ('"', "'")
TOML_COMMENT = "#"
CHECKOUT_SECTION = "Repository checkout"
NOT_INSTALLED_SECTION = "Repository changes not installed here"
CODEX_HOOKS_SECTION = "Codex check lines that do not run as tested until you act"
LOCAL_ONLY_SECTION = "Only on this computer (bring into the repository, or list as per-computer in install.py)"
MISSING_COMMANDS_SECTION = "Commands the setup needs that this computer does not find"
CLAUDE_SHELL_SECTION = "Commands that Claude Code's shell snapshot breaks"
TRASH_GIT_SECTION = "Git folders at the top of the Trash"
TRASH_GIT_LINE = "{path}: a Git folder or .git file sits at the top of the Trash, so the whole Trash reads as one Git project; rename it there to say what it held, such as `<project>-git-<date>`, or move it to an archive folder."
IN_SYNC_MESSAGE = "This computer matches the repository."
CHECK_TEXT = "text"
CHECK_JSON = "json"
CHECK_FORMATS = (CHECK_TEXT, CHECK_JSON)
DIFFERENCES_KEY = "differences"
KIND_KEY = "kind"
TEXT_KEY = "text"
CHECKOUT_KEY = "checkout"
STATE_KEY = "state"
RESULT_FORMAT_KEY = "format"
RESULT_OUTCOME_KEY = "outcome"
RESULT_NOTICE_KEY = "notice"
RESULT_WRITERS_UNKNOWN_KEY = "writers_unknown"
RESULT_SELECTED_KEY = "selected"
RESULT_PREVIOUS_KEY = "previous"
RESULT_INSTALLED_KEY = "installed"
RESULT_CHECK_KEY = "check"
CHECKED_AT_KEY = "at"
VERDICT_KEY = "verdict"
LINES_KEY = "lines"
CATCH_UP_HEADING = "Checkout catch-up"
COVERAGE_FILE = "tool-coverage.json"
COVERAGE_HEADING = f"Hook checks per AI tool ({COVERAGE_FILE}; applied means a test passed in that tool)"
COVERAGE_UNREADABLE = f"{COVERAGE_FILE} could not be read, so these counts are unknown"
UNLISTED_SYSTEM_REASON = f"No environment in {COVERAGE_FILE} covers {{system}}, so every check counts as missing there."
UNLISTED_SYSTEM_PLACE = "no environment for {system}"
APPLIED_STATUS = "applied"
MISSING_STATUS = "missing"
NOT_APPLICABLE_STATUS = "not-applicable"
PARTLY_APPLIED_STATUS = "partly-applied"
COVERAGE_STATUSES = (APPLIED_STATUS, MISSING_STATUS, NOT_APPLICABLE_STATUS)
REPORTED_STATUSES = (APPLIED_STATUS, PARTLY_APPLIED_STATUS, MISSING_STATUS, NOT_APPLICABLE_STATUS)
# Coverage actions that never answer a call: a check whose applied features in a Codex environment are all of these
# keeps a failed run a notice there, even where Claude Code refuses the call when it fails (review of the bypass guard's
# enforcing preparation, 2026-12-05).
NON_ANSWERING_ACTIONS = frozenset({"record", "notice"})
SUITE_EVIDENCE = "suite"
UNTESTED_LABEL = "not tested"
ANY_PATH = "*"
VERSION_OPTION = "--version"
VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)+")
UNKNOWN_VERSION = "version unknown"
UNIGNORED_SECTION = "Paths Git should ignore in every repository but does not here"
COMMIT_CHECK_SECTION = "Where the commit check does not hold in the working checkout"
LOCAL_GIT_SCOPE = "local"
GIT_NULL_SEPARATOR = "\0"
WORKTREE_FIELD_SEPARATOR = " "
GIT_ORIGIN_FILE_PREFIX = "file:"
GIT_CONFIG_FILE = "config"
PATH_FORMAT_OPTION = "--path-format=absolute"
READ_BITS = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
READ_TO_EXECUTE_SHIFT = 2
EMPTY_VALUE = "(empty)"
HOOKS_PATH_FIELD_COUNT = 3
SAMPLE_HOOK_SUFFIX = ".sample"
PRUNABLE_WORKTREE_FIELD = "prunable"
WORKTREE_FIELD = "worktree"
MANUAL_STEPS = (
    "Sign in to the Claude app and run `claude` once to sign in there too.",
    "Sign in to `agy` (the Antigravity CLI), which runs outside reviews on Gemini.",
    "With a Codex subscription, sign in to the ChatGPT app and run `codex login`; without one, Codex rests: skip it.",
    "Run `gh auth login` (HTTPS, store the credential in the system keychain).",
    "In a Claude session, run `/mcp` and authorize the plugin servers you use (for example Figma).",
    "Reinstall plugins a project enables only for itself (installed with --scope local or project).",
    "Set the Claude and Codex apps' own settings, which each computer keeps for itself.",
)

EXIT_DIRTY_REPOSITORY = 1
EXIT_MERGE_CONFLICT = 2
EXIT_UNREGISTERED = 3
EXIT_COMMAND_FAILED = 4
EXIT_HOOK_RUNTIME_MISSING = 5
EXIT_UNSUPPORTED_PLATFORM = 6
EXIT_DIFFERENCES_FOUND = 7
EXIT_INSTALL_LOCKED = 8
CHECK_EXIT_CODES = frozenset({0, EXIT_DIFFERENCES_FOUND})


class InstallError(Exception):
    def __init__(self, exit_code: int, message: str):
        super().__init__(message)
        self.exit_code = exit_code


class MergeConflictError(Exception):
    def __init__(self, path: Path, merged_text: str):
        super().__init__(f"{path} has lines changed both here and in the repository")
        self.path = path
        self.merged_text = merged_text


@dataclass(frozen=True)
class HooksPath:
    """One core.hooksPath value as `git config --show-scope --show-origin` prints it."""

    scope: str
    origin: str
    value: str


@dataclass(frozen=True)
class Platform:
    system_name: str
    home: Path
    claude_home: Path
    codex_home: Path
    application_paths: Tuple[Path, ...]
    hook_commands: Tuple[str, ...]
    links_ego_skill: bool
    git_ignore_default: Path
    login_shell: str = DEFAULT_SHELL
    trash_folders: tuple[Path, ...] = ()


@dataclass(frozen=True)
class SnapshotShell:
    """A shell Claude Code takes snapshots of: the snapshots' file pattern, how to start the shell with no startup file
    so only the snapshot decides what a name runs, and the startup file a person fixes."""

    pattern: str
    program: str
    no_startup_options: tuple[str, ...]
    startup_file: str


@dataclass(frozen=True)
class FoundSnapshot:
    path: Path
    modified: float
    shell: SnapshotShell


CLAUDE_SNAPSHOT_SHELLS = (
    SnapshotShell("snapshot-zsh-*.sh", "zsh", ("-f",), ".zshrc"),
    SnapshotShell("snapshot-bash-*.sh", "bash", ("--norc", "--noprofile"), ".bashrc"),
)


@dataclass(frozen=True)
class Mod:
    name: str
    marketplace: str


@dataclass(frozen=True)
class Options:
    apply: bool
    prune: bool
    allow_dirty: bool
    first_merge: str
    check: bool = False
    from_upstream: bool = False
    checkout: Path | None = None
    revision: str = ""
    remove_codex_hooks: bool = False
    json_output: bool = False
    leave_checkout: bool = False
    unattended: bool = False
    catch_up_checkout: bool = False


class DifferenceKind(str, Enum):
    """What --check=json calls each difference; programs judge by these names, so renaming one breaks them."""

    UNCOMMITTED = "uncommitted"
    UNPUSHED = "unpushed"
    UNPULLED = "unpulled"
    NO_UPSTREAM = "no-upstream"
    NOT_INSTALLED = "not-installed"
    CODEX_HOOKS = "codex-hooks"
    LOCAL_ONLY = "local-only"
    MISSING_COMMANDS = "missing-commands"
    CLAUDE_SHELL = "claude-shell"
    TRASH_GIT = "trash-git"


@dataclass(frozen=True)
class Difference:
    kind: DifferenceKind
    text: str


KIND_HEADINGS: Dict[DifferenceKind, str] = {
    DifferenceKind.UNCOMMITTED: CHECKOUT_SECTION,
    DifferenceKind.UNPUSHED: CHECKOUT_SECTION,
    DifferenceKind.UNPULLED: CHECKOUT_SECTION,
    DifferenceKind.NO_UPSTREAM: CHECKOUT_SECTION,
    DifferenceKind.NOT_INSTALLED: NOT_INSTALLED_SECTION,
    DifferenceKind.CODEX_HOOKS: CODEX_HOOKS_SECTION,
    DifferenceKind.LOCAL_ONLY: LOCAL_ONLY_SECTION,
    DifferenceKind.MISSING_COMMANDS: MISSING_COMMANDS_SECTION,
    DifferenceKind.CLAUDE_SHELL: CLAUDE_SHELL_SECTION,
    DifferenceKind.TRASH_GIT: TRASH_GIT_SECTION,
}
INSTALLER_KINDS = (
    DifferenceKind.NOT_INSTALLED,
    DifferenceKind.CODEX_HOOKS,
    DifferenceKind.LOCAL_ONLY,
    DifferenceKind.MISSING_COMMANDS,
    DifferenceKind.CLAUDE_SHELL,
    DifferenceKind.TRASH_GIT,
)
# The kinds that mean the setup here is not the commit checked, which an unattended run judges by; codex-hooks waits on
# the user's trust in Codex, local-only is this computer's own, claude-shell comes from the user's own shell startup
# file, and trash-git from what the user's Trash holds, so none of them fails a check. A commit that stops reporting a
# kind keeps its name in DifferenceKind, and so in KNOWN_KINDS, while an installed commit may still report it, or that
# commit's unattended install stops at unknown-kind on its check of the commit installed before it.
FAILING_KINDS = frozenset({DifferenceKind.NOT_INSTALLED.value, DifferenceKind.MISSING_COMMANDS.value})
KNOWN_KINDS = frozenset(kind.value for kind in DifferenceKind)


class RecordProblem(str, Enum):
    """Why no installed commit can be read; an unattended run installs over none of them."""

    MISSING = "missing"
    UNREADABLE = "unreadable"
    UNKNOWN_FORMAT = "unknown-format"


@dataclass(frozen=True)
class InstalledRecord:
    commit: str
    installed_at: str
    claude_home: str
    codex_home: str

    def is_for(self, platform_paths: Platform) -> bool:
        return self.claude_home == str(platform_paths.claude_home) and self.codex_home == str(platform_paths.codex_home)


class CheckoutState(str, Enum):
    CURRENT = "current"
    CAUGHT_UP = "caught-up"
    AHEAD = "ahead"
    APART = "apart"
    LEFT = "left"
    NO_RECORD = "no-record"


@dataclass(frozen=True)
class CheckoutMove:
    state: CheckoutState
    text: str


class CheckVerdict(str, Enum):
    PASSED = "passed"
    TIMED_OUT = "timed-out"
    FAILED_EXIT = "failed-exit"
    NOT_READABLE = "not-readable"
    UNKNOWN_KIND = "unknown-kind"
    NOT_INSTALLED = "not-installed"


class Outcome(str, Enum):
    """What an unattended run ended with; the job acts on the notice each maps to, not on these names."""

    INSTALLED = "installed"
    UNCHANGED = "unchanged"
    DRIFT = "drift"
    NEW_LOCAL_ONLY = "new-local-only"
    LOCKED = "locked"
    NEEDS_PERSON = "needs-person"
    ROLLED_BACK = "rolled-back"
    ROLLBACK_INCOMPLETE = "rollback-incomplete"
    CUT_OFF = "cut-off"


class Notice(str, Enum):
    NONE = "none"
    ONCE = "once"
    AFTER_REPEATS = "after-repeats"
    STOP = "stop"


NOTICE_BY_OUTCOME: dict[Outcome, Notice] = {
    Outcome.INSTALLED: Notice.NONE,
    Outcome.UNCHANGED: Notice.NONE,
    Outcome.DRIFT: Notice.ONCE,
    Outcome.NEW_LOCAL_ONLY: Notice.ONCE,
    Outcome.LOCKED: Notice.AFTER_REPEATS,
    Outcome.NEEDS_PERSON: Notice.STOP,
    Outcome.ROLLED_BACK: Notice.STOP,
    Outcome.ROLLBACK_INCOMPLETE: Notice.STOP,
    Outcome.CUT_OFF: Notice.STOP,
}
EXIT_BY_NOTICE: dict[Notice, int] = {
    Notice.NONE: 0,
    Notice.ONCE: 0,
    Notice.AFTER_REPEATS: EXIT_INSTALL_LOCKED,
    Notice.STOP: EXIT_COMMAND_FAILED,
}


@dataclass(frozen=True)
class StepResult:
    """A step an unattended run or a check started. cut_off is True when it did not end by itself and alone: it ran out
    of time, a signal ended it, or processes of its group outlived it, so it may have stopped partway or left a writer;
    group_empty is False only when its processes outlived the attempt to end them. output is what it wrote to standard
    output, where an installer writes the JSON line its caller reads, and errors what it wrote to standard error, kept
    apart so a warning written last cannot take that line's place."""

    exit_code: int | None
    timed_out: bool
    output: str
    group_empty: bool = True
    cut_off: bool = False
    errors: str = ""


@dataclass(frozen=True)
class CopyCheck:
    commit: str
    checked_at: str
    verdict: CheckVerdict
    lines: tuple[str, ...]
    local_only: frozenset[str]
    step: StepResult


@dataclass(frozen=True)
class RunResult:
    outcome: Outcome
    text: str
    selected: str | None = None
    previous: str | None = None
    installed: str | None = None
    check: CopyCheck | None = None
    writers_unknown: bool = False


@dataclass(frozen=True)
class HookHandler:
    """One handler a hook group runs, known by its event and command, so an edited repository hook is still ours."""

    event: str
    identity: str


@dataclass(frozen=True)
class CodexHook:
    """A line of ours in Codex's hooks.json: one check script's settings.json handler on one event, known across
    installs by that event and the check, whatever command runs it."""

    event: str
    check: str
    group: Mapping[str, Any]

    @property
    def command(self) -> str:
        return str(self.group[HOOK_HANDLERS_KEY][0][HOOK_COMMAND_KEY])


class CodexValue(Enum):
    """What one field of a Codex hook handler holds, as Codex 0.163.0 reads it (CODEX_HANDLER_FIELDS)."""

    TEXT = auto()
    OPTIONAL_TEXT = auto()
    OPTIONAL_COUNT = auto()
    FLAG = auto()
    TABLE = auto()


# The fields Codex 0.163.0 reads in each type of hook handler (codex-rs/config/src/hook_config.rs
# `HookHandlerConfig`); a handler of another type, or a field of another kind, fails the whole hooks file.
CODEX_HANDLER_FIELDS: dict[str, dict[str, CodexValue]] = {
    HOOK_COMMAND_TYPE: {
        HOOK_COMMAND_KEY: CodexValue.TEXT,
        "commandWindows": CodexValue.OPTIONAL_TEXT,
        "command_windows": CodexValue.OPTIONAL_TEXT,
        HOOK_TIMEOUT_KEY: CodexValue.OPTIONAL_COUNT,
        CODEX_ASYNC_KEY: CodexValue.FLAG,
        CODEX_STATUS_MESSAGE_KEY: CodexValue.OPTIONAL_TEXT,
        CODEX_CONTEXT_LIMIT_KEY: CodexValue.OPTIONAL_COUNT,
    },
    "mcp_tool": {
        "server": CodexValue.TEXT,
        "tool": CodexValue.TEXT,
        "input": CodexValue.TABLE,
        HOOK_TIMEOUT_KEY: CodexValue.OPTIONAL_COUNT,
        CODEX_STATUS_MESSAGE_KEY: CodexValue.OPTIONAL_TEXT,
    },
    "prompt": {},
    "agent": {},
}


@dataclass(frozen=True)
class KeyOwnership:
    """Keys one owner sets in config.toml: named keys exactly, and whole tables with everything in them."""

    keys: FrozenSet[str]
    tables: Tuple[str, ...]

    def owns(self, key: str) -> bool:
        return key in self.keys or any(key == table or key.startswith(table + ".") for table in self.tables)


# A copy of command_deadline.py's waiting, since this installer reads no other module of the checkout (see
# INTEGRATION_LOCK_FILE); tests/test_command_deadline.py holds the two copies to the same text.
def read_sleep_counting_seconds() -> float:
    if _SLEEP_COUNTING_CLOCK is None:
        return time.monotonic()
    else:
        return time.clock_gettime(_SLEEP_COUNTING_CLOCK)


def communicate_within(process: subprocess.Popen[_Output], seconds: float | None) -> tuple[_Output, _Output]:
    """Popen.communicate with its limit in sleep-counting seconds: each wait lasts at most WAIT_SLICE_SECONDS of
    awake time, so a limit that passed while the computer slept ends the command within seconds of waking. It takes no
    input: after a timed-out wait CPython cannot send the rest of it (3.9.6 and 3.12.16 hang or raise ValueError)."""
    if seconds is None:
        return process.communicate()
    else:
        end = read_sleep_counting_seconds() + seconds
        output = _communicate_slice(process, end, seconds)

        while output is None:
            output = _communicate_slice(process, end, seconds)
        return output


def _end_command(process: subprocess.Popen[Any]) -> None:
    """Ask the command and the processes it started to stop, then kill what is left of them and wait until they are
    gone: git 2.54.0 ended the git-remote-https it started when asked, but from 2.54.1 (git commit 8b44deebaf, a
    revert) it leaves it running, holding its connection and any lock it inherited, and git run in a process group of
    its own would no longer end with its caller's group. The processes it started are read once while the command is
    still unreaped, so its number cannot have been given to another process, and each is killed only while it keeps the
    start it had then, as psutil's process tree recipe does; one started after the read is not reached. The kill and
    the wait on the command run even if a second interruption comes (review, 2027-01-02)."""
    started: dict[int, str] = {}

    try:
        if process.poll() is None:
            started = _read_started_processes(process.pid)
            _terminate_processes(started)
            process.terminate()
            _wait_for_command_end(process, started, read_sleep_counting_seconds() + STOP_GRACE_SECONDS)
    finally:
        process.kill()
        process.wait()
        _wait_for_processes_gone(_kill_matching_processes(started), read_sleep_counting_seconds() + _REAP_SECONDS)


def _read_started_processes(pid: int) -> dict[int, str]:
    """Each process below the command, with its start as ps shows it, or none when ps cannot answer."""
    rows = _read_process_rows()
    children: dict[int, list[int]] = {}
    found: dict[int, str] = {}
    frontier = [pid]

    for child, (parent, _) in rows.items():
        children.setdefault(parent, []).append(child)
    while frontier:
        current = frontier.pop()

        for child in children.get(current, []):
            if child not in found and child != pid:
                found[child] = rows[child][1]
                frontier.append(child)
    return found


def _terminate_processes(started: dict[int, str]) -> None:
    """The request goes right after the read, so no number can have been given to another process in between."""
    for pid in started:
        _signal_process(pid, signal.SIGTERM)


def _wait_for_command_end(process: subprocess.Popen[Any], started: dict[int, str], end: float) -> None:
    """The processes it started get the same grace as the command, since git ends at once on the request while its
    helper may still be ending."""
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=STOP_GRACE_SECONDS)
    _wait_for_processes_gone(list(started), end)


def _kill_matching_processes(started: dict[int, str]) -> list[int]:
    alive = {pid: start for pid, start in started.items() if _is_process_alive(pid)}
    killed: list[int] = []

    if alive:
        rows = _read_process_rows()

        for pid, start in alive.items():
            row = rows.get(pid)

            if row is not None and row[1] == start:
                _signal_process(pid, signal.SIGKILL)
                killed.append(pid)
    return killed


def _signal_process(pid: int, signal_number: int) -> None:
    """A process that ended or passed to another user since the read is no longer the command's to end."""
    with suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal_number)


def _wait_for_processes_gone(pids: Sequence[int], end: float) -> None:
    """A killed process holds the lock it inherited until it is gone."""
    while any(_is_process_alive(pid) for pid in pids):
        if read_sleep_counting_seconds() < end:
            time.sleep(_GROUP_POLL_SECONDS)
        else:
            break


def _is_process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    else:
        return True


def _read_process_rows() -> dict[int, tuple[int, str]]:
    """Every process's parent and start in the C locale, so the start reads the same on macOS and Linux and decodes
    in any locale, or none where ps is missing, fails, or prints rows it cannot read."""
    try:
        listing = subprocess.run(
            _PROCESS_LIST_COMMAND,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding=_PROCESS_LIST_ENCODING,
            errors=_PROCESS_LIST_ERRORS,
            env={**os.environ, **_PROCESS_LIST_LOCALE},
            timeout=_PROCESS_LIST_SECONDS,
            check=True,
        ).stdout
        rows = [_read_process_row(line) for line in listing.splitlines() if line.strip()]

        return {row[0]: row[1] for row in rows if row is not None}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _read_process_row(line: str) -> tuple[int, tuple[int, str]] | None:
    parts = line.split(None, 2)

    if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), (int(parts[1]), parts[2].strip())
    else:
        return None


def _communicate_slice(
    process: subprocess.Popen[_Output],
    end: float,
    seconds: float,
) -> tuple[_Output, _Output] | None:
    """One short wait: the output once the command ended, None while time is left, TimeoutExpired once it is not."""
    left = end - read_sleep_counting_seconds()

    try:
        return process.communicate(timeout=max(0.0, min(left, WAIT_SLICE_SECONDS)))
    except subprocess.TimeoutExpired as error:
        if read_sleep_counting_seconds() < end:
            return None
        else:
            raise subprocess.TimeoutExpired(process.args, seconds, error.output, error.stderr) from None


def run_command(arguments: Sequence[str], timeout: float | None = None) -> "subprocess.CompletedProcess[str]":
    """Each command gets the install lock this run holds, if any, so a command still writing after its installer was
    killed, such as a plugin install, keeps the next install waiting until it ends too. A command with a time limit
    counts any time this computer slept and stays in this run's process group, so a step runner that ends the group
    ends it too (review, 2027-01-01)."""
    locks = find_held_locks()
    environment = make_locked_environment(os.environ) if locks else None

    if timeout is None:
        return subprocess.run(
            list(arguments),
            capture_output=True,
            text=True,
            encoding="utf-8",
            pass_fds=locks,
            env=environment,
        )
    else:
        return run_timed_command(arguments, timeout, locks, environment)


def run_timed_command(
    arguments: Sequence[str],
    timeout: float,
    locks: Sequence[int],
    environment: dict[str, str] | None,
) -> subprocess.CompletedProcess[str]:
    """Past its limit the command and the processes it started are asked to stop before they are killed, so a
    git-remote-https that git leaves running does not keep the lock it inherited (_end_command)."""
    with subprocess.Popen(
        list(arguments),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        pass_fds=locks,
        env=environment,
    ) as process:
        try:
            output, error_output = communicate_within(process, timeout)
        except BaseException:
            _end_command(process)
            raise
    return subprocess.CompletedProcess(list(arguments), process.returncode, output, error_output)


def run_isolated_command(arguments: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run a command apart from this run's locks (ISOLATED_LEFT_OUT_VARIABLES), with no input and its errors dropped,
    in a process group of its own that is ended when the command runs out of time or leaves a process behind, so a
    process it started can neither hold a lock nor keep its output open."""
    return run_in_own_group(arguments, timeout, subprocess.DEVNULL)


def run_read_command(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """A command that only reads another tool's state, isolated as run_isolated_command is but keeping its errors,
    which say why a read failed: run as run_command runs it, a process it left past its time limit would hold the
    install lock and keep the step's process group alive, so the step would read as cut off (review, 2026-12-27).
    Windows has no process groups to end this way, so there only the command itself is ended past its limit."""
    if sys.platform == "win32":
        return subprocess.run(
            list(arguments),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=make_isolated_environment(),
            check=False,
        )
    else:
        return run_in_own_group(arguments, timeout, subprocess.PIPE)


def make_isolated_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name not in ISOLATED_LEFT_OUT_VARIABLES}


def run_in_own_group(arguments: Sequence[str], timeout: float | None, stderr: int) -> subprocess.CompletedProcess[str]:
    environment = make_isolated_environment()

    with subprocess.Popen(
        list(arguments),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=stderr,
        text=True,
        encoding="utf-8",
        errors="replace",
        pass_fds=(),
        start_new_session=True,
        env=environment,
    ) as process:
        try:
            output, error_output = communicate_within(process, timeout)
        finally:
            if is_group_alive(process):
                end_process_group(process, ISOLATED_END_GRACE_SECONDS, ISOLATED_END_GRACE_SECONDS)
    return subprocess.CompletedProcess(list(arguments), process.returncode, output, error_output or "")


def run_within_limit(run: Runner, arguments: Sequence[str], seconds: float) -> subprocess.CompletedProcess[str]:
    """A command past `seconds` counts as failed, so its callers' usual handling of a failed command applies."""
    try:
        return run(arguments, seconds)
    except subprocess.TimeoutExpired:
        limit = f"{seconds:.0f}" if seconds >= 1 else f"{seconds:.1f}"

        return subprocess.CompletedProcess(list(arguments), TIMED_OUT_EXIT, "", f"it took longer than {limit} seconds")


def list_plugin_marketplaces(plugins: Sequence[str]) -> list[str]:
    """The marketplaces plugins named `name@marketplace` come from, each once, in order."""
    return sorted({plugin.split("@", 1)[1] for plugin in plugins})


def find_newest_snapshot(directory: Path) -> FoundSnapshot | None:
    """The newest snapshot with content: Claude Code writes one for each session it starts, so it stands for the
    sessions that start next, and an empty one may still be being written."""
    snapshots = [snapshot for shell in CLAUDE_SNAPSHOT_SHELLS for snapshot in list_snapshots(directory, shell)]

    if snapshots:
        return max(snapshots, key=lambda snapshot: (snapshot.modified, snapshot.path.name))
    else:
        return None


def list_snapshots(directory: Path, shell: SnapshotShell) -> list[FoundSnapshot]:
    snapshots = []

    for path in directory.glob(shell.pattern):
        status = read_link_status(path)

        if status is not None and stat.S_ISREG(status.st_mode) and status.st_size > 0:
            snapshots.append(FoundSnapshot(path, status.st_mtime, shell))
    return snapshots


def read_link_status(path: Path) -> os.stat_result | None:
    """A file another session removes between a listing and this read is simply not there; a link is not followed, so
    a snapshot that is a link is never run."""
    try:
        status = path.lstat()
    except OSError:
        return None
    else:
        return status


def read_file_status(path: Path) -> os.stat_result | None:
    """A link is followed, since a startup file such as ~/.zshrc often links into a folder of shared settings, and the
    time that matters is when the file it names changed."""
    try:
        status = path.stat()
    except OSError:
        return None
    else:
        return status


def parse_snapshot_problems(lines: Sequence[str], shell: SnapshotShell) -> list[str] | None:
    """None when a line is not one the probe writes, so output that leaked from the snapshot is reported as not
    checked rather than turned into a broken sentence."""
    problems = []

    for line in lines:
        fields = line.split("\t")

        if (
            len(fields) == 4
            and fields[0] == CLAUDE_SHELL_PROBE_PROBLEM
            and fields[2] in SNAPSHOT_KIND_NAMES
            and fields[3].isdigit()
        ):
            problems.append(
                f"`{fields[1]}` is {SNAPSHOT_KIND_NAMES[fields[2]]} in Claude Code's {shell.program} shell snapshot and exits {fields[3]} there while the command itself works; fix it in ~/{shell.startup_file} or a file it loads, then start a new Claude Code session",
            )
        else:
            return None
    return problems


def execute_command(arguments: Sequence[str], lock_descriptor: int | None) -> int:
    """Run a command whose output goes straight to this script's own output, handing it the install lock this run
    holds, if any, so the command runs inside it."""
    return subprocess.run(list(arguments), check=False, **make_lock_handoff(lock_descriptor)).returncode


def make_lock_handoff(lock_descriptor: int | None) -> dict[str, Any]:
    """The subprocess options that hand a child the install lock: the descriptor itself, and the variable naming it."""
    if lock_descriptor is None:
        return {}
    else:
        environment = {**make_locked_environment(os.environ), INSTALL_LOCK_VARIABLE: str(lock_descriptor)}

        return {"pass_fds": (lock_descriptor,), "env": environment}


def make_locked_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """A Git command handed a lock may leave its automatic maintenance running in the background, and that keeps the
    lock held after the command ends (seen with git 2.43 on 2026-12-07, review of the code), so every Git under a
    command that holds one runs with it off, through the configuration variables Git 2.31 and later read; an older Git
    ignores them, and a count already set but unreadable is left to Git, which refuses it as it would anyway."""
    try:
        count = int(environment.get(GIT_CONFIG_COUNT_VARIABLE, "0"))
    except ValueError:
        return dict(environment)
    else:
        added = {
            f"{prefix}{count + index}": text
            for index, (key, value) in enumerate(GIT_SETTINGS_UNDER_LOCK)
            for prefix, text in ((GIT_CONFIG_KEY_PREFIX, key), (GIT_CONFIG_VALUE_PREFIX, value))
        }

        return {**environment, **added, GIT_CONFIG_COUNT_VARIABLE: str(count + len(GIT_SETTINGS_UNDER_LOCK))}


def find_held_locks() -> tuple[int, ...]:
    """The install lock INSTALL_LOCK_VARIABLE names, when it is open on this home folder's lock file, and the merge
    tools' lock INTEGRATION_LOCK_VARIABLE names, when it is open, so a command still writing after this run was killed,
    such as a fast-forward of the checkout, keeps both held until it ends."""
    if sys.platform == "win32":
        return ()
    else:
        install_lock = read_inherited_lock(Path.home() / STATE_DIRECTORY / INSTALL_LOCK_FILE)
        integration_lock = read_named_descriptor(os.environ.get(INTEGRATION_LOCK_VARIABLE, ""))

        return tuple(descriptor for descriptor in (install_lock, integration_lock) if descriptor is not None)


def name_open_file(descriptor: int) -> str:
    """The descriptor with the device and inode of the file it is open on, so a process that inherited the variable but
    not the descriptor never hands on another file that happens to have the same number (review of the code,
    2026-12-07)."""
    opened = os.fstat(descriptor)

    return NAMED_FILE_SEPARATOR.join(str(number) for number in (descriptor, opened.st_dev, opened.st_ino))


def read_named_descriptor(text: str) -> int | None:
    """The descriptor name_open_file named, while it is still open on that same file, or None."""
    try:
        descriptor, device, inode = (int(part) for part in text.split(NAMED_FILE_SEPARATOR))
        opened = os.fstat(descriptor)
    except (ValueError, OverflowError, OSError):
        return None
    else:
        return descriptor if (opened.st_dev, opened.st_ino) == (device, inode) else None


def run_required(run: Runner, arguments: Sequence[str]) -> str:
    """Run a command that must succeed and return what it printed."""
    result = run(arguments)

    if result.returncode == 0:
        return result.stdout.strip()
    else:
        output = (result.stderr or result.stdout).strip()
        raise InstallError(EXIT_COMMAND_FAILED, f"`{' '.join(arguments)}` failed: {output}")


def detect_platform(environment: Mapping[str, str], system_name: str) -> Platform:
    """Return the per-OS folders and checks; the only place that branches on the OS."""
    if system_name == SYSTEM_MACOS:
        applications = tuple(MACOS_APPLICATIONS_DIRECTORY / f"{name}.app" for name in MACOS_APPLICATIONS)

        return make_platform(environment, system_name, Path(environment["HOME"]), applications, HOOK_COMMANDS, True)
    elif system_name == SYSTEM_LINUX:
        return make_platform(environment, system_name, Path(environment["HOME"]), (), HOOK_COMMANDS, False)
    elif system_name == SYSTEM_WINDOWS:
        home = Path(environment["USERPROFILE"])

        return make_platform(environment, system_name, home, (), WINDOWS_HOOK_COMMANDS, False)
    else:
        raise InstallError(
            EXIT_UNSUPPORTED_PLATFORM,
            f"This script supports macOS, Linux, and Windows, not {system_name}.",
        )


def make_platform(
    environment: Mapping[str, str],
    system_name: str,
    home: Path,
    application_paths: Tuple[Path, ...],
    hook_commands: Tuple[str, ...],
    links_ego_skill: bool,
) -> Platform:
    return Platform(
        system_name=system_name,
        home=home,
        claude_home=resolve_tool_home(environment, "CLAUDE_CONFIG_DIR", home / DEFAULT_CLAUDE_HOME),
        codex_home=resolve_tool_home(environment, "CODEX_HOME", home / ".codex"),
        application_paths=application_paths,
        hook_commands=hook_commands,
        links_ego_skill=links_ego_skill,
        git_ignore_default=find_default_git_ignore(environment, system_name, home),
        login_shell=environment.get(SHELL_VARIABLE) or DEFAULT_SHELL,
        trash_folders=find_trash_folders(environment, system_name, home),
    )


def find_trash_folders(environment: Mapping[str, str], system_name: str, home: Path) -> tuple[Path, ...]:
    """The home trash folders whose top a Git folder must not reach; a relative `XDG_DATA_HOME` is ignored, as the XDG
    Base Directory Specification asks."""
    if system_name == SYSTEM_MACOS:
        return (home / MACOS_TRASH_NAME,)
    elif system_name == SYSTEM_LINUX:
        configured = environment.get(XDG_DATA_HOME_VARIABLE, "")
        data_home = Path(configured) if Path(configured).is_absolute() else home / DEFAULT_DATA_HOME
        trash = data_home / FREEDESKTOP_TRASH_NAME

        return (trash, trash / FREEDESKTOP_TRASH_ITEMS)
    else:
        return ()


def find_default_git_ignore(environment: Mapping[str, str], system_name: str, home: Path) -> Path:
    """The file Git reads for global ignores when core.excludesFile is unset (gitignore(5)): under XDG_CONFIG_HOME
    when it is set, else under the home folder Git uses, which on Windows is HOME before USERPROFILE."""
    config_home = environment.get(XDG_CONFIG_HOME_VARIABLE, "")

    if config_home:
        full_path = require_full_path(XDG_CONFIG_HOME_VARIABLE, config_home, EXIT_UNSUPPORTED_PLATFORM)

        return full_path / GIT_DEFAULT_IGNORE_FILE
    else:
        return find_git_home(environment, system_name, home) / CONFIG_FOLDER / GIT_DEFAULT_IGNORE_FILE


def require_full_path(name: str, value: str, exit_code: int) -> Path:
    """The value as a path, or an error for a relative one, which Git would read from whatever folder it runs in."""
    if Path(value).is_absolute():
        return Path(value)
    else:
        raise InstallError(
            exit_code,
            f"{name} is the relative path {value}, which Git reads from whatever folder it runs in; set it to a full path.",
        )


def find_git_home(environment: Mapping[str, str], system_name: str, home: Path) -> Path:
    """Git for Windows takes HOME, then HOMEDRIVE with HOMEPATH when that is a folder outside the system folder, a
    home share that may be disconnected, then USERPROFILE (compat/mingw.c), which may differ from the tools' folder."""
    if system_name == SYSTEM_WINDOWS:
        return find_windows_git_home(environment, home)
    else:
        return home


def find_windows_git_home(environment: Mapping[str, str], profile: Path) -> Path:
    git_home = environment.get(HOME_VARIABLE, "")
    drive = environment.get(HOME_DRIVE_VARIABLE, "")
    folder = environment.get(HOME_PATH_VARIABLE, "")

    if git_home:
        return Path(git_home)
    elif drive and folder and is_home_share(Path(drive + folder)):
        return Path(drive + folder)
    else:
        return profile


def is_home_share(share: Path) -> bool:
    folders = tuple(part.lower() for part in share.parts[-len(WINDOWS_SYSTEM_FOLDER) :])

    return folders != WINDOWS_SYSTEM_FOLDER and share.is_dir()


def resolve_tool_home(environment: Mapping[str, str], variable: str, default: Path) -> Path:
    if environment.get(variable):
        return Path(environment[variable])
    else:
        return default


def merge_settings(
    installed: dict[str, Any],
    repository: dict[str, Any],
    machine_values: dict[str, Any],
    owned_hooks: set[HookHandler],
    owned_denials: set[str],
) -> dict[str, Any]:
    """Merge settings.json: repository values win, and lines only this computer has stay, other apps' hooks and this
    computer's own deny rules included."""
    merged = dict(installed)
    keys = list(repository) + [key for key in machine_values if key not in repository]

    for key in keys:
        if key in MERGE_BY_NAME_KEYS:
            merged[key] = {**installed.get(key, {}), **repository.get(key, {}), **machine_values.get(key, {})}
        elif key == HOOKS_KEY:
            merged[key] = merge_hooks(installed.get(key), repository[key], owned_hooks)
        elif key == PERMISSIONS_KEY:
            merged[key] = merge_permissions(installed.get(key), repository[key], owned_denials)
        elif key == PLUGIN_CONFIGS_KEY:
            merged[key] = merge_plugin_configs(installed.get(key), repository[key])
        else:
            merged[key] = repository[key]
    return merged


def merge_plugin_configs(installed: object, repository: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the plugins and options only this computer sets; for each option the repository sets, its value wins."""
    kept = read_mapping(installed)
    merged = dict(kept)

    for plugin, config in repository.items():
        local = read_mapping(kept.get(plugin))
        options = {**read_mapping(local.get(PLUGIN_OPTIONS_KEY)), **read_mapping(config.get(PLUGIN_OPTIONS_KEY))}

        merged[plugin] = {**local, **config, PLUGIN_OPTIONS_KEY: options}
    return merged


def read_mapping(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    else:
        return {}


def read_claude_version(run: Runner) -> tuple[int, ...] | None:
    """The version, or None when the command fails, since a failed lookup must not stop the install."""
    try:
        result = run([CLAUDE_COMMAND, VERSION_OPTION])
        match = CLAUDE_VERSION_PATTERN.search(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        match = None

    if match:
        return tuple(int(part) for part in match.groups())
    else:
        return None


def merge_hooks(installed: object, repository: Mapping[str, Any], owned: set[HookHandler]) -> dict[str, Any]:
    """Put the repository's hook groups first in each event and keep every handler it does not own after them."""
    kept = keep_unowned_hooks(installed, owned | list_hook_handlers(repository))
    events = list(repository) + [event for event in kept if event not in repository]

    return {event: [*repository.get(event, []), *kept.get(event, [])] for event in events}


def merge_permissions(installed: object, repository: Mapping[str, Any], owned: set[str]) -> dict[str, Any]:
    """Take the repository's permissions and keep after its deny rules those only this computer added, such as a folder
    of its own that sessions must not read, since a deny rule only narrows what a session may do (decision 2026-12-01);
    allow rules and the other keys stay the repository's."""
    kept = keep_unowned_denials(installed, owned | set(list_deny_rules(repository)))

    if kept:
        return {**repository, DENY_KEY: [*list_deny_rules(repository), *kept]}
    else:
        return dict(repository)


def keep_unowned_denials(permissions: object, owned: set[str]) -> list[str]:
    return list(dict.fromkeys(rule for rule in list_deny_rules(permissions) if rule not in owned))


def list_deny_rules(permissions: object) -> list[str]:
    """The text rules of a settings `permissions` value's deny list in order; a value of another shape holds none."""
    rules = permissions.get(DENY_KEY) if isinstance(permissions, dict) else None

    return [rule for rule in rules if isinstance(rule, str)] if isinstance(rules, list) else []


def keep_unowned_hooks(hooks: object, owned: set[HookHandler]) -> dict[str, list[Any]]:
    """Cut each hook group down to the handlers not owned; an entry that is not a hook group stays as it is."""
    kept: dict[str, list[Any]] = {}

    for event, entry in iterate_hook_entries(hooks):
        group = read_hook_group(entry)

        if group is None:
            kept.setdefault(event, []).append(entry)
        else:
            handlers = [
                handler for handler in group[HOOK_HANDLERS_KEY] if make_hook_handler(event, handler) not in owned
            ]

            if handlers:
                kept.setdefault(event, []).append({**group, HOOK_HANDLERS_KEY: handlers})
    return kept


def list_hook_handlers(hooks: object) -> set[HookHandler]:
    handlers: set[HookHandler] = set()

    for event, entry in iterate_hook_entries(hooks):
        group = read_hook_group(entry)

        if group is not None:
            handlers.update(make_hook_handler(event, handler) for handler in group[HOOK_HANDLERS_KEY])
    return handlers


def list_kept_hooks(kept: Mapping[str, Sequence[Any]]) -> list[tuple[str, Any]]:
    """Each kept handler with its event, and each kept entry that is not a hook group as it is."""
    hooks: list[tuple[str, Any]] = []

    for event, entries in kept.items():
        for entry in entries:
            group = read_hook_group(entry)

            if group is None:
                hooks.append((event, entry))
            else:
                hooks.extend((event, handler) for handler in group[HOOK_HANDLERS_KEY])
    return hooks


def iterate_hook_entries(hooks: object) -> Iterator[tuple[str, object]]:
    """Each (event, entry) of a settings.json `hooks` value, skipping what is not a list of entries per event."""
    if isinstance(hooks, dict):
        for event, entries in hooks.items():
            if isinstance(entries, list):
                yield from ((event, entry) for entry in entries)


def read_hook_group(entry: object) -> dict[str, Any] | None:
    if isinstance(entry, dict) and isinstance(entry.get(HOOK_HANDLERS_KEY), list):
        return entry
    else:
        return None


def make_hook_handler(event: str, handler: object) -> HookHandler:
    """Know a handler by its command, or by its whole value when it has none; the matcher may change too."""
    return HookHandler(event, read_hook_command(handler) or json.dumps(handler, sort_keys=True))


def read_hook_command(handler: object) -> str | None:
    command = handler.get(HOOK_COMMAND_KEY) if isinstance(handler, dict) else None

    return command if isinstance(command, str) else None


def find_hook_app(handler: object) -> str:
    """The app in APP_HOOK_MARKERS whose marker the handler holds, or "" when none does."""
    text = json.dumps(handler)

    return next((app for app, marker in APP_HOOK_MARKERS.items() if marker in text), "")


def describe_hook(handler: object) -> str:
    return (read_hook_command(handler) or json.dumps(handler))[:HOOK_PREVIEW_CHARACTERS]


def parse_json_object(text: str) -> dict[str, Any]:
    """Text that is not a JSON object reads as empty, so a damaged record or another app's file never stops the run."""
    try:
        value = json.loads(text)

        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def parse_json_value(text: str) -> object:
    """Text that is not JSON reads as None."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def make_codex_hooks(
    settings: Mapping[str, Any],
    coverage: Mapping[str, Any],
    environment: str,
    claude_home: str,
) -> list[CodexHook]:
    """Our Codex lines, in settings.json order: one for each check script and event that an applied row of
    `environment` names, running that script's settings.json handler the way Codex needs, from the Claude folder
    `claude_home` names (make_claude_home_text)."""
    targets = list_codex_hook_targets(coverage, environment)
    answering = list_answering_codex_targets(coverage, environment)
    variables = settings.get(ENVIRONMENT_KEY, {})
    hooks: dict[tuple[str, str], CodexHook] = {}

    for event, entry in iterate_hook_entries(settings.get(HOOKS_KEY)):
        group = read_hook_group(entry) or {}

        for handler in group.get(HOOK_HANDLERS_KEY, []):
            check = find_hook_script(handler)
            target = (check, event)

            if target in targets and target not in hooks:
                script = coverage["scripts"][check]
                command = make_codex_command(check, handler, script, variables, claude_home, target in answering)

                hooks[target] = make_codex_hook(event, check, group, handler, targets[target], command)
    check_codex_targets_found(targets, hooks)
    return list(hooks.values())


def list_codex_hook_targets(
    coverage: Mapping[str, Any],
    environment: str,
) -> dict[tuple[str, str], tuple[str, ...] | None]:
    """Each (check script, event) the applied rows of `environment` run, with the tools it matches: the rows' tools
    together, or None for every tool when a row names none."""
    entries = {feature["id"]: feature["entry"] for feature in coverage["features"]}
    targets: dict[tuple[str, str], tuple[str, ...] | None] = {}

    for row in list_coverage_rows(coverage, environment):
        if row["status"] == APPLIED_STATUS:
            for hook in row["hooks"]:
                target = (entries[row["feature"]], hook["event"])
                tools = hook.get("tools")
                current = targets.get(target, ())

                targets[target] = None if current is None or tools is None else tuple(sorted({*current, *tools}))
    return targets


def list_answering_codex_targets(coverage: Mapping[str, Any], environment: str) -> set[tuple[str, str]]:
    """Each (check script, event) an applied row of `environment` runs for a feature that answers the call there, such
    as a refusal or a question, rather than only recording it or giving a notice."""
    features = {feature["id"]: feature for feature in coverage["features"]}

    return {
        (features[row["feature"]]["entry"], hook["event"])
        for row in list_coverage_rows(coverage, environment)
        if row["status"] == APPLIED_STATUS and features[row["feature"]]["action"] not in NON_ANSWERING_ACTIONS
        for hook in row["hooks"]
    }


def list_codex_tested_versions(coverage: Mapping[str, Any], environment: str) -> set[str]:
    rows = list_coverage_rows(coverage, environment)

    return {row["evidence"]["version"] for row in rows if row["status"] == APPLIED_STATUS}


def find_hook_script(handler: object) -> str:
    """The scripts/ file a settings.json handler runs, or "" when it runs none."""
    match = HOOK_SCRIPT_PATTERN.search(read_hook_command(handler) or "")

    return match.group(1) if match else ""


def make_codex_hook(
    event: str,
    check: str,
    group: Mapping[str, Any],
    handler: Mapping[str, Any],
    tools: tuple[str, ...] | None,
    command: str,
) -> CodexHook:
    codex_handler: dict[str, Any] = {HOOK_TYPE_KEY: HOOK_COMMAND_TYPE, HOOK_COMMAND_KEY: command}
    matcher = find_codex_matcher(event, group, tools)
    codex_group: dict[str, Any] = {} if matcher is None else {HOOK_MATCHER_KEY: matcher}

    if HOOK_TIMEOUT_KEY in handler:
        codex_handler[HOOK_TIMEOUT_KEY] = handler[HOOK_TIMEOUT_KEY]
    codex_group[HOOK_HANDLERS_KEY] = [codex_handler]
    return CodexHook(event, check, codex_group)


def make_codex_command(
    check: str,
    handler: Mapping[str, Any],
    script: Mapping[str, Any],
    variables: Mapping[str, Any],
    claude_home: str,
    answers: bool,
) -> str:
    """The settings.json command answering in Codex's form (--tool codex), with the settings.json `env` values the
    script reads set on the command line, since Codex has no such setting, and the Claude folder named as
    `claude_home` gives it. Where the check `answers` calls in Codex and Claude Code refuses the call when the
    check fails to run (onFailure block), a failed run exits 2, which Codex reads as a refusal; a check that only
    records or gives notices in Codex answers nothing there, so its failed run stays a notice."""
    names = [name for name in script["environment"] if name in variables]
    prefix = "".join(f"{name}={shlex.quote(str(variables[name]))} " for name in names)
    script_command = str(handler[HOOK_COMMAND_KEY]).replace(CLAUDE_HOME_COMMAND_TEXT, claude_home)
    command = f"{prefix}{script_command} {CODEX_TOOL_ARGUMENTS}"

    if answers and handler.get(HOOK_ON_FAILURE_KEY) == BLOCKING_ON_FAILURE:
        message = shlex.quote(CODEX_FAILED_CHECK_MESSAGE.format(check=check))

        return f"{command} || {{ echo {message} >&2; exit {CODEX_BLOCKING_EXIT}; }}"
    else:
        return command


def make_claude_home_text(platform_paths: Platform) -> str:
    """How a Codex line names the Claude folder: as settings.json does for the usual one, or by its path, escaped for
    the double quotes settings.json puts around it, when CLAUDE_CONFIG_DIR moves it, so Codex runs the scripts the
    install wrote there."""
    if platform_paths.claude_home == platform_paths.home / DEFAULT_CLAUDE_HOME:
        return CLAUDE_HOME_COMMAND_TEXT
    else:
        return DOUBLE_QUOTED_SPECIAL.sub(r"\\\1", str(platform_paths.claude_home))


def find_codex_matcher(event: str, group: Mapping[str, Any], tools: tuple[str, ...] | None) -> str | None:
    """Codex names tools its own way, so a tool event matches the tools the coverage rows name, as an exact list; other
    events keep the settings.json matcher, since Codex's session-start sources and the like are Claude Code's."""
    matcher = group.get(HOOK_MATCHER_KEY)

    if event in CODEX_TOOL_EVENTS:
        return None if tools is None else "|".join(tools)
    elif event in CODEX_MATCHERLESS_EVENTS or matcher in ANY_MATCHERS:
        return None
    else:
        return matcher


def merge_codex_hooks(
    path: Path,
    installed: Mapping[str, list[Any]],
    desired: Sequence[CodexHook],
    owned: Mapping[tuple[str, str], str],
) -> dict[str, list[Any]]:
    """Our lines replaced where they stand, new ones after every other line of their event, and ours no longer wanted
    taken out. Codex keeps a line's trust under its place, so a change that would move another line stops instead."""
    events = dict.fromkeys([*installed, *(hook.event for hook in desired)])
    merged: dict[str, list[Any]] = {}

    for event in events:
        groups = installed.get(event, [])
        wanted = {hook.check: hook.group for hook in desired if hook.event == event}

        check_codex_lines_alone(path, event, groups, owned)
        event_groups = merge_codex_event(event, groups, wanted, owned)

        check_codex_places_kept(path, event, groups, event_groups, owned)
        if event_groups or (event in installed and not groups):
            merged[event] = event_groups
    return merged


def merge_codex_event(
    event: str,
    groups: Sequence[Any],
    wanted: Mapping[str, Mapping[str, Any]],
    owned: Mapping[tuple[str, str], str],
) -> list[Any]:
    merged: list[Any] = []
    placed: set[str] = set()

    for group in groups:
        check = find_codex_hook_check(event, group, owned)

        if check is None:
            merged.append(group)
        elif check in wanted and check not in placed:
            merged.append(wanted[check])
            placed.add(check)
    return merged + [group for check, group in wanted.items() if check not in placed]


def find_codex_hook_check(event: str, group: object, owned: Mapping[tuple[str, str], str]) -> str | None:
    """The check behind one of our lines (a line of one handler whose command we wrote), or None for any other line."""
    commands = list_codex_group_commands(group)

    if len(commands) == 1:
        return owned.get((event, commands[0]))
    else:
        return None


def list_codex_group_commands(group: object) -> list[str]:
    """The commands of a hooks.json line's handlers, in order; none for a line of another shape."""
    handlers = group.get(HOOK_HANDLERS_KEY) if isinstance(group, dict) else None

    return [read_hook_command(handler) or "" for handler in handlers] if isinstance(handlers, list) else []


def read_codex_hooks_file(path: Path, text: str | None) -> dict[str, Any]:
    """Codex's hooks.json as an object whose `hooks` maps each event to a list; a missing or blank file has none.
    Any other shape stops the merge, since writing over a file the install cannot read would lose other apps' lines."""
    value = {} if text is None or not text.strip() else parse_json_value(text)

    if isinstance(value, dict) and is_codex_hooks_value(value.get(HOOKS_KEY, {})):
        return value
    else:
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"{path} is not a hooks file the install can read, so it was not changed; fix or move it, then install again.",
        )


def is_codex_hooks_value(hooks: object) -> bool:
    return isinstance(hooks, dict) and all(isinstance(groups, list) for groups in hooks.values())


def list_codex_hooks_file_problems(value: Mapping[str, Any]) -> list[str]:
    """Why Codex 0.163.0 would skip every line of this hooks file (config/src/hook_config.rs `HooksFile`,
    hooks/src/engine/discovery.rs `load_hooks_json`): a top-level key it does not know, or a value of another kind
    where it reads one. Keys it does not know inside a line, and events it does not know, do not count, since Codex
    reads past them."""
    description = value.get(CODEX_DESCRIPTION_KEY)
    keys = [f"it has the top-level key {key!r}" for key in sorted(set(value) - CODEX_HOOKS_FILE_KEYS)]
    descriptions = [] if description is None or isinstance(description, str) else ["its description is not text"]
    lines = [
        describe_codex_group_problem(event, group)
        for event, groups in value.get(HOOKS_KEY, {}).items()
        if event in CODEX_HOOK_EVENTS
        for group in groups
    ]

    return [*keys, *descriptions, *(line for line in lines if line)]


def describe_codex_group_problem(event: str, group: object) -> str | None:
    """Why Codex 0.163.0 cannot read one line of `event`, or None when it can."""
    matcher = group.get(HOOK_MATCHER_KEY) if isinstance(group, dict) else None
    handlers = group.get(HOOK_HANDLERS_KEY, []) if isinstance(group, dict) else None

    if isinstance(group, dict) and (matcher is None or isinstance(matcher, str)) and isinstance(handlers, list):
        problems = [describe_codex_handler_problem(event, handler) for handler in handlers]

        return next((problem for problem in problems if problem), None)
    else:
        return f"a {event} line is not shaped as Codex reads one"


def describe_codex_handler_problem(event: str, handler: object) -> str | None:
    """Why Codex 0.163.0 cannot read one handler of a line, or None when it can; fields it does not know do not count."""
    kind = handler.get(HOOK_TYPE_KEY) if isinstance(handler, dict) else None
    fields = CODEX_HANDLER_FIELDS.get(kind) if isinstance(kind, str) else None

    if isinstance(handler, dict) and fields is not None:
        wrong = [name for name, value in fields.items() if not is_codex_field(handler, name, value)]

        return f"a {event} handler's {', '.join(wrong)} is not what Codex reads there" if wrong else None
    else:
        return f"a {event} handler has no type Codex knows"


def is_codex_field(handler: Mapping[str, Any], name: str, kind: CodexValue) -> bool:
    """Whether Codex reads one field of a handler; a missing one reads as its default, except required text."""
    if name in handler:
        return is_codex_value(handler[name], kind)
    else:
        return kind is not CodexValue.TEXT


def is_codex_value(value: object, kind: CodexValue) -> bool:
    """Whether Codex 0.163.0 reads `value` as a field of this kind: its counts take no booleans, fractions, or negative
    numbers, and a table holds no null anywhere, since Codex turns it into TOML."""
    if kind is CodexValue.TEXT:
        return isinstance(value, str)
    elif kind is CodexValue.OPTIONAL_TEXT:
        return value is None or isinstance(value, str)
    elif kind is CodexValue.OPTIONAL_COUNT:
        return value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)
    elif kind is CodexValue.FLAG:
        return isinstance(value, bool)
    else:
        return isinstance(value, dict) and is_toml_value(value)


def is_toml_value(value: object) -> bool:
    """Whether a JSON value has a TOML form: TOML has no null."""
    if isinstance(value, dict):
        return all(is_toml_value(item) for item in value.values())
    elif isinstance(value, list):
        return all(is_toml_value(item) for item in value)
    else:
        return value is not None


def read_codex_hooks_record(path: Path) -> dict[tuple[str, str], str]:
    """(event, Codex command) -> check for each line the install wrote last time. A damaged record stops the merge,
    since reading it as empty would leave our lines in hooks.json as if they were another app's."""
    text = read_text_if_exists(path)
    record = parse_json_value(text) if text is not None else {CODEX_RECORD_LINES_KEY: []}
    lines = record.get(CODEX_RECORD_LINES_KEY) if isinstance(record, dict) else None

    if isinstance(lines, list) and all(is_codex_record_line(line) for line in lines):
        return {
            (line[CODEX_RECORD_EVENT_KEY], line[CODEX_RECORD_COMMAND_KEY]): line[CODEX_RECORD_CHECK_KEY]
            for line in lines
        }
    else:
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"{path} could not be read, so Codex's hooks.json was not changed; move it aside and install again, and any line of ours only it knew then shows in --check as this computer's own.",
        )


def is_codex_record_line(line: object) -> bool:
    return isinstance(line, dict) and all(isinstance(line.get(field), str) for field in CODEX_RECORD_FIELDS)


def make_codex_hooks_record(hooks: Sequence[CodexHook]) -> str:
    lines = [
        {
            CODEX_RECORD_EVENT_KEY: hook.event,
            CODEX_RECORD_CHECK_KEY: hook.check,
            CODEX_RECORD_COMMAND_KEY: hook.command,
        }
        for hook in hooks
    ]

    return format_json({CODEX_RECORD_LINES_KEY: lines})


def make_codex_hook_key(hooks_path: Path, event: str, group_index: int) -> str:
    """The name Codex keeps a line's trust under in config.toml: hooks.json's path in the Codex folder with its links
    resolved, the event, and the line's place."""
    return f"{hooks_path}:{make_codex_event_label(event)}:{group_index}:0"


def make_codex_event_label(event: str) -> str:
    return WORD_START.sub("_", event).lower()


def make_codex_hook_hash(event: str, group: Mapping[str, Any]) -> str:
    """The hash Codex compares with the trusted_hash it stored when the user trusted this line in /hooks."""
    handler = normalize_codex_handler(event, group[HOOK_HANDLERS_KEY][0])
    identity: dict[str, Any] = {CODEX_EVENT_NAME_KEY: make_codex_event_label(event), HOOK_HANDLERS_KEY: [handler]}
    matcher = None if event in CODEX_MATCHERLESS_EVENTS else group.get(HOOK_MATCHER_KEY)

    if matcher is not None:
        identity[HOOK_MATCHER_KEY] = matcher
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    return CODEX_HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_codex_handler(event: str, handler: Mapping[str, Any]) -> dict[str, Any]:
    """A handler as Codex hashes it: the timeout filled in and kept in range, and defaults left out."""
    timeout = handler.get(HOOK_TIMEOUT_KEY)
    status_message = handler.get(CODEX_STATUS_MESSAGE_KEY)
    context_limit = handler.get(CODEX_CONTEXT_LIMIT_KEY)
    normalized = {
        HOOK_TYPE_KEY: HOOK_COMMAND_TYPE,
        HOOK_COMMAND_KEY: handler[HOOK_COMMAND_KEY],
        HOOK_TIMEOUT_KEY: normalize_codex_timeout(event, timeout),
        CODEX_ASYNC_KEY: bool(handler.get(CODEX_ASYNC_KEY, False)),
    }

    if status_message is not None:
        normalized[CODEX_STATUS_MESSAGE_KEY] = status_message
    if context_limit not in (None, CODEX_CONTEXT_LIMIT_DEFAULT) and event in CODEX_CONTEXT_LIMIT_EVENTS:
        normalized[CODEX_CONTEXT_LIMIT_KEY] = context_limit
    return normalized


def normalize_codex_timeout(event: str, timeout: int | None) -> int:
    if event in CODEX_SHORT_TIMEOUT_EVENTS:
        seconds = CODEX_SHORT_TIMEOUT_DEFAULT if timeout is None else timeout

        return min(CODEX_SHORT_TIMEOUT_MAXIMUM, max(CODEX_TIMEOUT_MINIMUM, seconds))
    else:
        return max(CODEX_TIMEOUT_MINIMUM, CODEX_TIMEOUT_DEFAULT if timeout is None else timeout)


def read_codex_hook_states(text: str) -> dict[str, dict[str, object]] | None:
    """The [hooks.state."<key>"] tables Codex writes to config.toml when the user trusts or turns off a line, read as
    Codex 0.163.0 reads them (hooks/src/config_rules.rs): it skips a table holding a value of another kind whole. None
    when they are written in a form this reader does not follow (an inline table, dotted keys, a value over several
    lines), since a guess could call an untrusted line trusted."""
    states: dict[str, dict[str, object]] = {}
    key: str | None = None
    table = ""
    readable = True

    for line in text.splitlines():
        header = CODEX_HOOK_STATE_HEADER.match(line)
        other_header = TOML_TABLE_HEADER.match(line) or TOML_ARRAY_TABLE_HEADER.match(line)
        assignment = TOML_ASSIGNMENT.match(line)

        if header:
            key = read_toml_key(header.group(1)).strip()
            states.setdefault(key, {})
        elif other_header:
            key = None
            table = other_header.group(1)
        elif assignment and key is not None:
            value = read_toml_scalar(assignment.group(2))

            states[key][read_toml_key(assignment.group(1))] = value
            readable = readable and value is not UNREAD_TOML_VALUE
        elif assignment:
            readable = readable and not is_codex_state_assignment(table, assignment.group(1))
    if readable:
        return {name: state for name, state in states.items() if is_codex_hook_state(state)}
    else:
        return None


def is_codex_hook_state(state: Mapping[str, object]) -> bool:
    """Whether Codex reads a table as a hook state: it skips one whose enabled is not a boolean or whose trusted_hash
    is not text."""
    enabled = state.get(CODEX_ENABLED_KEY, False)
    trusted_hash = state.get(CODEX_TRUSTED_HASH_KEY, "")

    return isinstance(enabled, bool) and isinstance(trusted_hash, str)


def is_codex_state_assignment(table: str, key: str) -> bool:
    """Whether a key outside the [hooks.state."<key>"] tables still sets hook states, as dotted keys or an inline
    table do."""
    path = TOML_SPACE.sub("", f"{table}.{key}" if table else key)

    return path == CODEX_HOOKS_TABLE or path == CODEX_STATE_TABLE or path.startswith(f"{CODEX_STATE_TABLE}.")


def read_toml_key(text: str) -> str:
    """A TOML key as written, without the quotes of a quoted one."""
    value = read_toml_scalar(text) if text.startswith(TOML_QUOTES) else text

    return value if isinstance(value, str) else ""


def read_toml_scalar(text: str) -> object:
    """A one-line TOML value as a hook state field could take it: a string or a boolean as Python reads it, None for
    another one-line value such as a number, and UNREAD_TOML_VALUE for one this reader does not follow."""
    match = TOML_SCALAR.match(text)
    token = match.group(1) if match else ""

    if token.startswith("'"):
        return token[1:-1]
    elif token.startswith('"'):
        value = parse_json_value(token)

        return value if isinstance(value, str) else UNREAD_TOML_VALUE
    elif token in TOML_BOOLEANS:
        return TOML_BOOLEANS[token]
    elif token:
        return None
    else:
        return UNREAD_TOML_VALUE


def list_other_codex_places(event: str, groups: Sequence[Any], owned: Mapping[tuple[str, str], str]) -> list[int]:
    return [index for index, group in enumerate(groups) if find_codex_hook_check(event, group, owned) is None]


def describe_codex_hook_state(hook: CodexHook, state: Mapping[str, object]) -> list[str]:
    """Codex runs a line only while its trusted hash equals the line's hash and it is not turned off; one sentence for
    each of those that fails."""
    label = f"{CODEX_HOOKS_FILE} {hook.event} {hook.check}"
    trusted_hash = state.get(CODEX_TRUSTED_HASH_KEY)
    lines = []

    if trusted_hash is None:
        lines.append(f"{label}: not trusted in Codex yet, so Codex does not run it; trust it in Codex's /hooks screen")
    elif trusted_hash != make_codex_hook_hash(hook.event, hook.group):
        lines.append(f"{label}: changed since it was trusted, so Codex does not run it; trust it again in /hooks")
    if state.get(CODEX_ENABLED_KEY) is False:
        lines.append(f"{label}: turned off in Codex's /hooks screen, so Codex does not run it")
    return lines


def check_codex_targets_found(
    targets: Mapping[tuple[str, str], object],
    hooks: Mapping[tuple[str, str], object],
) -> None:
    missing = [f"{script} on {event}" for script, event in targets if (script, event) not in hooks]

    if missing:
        raise InstallError(
            EXIT_UNREGISTERED,
            f"{COVERAGE_FILE} applies {', '.join(missing)} in Codex, but settings.json runs no such hook to install.",
        )


def check_codex_lines_alone(
    path: Path,
    event: str,
    groups: Sequence[Any],
    owned: Mapping[tuple[str, str], str],
) -> None:
    """Stop when one of our commands shares a line of `event` with another handler: the install could neither replace
    nor take out ours without moving that handler, which Codex would then ask to trust again."""
    shared = [
        commands
        for commands in map(list_codex_group_commands, groups)
        if len(commands) > 1 and any((event, command) in owned for command in commands)
    ]

    if shared:
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"{path}: another handler shares a {event} line with ours, so the install cannot change ours without moving it, and the file was not changed; take our handler out of that line by hand, then trust what moved in Codex's /hooks.",
        )


def check_codex_places_kept(
    path: Path,
    event: str,
    before: Sequence[Any],
    after: Sequence[Any],
    owned: Mapping[tuple[str, str], str],
) -> None:
    """Stop when the merge would move another line of `event`, since Codex would then ask to trust it again."""
    places_before = list_other_codex_places(event, before, owned)
    places_after = list_other_codex_places(event, after, owned)

    if places_before != places_after:
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"{path}: taking out our {event} line would move the lines after it, and Codex would ask to trust them "
            f"again, so it was not changed; take our line out by hand and trust the moved lines in Codex's /hooks.",
        )


def make_machine_settings(claude_home: Path, mods: Sequence[Mod]) -> dict:
    """Settings whose values are paths on this computer, so they never live in the repository."""
    marketplaces = {}
    plugin_directories = []

    for mod in mods:
        installed_path = str(claude_home / MODS_DIRECTORY / mod.name)
        marketplaces[mod.marketplace] = {"source": {"source": DIRECTORY_SOURCE, "path": installed_path}}
        plugin_directories.append(installed_path)
    if mods:
        return {
            MARKETPLACES_KEY: marketplaces,
            ENVIRONMENT_KEY: {PLUGIN_DIRECTORIES_VARIABLE: os.pathsep.join(plugin_directories)},
        }
    else:
        return {}


def merge_instruction_file(installed: Path, base: Path, repository: Path) -> str:
    result = subprocess.run(
        ["git", "merge-file", "-p", str(installed), str(base), str(repository)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    if result.returncode == 0:
        return result.stdout
    else:
        raise MergeConflictError(installed, result.stdout)


def set_toml_values(text: str, values: Mapping[str, object]) -> str:
    """Set codex/settings.json `config` in config.toml: plain values at the top level, objects as tables."""
    plain_values = {key: value for key, value in values.items() if not isinstance(value, dict)}
    updated = set_toml_top_level(text, plain_values)

    for table, table_values in values.items():
        if isinstance(table_values, dict):
            updated = set_toml_table(updated, table, table_values)
    return updated


def set_toml_top_level(text: str, values: Mapping[str, object]) -> str:
    """Replace or insert top-level keys before the first table; leave tables alone."""
    lines = text.splitlines(keepends=True)
    table_start = find_next_toml_table(lines, 0)
    head, remaining = replace_toml_keys(lines[:table_start], values)
    inserted = format_toml_lines(remaining)

    if inserted and not head and table_start < len(lines):
        inserted.append("\n")
    return "".join(inserted + head + lines[table_start:])


def set_toml_table(text: str, table: str, values: Mapping[str, object]) -> str:
    """Replace or insert keys of one table, adding the table at the end when it is missing."""
    lines = text.splitlines(keepends=True)
    header = next((index for index, line in enumerate(lines) if read_toml_table_name(line) == table), len(lines))
    table_end = find_next_toml_table(lines, header + 1)
    body, remaining = replace_toml_keys(lines[header + 1 : table_end], values)

    if header < len(lines):
        return "".join(lines[: header + 1] + format_toml_lines(remaining) + body + lines[table_end:])
    else:
        check_toml_table_free(table, lines[: find_next_toml_table(lines, 0)])
        return "".join(lines + make_toml_table_header(lines, table) + format_toml_lines(remaining))


def replace_toml_keys(lines: Sequence[str], values: Mapping[str, object]) -> Tuple[List[str], Dict[str, object]]:
    """Return the lines with each named key's value replaced, and the values no line held."""
    remaining = dict(values)
    replaced = []

    for line in lines:
        match = TOML_TOP_LEVEL_KEY.match(line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            check_single_line_value(key, line)
            replaced.append(format_toml_line(key, remaining.pop(key)))
        else:
            replaced.append(line)
    return replaced, remaining


def find_next_toml_table(lines: Sequence[str], start: int) -> int:
    return next((index for index in range(start, len(lines)) if is_toml_table_header(lines[index])), len(lines))


def make_toml_table_header(lines: Sequence[str], table: str) -> List[str]:
    line_end = "" if not lines or lines[-1].endswith("\n") else "\n"
    blank_line = "\n" if lines else ""

    return [f"{line_end}{blank_line}[{table}]\n"]


def read_toml_table_name(line: str) -> str:
    """Name a table header without its quotes, so [plugins."a@b"] reads as plugins.a@b; other lines read as ""."""
    match = TOML_TABLE_HEADER.match(line)

    return match.group(1).strip().replace('"', "").replace("'", "") if match else ""


def list_toml_keys(text: str) -> List[str]:
    """Name every table and every bare key in it as `table.key`; quoted keys are covered by their table."""
    keys = []
    table = ""

    for line in text.splitlines():
        table_name = read_toml_table_name(line)
        match = TOML_KEY.match(line)

        if table_name:
            table = table_name
            keys.append(table)
        elif match:
            keys.append(f"{table}.{match.group(1)}" if table else match.group(1))
    return keys


def make_codex_ownership(codex_settings: Mapping[str, Any]) -> KeyOwnership:
    config = codex_settings["config"]
    table_keys = {f"{table}.{key}" for table, values in config.items() if isinstance(values, dict) for key in values}
    marketplaces = tuple(f"{CODEX_MARKETPLACES_TABLE}.{name}" for name in codex_settings["marketplaces"])
    plugins = tuple(f"{CODEX_PLUGINS_TABLE}.{plugin}" for plugin in codex_settings["plugins"])

    return KeyOwnership(keys=frozenset(set(config) | table_keys), tables=marketplaces + plugins)


def is_codex_app_key(key: str) -> bool:
    """Whether the Codex app writes this key itself, so each computer keeps its own value."""
    is_app_marketplace = key.startswith(f"{CODEX_MARKETPLACES_TABLE}.{CODEX_APP_MARKETPLACE_PREFIX}")
    is_app_plugin = key.startswith(f"{CODEX_PLUGINS_TABLE}.") and f"@{CODEX_APP_MARKETPLACE_PREFIX}" in key

    return KeyOwnership(keys=frozenset(), tables=CODEX_APP_KEYS).owns(key) or is_app_marketplace or is_app_plugin


def check_toml_table_free(table: str, top_level_lines: Sequence[str]) -> None:
    """Refuse to add [table] where top-level keys already define it, which TOML forbids."""
    names = {match.group(1) for match in map(TOML_KEY.match, top_level_lines) if match}

    if any(name == table or name.startswith(table + ".") for name in names):
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"config.toml already sets {table} outside a [{table}] table, so it was not changed. Move those keys into [{table}], then run this script again.",
        )


def check_single_line_value(key: str, line: str) -> None:
    if is_multi_line_value(strip_toml_comment(line.split("=", 1)[1].strip())):
        raise InstallError(
            EXIT_MERGE_CONFLICT,
            f"config.toml: {key} spans several lines, so it was not changed. Write it on one line, then run this script again.",
        )


def strip_toml_comment(value: str) -> str:
    """Drop a trailing comment, reading # inside quoted text as text."""
    quote = ""
    escaped = False

    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif quote == '"' and character == "\\":
            escaped = True
        elif quote and character == quote:
            quote = ""
        elif not quote and character in TOML_QUOTES:
            quote = character
        elif not quote and character == TOML_COMMENT:
            return value[:index].rstrip()
    return value


def is_toml_table_header(line: str) -> bool:
    return bool(TOML_TABLE_HEADER.match(line) or TOML_ARRAY_TABLE_HEADER.match(line))


def is_multi_line_value(value: str) -> bool:
    opens_collection = value.startswith(("[", "{")) and not value.endswith(("]", "}"))
    opens_long_string = any(value.startswith(quote) and value.count(quote) == 1 for quote in TOML_LONG_STRING_QUOTES)

    return opens_collection or opens_long_string


def format_toml_lines(values: Mapping[str, object]) -> List[str]:
    return [format_toml_line(key, value) for key, value in values.items()]


def format_toml_line(key: str, value: object) -> str:
    return f"{key} = {format_toml_value(key, value)}\n"


def format_toml_value(key: str, value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    elif isinstance(value, int):
        return str(value)
    elif isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "[" + ", ".join(json.dumps(item, ensure_ascii=False) for item in value) + "]"
    else:
        raise InstallError(
            EXIT_UNREGISTERED,
            f"codex/settings.json: {key} must be text, a number, true/false, or a list of text.",
        )


def list_setting_names(settings: Mapping[str, Any]) -> Set[str]:
    """Name each top-level key, and each entry of the keys merged by name as `key.entry`."""
    names: Set[str] = set()

    for key, value in settings.items():
        if key in MERGE_BY_NAME_KEYS and isinstance(value, dict):
            names.update(f"{key}.{entry}" for entry in value)
        else:
            names.add(key)
    return names


def list_coverage_rows(coverage: Mapping[str, Any], environment: str) -> list[dict[str, Any]]:
    """The feature rows of one environment, each with its feature id; in an environment not tested yet every feature
    counts as missing for that environment's reason."""
    environment_entry = coverage["environments"][environment]

    if environment_entry["tested"]:
        return [
            {**row, "feature": feature["id"]}
            for feature in coverage["features"]
            for row in feature["rows"]
            if row["environment"] == environment
        ]
    else:
        return make_untested_rows(coverage, environment_entry["tool"], environment, environment_entry["reason"])


def make_untested_rows(coverage: Mapping[str, Any], tool: str, environment: str, reason: str) -> list[dict[str, Any]]:
    """A row per feature for a place no test covers: missing for `reason`, except a feature the tool's tested
    environments find not applicable, which no system makes applicable."""
    tool_environments = {name for name, entry in coverage["environments"].items() if entry["tool"] == tool}
    rows: list[dict[str, Any]] = []

    for feature in coverage["features"]:
        tool_rows = [row for row in feature["rows"] if row["environment"] in tool_environments]
        status = NOT_APPLICABLE_STATUS if tool_rows and is_not_applicable(tool_rows) else MISSING_STATUS
        reason_given = tool_rows[0]["reason"] if status == NOT_APPLICABLE_STATUS else reason

        rows.append(
            {
                "feature": feature["id"],
                "environment": environment,
                "path": ANY_PATH,
                "status": status,
                "reason": reason_given,
            }
        )
    return rows


def is_not_applicable(rows: Sequence[Mapping[str, Any]]) -> bool:
    return all(row["status"] == NOT_APPLICABLE_STATUS for row in rows)


def find_coverage_environment(coverage: Mapping[str, Any], tool: str, system_name: str) -> str | None:
    environments = coverage["environments"].items()

    return next(
        (name for name, entry in environments if entry["tool"] == tool and system_name in entry["systems"]),
        None,
    )


def find_feature_status(rows: Sequence[Mapping[str, Any]]) -> str:
    """One check's status over its paths in an environment: applied only when every path is."""
    statuses = {row["status"] for row in rows}

    if statuses == {APPLIED_STATUS}:
        return APPLIED_STATUS
    elif APPLIED_STATUS in statuses:
        return PARTLY_APPLIED_STATUS
    elif statuses == {NOT_APPLICABLE_STATUS}:
        return NOT_APPLICABLE_STATUS
    else:
        return MISSING_STATUS


def format_coverage_counts(rows: Sequence[Mapping[str, Any]]) -> str:
    """Checks counted once each by `find_feature_status`, so a check with several paths is not counted twice."""
    rows_by_feature: dict[str, list[Mapping[str, Any]]] = {}

    for row in rows:
        rows_by_feature.setdefault(row["feature"], []).append(row)
    counts = Counter(find_feature_status(feature_rows) for feature_rows in rows_by_feature.values())
    listed = ", ".join(f"{status.replace('-', ' ')} {counts[status]}" for status in REPORTED_STATUSES)

    return f"{listed} of {len(rows_by_feature)} checks"


def describe_missing_rows(coverage: Mapping[str, Any], tool: str, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    reasons: dict[str, list[str]] = {}
    missing_rows = [row for row in rows if row["status"] == MISSING_STATUS]

    for row in missing_rows:
        label = row["feature"] if row["path"] == ANY_PATH else f"{row['feature']} ({row['path']})"
        reasons.setdefault(row["reason"], []).append(label)
    missing_features = {row["feature"] for row in missing_rows}
    restrictions_by_feature = {
        feature["id"]: feature.get("restrictions", {}).get(tool, [])
        for feature in coverage["features"]
        if feature["id"] in missing_features
    }
    restriction_ids = dict.fromkeys(name for names in restrictions_by_feature.values() for name in names)
    unlimited = [feature for feature, names in restrictions_by_feature.items() if not names]

    return [
        *(f"missing: {', '.join(features)}. {reason}" for reason, features in reasons.items()),
        *(describe_restriction(coverage["restrictions"][name]) for name in restriction_ids),
        *([f"nothing limits the risk of these yet: {', '.join(unlimited)}"] if unlimited else []),
    ]


def describe_restriction(restriction: Mapping[str, Any]) -> str:
    check = restriction["check"]
    confirmation = (
        ", ".join(check["tests"]) if check["kind"] == SUITE_EVIDENCE else f"{check['how']}, read {check['date']}"
    )

    return (
        f"restriction: {restriction['summary']} It limits {restriction['limits']}; still open: "
        f"{restriction['remains']} (confirmed by {confirmation})"
    )


def read_tool_version(run: Runner, tool: str) -> str:
    try:
        match = VERSION_PATTERN.search(run([tool, VERSION_OPTION]).stdout)
    except (OSError, subprocess.SubprocessError):
        match = None
    return match.group(0) if match else UNKNOWN_VERSION


def print_hook_coverage(entries: Sequence[tuple[str, Sequence[str]]]) -> None:
    print(f"{COVERAGE_HEADING}:")
    for summary, details in entries:
        print(f"  - {summary}")
        for detail in details:
            print(f"      {detail}")


def find_base_copy(root: Path, destination: Path) -> Path:
    """The copy of an instruction file or settings.json installed last time, which its merge compares against."""
    return root / STATE_DIRECTORY / BASE_DIRECTORY / destination.name


def find_checkout_differences(run: Runner, repository_root: Path, now: float) -> List[Difference]:
    """List work in the checkout that is not committed, pushed, or pulled, fetching at most once an hour."""
    repository = str(repository_root)

    fetch_if_stale(run, repository, now)
    return list_uncommitted_work(run, repository) + list_unsynchronized_commits(run, repository)


def fetch_if_stale(run: Runner, repository: str, now: float) -> None:
    git_directory = run(["git", "-C", repository, "rev-parse", "--absolute-git-dir"]).stdout.strip()
    fetch_head = Path(git_directory) / FETCH_HEAD_FILE

    # Fresh only within the interval either way: a fetch made before the clock stepped back would otherwise hold off
    # the next one for as long as the step.
    if not fetch_head.exists() or abs(now - fetch_head.stat().st_mtime) > FETCH_INTERVAL_SECONDS:
        Deadline(run, CHECK_FETCH_SECONDS).run(["git", "-C", repository, "fetch", "--quiet"])


def list_uncommitted_work(run: Runner, repository: str) -> List[Difference]:
    changed = run(["git", "-C", repository, "status", "--porcelain"]).stdout.splitlines()

    if changed:
        return [Difference(DifferenceKind.UNCOMMITTED, f"{repository} has uncommitted changes")]
    else:
        return []


def list_unsynchronized_commits(run: Runner, repository: str) -> List[Difference]:
    result = run(["git", "-C", repository, "rev-list", "--left-right", "--count", f"HEAD...{UPSTREAM_REVISION}"])
    counts = result.stdout.split()

    if result.returncode != 0 or len(counts) != 2:
        return [Difference(DifferenceKind.NO_UPSTREAM, f"{repository} has no upstream branch to compare with")]
    else:
        ahead, behind = (int(count) for count in counts)
        differences = []

        if ahead:
            differences.append(Difference(DifferenceKind.UNPUSHED, f"{ahead} commits in {repository} are not pushed"))
        if behind:
            differences.append(
                Difference(
                    DifferenceKind.UNPULLED,
                    f"{behind} commits on the remote are not pulled into {repository}; for the original checkout, `{FROM_UPSTREAM_STEP}` installs what is merged and then fast-forwards it",
                ),
            )
        return differences


def read_checkout_record(claude_home: Path) -> Path | None:
    record = claude_home / CHECKOUT_RECORD
    text = record.read_text(encoding="utf-8").strip() if record.is_file() else ""

    if text:
        return Path(text)
    else:
        return None


def resolve_checkout(named: Path | None, recorded: Path | None, current: Path) -> Path:
    """The working checkout: the one --checkout names, else the recorded one while it has install.py, else this one.

    So a run from another copy of the repository, such as a temporary clone, leaves the record alone.
    """
    if named is not None:
        return named
    elif recorded is not None and has_install_script(recorded):
        return recorded
    else:
        return current


def has_install_script(path: Path) -> bool:
    return (path / INSTALL_SCRIPT).is_file()


def shorten_commit(commit: str) -> str:
    return commit[:SHORT_COMMIT_LENGTH]


def describe_git_failure(result: subprocess.CompletedProcess[str]) -> str:
    return " ".join(result.stderr.split()) or f"git exited with {result.returncode}"


def read_head_commit(run: Runner, repository: Path) -> str | None:
    """The commit a checkout has checked out, or None when Git cannot read it there."""
    result = run(["git", "-C", str(repository), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
    commit = result.stdout.strip()

    if result.returncode == 0 and commit:
        return commit
    else:
        return None


def find_fast_forward_problem(run: Runner, checkout: Path, head: str, installed: str) -> str | None:
    """Why the recorded checkout may not move from `head` to the `installed` commit, or None when it may.

    A linked worktree belongs to its owner session, so only the original checkout moves, and only as merging does.
    """
    if is_original_checkout(checkout):
        return find_branch_problem(run, str(checkout), head, installed)
    else:
        return "it is not its repository's original checkout"


def find_branch_problem(run: Runner, repository: str, head: str, installed: str) -> str | None:
    """Another branch checked out is someone's choice, a tracked change would be merged into, a commit origin's default
    branch does not hold is not merged work, and a checkout already past the commit, as after a --revision run, would
    have to move back, so each of those stays where it is. pr-merge.py leaves the original checkout on the first two
    grounds too; the last two are needed because an install, unlike a merge, can install a commit that is not merged
    or one older than the checkout."""
    branch = read_remote_head_branch(run, repository)
    current = run(["git", "-C", repository, "symbolic-ref", "--quiet", "--short", "HEAD"]).stdout.strip()

    if not branch:
        return f"Git could not name the default branch of {DEFAULT_REMOTE} there"
    elif current != branch:
        return f"it has {current or 'a detached HEAD'} checked out, not {branch}"
    elif has_tracked_changes(run, repository):
        return "it has uncommitted changes to tracked files, or Git could not list them"
    elif not holds_commit_after_fetching(run, repository, f"{REMOTE_BRANCH_PREFIX}{branch}", installed):
        return f"{DEFAULT_REMOTE}/{branch} there does not hold {shorten_commit(installed)}"
    elif not is_ancestor(run, repository, head, installed):
        return f"it is ahead of {shorten_commit(installed)} or apart from it"
    else:
        return None


def holds_commit_after_fetching(run: Runner, repository: str, tip: str, commit: str) -> bool:
    """Fetch once, a dry run included, when the tip does not hold the commit yet, as when this install ran from another
    clone that fetched it there; the outer --from-upstream run fetches in its own repository anyway."""
    if is_ancestor(run, repository, commit, tip):
        return True
    else:
        fetch = run_within_limit(
            run,
            ["git", "-C", repository, "fetch", "--quiet", DEFAULT_REMOTE],
            GIT_NETWORK_SECONDS,
        )

        return fetch.returncode == 0 and is_ancestor(run, repository, commit, tip)


def is_original_checkout(checkout: Path) -> bool:
    """A linked worktree has a .git file that points to the repository's own folder; so does a clone made with
    --separate-git-dir or a submodule, which are left as they are too."""
    return (checkout / GIT_DIRECTORY_NAME).is_dir()


def has_tracked_changes(run: Runner, repository: str) -> bool:
    """A status Git cannot give counts as changes, so nothing moves over what could not be checked."""
    status = run(["git", "-C", repository, "status", "--porcelain", "--untracked-files=no"])

    return status.returncode != 0 or bool(status.stdout.strip())


def is_ancestor(run: Runner, repository: str, ancestor: str, descendant: str) -> bool:
    return run(["git", "-C", repository, "merge-base", "--is-ancestor", ancestor, descendant]).returncode == 0


def read_default_branch(run: Runner, repository: str) -> tuple[str, str]:
    """Name origin's default branch and the commit it pointed at when last fetched, whatever branch is checked out."""
    return read_branch_tip(run, repository, read_remote_head_branch(run, repository))


def read_recorded_default_branch(run: Runner, repository: str) -> tuple[str, str]:
    """As read_default_branch, without asking the remote: a copy checks its commit within the scheduled install's time
    limit, and the run that made it has checked that this record names the branch the remote does."""
    return read_branch_tip(run, repository, read_recorded_head_branch(run, repository))


def check_recorded_default_branch(run: Runner, repository: str, name: str) -> None:
    """The copy reads only the recorded default branch, so one the remote renamed would stop it with a step that cannot
    help; the record is mended by hand rather than here, since an install writes no Git setting (review, 2026-12-17)."""
    recorded = read_recorded_head_branch(run, repository)

    if name != f"{DEFAULT_REMOTE}/{recorded}":
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{DEFAULT_REMOTE} names {name} as its default branch, but {repository} records {recorded or 'none'}. Run {make_head_repair_step(repository)} there, then install again.",
        )


def read_branch_tip(run: Runner, repository: str, branch: str) -> tuple[str, str]:
    ref = f"{REMOTE_BRANCH_PREFIX}{branch}^{{commit}}"
    commit = run(["git", "-C", repository, "rev-parse", "--verify", "--quiet", ref])

    if branch and commit.returncode == 0:
        return f"{DEFAULT_REMOTE}/{branch}", commit.stdout.strip()
    else:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{repository} has no fetched default branch of {DEFAULT_REMOTE} to install from. Run {make_head_repair_step(repository)} there, or run this from a clone of the repository.",
        )


def make_head_repair_step(repository: str) -> str:
    return f"`git -C {repository} remote set-head {DEFAULT_REMOTE} --auto`"


def read_remote_head_branch(run: Runner, repository: str) -> str:
    """Ask the remote first, since its default branch can change; else use the remote HEAD recorded at clone time."""
    asked = run_within_limit(
        run,
        ["git", "-C", repository, "ls-remote", "--symref", DEFAULT_REMOTE, "HEAD"],
        GIT_NETWORK_SECONDS,
    )
    lines = [line for line in asked.stdout.splitlines() if line.startswith(SYMBOLIC_REF_PREFIX)]
    named = [line[len(SYMBOLIC_REF_PREFIX) :].split()[0] for line in lines]

    if asked.returncode == 0 and named:
        return named[0]
    else:
        return read_recorded_head_branch(run, repository)


def read_recorded_head_branch(run: Runner, repository: str) -> str:
    recorded = run(["git", "-C", repository, "symbolic-ref", "--quiet", REMOTE_HEAD_REF])

    if recorded.returncode == 0 and recorded.stdout.strip().startswith(REMOTE_BRANCH_PREFIX):
        return recorded.stdout.strip()[len(REMOTE_BRANCH_PREFIX) :]
    else:
        return ""


def find_source_repository(run: Runner, repository_root: Path) -> Path:
    """The repository whose origin decides what is reviewed: origin is followed through local repositories (a copy, a
    clone of a task worktree, a bare clone of one) to the first whose origin is a network address or a bare repository
    with no local origin of its own. Every local origin on the way must be there, since a folder that is gone cannot
    show what its own origin was (review of the code, 2026-12-17)."""
    repository = repository_root.resolve()
    visited: list[Path] = []

    for _ in range(SOURCE_HOP_LIMIT):
        origin = read_local_origin(run, repository)

        visited.append(repository)
        if origin is None or is_last_remote(run, origin):
            return repository
        else:
            check_origin_not_visited(origin, visited)
            repository = origin
    raise InstallError(
        EXIT_COMMAND_FAILED,
        f"{DEFAULT_REMOTE} passes through more than {SOURCE_HOP_LIMIT} local clones from {repository_root}, {NO_SOURCE_FOUND}.",
    )


def is_last_remote(run: Runner, origin: Path) -> bool:
    """A bare repository ends the chain only when it is not itself a clone of a local folder, as a bare clone of a task
    worktree would be; like read_repository_kind, it raises when the folder is no repository."""
    if read_repository_kind(run, origin) == RepositoryKind.BARE:
        url = read_origin_url(run, origin)

        return not (url and is_local_url(url))
    else:
        return False


def check_origin_not_visited(origin: Path, visited: Sequence[Path]) -> None:
    if origin in visited:
        raise InstallError(EXIT_COMMAND_FAILED, f"{DEFAULT_REMOTE} leads back to {origin}, {NO_SOURCE_FOUND}.")


def read_local_origin(run: Runner, repository: Path) -> Path | None:
    """The folder origin names, or None for a network address; a relative path is read from the repository's folder."""
    url = read_origin_url(run, repository)

    if url and is_local_url(url):
        return (repository / url.removeprefix(FILE_URL_PREFIX)).resolve()
    elif url:
        return None
    else:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{repository} has no {DEFAULT_REMOTE} to install from. Run this from a clone of the repository.",
        )


def read_origin_url(run: Runner, repository: Path) -> str:
    """Origin's address, or an empty string when the repository has none."""
    url = run(["git", "-C", str(repository), "remote", "get-url", DEFAULT_REMOTE])

    return url.stdout.strip() if url.returncode == 0 else ""


def is_local_url(url: str) -> bool:
    """Git's reading: file:// names a folder, any other scheme a network address, and so does a colon before any slash
    (host:path), except a drive letter on Windows, where Git reads it as a folder."""
    colon = url.find(":")
    slash = url.find("/")
    is_drive = sys.platform == "win32" and bool(WINDOWS_DRIVE_PATTERN.match(url))
    is_host_path = colon >= 0 and not 0 <= slash < colon and not is_drive

    return url.startswith(FILE_URL_PREFIX) or (URL_SCHEME_SEPARATOR not in url and not is_host_path)


class RepositoryKind(Enum):
    BARE = auto()
    WORKING = auto()


def read_repository_kind(run: Runner, folder: Path) -> RepositoryKind:
    """Git looks upward from a folder for a repository, so the folder counts only as the repository itself: its Git
    folder (bare, or a working tree's .git), or a working tree with its own .git."""
    answer = run(["git", "-C", str(folder), "rev-parse", "--is-bare-repository", "--absolute-git-dir"])
    lines = answer.stdout.splitlines()
    git_folder = Path(lines[1]).resolve() if answer.returncode == 0 and len(lines) == 2 else None
    is_bare = git_folder == folder and lines[0] == BARE_REPOSITORY_ANSWER
    is_working = git_folder is not None and (git_folder == folder or (folder / GIT_DIRECTORY_NAME).exists())

    if is_bare:
        return RepositoryKind.BARE
    elif is_working:
        return RepositoryKind.WORKING
    else:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{folder}, which {DEFAULT_REMOTE} names, is not a Git repository folder (a disk not connected, a folder removed, or a bundle file), {NO_SOURCE_FOUND}: connect it, or point {DEFAULT_REMOTE} at the repository.",
        )


def is_upstream_copy(run: Runner, repository_root: Path) -> bool:
    """A copy an install from upstream makes: a clone in a temporary folder named for it, with one commit checked out
    on its own (clone_commit); an older installer makes it the same way, so it needs no option of its own. Git failing
    to answer there stops the run, since reading it as no copy would clone the copy again."""
    if repository_root.resolve().parent.name.startswith(UPSTREAM_COPY_PREFIX):
        branch_lookup = run(["git", "-C", str(repository_root), "symbolic-ref", "--quiet", "HEAD"])

        check_branch_lookup_answered(branch_lookup, repository_root)
        return branch_lookup.returncode == DETACHED_HEAD_EXIT_CODE
    else:
        return False


def check_branch_lookup_answered(result: subprocess.CompletedProcess[str], repository_root: Path) -> None:
    if result.returncode not in (BRANCH_CHECKED_OUT_EXIT_CODE, DETACHED_HEAD_EXIT_CODE):
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"Git could not tell whether {repository_root} has a branch checked out: {describe_git_failure(result)}",
        )


def fetch_reviewed_branch(run: Runner, source: Path) -> None:
    """A checkout compares with origin as it is now; the fetch updates the source's record of origin, as any fetch
    there does."""
    fetch = run_within_limit(run, ["git", "-C", str(source), "fetch", "--quiet", DEFAULT_REMOTE], GIT_NETWORK_SECONDS)

    if fetch.returncode != 0:
        print(f"Could not fetch {DEFAULT_REMOTE}, so this compares with its default branch as fetched last.")


def check_reviewed_source(run: Runner, repository_root: Path, source: Path, is_copy: bool) -> None:
    """--apply installs only reviewed work (decision 2026-12-17): a clean original checkout at the tip of origin's
    default branch, or a copy an install from upstream made of a commit that branch holds, which is how --revision and
    the scheduled install's put-back install older merged commits."""
    check_repository_clean(run, repository_root)
    if is_copy:
        check_copy_source_found(repository_root, source)
        check_held_by_default_branch(run, repository_root, source)
    else:
        check_original_checkout(repository_root)
        check_at_default_branch_tip(run, repository_root, source)


def read_checked_out_commit(run: Runner, repository_root: Path) -> str:
    commit = read_head_commit(run, repository_root)

    if commit is not None:
        return commit
    else:
        raise InstallError(EXIT_COMMAND_FAILED, f"Git could not read the commit checked out in {repository_root}.")


def check_copy_source_found(repository_root: Path, source: Path) -> None:
    if source == repository_root.resolve():
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"The repository {repository_root} was copied from cannot be found, so whether its default branch holds this commit cannot be read and nothing is installed.",
        )


def check_held_by_default_branch(run: Runner, repository_root: Path, source: Path) -> None:
    head = read_checked_out_commit(run, repository_root)
    name, tip = read_recorded_default_branch(run, str(source))

    if not is_ancestor(run, str(source), head, tip):
        raise InstallError(
            EXIT_DIRTY_REPOSITORY,
            f"This copy's commit {shorten_commit(head)} is not one {name} in {source} holds, so --apply installs nothing. Install what is merged with `{FROM_UPSTREAM_STEP}`.",
        )


def check_original_checkout(repository_root: Path) -> None:
    if not is_original_checkout(repository_root):
        raise InstallError(
            EXIT_DIRTY_REPOSITORY,
            f"--apply installs only from the repository's original checkout, and {repository_root} is a worktree or keeps its Git folder elsewhere. {TRY_ON_PURPOSE_STEP}.",
        )


def check_at_default_branch_tip(run: Runner, repository_root: Path, source: Path) -> None:
    head = read_checked_out_commit(run, repository_root)
    name, tip = read_default_branch(run, str(source))

    check_recorded_default_branch(run, str(source), name)
    if head != tip:
        raise InstallError(
            EXIT_DIRTY_REPOSITORY,
            f"This checkout is at {shorten_commit(head)}, not at the tip {shorten_commit(tip)} of {name}, so --apply installs nothing. {TRY_ON_PURPOSE_STEP}; it records no installed commit, so a scheduled install stops until `{FROM_UPSTREAM_STEP}` runs again.",
        )


def read_merged_commit(run: Runner, repository: str, revision: str, name: str, tip: str) -> str:
    """The commit `revision` names, accepted only when the default branch already holds it (user decision, 2026-11-13)."""
    resolved = run(["git", "-C", repository, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"])
    commit = resolved.stdout.strip()
    is_merged = resolved.returncode == 0 and is_ancestor(run, repository, commit, tip)

    if is_merged:
        return commit
    else:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{revision} is not a commit {name} holds, so it is not installed: pick one from `git log --oneline {name}`.",
        )


def clone_commit(run: Runner, repository: str, commit: str, copy: Path) -> None:
    """Clone the checkout and check out one commit; a local clone holds every object, the fetched remote's too."""
    run_required(run, ["git", "clone", "--quiet", "--no-checkout", repository, str(copy)])
    run_required(run, ["git", "-C", str(copy), "checkout", "--quiet", "--detach", commit])


def make_copy_arguments(options: Options, checkout: Path | None) -> list[str]:
    """The options for the copy's own install.py; --checkout keeps the record on the working checkout, and without one
    the copy leaves every checkout alone."""
    arguments = [LEAVE_CHECKOUT_FLAG] if checkout is None else [CHECKOUT_FLAG, str(checkout)]

    if options.apply:
        arguments.append(APPLY_FLAG)
    if options.prune:
        arguments.append(PRUNE_FLAG)
    if options.first_merge:
        arguments.extend([FIRST_MERGE_FLAG, options.first_merge])
    return arguments


def copy_into_place(source: Path, destination: Path) -> None:
    """Copy into a new file of its own beside the destination, then rename it into place, so a hook reads a whole file.

    The temporary file is created exclusively, so a link left under a guessable name cannot redirect the copy.
    """
    descriptor, partial_name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=PARTIAL_COPY_SUFFIX,
    )
    partial = Path(partial_name)

    try:
        with os.fdopen(descriptor, "wb") as target, source.open("rb") as origin:
            shutil.copyfileobj(origin, target)
        shutil.copystat(source, partial)
        os.replace(partial, destination)
    finally:
        if os.path.lexists(partial):
            partial.unlink()


def list_entry_names(directory: Path) -> Set[str]:
    return {entry.name for entry in list_entries(directory)}


def count_lines(path: Path) -> Counter[str]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    return Counter(line for line in lines if line.strip())


def find_mods(repository_root: Path) -> List[Mod]:
    mods = []

    for directory in sorted(list_entries(repository_root / MODS_DIRECTORY)):
        marketplace = load_json(directory / MOD_MARKETPLACE_FILE)
        mods.append(Mod(name=directory.name, marketplace=marketplace["name"]))
    return mods


def list_entries(directory: Path) -> List[Path]:
    if directory.is_dir():
        return [entry for entry in directory.iterdir() if entry.name not in IGNORED_NAMES]
    else:
        return []


def iterate_files(directory: Path) -> Iterator[Path]:
    for path in sorted(directory.rglob("*")):
        if path.is_file() and not set(path.relative_to(directory).parts) & set(IGNORED_NAMES):
            yield path


def read_execute_bits(path: Path) -> int:
    return path.stat().st_mode & EXECUTE_BITS


def make_executable(path: Path) -> None:
    """Add an execute bit only where a read bit is, so a file kept from the group and others stays kept from them."""
    mode = path.stat().st_mode

    path.chmod(mode | (mode & READ_BITS) >> READ_TO_EXECUTE_SHIFT)


def read_hooks_paths(run: Runner, checkout: Path) -> list[HooksPath] | None:
    """Every core.hooksPath Git reads in the checkout with the scope and file that set it, or None when Git cannot read
    its settings: `--get` shows only the value that wins, so one in another scope would take over unseen once the local
    one is gone (review, 2026-12-08). Read with -z, since Git quotes a file name that is not plain ASCII otherwise.
    Output that is not whole entries counts as unread, not as no setting (Carbon review of #227, 2026-12-27)."""
    lookup = ["git", "-C", str(checkout), "config", "-z", "--show-scope", "--show-origin", "--get-all", HOOKS_PATH_KEY]
    result = run(lookup)
    fields = result.stdout.split(GIT_NULL_SEPARATOR)[:-1]
    is_whole = bool(fields) and result.stdout.endswith(GIT_NULL_SEPARATOR) and len(fields) % HOOKS_PATH_FIELD_COUNT == 0

    if result.returncode == 0 and is_whole:
        return [
            HooksPath(*fields[index : index + HOOKS_PATH_FIELD_COUNT])
            for index in range(0, len(fields), HOOKS_PATH_FIELD_COUNT)
        ]
    elif result.returncode == GIT_CONFIG_UNSET_EXIT:
        return []
    else:
        return None


def is_old_hooks_path(checkout: Path, common: Path, hooks_path: HooksPath) -> bool:
    """The value an earlier install wrote in the shared Git settings file, as written or as Claude Code rewrote it into
    an absolute path; the same value in a file those settings include is not one `config --local` can remove."""
    source = Path(hooks_path.origin.removeprefix(GIT_ORIGIN_FILE_PREFIX))
    is_shared_file = hooks_path.origin.startswith(GIT_ORIGIN_FILE_PREFIX) and is_same_path(
        checkout / source, common / GIT_CONFIG_FILE
    )

    return (
        hooks_path.scope == LOCAL_GIT_SCOPE
        and bool(hooks_path.value)
        and is_shared_file
        and is_same_path(checkout / hooks_path.value, checkout / COMMIT_HOOKS_DIRECTORY)
    )


def is_same_path(left: Path, right: Path) -> bool:
    """Through links, a trailing slash, and the letter case macOS ignores; a path that cannot be followed is not the
    same, so the install stops rather than guesses."""
    try:
        return os.path.samefile(left, right) if left.exists() and right.exists() else left.resolve() == right.resolve()
    except (OSError, RuntimeError):
        return False


def read_commit_hook_text(path: Path) -> str | None:
    """None where no hook is; a link, a folder, or another file kind reads as text without the mark, so it is never
    replaced or followed, and a hook that is not UTF-8 text reads with replacement characters for the same reason."""
    try:
        if not os.path.lexists(path):
            return None
        elif path.is_symlink() or not path.is_file():
            return ""
        else:
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def list_worktree_paths(listing: str) -> list[Path]:
    """The worktrees `git worktree list --porcelain` names, leaving out those Git marks prunable, whose folder is gone."""
    entries = [entry.splitlines() for entry in listing.split("\n\n")]

    return [
        Path(lines[0].partition(WORKTREE_FIELD_SEPARATOR)[2])
        for lines in entries
        if lines
        and lines[0].startswith(f"{WORKTREE_FIELD}{WORKTREE_FIELD_SEPARATOR}")
        and not any(line.partition(WORKTREE_FIELD_SEPARATOR)[0] == PRUNABLE_WORKTREE_FIELD for line in lines)
    ]


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def is_present(path: Path) -> bool:
    """False also when the system refuses this run the place, as macOS does a scheduled run for Desktop and Documents,
    so an unreadable place is no sign; stat raises every refusal on every Python, where newer pathlib checks answer
    False for some."""
    try:
        path.stat()
        return True
    except OSError:
        return False


def describe_vault_folder(value: object, setting: str) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return [f"{setting} is empty or not text; set it to the vault folder's full path."]
    elif not Path(value).is_absolute():
        return [f"{setting} is {value!r}, not a full path; write it from / without ~, since nothing expands it."]
    else:
        return describe_vault_folder_presence(Path(value), setting)


def describe_vault_folder_presence(folder: Path, setting: str) -> list[str]:
    """A folder the system refuses this run, as macOS may a scheduled run, is left unjudged rather than called missing,
    and no error here stops the install, whose notes only inform."""
    missing = [f"{setting} names {folder}, which is not a folder here; correct it."]

    try:
        return [] if stat.S_ISDIR(folder.stat().st_mode) else missing
    except (FileNotFoundError, NotADirectoryError):
        return missing
    except OSError as error:
        return [f"Could not check {folder}, which {setting} names, in this run: {error.strerror or error}."]


def read_text_if_exists(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def load_coverage() -> dict[str, Any]:
    return load_json(REPOSITORY_ROOT / COVERAGE_FILE)


def format_json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def choose_global_git_ignore(result: "subprocess.CompletedProcess[str]", default: Path) -> Path:
    """The file a `git config --get core.excludesFile` answer names: the default when it is unset, and an error for
    a value the install cannot add to, since Git would not read what it wrote. Only the newline Git ends its answer
    with comes off, since a file name may end in a space."""
    value = result.stdout.removesuffix(UNIX_NEWLINE)

    if result.returncode == GIT_CONFIG_UNSET_EXIT:
        return default
    elif result.returncode != 0:
        raise InstallError(EXIT_COMMAND_FAILED, f"Could not read {EXCLUDES_FILE_KEY}: {result.stderr.strip()}")
    elif not value:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{EXCLUDES_FILE_KEY} is set to nothing, so Git reads no global ignore file; remove the setting or name a file.",
        )
    else:
        return require_full_path(EXCLUDES_FILE_KEY, value, EXIT_COMMAND_FAILED)


def read_ignore_text(path: Path) -> str:
    """The file's text exactly, line endings included, or nothing when it does not exist yet."""
    if path.is_file():
        return decode_ignore_text(path)
    elif path.exists():
        raise InstallError(EXIT_COMMAND_FAILED, f"{path} is not a file, so Git cannot read ignore lines from it.")
    elif path.is_symlink():
        raise InstallError(EXIT_COMMAND_FAILED, f"{path} links to a file that does not exist; fix the link first.")
    else:
        return ""


def decode_ignore_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstallError(EXIT_COMMAND_FAILED, f"{path} is not UTF-8 text, so the install leaves it alone.") from error


def list_missing_ignore_lines(text: str) -> List[str]:
    """Lines the file lacks, compared as Git reads them: a leading space counts, trailing spaces do not."""
    present = {line.rstrip() for line in text.removeprefix(UTF8_BYTE_ORDER_MARK).splitlines()}

    return [line for line in GLOBAL_GIT_IGNORE if line not in present]


def list_user_managed_ignore_lines(text: str, missing: Sequence[str]) -> List[str]:
    """Missing lines for a folder the user's own lines already name, such as `!claude-plans/keep.md`: adding ours
    would ignore the whole folder and so cancel such an exception, since Git does not look inside an ignored folder."""
    rules = [line for line in text.removeprefix(UTF8_BYTE_ORDER_MARK).splitlines() if is_ignore_rule(line)]

    return [line for line in missing if any(find_ignored_folder_name(line) in rule for rule in rules)]


def is_ignore_rule(line: str) -> bool:
    return bool(line.strip()) and not line.startswith(IGNORE_COMMENT_MARK)


def find_ignored_folder_name(line: str) -> str:
    return PurePosixPath(line.rstrip("/")).name


def add_ignore_lines(text: str, missing: Sequence[str]) -> str:
    """Put the missing lines in the install's block at the top, so the user's own lines after it still decide,
    keeping every existing line, the file's line endings, and a byte order mark first, where Git looks for it."""
    mark = UTF8_BYTE_ORDER_MARK if text.startswith(UTF8_BYTE_ORDER_MARK) else ""
    body = text.removeprefix(mark)
    newline = WINDOWS_NEWLINE if WINDOWS_NEWLINE in body else UNIX_NEWLINE
    lines = body.splitlines(keepends=True)
    stripped = [line.strip() for line in lines]
    added = [line + newline for line in missing]

    if lines and not lines[-1].endswith(UNIX_NEWLINE):
        lines[-1] += newline
    if GLOBAL_GIT_IGNORE_HEADER in stripped:
        position = stripped.index(GLOBAL_GIT_IGNORE_HEADER) + 1

        return "".join([mark, *lines[:position], *added, *lines[position:]])
    else:
        return "".join([mark, GLOBAL_GIT_IGNORE_HEADER + newline, *added, *lines])


def make_backup_relative_path(path: PurePath) -> PurePath:
    """The file's full path under the backup folder, its drive included, so files on two drives keep two backups."""
    drive = re.sub(r"[\\/:]+", "-", path.drive).strip("-")
    relative = path.relative_to(path.anchor)

    return type(relative)(drive, relative) if drive else relative


def describe_unignored_path(sample: str, line: str, path: Path, is_left_out: bool) -> str:
    if is_left_out:
        return f"{sample}: Git does not ignore it, and the install left {line} out of {path} because lines of yours there name that folder"
    else:
        return f"{sample}: Git does not ignore it although {path} holds {line}"


def clear_local_git_environment(run: Runner, which: Callable[[str], str | None]) -> None:
    """Drop the variables that tie Git to one repository, such as GIT_DIR from a Git hook that starts the install,
    so each Git command acts on the folder it names: the list `git rev-parse --local-env-vars` gives, which Git's own
    scripts clear before working in another repository."""
    if which("git"):
        for name in run_required(run, ["git", "rev-parse", "--local-env-vars"]).split():
            os.environ.pop(name, None)


def write_text(path: Path, text: str) -> None:
    """Write into a new file beside the destination, then rename it into place, so a hook or app reading it meanwhile
    gets the old file or the new one whole."""
    replace_text(path, text, lambda: True)


def write_executable_text(path: Path, text: str) -> None:
    """write_text with the execute bits set before the rename, since Git skips a hook it cannot run and commits anyway."""
    replace_text(path, text, lambda: True, executable=True)


def write_text_if_unchanged(path: Path, text: str, original: str | None) -> bool:
    """write_text while the file still holds `original`, compared once the new file is ready, so only a change in the
    instant before the rename is lost; Codex and the other apps that write hooks.json take no lock to stop that."""
    return replace_text(path, text, lambda: read_text_if_exists(path) == original)


def replace_text(path: Path, text: str, is_current: Callable[[], bool], executable: bool = False) -> bool:
    """Rename a new file holding `text` over `path` when `is_current` agrees just before, keeping the old file's
    permissions and writing through a link to the file it names. The temporary file is created exclusively, as in
    copy_into_place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    destination = path.resolve()
    descriptor, partial_name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=PARTIAL_COPY_SUFFIX,
    )
    partial = Path(partial_name)

    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        copy_file_mode(destination, partial)
        if executable:
            make_executable(partial)
        current = is_current()

        if current:
            os.replace(partial, destination)
        return current
    finally:
        if os.path.lexists(partial):
            partial.unlink()


def copy_file_mode(source: Path, destination: Path) -> None:
    """Give `destination` the permissions of `source`, or those of a new file where `source` does not exist yet, since
    a temporary file starts readable by its owner alone."""
    if source.exists():
        shutil.copymode(source, destination)
    else:
        mask = os.umask(0)

        os.umask(mask)
        os.chmod(destination, NEW_FILE_MODE & ~mask)


def is_preserved(relative_path: Path, preserved: Sequence[str]) -> bool:
    text = relative_path.as_posix()

    return any(text == prefix or text.startswith(prefix + "/") for prefix in preserved)


def check_registered_entries(repository_root: Path) -> None:
    check_scripts_registered(repository_root)
    check_entries_are_directories(repository_root / SKILLS_DIRECTORY)
    check_entries_are_directories(repository_root / CODEX_SOURCE_DIRECTORY.name / SKILLS_DIRECTORY)
    check_entries_are_directories(repository_root / MODS_DIRECTORY)
    check_mods_have_marketplace(repository_root)


def check_scripts_registered(repository_root: Path) -> None:
    present = {entry.name for entry in list_entries(repository_root / SCRIPTS_DIRECTORY)}
    unregistered = sorted(present - set(RUNTIME_SCRIPTS) - set(MAINTENANCE_SCRIPTS))

    if unregistered:
        raise InstallError(
            EXIT_UNREGISTERED,
            f"Add these scripts to RUNTIME_SCRIPTS or MAINTENANCE_SCRIPTS: {', '.join(unregistered)}",
        )


def check_entries_are_directories(directory: Path) -> None:
    files = sorted(entry.name for entry in list_entries(directory) if not entry.is_dir())

    if files:
        raise InstallError(EXIT_UNREGISTERED, f"{directory} should hold only folders, but has: {', '.join(files)}")


def check_mods_have_marketplace(repository_root: Path) -> None:
    missing = sorted(
        directory.name
        for directory in list_entries(repository_root / MODS_DIRECTORY)
        if not (directory / MOD_MARKETPLACE_FILE).is_file()
    )

    if missing:
        raise InstallError(
            EXIT_UNREGISTERED,
            f"These mods need {MOD_MARKETPLACE_FILE.as_posix()}: {', '.join(missing)}",
        )


def check_repository_clean(run: Runner, repository_root: Path) -> None:
    status = run(["git", "-C", str(repository_root), "status", "--porcelain"])

    if status.returncode != 0 or status.stdout.strip():
        raise InstallError(
            EXIT_DIRTY_REPOSITORY,
            "The repository has uncommitted changes, or Git could not read its state. Commit them first, or pass --allow-dirty to install them anyway.",
        )


def check_repository_up_to_date(run: Runner, repository_root: Path) -> None:
    behind = run(["git", "-C", str(repository_root), "rev-list", "--count", f"HEAD..{UPSTREAM_REVISION}"])

    if behind.returncode == 0 and int(behind.stdout.strip() or "0") > 0:
        raise InstallError(
            EXIT_DIRTY_REPOSITORY,
            "The repository is behind its upstream. Install what is merged with --from-upstream, which also fast-forwards the recorded original checkout, bring this branch up to date first, or pass --allow-dirty to install these older files anyway.",
        )


def check_hook_commands(platform_paths: Platform, which: Callable[[str], object]) -> None:
    missing = [command for command in platform_paths.hook_commands if not which(command)]

    if missing:
        raise InstallError(
            EXIT_HOOK_RUNTIME_MISSING,
            f"The settings.json hooks need {', '.join(missing)}, which this computer does not have. Without them no hook can start: the hooks whose entries block on failure refuse every call they cover, and the rest let it through unchecked. Install them, then run this script again.",
        )


def find_installed_record(home: Path) -> Path:
    return home / STATE_DIRECTORY / INSTALLED_RECORD_FILE


def read_installed_record(path: Path) -> InstalledRecord | RecordProblem:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return RecordProblem.MISSING
    except (OSError, UnicodeDecodeError):
        return RecordProblem.UNREADABLE
    else:
        return parse_installed_record(text)


def parse_installed_record(text: str) -> InstalledRecord | RecordProblem:
    try:
        document = json.loads(text)
    except ValueError:
        return RecordProblem.UNREADABLE
    else:
        return make_installed_record(document)


def make_installed_record(document: object) -> InstalledRecord | RecordProblem:
    """The format must be the integer this installer writes: a newer format may mean something else by the same keys."""
    fields = (RECORD_COMMIT_KEY, RECORD_INSTALLED_AT_KEY, RECORD_CLAUDE_HOME_KEY, RECORD_CODEX_HOME_KEY)
    values = [document.get(field) for field in fields] if isinstance(document, dict) else []
    record_format = document.get(RECORD_FORMAT_KEY) if isinstance(document, dict) else None
    is_integer = type(record_format) is int

    if is_integer and record_format != INSTALLED_RECORD_FORMAT:
        return RecordProblem.UNKNOWN_FORMAT
    elif is_integer and values and all(isinstance(value, str) for value in values) and is_commit_name(values[0]):
        return InstalledRecord(*(str(value) for value in values))
    else:
        return RecordProblem.UNREADABLE


def is_commit_name(value: object) -> bool:
    return isinstance(value, str) and COMMIT_NAME.fullmatch(value) is not None


def write_installed_record(path: Path, commit: str, platform_paths: Platform) -> None:
    record = {
        RECORD_FORMAT_KEY: INSTALLED_RECORD_FORMAT,
        RECORD_COMMIT_KEY: commit,
        RECORD_INSTALLED_AT_KEY: datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        RECORD_CLAUDE_HOME_KEY: str(platform_paths.claude_home),
        RECORD_CODEX_HOME_KEY: str(platform_paths.codex_home),
    }

    write_text(path, json.dumps(record) + "\n")


def remove_installed_record(path: Path) -> None:
    """An install that stops partway leaves files of two commits, so no commit is named until one finishes."""
    with suppress(FileNotFoundError):
        path.unlink()


def describe_record_problem(record: InstalledRecord | RecordProblem, path: Path, platform_paths: Platform) -> str:
    if isinstance(record, InstalledRecord):
        return f"{path} names the Claude folder {record.claude_home} and the Codex folder {record.codex_home}, not {platform_paths.claude_home} and {platform_paths.codex_home} that this run installs into"
    elif record is RecordProblem.MISSING:
        return f"{path} is missing, so the commit installed here is unknown; install once by hand with `{FROM_UPSTREAM_STEP}`, which records it"
    elif record is RecordProblem.UNKNOWN_FORMAT:
        return f"{path} has a format this installer does not know; install once by hand with this version"
    else:
        return f"{path} could not be read; install once by hand with `{FROM_UPSTREAM_STEP}`, which writes it again"


class Deadline:
    """One time limit shared by several Git commands: each gets the time left, and a command past it counts as failed,
    so the callers' usual handling of a failed command applies."""

    def __init__(self, run: Runner, seconds: float):
        self._run = run
        self._end = time.monotonic() + seconds

    def run(self, arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        left = self.seconds_left()

        if left > 0:
            return run_within_limit(self._run, arguments, min(left, timeout) if timeout else left)
        else:
            return subprocess.CompletedProcess(list(arguments), TIMED_OUT_EXIT, "", "no time was left for it")

    def seconds_left(self) -> float:
        return max(0.0, self._end - time.monotonic())


def catch_up_checkout(run: Runner, checkout: Path, platform_paths: Platform) -> CheckoutMove:
    """Bring the original checkout up to the commit installed into these Claude and Codex folders, for --check
    --catch-up-checkout; a record of an install into other folders names another setup's commit."""
    deadline = Deadline(run, CATCH_UP_SECONDS)
    path = find_installed_record(platform_paths.home)
    record = read_installed_record(path)

    if isinstance(record, InstalledRecord) and record.is_for(platform_paths):
        return catch_up_to(run, deadline, checkout, record.commit)
    else:
        return CheckoutMove(
            CheckoutState.NO_RECORD,
            f"No installed commit is recorded for these folders, so {checkout} was left as it is: {describe_record_problem(record, path, platform_paths)}.",
        )


def catch_up_to(run: Runner, deadline: Deadline, checkout: Path, installed: str) -> CheckoutMove:
    head = read_head_commit(deadline.run, checkout)
    short = shorten_commit(installed)

    if head is None:
        return CheckoutMove(CheckoutState.LEFT, f"Left {checkout} as it is: Git could not read the commit it holds.")
    elif head == installed:
        return CheckoutMove(CheckoutState.CURRENT, f"{checkout} is at {short}, the installed commit.")
    elif not has_commit_after_fetching(deadline.run, str(checkout), installed):
        return CheckoutMove(
            CheckoutState.LEFT,
            f"Left {checkout} at {shorten_commit(head)}: it does not have {short}, the installed commit, and fetching it failed or ran out of time.",
        )
    elif is_ancestor(deadline.run, str(checkout), head, installed):
        return move_checkout(run, deadline, checkout, installed, CATCH_UP_LOCK_SECONDS)
    elif is_ancestor(deadline.run, str(checkout), installed, head):
        return CheckoutMove(
            CheckoutState.AHEAD,
            f"{checkout} is ahead of {short}, the installed commit, as after a merge here; the scheduled install installs it soon, so until then the lines below compare files not installed yet.",
        )
    else:
        return CheckoutMove(
            CheckoutState.APART,
            f"Left {checkout} at {shorten_commit(head)}: neither it nor {short}, the installed commit, holds the other.",
        )


def has_commit_after_fetching(run: Runner, repository: str, commit: str) -> bool:
    """The installed commit may come from a clone that fetched it after this checkout last did."""
    if has_commit(run, repository, commit):
        return True
    else:
        fetch = run(["git", "-C", repository, "fetch", "--quiet", DEFAULT_REMOTE])

        return fetch.returncode == 0 and has_commit(run, repository, commit)


def has_commit(run: Runner, repository: str, commit: str) -> bool:
    return run(["git", "-C", repository, "cat-file", "-e", f"{commit}^{{commit}}"]).returncode == 0


def move_checkout(
    run: Runner,
    deadline: Deadline,
    checkout: Path,
    installed: str,
    lock_seconds: float,
) -> CheckoutMove:
    """Fast-forward the original checkout to the installed commit inside the merge tools' lock, checking again there
    what an earlier look may have missed; the fast-forward itself runs without a time limit once started."""
    try:
        with hold_integration_lock(deadline.run, checkout, min(lock_seconds, deadline.seconds_left())):
            return move_locked_checkout(run, deadline, checkout, installed)
    except IntegrationLockBusy as error:
        return CheckoutMove(CheckoutState.LEFT, f"Left {checkout} as it is: {error}.")


def move_locked_checkout(run: Runner, deadline: Deadline, checkout: Path, installed: str) -> CheckoutMove:
    head = read_head_commit(deadline.run, checkout)

    if head is None:
        return CheckoutMove(CheckoutState.LEFT, f"Left {checkout} as it is: Git could not read the commit it holds.")
    elif head == installed:
        return CheckoutMove(
            CheckoutState.CURRENT, f"{checkout} is at {shorten_commit(installed)}, the installed commit."
        )
    else:
        return move_checkout_from(run, deadline, checkout, head, installed)


def move_checkout_from(run: Runner, deadline: Deadline, checkout: Path, head: str, installed: str) -> CheckoutMove:
    problem = find_fast_forward_problem(deadline.run, checkout, head, installed)

    if problem:
        return CheckoutMove(CheckoutState.LEFT, f"Left {checkout} at {shorten_commit(head)}: {problem}.")
    elif deadline.seconds_left() < CATCH_UP_MOVE_MARGIN_SECONDS:
        return CheckoutMove(
            CheckoutState.LEFT,
            f"Left {checkout} at {shorten_commit(head)}: too little time was left to fast-forward it safely.",
        )
    else:
        return run_fast_forward(run, checkout, installed)


def run_fast_forward(run: Runner, checkout: Path, installed: str) -> CheckoutMove:
    change = f"fast-forward {checkout} to {shorten_commit(installed)}, the commit installed"
    result = run(["git", "-C", str(checkout), "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", installed])

    if result.returncode == 0:
        return confirm_fast_forward(run, checkout, installed, change)
    else:
        return CheckoutMove(
            CheckoutState.LEFT,
            f"Could not {change} ({describe_git_failure(result)}); the files are installed.",
        )


def confirm_fast_forward(run: Runner, checkout: Path, installed: str, change: str) -> CheckoutMove:
    """Another install or a merge may have moved the checkout meanwhile, which makes the fast-forward a no-op that
    still succeeds, so read where it ended up."""
    moved_to = read_head_commit(run, checkout)
    place = shorten_commit(moved_to) if moved_to else "a commit Git could not read"

    if moved_to == installed:
        return CheckoutMove(CheckoutState.CAUGHT_UP, change)
    else:
        return CheckoutMove(
            CheckoutState.LEFT,
            f"{checkout} is at {place}, not {shorten_commit(installed)}; another run may have moved it meanwhile.",
        )


def has_uncommitted_files(run: Runner, repository: str) -> bool:
    """Untracked files count too, since an install copies whole folders; a status Git cannot give counts as changes."""
    status = run(["git", "-C", repository, "status", "--porcelain"])

    return status.returncode != 0 or bool(status.stdout.strip())


class Installer:
    def __init__(
        self,
        platform_paths: Platform,
        options: Options,
        run: Runner,
        which: Callable[[str], object],
        read_run: Runner | None = None,
    ):
        """`read_run` runs the commands that only read another tool's state (run_read_command in the install), `run`
        when it is not given."""
        timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

        self._platform = platform_paths
        self._options = options
        self._run = run
        self._read_run = run if read_run is None else read_run
        self._version_reads: dict[tuple[str, ...], subprocess.CompletedProcess[str]] = {}
        self._which = which
        self._backup_name = f"{BACKUP_PREFIX}{timestamp}"
        self._changes: List[str] = []
        self._notes: List[str] = []
        self._conflicts: List[str] = []
        self._local_only: List[str] = []
        self._codex_attention: list[str] = []
        self._skipped: list[str] = []
        self._unignored: List[str] = []
        self._commit_check_problems: list[str] = []
        self._mods = find_mods(REPOSITORY_ROOT)
        self._recorded_checkout = None if options.leave_checkout else read_checkout_record(platform_paths.claude_home)
        self._checkout = None if options.leave_checkout else self._resolve_checkout()

    def install(self) -> None:
        source_commit = read_head_commit(self._run, REPOSITORY_ROOT) if self._options.apply else None

        self._report_prerequisites()
        self._notes.extend(self.list_check_notes())
        self._forget_installed_commit()
        self._install_commit_check()
        self._install_global_git_ignore()
        self._install_loose_object_upkeep()
        self._record_checkout()
        self._install_instruction_files()
        self._install_claude_files()
        self._install_codex_files()
        self._install_gemini_files()
        self._install_claude_plugins()
        self._install_codex_plugins()
        self._link_ego_skill()
        self._find_local_only()
        self._record_installed_commit(source_commit)
        self._fast_forward_checkout()

    def check(self) -> Dict[str, List[str]]:
        """Collect differences without writing and without the plugin commands, which take seconds."""
        self._install_commit_check()
        self._install_global_git_ignore()
        self._install_loose_object_upkeep()
        self._record_checkout()
        self._install_instruction_files()
        self._install_claude_files()
        self._install_codex_files()
        self._install_gemini_files()
        self._link_ego_skill()
        self._find_local_only()
        return {
            NOT_INSTALLED_SECTION: [
                *self._changes,
                *[conflict.splitlines()[0] for conflict in self._conflicts],
                *self._unignored,
                *self._commit_check_problems,
            ],
            CODEX_HOOKS_SECTION: self._codex_attention,
            LOCAL_ONLY_SECTION: self._local_only,
            MISSING_COMMANDS_SECTION: self._list_missing_commands(),
            CLAUDE_SHELL_SECTION: self._list_claude_shell_problems(),
            TRASH_GIT_SECTION: self._list_trash_git_entries(),
        }

    def remove_codex_hooks(self) -> None:
        """Take only our lines out of Codex's hooks.json, leaving every other part of the setup as it is."""
        self._install_codex_hooks()

    def print_summary(self) -> None:
        self.print_changes()
        sections = (
            (LOCAL_ONLY_SECTION, self._local_only),
            (UNIGNORED_SECTION, self._unignored),
            (COMMIT_CHECK_SECTION, self._commit_check_problems),
            (CODEX_HOOKS_SECTION, self._codex_attention),
        )

        for heading, lines in sections:
            if lines:
                print(f"{heading}:")
                for line in lines:
                    print(f"  - {line}")
        if self._notes:
            print("Notes:")
            for line in self._notes:
                print(f"  - {line}")
        print_hook_coverage(self.list_hook_coverage())
        print("Do by hand on a new computer:")
        for line in MANUAL_STEPS:
            print(f"  - {line}")

    def print_changes(self) -> None:
        heading = "Changed" if self._options.apply else "Would change (dry run; pass --apply to write)"

        print(f"{heading}:")
        for line in self._changes or ["nothing"]:
            print(f"  - {line}")
        if self._options.apply and self._changes:
            print(
                f"Backups: {self._find_backup(self._platform.claude_home)} and {self._find_backup(self._platform.codex_home)}"
            )

    def list_hook_coverage(self) -> list[tuple[str, list[str]]]:
        """Each AI tool installed here with its counts line and what it misses; the report only informs, so a table
        it cannot read becomes a line saying so rather than stopping the install or its check."""
        try:
            coverage = load_coverage()
            tools = sorted({entry["tool"] for entry in coverage["environments"].values()})
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            return [(f"{COVERAGE_UNREADABLE} ({error!r})", [])]
        return [self._describe_tool_coverage(coverage, tool) for tool in tools if self._which(tool)]

    def _describe_tool_coverage(self, coverage: Mapping[str, Any], tool: str) -> tuple[str, list[str]]:
        """One tool's line and what it misses; an error in one tool's part of the table leaves the others' lines."""
        system_name = self._platform.system_name

        try:
            environment = find_coverage_environment(coverage, tool, system_name)
            entries = [entry for entry in coverage["environments"].values() if entry["tool"] == tool]
            name = entries[0]["name"]
            version = read_tool_version(self._read_tool_version, tool)

            if environment is None:
                place, tested_as = UNLISTED_SYSTEM_PLACE.format(system=system_name), UNTESTED_LABEL
                rows = make_untested_rows(coverage, tool, place, UNLISTED_SYSTEM_REASON.format(system=system_name))
            else:
                rows = list_coverage_rows(coverage, environment)
                place, tested_as = environment, coverage["environments"][environment]["tested_as"]
            summary = f"{name} (installed {version}; {place}): {format_coverage_counts(rows)}; tested as: {tested_as}"

            return summary, describe_missing_rows(coverage, tool, rows)
        except (KeyError, TypeError, IndexError, AttributeError) as error:
            return f"{tool}: {COVERAGE_UNREADABLE} ({error!r})", []

    def check_conflicts(self) -> None:
        if self._conflicts:
            details = "\n".join(self._conflicts)

            raise InstallError(EXIT_MERGE_CONFLICT, f"Not written because of merge conflicts:\n{details}")

    def _report_prerequisites(self) -> None:
        for command in REQUIRED_COMMANDS:
            if not self._which(command):
                self._notes.append(f"Command `{command}` is missing; install it, then run this script again.")
        for application in self._platform.application_paths:
            if not application.exists():
                self._notes.append(f"App {application.name} is missing.")
        if self._which("gh"):
            self._notes.extend(self._list_github_sign_in_notes())

    def _list_github_sign_in_notes(self) -> list[str]:
        result = self._read_tool(["gh", "auth", "status"])

        if result.returncode == 0:
            return []
        elif result.returncode == TIMED_OUT_EXIT:
            return [
                f"Whether GitHub CLI is signed in is unknown: `gh auth status` did not answer within {TOOL_READ_SECONDS:.0f} seconds."
            ]
        else:
            return ["GitHub CLI is not signed in (`gh auth login`)."]

    def list_check_notes(self) -> list[str]:
        """Notes for people that the install and --check show alike, leaving the exit code and --check=json alone."""
        return [*self.list_instruction_file_notes(), *self._list_vault_folder_notes()]

    def list_instruction_file_notes(self) -> list[str]:
        """Why Claude Code here would not read AGENTS.md beside CLAUDE.md, which settings.json asks of it; this sees
        only the version and settings.json, so a new session's loaded files remain the proof."""
        version = read_claude_version(self._read_tool_version) if self._which(CLAUDE_COMMAND) else None
        settings_path = self._platform.claude_home / SETTINGS_FILE
        settings = load_json(settings_path) if settings_path.exists() else {}
        plugins = read_mapping(settings.get(ENABLED_PLUGINS_KEY))
        enabled = plugins.get(INSTRUCTIONS_PLUGIN, plugins.get(LEGACY_INSTRUCTIONS_PLUGIN))
        update = "update Claude Code, then check in a new session that AGENTS.md loads."
        notes = []

        if version is None:
            notes.append(
                "Claude Code's version could not be read; until `claude --version` works, whether it reads AGENTS.md is unknown."
            )
        elif version < AGENTS_MD_SUPPORT_VERSION:
            notes.append(f"Claude Code here cannot read AGENTS.md itself; {update}")
        elif version < INSTRUCTIONS_PLUGIN_NAME_VERSION:
            notes.append(f"Claude Code here ignores the AGENTS.md setting under its current name; {update}")
        if enabled is False:
            notes.append("Claude Code's AGENTS.md support is turned off in settings.json; turn it on, then check.")
        return notes

    def _list_vault_folder_notes(self) -> list[str]:
        """A vault folder setting that the knowledge-vault skill, in sessions and in the weekly check's runs,
        cannot use, on any computer, or a computer that holds the vault or runs its weekly check without one; the signs
        are read only when the setting is missing, so a computer whose vault is elsewhere never touches the default
        place."""
        settings_path = self._platform.claude_home / SETTINGS_FILE
        settings = load_json(settings_path) if settings_path.exists() else {}
        environment = read_mapping(settings.get(ENVIRONMENT_KEY))
        setting = f"{ENVIRONMENT_KEY}.{VAULT_FOLDER_VARIABLE} in {settings_path}"

        if VAULT_FOLDER_VARIABLE in environment:
            return describe_vault_folder(environment[VAULT_FOLDER_VARIABLE], setting)
        elif any(is_present(self._platform.home / marker) for marker in VAULT_COMPUTER_MARKERS):
            return [
                f"This computer holds the knowledge vault or runs its weekly check, but {setting} is not set; set it to the vault folder's full path."
            ]
        else:
            return []

    def _install_commit_check(self) -> None:
        if self._checkout is not None:
            self._link_commit_hook(self._checkout)
            self._find_unlinked_repository_hooks()

    def _link_commit_hook(self, checkout: Path) -> None:
        """Write the link before removing the old core.hooksPath, so a commit meanwhile runs one hook or the other. Any
        other core.hooksPath, a hook this install did not write, or settings Git cannot read stop this step before it
        writes anything: Git would skip the link, and removing the old value then would leave no check at all."""
        hooks_paths = read_hooks_paths(self._run, checkout)
        common = self._read_git_path(checkout, "--git-common-dir")

        if hooks_paths is None or not common:
            self._conflicts.append(
                f"Git could not read the settings of {checkout}, so its commit check was not linked."
            )
        else:
            self._link_readable_commit_hook(checkout, Path(common), hooks_paths)

    def _link_readable_commit_hook(self, checkout: Path, common: Path, hooks_paths: list[HooksPath]) -> None:
        hook = common / GIT_HOOKS_DIRECTORY / COMMIT_HOOK_NAME
        current = read_commit_hook_text(hook)
        foreign = [
            f"{path.value or EMPTY_VALUE} ({path.scope}, {path.origin})"
            for path in hooks_paths
            if not is_old_hooks_path(checkout, common, path)
        ]

        if foreign:
            self._conflicts.append(
                f"Git's {HOOKS_PATH_KEY} is set to {', '.join(foreign)}, so Git would skip {hook}, the link to the commit check; remove that setting, then run the install again.",
            )
        elif current is not None and COMMIT_HOOK_MARK not in current:
            self._conflicts.append(
                f"{hook} holds a hook this install did not write, so the commit check was not linked; move it away, then run the install again.",
            )
        else:
            self._write_commit_hook(hook, current)
            self._clear_old_hooks_path(checkout, hook.parent, bool(hooks_paths))

    def _clear_old_hooks_path(self, checkout: Path, hooks: Path, is_old_path_set: bool) -> None:
        """A dry run that would remove the old value cannot ask the worktrees yet, since they still run the old folder."""
        if is_old_path_set:
            self._run_action(["git", "-C", str(checkout), "config", "--local", "--unset-all", HOOKS_PATH_KEY])
            self._name_uncovered_hooks(hooks)
            if self._options.apply:
                self._find_unlinked_worktrees(checkout, hooks)
        else:
            self._find_unlinked_worktrees(checkout, hooks)

    def _name_uncovered_hooks(self, hooks: Path) -> None:
        """The old core.hooksPath hid every hook in the shared folder, so removing it lets Git run any other one left
        there by an earlier tool (Carbon review of #227, 2026-12-27); named in the same run, dry or not."""
        uncovered = sorted(
            entry.name
            for entry in list_entries(hooks)
            if entry.name != COMMIT_HOOK_NAME
            and not entry.name.endswith(SAMPLE_HOOK_SUFFIX)
            and entry.is_file()
            and os.access(entry, os.X_OK)
        )

        if uncovered:
            self._commit_check_problems.append(
                f"Git will also run {', '.join(uncovered)} from {hooks} once {HOOKS_PATH_KEY} is removed, which hid them until now; remove them there if nothing needs them.",
            )

    def _write_commit_hook(self, hook: Path, current: str | None) -> None:
        if current != COMMIT_HOOK_TEXT or not os.access(hook, os.X_OK):
            self._changes.append(f"write {hook}, which runs the commit check of the worktree being committed")
            if self._options.apply:
                write_executable_text(hook, COMMIT_HOOK_TEXT)

    def _find_unlinked_worktrees(self, checkout: Path, hooks: Path) -> None:
        """Git in every worktree must run hooks from the shared folder the link is in: a core.hooksPath in one
        worktree's own settings, or a Git folder link that points elsewhere, would skip the commit check there."""
        listing = self._run(["git", "-C", str(checkout), "worktree", "list", "--porcelain"])

        if listing.returncode == 0:
            for worktree in list_worktree_paths(listing.stdout):
                self._find_unlinked_worktree(worktree, hooks)
        else:
            self._commit_check_problems.append(
                f"Git could not list the worktrees of {checkout}, so whether each runs the commit check is unknown.",
            )

    def _find_unlinked_worktree(self, worktree: Path, hooks: Path) -> None:
        actual = self._read_git_path(worktree, "--git-path", GIT_HOOKS_DIRECTORY)

        if not actual or not is_same_path(Path(actual), hooks):
            self._commit_check_problems.append(
                f"Git in {worktree} runs hooks from {actual or 'a folder it could not name'}, not {hooks}, so commits there skip the commit check; remove the {HOOKS_PATH_KEY} setting or the Git folder link that sends it there.",
            )

    def _find_unlinked_repository_hooks(self) -> None:
        """The link runs pre-commit alone, while the old core.hooksPath ran every hook in the folder, so another hook
        added there would never run. REPOSITORY_ROOT is the commit being installed, as an install clones it."""
        for entry in sorted(list_entries(REPOSITORY_ROOT / COMMIT_HOOKS_DIRECTORY)):
            if entry.name != COMMIT_HOOK_NAME:
                self._commit_check_problems.append(
                    f"{entry.name} is in the repository's {COMMIT_HOOKS_DIRECTORY} folder, but the install links only {COMMIT_HOOK_NAME}, so Git never runs it; link it in install.py or remove it.",
                )

    def _read_git_path(self, folder: Path, *options: str) -> str:
        result = self._run(["git", "-C", str(folder), "rev-parse", PATH_FORMAT_OPTION, *options])

        return result.stdout.strip() if result.returncode == 0 else ""

    def _install_global_git_ignore(self) -> None:
        """Add the lines every repository must ignore to the file Git reads for that, then ask Git whether it ignores
        them, since a later line or setting can override a line the file holds."""
        try:
            with tempfile.TemporaryDirectory(prefix=GIT_LOOKUP_PREFIX) as directory:
                path = self._find_global_git_ignore(directory)
                text = read_ignore_text(path)
                missing = list_missing_ignore_lines(text)
                left_out = list_user_managed_ignore_lines(text, missing)
                added = [line for line in missing if line not in left_out]

                if added:
                    self._write_global_git_ignore(path, add_ignore_lines(text, added), added)
                if self._options.apply or not added:
                    self._find_unignored_paths(Path(directory) / GIT_LOOKUP_REPOSITORY, path, left_out)
        except OSError as error:
            raise InstallError(
                EXIT_COMMAND_FAILED,
                f"Could not use {error.filename} ({error.strerror}), so the global Git ignore file is unchanged.",
            ) from error

    def _install_loose_object_upkeep(self) -> None:
        """Turn on Git's upkeep task that packs loose objects in the global settings, unless a setting already says
        whether it runs or the user turned Git's upkeep off (maintenance.strategy none): those stay, with a note
        when they keep the task off."""
        try:
            with tempfile.TemporaryDirectory(prefix=GIT_UPKEEP_LOOKUP_PREFIX) as directory:
                upkeep = self._read_git_setting(directory, LOOSE_OBJECTS_KEY, "--type=bool")
                strategy = self._read_git_setting(directory, MAINTENANCE_STRATEGY_KEY)

                if upkeep is None and (strategy or "").lower() == MAINTENANCE_STRATEGY_NONE:
                    self._notes.append(
                        f"{MAINTENANCE_STRATEGY_KEY} is {MAINTENANCE_STRATEGY_NONE}, so this install left {LOOSE_OBJECTS_KEY} unset; where Git's upkeep is gc alone the write record's loose objects can stop it."
                    )
                elif upkeep is None:
                    self._turn_on_loose_object_upkeep(directory)
                elif upkeep != GIT_TRUE:
                    self._notes.append(
                        f"{LOOSE_OBJECTS_KEY} is set to {upkeep}, so where Git's upkeep is gc alone the write record's loose objects can stop it; this install left the setting as it is."
                    )
        except OSError as error:
            raise InstallError(
                EXIT_COMMAND_FAILED,
                f"Could not use {error.filename} ({error.strerror}), so Git's upkeep setting is unchanged.",
            ) from error

    def _turn_on_loose_object_upkeep(self, directory: str) -> None:
        self._changes.append(
            f"set {LOOSE_OBJECTS_KEY} to {GIT_TRUE} in Git's global settings, so Git packs the loose objects the write record keeps instead of stopping its upkeep (undo: git config --global --unset {LOOSE_OBJECTS_KEY})"
        )
        if self._options.apply:
            run_required(self._run, ["git", "-C", directory, "config", "--global", LOOSE_OBJECTS_KEY, GIT_TRUE])

    def _read_git_setting(self, directory: str, key: str, *options: str) -> str | None:
        """The value Git reads for key from a folder outside any repository, so this computer's and its user's settings
        decide it, or None when none sets it."""
        result = self._run(["git", "-C", directory, "config", "--includes", *options, "--get", key])

        if result.returncode == GIT_CONFIG_UNSET_EXIT and not result.stdout.strip():
            return None
        elif result.returncode == 0:
            return result.stdout.strip()
        else:
            raise InstallError(
                EXIT_COMMAND_FAILED,
                f"Could not read {key} ({result.stderr.strip()}), so Git's upkeep setting is unchanged.",
            )

    def _find_global_git_ignore(self, directory: str) -> Path:
        """Ask Git from a folder outside any repository, so it reads the settings of this computer and its user,
        not those of the folder the install runs in."""
        lookup = ["git", "-C", directory, "config", "--includes", "--path", "--get", EXCLUDES_FILE_KEY]

        return choose_global_git_ignore(self._run(lookup), self._platform.git_ignore_default)

    def _write_global_git_ignore(self, path: Path, text: str, missing: Sequence[str]) -> None:
        change = f"add {', '.join(missing)} at the top of {path}, the file Git reads for what every repository ignores"

        self._changes.append(change)
        if self._options.apply:
            self._back_up_global_git_ignore(path)
            self._replace_global_git_ignore(path, text)

    def _back_up_global_git_ignore(self, path: Path) -> None:
        """Copy the file under its full path, so the backup says where to restore it."""
        if path.exists():
            backup = self._find_global_git_ignore_backup() / make_backup_relative_path(path)

            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)

    def _replace_global_git_ignore(self, path: Path, text: str) -> None:
        try:
            write_text(path, text)
        except OSError as error:
            raise InstallError(
                EXIT_COMMAND_FAILED,
                f"Could not write {path} ({error.strerror}); its copy from before this run, if it existed, is under {self._find_global_git_ignore_backup()}.",
            ) from error

    def _find_global_git_ignore_backup(self) -> Path:
        return self._find_backup(self._platform.claude_home) / GLOBAL_GIT_IGNORE_BACKUP

    def _find_unignored_paths(self, repository: Path, path: Path, left_out: Sequence[str]) -> None:
        """Ask Git in an empty repository made without templates, which could hold ignore lines of their own."""
        run_required(self._run, ["git", "init", "--quiet", "--template=", str(repository)])
        for line, samples in GLOBAL_GIT_IGNORE.items():
            for sample in samples:
                if not self._is_ignored_by_git(repository, sample):
                    self._unignored.append(describe_unignored_path(sample, line, path, line in left_out))

    def _is_ignored_by_git(self, repository: Path, sample: str) -> bool:
        arguments = ["git", "-C", str(repository), "check-ignore", "--quiet", sample]
        result = self._run(arguments)

        if result.returncode == 0:
            return True
        elif result.returncode == GIT_NOT_IGNORED_EXIT:
            return False
        else:
            raise InstallError(
                EXIT_COMMAND_FAILED,
                f"Git could not say whether it ignores {sample} ({result.stderr.strip()}), so the check is incomplete.",
            )

    def _record_checkout(self) -> None:
        """Write where the working checkout is, so the session-start hook runs its --check there."""
        if self._checkout is not None and self._recorded_checkout != self._checkout:
            self._write(self._platform.claude_home / CHECKOUT_RECORD, f"{self._checkout}\n", self._platform.claude_home)
        elif self._checkout is not None and self._options.checkout is None and self._checkout != REPOSITORY_ROOT:
            self._notes.append(
                f"Kept the recorded checkout {self._checkout}; this run read the repository from {REPOSITORY_ROOT}. Pass --checkout to record another one.",
            )

    def _fast_forward_checkout(self) -> None:
        """Bring the recorded checkout up to the commit just installed, as the module docstring describes.

        Each problem is a note rather than an error: the files are already in place, so failing here would report a good
        install as failed, while --check keeps listing the commits not pulled.
        """
        if self._checkout is not None:
            self._fast_forward(self._checkout)

    def _fast_forward(self, checkout: Path) -> None:
        try:
            installed = read_head_commit(self._run, REPOSITORY_ROOT)
            head = read_head_commit(self._run, checkout)

            if installed is None or head is None:
                self._notes.append(
                    f"Left {checkout} as it is: Git could not read the commit it or {REPOSITORY_ROOT} holds.",
                )
            elif head != installed:
                self._move_checkout(checkout, head, installed)
        except (OSError, UnicodeDecodeError) as error:
            self._notes.append(f"Could not finish checking {checkout} with Git ({error}); the files are installed.")

    def _move_checkout(self, checkout: Path, head: str, installed: str) -> None:
        """A dry run lists what it would do; --apply checks again inside the merge tools' lock before moving it."""
        problem = self._find_install_problem() or find_fast_forward_problem(self._run, checkout, head, installed)
        deadline = Deadline(self._run, MANUAL_MOVE_SECONDS)

        if problem:
            self._notes.append(f"Left {checkout} at {shorten_commit(head)}: {problem}.")
        elif self._options.apply:
            self._report_move(move_checkout(self._run, deadline, checkout, installed, MANUAL_LOCK_SECONDS))
        else:
            self._changes.append(f"fast-forward {checkout} to {shorten_commit(installed)}, the commit installed")

    def _report_move(self, move: CheckoutMove) -> None:
        if move.state is CheckoutState.CAUGHT_UP:
            self._changes.append(move.text)
        elif move.state is not CheckoutState.CURRENT:
            self._notes.append(move.text)

    def _resolve_checkout(self) -> Path:
        return resolve_checkout(self._options.checkout, self._recorded_checkout, REPOSITORY_ROOT)

    def _forget_installed_commit(self) -> None:
        """Just before the first write, so a run that stops while it only reads keeps the commit already installed."""
        if self._options.apply:
            remove_installed_record(find_installed_record(self._platform.home))

    def _record_installed_commit(self, source_commit: str | None) -> None:
        """Written before the checkout moves, so a run cut off there still names the commit its files came from."""
        problem = self._find_record_problem(source_commit) if self._options.apply else None

        if self._options.apply and source_commit is not None and problem is None:
            write_installed_record(find_installed_record(self._platform.home), source_commit, self._platform)
        elif problem is not None:
            self._notes.append(
                f"No installed commit is recorded, since {problem}; a scheduled install stops until an install records one.",
            )

    def _find_record_problem(self, source_commit: str | None) -> str | None:
        """Every file must come from the one commit named and every step must have run: a conflict or --allow-dirty leaves
        files that may match no commit, a checkout that moved or changed while this run copied from it may have given
        files of two, and a plugin step skipped for a missing command leaves the setup unfinished, which --check does
        not see once the command appears."""
        install_problem = self._find_install_problem()

        if install_problem is not None:
            return install_problem
        elif self._skipped:
            return "; ".join(self._skipped)
        elif source_commit is None or read_head_commit(self._run, REPOSITORY_ROOT) != source_commit:
            return (
                f"{REPOSITORY_ROOT} moved to another commit while this run installed from it, or Git could not read it"
            )
        elif has_uncommitted_files(self._run, str(REPOSITORY_ROOT)):
            return f"{REPOSITORY_ROOT} has uncommitted changes, so the files may match no commit"
        else:
            return None

    def _list_missing_commands(self) -> list[str]:
        """The install skips the plugins without claude or codex and no hook starts without python3, so a check that
        cannot find one fails, as a check in the scheduled install's environment must."""
        return [f"Command `{command}` is missing" for command in self._list_needed_commands() if not self._which(command)]

    def _list_needed_commands(self) -> list[str]:
        return list(dict.fromkeys((*REQUIRED_COMMANDS, *self._platform.hook_commands)))

    def _list_trash_git_entries(self) -> list[str]:
        """A Git folder, or a worktree's `.git` file, moved into a trash under its own name makes the whole trash one
        Git working tree (2026-12-06, which left 322 GB of partly written Git files there by 12-16). A place the system
        refuses this run reads as empty, so a run without access to the Trash finds nothing rather than failing."""
        entries = [folder / GIT_DIRECTORY_NAME for folder in self._platform.trash_folders]

        return [TRASH_GIT_LINE.format(path=entry) for entry in entries if read_link_status(entry) is not None]

    def _list_claude_shell_problems(self) -> list[str]:
        """Claude Code keeps the functions and aliases of the user's shell setup in its snapshot but drops functions
        whose names start with one underscore, so a function that calls such a helper fails in every new session while
        it works in a terminal (python3 exited 127 there from 2026-12-17). This is the user's own startup file, so it
        never fails an unattended check. Windows is left out, as process groups cannot be ended there this way: both
        the platform this run installs for and the system it runs on are asked, since a test may name either."""
        if self._platform.system_name == SYSTEM_WINDOWS or sys.platform == "win32":
            return []
        else:
            snapshot = find_newest_snapshot(self._platform.claude_home / CLAUDE_SHELL_SNAPSHOTS_DIRECTORY)

            if snapshot is None:
                return []
            else:
                return self._probe_snapshot(snapshot)

    def _probe_snapshot(self, snapshot: FoundSnapshot) -> list[str]:
        shell = snapshot.shell.program
        shell_arguments = (*snapshot.shell.no_startup_options, "-c", CLAUDE_SHELL_PROBE, shell, str(snapshot.path))

        if self._which(shell):
            return self._read_snapshot_probe([shell, *shell_arguments, *self._list_needed_commands()], snapshot)
        else:
            return [self._make_unchecked_line(snapshot, f"`{shell}` is not found")]

    def _read_snapshot_probe(self, arguments: Sequence[str], snapshot: FoundSnapshot) -> list[str]:
        """The probe prints a last line of its own, so a snapshot that ended the shell partway reads as not checked
        rather than as nothing found; the lines carry no snapshot name, so a notice judged by its text stays the same
        from one session to the next."""
        shell = snapshot.shell.program

        try:
            result = run_isolated_command(arguments, CLAUDE_SHELL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return self._add_snapshot_age([self._make_unchecked_line(snapshot, f"it did not finish within {CLAUDE_SHELL_TIMEOUT_SECONDS:g} seconds")], snapshot)
        except OSError:
            return [self._make_unchecked_line(snapshot, f"`{shell}` did not start")]
        else:
            return self._read_probe_lines(result.stdout.splitlines(), snapshot)

    def _read_probe_lines(self, lines: Sequence[str], snapshot: FoundSnapshot) -> list[str]:
        """A snapshot that another session removed after it was listed is skipped; one still there that the probe could
        not read, or whose output the probe cannot read back, is reported as not checked."""
        if lines == [CLAUDE_SHELL_PROBE_UNREADABLE]:
            return self._report_unreadable_snapshot(snapshot)
        elif lines[-1:] == [CLAUDE_SHELL_PROBE_DONE]:
            return self._report_snapshot_problems(lines[:-1], snapshot)
        else:
            return self._add_snapshot_age([self._make_unchecked_line(snapshot, "it ended the shell before the check finished")], snapshot)

    def _report_unreadable_snapshot(self, snapshot: FoundSnapshot) -> list[str]:
        if snapshot.path.exists():
            return [self._make_unchecked_line(snapshot, "the snapshot could not be read")]
        else:
            return []

    def _report_snapshot_problems(self, lines: Sequence[str], snapshot: FoundSnapshot) -> list[str]:
        problems = parse_snapshot_problems(lines, snapshot.shell)

        if problems is None:
            return self._add_snapshot_age([self._make_unchecked_line(snapshot, "the probe's output could not be read")], snapshot)
        else:
            return self._add_snapshot_age(problems, snapshot)

    def _add_snapshot_age(self, lines: Sequence[str], snapshot: FoundSnapshot) -> list[str]:
        """A startup file changed after the snapshot may already be fixed, which only a new session's snapshot shows."""
        startup_file = snapshot.shell.startup_file
        status = read_file_status(self._platform.home / startup_file)

        if lines and status is not None and status.st_mtime > snapshot.modified:
            return [*lines, f"~/{startup_file} changed after Claude Code took this snapshot, so a session started now may give another result"]
        else:
            return list(lines)

    def _make_unchecked_line(self, snapshot: FoundSnapshot, reason: str) -> str:
        return CLAUDE_SHELL_UNCHECKED.format(shell=snapshot.shell.program, reason=reason)

    def _find_install_problem(self) -> str | None:
        """The checkout matches what is installed only when every file was written from that one commit."""
        if self._conflicts:
            return "some files were not written because of merge conflicts"
        elif self._options.allow_dirty:
            return "--allow-dirty installs files that may be neither committed nor merged"
        else:
            return None

    def _install_instruction_files(self) -> None:
        for source, destination, root in self._list_instruction_files():
            self._install_instruction_file(source, destination, root)

    def _install_claude_files(self) -> None:
        claude_home = self._platform.claude_home

        self._sync_directory(REPOSITORY_ROOT / RULES_DIRECTORY, claude_home / RULES_DIRECTORY, claude_home, ())
        for skill in sorted(list_entries(REPOSITORY_ROOT / SKILLS_DIRECTORY)):
            self._sync_directory(skill, claude_home / SKILLS_DIRECTORY / skill.name, claude_home, ())
        for script in RUNTIME_SCRIPTS:
            self._sync_file(
                REPOSITORY_ROOT / SCRIPTS_DIRECTORY / script,
                claude_home / SCRIPTS_DIRECTORY / script,
                claude_home,
            )
        self._sync_file(REPOSITORY_ROOT / STATUS_LINE_FILE, claude_home / STATUS_LINE_FILE, claude_home)
        self._sync_file(
            REPOSITORY_ROOT / WEEKLY_CHECK_INSTRUCTION_FILE,
            claude_home / WEEKLY_CHECK_INSTRUCTION_FILE,
            claude_home,
        )
        for mod in self._mods:
            self._sync_directory(
                REPOSITORY_ROOT / MODS_DIRECTORY / mod.name,
                claude_home / MODS_DIRECTORY / mod.name,
                claude_home,
                MOD_PRESERVED_PATHS,
            )
        self._install_settings()

    def _install_codex_files(self) -> None:
        codex_home = self._platform.codex_home

        for skill in sorted(list_entries(CODEX_SOURCE_DIRECTORY / SKILLS_DIRECTORY)):
            self._sync_directory(skill, codex_home / SKILLS_DIRECTORY / skill.name, codex_home, ())
        self._install_codex_config()
        self._install_codex_hooks()

    def _install_gemini_files(self) -> None:
        """The Antigravity CLI's files, such as the read-only reviewer agent the outside review runs as; files of the
        user's own there are left alone."""
        gemini_home = self._platform.home / GEMINI_HOME_NAME

        for source in iterate_files(GEMINI_SOURCE_DIRECTORY):
            self._sync_file(source, gemini_home / source.relative_to(GEMINI_SOURCE_DIRECTORY), gemini_home)

    def _install_codex_hooks(self) -> None:
        """Put our lines in Codex's hooks.json, or take them out with --remove-codex-hooks, and list what keeps them
        from running. Codex is never told to trust them: the user does that in Codex's /hooks screen."""
        path = self._platform.codex_home / CODEX_HOOKS_FILE

        try:
            text = read_text_if_exists(path)
            installed = read_codex_hooks_file(path, text)
            desired = [] if self._options.remove_codex_hooks else self._codex_hooks
            hooks = merge_codex_hooks(path, installed.get(HOOKS_KEY, {}), desired, self._owned_codex_hooks)
            merged = {**installed, HOOKS_KEY: hooks}
            unchanged = hooks == installed.get(HOOKS_KEY, {})

            if unchanged or self._write_codex_hooks(path, format_json(merged), text):
                self._record_codex_hooks(desired)
                self._codex_attention = self._list_codex_attention(merged, desired)
        except InstallError as error:
            self._conflicts.append(str(error))
        except (OSError, UnicodeDecodeError) as error:
            self._conflicts.append(f"{path} or the files beside it could not be read ({error}), so it was not changed.")

    def _write_codex_hooks(self, path: Path, text: str, original: str | None) -> bool:
        """Write only while the file still holds what the merge read, compared again just before the new file takes its
        place, so a line another app wrote meanwhile stays."""
        self._changes.append(f"write {path}")
        if self._options.apply:
            self._back_up(path, self._platform.codex_home)
            written = write_text_if_unchanged(path, text, original)
        else:
            written = read_text_if_exists(path) == original
        if not written:
            self._conflicts.append(f"{path} changed while the install merged it, so it was not written; install again.")
        return written

    def _record_codex_hooks(self, hooks: Sequence[CodexHook]) -> None:
        """Record the lines written, so the next install or removal knows them however their command changes."""
        record = self._codex_hooks_record
        text = make_codex_hooks_record(hooks)
        current = read_text_if_exists(record)

        if self._options.apply and current != text:
            write_text(record, text)

    def _list_codex_attention(self, value: Mapping[str, Any], desired: Sequence[CodexHook]) -> list[str]:
        """What keeps our lines from running as tested: a hooks file Codex skips, trust, switched-off lines, another
        Codex version, or a login shell that gets in the way of the answers."""
        if desired:
            problems = list_codex_hooks_file_problems(value)

            return [
                *(
                    f"{CODEX_HOOKS_FILE}: Codex skips every line in it, ours included, because {problem}; fix that part by hand, since the install changes only its own lines"
                    for problem in problems
                ),
                *self._list_codex_trust_problems(value[HOOKS_KEY], desired),
                *self._list_codex_version_problems(),
                *self._list_login_shell_problems(),
            ]
        else:
            return []

    def _list_codex_trust_problems(self, hooks: Mapping[str, list[Any]], desired: Sequence[CodexHook]) -> list[str]:
        codex_home = self._platform.codex_home
        states = read_codex_hook_states(read_text_if_exists(codex_home / CODEX_CONFIG_FILE) or "")
        hooks_path = codex_home.resolve() / CODEX_HOOKS_FILE

        if states is not None:
            return [
                line
                for hook in desired
                for line in describe_codex_hook_state(
                    hook,
                    states.get(make_codex_hook_key(hooks_path, hook.event, hooks[hook.event].index(hook.group)), {}),
                )
            ]
        else:
            return [
                f"{CODEX_CONFIG_FILE} keeps its hooks.state trust records in a form the install does not read, so it cannot tell whether Codex runs our lines; check them in Codex's /hooks screen"
            ]

    def _list_codex_version_problems(self) -> list[str]:
        tested = list_codex_tested_versions(load_coverage(), self._codex_environment or "")
        installed = read_tool_version(self._read_tool_version, CODEX_TOOL)
        tested_text = ", ".join(sorted(tested))

        if tested == {installed}:
            return []
        elif installed == UNKNOWN_VERSION:
            return [f"Codex's version could not be read, and its lines were tested with Codex {tested_text}"]
        else:
            return [
                f"Codex {installed} is installed, but its lines were tested with Codex {tested_text}; test them again"
            ]

    def _list_login_shell_problems(self) -> list[str]:
        """Codex runs each line through `$SHELL -lc`: the shell must hand back a check's answer on stdout as printed,
        its reason on stderr, and exit 2, or a failed check would let the call through and an answer would not read as
        one. A shell that has not answered within a few seconds counts as one that gets in the way, since a check
        waiting on it lets calls through when Codex's time limit ends it."""
        shell = self._platform.login_shell

        try:
            result = self._read_run([shell, LOGIN_SHELL_OPTION, LOGIN_SHELL_PROBE], timeout=LOGIN_SHELL_TIMEOUT_SECONDS)
            works = (
                result.returncode == CODEX_BLOCKING_EXIT
                and result.stdout == LOGIN_SHELL_PROBE_ANSWER
                and LOGIN_SHELL_PROBE_REASON in result.stderr
            )
        except (OSError, subprocess.SubprocessError):
            works = False
        if works:
            return []
        else:
            return [
                f"{shell}, started as a login shell, prints text of its own, drops a check's answer or reason, hides a failed check's exit code, or is slow to start, so Codex check lines may let calls through"
            ]

    def _install_settings(self) -> None:
        claude_home = self._platform.claude_home
        path = claude_home / SETTINGS_FILE
        repository = load_json(REPOSITORY_ROOT / SETTINGS_FILE)
        installed = load_json(path) if path.exists() else {}
        machine_values = make_machine_settings(claude_home, self._mods)
        merged = merge_settings(installed, repository, machine_values, self._owned_hooks, self._owned_denials)

        if merged != installed:
            self._write(path, format_json(merged), claude_home)
        if self._options.apply:
            self._record_settings(claude_home)

    def _record_settings(self, claude_home: Path) -> None:
        """Record the repository settings.json through a renamed copy, so a cut-off write keeps the old record."""
        record = find_base_copy(claude_home, Path(SETTINGS_FILE))

        record.parent.mkdir(parents=True, exist_ok=True)
        copy_into_place(REPOSITORY_ROOT / SETTINGS_FILE, record)

    def _install_codex_config(self) -> None:
        try:
            path = self._platform.codex_home / CODEX_CONFIG_FILE
            current = read_text_if_exists(path) or ""
            updated = set_toml_values(current, load_json(CODEX_SETTINGS_PATH)["config"])

            if updated != current:
                self._write(path, updated, self._platform.codex_home)
        except InstallError as error:
            self._conflicts.append(str(error))

    def _install_instruction_file(self, source: Path, destination: Path, root: Path) -> None:
        base = find_base_copy(root, destination)
        repository_text = source.read_text(encoding="utf-8")
        conflicts_before = len(self._conflicts)

        try:
            if not destination.exists():
                self._write(destination, repository_text, root)
            elif destination.read_text(encoding="utf-8") == repository_text:
                pass
            elif base.exists():
                self._write_if_changed(destination, merge_instruction_file(destination, base, source), root)
            elif self._options.first_merge == FIRST_MERGE_KEEP_LOCAL:
                self._notes.append(
                    f"{destination}: no earlier install recorded; kept its differences as this computer's own lines.",
                )
            elif self._options.first_merge == FIRST_MERGE_USE_REPOSITORY:
                self._write(destination, repository_text, root)
            else:
                self._conflicts.append(self._describe_unrecorded_difference(destination, source))
            if self._options.apply and len(self._conflicts) == conflicts_before:
                write_text(base, repository_text)
        except MergeConflictError as error:
            self._conflicts.append(f"{error}:\n{error.merged_text}")

    def _describe_unrecorded_difference(self, destination: Path, source: Path) -> str:
        installed_lines = destination.read_text(encoding="utf-8").splitlines()
        repository_lines = source.read_text(encoding="utf-8").splitlines()
        diff = list(difflib.unified_diff(repository_lines, installed_lines, "repository", "installed", lineterm=""))
        preview = "\n".join(diff[:DIFF_PREVIEW_LINES])

        return (
            f"{destination} differs from the repository and no earlier install is recorded. "
            f"Rerun with --first-merge keep-local (the differences are this computer's own lines) "
            f"or --first-merge use-repository (replace them):\n{preview}"
        )

    def _sync_directory(self, source: Path, destination: Path, root: Path, preserved: Sequence[str]) -> None:
        source_files = {path.relative_to(source) for path in iterate_files(source)}

        for relative_path in sorted(source_files):
            self._sync_file(source / relative_path, destination / relative_path, root)
        if destination.is_dir():
            for path in iterate_files(destination):
                relative_path = path.relative_to(destination)
                if relative_path not in source_files and not is_preserved(relative_path, preserved):
                    self._handle_extra_file(path, root)

    def _sync_file(self, source: Path, destination: Path, root: Path) -> None:
        relative_path = source.relative_to(REPOSITORY_ROOT).as_posix()

        if not (destination.is_file() and filecmp.cmp(source, destination, shallow=False)):
            self._changes.append(f"copy {relative_path} -> {destination}")
            if self._options.apply:
                self._back_up(destination, root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                copy_into_place(source, destination)
        elif read_execute_bits(source) != read_execute_bits(destination):
            self._changes.append(f"mode {relative_path} -> {destination}")
            if self._options.apply:
                shutil.copymode(source, destination)

    def _handle_extra_file(self, path: Path, root: Path) -> None:
        if self._options.prune:
            self._changes.append(f"move {path} to backups (not in the repository)")
            if self._options.apply:
                self._back_up(path, root)
                path.unlink()
        else:
            self._local_only.append(f"{path} (not in the repository; --prune moves it to backups)")

    def _install_claude_plugins(self) -> None:
        if self._which("claude"):
            settings = self._make_repository_settings()
            plugins = sorted(plugin for plugin, enabled in settings.get(ENABLED_PLUGINS_KEY, {}).items() if enabled)
            marketplaces = self._read_json_command(["claude", "plugin", "marketplace", "list", "--json"])
            known = {marketplace["name"] for marketplace in marketplaces}
            listed_plugins = self._read_json_command(["claude", "plugin", "list", "--json"])
            installed = {plugin["id"] for plugin in listed_plugins if plugin.get("scope") == USER_SCOPE}

            for marketplace in [name for name in list_plugin_marketplaces(plugins) if name not in known]:
                source = self._find_marketplace_source(marketplace, settings)
                self._run_action(["claude", "plugin", "marketplace", "add", source, "--json"])
            for plugin in plugins:
                if plugin not in installed:
                    self._run_action(["claude", "plugin", "install", plugin, "--json"])
        else:
            self._notes.append("Skipped Claude plugins because `claude` is missing.")
            self._skipped.append("`claude` is missing, so the Claude plugins were not installed")

    def _install_codex_plugins(self) -> None:
        if self._which(CODEX_TOOL):
            codex_settings = load_json(CODEX_SETTINGS_PATH)
            config_path = self._platform.codex_home / CODEX_CONFIG_FILE
            config = read_text_if_exists(config_path) or ""
            statuses = self._read_codex_plugin_statuses(codex_settings["plugins"])
            missing = [plugin for plugin in codex_settings["plugins"] if statuses.get(plugin) != CODEX_INSTALLED_STATUS]

            for name, source in codex_settings["marketplaces"].items():
                if not self._has_codex_marketplace(config, name):
                    self._run_action([CODEX_TOOL, "plugin", "marketplace", "add", source])
            if missing:
                self._run_action([CODEX_TOOL, "plugin", "marketplace", "upgrade"])
            for plugin in missing:
                self._run_action([CODEX_TOOL, "plugin", "add", plugin])
        else:
            self._notes.append("Skipped Codex plugins because `codex` is missing.")
            self._skipped.append("`codex` is missing, so the Codex plugins were not installed")

    def _link_ego_skill(self) -> None:
        link = self._platform.claude_home / SKILLS_DIRECTORY / EGO_SKILL_NAME
        source = self._platform.home / EGO_SKILL_SOURCE

        if self._platform.links_ego_skill and source.exists() and not os.path.lexists(link):
            self._changes.append(f"link {link} -> {source}")
            if self._options.apply:
                link.symlink_to(source, target_is_directory=True)
        elif self._platform.links_ego_skill and not source.exists():
            self._notes.append("ego lite is not installed, so the ego-browser skill was not linked.")

    def _find_local_only(self) -> None:
        self._find_local_settings()
        self._find_local_hooks()
        self._find_local_codex_keys()
        self._find_local_instruction_lines()
        self._find_unowned_paths()

    def _find_local_settings(self) -> None:
        path = self._platform.claude_home / SETTINGS_FILE
        installed = load_json(path) if path.exists() else {}
        expected = list_setting_names(self._make_repository_settings())
        local_names = list_setting_names(installed) - expected - set(PER_COMPUTER_SETTINGS)

        for name in sorted(local_names):
            self._local_only.append(f"{path}: {name}")

    def _find_local_hooks(self) -> None:
        settings = self._platform.claude_home / SETTINGS_FILE
        codex_hooks = self._platform.codex_home / CODEX_HOOKS_FILE
        installed = load_json(settings) if settings.exists() else {}

        try:
            codex_text = read_text_if_exists(codex_hooks) or ""
            codex_owned = {HookHandler(event, command) for event, command in self._owned_codex_hooks}
        except (OSError, UnicodeDecodeError, InstallError):
            # The Codex hook merge already lists this file, its record, or our lines as ones it cannot read or make.
            codex_text, codex_owned = "", set()
        self._report_kept_hooks(settings, installed.get(HOOKS_KEY), self._owned_hooks)
        self._report_kept_hooks(codex_hooks, parse_json_object(codex_text).get(HOOKS_KEY), codex_owned)

    def _report_kept_hooks(self, path: Path, hooks: object, owned: set[HookHandler]) -> None:
        """List kept hooks as local-only: one line per app in APP_HOOK_MARKERS, and one per hook no such app wrote."""
        apps: Counter[str] = Counter()

        for event, handler in list_kept_hooks(keep_unowned_hooks(hooks, owned)):
            app = find_hook_app(handler)

            if app:
                apps[app] += 1
            else:
                self._local_only.append(f"{path}: {HOOKS_KEY}.{event} {describe_hook(handler)}")
        for app, count in sorted(apps.items()):
            self._local_only.append(f"{path}: {HOOKS_KEY} {app} added ({count}), kept by the install")

    def _find_local_codex_keys(self) -> None:
        path = self._platform.codex_home / CODEX_CONFIG_FILE
        repository = make_codex_ownership(load_json(CODEX_SETTINGS_PATH))
        keys = list_toml_keys(path.read_text(encoding="utf-8")) if path.exists() else []

        for key in keys:
            if not repository.owns(key) and not is_codex_app_key(key):
                self._local_only.append(f"{path}: {key}")

    def _find_local_instruction_lines(self) -> None:
        """Compare with the copy installed last time, so lines the repository has changed since are not taken for local ones."""
        for source, destination, root in self._list_instruction_files():
            base = find_base_copy(root, destination)
            local_lines = count_lines(destination) - count_lines(base if base.exists() else source)

            if local_lines:
                self._local_only.append(
                    f"{destination}: lines the repository does not have ({sum(local_lines.values())})",
                )

    def _find_unowned_paths(self) -> None:
        for directory, owned_names in self._list_config_owners().items():
            for entry in sorted(list_entries(directory)):
                if entry.name not in owned_names:
                    self._local_only.append(f"{entry} (not in the repository)")
        for name in sorted(set(CLAUDE_CONFIG_FILES) - set(CLAUDE_PER_COMPUTER_FILES)):
            path = self._platform.claude_home / name
            if path.exists() and not (REPOSITORY_ROOT / name).exists():
                self._local_only.append(f"{path} (not in the repository)")

    def _list_config_owners(self) -> Dict[Path, Set[str]]:
        """Map each folder that holds configuration to the names the repository, this script, or an app puts there."""
        claude_home = self._platform.claude_home
        codex_home = self._platform.codex_home
        owners = {claude_home / name: list_entry_names(REPOSITORY_ROOT / name) for name in CLAUDE_CONFIG_DIRECTORIES}
        codex_owners = {
            codex_home / name: list_entry_names(CODEX_SOURCE_DIRECTORY / name) for name in CODEX_CONFIG_DIRECTORIES
        }

        owners[claude_home / SKILLS_DIRECTORY] |= {
            EGO_SKILL_NAME,
            ASIDE_SKILL_NAME,
            ACCOUNT_SKILLS_NAME,
            CLAUDE_TRASH_NAME,
        }
        owners[claude_home / SCRIPTS_DIRECTORY] = set(RUNTIME_SCRIPTS) | set(MAINTENANCE_SCRIPTS)
        codex_owners[codex_home / SKILLS_DIRECTORY] |= {CODEX_SYSTEM_SKILLS_NAME}
        return {**owners, **codex_owners}

    def _list_instruction_files(self) -> List[Tuple[Path, Path, Path]]:
        """The files merged three ways, as (repository source, installed copy, tool folder)."""
        claude_home = self._platform.claude_home
        codex_home = self._platform.codex_home
        codex_rules = sorted(list_entries(CODEX_SOURCE_DIRECTORY / CODEX_RULES_DIRECTORY))

        return [
            (CLAUDE_INSTRUCTION_SOURCE, claude_home / CLAUDE_INSTRUCTION_FILE, claude_home),
            (CODEX_INSTRUCTION_SOURCE, codex_home / CODEX_INSTRUCTION_FILE, codex_home),
            *((rules, codex_home / CODEX_RULES_DIRECTORY / rules.name, codex_home) for rules in codex_rules),
        ]

    def _make_repository_settings(self) -> dict:
        repository = load_json(REPOSITORY_ROOT / SETTINGS_FILE)
        machine_values = make_machine_settings(self._platform.claude_home, self._mods)

        return merge_settings({}, repository, machine_values, set(), set())

    @cached_property
    def _owned_hooks(self) -> set[HookHandler]:
        """Hooks the repository installs now or installed here before; a missing or damaged record reads the history."""
        recorded = self._read_settings_record()
        current = list_hook_handlers(load_json(REPOSITORY_ROOT / SETTINGS_FILE).get(HOOKS_KEY))

        if HOOKS_KEY in recorded:
            return current | list_hook_handlers(recorded[HOOKS_KEY])
        else:
            return current | self._read_committed_hooks()

    @cached_property
    def _codex_environment(self) -> str | None:
        """The tested Codex environment of this system, or None where Codex is not installed."""
        if self._which(CODEX_TOOL):
            return find_coverage_environment(load_coverage(), CODEX_TOOL, self._platform.system_name)
        else:
            return None

    @cached_property
    def _codex_hooks(self) -> list[CodexHook]:
        """Our Codex lines here: none where Codex is missing or no environment in the coverage table covers it."""
        if self._codex_environment is None:
            return []
        else:
            settings = load_json(REPOSITORY_ROOT / SETTINGS_FILE)
            claude_home = make_claude_home_text(self._platform)

            return make_codex_hooks(settings, load_coverage(), self._codex_environment, claude_home)

    @cached_property
    def _owned_codex_hooks(self) -> dict[tuple[str, str], str]:
        """(event, Codex command) -> check, for the lines the last install recorded and the ones this one writes; every
        other line in hooks.json is another app's or the user's."""
        recorded = read_codex_hooks_record(self._codex_hooks_record)
        current = {(hook.event, hook.command): hook.check for hook in self._list_known_codex_hooks()}

        return {**recorded, **current}

    def _list_known_codex_hooks(self) -> list[CodexHook]:
        """Our Codex lines as the repository makes them now. A removal goes on without them when the repository can no
        longer make them, since it must also work from the record alone after a change broke them."""
        try:
            return self._codex_hooks
        except InstallError:
            if self._options.remove_codex_hooks:
                return []
            else:
                raise

    @property
    def _codex_hooks_record(self) -> Path:
        return self._platform.codex_home / STATE_DIRECTORY / CODEX_HOOKS_RECORD

    @cached_property
    def _owned_denials(self) -> set[str]:
        """Deny rules the repository installs now or recorded at the last install. Unlike hooks, a rule whose source
        the record cannot show stays, since keeping a deny rule only narrows access, while matching the history by its
        text could drop a rule this computer added (review of the code, 2026-12-01)."""
        recorded = self._read_settings_record()
        current = set(list_deny_rules(load_json(REPOSITORY_ROOT / SETTINGS_FILE).get(PERMISSIONS_KEY)))

        return current | set(list_deny_rules(recorded.get(PERMISSIONS_KEY)))

    def _read_settings_record(self) -> dict[str, Any]:
        record = find_base_copy(self._platform.claude_home, Path(SETTINGS_FILE))

        return parse_json_object(record.read_text(encoding="utf-8")) if record.exists() else {}

    def _read_committed_hooks(self) -> set[HookHandler]:
        """Every hook a committed settings.json held, since earlier installs replaced the list with one of those."""
        repository = str(REPOSITORY_ROOT)
        log = ["git", "-C", repository, "log", "--full-history", "--format=%H", "--", SETTINGS_FILE]
        handlers: set[HookHandler] = set()

        for commit in run_required(self._run, log).split():
            text = run_required(self._run, ["git", "-C", repository, "show", f"{commit}:{SETTINGS_FILE}"])

            handlers |= list_hook_handlers(parse_json_object(text).get(HOOKS_KEY))
        return handlers

    def _read_json_command(self, arguments: Sequence[str]) -> list:
        return json.loads(run_required(self._read_tool, arguments) or "[]")

    def _read_codex_plugin_statuses(self, plugins: Sequence[str]) -> dict[str, str]:
        """Each plugin's status from the marketplace it comes from alone, which Codex reads from its own copy: without
        --marketplace Codex also asks its remote marketplaces, which did not answer for over 300 seconds on 2026-12-27,
        and a marketplace not added yet lists no plugins and exits 0 (Codex 0.163.0)."""
        statuses = {}

        for marketplace in list_plugin_marketplaces(plugins):
            listing = run_required(self._read_tool, [CODEX_TOOL, "plugin", "list", MARKETPLACE_OPTION, marketplace])

            for line in listing.splitlines():
                match = CODEX_PLUGIN_LINE.match(line)

                if match:
                    statuses[match.group(1)] = match.group(2)
        return statuses

    def _read_tool(self, arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        """A read of another tool's state past TOOL_READ_SECONDS fails as a failed command does, naming the limit, so a
        tool waiting on its network cannot hold the install until an outer limit cuts it off with nothing named."""
        return run_within_limit(self._read_run, arguments, TOOL_READ_SECONDS if timeout is None else timeout)

    def _read_tool_version(
        self,
        arguments: Sequence[str],
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Read once per run, since --check reads Claude's and Codex's versions twice and has 12 seconds in all."""
        key = tuple(arguments)

        if key not in self._version_reads:
            self._version_reads[key] = self._read_tool(arguments, TOOL_VERSION_SECONDS if timeout is None else timeout)
        return self._version_reads[key]

    def _run_action(self, arguments: Sequence[str]) -> None:
        self._changes.append(f"run {' '.join(arguments)}")
        if self._options.apply:
            run_required(self._run, arguments)

    def _find_marketplace_source(self, marketplace: str, settings: dict) -> str:
        entry = settings.get(MARKETPLACES_KEY, {}).get(marketplace)

        if entry:
            source = entry["source"]
            return source[SOURCE_ARGUMENT_FIELDS[source["source"]]]
        elif marketplace == OFFICIAL_MARKETPLACE:
            return OFFICIAL_MARKETPLACE_SOURCE
        else:
            raise InstallError(
                EXIT_UNREGISTERED,
                f"settings.json enables a plugin from {marketplace}, but {MARKETPLACES_KEY} has no source for it.",
            )

    def _write(self, path: Path, text: str, root: Path) -> None:
        self._changes.append(f"write {path}")
        if self._options.apply:
            self._back_up(path, root)
            write_text(path, text)

    def _write_if_changed(self, path: Path, text: str, root: Path) -> None:
        if path.read_text(encoding="utf-8") != text:
            self._write(path, text, root)

    def _find_backup(self, root: Path) -> Path:
        return root / BACKUPS_DIRECTORY / self._backup_name

    def _back_up(self, path: Path, root: Path) -> None:
        if path.exists():
            backup = self._find_backup(root) / path.relative_to(root)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)

    def _has_codex_marketplace(self, config: str, name: str) -> bool:
        escaped = re.escape(name)

        return re.search(rf'^\[marketplaces\.(?:"{escaped}"|{escaped})\]', config, re.MULTILINE) is not None


def parse_options(arguments: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(
        description="Install or refresh the Claude Code and Codex setup from this repository.",
    )

    mode = parser.add_mutually_exclusive_group()

    mode.add_argument(APPLY_FLAG, action="store_true", help="write the changes (default: only show them)")
    mode.add_argument(
        "--check",
        nargs="?",
        const=CHECK_TEXT,
        choices=CHECK_FORMATS,
        help="list differences in both directions quickly, write nothing, and exit 7 when there are any; --check=json prints them as JSON for programs instead of the report for people",
    )
    parser.add_argument(
        PRUNE_FLAG,
        action="store_true",
        help="move installed files the repository no longer has to backups",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="install files that are not committed or not merged, on purpose; no installed commit is recorded",
    )
    parser.add_argument(
        FIRST_MERGE_FLAG,
        choices=[FIRST_MERGE_KEEP_LOCAL, FIRST_MERGE_USE_REPOSITORY],
        help="how to treat differences in CLAUDE.md or AGENTS.md when no earlier install is recorded",
    )
    parser.add_argument(
        "--from-upstream",
        action="store_true",
        help="install the commit origin's default branch points at, from a temporary clone, leaving out work that is not merged and pushed",
    )
    parser.add_argument(
        REVISION_FLAG,
        default="",
        help="with --from-upstream, install this commit of origin's default branch instead of its tip, such as the merge before a broken one",
    )
    parser.add_argument(
        REMOVE_CODEX_HOOKS_FLAG,
        action="store_true",
        help="only take the lines this install added out of Codex's hooks.json (with --apply; default: only show them)",
    )
    parser.add_argument(
        LEAVE_CHECKOUT_FLAG,
        action="store_true",
        help="read and write nothing in the recorded checkout: no record, no commit-check link, no fast-forward, and --check compares only the installed setup (the scheduled install runs from its own clone)",
    )
    parser.add_argument(
        UNATTENDED_FLAG,
        action="store_true",
        help="with --from-upstream --apply: the scheduled install's run, which checks the installed commit first, installs the tip, puts the installed commit back when that fails, and ends with one JSON line",
    )
    parser.add_argument(
        CATCH_UP_FLAG,
        action="store_true",
        help="with --check: first fast-forward this original checkout to the commit installed here, never past it",
    )
    parser.add_argument(
        CHECKOUT_FLAG,
        type=parse_checkout,
        help="the working checkout to record for the session-start check and to link the commit check in (default: the recorded one while it has scripts/install.py, else this one)",
    )
    parsed = parser.parse_args(arguments)

    check_mode_options(parser, parsed)
    return Options(
        apply=parsed.apply,
        prune=parsed.prune,
        allow_dirty=parsed.allow_dirty,
        first_merge=parsed.first_merge or "",
        check=parsed.check is not None,
        from_upstream=parsed.from_upstream,
        checkout=parsed.checkout,
        revision=parsed.revision,
        remove_codex_hooks=parsed.remove_codex_hooks,
        json_output=parsed.check == CHECK_JSON,
        leave_checkout=parsed.leave_checkout,
        unattended=parsed.unattended,
        catch_up_checkout=parsed.catch_up_checkout,
    )


def parse_checkout(text: str) -> Path:
    path = Path(text).expanduser().resolve()

    if has_install_script(path):
        return path
    else:
        raise argparse.ArgumentTypeError(
            f"{text} is not a checkout of this repository: it has no {INSTALL_SCRIPT.as_posix()}",
        )


def check_mode_options(parser: argparse.ArgumentParser, parsed: argparse.Namespace) -> None:
    if parsed.check and (parsed.from_upstream or parsed.checkout is not None):
        parser.error(
            "--check compares this checkout with this computer, so it takes neither --from-upstream nor --checkout",
        )
    elif parsed.revision and not parsed.from_upstream:
        parser.error("--revision names a commit of origin's default branch, so it needs --from-upstream")
    elif parsed.remove_codex_hooks and (parsed.check or parsed.from_upstream):
        parser.error(
            f"{REMOVE_CODEX_HOOKS_FLAG} only changes this computer's hooks.json, so it takes neither --check nor --from-upstream",
        )
    elif parsed.leave_checkout and (parsed.checkout is not None or parsed.catch_up_checkout):
        parser.error(f"{LEAVE_CHECKOUT_FLAG} uses no checkout, so it takes neither {CHECKOUT_FLAG} nor {CATCH_UP_FLAG}")
    elif parsed.catch_up_checkout and not parsed.check:
        parser.error(f"{CATCH_UP_FLAG} catches the checkout up before a check, so it needs --check")
    elif parsed.unattended and not (parsed.from_upstream and parsed.apply):
        parser.error(f"{UNATTENDED_FLAG} is the scheduled install's run, so it needs --from-upstream and {APPLY_FLAG}")
    elif parsed.unattended and (parsed.revision or parsed.checkout is not None or parsed.prune or parsed.first_merge):
        parser.error(f"{UNATTENDED_FLAG} installs the tip with the usual options, so it takes no other option")


def run_from_upstream(
    repository_root: Path,
    platform_paths: Platform,
    options: Options,
    run: Runner,
    execute: Executor,
) -> int:
    """Install through the clone's own install.py, so the files and the code that installs them come from one commit;
    the commit comes from the source repository, so a clone of a task worktree installs main, not the task branch."""
    source = find_source_repository(run, repository_root)
    repository = str(source)
    fetch = run_within_limit(run, ["git", "-C", repository, "fetch", "--quiet", DEFAULT_REMOTE], GIT_NETWORK_SECONDS)
    name, tip = read_default_branch(run, repository)

    check_recorded_default_branch(run, repository, name)
    commit = read_merged_commit(run, repository, options.revision, name, tip) if options.revision else tip

    print(
        f"Installing {name} at {shorten_commit(commit)} from a temporary clone; work in {repository_root} that is not pushed stays out.",
    )
    if fetch.returncode != 0:
        print(f"Could not fetch, so this is {name} as fetched last.")
    if options.apply and commit != tip:
        print(
            f"A scheduled install, where one is on (auto-install.py status), installs {name} again at its next run; `auto-install.py disable` stops it.",
        )
    sys.stdout.flush()
    with hold_install_lock(platform_paths.home, options.apply) as lock_descriptor:
        return run_commit_copy(repository_root, source, platform_paths, options, run, execute, commit, lock_descriptor)


def run_commit_copy(
    repository_root: Path,
    source: Path,
    platform_paths: Platform,
    options: Options,
    run: Runner,
    execute: Executor,
    commit: str,
    lock_descriptor: int | None,
) -> int:
    """The working checkout and the installed record as the run that clones sees them, so the copy keeps both; a dry
    run passes no record, so it forgets no installed commit."""
    checkout = None if options.leave_checkout else find_working_checkout(options, platform_paths, repository_root)
    record = find_installed_record(platform_paths.home) if options.apply else None

    return run_copy(run, execute, source, commit, make_copy_arguments(options, checkout), lock_descriptor, record)


def find_working_checkout(options: Options, platform_paths: Platform, repository_root: Path) -> Path:
    return resolve_checkout(options.checkout, read_checkout_record(platform_paths.claude_home), repository_root)


def run_copy(
    run: Runner,
    execute: Executor,
    repository_root: Path,
    commit: str,
    copy_arguments: Sequence[str],
    lock_descriptor: int | None,
    record: Path | None,
) -> int:
    """The copy runs inside the lock the caller holds, if any, so a copy of an older commit, whose installer has no
    lock, is kept apart too; an install forgets the installed commit only once the clone is ready, since an older
    installer writes without forgetting it."""
    with tempfile.TemporaryDirectory(prefix=UPSTREAM_COPY_PREFIX) as directory:
        copy = Path(directory) / repository_root.name

        clone_commit(run, str(repository_root), commit, copy)
        if record is not None:
            remove_installed_record(record)
        return execute([sys.executable, "-I", str(copy / INSTALL_SCRIPT), *copy_arguments], lock_descriptor)


def run_install(platform_paths: Platform, options: Options) -> int:
    """Every check ends before a clone, so a stop leaves the installed record as it was."""
    with hold_install_lock(platform_paths.home, options.apply) as lock_descriptor:
        check_registered_entries(REPOSITORY_ROOT)
        if options.allow_dirty:
            check_hook_commands(platform_paths, shutil.which)
            return install_here(platform_paths, options)
        else:
            return install_checked_source(platform_paths, options, lock_descriptor)


def install_checked_source(platform_paths: Platform, options: Options, lock_descriptor: int | None) -> int:
    is_copy = is_upstream_copy(run_command, REPOSITORY_ROOT)

    check_install_source(options, is_copy)
    check_hook_commands(platform_paths, shutil.which)
    if is_copy:
        return install_here(platform_paths, options)
    else:
        return install_from_commit_copy(platform_paths, options, lock_descriptor)


def check_install_source(options: Options, is_copy: bool) -> None:
    if options.apply:
        source = find_source_repository(run_command, REPOSITORY_ROOT)

        if not is_copy:
            fetch_reviewed_branch(run_command, source)
        check_reviewed_source(run_command, REPOSITORY_ROOT, source, is_copy)
    else:
        run_within_limit(run_command, ["git", "-C", str(REPOSITORY_ROOT), "fetch", "--quiet"], GIT_NETWORK_SECONDS)
        check_repository_clean(run_command, REPOSITORY_ROOT)
        check_repository_up_to_date(run_command, REPOSITORY_ROOT)


def install_here(platform_paths: Platform, options: Options) -> int:
    installer = Installer(platform_paths, options, run_command, shutil.which, run_read_command)

    installer.install()
    installer.print_summary()
    installer.check_conflicts()
    return 0


def install_from_commit_copy(platform_paths: Platform, options: Options, lock_descriptor: int | None) -> int:
    """Files only on disk, such as ones Git ignores or edits hidden from Git, never reach the computer: the commit the
    checks passed is installed from a clone, as an install from upstream does, and a dry run shows that same commit."""
    commit = read_checked_out_commit(run_command, REPOSITORY_ROOT)

    print(f"Reading {shorten_commit(commit)} from a temporary clone, so files that are only on disk stay out.")
    sys.stdout.flush()
    return run_commit_copy(
        repository_root=REPOSITORY_ROOT,
        source=REPOSITORY_ROOT,
        platform_paths=platform_paths,
        options=options,
        run=run_command,
        execute=execute_command,
        commit=commit,
        lock_descriptor=lock_descriptor,
    )


def run_codex_hook_removal(platform_paths: Platform, options: Options) -> int:
    """Take our lines out of Codex's hooks.json alone; no repository file is installed, so its state does not matter."""
    with hold_install_lock(platform_paths.home, options.apply):
        installer = Installer(platform_paths, options, run_command, shutil.which, run_read_command)

        installer.remove_codex_hooks()
        installer.print_changes()
        installer.check_conflicts()
    return 0


def run_unattended(repository_root: Path, platform_paths: Platform, run: Runner) -> int:
    """The scheduled install's run; whatever happens, its last line is the one JSON result the job reads."""
    result = install_unattended(repository_root, platform_paths, run)

    sys.stdout.flush()
    print(json.dumps(make_result_document(result), ensure_ascii=False))
    return EXIT_BY_NOTICE[NOTICE_BY_OUTCOME[result.outcome]]


def install_unattended(repository_root: Path, platform_paths: Platform, run: Runner) -> RunResult:
    try:
        with hold_install_lock(platform_paths.home, True) as lock_descriptor:
            source = find_source_repository(run, repository_root)

            return UnattendedInstall(source, platform_paths, run, lock_descriptor).run()
    except InstallError as error:
        return make_error_result(error)
    except OSError as error:
        return RunResult(
            Outcome.NEEDS_PERSON,
            f"The run stopped on an error from this computer ({error}), so a step it started may still be writing.",
            writers_unknown=True,
        )


def make_error_result(error: InstallError) -> RunResult:
    if error.exit_code == EXIT_INSTALL_LOCKED:
        return RunResult(Outcome.LOCKED, str(error))
    else:
        return RunResult(Outcome.NEEDS_PERSON, f"Nothing more was done: {error}")


class UnattendedInstall:
    """One scheduled install inside the install lock: the installed commit P is checked first, and nothing is written
    over a setup that does not match it; the tip X is previewed, installed, and checked; and a failure puts P back
    unless a step that ran out of time may still be writing."""

    def __init__(self, repository_root: Path, platform_paths: Platform, run: Runner, lock_descriptor: int | None):
        self._repository = repository_root
        self._platform = platform_paths
        self._run = run
        self._lock_descriptor = lock_descriptor
        self._record_path = find_installed_record(platform_paths.home)

    def run(self) -> RunResult:
        record = read_installed_record(self._record_path)

        if isinstance(record, InstalledRecord) and record.is_for(self._platform):
            with tempfile.TemporaryDirectory(prefix=UPSTREAM_COPY_PREFIX) as directory:
                return self._install_over(record.commit, Path(directory))
        else:
            problem = describe_record_problem(record, self._record_path, self._platform)

            return RunResult(Outcome.NEEDS_PERSON, f"Nothing was installed: {problem}.")

    def _install_over(self, previous: str, directory: Path) -> RunResult:
        """Only code the default branch holds runs unattended, so P's installer runs only once the default branch is
        known to hold P; a record naming anything else runs nothing."""
        name, selected = read_default_branch(Deadline(self._run, CLONE_SECONDS).run, str(self._repository))

        check_recorded_default_branch(self._run, str(self._repository), name)
        if is_ancestor(self._run, str(self._repository), previous, selected):
            return self._install_over_merged(name, selected, previous, directory)
        else:
            return RunResult(
                Outcome.NEEDS_PERSON,
                f"Nothing was run or installed: {shorten_commit(previous)}, the installed commit, is not on {name} at {shorten_commit(selected)}, and only code the default branch holds runs unattended; install by hand with `{FROM_UPSTREAM_STEP}`.",
                selected,
                previous,
                previous,
            )

    def _install_over_merged(self, name: str, selected: str, previous: str, directory: Path) -> RunResult:
        before = self._check_copy(previous, directory)
        short = shorten_commit(previous)

        if before.step.cut_off:
            return self._report_cut_off(f"The check of {short}", before.step, selected, before)
        elif before.verdict is CheckVerdict.PASSED and selected == previous:
            return RunResult(
                Outcome.UNCHANGED,
                f"{name} is still at {short}, the installed commit, and this computer matches it.",
                selected,
                previous,
                previous,
                before,
            )
        elif before.verdict is CheckVerdict.PASSED:
            return self._preview(selected, before, directory)
        elif before.verdict is CheckVerdict.NOT_INSTALLED and selected == previous:
            return RunResult(
                Outcome.DRIFT,
                f"This computer no longer matches {short}, the installed commit, and {name} has nothing newer; installing it again by hand puts the repository's files back: {join_lines(before.lines)}",
                selected,
                previous,
                previous,
                before,
            )
        else:
            return RunResult(
                Outcome.NEEDS_PERSON,
                f"{shorten_commit(selected)} was not installed, since this computer does not match {short}, the installed commit ({before.verdict.value}), and installing over it could overwrite what was changed here by hand: {join_lines(before.lines)}",
                selected,
                previous,
                previous,
                before,
            )

    def _preview(self, selected: str, before: CopyCheck, directory: Path) -> RunResult:
        preview = self._run_copy(selected, directory, [LEAVE_CHECKOUT_FLAG], PREVIEW_SECONDS)
        short = shorten_commit(selected)

        if preview.cut_off:
            return self._report_cut_off(f"The preview of {short}", preview, selected, before)
        elif preview.exit_code == 0:
            return self._apply(selected, before, directory)
        else:
            return RunResult(
                Outcome.NEEDS_PERSON,
                f"The preview of {short} failed ({describe_step(preview)}), so nothing was installed.",
                selected,
                before.commit,
                before.commit,
                before,
            )

    def _apply(self, selected: str, before: CopyCheck, directory: Path) -> RunResult:
        short = shorten_commit(selected)

        remove_installed_record(self._record_path)
        step = self._run_copy(selected, directory, [LEAVE_CHECKOUT_FLAG, APPLY_FLAG], COPY_INSTALL_SECONDS)
        if step.cut_off:
            return self._report_cut_off(f"Installing {short}", step, selected, before)
        elif step.exit_code == 0:
            return self._confirm(selected, before, directory)
        else:
            return self._put_back(selected, before, directory, f"installing {short} failed ({describe_step(step)})")

    def _confirm(self, selected: str, before: CopyCheck, directory: Path) -> RunResult:
        after = self._check_copy(selected, directory)
        short = shorten_commit(selected)

        if after.step.cut_off:
            return self._report_cut_off(f"The check of {short}", after.step, selected, before)
        elif after.verdict is CheckVerdict.PASSED and self._read_recorded_commit() == selected:
            return self._report_installed(selected, before, after)
        elif after.verdict is CheckVerdict.PASSED:
            return self._put_back(selected, before, directory, f"installing {short} recorded no installed commit")
        else:
            return self._put_back(
                selected,
                before,
                directory,
                f"the check after installing {short} found {after.verdict.value}: {join_lines(after.lines)}",
            )

    def _put_back(self, selected: str, before: CopyCheck, directory: Path, reason: str) -> RunResult:
        """Reached only after steps that each ended by themselves, so no writer of theirs is left to race it."""
        previous = before.commit
        short = shorten_commit(previous)

        remove_installed_record(self._record_path)
        step = self._run_copy(previous, directory, [LEAVE_CHECKOUT_FLAG, APPLY_FLAG], COPY_INSTALL_SECONDS)
        if step.cut_off:
            return self._report_cut_off(f"Putting {short} back", step, selected, before)
        else:
            return self._judge_put_back(selected, before, directory, reason, step)

    def _judge_put_back(
        self,
        selected: str,
        before: CopyCheck,
        directory: Path,
        reason: str,
        step: StepResult,
    ) -> RunResult:
        """Put back means P checks out, P is recorded, and nothing only this computer has appeared, since P's installer
        does not remove what the failed commit added."""
        previous = before.commit
        after = self._check_copy(previous, directory)
        recorded = self._read_recorded_commit()
        left_behind = sorted(after.local_only - before.local_only)
        problems = describe_put_back_problems(step, after, recorded == previous, left_behind)

        if problems:
            return RunResult(
                Outcome.ROLLBACK_INCOMPLETE,
                f"{capitalize(reason)}; putting {shorten_commit(previous)} back did not finish cleanly: {join_lines(problems)}",
                selected,
                previous,
                recorded,
                after,
                after.step.cut_off,
            )
        else:
            return RunResult(
                Outcome.ROLLED_BACK,
                f"{capitalize(reason)}; {shorten_commit(previous)} was put back, and this computer matches it again.",
                selected,
                previous,
                recorded,
                after,
            )

    def _report_installed(self, selected: str, before: CopyCheck, after: CopyCheck) -> RunResult:
        approved = read_approved_local_only(self._platform.home)
        appeared = [line for line in sorted(after.local_only - before.local_only) if not is_approved(line, approved)]
        installed = f"Installed {shorten_commit(selected)} over {shorten_commit(before.commit)}"

        if appeared:
            return RunResult(
                Outcome.NEW_LOCAL_ONLY,
                f"{installed}; settings only this computer has appeared: {join_lines(appeared)}. Bring them into the repository, list them as per-computer in install.py, or approve them with `auto-install.py approve <part of the line>`, which lists them in {find_approved_local_only(self._platform.home)}.",
                selected,
                before.commit,
                selected,
                after,
            )
        else:
            return RunResult(Outcome.INSTALLED, f"{installed}.", selected, before.commit, selected, after)

    def _report_cut_off(self, action: str, step: StepResult, selected: str, before: CopyCheck) -> RunResult:
        """A step that did not end by itself may have stopped partway or left a writer, so nothing more is written."""
        ended = "its processes ended" if step.group_empty else "some of its processes did not end"

        return RunResult(
            Outcome.CUT_OFF,
            f"{action} {describe_ending(step)}, and {ended}; nothing more was written or put back, since a step cut off may have left files of two commits or a process still writing.",
            selected,
            before.commit,
            self._read_recorded_commit(),
            before,
            True,
        )

    def _check_copy(self, commit: str, directory: Path) -> CopyCheck:
        step = self._run_copy(commit, directory, [CHECK_JSON_FLAG, LEAVE_CHECKOUT_FLAG], COPY_CHECK_SECONDS)
        entries = read_check_entries(step.output)

        return CopyCheck(
            commit,
            datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            judge_check(step, entries),
            list_check_lines(entries),
            frozenset(text for kind, text in entries or [] if kind == DifferenceKind.LOCAL_ONLY.value),
            step,
        )

    def _run_copy(self, commit: str, directory: Path, arguments: Sequence[str], seconds: float) -> StepResult:
        copy = self._prepare_copy(commit, directory)
        step = run_step([sys.executable, "-I", str(copy / INSTALL_SCRIPT), *arguments], seconds, self._lock_descriptor)

        print_step(commit, arguments, step)
        return step

    def _prepare_copy(self, commit: str, directory: Path) -> Path:
        """One clone per commit, made the first time a step needs it."""
        copy = directory / commit

        if not copy.exists():
            clone_commit(Deadline(self._run, CLONE_SECONDS).run, str(self._repository), commit, copy)
        return copy

    def _read_recorded_commit(self) -> str | None:
        record = read_installed_record(self._record_path)

        if isinstance(record, InstalledRecord) and record.is_for(self._platform):
            return record.commit
        else:
            return None


def describe_put_back_problems(
    step: StepResult,
    after: CopyCheck,
    is_recorded: bool,
    left_behind: Sequence[str],
) -> list[str]:
    problems = []

    if step.exit_code != 0:
        problems.append(f"its install failed ({describe_step(step)})")
    if after.verdict is not CheckVerdict.PASSED:
        problems.append(f"its check found {after.verdict.value}: {join_lines(after.lines)}")
    if not is_recorded:
        problems.append("it was not recorded as installed")
    if left_behind:
        problems.append(f"the failed commit left settings only this computer has: {join_lines(left_behind)}")
    return problems


def read_check_entries(output: str) -> list[tuple[str, str]] | None:
    """The kind and text of each difference in a --check=json answer, its last line, or None when it is not one."""
    return read_difference_entries(read_json_line(read_last_line(output)))


def read_last_line(output: str) -> str:
    """The last line that is not blank, split at newlines only: JSON written with ensure_ascii=False keeps U+2028,
    U+2029, and U+0085 as they are, and splitlines() would split it there (#207)."""
    lines = [line for line in output.split("\n") if line.strip()]

    return lines[-1] if lines else ""


def read_difference_entries(document: object) -> list[tuple[str, str]] | None:
    entries = document.get(DIFFERENCES_KEY) if isinstance(document, dict) else None

    if isinstance(entries, list) and all(is_difference_entry(entry) for entry in entries):
        return [(entry[KIND_KEY], entry[TEXT_KEY]) for entry in entries]
    else:
        return None


def is_difference_entry(entry: object) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get(KIND_KEY), str) and isinstance(entry.get(TEXT_KEY), str)


def judge_check(step: StepResult, entries: Sequence[tuple[str, str]] | None) -> CheckVerdict:
    """A check that ran out of time, stopped with another exit code than its two answers, or named a kind this
    installer does not know proves nothing, so none of those passes."""
    kinds = {kind for kind, _ in entries or []}

    if step.timed_out:
        return CheckVerdict.TIMED_OUT
    elif step.exit_code not in CHECK_EXIT_CODES:
        return CheckVerdict.FAILED_EXIT
    elif entries is None:
        return CheckVerdict.NOT_READABLE
    elif not kinds <= KNOWN_KINDS:
        return CheckVerdict.UNKNOWN_KIND
    elif kinds & FAILING_KINDS:
        return CheckVerdict.NOT_INSTALLED
    else:
        return CheckVerdict.PASSED


def list_check_lines(entries: Sequence[tuple[str, str]] | None) -> tuple[str, ...]:
    """What the check found besides this computer's own settings, which have their own place in the result."""
    lines = [f"{kind}: {text}" for kind, text in entries or [] if kind != DifferenceKind.LOCAL_ONLY.value]

    return tuple(lines[:CHECK_LINES_KEPT])


def run_step(arguments: Sequence[str], seconds: float, lock_descriptor: int | None) -> StepResult:
    """Windows has no process groups to end this way, and no install lock here, so there only the step itself is ended
    past its time, as run_read_command does."""
    if sys.platform == "win32":
        return run_step_alone(arguments, seconds)
    else:
        return run_grouped_step(arguments, seconds, lock_descriptor)


def run_step_alone(arguments: Sequence[str], seconds: float) -> StepResult:
    try:
        completed = subprocess.run(
            list(arguments),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        return StepResult(None, True, read_timed_out_text(error.stdout), True, True, read_timed_out_text(error.stderr))
    else:
        return StepResult(completed.returncode, False, completed.stdout, errors=completed.stderr)


def read_timed_out_text(value: str | bytes | None) -> str:
    """subprocess.run hands what a timed-out command printed back as bytes on POSIX even with text=True, and as text
    on Windows."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    elif value is None:
        return ""
    else:
        return value


def run_grouped_step(arguments: Sequence[str], seconds: float, lock_descriptor: int | None) -> StepResult:
    """Each step runs in a process group of its own, so one past its time is ended whole, grandchildren included, and
    holds the install lock, so a writer it leaves behind keeps the next install waiting."""
    process = subprocess.Popen(
        list(arguments),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
        **make_lock_handoff(lock_descriptor),
    )

    try:
        output, errors = communicate_within(process, seconds)
    except subprocess.TimeoutExpired:
        is_empty = end_process_group(process, END_GRACE_SECONDS)
        output, errors = read_remaining_output(process)

        return StepResult(None, True, output, is_empty, True, errors)
    else:
        return finish_step(process, output, errors)


def finish_step(process: subprocess.Popen[str], output: str, errors: str) -> StepResult:
    """A step a signal ended, or one whose group outlived it, may have stopped partway or left a writer, so what is
    left of its group is ended and the step counts as cut off."""
    if process.returncode < 0 or is_group_alive(process):
        is_empty = end_process_group(process, END_GRACE_SECONDS)

        return StepResult(process.returncode, False, output, is_empty, True, errors)
    else:
        return StepResult(process.returncode, False, output, errors=errors)


def end_process_group(process: subprocess.Popen[str], grace_seconds: float, reap_seconds: float = REAP_SECONDS) -> bool:
    """Ask the whole group to stop, then kill what is left of it even when the direct child ended at once, since a
    grandchild that ignores the request may still be writing. True only when the group is seen empty afterwards; a
    descendant that left the group is never seen here, which the install lock and the job's process scan cover."""
    deadline = time.monotonic() + grace_seconds

    signal_group(process.pid, signal.SIGTERM)
    while is_group_alive(process) and time.monotonic() < deadline:
        time.sleep(GROUP_POLL_SECONDS)
    signal_group(process.pid, signal.SIGKILL)
    return wait_for_empty_group(process, time.monotonic() + reap_seconds)


def wait_for_empty_group(process: subprocess.Popen[str], deadline: float) -> bool:
    """A killed grandchild stays a member until whoever adopted it reaps it, so emptiness is polled, not assumed."""
    while is_group_alive(process) and time.monotonic() < deadline:
        time.sleep(GROUP_POLL_SECONDS)
    return not is_group_alive(process)


def signal_group(group: int, signal_number: int) -> None:
    """macOS answers EPERM rather than ESRCH for a group whose members have all ended but are not yet reaped (seen
    2026-12-17 on Python 3.9 and 3.12), so neither means a member is left to signal."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal_number)


def is_group_alive(process: subprocess.Popen[str]) -> bool:
    """Reaping the direct child first keeps its zombie from counting as a live member of the group. macOS answers EPERM
    while ended members, such as a grandchild the system has not reaped yet, are left; the direct child may also have
    ended between the reap and the question, so the question is asked once more after reaping again, and EPERM then
    counts as alive and the caller keeps polling until they are gone."""
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        process.poll()
        return is_group_signalable(process.pid)
    else:
        return True


def is_group_signalable(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    else:
        return True


def read_remaining_output(process: subprocess.Popen[str]) -> tuple[str, str]:
    """A process that left the group may hold the output pipes open, so the rest is read only for a moment."""
    try:
        output, errors = process.communicate(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        return "", ""
    else:
        return output, errors


def join_step_output(step: StepResult) -> str:
    """Both channels for a person, standard error last, where an installer says why it stopped."""
    return "\n".join(part.strip() for part in (step.output, step.errors) if part.strip())


def describe_step(step: StepResult) -> str:
    """The last line, where the installer says why it stopped; the step's other lines are in the run's output."""
    lines = join_step_output(step).splitlines()

    return f"{describe_ending(step)}: {lines[-1].strip()}" if lines else describe_ending(step)


def describe_ending(step: StepResult) -> str:
    if step.timed_out:
        return "ran out of time"
    elif step.exit_code is not None and step.exit_code < 0:
        return f"was ended by signal {-step.exit_code}"
    elif step.cut_off:
        return f"ended with exit code {step.exit_code} while processes it started were still running"
    else:
        return f"exit code {step.exit_code}"


def print_step(commit: str, arguments: Sequence[str], step: StepResult) -> None:
    """The job keeps the end of a run's output, so each step's last lines stay with it for a person to read."""
    print(f"== install.py {' '.join(arguments)} at {shorten_commit(commit)}: {describe_ending(step)}")
    for line in join_step_output(step).splitlines()[-STEP_OUTPUT_LINES:]:
        print(f"   {line}")
    sys.stdout.flush()


def find_approved_local_only(home: Path) -> Path:
    return home / STATE_DIRECTORY / AUTO_INSTALL_DIRECTORY / APPROVED_LOCAL_ONLY_FILE


def read_approved_local_only(home: Path) -> list[str]:
    """Parts of a line that, found in a local-only line, mark it approved, one per line; # starts a comment line, after
    any spaces before it (review of the code r3, 2026-12-07)."""
    text = read_text_if_exists(find_approved_local_only(home)) or ""
    parts = [line.strip() for line in text.splitlines()]

    return [part for part in parts if part and not part.startswith(IGNORE_COMMENT_MARK)]


def is_approved(line: str, approved: Sequence[str]) -> bool:
    return any(part in line for part in approved)


def join_lines(lines: Sequence[str]) -> str:
    return "; ".join(lines) if lines else "nothing more was said"


def capitalize(text: str) -> str:
    return text[:1].upper() + text[1:]


def make_result_document(result: RunResult) -> dict[str, Any]:
    return {
        RESULT_FORMAT_KEY: RESULT_FORMAT,
        RESULT_OUTCOME_KEY: result.outcome.value,
        RESULT_NOTICE_KEY: NOTICE_BY_OUTCOME[result.outcome].value,
        RESULT_WRITERS_UNKNOWN_KEY: result.writers_unknown,
        TEXT_KEY: result.text,
        RESULT_SELECTED_KEY: result.selected,
        RESULT_PREVIOUS_KEY: result.previous,
        RESULT_INSTALLED_KEY: result.installed,
        RESULT_CHECK_KEY: None if result.check is None else make_check_document(result.check),
    }


def make_check_document(check: CopyCheck) -> dict[str, Any]:
    return {
        RECORD_COMMIT_KEY: check.commit,
        CHECKED_AT_KEY: check.checked_at,
        VERDICT_KEY: check.verdict.value,
        LINES_KEY: list(check.lines),
    }


def hold_install_lock(
    home: Path, writes: bool, wait_seconds: float | None = None
) -> AbstractContextManager[int | None]:
    """The lock a run that writes holds from its first check to its last write, giving the descriptor that holds it;
    a run that writes nothing needs none. It lies in the home folder, not the Claude or Codex folder, since one install
    writes both and the global Git ignore file. Whether it can be taken depends on the operating system running this
    script, which lacks file locks on Windows, not on the computer the install is described for."""
    if not writes:
        return nullcontext()
    elif sys.platform == "win32":
        print(UNLOCKED_PLATFORM_NOTE)
        return nullcontext()
    else:
        limit = INSTALL_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds

        return hold_lock_file(home / STATE_DIRECTORY / INSTALL_LOCK_FILE, limit)


@contextmanager
def hold_lock_file(path: Path, wait_seconds: float) -> Iterator[int]:
    """An exclusive lock the operating system releases when its holder exits, even after a crash, as the merge tools'
    integration lock is.

    When the process that started this one names a descriptor of this same file in INSTALL_LOCK_VARIABLE, that
    descriptor is locked instead of a new one: if the starter holds the lock, it is already this run's and the run goes
    on at once, and if not, the run waits like any other, so the variable never lets a run skip the lock. The starter
    lets the lock go, since this run only borrowed the descriptor.
    """
    inherited = read_inherited_lock(path)

    if inherited is not None:
        wait_for_lock(inherited, path, wait_seconds)
        yield inherited
    else:
        with open_lock_file(path) as handle:
            wait_for_lock(handle.fileno(), path, wait_seconds)
            with name_lock_descriptor(INSTALL_LOCK_VARIABLE, str(handle.fileno())):
                yield handle.fileno()


@contextmanager
def name_lock_descriptor(variable: str, name: str) -> Iterator[None]:
    """Name a held lock in the variable while this run holds it, so run_command hands it to each command."""
    previous = os.environ.get(variable)

    os.environ[variable] = name
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(variable, None)
        else:
            os.environ[variable] = previous


@contextmanager
def take_install_lock_now(home: Path) -> Iterator[int | None]:
    """--check runs only while no install does, without waiting, since a session start would rather skip one check than
    wait for an install; it opens the lock file only to read, and a missing one means no install ever held it. The lock
    is named for run_command, so a command it starts, such as the catch-up's fast-forward, keeps it held after this run
    is killed."""
    path = home / STATE_DIRECTORY / INSTALL_LOCK_FILE
    inherited = None if sys.platform == "win32" else read_inherited_lock(path)

    if sys.platform == "win32":
        yield None
    elif inherited is not None:
        take_lock_without_waiting(inherited, path)
        yield inherited
    else:
        with open_lock_file_to_read(path) as descriptor:
            yield from hold_read_lock(descriptor, path)


def hold_read_lock(descriptor: int | None, path: Path) -> Iterator[int | None]:
    if descriptor is None:
        yield None
    else:
        take_lock_without_waiting(descriptor, path)
        with name_lock_descriptor(INSTALL_LOCK_VARIABLE, str(descriptor)):
            yield descriptor


@contextmanager
def open_lock_file_to_read(path: Path) -> Iterator[int | None]:
    handle = open_existing_lock_file(path)

    if handle is None:
        yield None
    else:
        with handle:
            yield handle.fileno()


def open_existing_lock_file(path: Path) -> TextIO | None:
    try:
        return open(path, encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise InstallError(EXIT_COMMAND_FAILED, INSTALL_LOCK_FAILED_MESSAGE.format(path=path, error=error)) from error


def take_lock_without_waiting(descriptor: int, path: Path) -> None:
    if not take_lock_if_free(descriptor, path):
        raise InstallError(EXIT_INSTALL_LOCKED, INSTALL_RUNNING_MESSAGE.format(path=path))


class IntegrationLockBusy(Exception):
    """A merge or commit in the checkout held the merge tools' lock for longer than this run would wait."""


@contextmanager
def hold_integration_lock(run: Runner, checkout: Path, wait_seconds: float) -> Iterator[None]:
    """The lock the merge and commit tools hold while they move a checkout's branch (integration_lock.py), in that
    checkout's Git folder, which for the original checkout is the common one pr-merge.py locks, so an install, a merge,
    and a commit never move it at once; Windows has no such lock here. It is named for run_command, so the fast-forward
    keeps it held until Git ends, even when this run is killed first."""
    if sys.platform == "win32":
        yield
    else:
        path = find_git_directory(run, checkout) / INTEGRATION_LOCK_FILE

        with open_integration_lock(path) as handle:
            wait_for_integration_lock(handle.fileno(), path, time.monotonic() + wait_seconds)
            with name_lock_descriptor(INTEGRATION_LOCK_VARIABLE, name_open_file(handle.fileno())):
                yield


def find_git_directory(run: Runner, checkout: Path) -> Path:
    result = run(["git", "-C", str(checkout), "rev-parse", PATH_FORMAT_OPTION, "--git-dir"])

    if result.returncode == 0 and result.stdout.strip():
        return Path(result.stdout.strip())
    else:
        raise IntegrationLockBusy(f"Git could not name its Git folder ({describe_git_failure(result)})")


def open_integration_lock(path: Path) -> TextIO:
    try:
        return open(path, "a", encoding="utf-8")
    except OSError as error:
        raise IntegrationLockBusy(f"its merge lock {path} could not be opened ({error})") from error


def wait_for_integration_lock(descriptor: int, path: Path, deadline: float) -> None:
    try:
        while not take_lock_if_free(descriptor, path):
            check_integration_wait_left(deadline)
            time.sleep(INTEGRATION_LOCK_POLL_SECONDS)
    except InstallError as error:
        raise IntegrationLockBusy(str(error)) from error


def check_integration_wait_left(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise IntegrationLockBusy("a merge or commit in it was still running")


def open_lock_file(path: Path) -> TextIO:
    """Appending never empties the file, and a folder or file that cannot be made stops the run before it installs
    anything."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return open(path, "a", encoding="utf-8")
    except OSError as error:
        raise InstallError(EXIT_COMMAND_FAILED, INSTALL_LOCK_FAILED_MESSAGE.format(path=path, error=error)) from error


def read_inherited_lock(path: Path) -> int | None:
    """The descriptor INSTALL_LOCK_VARIABLE names when it is open on the lock file itself, or None."""
    try:
        descriptor = int(os.environ.get(INSTALL_LOCK_VARIABLE, ""))
        opened = os.fstat(descriptor)
        wanted = os.stat(path)
    except (ValueError, OverflowError, OSError):
        return None
    else:
        return descriptor if (opened.st_dev, opened.st_ino) == (wanted.st_dev, wanted.st_ino) else None


def wait_for_lock(descriptor: int, path: Path, wait_seconds: float) -> None:
    deadline = time.monotonic() + wait_seconds

    if not take_lock_if_free(descriptor, path):
        print(INSTALL_LOCK_WAIT_MESSAGE.format(path=path))
        sys.stdout.flush()
        while not take_lock_if_free(descriptor, path):
            check_lock_wait_left(deadline, path, wait_seconds)
            time.sleep(INSTALL_LOCK_POLL_SECONDS)


def take_lock_if_free(descriptor: int, path: Path) -> bool:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as error:
        raise InstallError(EXIT_COMMAND_FAILED, INSTALL_LOCK_FAILED_MESSAGE.format(path=path, error=error)) from error
    else:
        return True


def check_lock_wait_left(deadline: float, path: Path, wait_seconds: float) -> None:
    if time.monotonic() > deadline:
        minutes = round(wait_seconds / SECONDS_PER_MINUTE)

        raise InstallError(EXIT_INSTALL_LOCKED, INSTALL_LOCK_TIMEOUT_MESSAGE.format(path=path, minutes=minutes))


def run_check(platform_paths: Platform, options: Options) -> int:
    """After a catch-up moved the checkout, its new commit is the one cloned, so that commit's own install.py judges the
    moved files rather than the code already running here."""
    with take_install_lock_now(platform_paths.home) as lock_descriptor:
        move = catch_up_checkout(run_command, REPOSITORY_ROOT, platform_paths) if options.catch_up_checkout else None

        if is_upstream_copy(run_command, REPOSITORY_ROOT):
            return run_copy_check(platform_paths, options, move)
        else:
            return run_check_from_commit_copy(options, move, lock_descriptor)


def run_check_from_commit_copy(options: Options, move: CheckoutMove | None, lock_descriptor: int | None) -> int:
    """An install puts the checked-out commit from a clone (install_from_commit_copy), so the check reads that commit
    from a clone too: files only on disk, such as ones Git ignores or edits hidden from Git, are never installed, so
    they are no difference. The session-start check, which catches up first, has the hook's time; one by hand has a
    copy check's."""
    deadline = Deadline(run_command, CHILD_CHECK_SECONDS if options.catch_up_checkout else COPY_CHECK_SECONDS)
    commit = read_checked_out_commit(deadline.run, REPOSITORY_ROOT)

    with tempfile.TemporaryDirectory(prefix=UPSTREAM_COPY_PREFIX) as directory:
        copy = Path(directory) / REPOSITORY_ROOT.name

        clone_commit(deadline.run, str(REPOSITORY_ROOT), commit, copy)
        seconds = deadline.seconds_left()

        check_time_left(seconds, commit)
        return run_child_check(copy, commit, options, seconds, move, lock_descriptor)


def run_copy_check(platform_paths: Platform, options: Options, move: CheckoutMove | None) -> int:
    """A copy stands for the checkout it was cloned from: that checkout's uncommitted and unpushed work is listed, and
    the working checkout is the recorded one or else that checkout, as when the check ran there."""
    check_registered_entries(REPOSITORY_ROOT)
    if options.leave_checkout:
        return check_here(platform_paths, options, move, [])
    else:
        source = find_copy_source(run_command, REPOSITORY_ROOT)
        working = resolve_checkout(None, read_checkout_record(platform_paths.claude_home), source)
        differences = find_checkout_differences(run_command, source, time.time())

        return check_here(platform_paths, replace(options, checkout=working), move, differences)


def find_copy_source(run: Runner, copy: Path) -> Path:
    source = read_local_origin(run, copy)

    if source is not None:
        return source
    else:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"{copy} was cloned from a network address, so no checkout on this computer is known to check.",
        )


def check_here(
    platform_paths: Platform,
    options: Options,
    move: CheckoutMove | None,
    checkout: Sequence[Difference],
) -> int:
    installer = Installer(platform_paths, options, run_command, shutil.which, run_read_command)
    differences = [*checkout, *list_installer_differences(installer.check())]

    if options.json_output:
        print_check_json(differences, move)
    else:
        print_checkout_move(move)
        print_check_report(group_differences(differences))
        print_check_notes(installer.list_check_notes())
        print_hook_coverage([(summary, []) for summary, _ in installer.list_hook_coverage()])
    return EXIT_DIFFERENCES_FOUND if differences else 0


def run_child_check(
    copy: Path,
    commit: str,
    options: Options,
    seconds: float,
    move: CheckoutMove | None,
    lock_descriptor: int | None,
) -> int:
    """The clone's install.py checks inside the install lock this run holds, and its answer is passed on with this
    run's catch-up first, since the session-start hook reads the checkout's state from the first line."""
    arguments = [sys.executable, "-I", "-X", "utf8", str(copy / INSTALL_SCRIPT), *make_child_check_flags(options)]
    step = run_step(arguments, seconds, lock_descriptor)

    if options.json_output:
        print_child_check_json(step.output, move)
    else:
        print_checkout_move(move)
        print(step.output, end="")
    sys.stdout.flush()
    if step.errors:
        print(step.errors.rstrip("\n"), file=sys.stderr)
    return judge_child_check(step, commit)


def check_time_left(seconds: float, commit: str) -> None:
    if seconds <= 0:
        raise InstallError(
            EXIT_COMMAND_FAILED,
            f"Cloning {shorten_commit(commit)} for the check used all of its time, so the check did not start.",
        )


def make_child_check_flags(options: Options) -> list[str]:
    output_flag = CHECK_JSON_FLAG if options.json_output else CHECK_FLAG

    return [output_flag, LEAVE_CHECKOUT_FLAG] if options.leave_checkout else [output_flag]


def print_child_check_json(output: str, move: CheckoutMove | None) -> None:
    """The clone's answer, its last line, with the catch-up added; any other answer is passed on as it is. Lines are
    split at newlines only, as read_last_line says why."""
    earlier, _, last = output.rstrip().rpartition("\n")
    document = read_json_line(last)

    if move is not None and isinstance(document, dict):
        document[CHECKOUT_KEY] = {STATE_KEY: move.state.value, TEXT_KEY: move.text}
        print("\n".join(part for part in (earlier, json.dumps(document, ensure_ascii=False)) if part))
    else:
        print(output, end="")


def read_json_line(line: str) -> object:
    try:
        return json.loads(line)
    except ValueError:
        return None


def judge_child_check(step: StepResult, commit: str) -> int:
    if step.cut_off:
        print(f"The check by the install.py of {shorten_commit(commit)} {describe_ending(step)}.", file=sys.stderr)
        return EXIT_COMMAND_FAILED
    elif step.exit_code is None:
        return EXIT_COMMAND_FAILED
    else:
        return step.exit_code


def list_installer_differences(sections: Mapping[str, Sequence[str]]) -> List[Difference]:
    return [Difference(kind, line) for kind in INSTALLER_KINDS for line in sections[KIND_HEADINGS[kind]]]


def group_differences(differences: Sequence[Difference]) -> Dict[str, List[str]]:
    sections: Dict[str, List[str]] = {}

    for difference in differences:
        sections.setdefault(KIND_HEADINGS[difference.kind], []).append(difference.text)
    return sections


def print_check_json(differences: Sequence[Difference], move: CheckoutMove | None = None) -> None:
    entries = [{KIND_KEY: difference.kind.value, TEXT_KEY: difference.text} for difference in differences]
    document: dict[str, Any] = {DIFFERENCES_KEY: entries}

    if move is not None:
        document[CHECKOUT_KEY] = {STATE_KEY: move.state.value, TEXT_KEY: move.text}
    print(json.dumps(document, ensure_ascii=False))


def print_checkout_move(move: CheckoutMove | None) -> None:
    """Said only when the checkout was moved or left, since one already at the installed commit needs no line."""
    if move is not None and move.state is not CheckoutState.CURRENT:
        print(f"{CATCH_UP_HEADING} ({move.state.value}): {move.text}")


def print_check_report(sections: Mapping[str, Sequence[str]]) -> None:
    if sections:
        for heading, lines in sections.items():
            print(f"{heading}:")
            for line in lines:
                print(f"  - {line}")
    else:
        print(IN_SYNC_MESSAGE)


def print_check_notes(notes: Sequence[str]) -> None:
    """Notes for people that leave the exit code and --check=json alone, since programs judge those."""
    if notes:
        print("Notes:")
        for line in notes:
            print(f"  - {line}")


def main(arguments: Sequence[str]) -> int:
    try:
        options = parse_options(arguments)
        platform_paths = detect_platform(os.environ, platform.system())

        clear_local_git_environment(run_command, shutil.which)
        if options.check:
            return run_check(platform_paths, options)
        elif options.unattended:
            return run_unattended(REPOSITORY_ROOT, platform_paths, run_command)
        elif options.from_upstream:
            return run_from_upstream(REPOSITORY_ROOT, platform_paths, options, run_command, execute_command)
        elif options.remove_codex_hooks:
            return run_codex_hook_removal(platform_paths, options)
        else:
            return run_install(platform_paths, options)
    except InstallError as error:
        sys.stdout.flush()
        print(error, file=sys.stderr)
        return error.exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
