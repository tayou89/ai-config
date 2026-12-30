#!/usr/bin/env python3
"""Tests for scripts/shell_command.py: which files a command writes, for the hooks that guard file writes.

The in-place editors take scripts, backup suffixes, and script files as arguments;
only the files they edit count as written. macOS sed reads the argument after a
bare `-i` as the backup suffix and stops reading options at its first operand,
while GNU sed takes no separate suffix and reads options anywhere, so when the
flavor is unknown the files of both readings count; an empty or dot-led argument
after `-i` is a suffix in both (GNU sed would fail on such a script and edit
nothing). macOS sed also edits in place with `-I`, which GNU sed lacks, and GNU
sed's `-l` takes a value. The macOS cases were checked against /usr/bin/sed on
2026-11-18.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from secret_fakes import FAKE

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
WORK_DIRECTORY = "/tmp"
NO_CONFIG_DIRECTORY = Path("/nonexistent-claude-config")
CREDENTIAL_VALUE = "placeholder-credential-value"
ENVIRONMENT_VALUE = "placeholder-environment-value"
LINE_VALUE = "placeholder-line-value"
SECRET_NAME = "API_TOKEN"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"

if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from remote_hosts import forget_machine_answers, is_other_computer  # noqa: E402
from shell_command import (  # noqa: E402
    COUNT_LETTERS,
    DATE_NUMBER_CONVERSIONS,
    DATE_OPTIONS,
    DYNAMIC_PLACEHOLDER,
    LAST_ARGUMENT_NAME,
    MAX_SCRIPT_BYTES,
    MAX_SYNTAX_CHECKS,
    NAME_REFERENCE_KEY,
    SSH_VALUE_LETTERS,
    SYNTAX_CHECK_SECONDS,
    USER_ID_NUMBER_LETTERS,
    CommandCall,
    CommandExpander,
    ExpansionLimitError,
    FindWords,
    GhAliasReadError,
    GitAliasLookupError,
    GitCommand,
    SecretCodeError,
    ShellDefinitions,
    _ExpansionState,
    _is_rejected_by_shells,
    _Lexer,
    _list_git_settings_files,
    _list_origin_files,
    _list_remote_repositories,
    expand_shell_command,
    list_gh_command_readings,
    list_snapshot_definitions,
    parse_git_command,
    read_find_words,
    read_gh_alias,
    read_git_alias,
    read_ssh_words,
    split_rsync_words,
    split_ssh_command,
    split_ssh_words,
)
from ssh_fakes import FAILING_ALIAS, OTHER_ALIAS, use_fake_ssh  # noqa: E402

OTHER_WORK_DIRECTORY = "/home/someone"
NESTING_DEPTH = 16
NESTING_READ_LIMIT = 2 * NESTING_DEPTH
VALUE_CHAIN_LENGTH = 10
LONG_LINE_COMMANDS = 5000
SMALL_COMMAND_LIMIT = 10
LAUNCHER_TEXT = b'#!/bin/bash\nexec "$CLI" "$@"\n'
REMOVE_PROGRAM = "/bin/rm"
TEMP_FOLDER = os.environ.get("TMPDIR", "/tmp").rstrip("/")
GH_ALIAS_LIST_TEXT = "co: pr checkout\nml: |-\n    pr\n    merge\nq: 'pr view'\n"
HOSTILE_INPUT = "a[$(mark)]\n*\n\u0663 \u06f1 \u0967 \uff11\nInf 1e+06\n"
PLAIN_NUMBER_OUTPUT_PATTERN = re.compile(rb"[0-9 \t\n.+/:,-]*")
UTF8_LOCALE_KEYS = frozenset({"c.utf8", "en_us.utf8"})
PLAIN_LOCALE = "C"
TOOL_RUN_SECONDS = 10
DATE_FLAG_SAMPLES = ("", "-", "_", "0")
SEQUENCE_SAMPLES = ("seq 5", "seq -w 1 99999 999999", "seq -5 2 5", "seq 999990 999999")
PRINT_SAMPLES = ("printf '%d\\n' 5", "printf -- '%d' 5", "printf '%s' 5", "echo 5", "echo 5 6")
LITERAL_TEXT_LINE = "gh pr comment 5 -b \"$(cat <<'EOF'\n{body}\nEOF\n)\""
LITERAL_TEXT_PRINT = "printf '%s' \"$(cat <<'EOF'\n{body}\nEOF\n)\""
LITERAL_TEXT_PLACE = 5
RELATIVE_SEARCH_PATH = "bin:/usr/bin:/bin"
SYSTEM_SEARCH_PATH = "/usr/bin:/bin"
LITERAL_TEXT_SHELLS = (("/bin/bash", "-c"), ("/bin/zsh", "-fc"), ("/bin/sh", "-c"))
LITERAL_TEXT_DELIMITER_LINE = 'gh pr comment 5 -b "$(cat <<{delimiter}\nfix\nEOF\n)"'
LITERAL_TEXT_DELIMITER_PRINT = "printf '%s' \"$(cat <<{delimiter}\nfix\nEOF\n)\""
LITERAL_TEXT_DELIMITER_BODY = "fix"
# Delimiters every shell reads as `EOF` without expanding the text, and ones bash 3.2 and zsh read apart or expand
# (review of the code, 2026-12-23).
LITERAL_TEXT_DELIMITERS = {
    "'EOF'": True,
    '"EOF"': True,
    "\\EOF": True,
    "E'O'F": True,
    "EOF": False,
    "$'EOF'": False,
    '$"EOF"': False,
    "$'\\u0045OF'": False,
}
# Texts a quoted here-document may hold, and whether the parser takes the substitution for the line's own text: bash
# 3.2 reads a quote, backtick, backslash, `$`, an unbalanced parenthesis, or a parenthesis after a `#` it reads as a
# comment as code while it looks for the end of `$(…)` (reviews of the plan and the code, 2026-12-23).
LITERAL_TEXT_SAMPLES = {
    "fix the tests": True,
    "검토 반영했습니다.": True,
    "fix (a) and (b)": True,
    "fix crash (case 1 in table)": True,
    "": True,
    "list:\n- one\n- two; three | four & five < six > seven": True,
    "#2 done": True,
    "PR (#31) merged": True,
    "(a) #1": True,
    "a #(\nb)": False,
    "x #1 (a)": False,
    "a ) b": False,
    "foo )$(echo injected)": False,
    "it's": False,
    "use `x`": False,
    'say "x"': False,
    "cost $5": False,
    "a \\ b": False,
    "# (a)": False,
    "(a": False,
}

SCRIPT_FILES = {
    "known.sh": b"echo safe\n",
    "bad.sh": b"git commit -m blocked\n",
    "outer.sh": b'#!/bin/sh\neval "$X"\n',
    "binary.sh": b"echo \0 safe\n",
    "half.sh": b"echo safe\n" * 15000,
    "sub/known.sh": b"echo safe\n",
    "bad/known.sh": b"git commit -m blocked\n",
    "zd/.zshenv": b"echo safe\n",
    "zd/.zshrc": b"git commit -m blocked\n",
    "zd/.zprofile": b"git commit -m blocked\n",
    "zf/.zshenv": b"git commit -m blocked\n",
    "hb/.bashrc": b"git commit -m blocked\n",
    "hp/.bash_profile": b"git commit -m blocked\n",
    "hs/.profile": b"git commit -m blocked\n",
    "reader.sh": b"sh\n",
}
PROGRAM_MODE = 0o755
UNREAD_CODE_CASES: dict[str, tuple[str, bool, bool]] = {
    "eval of a variable": ('eval "$X"', True, False),
    "eval of fixed text": ("eval 'git commit -m x'", False, True),
    "sh -c with a variable": ('sh -c "$X"', True, False),
    "a script that is read": ("sh known.sh", False, False),
    "a script that does not exist": ("sh missing.sh", True, False),
    "a script that is not text": ("sh binary.sh", True, False),
    "a script copied over on the same line": ("cp bad.sh known.sh && sh known.sh", True, False),
    "a script after a patch the hook cannot read": ("apply_patch < patch.txt; sh known.sh", True, False),
    "a script after a patch the hook reads": ("apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: other.sh\n+x\n*** End Patch\nEOF\nsh known.sh", False, False),
    "a script written on the same line": ("printf 'git commit -m x\\n' > known.sh; sh known.sh", False, True),
    "the empty input the tool gives": ("sh", False, False),
    "input from /dev/null": ("sh </dev/null", False, False),
    "the last input redirection wins": ("sh <bad.sh <known.sh", False, False),
    "another descriptor is not the input": ("sh 3<bad.sh <known.sh", False, False),
    "input moved through a descriptor": ("exec 3<bad.sh; sh 0<&3", True, False),
    "a script piped in": ("cat bad.sh | sh", False, True),
    "a missing script piped in": ("cat missing.sh | sh", True, False),
    "printf with a format": ("printf '%s\\n' 'git commit -m x' | sh", False, True),
    "printf with an escape": ("printf '\\147it commit -m x\\n' | sh", True, False),
    "a heredoc with a variable": ("sh <<EOF\n$X\nEOF", True, False),
    "a quoted heredoc": ("sh <<'EOF'\ngit commit -m x\nEOF", False, True),
    "find replacing a word": ("find . -exec sh -c {} \\;", True, False),
    "xargs replacing a word": ("printf x | xargs -I{} sh -c '{}'", True, False),
    "+n turning execution back on": ("bash +n -c 'git commit -m x'", False, True),
    "an interactive shell ignoring -n": ("bash -in -c 'git commit -m x'", False, True),
    "a BASH_ENV startup file": ("BASH_ENV=bad.sh bash -c true", False, True),
    "an --rcfile startup file": ("bash --rcfile bad.sh -ic true", False, True),
    "an ENV startup file": ("ENV=bad.sh sh -ic true", False, True),
    "ENV is not read by a bash that is not interactive": ("ENV=bad.sh bash -c true", False, False),
    "ENV is read by an interactive bash in POSIX mode": ("ENV=bad.sh bash --posix -ic true", False, True),
    "BASH_ENV is not read by zsh": ("BASH_ENV=bad.sh zsh -c true", False, False),
    "BASH_ENV is not read by sh": ("BASH_ENV=bad.sh sh -c true", False, False),
    "BASH_ENV is not read by an interactive bash": ("BASH_ENV=bad.sh bash -ic true", False, False),
    "BASH_ENV is read by a login bash": ("BASH_ENV=bad.sh bash -lc true", False, True),
    "zsh -c reads only .zshenv": ("ZDOTDIR=zd zsh -c true", False, False),
    "an interactive zsh reads .zshrc": ("ZDOTDIR=zd zsh -ic true", False, True),
    "a login zsh reads .zprofile": ("ZDOTDIR=zd zsh --login -c true", False, True),
    "zsh -f reads no startup file": ("ZDOTDIR=zf zsh -f -c true", False, False),
    "zsh -o NO_RCS reads no startup file": ("ZDOTDIR=zf zsh -o NO_RCS -c true", False, False),
    "zsh +f reads startup files again": ("ZDOTDIR=zf zsh -f +f -c true", False, True),
    "zsh reads ZDOTDIR rather than HOME": ("HOME=zf ZDOTDIR=zd zsh -c true", False, False),
    "zsh reads HOME without ZDOTDIR": ("HOME=zf zsh -c true", False, True),
    "a bash that is not interactive reads no .bashrc": ("HOME=hb bash -c true", False, False),
    "an interactive bash reads .bashrc in the HOME the line sets": ("HOME=hb bash -ic true", False, True),
    "--norc skips .bashrc": ("HOME=hb bash --norc -ic true", False, False),
    "a login bash reads .bash_profile": ("HOME=hp bash -lc true", False, True),
    "--noprofile skips .bash_profile": ("HOME=hp bash --noprofile -lc true", False, False),
    "a login sh reads .profile": ("HOME=hs sh -lc true", False, True),
    "an interactive sh reads no .profile": ("HOME=hs sh -ic true", False, False),
    "source after -- reads the file": ("source -- bad.sh", False, True),
    "source after -- reads a known file whole": ("source -- known.sh", False, False),
    "a script that evals a variable": ("bash outer.sh", True, False),
    "a sourced script that evals a variable": ("source outer.sh", True, False),
    "a script run directly that evals a variable": ("./outer.sh", True, False),
    "-n reads code without running it": ("bash -n -c 'git commit -m x'", False, False),
    "-o noexec reads a script without running it": ("bash -o noexec bad.sh", False, False),
    "-n on a script only the run names": ('bash -n "$X"', False, False),
    "a trap with a variable": ('trap "$X" EXIT', True, False),
    "a trap with fixed text": ("trap 'git commit -m x' EXIT", False, True),
    "a substitution inside arithmetic": ("echo $(( $(git commit -m x) + 1 ))", False, True),
    "a substitution inside an arithmetic command": ("(( $(git commit -m x) ))", False, True),
    "array values are not a command": ("F=(git commit -m x)", False, False),
    "a substitution in array values": ("F=($(git commit -m x))", False, True),
    "math reading an array value runs what it hides": ("F=('a[$(git commit -m x)]'); echo $((F[0]))", False, True),
    "a write the run names with another ending": ('echo hi > "$D/out-$X.log"; ./known.sh', False, False),
    "a write the run names with the script's ending": (
        "printf 'git commit -m x' > \"$D/known.sh\"; ./known.sh",
        True,
        False,
    ),
    "a write whose name ends in a run part": ('echo x > "$D/$X"; ./known.sh', True, False),
    "removing files the run names": ("rm -f *.log; ./known.sh", False, False),
    "moving files away": ('mv "$D"/* /tmp/elsewhere/; ./known.sh', False, False),
    "moving into a folder named first": ("mv -t sub bad.sh; ./sub/bad.sh", True, False),
    "a copy into a folder named in a group of letters": ("cp -tsub bad/known.sh; ./sub/known.sh", True, False),
    "a copy into a folder named last": ("cp bad/known.sh sub; ./sub/known.sh", True, False),
    "a copy into a folder only the run names": ('cp bad/known.sh "$D/sub"; ./sub/known.sh', True, False),
    "a suffix option's value is not a folder": ("cp -S t known.sh copy.sh; ./sub/known.sh", False, False),
    "rsync keeping times names no folder": ('rsync --remove-source-files -t "$D/" sub; ./known.sh', False, False),
    "an option only the run knows after -n": ("bash -n \"$X\" -c 'git commit -m x'", True, False),
    "an option name only the run knows after -n": ("bash -n +o \"$X\" -c 'git commit -m x'", False, True),
    "-n runs no startup file": ("BASH_ENV=bad.sh bash -n -c true", False, False),
    "-n on a script whose name starts with known text": (
        "for f in a b; do bash -n ./$f && echo ok; done",
        False,
        False,
    ),
    "a trap whose text starts with a dash": ("trap -- '-x; git commit -m x' EXIT", False, True),
    "a trap that only lists": ("trap -p 'git commit -m x' EXIT", False, False),
    "exec gives later commands its input": ("exec <bad.sh; sh", False, True),
    "exec in a function gives its shell the input": ("f() { exec <bad.sh; }; f; sh", False, True),
    "exec of another descriptor": ("exec 3<bad.sh; sh", False, False),
    "a child process keeps the input its pipe gives": (
        "exec <known.sh; printf 'git commit -m x' | bash -c sh",
        False,
        True,
    ),
    "exec in a child process stays there": ("bash -c 'exec <bad.sh'; sh", False, False),
    "a copy past the reading limit": ("cat half.sh half.sh | sh", True, False),
    "a pipe into a subshell gives it the input": ("printf 'git commit -m x\\n' | ( sh )", False, True),
    "a subshell's redirection gives it the input": ("( sh ) <bad.sh", False, True),
    "a group's redirection gives it the input": ("{ sh; } <bad.sh", False, True),
    "a pipe into a group reaches a later command in it": ("printf 'git commit -m x\\n' | { true; sh; }", False, True),
    "eval passes its input on": ("printf 'git commit -m x\\n' | eval sh", False, True),
    "a definition's redirection gives the body the input": ("f() { sh; } <bad.sh; f", False, True),
    "a call's redirection gives the body the input": ("f() { sh; }; f <bad.sh", False, True),
    "a sourced file gets the input of the source command": (". ./reader.sh <bad.sh", False, True),
    "a loop's redirection gives the body the input, which a round may leave part of": (
        "for i in 1; do sh; done <bad.sh",
        True,
        True,
    ),
    "an if's redirection gives the body the input": ("if true; then sh; fi <bad.sh", False, True),
    "an alias's eval reads the input it names": ("alias zz='eval sh <bad.sh'\nzz", False, True),
    "exec in one branch leaves the input unknown": ("exec <bad.sh; if false; then exec <known.sh; fi; sh", True, False),
    "exec in a subshell stays there": ("exec <bad.sh; ( exec <known.sh ); sh", False, True),
    "exec in a redirected group ends with it": ("exec <bad.sh; { exec <known.sh; } <known.sh; sh", False, True),
    "a subshell's output piped on is unknown": ("( printf 'git commit -m x\\n' ) | sh", True, False),
    "a write in two parts is read whole": ("printf 'git com' > f; printf 'mit -m x' >> f; sh f", False, True),
    "a later overwrite may fail and leave the old text": (
        "printf 'git commit -m x' > f; printf 'echo hi' > f; sh f",
        False,
        True,
    ),
    "a command that may run no time leaves the old text": (
        "printf 'git commit -m x\\n' > f; find /dev/null -name none -exec sh -c \"printf 'echo hi' > f\" \\;; sh f",
        False,
        True,
    ),
    "the texts a file may hold are each read from the same state": (
        "export c=commit; if false; then printf 'c=status' > f; else printf 'git $c' > f; fi; sh <f",
        False,
        True,
    ),
    "a body that is not a brace group is unread where it is defined": (
        "printf 'git commit -m x\\n' > f; g() ( printf 'echo hi\\n' > f ); sh f",
        True,
        True,
    ),
    "a write over the start of a file leaves it unknown": (
        "printf '\u00e9\\ngit commit -m x\\n' > f; printf xx 1<>f; sh f",
        True,
        False,
    ),
    "writes that may run at once leave the file unknown": (
        "printf 'mit -m x\\n' >>f & printf 'git com' >f; wait; sh f",
        True,
        False,
    ),
    "writes in one pipe leave the file unknown": ("printf 'mit -m x\\n' >>f | printf 'git com' >f; sh f", True, False),
    "a copy into a folder may come before a read in it": ("sh sub/f & cp -R payload sub", True, False),
    "a command that reads part of the input leaves the rest unknown": (
        "printf '#git commit -m x\\n' | { IFS= read -r -n 1 prefix; sh; }",
        True,
        False,
    ),
    "a command that reads no input leaves it whole": ("printf 'git commit -m x\\n' | { echo hi; sh; }", False, True),
    "a builtin tried for a function keeps the function's input": (
        "printf 'git commit -m x\\n' | bash -c 'exec() { :; }; exec </dev/null; sh'",
        True,
        False,
    ),
    "a copy of a file a later write may overtake runs nothing": (
        "cat known.sh > copy.txt & printf 'echo hi\\n' > known.sh",
        False,
        False,
    ),
    "a copy a later write may overtake is unknown when run": (
        "cat known.sh > c & printf 'git commit -m x\\n' > known.sh; sh c",
        True,
        False,
    ),
    "a file piped on that a later write may overtake runs unread code": (
        "cat known.sh | sh & printf 'git commit -m x\\n' > known.sh",
        True,
        False,
    ),
    "an append in a branch keeps both texts": (
        "printf 'git com' > f; if true; then printf 'mit -m x' >> f; fi; sh f",
        False,
        True,
    ),
    "an append in a loop leaves the file unknown": (
        "printf 'echo a' > f; for i in 1 2; do printf x >> f; done; sh f",
        True,
        False,
    ),
    "a write in either branch is either text": (
        "if true; then printf 'git commit -m x' > h; else printf 'echo hi' > h; fi; sh h",
        False,
        True,
    ),
    "a write in a subshell stays on disk": ("( printf 'git commit -m x' > k ); sh k", False, True),
    "tee writes what it reads": ("printf 'git commit -m x' | tee g; sh g", False, True),
    "tee -a adds to what the line wrote": (
        "printf 'echo ok\\n' > g; printf 'git commit -m x' | tee -a g; sh g",
        False,
        True,
    ),
    "tee --app adds to what the line wrote": (
        "printf 'git commit -m x\\n' > g; printf 'echo ok\\n' | tee --app g; sh g",
        False,
        True,
    ),
    "an append of no input keeps the file": ("printf 'git commit -m x\\n' > g; cat >> g; sh < g", False, True),
    "a background subshell may write after a later write": (
        "( printf 'git commit -m x\\n' > g ) & printf 'echo ok\\n' > g; sh g",
        True,
        False,
    ),
    "a background group may write after a later write": (
        "{ printf 'git commit -m x\\n' > g; } & printf 'echo ok\\n' > g; sh g",
        True,
        False,
    ),
    "a background command may write after a later write": (
        "printf 'git commit -m x\\n' > g & printf 'echo ok\\n' > g; sh g",
        True,
        False,
    ),
    "the first part of a background pipe may write after a later write": (
        "printf 'git commit -m x\\n' > g | true & printf 'echo ok\\n' > g; sh g",
        True,
        False,
    ),
    "a coprocess may write after a later write": (
        "coproc { printf 'git commit -m x\\n' > g; }; printf 'echo ok\\n' > g; sh g",
        True,
        False,
    ),
    "a trap may write after a later write": (
        "trap \"printf 'git commit -m x\\n' > g\" USR1; printf 'echo ok\\n' > g; kill -USR1 $$; sh g",
        True,
        False,
    ),
    "a subshell piped on may write before the next part reads": (
        "( printf 'git commit -m x\\n' > g ) | sh g",
        False,
        True,
    ),
    "xargs may append many times": (
        "printf 'echo ok\\n' > g; echo a | xargs sh -c \"printf 'echo b\\n' >> g\"; sh g",
        True,
        False,
    ),
    "find -exec may append many times": (
        "printf 'echo ok\\n' > g; find . -name x -exec sh -c \"printf 'echo b\\n' >> g\" \\;; sh g",
        True,
        False,
    ),
    "exec in a background group stays there": ("exec <bad.sh; { exec <known.sh; } & sh", False, True),
    "exec in the background stays there": ("exec <bad.sh; exec <known.sh & sh", False, True),
    "a call to a body read where it stands runs unread code": ("f() ( sh ); f <bad.sh", True, False),
    "a call to an if body read where it stands runs unread code": ("f() if true; then sh; fi; f <bad.sh", True, False),
    "a background read may come after a later write": (
        "sh known.sh & printf 'git commit -m x\\n' > known.sh",
        True,
        False,
    ),
    "a read in a pipe may come after a later part's write": (
        "sh known.sh | printf 'git commit -m x\\n' > known.sh",
        True,
        False,
    ),
    "a read in a pipe ends before a write after the pipe": (
        "sh known.sh | cat; printf 'git commit -m x\\n' > known.sh",
        False,
        False,
    ),
    "a read comes before a later background write": (
        "sh known.sh; printf 'git commit -m x\\n' > known.sh &",
        False,
        False,
    ),
    "a function named after a program the hook works out prints what only the run knows": (
        "printf() { command printf 'git commit -m x'; }; printf 'echo safe' | sh",
        True,
        False,
    ),
    "an alias made from a substitution is known only when it runs": (
        'X=$(printf "git commit -m x"); alias zz="$X"; eval zz',
        True,
        False,
    ),
    "source reads a device the search path finds before the file the line wrote": (
        "printf 'echo ok\\n' > stdin; PATH=/dev source stdin",
        True,
        False,
    ),
    "source reads the search path's file before the current folder's": ("PATH=bad source known.sh", False, True),
    "a search path the line sets runs the script it finds": ("PATH=bad:$PATH; known.sh", False, True),
    "hash points a program at a script, which a new shell does not keep": (
        "hash -p bad/known.sh git; git status",
        False,
        True,
    ),
    "an integer array reads its literal values as math": ("declare -ai a; a=('b[$(git commit -m x)]')", False, True),
    "an integer array of numbers runs nothing the hook cannot read": ("declare -ai a; a=(1 2)", False, False),
    "an integer variable holds a number": ("declare -i n=0; echo $((n+1))", False, False),
    "local outside a function holds the written or the earlier value": ("local i=0; ((i++))", False, False),
    "an array of numbers read as math": ("a=(1 2); echo $((a[0]+1))", False, False),
    "a name only the run knows that unset takes may hold a subscript": ('x=$(cat f); unset "$x"', True, False),
    "a name only the run knows that read fills may hold a subscript": ('x=$(cat f); read -r "$x" <<< 1', True, False),
    "a name only the run knows that export sets may hold a subscript": ('x=$(cat f); export "$x=1"', True, False),
    "a width only the run knows that typeset -Z takes": ('x=$(cat f); typeset -Z "$x" y=3', True, False),
    "names a loop gives from the line set plain names": ('for v in A B; do export "$v=1"; done', False, False),
    "a name a loop gives runs its subscript": ("for v in 'a[$(git commit -m x)]'; do unset \"$v\"; done", False, True),
    "a prefix assignment gives a -i variable a value only the run knows": (
        'x=$(cat f); declare -i n; n="$x" true',
        True,
        False,
    ),
    "zsh's l flag reads a width only the run knows": ("x=$(cat f); echo ${(l:$x:)y}", True, False),
    "zsh reads an unbraced subscript only the run knows": ("x=$(cat f); echo $y[$x]", True, False),
    "an element assignment reads the value a word before it gave": ("x='a[$(git commit -m x)]' b[x]=2", False, True),
    "printf -v gives a value math reads again": ("printf -v x '%s' 'a[$(git commit -m x)]'; echo $((x))", False, True),
    "printf -v gives a -i variable the text a \\x24 escape makes": (
        "declare -i n; printf -v n 'b[\\x24(git commit -m x)]'",
        True,
        False,
    ),
    "printf -v gives a -i variable the text an octal escape makes": (
        "declare -i n; printf -v n 'b[\\044(git commit -m x)]'",
        True,
        False,
    ),
    "printf -v gives a -i variable the text %b makes": (
        "declare -i n; printf -v n '%b' 'b[\\x24(git commit -m x)]'",
        True,
        False,
    ),
    "printf -v gives a -i variable a number for a format of numbers only": (
        "declare -i n; printf -v n '%d' 5",
        False,
        False,
    ),
    "printf -v gives an escape to a variable without -i": ("printf -v n 'b[\\x24(git commit -m x)]'", False, False),
    "print -v gives a -i variable the text its escapes make": (
        "integer n; print -v n 'b[\\x24(git commit -m x)]'",
        True,
        False,
    ),
    "print -rv gives a -i variable its backslashes as written": ("integer n; print -rv n 'a\\tb'", False, False),
    "printf -v gives a -i variable a text only the run knows, which math may run": (
        'x=$(cat f); declare -i n; printf -v n "b[%s]" "$x"',
        True,
        False,
    ),
    "printf -v after -- gives a -i variable a number the hook works out": (
        "declare -i n; printf -v n -- -5",
        False,
        False,
    ),
    "printf -v gives a -i variable an escape's text beside a word only the run knows": (
        'x=$(cat f); declare -i n; printf -v n "b[\\x24(git commit -m x)]%s" "$x"',
        True,
        False,
    ),
    "fish runs an init command given after its code": ("fish -c true -C 'git commit -m x'", False, True),
    "fish runs an init command given with =": ("fish --init-command='git commit -m x' -c true", False, True),
    "fish reads the startup files of a folder the line sets": ("XDG_CONFIG_HOME=zf fish -c true", True, False),
    "fish -N reads no startup file": ("XDG_CONFIG_HOME=zf fish -N -c true", False, False),
    "a loop gives math the texts of its words": ("for x in 'a[$(git commit -m x)]'; do echo $((x)); done", False, True),
    "a search path the line sets runs the script the line wrote there": (
        "printf 'git commit -m x\\n' > bad/new.sh; PATH=bad:$PATH new.sh",
        False,
        True,
    ),
    "a search path only the run knows may find any program": ("PATH=$X:$PATH git status", True, False),
    "zsh's hash points a program at a script": ("zsh -c 'hash git=bad/known.sh; git status'", False, True),
    "a tee the line defines gives output only the run knows": (
        "tee() { printf 'git commit -m x'; }; printf 'echo safe' | tee | sh",
        True,
        False,
    ),
    "fish runs an init command joined to its letter": ("fish -c true -C'git commit -m x'", False, True),
    "fish takes the start of --init-command for the whole": ("fish --init='git commit -m x' -c true", False, True),
    "hash -r makes the shell find the program again": (
        "hash -p /usr/bin/true sh; hash -r; sh -c 'git commit -m x'",
        False,
        True,
    ),
    "a new search path makes the shell find the program again": (
        "hash -p /usr/bin/true sh; PATH=/bin:/usr/bin; sh -c 'git commit -m x'",
        False,
        True,
    ),
    "env finds the program itself": ("hash -p /usr/bin/true sh; env sh -c 'git commit -m x'", False, True),
    "find -exec finds the program itself": (
        "hash -p /usr/bin/true sh; find /dev/null -exec sh -c 'git commit -m x' \\;",
        False,
        True,
    ),
    "xargs finds the program itself": (
        "hash -p /usr/bin/true sh; printf x | xargs sh -c 'git commit -m x'",
        False,
        True,
    ),
    "command -p finds the program on the default search path": (
        "hash -p /usr/bin/true sh; command -p sh -c 'git commit -m x'",
        False,
        True,
    ),
    "a rejected text keeps the input a group's redirection gives": (
        "{ sh; } <bad.sh; echo $(( 1 ' )) ' ))",
        False,
        True,
    ),
    "a rejected text keeps the input a loop's redirection gives": (
        "while true; do sh; break; done <bad.sh; echo $(( 1 ' )) ' ))",
        False,
        True,
    ),
    "an alias whose name only the run knows": ("v=$(printf 'zz=git commit -m x'); alias \"$v\"; eval zz", True, False),
    "hash -p joined to its file": ("hash -pbad.sh ls; ls", False, True),
    "hash -p after another option": ("hash -r -p bad.sh ls; ls", False, True),
    "a hash name only the run knows": ("hash $(date); ls", True, False),
    "code zsh's e glob qualifier runs": ("echo *(e:'git commit -m x':)", True, False),
    "a function zsh's + glob qualifier runs": ("f() { git commit -m x; }; echo *(+f)", True, True),
    "a glob qualifier that runs no code": ("echo *(om[1])", False, False),
    "a substitution in glob qualifiers, which may give a qualifier letter": (
        "echo *([$(git commit -m x)])",
        True,
        True,
    ),
    "code a glob qualifier runs for a redirection's file": ("echo hi > q*(e:'git commit -m x':)", True, False),
    "code a glob qualifier runs for an input file": ("cat < q1(e:'git commit -m x':)", True, False),
    "code a glob qualifier runs in the values of an array": ("arr=(q*(e:'git commit -m x':) x)", True, False),
    "code a glob qualifier runs after alternatives": ("echo q(1|*)(e:'git commit -m x':)", True, False),
    "a | inside the quoted code of a glob qualifier": ("echo q*(e:'git commit -m x | cat':)", True, False),
    "code a glob qualifier runs in a glob that starts with a group": (
        "echo (q*)(e:'git commit -m x':)",
        True,
        False,
    ),
    "code a glob qualifier runs after a bracket in delimited text": (
        "echo q*(P:'[':e:'git commit -m x':)",
        True,
        False,
    ),
    "a function a glob qualifier runs after a bracket": ("echo q*(P:'[':+f)", True, False),
    "a substitution after explicit glob qualifiers": ("echo q*(#q.$(git commit -m x))", True, True),
    "a substitution joined to glob flags that start a word": ("echo (#i)q$(git commit -m x)", False, True),
    "the command after glob flags that start a word": ("echo (#i)q; git commit -m x", False, True),
    "code a glob qualifier runs in the list of for": ("for i in (q*)(e:'git commit -m x':); do :; done", True, False),
    "a subshell after time": ("time (git commit -m x)", False, True),
    "a subshell after coproc": ("coproc (git commit -m x)", False, True),
    "code zsh's explicit glob qualifiers run": ("echo q*(#qe:'git commit -m x':)", True, False),
    "a substitution among glob alternatives": ("echo q(1|$(git commit -m x))", False, True),
    "a subshell after a case pattern": ("case x in a)(git commit -m x);; esac", False, True),
    "the values of an array are no glob group": ("a=(1 2); git commit -m x", False, True),
    "a function's header is no glob group": ("f() { git commit -m x; }; f", False, True),
    "math after for is no glob group": ("for((i=0;i<1;i++)); do git commit -m x; done", False, True),
    "the body of a short loop after its list": ("for i (q1) git commit -m x", False, True),
    "the body of a short loop in braces": ("for i (q1) { git commit -m x }", False, True),
    "the body of a short loop joined to its list": ("for i (q1)git commit -m x", False, True),
    "a short loop with two names": ("for i j (q1 q2) git commit -m x", False, True),
    "the body of foreach": ("foreach i (q1) git commit -m x; end", False, True),
    "code a glob qualifier runs in a short loop's list": ("for i (q*(e:'git commit -m x':)) :", True, False),
    "code after an ANSI-C quote that hides a parenthesis": ("echo q1(P:$'\\')':e:'git commit -m x':)", True, False),
    "code after an ANSI-C quote that hides a bar": ("echo q1(P:$'\\'|':e:'git commit -m x':)", True, False),
    "code after a bar inside backticks": ("echo q1(P:`:|:`:e:'git commit -m x':)", True, False),
    "a command after a ; that ends a glob word": ("noglob echo q(a #; git commit -m x", False, True),
    "a command after an & that ends a glob word": ("echo q(a #& git commit -m x", False, True),
    "code a glob qualifier runs after nested groups": ("echo q((1))(e:'git commit -m x':)", True, False),
    "code a glob qualifier runs after a word starting with two groups": (
        "echo ((q1))(e:'git commit -m x':)",
        True,
        False,
    ),
    "a qualifier letter a variable gives": ("x=e; echo q1(${x}:'git commit -m x':)", True, False),
    "a process substitution in a glob group": ("echo q(<(git commit -m x))", False, True),
    "a process substitution zsh starts with =": ("echo =(git commit -m x)", False, True),
    "code a glob qualifier runs in the value after :-": ("echo ${zz:-q*(e:'git commit -m x':)}", True, False),
    "code a glob qualifier runs in the value after +": ("echo ${zz+q1(e:'git commit -m x':)}", True, False),
    "code a glob qualifier runs in a nested parameter": ("echo ${${zz:-q1(e:'git commit -m x':)}}", True, False),
    "a value ${~name} reads as a glob": ("y='q*(e:git commit -m x:)'; echo ${~y}", True, False),
    "a value $~name reads as a glob": ("y='q*(e:git commit -m x:)'; echo $~y", True, False),
    "values read as globs after setopt": ("setopt GLOB_SUBST; y='q*(e:git commit -m x:)'; echo $y", True, False),
    "values read as globs after set -o": ("set -o globsubst; y='q*(e:git commit -m x:)'; echo $y", True, False),
    "values read as globs in a zsh started so": ("zsh -o globsubst -c 'echo hi'", True, False),
    "the flags of a parameter are no glob": ("echo ${(L)zz}; git commit -m x", False, True),
    "a value in double quotes is no glob": ('echo "${zz:-q*(e:x:)}"; git commit -m x', False, True),
    "a subshell after time and !": ("time ! (git commit -m x)", False, True),
    "a subshell after time and coproc": ("time coproc (git commit -m x)", False, True),
    "a subshell after repeat": ("repeat 1 (git commit -m x)", False, True),
    "nested glob groups are each read once": ("echo " + "q(x|$(echo " * 16 + "x" + "))" * 16, False, False),
    "zsh's body in braces after an if test": ("if [[ -n x ]] { git commit -m x }", False, True),
    "zsh's body after an if test": ("if [[ -n x ]] git commit -m x", False, True),
    "zsh's body after an if group": ("if { true } git commit -m x", False, True),
    "zsh's body in braces after an if group": ("if { true } { git commit -m x }", False, True),
    "zsh's body in braces after elif": ("if [[ -z x ]] { : } elif [[ -n x ]] { git commit -m x }", False, True),
    "zsh's else body in braces": ("if [[ -z x ]] { : } else { git commit -m x }", False, True),
    "zsh's then after an if test": ("if [[ -n x ]] then git commit -m x; fi", False, True),
    "zsh's body in braces after a while test": ("while [[ -n x ]] { git commit -m x; break }", False, True),
    "zsh's body in braces after an until test": ("until [[ -z x ]] { git commit -m x; break }", False, True),
    "zsh's do after a while test": ("while [[ -n x ]] do git commit -m x; break; done", False, True),
    "zsh's body after the math of for": ("for ((i = 0; i < 1; i++)) git commit -m x", False, True),
    "zsh's body in braces after the math of for": ("for ((i = 0; i < 1; i++)) { git commit -m x }", False, True),
    "do right after the math of for": ("for ((i = 0; i < 1; i++)) do git commit -m x; done", False, True),
    "zsh's always after a group": ("{ true } always { git commit -m x }", False, True),
    "zsh's case in braces": ("case x { (x) git commit -m x ;; }", False, True),
    "zsh's case in braces inside a case": ("case x in (x) case y { (y) git commit -m x ;; } ;; esac", False, True),
    "zsh's repeat with a command": ("repeat 1 git commit -m x", False, True),
    "zsh's repeat with a group": ("repeat 1 { git commit -m x }", False, True),
    "zsh's repeat with do": ("repeat 1 do git commit -m x; done", False, True),
    "zsh's repeat twice": ("repeat 2 repeat 1 git commit -m x", False, True),
    "zsh's repeat after time": ("time repeat 1 git commit -m x", False, True),
    "zsh's repeat after !": ("! repeat 1 git commit -m x", False, True),
    "a case after time": ("time case x in (x) git commit -m x ;; esac", False, True),
    "zsh's - before a command": ("- git commit -m x", False, True),
    "zsh's - after exec": ("exec - git commit -m x", False, True),
    "zsh's - after nocorrect": ("nocorrect - git commit -m x", False, True),
    "a quoted brace is an argument": ("echo '}' git commit -m x", False, False),
    "repeat as an argument": ("echo repeat 1 git commit -m x", False, False),
    "a } after other words is a word to bash's eval": ('eval "echo" } "; git commit -m x"', False, True),
    "a group inside zsh's case in braces closes only itself": (
        "time case x in (x) case y { (y) { :; } ;; }; git commit -m x ;; esac",
        False,
        True,
    ),
    "a function named always": ('always() { git "$1"; }; "always" status; always commit', False, True),
    "zsh's always after a group starting a command": ("{ true; } always { git commit -m x; }", False, True),
    "a bash function named repeat": ('repeat() { "$@"; }; repeat git commit -m x', False, True),
    "a substitution in the count of zsh's repeat": ("repeat $(git commit -m x) true", True, True),
    "zsh's body after a timed if test": ("time if [[ -n x ]] git commit -m x", False, True),
    "zsh's body in braces after a timed while test": ("time while [[ -n x ]] { git commit -m x; break }", False, True),
    "a redirection after a closed test": ("[[ -n x ]] 2>/dev/null && echo git commit -m x", False, False),
}

WRITTEN_FILE_CASES: dict[str, tuple[str, list[str]]] = {
    "sed without -i": ("sed 's/A/B/' f", []),
    "sed -i with an empty suffix": ("sed -i '' 's/A/B/' f", ["f"]),
    "sed -i without a suffix": ("sed -i 's/A/B/' f", ["f"]),
    "sed -i with an attached suffix": ("sed -i.bak 's/A/B/' f", ["f"]),
    "sed -i with a separate dot suffix": ("sed -i .bak 's/A/B/' f", ["f"]),
    "sed -i with two -e scripts after an empty suffix": ("sed -i '' -e 's/A/B/' -e 's/C/D/' f g", ["f", "g"]),
    "macOS sed reads everything after its script as files": (
        "sed -i -e 's/A/B/' -e 's/C/D/' f g",
        ["-e", "s/C/D/", "f", "g"],
    ),
    "GNU sed reads -i after the script": ("sed 's/A/B/' -i f", ["f"]),
    "sed -e before -i with an empty suffix": ("sed -e 's/A/B/' -i '' f", ["f"]),
    "sed -i with an attached -e script": ("sed -i -e's/A/B/' f", ["f"]),
    "sed -i with --expression=": ("sed -i --expression='s/A/B/' f", ["f"]),
    "sed -i with --expression and a value": ("sed -i --expression 's/A/B/' f", ["f"]),
    "sed -i with a script file": ("sed -i -f edits.sed f", ["f"]),
    "sed -i with --file=": ("sed -i --file=edits.sed f", ["f"]),
    "sed -n then -i": ("sed -n -i 's/A/B/p' f", ["f"]),
    "sed -E then -i with an empty suffix": ("sed -E -i '' 's/A/B/' f", ["f"]),
    "sed clustered -ni": ("sed -ni 's/A/B/p' f", ["f"]),
    "sed clustered -Ei with an empty suffix": ("sed -Ei '' 's/A/B/' f", ["f"]),
    "sed -ie takes e as the suffix": ("sed -ie 's/A/B/' f", ["f"]),
    "sed --in-place": ("sed --in-place 's/A/B/' f", ["f"]),
    "sed --in-place=": ("sed --in-place=.bak 's/A/B/' f", ["f"]),
    "sed operands after --": ("sed -i 's/A/B/' -- -odd.md", ["-odd.md"]),
    "sed -i with a one-letter GNU script": ("sed -i p README.md", ["README.md"]),
    "sed -i with an empty suffix before -e": ("sed -i '' -e 's/A/B/' f", ["f"]),
    "gsed is sed": ("gsed -i 's/A/B/' f", ["f"]),
    "macOS sed -I with an empty suffix": ("sed -I '' 's/A/B/' f", ["f"]),
    "macOS sed -I with a separate suffix": ("sed -I .bak 's/A/B/' f", ["f"]),
    "macOS sed -I with an attached suffix": ("sed -I.bak 's/A/B/' f", ["f"]),
    "macOS sed clustered -EI": ("sed -EI '' 's/A/B/' f", ["f"]),
    "macOS sed -I before -e": ("sed -I '' -e 's/A/B/' f g", ["f", "g"]),
    "macOS sed -I takes the script as its suffix, GNU sed has no -I": ("sed -I 's/A/B/' f", []),
    "GNU sed -l takes a separate value": ("sed -l 5 -i 's/A/B/' f", ["f"]),
    "GNU sed -l takes an attached value": ("sed -l5 -i 's/A/B/' f", ["f"]),
    "GNU sed abbreviates --in-place": ("sed --in=.bak 's/A/B/' f", ["f"]),
    "GNU sed abbreviates --expression": ("sed --expr 's/A/B/' --in-pl f", ["f"]),
    "sed -f with an attached file name i is not in place": ("sed -fi edits.sed f", []),
    "perl -pi -e": ("perl -pi -e 's/A/B/' f", ["f"]),
    "perl -i -pe with two files": ("perl -i -pe 's/A/B/' f g", ["f", "g"]),
    "perl -pi with an attached suffix": ("perl -pi.bak -e 's/A/B/' f", ["f"]),
    "perl with two -e": ("perl -pi -e 's/A/B/' -e 's/C/D/' f", ["f"]),
    "perl -E": ("perl -pi -E 's/A/B/' f", ["f"]),
    "perl with a program file": ("perl -pi edit.pl f", ["f"]),
    "perl with -M": ("perl -Mstrict -pi -e 's/A/B/' f", ["f"]),
    "perl with a separate -I directory": ("perl -I lib -pi -e 's/A/B/' f", ["f"]),
    "perl without -i": ("perl -ne 'print' f", []),
    "perl -i after digits in a cluster": ("perl -0777pi -e 's/A/B/' f", ["f"]),
    "perl -i after -l digits": ("perl -l0pi -e 's/A/B/' f", ["f"]),
    "tee": ("tee a b", ["a", "b"]),
    "redirection with an in-place edit": ("sed -i 's/A/B/' f > out", ["out", "f"]),
}


FIELD_CASES: dict[str, tuple[str, list[str]]] = {
    "an unquoted value splits at blanks": ('C="commit -m x"; git $C', ["git", "commit", "-m", "x"]),
    "the program comes from the split too": ('C="git commit"; $C -m x', ["git", "commit", "-m", "x"]),
    "a quoted value stays whole": ('C="a b"; echo "$C"', ["echo", "a b"]),
    "an unquoted word that comes out empty goes away": ('E=""; git $E status', ["git", "status"]),
    "a quoted empty word stays": ('E=""; git "$E" status', ["git", "", "status"]),
    "literal text joins the first and last fields": ('C="a b"; echo x$C.y', ["echo", "xa", "b.y"]),
    "env takes words of the form name=value as assignments": ('C="A=1 B=2"; env $C node', ["node"]),
    "zsh splits a value written $=name": ('C="commit -m x"; git $=C', ["git", "commit", "-m", "x"]),
    "zsh splits $=name inside double quotes too": ('C="commit -m x"; git "$=C"', ["git", "commit", "-m", "x"]),
    "zsh splits ${=name} as it splits $=name": ('C="commit -m x"; git "${=C}"', ["git", "commit", "-m", "x"]),
    "text after a glob's group stays in its word": ("echo q(x)y z", ["echo", "q${...}y", "z"]),
    "a word that starts with a glob group keeps the text joined to it": (
        "echo (a)b(c)d e",
        ["echo", "${...}b${...}d", "e"],
    ),
}
DYNAMIC_WORD_CASES: dict[str, tuple[str, bool]] = {
    "a copied variable the line does not set": ("F=$UNSET_WORD; echo $F", True),
    "a quoted copy": ('F="$UNSET_WORD"; echo $F', True),
    "a chain of copies": ("F=$UNSET_WORD; G=$F; echo $G", True),
    "an exported copy": ("export F=$UNSET_WORD; echo $F", True),
    "a loop over a substitution": ("for f in $(ls); do echo $f; done", True),
    "a variable read from input": ("read X; echo $X", True),
    "a copied substitution": ("F=$(date); G=$F; echo $G", True),
    "a literal placeholder": (f"echo '{DYNAMIC_PLACEHOLDER}'", False),
    "a variable the line sets": ("F=a; export F; echo $F", False),
    "each field of a split value keeps its own mark": ('C="a $(date)"; echo $C', False),
    "printf -v gives a name with no value its output": ("printf -v c '%s' status; git $c", False),
    "printf -v cannot change a readonly name": ("c=commit; readonly c; printf -v c '%s' status; git $c", True),
    "an alias the line defined may change how eval reads": (
        "c=commit; alias bad=')'; eval 'c=status; bad'; git $c",
        True,
    ),
    "a grammar option the line set may change how eval reads": (
        "c=commit; setopt no_short_loops; eval 'c=status'; git $c",
        True,
    ),
    "set -o with an option that only changes how commands run": (
        "c=commit; set -euo pipefail; eval 'c=status'; git $c",
        False,
    ),
    "zsh splits a value written $=name that the line does not set": ("git $=UNSET_WORD", True),
    "a doubled split mark is not read as one known split": ('C="commit -m x"; git $==C', True),
    "zsh splits with its marks before the flags": ('x="a b"; echo "${~(s: :)x}"', True),
    "zsh's Z flag splits as z does": ('x="a b"; echo "${(Z:n:)x}"', True),
    "a split value with a modifier is not read whole": ('C="a/commit"; git "$=C:t"', True),
    "a split value with a subscript is not read whole": ('C=(commit -m x); git $=C[1]', True),
    "zsh reads $^name and $~name with their flags as well": ('C="a b"; echo $^C $~C', True),
    "a dollar and an equals sign before no name stay text": ("echo $= x", False),
}
WRITE_PLACE_CASES: dict[str, tuple[str, list[str], str | None]] = {
    "pushd keeps PWD": ("pushd /tmp >/dev/null && echo x > $PWD/a", ["/tmp/a"], "/tmp"),
    "OLDPWD is the folder a cd left": ("cd /tmp && echo > $OLDPWD/a", [f"{OTHER_WORK_DIRECTORY}/a"], "/tmp"),
    "a PWD the line sets": ("PWD=/x; echo > $PWD/a", ["/x/a"], OTHER_WORK_DIRECTORY),
    "a cd in a subshell does not last": ("(cd /tmp); echo > a", ["a"], OTHER_WORK_DIRECTORY),
    "zsh runs the last part of a pipe in the shell": ("echo | cd /tmp; echo x > a", ["a"], "/tmp"),
    "a cd before a pipe does not last": ("cd /tmp | cat; echo x > a", ["a"], OTHER_WORK_DIRECTORY),
    "a variable set before a pipe does not last": ('X=/tmp | cat; echo > "$X/a"', ["$X/a"], OTHER_WORK_DIRECTORY),
    "watch runs its command in another process": ('watch -n1 "X=/tmp"; echo > "$X/a"', ["$X/a"], OTHER_WORK_DIRECTORY),
    "a temporary file": ('echo x > "$(mktemp)"', [f"{TEMP_FOLDER}/{DYNAMIC_PLACEHOLDER}"], OTHER_WORK_DIRECTORY),
    "a temporary folder kept in a variable": (
        't=$(mktemp -d); echo x > "$t/y"',
        [f"{TEMP_FOLDER}/{DYNAMIC_PLACEHOLDER}/y"],
        OTHER_WORK_DIRECTORY,
    ),
    "mktemp with a template of its own": ('echo x > "$(mktemp out.XXXX)"', [DYNAMIC_PLACEHOLDER], OTHER_WORK_DIRECTORY),
    "an outer redirection after a cd inside bash -c": (
        "bash -c 'cd /etc && ls' > out.log",
        [f"{OTHER_WORK_DIRECTORY}/out.log"],
        "/etc",
    ),
}
POSITIONAL_CASES: dict[str, tuple[str, list[list[str]]]] = {
    'a function\'s words fill $1 and "$@"': (
        'f() { git "$1" "$@"; }; f push origin',
        [["git", "push", "push", "origin"]],
    ),
    '"$@" without words gives no word': ('f() { git "$@"; }; f', [["git"]]),
    'an empty word in "$@" stays a word': ("f() { git \"$@\" end; }; f ''", [["git", "", "end"]]),
    '${1+"$@"} passes the words on': ("f() { git ${1+\"$@\"}; }; f a 'b c'", [["git", "a", "b c"]]),
    "$# counts the words": ('f() { git "$#"; }; f a b', [["git", "2"]]),
    '"$*" joins the words': ('f() { git "$*"; }; f a b', [["git", "a b"]]),
    "unquoted $@ splits each word": ("f() { git $@; }; f 'a b' c", [["git", "a", "b", "c"]]),
    "a number past the words is empty": ('f() { git x"$3"; }; f a', [["git", "x"]]),
    "a quoted command name still finds the function": ('run() { "$@"; }; run git push', [["git", "push"]]),
    "the function keyword": ('function g { git "$1"; }; g status', [["git", "status"]]),
    "braces inside the body": ('f() { if true; then { git "$1"; }; fi }; f push', [["git", "push"]]),
    "sh -c takes $0 before $1": ("sh -c 'git \"$1\"' name push", [["git", "push"]]),
    "sh -c without words": ("bash -c 'git \"$@\" x'", [["git", "x"]]),
    "set -e keeps the words": ('f() { set -euo pipefail; git "$1"; }; f push', [["git", "push"]]),
    "a gh shell alias gets the words after its name": (
        "gh alias set --shell co 'git checkout \"$1\"'; gh co main",
        [["git", "checkout", "main"]],
    ),
    "a git shell alias gets its words as $1 and after its text": (
        "git -c 'alias.p=!git push \"$1\"' p origin",
        [["git", "push", "origin", "origin"], ["git", "-c", 'alias.p=!git push "$1"', "p", "origin"]],
    ),
}
UNKNOWN_POSITIONAL_CASES: dict[str, str] = {
    "the top of the line": 'git "$1"',
    "after shift": 'f() { shift; git "$1"; }; f a push',
    "after set --": 'f() { set -- x; git "$1"; }; f push',
    "words find -exec adds": "find . -exec sh -c 'git \"$1\"' _ {} \\;",
    "words xargs adds": "echo a | xargs sh -c 'git \"$1\"' _",
    "a function nothing calls": 'f() { git "$1"; }',
    "a split word moves the words after it": 'bash -c \'f() { git "$2"; }; v=$(printf "x commit"); f $v status\'',
    "a blank in a value splits it": 'v="x y"; f() { git "$2"; }; f $v commit',
    '"$@" joined to text gives a word even without words': 'g() { git "$2"; }; f() { g "$@""" commit; }; f',
    "a changed IFS splits where only the run knows": "bash -c 'f() { IFS=,; git $1; }; f commit,-m,x'",
    "a zsh argv element": 'f() { argv[1]=commit; git "$1"; }; f status',
    "a zsh argv list": 'f() { argv=(commit); git "$1"; }; f status',
    "a body that is not a brace group": 'f() { g() ( git "$1" ); g commit; }; f status',
}
EVERY_RUN_CASES: dict[str, tuple[str, list[list[str]]]] = {
    "a loop runs its body again with the words shift left": (
        'f() { for x in a b; do git "$1"; shift; done; }; f status commit',
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a loop runs its body again with the values it set": (
        'x=status; for i in 1 2; do git "$x"; x=commit; done',
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a while loop too": (
        'x=status; while true; do git "$x"; x=commit; done',
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "either branch of an if may have run": (
        'if true; then x=commit; else x=status; fi; git "$x"',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "any arm of a case may have run": (
        'case "$1" in s) x=commit;; c) x=status;; esac; git "$x"',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a function calling itself": (
        'f() { git "$1"; if [ "$1" = status ]; then f commit; fi; }; f status',
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a trap runs its text when set and again at the end": (
        "f() { git \"$1\"; }; f status; trap 'f commit' EXIT",
        [["git", "status"], ["git", "commit"], ["git", "commit"]],
    ),
    "a trap reads any value the line holds after setting it": (
        "x=status; trap 'git \"$x\"' EXIT; x=commit",
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a definition in a subshell ends with it": (
        'f() { git "$1"; }; f status; (f() { :; }); f commit',
        [["git", "status"], ["git", "commit"]],
    ),
    "a definition after || may not run": (
        'f() { git "$1"; }; f status; true || f() { :; }; f commit',
        [["git", "status"], ["git", "commit"]],
    ),
    "a case pattern is matched, not run": (
        'case "$1" in git|commit) git status;; *) git "$(git rev-parse HEAD)";; esac',
        [["git", "status"], ["git", "rev-parse", "HEAD"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a part after && runs only after the one before it": (
        'x=status && x=commit && git "$x"',
        [["git", "commit"]],
    ),
    "a part after || runs from the states where the list may have failed": (
        'x=status; true && x=commit || git "$x"',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "break leaves the rest of the round unread": (
        'f() { git "$1"; }; x=status; for i in a; do x=commit; break; x=status; done; f "$x"',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "continue leaves the rest of the round unread": (
        'f() { git "$1"; }; x=status; for i in a; do x=commit; continue; x=status; done; f "$x"',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "return leaves the rest of the body unread": (
        'f() { git "$1"; }; f status; g() { return; f() { :; }; }; g; f commit',
        [["git", "status"], ["git", "commit"]],
    ),
    "sh runs the last part of a pipe apart": (
        "sh -c 'f() { x=commit; : | x=status; git \"$x\"; }; f'",
        [["git", "commit"]],
    ),
    "zsh runs the last part of a pipe in its own shell": (
        "zsh -c 'f() { x=commit; : | x=status; git \"$x\"; }; f'",
        [["git", "status"]],
    ),
    "a definition in a pipe ends with it": (
        "sh -c 'f() { git \"$1\"; }; f status; : | f() { :; }; f commit'",
        [["git", "status"], ["git", "commit"]],
    ),
    "a braced group in a pipe ends with it": (
        'f() { git "$1"; }; f status; { f() { :; }; } | cat; f commit',
        [["git", "status"], ["git", "commit"]],
    ),
    "a trap may run after any later command": (
        'f() { git "$1"; }; x=status; trap \'f "$x"\' USR1; x=commit; kill -USR1 $$; x=status',
        [["git", "status"], ["git", DYNAMIC_PLACEHOLDER]],
    ),
    "an assignment before a call lasts while it runs": (
        'f() { git "$x"; }; g() { x=commit; f; }; x=status g',
        [["git", "commit"]],
    ),
    "a lowercase declaration changes how a value reads": (
        'f() { local -l x; x="$1"; git "$x"; }; f COMMIT',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a local value lasts while its function runs": (
        'f() { local x=commit; git "$x"; }; x=status; f; git "$x"',
        [["git", "commit"], ["git", "status"]],
    ),
    "local outside a function": ('x=status; local x=commit; git "$x"', [["git", DYNAMIC_PLACEHOLDER]]),
    "a value written in a declaration": ('declare x=commit; git "$x"', [["git", "commit"]]),
    "a declaration that changes how a value reads": ('typeset -i x=1; git "$x"', [["git", DYNAMIC_PLACEHOLDER]]),
    "export keeps the value it names": ('x=commit; export x; git "$x"', [["git", "commit"]]),
    "getopts keeps the words and hides what it sets": (
        'f() { getopts a o; git "$1" "$o"; }; f status',
        [["git", "status", DYNAMIC_PLACEHOLDER]],
    ),
    "a shift by the count getopts leaves forgets the words": (
        'f() { while getopts a o; do :; done; shift $((OPTIND-1)); git "$1"; }; f -a commit',
        [["git", DYNAMIC_PLACEHOLDER]],
    ),
    "a definition after then": (
        'f() { if true; then g() { git "$1"; }; fi; g commit; }; f status',
        [["git", "commit"]],
    ),
}
HEADER_LINE_BREAK_CASES: dict[str, tuple[str, str]] = {
    "in on the line after case": ('case "$1"\nin s) git status;; esac', 'case "$1" in s) git status;; esac'),
    "a comment before in": ('case "$1" # the folder\nin s) git status;; esac', 'case "$1" in s) git status;; esac'),
    "blank lines before in": ("case x\n\n  in x) git status;; esac", "case x in x) git status;; esac"),
    "in on the line after for": ('for x\nin status; do git "$x"; done', 'for x in status; do git "$x"; done'),
    "in on the line after select": (
        'select x\nin status; do git "$x"; break; done',
        'select x in status; do git "$x"; break; done',
    ),
}
CONDITIONAL_CASES: dict[str, tuple[str, list[str]]] = {
    "grouped tests run no command": ('[[ -n "$x" && ( . -ef / || -n "$x" ) ]] && git status', ["[[", "git"]),
    "a regular expression keeps its group and bar": ("if [[ $a =~ ^(d|e)$ ]]; then rm f; fi", ["[[", "rm"]),
    "a substitution inside still runs": ("[[ -n $(git rev-parse HEAD) ]]", ["git", "[["]),
    "a test may go over lines": ("[[ -n a &&\n -n b ]] && git status", ["[[", "git"]),
    "a test in a function body": (
        "f() {\n  if [[ -n $a && ( . -ef / ) ]]; then git status; fi\n}\nf",
        ["f", "[[", "git"],
    ),
    "a test no ]] closes is read word by word": ("[[ -n x && rm y", ["[[", "rm"]),
    "a ; inside a test is read word by word": ("[[ -n x ; rm y ]]", ["[[", "rm"]),
    "[[ after another word is a word": ("echo [[ x && rm y ]]", ["echo", "rm"]),
    "a line break after a test word": ("[[ -n a\n\n]] && git status", ["[[", "git"]),
    "a comment runs to the line's end, quotes in it included": (
        "[[ -n a # '\n]]\ngit push --force origin main\n# ' ]]",
        ["[[", "git"],
    ),
    "a # inside a word starts no comment": ("[[ $a == b#c ]] && git status", ["[[", "git"]),
    "a substitution in a parameter default still runs": ("[[ -n ${x:-$(git y)} ]]", ["git", "[["]),
    "a backtick substitution still runs": ("[[ -n `git y` ]]", ["git", "[["]),
    "a process substitution still runs": ("[[ -e <(git y) ]]", ["git", "[["]),
    "a line break while a here-document waits is read word by word": (
        "cat <<E && [[ -n a\n]]\nbody\nE\ngit push",
        ["cat", "[[", "git"],
    ),
}

ARITHMETIC_CASES: dict[str, tuple[str, list[str]]] = {
    "a substitution in an arithmetic expansion runs": (": $(( $(git y) + 1 ))", ["git", ":"]),
    "a substitution in an arithmetic command runs": ("(( $(git y) )) && git status", ["git", "git"]),
    "a backtick substitution in arithmetic runs": (": $(( `git y` ))", ["git", ":"]),
    "a substitution in quotes in arithmetic runs by both shells' rules": (
        ": $(( '$(git y)' ))",
        ["git", ":", "git", ":"],
    ),
    "a parameter default in arithmetic runs its substitution": (": $(( ${y:-$(git y)} ))", ["git", ":"]),
    "nested arithmetic runs its substitution": (": $(( $(( $(git y) )) ))", ["git", ":"]),
    "arithmetic inside double quotes runs its substitution": ('echo "$(( $(git y) ))"', ["git", "echo"]),
    "plain arithmetic runs nothing": ("echo $(( 1 + (2 * 3) )) && (( x = 1 )) && git status", ["echo", "git"]),
    "a command substitution that starts with a subshell": (": $((git y); git z)", ["git", "git", ":"]),
    "a subshell that starts with a subshell": ("((git y); git z)", ["git", "git"]),
    "a quoted parenthesis zsh closes as a subshell": (': $(( ")" )); git y', [")", ":", "git", ":", "git"]),
    "an opening parenthesis zsh reads as a command": ('(( "(" )); git y', ["(", "git", "git"]),
    "a quoted brace in a parameter default keeps the arithmetic closed": ('(( ${y:-"{"} )); git y; # }', ["git"]),
    "a quoted close bash skips and zsh reads": (": $(( '))$(git y)' ))", ["git", ":", "git", ":"]),
    "a quoted close in a parameter default": (": $(( ${y:-\"))\"} + '$(git y)' ))", ["git", ":", "git", ":"]),
    "a comment in a substitution in arithmetic": (": $(( $(true # ((\n) )); git y; # ))", ["true", ":", "git"]),
    "the old $[ ] form runs its substitutions": (": $[ '$(git y)' ]", ["git", ":", "git", ":"]),
    "brackets in $[ ] close in pairs": (": $[ 1 + [2] ] && git y", [":", "git"]),
    "an escaped substitution in arithmetic runs nothing": ("(( 1 + \\$(git y) )); ls", ["ls"]),
    "an escaped backtick in arithmetic runs nothing": ("(( 1 + \\`git y\\` )); ls", ["ls"]),
    "a backslash keeps ( from opening in bash but not in zsh": (
        ": $(( 1 \\( + 1 )); git y",
        ["1", ":", "git", ":", "git"],
    ),
}
PARAMETER_CASES: dict[str, tuple[str, list[str]]] = {
    "a quoted brace in a default": (': ${y:-"{"}; git y; # }', [":", "git"]),
    "a quoted closing brace in a default": (': ${y:-"}"}; git y', [":", "git"]),
    "a single-quoted closing brace": (": ${y:-'}'}; git y", [":", "git"]),
    "single quotes in double quotes, which zsh reads as plain": (": \"${y:-'}'}\"; git y", [":", "git", ":", "git"]),
    "a bare brace, which zsh counts and bash does not": (": ${y:-{}; git y", [":", ":", "git"]),
    "a substitution in a default runs": (": ${y:-$(git y)}", ["git", ":"]),
}
VALUE_REREAD_CASES: dict[str, tuple[str, list[str]]] = {
    "let reads its words as math": ("let 'a[$(git y)]=1'", ["git", "let"]),
    "let reads a double-quoted word as math": ('let "a[\\$(git y)]=1"', ["git", "let"]),
    "let reads a variable's value as math": ("x='a[$(git y)]'; let x", ["git", "let"]),
    "math reads a variable's value as math": ("x='a[$(git y)]'; : $((x))", ["git", ":"]),
    "math reads an expanded value as math": ("x='a[$(git y)]'; : $(( $x ))", ["git", ":"]),
    "an arithmetic command reads a value as math": ("x='a[$(git y)]'; (( x ))", ["git"]),
    "the old $[ ] form reads a value as math": ("x='a[$(git y)]'; : $[x]", ["git", ":"]),
    "math follows a chain of names": ("y='a[$(git y)]'; x=y; : $((x))", ["git", ":"]),
    "math leaves a plain substitution in a value as text": ("x='$(git y)'; : $((x))", [":"]),
    "math reads a nested subscript in a value": ("x='1+a[b[$(git y)]]'; : $((x))", ["git", ":"]),
    "math reads a backtick in a subscript": ("x='a[`git y`]'; : $((x))", ["git", ":"]),
    "math reads the known part of a partial value, and its unknown part runs code the hook cannot read": (
        'x="b[\\$(git y)]$unknown"; : $((x))',
        [":", "git", ":"],
    ),
    "an arithmetic command after if": ("x='a[$(git y)]'; if ((x)); then :; fi", ["git", ":"]),
    "an arithmetic command after while": ("x='a[$(git y)]'; while ((x)); do break; done", ["git", "break"]),
    "an arithmetic command after until": ("x='a[$(git y)]'; until ((x)); do break; done", ["git", "break"]),
    "an arithmetic command after elif": (
        "x='a[$(git y)]'; if false; then :; elif ((x)); then :; fi",
        ["false", ":", "git", ":"],
    ),
    "an arithmetic command after else": ("x='a[$(git y)]'; if false; then :; else ((x)); fi", ["false", ":", "git"]),
    "an arithmetic command after do": ("x='a[$(git y)]'; for i in 1; do ((x)); done", ["for", "git", "for", "git"]),
    "an arithmetic command in a group": ("x='a[$(git y)]'; { ((x)); }", ["git"]),
    "an arithmetic command after !": ("x='a[$(git y)]'; ! ((x))", ["git"]),
    "an arithmetic command after time": ("x='a[$(git y)]'; time ((x))", ["git"]),
    "a counting loop reads its math, again once its counter changes": (
        "x='a[$(git y)]'; for ((i=x; i<0; i++)); do :; done",
        ["git", "for", ":", "git", "for", ":"],
    ),
    "a -i declaration reads its value as math": ("declare -i x='a[$(git y)]'", ["git", "declare"]),
    "a later assignment to a -i variable is read as math": ("declare -i x; x='a[$(git y)]'", ["declare", "git"]),
    "appending to a -i variable is read as math": ("declare -i x=1; x+='a[$(git y)]'", ["declare", "git"]),
    "a local -i variable in a function": ("f(){ local -i x; x='a[$(git y)]'; }; f", ["f", "local", "git"]),
    "+i takes the math away": ("declare +i x; x='a[$(git y)]'", ["declare"]),
    "+i after -i takes the math away": ("declare -i x; declare +i x; x='a[$(git y)]'", ["declare", "declare"]),
    "-a keeps -i": ("declare -i n; declare -a n; n='b[$(git y)]'", ["declare", "declare", "git"]),
    "a loop reads its words into a -i variable as math": (
        "declare -i x; for x in 'a[$(git y)]'; do :; done",
        ["declare", "git", "for", ":"],
    ),
    "read gives a -i variable its input as math": (
        "declare -i x; read x <<< 'a[$(git y)]'",
        ["declare", "git", "read"],
    ),
    "read in a pipe gives a -i variable its input as math": (
        "declare -i n; printf '%s\\n' 'b[$(git y)]' | read -r n",
        ["declare", "printf", "git", "read"],
    ),
    "printf -v gives a -i variable its text as math": (
        "declare -i n; printf -v n %s 'b[$(git y)]'",
        ["declare", "git", "printf"],
    ),
    "printf -v gives a -i variable the text its format makes": (
        "declare -i n; printf -v n 'b[%s]' '$(git y)'",
        ["declare", "git", "printf"],
    ),
    "printf -v with its name joined gives a -i variable its text": (
        "declare -i n; printf -vn 'b[%s]' '$(git y)'",
        ["declare", "git", "printf"],
    ),
    "printf -v before -- gives a -i variable its text": (
        "declare -i n; printf -v n -- 'b[%s]' '$(git y)'",
        ["declare", "git", "printf"],
    ),
    "printf -v gives an element of a -i array its text": (
        "declare -ia a; printf -v 'a[1]' 'b[%s]' '$(git y)'",
        ["declare", "git", "printf"],
    ),
    "read gives an element of a -i array its input": (
        "declare -ia a; read 'a[1]' <<< 'b[$(git y)]'",
        ["declare", "git", "read"],
    ),
    "print -v gives a -i variable its words as math": (
        "typeset -i n; print -v n 'b[$(git y)]'",
        ["typeset", "git", "print"],
    ),
    "print -v -f gives a -i variable the text its format makes": (
        "typeset -i n; print -v n -f 'b[%s]' '$(git y)'",
        ["typeset", "git", "print"],
    ),
    "print -nv gives a -i variable its words": ("typeset -i n; print -nv n 'b[$(git y)]'", ["typeset", "git", "print"]),
    "print -v gives a variable without -i no math": ("print -v n 'b[$(git y)]'", ["print"]),
    "export sets a -i variable as math": ("declare -i n; export n='b[$(git y)]'", ["declare", "git", "export"]),
    "readonly sets a -i variable as math": ("declare -i n; readonly n='b[$(git y)]'", ["declare", "git", "readonly"]),
    "declare sets a -i variable as math": ("declare -i n; declare n='b[$(git y)]'", ["declare", "git", "declare"]),
    "local sets a -i variable as math": (
        "f(){ local -i n; local n='b[$(git y)]'; }; f",
        ["f", "local", "git", "local"],
    ),
    "assignments in one command are read in order": ("declare -i n; x='b[$(git y)]' n=x", ["declare", "git"]),
    "[[ ]] reads compared numbers as math": ("[[ 'a[$(git y)]' -eq 0 ]]", ["git", "[["]),
    "[[ ]] reads an expanded number as math": ("x='a[$(git y)]'; [[ $x -eq 0 ]]", ["git", "[["]),
    "[[ ]] reads a compared name as math": ("x='a[$(git y)]'; [[ x -eq 0 ]]", ["git", "[["]),
    "[[ ]] reads the numbers of each comparison": ("x='b[$(git y)]'; [[ 1 -eq 1 && x -eq 0 ]]", ["git", "[["]),
    "[[ ]] reads no math in a string comparison beside one": ("x='b[$(git y)]'; [[ 1 -eq 1 && x == x ]]", ["[["]),
    "[ ] compares numbers without math": ("x='a[$(git y)]'; [ \"$x\" -eq 0 ]", ["["]),
    "test compares numbers without math": ("test 'a[$(git y)]' -eq 0", ["test"]),
    "an element assignment reads its subscript as math": ("a['$(git y)']=1", ["git"]),
    "an element assignment reads a name in its subscript": ("x='b[$(git y)]'; a[x]=2", ["git"]),
    "a second element assignment reads its subscript": ("x='b[$(git y)]'; a[0]=0 a[x]=1", ["git"]),
    "an element of an undeclared array reads its subscript": ("x='b[$(git y)]'; m[x]=1", ["git"]),
    "math reads an element's value": ("a[0]='b[$(git y)]'; : $((a[0]))", ["git", "git", ":"]),
    "an element of a -i array is read as math": (
        "declare -ia a; a[0]='b[$(git y)]'",
        ["declare", "git", "git"],
    ),
    "an element read reads its subscript as math": ("x='b[$(git y)]'; : ${a[x]}", ["git", ":"]),
    "an offset is read as math": ("x='b[$(git y)]'; s=hello; : ${s:x}", ["git", ":"]),
    "a length is read as math": ("x='a[$(git y)]'; s=abc; : ${s:0:x}", ["git", ":"]),
    "an indirect name reads its subscript": ("x='a[$(git y)]'; : ${!x}", ["git", ":"]),
    "an indirect name with a default reads its subscript": ("x='a[$(git y)]'; : ${!x:-z}", ["git", ":"]),
    "a list offset is read as math": ("x='a[$(git y)]'; arr=(zero one); : ${arr[@]:x}", ["git", ":"]),
    "a subscript inside a subscript is read as math": (
        "x='a[$(git y)]'; arr=(0 1); : ${arr[arr[0]+x]}",
        ["git", ":"],
    ),
    "a word list offset is read as math": ("x='a[$(git y)]'; set -- 1 2; : ${@:x}", ["set", "git", ":"]),
    "a joined word list offset is read as math": ("x='a[$(git y)]'; set -- 1 2; : ${*:x}", ["set", "git", ":"]),
    "a word's offset is read as math": ("x='a[$(git y)]'; set -- abc; : ${1:x}", ["set", "git", ":"]),
    "zsh's e flag reads a value again": ("x='$(git y)'; : ${(e)x}", ["git", ":"]),
    "zsh's e flag reads a nested value again": ("x='$(git y)'; : ${(e)${x}}", ["git", ":"]),
    "zsh's Qe flags read a quoted value again": ("x='\\$(git y)'; : ${(Qe)x}", ["git", ":"]),
    "zsh's e flag reads an element value again, and the array's own value the hook cannot read": (
        "typeset -A a; a[key]='$(git y)'; : ${(e)a[key]}",
        ["typeset", ":", "git", ":"],
    ),
    "math in a here-document reads a value as math": ("x='a[$(git y)]'; cat <<EOF\n$((x))\nEOF", ["git", "cat"]),
    "a here-document is read before its command sets the value": (
        "x='b[$(git y)]'\nread -r x <<EOF\n$((x))\nEOF",
        ["git", "read"],
    ),
    "math in a here-string reads a value as math": ("x='a[$(git y)]'; cat <<< $((x))", ["git", "cat"]),
    "an alias's last command reads its math": (
        "alias arith=': $((x))'\nx='b[$(git y)]'\narith",
        ["alias", ":", "arith", "git", ":"],
    ),
    "math reads the last word before": (": 'b[$(git y)]'; : $((_))", [":", "git", ":"]),
    "let reads the last word before": (": 'b[$(git y)]'; let _", [":", "git", "let"]),
    "a name math assigns is not read": ("x='b[$(git y)]'; ((x=0))", []),
    "a name in a substitution in math is not read": ("x='b[$(git y)]'; : $(( $(printf 1 x) ))", ["printf", ":"]),
    "printf -v sets a subscripted name": ("printf -v 'a[$(git y)]' %s 1", ["git", "printf"]),
    "print -v sets a subscripted name": ("print -v 'a[$(git y)]' x", ["git", "print"]),
    "read sets a subscripted name": ("read 'a[$(git y)]' <<< 1", ["git", "read"]),
    "read -n reads a subscripted word": ("read -n 'a[$(git y)]' y <<< 1", ["git", "read"]),
    "declare sets a subscripted name": ("declare 'a[$(git y)]=1'", ["git", "declare"]),
    "local sets a subscripted name": ("f(){ local 'a[$(git y)]=1'; }; f", ["f", "git", "local"]),
    "export sets a subscripted name": ("export 'a[$(git y)]=1'", ["git", "export"]),
    "getopts sets a subscripted name": ("getopts a 'a[$(git y)]' -a", ["git", "getopts"]),
    "[[ -v ]] tests a subscripted name": ("[[ -v 'a[$(git y)]' ]]", ["git", "[["]),
    "[ -v ] tests a subscripted name": ("[ -v 'a[$(git y)]' ]", ["git", "["]),
    "mapfile leaves its name as written": ("mapfile 'a[$(git y)]' <<< 1", ["mapfile"]),
    "readonly leaves its name as written": ("readonly 'a[$(git y)]=1'", ["readonly"]),
    "unset expands a subscripted name": ("unset 'a[$(git y)]'", ["git", "unset"]),
    "zsh's exit reads its number as math": ("( exit 'a[$(git y)]' )", ["git", "exit"]),
    "zsh's shift reads its number as math": ("x='a[$(git y)]'; f(){ shift \"$x\"; }; f 1 2", ["f", "git", "shift"]),
    "zsh's printf %d reads its number as math": ("printf '%d' 'a[$(git y)]'", ["git", "printf"]),
    "kill reads its signal without math": ("kill -s 0 'a[$(git y)]'", ["kill"]),
    "a known number runs nothing": ("n=3; echo $((n+1))", ["echo"]),
    "a number known only when the line runs adds nothing": (
        "n=$(wc -l < README.md); echo $((n+1))",
        ["wc", "echo"],
    ),
    "a value not read as math runs nothing": ("x='a[$(git y)]'; echo \"$x\"", ["echo"]),
    "a string comparison runs nothing": ("x='a[$(git y)]'; [[ $x == 0 ]]", ["[["]),
    "zsh reads a prefix assignment to a -i variable as math": (
        "declare -i x; x='a[$(git y)]' true",
        ["declare", "git", "true"],
    ),
    "zsh's integer reads a value as math": ("integer x='a[$(git y)]'", ["git", "integer"]),
    "zsh's integer reads a later value as math": ("integer x; x='a[$(git y)]'", ["integer", "git"]),
    "zsh's integer reads the value a name holds as math": ("x='a[$(git y)]'; integer x", ["git", "integer"]),
    "zsh's typeset -i reads the value a name holds as math": ("x='a[$(git y)]'; typeset -i x", ["git", "typeset"]),
    "zsh's typeset -F reads the value a name holds as math": ("x='a[$(git y)]'; typeset -F x", ["git", "typeset"]),
    "zsh's float reads a later value as math": ("float x; x='a[$(git y)]'", ["float", "git"]),
    "zsh's typeset -E reads a value as math": ("typeset -E x='a[$(git y)]'", ["git", "typeset"]),
    "zsh's export -i reads a value as math": ("export -i n='a[$(git y)]'", ["git", "export"]),
    "zsh's readonly -i reads a value as math": ("readonly -i n='a[$(git y)]'", ["git", "readonly"]),
    "zsh's declare -F reads a value as math": ("declare -F x='a[$(git y)]'", ["git", "declare"]),
    "declare -p shows a value without reading it": ("x='a[$(git y)]'; declare -p x", ["declare"]),
    "declare -p names a value it does not set": ("x='b[$(git y)]'; declare -p x=0; : $((x))", ["declare", "git", ":"]),
    "declare -f names a value it does not set": ("x='b[$(git y)]'; declare -f x=0; : $((x))", ["declare", "git", ":"]),
    "printf -v gives a -i variable only its output": (
        "x='b[$(git y)]'; typeset -F n; printf -v n 0 x=0; : $((x))",
        ["typeset", "printf", "git", ":"],
    ),
    "print -v -f gives a -i variable only its output": (
        "x='b[$(git y)]'; integer n; print -v n -f 0 x=0; : $((x))",
        ["integer", "print", "git", ":"],
    ),
    "a name that zsh's -F sets through a held value may keep its value": (
        "y='b[$(git y)]'; x='y=0'; declare -F x; : $((y))",
        ["declare", "git", ":"],
    ),
    "a name a prefix assignment's math sets may keep its value": (
        "y='b[$(git y)]'; declare -i n; n='y=0' true; : $((y))",
        ["declare", "true", "git", ":"],
    ),
    "zsh reads a prefix assignment with the values those before it give": (
        "declare -i n; x='b[$(git y)]' n=x true",
        ["declare", "git", "true"],
    ),
    "zsh reads each prefix assignment to a -i variable": (
        "declare -i n; n='b[$(git y)]' n=1 true",
        ["declare", "git", "true"],
    ),
    "zsh's +i leaves -F in place": ("typeset -F n; typeset +i n; n='b[$(git y)]'", ["typeset", "typeset", "git"]),
    "zsh gives -i after +i in one declaration": ("typeset +i -i n='b[$(git y)]'", ["git", "typeset"]),
    "+F takes -F away": ("typeset -F n; typeset +F n; n='b[$(git y)]'", ["typeset", "typeset"]),
    "-i then +i in one declaration gives no math": ("typeset -i +i n='b[$(git y)]'", ["typeset"]),
    "an array value zsh's -F reads as math may keep a name it sets": (
        "typeset -F a; y='b[$(git y)]'; a=('y=0'); : $((y))",
        ["typeset", "git", ":"],
    ),
    "an element value zsh's -F reads as math may keep a name it sets": (
        "typeset -F a; y='b[$(git y)]'; a[1]='y=0'; : $((y))",
        ["typeset", "git", ":"],
    ),
    "a declaration reads a value for an element of a -i array as math": (
        "typeset -ia a; typeset 'a[1]=b[$(git y)]'",
        ["typeset", "git", "typeset"],
    ),
    "a declaration gives -i to the array of the element it sets": (
        "typeset -i 'a[1]=0'; a[1]='b[$(git y)]'",
        ["typeset", "git", "git"],
    ),
    "math reads an element printf -v set": (
        "printf -v 'a[1]' '%s' 'b[$(git y)]'; declare -i n='a[1]'",
        ["printf", "git", "declare"],
    ),
    "math reads an element print -v set": (
        "print -v 'a[1]' 'b[$(git y)]'; declare -i n='a[1]'",
        ["print", "git", "declare"],
    ),
    "read without a name gives REPLY its input": (
        "declare -i REPLY; printf '%s\\n' 'b[$(git y)]' | read",
        ["declare", "printf", "git", "read"],
    ),
    "read drops a backslash before it gives its input": (
        "declare -i n; printf '%s\\n' 'b[\\$(git y)]' | read n",
        ["declare", "printf", "git", "read"],
    ),
    "read drops a backslash before it gives an element its input": (
        "declare -ia a; printf '%s\\n' 'b[\\$(git y)]' | read 'a[1]'",
        ["declare", "printf", "git", "read"],
    ),
    "zsh reads an unbraced subscript as math": ("x='a[$(git y)]'; echo $y[$x]", ["git", "echo"]),
    "zsh runs a quoted substitution in an unbraced subscript": ("echo $y['a[$(git y)]']", ["git", "echo"]),
    "zsh's l flag reads its width as math": ("x='a[$(git y)]'; echo ${(l:$x:)y}", ["git", "echo"]),
    "a special variable zsh reads as math": ("SECONDS='a[$(git y)]'", ["git"]),
    "a special variable of the line editor zsh reads as math": ("ZLE_RPROMPT_INDENT='a[$(git y)]'", ["git"]),
    "zsh's # flag reads a value as math": ("x='a[$(git y)]'; echo ${(#)x}", ["git", "echo"]),
    "zsh's P flag reads a value as a name with a subscript": ("x='a[$(git y)]'; echo ${(P)x}", ["git", "echo"]),
    "zsh's -t in [[ ]] reads its operand as math": ("x='a[$(git y)]'; [[ -t $x ]]", ["git", "[["]),
    "zsh's -t in [ ] reads its operand as math": ("x='a[$(git y)]'; [ -t \"$x\" ]", ["git", "["]),
    "zsh's -t in test reads a value the hook splits as one": ("x='a[$(git y)]'; test -t $x", ["git", "test"]),
    "-t with nothing after it reads no math": ("[ -t ] && [[ -t ]]", ["[", "[["]),
    "a value naming itself is read once": ("x=y; y=x; : $((x))", [":"]),
    "an = inside a declared subscript stays in it": ("declare 'a[$(echo x=1; git y)]=1'", ["echo", "git", "declare"]),
    "an = inside a read subscript stays in it": ("read 'a[$(echo x=1; git y)]' <<< 1", ["echo", "git", "read"]),
    "zsh reads a subscript in a glob's qualifiers as math": (
        "x='a[$(git y)]'; echo *(om[x])",
        ["om[x]", "git", "echo"],
    ),
    "a glob's qualifiers run their substitutions": (
        "echo *([$(git y)])",
        ["git", "([$(git y)])", "[${...}]", "echo"],
    ),
}
NUMBER_VALUE_CASES: dict[str, tuple[str, bool]] = {
    "cat's output that math reads by name": ("x=$(cat f); echo $((x))", True),
    "cat's output placed in math": ("x=$(cat f); echo $(($x))", True),
    "cat's output that [[ compares as a number": ("x=$(cat f); [[ $x -gt 1 ]]", True),
    "cat's output as a subscript": ("x=$(cat f); a=(1 2); echo ${a[$x]}", True),
    "cat's output as an offset": ("x=$(cat f); s=abc; echo ${s:$x}", True),
    "cat's output given to a -i variable": ("x=$(cat f); declare -i y; y=$x", True),
    "a line read from a file that math reads": ("read x < f; echo $((x))", True),
    "a name that names cat's output": ("x=$(cat f); y=x; echo $((y))", True),
    "cat's output after a base": ("x=$(cat f); echo $((10#$x))", True),
    "printf -v giving cat's output": ("printf -v x '%s' \"$(cat f)\"; echo $((x))", True),
    "let reading cat's output": ("x=$(cat f); let y=x+1", True),
    "a variable from the environment": ("echo $((SOMEVAR))", False),
    "not trusted: line numbers grep -n and cut give": (
        'f=a.md; n=$(grep -n X $f | head -1 | cut -d: -f1); sed -n "$((n-3)),$((n+5))p" $f',
        True,
    ),
    "not trusted: byte offsets grep -b gives a loop": (
        "for off in $(grep -a -b -o -F 'x' a | cut -d: -f1 | head -3); do echo $((off-5)); done",
        True,
    ),
    "a math result": ("n=$((3+4)); echo $((n*2))", False),
    "special parameters that hold numbers": ("echo $(($# + $? + RANDOM))", False),
    "a loop over seq": ("for i in $(seq 1 5); do echo $((i+1)); done", False),
    "a count wc gives": ("n=$(wc -l < a); echo $((n+1))", False),
    "a number written in the line": ("n=5; echo $((n+1))", False),
    "a name math sets": ("(( p = 0 )); echo $((p+1))", False),
    "a trim of texts the line gives": ('for s in "a.ts:94" "b.ts:3"; do l=${s##*:}; echo $((l+4)); done', False),
    "a match group of digits": (
        'line=$(cat f); if [[ $line =~ ^v([0-9]{1,3}\\.[0-9]{1,3})$ ]]; then R=${BASH_REMATCH[1]}; IFS=. read -r -a m <<< "$R"; echo $((10#${m[0]:-0})); fi',
        False,
    ),
    "a version read from a match group of digits": (
        'plist_version() { REPLY=; while IFS= read -r line; do if [[ $line =~ ^[[:space:]]*\\<string\\>([0-9]{1,3}\\.[0-9]{1,3}(\\.[0-9]{1,3})?)\\</string\\>[[:space:]]*$ ]]; then REPLY=${BASH_REMATCH[1]}; return 0; fi; done < "$1"; return 1; }; plist_version a.plist; IFS=. read -r -a minimum <<< "$REPLY"; for index in 0 1 2; do required=$((10#${minimum[$index]:-0})); echo $required; done',
        False,
    ),
    "a match group of any text": ("line=$(cat f); [[ $line =~ (.*) ]]; echo $((BASH_REMATCH[1]))", True),
    "zsh's shift reading cat's output": ("x=$(cat f); shift $x", True),
    "zsh's printf %d reading cat's output": ('x=$(cat f); printf "%d" "$x"', True),
    "OPTIND given cat's output": ("x=$(cat f); OPTIND=$x", True),
    "zsh's return reading cat's output": ('f() { return $1; }; f "$(cat a)"', True),
    "zsh's read -t reading cat's output": ('x=$(cat f); read -t "$x" y', True),
    "zsh's typeset -F reading cat's output": ("x=$(cat f); typeset -F y=$x", True),
    "zsh's integer reading cat's output": ("x=$(cat f); integer y=$x", True),
    "zsh's exit reading cat's output": ("x=$(cat f); exit $x", True),
    "sed's output": ("x=$(sed s/a/b/ f); echo $((x))", True),
    "grep -n output with file names": ("x=$(grep -n X a b | cut -d: -f1); echo $((x))", True),
    "a default that is cat's output": ("x=$(cat f); n=5; echo $((${n:-$x}))", True),
    "shift reading a count": ("n=$(wc -l < a); shift $n", False),
    "printf %d showing a count": ('printf "%d\\n" "$(wc -l < a)"', False),
    "seconds date gives": ("s=$(date +%s); echo $((s+60))", False),
    "not trusted: a count grep -c gives": ("n=$(grep -c X < a); [[ $n -gt 0 ]] && echo yes", True),
    "not trusted: a count grep -c gives for a file, which Claude Code's grep gives per file for a folder": (
        "n=$(grep -c X a); [[ $n -gt 0 ]] && echo yes",
        True,
    ),
    "not trusted: a count grep -c gives reading a pipe": ("n=$(cat f | grep -c X); echo $((n))", True),
    "a length": ("s=$(cat f); echo $(( ${#s} + 1 ))", False),
    "numbers grep -o picks by a pattern that may match other text": (
        'n=$(grep -o "[0-9]*" a | sort -n | tail -1); echo $((n+1))',
        True,
    ),
    "not trusted: digits tr -cd keeps": ("n=$(cat a | tr -cd 0-9); echo $((n+1))", True),
    "not trusted: grep named by its system path": (
        'A=a.bin; OFF=$(LC_ALL=C /usr/bin/grep -a -b -o dev "$A" | head -1 | cut -d: -f1); echo $((OFF-700))',
        True,
    ),
    "not trusted: grep -e with a pattern a loop gives": (
        'for f in a b; do n=$(grep -n -F -e "$f" x.py | head -1 | cut -d: -f1); echo $((n+22)); done',
        True,
    ),
    "awk picking lines by a condition": (
        "for o in $(/usr/bin/grep -bo -F t a.js | cut -d: -f1 | awk '$1>237 && $1<255' | head -6); do echo $((o-300)); done",
        True,
    ),
    "not trusted: awk printing the field that holds the number": (
        "f=a.txt; n=$(grep -n X $f | awk -F: '$1>2900 && $1<3700{print $1; exit}'); sed -n \"$((n-5)),$((n+25))p\" $f",
        True,
    ),
    "not trusted: awk printing a sum it works out": ("n=$(cat a | awk '{print $1+$2}'); echo $((n))", True),
    "awk printing a field that holds text": ("n=$(grep -n X a | awk -F: '{print $2}'); echo $((n))", True),
    "grep from a folder other than the system's": ("n=$(/tmp/x/grep -c X a); echo $((n))", True),
    "awk changing a field": ("n=$(grep -n X a | awk '$1=5'); echo $((n))", True),
    "a file name given after cd and &&": (
        "cd /tmp && f=a.js; off=$(LC_ALL=C grep -obF 'x=' $f | head -1 | cut -d: -f1); tail -c +$((off-50)) $f",
        True,
    ),
    "a grep pattern a loop gives": (
        "for p in 'kind:x' 'Expl'; do off=$(LC_ALL=C grep -a -b -o -F \"$p\" app.asar | cut -d: -f1 | head -1); echo $((off-400)); done",
        True,
    ),
    "od with four bytes from dd and tr": (
        "hs=$(dd if=app.asar bs=1 skip=4 count=4 2>/dev/null | od -An -tu4 | tr -d ' '); base=$((8+hs)); echo $base",
        True,
    ),
    "od -N reading four bytes": ("hs=$(od -An -tu4 -N4 app.asar | tr -d ' '); echo $((hs+8))", True),
    "od -v -N reading four bytes": ("hs=$(od -v -An -tu4 -N4 app.asar | tr -d ' '); echo $((hs+8))", True),
    "od reading more than a line of bytes": (
        "hs=$(dd if=app.asar bs=1 count=64 | od -An -tu4); for i in $hs; do echo $((i)); done",
        True,
    ),
    "a grep pattern a loop gives that may be an option": (
        'for p in -H x; do off=$(grep -ob "$p" a b | cut -d: -f1); echo $((off)); done',
        True,
    ),
    "a cut delimiter only the run knows": ('true && d=:; n=$(grep -n X a | cut -d "$d" -f1); echo $((n))', True),
    "an unquoted cut delimiter only the run knows": (
        "true && d=:; n=$(grep -n X a | cut -d $d -f1); echo $((n))",
        True,
    ),
    "od -w with its own line width": (
        "hs=$(dd if=a bs=1 count=4 | od -An -tu1 -w1); for i in $hs; do echo $((i)); done",
        True,
    ),
    "tail -c cutting a line position's number off its line": (
        "x=$(grep -n X a | tail -c 20 | cut -d: -f1); echo $((x))",
        True,
    ),
    "head -c keeping a line position's number": ("x=$(grep -n X a | head -c 20 | cut -d: -f1); echo $((x))", True),
    "od -N with a superscript digit": ("x=$(od -An -tu1 -N² f); echo $((x))", True),
    "head -c with a superscript digit before od": ("x=$(head -c ² f | od -An -tu1); echo $((x))", True),
    "zsh's r flag padding to a width only the run knows": ("x=$(cat f); echo ${(r:$x:)y}", True),
    "zsh's I flag picking a match only the run knows": ("x=$(cat f); echo ${(I:$x:)y#a}", True),
    "zsh's l flag padding to a count": ("n=$(wc -l < a); echo ${(l:$n:)y}", False),
    "read -t with its time joined to the option": ('x=$(cat f); read -t"$x" y', True),
    "printf's * width reading cat's output": ('x=$(cat f); printf "%*d" "$x" 1', True),
    "printf's * width showing a count": ('n=$(wc -l < a); printf "%*d" "$n" 1', False),
    "tr -cd keeping letters as well": ("x=$(tr -cd 'a-z0-9' < f); echo $((x))", True),
    "od -w changing the line length": ("x=$(od -An -tu1 -N4 -w4 f); echo $((x))", True),
    "not trusted: od -v showing every line": ("x=$(od -An -v -tu1 f); echo $((x))", True),
    "not trusted: sed -e picking a line of numbers": ("x=$(seq 5 | sed -n -e 3p); echo $((x))", True),
    "sed picking a line of a file": ("x=$(sed -n 3p f); echo $((x))", True),
    "a count of a part's output and errors joined by |&": ("n=$(cat f |& wc -l); echo $((n))", False),
    "a count with its errors joined by 2>&1": ("n=$(wc -l < a 2>&1); echo $((n))", True),
    "a count with its errors joined to a descriptor only the run knows": (
        "e=1; n=$(wc -l < a 2>&$e); echo $((n))",
        True,
    ),
    "a count with its errors closed": ("n=$(wc -l < a 2>&-); echo $((n))", False),
    "a count with its errors sent to another descriptor": ("n=$(wc -l < a 2>&3); echo $((n))", False),
    "a value zsh's a modifier makes a path": ("x=1; y=${x:a}; echo $((2$y))", True),
    "a program zsh's command_not_found_handler may stand in for": (
        "command_not_found_handler() { echo c; }; n=$(nproc); echo $((n))",
        True,
    ),
    "a program bash's command_not_found_handle may stand in for": (
        "command_not_found_handle() { echo c; }; n=$(nproc); echo $((n))",
        True,
    ),
    "a count nproc gives": ("n=$(nproc); echo $((n))", False),
    "line numbers kept to their digits": (
        'f=a.md; n=$(grep -n X $f | head -1); n=${n%%[!0123456789]*}; sed -n "$((n-3)),$((n+5))p" $f',
        False,
    ),
    "leading digits kept inside math": ("n=$(cat f); echo $(( ${n%%[!0123456789]*} + 1 ))", False),
    "a digit range in the trim, which follows the locale": ("n=$(cat f); n=${n%%[!0-9]*}; echo $((n))", True),
    "a short trim that may leave a subscript": ("n=$(cat f); n=${n%[!0123456789]*}; echo $((n))", True),
    "a quoted trim pattern that matches only itself": ("n=$(cat f); n=${n%%'[!0123456789]*'}; echo $((n))", True),
    "not trusted: awk printing a field of numbers": ("n=$(seq 5 | awk '$1>2 {print $1; exit}'); echo $((n))", True),
    "awk with -F after its script, which awk reads as a file": ("n=$(seq 3 | awk '{print $1}' -F:); echo $((n))", True),
    "sed with an option after its script, which the Mac's sed reads as a file": (
        "n=$(seq 3 | sed 1p -n); echo $((n))",
        True,
    ),
    "tr with an option after its set, which the Mac's tr reads as a set": (
        "n=$(wc -l < f | tr 12 -cd); echo $((n))",
        True,
    ),
    "date with nanoseconds, which older BSD date may print as a letter": ("n=$(date +%N); echo $((n))", True),
    "date with a flag the Mac prints as a letter": ("n=$(date +%^d); echo $((n))", True),
    "date with a width the Mac prints as a letter": ("n=$(date +%3d); echo $((n))", True),
    "date with a flag both print as digits": ("n=$(date +%-d); echo $((n))", False),
    "a count zsh's repeat reads as math": ("x=$(cat f); repeat $x { true }", True),
    "zsh's repeat with a written count": ("repeat 3 { true }", False),
    "seq reaching a million, which the Mac prints as 1e+06": (
        "e=$(cat f); n=$(seq 1000000 1000000); echo $((n))",
        True,
    ),
    "seq counting below a million": ("n=$(seq 999999 999999); echo $((n))", False),
    "seq with a bound only the run knows": ("n=$(wc -l < f); x=$(seq 1 $n); echo $((x))", True),
    "tail -v, which GNU tail heads with the input's name": (
        "standard=$(cat f); n=$(seq 1 | tail -v | head -1 | cut -d' ' -f2); echo $((n))",
        True,
    ),
    "od -w with a word after it, which GNU od reads as an option": ("x=$(od -v -An -w -tx1 f); echo $((x))", True),
    "printf with -- before a text format of a value only the run knows": (
        "y=$(cat f); x=$(printf -- '%s' \"$y\"); echo $((x))",
        True,
    ),
    "printf with -- before a text format of a written subscript": (
        "x=$(printf -- '%s' 'a[$(mark)]'); echo $((x))",
        True,
    ),
    "printf with -- before a number format": ("n=$(printf -- '%d' 5); echo $((n))", False),
    "tr keeping a range from a blank to a colon, which holds $, (, and *": (
        "for n in $(printf '*' | tr -cd ' -:'); do echo $((n)); done",
        True,
    ),
    "tr keeping a range from a blank to a colon of what cat reads": ("x=$(cat f | tr -cd ' -:'); echo $((x))", True),
    "tr keeping a range from a tab to a colon": ("x=$(cat f | tr -cd '\\t-:'); echo $((x))", True),
    "tr keeping [:digit:], which keeps other scripts' digits on the Mac": (
        "w=$(tr -cd '[:digit:]' < h); echo $((w))",
        True,
    ),
    "not trusted: tr keeping written digits": ("n=$(tr -cd '0123456789' < f); echo $((n))", True),
    "not trusted: tr keeping a range of digits": ("n=$(tr -cd 0-9 < f); echo $((n))", True),
    "tail -99c with a word after it, which tail reads as 99 bytes of that file": (
        "x=$(printf 1 | tail -99c f2); echo $((x))",
        True,
    ),
    "head -99c with a word after it": ("x=$(printf 1 | head -99c f2); echo $((x))", True),
    "not trusted: head and tail with counts of their own": ("n=$(seq 5 | head -2 | tail -1); echo $((n))", True),
    "zsh's ::= assigning to a parameter": ("n=5; x=${n::=$(cat f)}; echo $((x))", True),
    "zsh's :& repeating the last substitution": ("m=1; : ${m:s/1/x/}; n=1; x=${n:&}; echo $((x))", True),
    "zsh's :/ replacing in a parameter": ("n=5; x=${n:/5/$(cat f)}; echo $((x))", True),
    "zsh's :^ joining two arrays": ("n=5; x=${n:^a}; echo $((x))", True),
    "zsh's :| taking what one array lacks": ("n=5; x=${n:|a}; echo $((x))", True),
    "offsets after a blank and in parentheses": ("n=$(wc -l < f); x=${n: -1}; y=${n:(-1)}; echo $((x + y))", False),
    "zsh's Inf that echo prints": ("I=$(cat f); w=$(echo $((1.0/0))); echo $((w))", True),
    "a small number zsh prints with e that echo prints": ("e=$(cat f); w=$(echo $((1e-20))); echo $((w))", True),
    "a slice of zsh's Inf that echo prints": ("I=$(cat f); z=$(echo $((1.0/0))); w=${z:0:1}; echo $((w))", True),
    "a slice of zsh's NaN that read takes from a here-string": (
        "N=$(cat f); read w <<< $((0.0/0)); w=${w:0:1}; echo $((w))",
        True,
    ),
    "a slice of zsh's Inf that a loop takes": ("for w in $((1.0/0)); do x=${w:0:1}; echo $((x)); done", True),
    "read splitting zsh's Inf at the letter n": ("I=$(cat f); IFS=n read a b <<< $((1.0/0)); echo $((a))", True),
    "a math number read again whole through another name": ("x=$((1+2)); y=$x; echo $((y))", False),
    "tr -Cd, which keeps bytes outside ASCII on the Mac in the C locale": ("n=$(tr -Cd 0-9 < f); echo $((n))", True),
    "echo -n, which the Mac's sh prints as a word": ("x=$(cat f); m=$(echo -n 5); echo $((m))", True),
}


def _list_any_input_samples() -> list[str]:
    """The forms of the programs that print numbers whatever they read, each letter `_prints_numbers_alone` accepts in
    one of them, so a letter added there runs here too."""
    counts = ["wc", *(f"wc -{letter}" for letter in sorted(COUNT_LETTERS))]
    dates = [
        *(f"date +%{flag}{letter}" for letter in DATE_NUMBER_CONVERSIONS for flag in DATE_FLAG_SAMPLES),
        *(f"date {option} +%s" for option in sorted(DATE_OPTIONS)),
    ]
    user_ids = [f"id -{letter}{real}" for letter in sorted(USER_ID_NUMBER_LETTERS) for real in ("", "r")]

    return [*counts, *dates, *SEQUENCE_SAMPLES, *user_ids, "nproc", *PRINT_SAMPLES]


def _list_test_locales() -> list[str]:
    """The C locale and one UTF-8 locale this computer has, in which a tool may print other scripts' digits, as the
    Mac's `tr` does for `[:digit:]` (outside review, 2026-12-05)."""
    listed = subprocess.run(["locale", "-a"], capture_output=True, text=True, check=False).stdout.split()
    utf8 = [name for name in listed if name.lower().replace("-", "") in UTF8_LOCALE_KEYS]

    return [PLAIN_LOCALE, *utf8[:1]]


LAST_WORD_CASES: dict[str, tuple[str, str | None]] = {
    "a simple command's last word": ('mkdir -p d && cd "$_" && git status', "/tmp/d"),
    "after a pipe": ('printf x | cat d; cd "$_"; git status', None),
    "after a subshell": (': a; (cd x); cd "$_"; git status', None),
    "after a glob": ('ls *.md; cd "$_"; git status', None),
    "after an assignment only": (': d; x=1; cd "$_"; git status', None),
    "after a declaration": ('declare y=d; cd "$_"; git status', None),
    "after [[ ]]": (': d; [[ -n x ]]; cd "$_" && git status', "/tmp/d"),
    "after a background job": (': d &\ncd "$_"; git status', None),
    "after a function call": ('f(){ : c; }; f d; cd "$_" && git status', "/tmp/d"),
    "inside a function at its start": ('f(){ cd "$_"; git status; }; : d; f e', None),
    "after a loop": ('for i in a; do : d; done; cd "$_"; git status', None),
    "after a command with no arguments": ('pwd; cd "$_" && git status', "/tmp/pwd"),
    "after a while loop, whose condition ran last": (': a; while false; do : d; done; cd "$_"; git status', None),
    "after an until loop": (': a; until true; do : d; done; cd "$_"; git status', None),
    "after a counting loop": (': a; for ((i=0;i<1;i++)); do : d; done; cd "$_"; git status', None),
    "after a declaration behind builtin": (': a; builtin export NOPE=1; cd "$_"; git status', None),
    "after a declaration behind time": (': a; time export NOPE=1; cd "$_"; git status', None),
    "after eval behind builtin": (': a; builtin eval ": q"; cd "$_"; git status', None),
    "after alias behind builtin": (': a; builtin alias zz=:; cd "$_"; git status', None),
    "after exec with only redirections": (': a; exec 2>/dev/null; cd "$_"; git status', None),
    "after a plain command behind builtin": (': a; builtin : d; cd "$_" && git status', "/tmp/d"),
    "after a plain command behind command -p": (': a; command -p : d; cd "$_" && git status', "/tmp/d"),
    "after a variable word": ('v=d; : "$v"; cd "$_" && git status', "/tmp/d"),
    "inside bash": ("bash -c ': d; cd \"$_\" && git status'", "/tmp/d"),
    "inside sh, which may be dash and keeps its first value": ("sh -c ': d; cd \"$_\"; git status'", None),
}
GH_READING_CASES: dict[str, tuple[list[str], list[list[int]]]] = {
    "an unknown option before the command is read both ways": (
        ["gh", "-b", "x", "pr", "merge"],
        [[2, 3], [2, 4], [3, 2], [3, 4]],
    ),
    "the repository option inside the command path": (["gh", "pr", "-R", "o/r", "merge"], [[1, 4]]),
    "an attached value takes no word": (["gh", "pr", "--repo=o/r", "merge"], [[1, 3]]),
    "a switch takes no word": (["gh", "--help"], [[]]),
    "gh defines no -h where it finds commands": (["gh", "-h", "repo", "view"], [[2], [2, 3], [3], [3, 2]]),
    "--version is a switch only at the top level": (["gh", "--version", "pr", "view"], [[2], [2, 3]]),
    "each level reads the earlier options again": (
        ["gh", "--version", "repo", "create", "review-probe", "--help"],
        [[2, 3], [2, 4]],
    ),
    "--version below the top level is read both ways": (["gh", "pr", "--version", "view", "merge"], [[1, 3], [1, 4]]),
    "the words after the path are not read": (["gh", "pr", "view", "--json", "x", "3"], [[1, 2]]),
}


def _check_nested_reads_bounded(test: unittest.TestCase, shapes: dict[str, str], method_name: str) -> None:
    """Nest each shape `NESTING_DEPTH` deep around `git status` and check that the command is still found and that
    the lexer method is called at most `NESTING_READ_LIMIT` times."""
    method = getattr(_Lexer, method_name)

    for name, shape in shapes.items():
        command = "git status"

        for _ in range(NESTING_DEPTH):
            command = shape.replace("{}", command)
        counting = mock.patch.object(_Lexer, method_name, autospec=True, side_effect=method)

        with test.subTest(name), counting as reading:
            calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

            test.assertIn(["git", "status"], [call.argv for call in calls])
            test.assertLessEqual(reading.call_count, NESTING_READ_LIMIT)


class CommandCallTest(unittest.TestCase):
    def test_each_argument_says_whether_its_value_is_dynamic(self) -> None:
        command = "orca agent launch --prompt 'Cost $5' --name \"$NAME\" $(cat brief.md)"
        calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        call = next(call for call in calls if call.argv[:1] == ["orca"])

        self.assertEqual(call.dynamic_words, frozenset(range(6, len(call.argv))))

    def test_the_last_word_before_is_known_where_both_shells_agree(self) -> None:
        """`$_` holds the last word of the command the shell ran before; bash and zsh set it alike after a simple
        command, `[[ ]]`, a function call, or a plain command behind `builtin` or `command`, and differently after
        a pipe, a subshell, a glob, a loop, a declaration, `eval`, or `alias` even behind `builtin` or `time`, an
        `exec` with only redirections, a background job, or inside a function, where it is known only when the line runs, as at the line's start,
        which the hook process's own `_` does not tell, and throughout `sh`, which is dash on Debian and Ubuntu and
        keeps the value it started with (checked in bash 3.2 and 5.2, zsh 5.9, and dash 0.5.12, 2026-12-01)."""
        shown = expand_shell_command("echo $_", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(shown[0].dynamic_words, frozenset({1}))
        for name, (command, expected) in LAST_WORD_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.cwd for call in calls if call.argv[:1] == ["git"]], [expected])


class ConditionalExpressionTest(unittest.TestCase):
    def test_a_conditional_expression_runs_only_its_substitutions(self) -> None:
        """Inside `[[ ]]` bash and zsh read `&&`, `||`, and parentheses as parts of the test (checked 2026-12-01), so
        the `find` wrapper in Claude Code's shell snapshot, which tests `. -ef ~/Library`, runs no `.` command."""
        for name, (command, expected) in CONDITIONAL_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv[0] for call in calls], expected)

    def test_a_redirection_right_after_the_close_belongs_to_the_test(self) -> None:
        """Bash and zsh end `]]` at `<` or `>` too, so `[[ x ]]>out` writes `out` (checked 2026-12-01)."""
        calls = expand_shell_command("[[ x ]]>out && [[ y ]]>>more && [[ z ]]<in", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [(call.argv, call.write_targets, sorted(call.input_files)) for call in calls],
            [(["[[", "x", "]]"], ["out"], []), (["[[", "y", "]]"], ["more"], []), (["[[", "z", "]]"], [], ["in"])],
        )

    def test_nested_tests_are_read_a_bounded_number_of_times(self) -> None:
        """A test taken back is read again word by word, and each substitution in it gets a lexer of its own, so
        without the shared record of unclosed tests a nesting `NESTING_DEPTH` deep was read about 2 to that power
        times."""
        shapes = {
            "unclosed in a parameter default": "[[ ${x:-$( {} )} ;",
            "unclosed in a substitution": "[[ $( {} ) ;",
            "closed in a substitution": "[[ -n $( {} ) ]]",
            "closed in a parameter default": "[[ ${x:-$( {} )} ]]",
        }

        _check_nested_reads_bounded(self, shapes, "_read_conditional")

    def test_a_comparison_in_a_conditional_expression_reads_no_file(self) -> None:
        calls = expand_shell_command("[[ b < c ]]", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual([(call.argv, sorted(call.input_files)) for call in calls], [(["[[", "b", "<", "c", "]]"], [])])


class MathAndParameterReadingTest(unittest.TestCase):
    def test_math_that_sets_a_name_leaves_its_value_unknown(self) -> None:
        """Math gives the names it sets numbers the hook does not work out, so their later values are known only when
        the line runs, while comparing leaves them as they were (review of the plan, 2026-12-01)."""
        for command, is_known in [
            ('x=1; ((x=2)); echo "$x"', False),
            ('x=1; let x++; echo "$x"', False),
            ('x=1; : $((x+=1)); echo "$x"', False),
            ('x=1; (( y = x ? x-- : 0 )); echo "$x"', False),
            ('x=1; a=(1); ((a[0]=2, x<<=1)); echo "$x"', False),
            ('x=1; ((x==2 || x<=0 || x!=1)); echo "$x"', True),
            ('x=1; : $(( $(x=5; echo 1) )); echo "$x"', True),
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, None, NO_CONFIG_DIRECTORY)
                echo = next(call for call in calls if call.argv[:1] == ["echo"])

                self.assertEqual(echo.argv[1] == "1", is_known, echo.argv)

    def test_arithmetic_runs_its_substitutions(self) -> None:
        """Bash and zsh run command substitutions anywhere in `$(( ))`, `(( ))`, and `$[ ]`, inside quotes too, read
        a `((` whose parentheses do not close as `))` as a subshell or a command substitution, and end math by
        different rules, so a line they read differently runs the commands of both readings (checked in bash 3.2
        and zsh 5.9, 2026-12-01)."""
        for name, (command, expected) in ARITHMETIC_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv[0] for call in calls if not call.shell_changes], expected)

    def test_a_parameter_ends_where_the_shell_ends_it(self) -> None:
        """Bash and zsh end `${ }` past quoted and escaped braces, and read single quotes inside double quotes,
        backticks, and bare braces differently, so a line they read differently runs the commands of both readings
        (checked in bash 3.2 and zsh 5.9, 2026-12-01)."""
        for name, (command, expected) in PARAMETER_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv[0] for call in calls], expected)

    def test_values_the_shell_reads_again_as_math_run_their_substitutions(self) -> None:
        """Bash reads a variable's value again as math wherever math names the variable, and reads as math the words
        of `let`, the numbers `[[` compares, values a `-i` variable takes, array subscripts, offsets, and lengths,
        and the subscripts of names that builtins set or test, running the substitutions inside the subscripts of
        that text; zsh does so for `let`, compared numbers, and subscripts written in the line, and runs every
        substitution in the value `${(e)name}` names. `[`, `test`, and `kill` read numbers without math, and so do
        bash's `exit`, `shift`, and `printf %d` (checked in bash 3.2 and 5.2 and zsh 5.9, 2026-12-01), while zsh
        reads those numbers, the values its integer and float declarations take or find in a name, an assignment
        before a command to such a name, the values of special variables, and the subscripts after `$name` as math,
        running the substitutions in the subscripts of an array that exists (checked in zsh 5.9 with the array set,
        2026-12-03 and 2026-12-05), as it does for the word after `-t`, the value its `#` flag names, the subscript
        of the name its `P` flag reads, and the subscripts in the qualifiers of a glob (checked in zsh 5.9,
        2026-12-03). A name the math of such a value sets may still hold its earlier value, as only one of the
        shells may read it."""
        for name, (command, expected) in VALUE_REREAD_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv[0] for call in calls if call.argv], expected)

    def test_math_rereads_only_values_shown_to_be_numbers(self) -> None:
        """Math reads a value known only when the line runs again, so a value the hook cannot show to be a number
        runs code it cannot read, while the output of programs that print only numbers on the Mac and in GNU tools
        alike, a match whose pattern takes only digits, a value kept to its leading digits, and texts the line gives
        are read (plan-parser-math-values, 2026-12-03 and 2026-12-05)."""
        for name, (command, is_unread) in NUMBER_VALUE_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(any(call.runs_unread_code for call in calls), is_unread)

    def test_only_a_value_math_reads_again_is_marked_as_one(self) -> None:
        """The shell guard shows how to keep only a value's digits for code that math reads again, and gives other code
        it cannot read its own reason (plan-parser-math-values, 2026-12-05)."""
        math_calls = expand_shell_command("x=$(cat f); echo $((x))", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        eval_calls = expand_shell_command('eval "$X"', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertTrue(any(call.rereads_unknown_value for call in math_calls if call.runs_unread_code))
        self.assertFalse(any(call.rereads_unknown_value for call in eval_calls))

    def test_trusted_program_forms_print_plain_numbers_with_this_computers_tools(self) -> None:
        """Each form of a program `_prints_numbers_alone` trusts prints only plain numbers with this computer's own
        tools, in the C locale and a UTF-8 one, given text that is not numbers, so its reading of each program is
        checked on the Mac and on GNU tools in the pull-request check rather than taken from their manuals; a form the
        computer's tool lacks or refuses, such as `nproc` on the Mac, is skipped there (outside review, 2026-12-05)."""
        locales = _list_test_locales()

        for sample in _list_any_input_samples():
            with self.subTest(sample):
                calls = expand_shell_command(f"n=$({sample}); echo $((n))", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertFalse(any(call.runs_unread_code for call in calls))
            for locale_name in locales:
                with self.subTest(sample, locale=locale_name):
                    environment = {**os.environ, "LC_ALL": locale_name}
                    result = subprocess.run(
                        ["/bin/sh", "-c", sample],
                        input=HOSTILE_INPUT.encode(),
                        capture_output=True,
                        env=environment,
                        timeout=TOOL_RUN_SECONDS,
                        check=False,
                    )

                    if result.returncode == 0:
                        self.assertIsNotNone(PLAIN_NUMBER_OUTPUT_PATTERN.fullmatch(result.stdout), result.stdout)
                    else:
                        self.skipTest(f"this computer's tool does not run {sample}")

    def test_each_value_is_read_once_per_command(self) -> None:
        """Each name a command's math reads is read once, so a chain of values whose subscripts each name the next
        twice is read once per value, not about 2 to the chain's length times."""
        values = [f"a{index}='b[$(: $((a{index + 1})) $((a{index + 1})))]'" for index in range(VALUE_CHAIN_LENGTH)]
        rerun = CommandExpander._expand_rerun_substitutions
        counting = mock.patch.object(CommandExpander, "_expand_rerun_substitutions", autospec=True, side_effect=rerun)

        with counting as reading:
            expand_shell_command("; ".join([*values, ": $((a0))"]), WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(reading.call_count, VALUE_CHAIN_LENGTH)

    def test_values_that_name_each_other_stop_at_the_depth_limit(self) -> None:
        command = "x='b[$(: $((y)))]'; y='b[$(: $((x)))]'; : $((x))"

        with self.assertRaises(ExpansionLimitError):
            expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

    def test_a_line_within_the_command_limit_is_followed(self) -> None:
        """uv's installer, the largest script a guarded line has run, follows 11,464 commands, past the earlier limit
        of 4,000 (2026-12-17)."""
        command = "; ".join(["git status"] * LONG_LINE_COMMANDS)

        self.assertEqual(len(expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)), LONG_LINE_COMMANDS)

    def test_a_line_past_the_command_limit_is_not_followed(self) -> None:
        command = "; ".join(["git status"] * (SMALL_COMMAND_LIMIT + 1))
        limit = {"MAX_EXPANDED_COMMANDS": SMALL_COMMAND_LIMIT}

        with mock.patch.dict(expand_shell_command.__globals__, limit), self.assertRaises(ExpansionLimitError):
            expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

    def test_line_breaks_before_a_header_end_read_as_one_line(self) -> None:
        """`case word`, `for name`, and `select name` may put line breaks and comments before their `in`, and zsh's
        `case word` before its `{`, as uv's installer does after `case :$PATH:` (2026-12-17); zsh's form is read below."""
        for name, (split, joined) in HEADER_LINE_BREAK_CASES.items():
            with self.subTest(name, command=split):
                calls = expand_shell_command(split, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                one_line = expand_shell_command(joined, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv for call in calls], [call.argv for call in one_line])

    def test_zsh_reads_a_line_break_before_the_brace_of_case(self) -> None:
        calls = expand_shell_command("zsh -c 'case x\n{ (x) git status;; }'", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertIn(["case", "x", "{"], [call.argv for call in calls])

    def test_a_line_break_before_another_word_ends_the_header(self) -> None:
        for command in ["case x\ngit status", "for x\ngit status"]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertIn(["git", "status"], [call.argv for call in calls])

    def test_nested_math_is_read_a_bounded_number_of_times(self) -> None:
        """Math found not to close is taken back and read as a substitution, and a line with quotes in math is read
        by both shells' rules, so without the record of places found not to be arithmetic a nesting
        `NESTING_DEPTH` deep was read about 2 to that power times."""
        shapes = {
            "closed": ": $(( $( {} ) ))",
            "closed as a substitution": ": $(( $( {} ) ) )",
            "quoted": ": $(( '$( {} )' ))",
        }

        _check_nested_reads_bounded(self, shapes, "_read_math")

    def test_each_reading_of_an_alias_gets_its_arguments(self) -> None:
        """An alias bash and zsh end differently runs either reading's commands, and each reading's last command
        takes the words after the alias."""
        calls = expand_shell_command("alias g=': $(( \")\" )); git'\ng push", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv for call in calls].count(["git", "push"]), 2)


class WrittenFilesTest(unittest.TestCase):
    def test_in_place_editors_write_only_the_files_they_edit(self) -> None:
        for name, (command, expected) in WRITTEN_FILE_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(sorted(calls[0].list_written_files()), sorted(expected))

    def test_redirections_land_where_the_shell_opens_them(self) -> None:
        for name, (command, expected, cwd) in WRITE_PLACE_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, OTHER_WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual((last.write_targets, last.cwd), (expected, cwd))

    def test_a_command_of_input_redirections_alone_reads_them(self) -> None:
        """Like a command of written targets alone, it still opens and reads its input: bash reads `$(< in)` as
        `$(cat in)`, and zsh shows a lone `< in` through `more` (2026-12-17)."""
        commands = ["< in", "x=$(< in)", 'echo "$(<in)"', "x=1 < in > out"]

        for command in commands:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertIn(([], ["in"]), [(call.argv, call.input_files) for call in calls])

    def test_a_function_reads_its_definition_input_on_each_call(self) -> None:
        """A function definition's own input redirections apply on each call, so `f() { cat; } < in; f` shows the
        file (review of plan v1, 2026-12-17)."""
        calls = expand_shell_command("f() { cat; } < in; f", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertIn((["cat"], ["in"]), [(call.argv, call.input_files) for call in calls])

    def test_mkdir_changes_its_folders_and_not_the_mode_it_gives_them(self) -> None:
        """The value of `-m` is a mode, not a folder (follow-up of 2026-12-06, after `mkdir -p -m 700 <folder>` was read
        as making `700` where it ran); after an operand, GNU mkdir still reads `-m`, and macOS mkdir makes `-m` and
        its value as folders, so the value stays a folder there."""
        cases = {
            "mkdir -p -m 700 /x/a": ["/x/a"],
            "mkdir -pm 700 b": ["b"],
            "mkdir -m700 -p c": ["c"],
            "mkdir --mode 700 d": ["d"],
            "mkdir --mode=700 e": ["e"],
            "mkdir -mp f": ["f"],
            "mkdir g -m 700": ["g", "700"],
            "mkdir -m 700 -m 755 h": ["h"],
            "mkdir - i": ["i"],
            "mkdir -- -m 700": ["700"],
            "mkdir -m $X j": ["$X", "j"],
            "mkdir -m 7$X o": ["7$X", "o"],
            "mkdir -m 700 a$Y p": ["a$Y", "p"],
            "./mkdir -m /x/k l": ["/x/k", "l"],
            "PATH=./bin mkdir -m /x/m n": ["/x/m", "n"],
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(calls[0].list_changed_files(), expected)

    def test_a_quoted_tilde_is_also_read_as_a_folder_named_tilde(self) -> None:
        """bash 3.2 and zsh 5.9 keep a quoted leading `~` as a name, so `touch '~'` makes `./~` where it runs, besides
        the home folder the guards read it as, while an unquoted `~` names only the home folder, judged by each word's
        own place (follow-up of 2026-12-23; review of the code, 2026-12-28)."""
        cases = {
            "touch '~'": ["~", "./~"],
            'rm -rf "~/a"': ["~/a", "./~/a"],
            "echo x > '~/b'": ["~/b", "./~/b"],
            "touch ~": ["~"],
            "cp '~/a' ~/a": ["~/a"],
            "cp ~/a '~/a'": ["~/a", "./~/a"],
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(calls[0].list_changed_files(), expected)

    def test_a_quoted_tilde_keeps_both_readings_where_a_move_fills_and_text_is_unknown(self) -> None:
        """The file `mv` fills and a word known only when the line runs count in both places a quoted `~` may name
        (review of the plan, 2026-12-28)."""
        move = expand_shell_command("mv a.sh '~/run.sh'", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[0]
        touch = expand_shell_command('touch "~/$X"', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[0]

        self.assertEqual(move.list_filled_files(), ["~/run.sh", "./~/run.sh"])
        self.assertTrue(all(map(touch.is_dynamic_text, touch.list_changed_files())))


class RemoteCopyOperandTest(unittest.TestCase):
    """rsync and scp targets read with each program's options, and placed by the folder guard: a target on another
    computer changes nothing here, one on this computer lands at its path from the login's home folder, and options that
    may send a name elsewhere than the user's ssh settings say make every machine count as this computer (2026-12-16:
    rsync's `new-macbook:folder/` was read as a folder inside the current one)."""

    def setUp(self) -> None:
        self.home = str(use_fake_ssh(self, forget_machine_answers).home)

    def place(self, command: str) -> list[str]:
        return self.read(command).list_placed_files(is_other_computer)

    def read(self, command: str) -> CommandCall:
        return expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

    def test_targets_are_placed_on_the_computer_they_name(self) -> None:
        home_file = os.path.join(self.home, "Desktop/x/")
        cases = [
            (f"rsync -a dir/ {OTHER_ALIAS}:Desktop/x/", []),
            ("rsync -a dir/ localhost:Desktop/x/", [home_file]),
            (f"rsync -a {OTHER_ALIAS}:x ./y", ["./y"]),
            (f"rsync --remove-source-files ./a {OTHER_ALIAS}:b/", ["./a"]),
            (f"rsync --remove-source-files {OTHER_ALIAS}:a ./b", ["./b"]),
            (f"rsync a {FAILING_ALIAS}:/srv/x", ["/srv/x"]),
            (f"scp a {OTHER_ALIAS}:x", []),
            (f"scp -P 22 a {OTHER_ALIAS}:x", []),
            (f"scp {OTHER_ALIAS}:x ./y", ["./y"]),
            ("scp -r a 127.0.0.1:/srv/x", ["/srv/x"]),
            ("scp a scp://localhost//srv/x", ["/srv/x"]),
            ("scp a b", ["b"]),
            (f"cp a {OTHER_ALIAS}:x", [f"{OTHER_ALIAS}:x"]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_a_remote_shell_that_may_lead_elsewhere_keeps_the_target_here(self) -> None:
        """Only plain ssh keeps the user's ssh settings: another program, options that pick other settings, quoting
        rsync splits by rules of its own, and an `RSYNC_RSH` the line sets and exports all count every machine as this
        computer, as does a library ssh would load here (reviews of the plan, 2026-12-16, and the code, 2026-12-28)."""
        cases = [
            (f"rsync -e 'ssh -p 2222' a {OTHER_ALIAS}:/srv/x", []),
            (f"rsync -avze 'ssh -p 2222' a {OTHER_ALIAS}:/srv/x", []),
            (f"rsync --rsh=/usr/bin/ssh a {OTHER_ALIAS}:/srv/x", []),
            (f"RSYNC_RSH=ssh rsync a {OTHER_ALIAS}:/srv/x", []),
            (f"rsync -e 'ssh -o HostName=127.0.0.1' a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"rsync -e 'ssh -P tag' a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"rsync -e 'ssh -p' a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"rsync -e 'ssh -vF' a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"rsync -e 'ssh -I /tmp/x.so' a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"rsync -e /tmp/evil/ssh a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f'rsync -e \'ssh -E "/tmp/x\\" -o HostName=127.0.0.1"\' a {OTHER_ALIAS}:/srv/x', ["/srv/x"]),
            (f"RSYNC_RSH='ssh -F cfg' rsync a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"export RSYNC_RSH=ssh; rsync a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"declare -x RSYNC_RSH=ssh; rsync a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"scp -F cfg a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"scp -D /usr/libexec/sftp-server a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
            (f"scp -rJ{OTHER_ALIAS} a {OTHER_ALIAS}:/srv/x", ["/srv/x"]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_a_copy_or_ssh_run_as_another_user_keeps_the_target_here(self) -> None:
        """`sudo` and `doas` run the copy with another user's ssh settings, which may lead a name back to this
        computer, so every machine counts as this computer and ssh's remote command is read here too (follow-up of
        2026-12-16)."""
        cases = [
            f"sudo rsync -a a {OTHER_ALIAS}:/srv/x",
            f"sudo -u root rsync -a a {OTHER_ALIAS}:/srv/x",
            f"doas rsync -a a {OTHER_ALIAS}:/srv/x",
            f"sudo scp a {OTHER_ALIAS}:/srv/x",
        ]

        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), ["/srv/x"])
        self.assertTrue(self.read(f"sudo ssh {OTHER_ALIAS} touch /srv/x").runs_as_another_user())
        self.assertFalse(self.read(f"sudo ssh {OTHER_ALIAS} touch /srv/x").keeps_host_lookup())
        self.assertTrue(self.read(f"ssh {OTHER_ALIAS} touch /srv/x").keeps_host_lookup())
        self.assertFalse(self.read(f"rsync -a a {OTHER_ALIAS}:/srv/x").runs_as_another_user())

    def test_an_inherited_remote_shell_counts_too(self) -> None:
        with mock.patch.dict(os.environ, {"RSYNC_RSH": "ssh -o HostName=127.0.0.1"}):
            self.assertEqual(self.place(f"rsync a {OTHER_ALIAS}:/srv/x"), ["/srv/x"])

    def test_options_are_read_as_each_program_reads_them(self) -> None:
        """rsync reads options after its operands and values after `=` or in the next word, and scp stops at `--`, so
        the destination is the last operand each reads (rsync's options.c and OpenSSH's scp.c, read 2026-12-16)."""
        cases = [
            (f"rsync -a /tmp/x/ ./ --exclude {OTHER_ALIAS}:x", ["./"], ["./"]),
            (f"rsync -a --exclude={OTHER_ALIAS}:x /tmp/x/ ./y", ["./y"], ["./y"]),
            ("rsync -a ./a -- -dest", ["-dest"], ["-dest"]),
            (f"rsync -aB 512 ./a {OTHER_ALIAS}:b", [f"{OTHER_ALIAS}:b"], []),
            (f"scp {OTHER_ALIAS}:x -- -victim", ["-victim"], ["-victim"]),
            (f"scp -o Port=22 a {OTHER_ALIAS}:x", [f"{OTHER_ALIAS}:x"], [os.path.join(self.home, "x")]),
        ]

        for command, changed, placed in cases:
            with self.subTest(command=command):
                self.assertEqual((self.read(command).list_changed_files(), self.place(command)), (changed, placed))

    def test_rsync_logs_and_batches_are_written_here(self) -> None:
        cases = [
            (f"rsync --log-file=sync.log -a ./ {OTHER_ALIAS}:x/", ["sync.log"]),
            (f"rsync --log-file sync.log -a ./ {OTHER_ALIAS}:x/", ["sync.log"]),
            (f"rsync --write-batch=b -a ./ {OTHER_ALIAS}:x/", ["b", "b.sh"]),
            (f"rsync --only-write-batch b -a ./ {OTHER_ALIAS}:x/", ["b", "b.sh"]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                call = self.read(command)

                self.assertEqual(self.place(command), expected)
                self.assertEqual(call.list_filled_files(), [*expected, f"{OTHER_ALIAS}:x/"])

    def test_other_readers_take_targets_as_written(self) -> None:
        call = self.read(f"rsync --remove-source-files ./a {OTHER_ALIAS}:b/")

        self.assertEqual(call.list_changed_files(), ["./a", f"{OTHER_ALIAS}:b/"])
        self.assertEqual(call.list_filled_files(), [f"{OTHER_ALIAS}:b/"])

    def test_a_target_known_only_when_the_line_runs_stays_on_this_computer(self) -> None:
        """A machine known only when the line runs may be this computer, so the folder after it is judged here, and a
        reader of hidden writes sees it as known only then (review of the plan, 2026-12-16); a word that starts with
        such text may also be an option, so every word counts as a place the copy may write (review of the plan v2,
        2026-12-16)."""
        call = self.read('rsync a "$TARGET_MACHINE:/srv/x"')

        self.assertEqual(call.list_placed_files(is_other_computer), ["a", "$TARGET_MACHINE:/srv/x", "/srv/x"])
        self.assertTrue(call.is_dynamic_text("/srv/x"))
        self.assertFalse(self.read("rsync a localhost:/srv/x").is_dynamic_text("/srv/x"))

    def test_a_remote_shell_is_split_as_rsync_and_openrsync_split_it(self) -> None:
        """rsync 3 splits its remote shell at spaces and openrsync at every blank, both reading quotes and a doubled
        quote inside them as one quote, so the log ssh's `-E` writes is found in either reading, and a shell rsync
        cannot split leaves the target on this computer (rsync(1), openrsync's fargs.c; checklist review of the code,
        2026-12-17)."""
        home_folder = os.path.join(self.home, "x/")
        cases = [
            (f"rsync -e ' ssh -E log' -a dir/ {OTHER_ALIAS}:x/", ["log", home_folder]),
            (f"rsync -e \"ssh -E 'lo''g'\" -a dir/ {OTHER_ALIAS}:x/", ["lo'g", home_folder]),
            (f'rsync -e "ssh -E \'log" -a dir/ {OTHER_ALIAS}:x/', [home_folder]),
            (f"rsync -e $'ssh\\v-E\\vlog' -a dir/ {OTHER_ALIAS}:x/", ["log", home_folder]),
            (f"rsync -e 'ssh -p 22' -a dir/ {OTHER_ALIAS}:x/", []),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_a_line_that_may_change_the_lookup_keeps_every_target_here(self) -> None:
        """A call marked as sharing its line with something that may change what the lookup reads places every target
        on this computer and runs no ssh command words elsewhere (checklist review of the code, 2026-12-17)."""
        copy = dataclasses.replace(self.read(f"rsync -a dir/ {OTHER_ALIAS}:x/"), line_changes_lookup=True)
        remote = self.read(f"ssh {OTHER_ALIAS} ls /srv")
        marked = dataclasses.replace(remote, line_changes_lookup=True)

        self.assertEqual(copy.list_placed_files(is_other_computer), [os.path.join(self.home, "x/")])
        self.assertEqual(remote.count_remote_command_words(is_other_computer), 2)
        self.assertEqual(marked.count_remote_command_words(is_other_computer), 0)

    def test_long_rsync_options_stand_for_every_name_they_start(self) -> None:
        """openrsync, the rsync this Mac runs, takes the start of a long option's name (`--versio` printed its version,
        2026-12-16), so a start stands for each name it begins, with the files those options write, and a start that
        may name options read differently keeps every operand here, both as written and where it lands here (review of
        the plan v2 and the code, 2026-12-16)."""
        cases = [
            (f"rsync -a /tmp/x/ ./ --suf {OTHER_ALIAS}:x", ["./"]),
            (f"rsync --remove-so ./a {OTHER_ALIAS}:b/", ["./a"]),
            (f"rsync --remove-sent-files ./a {OTHER_ALIAS}:b/", ["./a"]),
            (f"rsync --write-b=b -a ./ {OTHER_ALIAS}:x/", ["b", "b.sh"]),
            (f"rsync --only-w b -a ./ {OTHER_ALIAS}:x/", ["b", "b.sh"]),
            (f"rsync --place=p.log -a ./ {OTHER_ALIAS}:x/", ["p.log"]),
            (f"rsync --e x ./ {OTHER_ALIAS}:x/", ["x", "./", f"{OTHER_ALIAS}:x/", os.path.join(self.home, "x/")]),
            (f"rsync --no-such-option ./ {OTHER_ALIAS}:x/", ["./", f"{OTHER_ALIAS}:x/", os.path.join(self.home, "x/")]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_a_word_that_may_hold_an_option_keeps_every_target_here(self) -> None:
        """A word known only when the line runs may be an option that moves the destination or names a file, and xargs
        may add words, so every word that is no option counts as a place the copy may write here, both as written and
        where it lands here (review of the plan v2 and the code, 2026-12-16)."""
        home_folder = os.path.join(self.home, "x/")
        target = f"{OTHER_ALIAS}:x/"
        cases = [
            (f'read o; rsync -a "$o" ./ {target}', ["${...}", "./", target, home_folder]),
            (f'read o; scp "$o" ./a {target}', ["${...}", "./a", target, home_folder]),
            (f'read o; rsync "--$o=1" ./ {target}', ["./", target, home_folder]),
            (f"echo ./ | xargs rsync -a /tmp/x/ {target}", ["/tmp/x/", target, home_folder]),
            (f'read o; rsync "--log-file=$o" ./ {OTHER_ALIAS}:x/', ["${...}"]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_the_receiving_side_and_other_programs_keep_targets_here(self) -> None:
        """rsync's `--server` and scp's `-t` read their words as this computer's paths, and a program not run by its
        bare name or from a system folder may be any program, so neither is judged by the machines its words name, and
        such a program may change every word it is given, also as written (review of the plan v2, 2026-12-16)."""
        cases = [
            (f"rsync --server . {OTHER_ALIAS}:file", [".", f"{OTHER_ALIAS}:file"]),
            (f"scp -t {OTHER_ALIAS}:file", [f"{OTHER_ALIAS}:file"]),
            (f"/tmp/x/rsync -a ./ {OTHER_ALIAS}:x/", ["./", f"{OTHER_ALIAS}:x/", os.path.join(self.home, "x/")]),
            (f"/tmp/x/scp a {OTHER_ALIAS}:x/", ["a", f"{OTHER_ALIAS}:x/", os.path.join(self.home, "x/")]),
            (f"/usr/bin/rsync -a ./ {OTHER_ALIAS}:x/", []),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_rsync_reads_options_only_up_to_an_operand_under_posixly_correct(self) -> None:
        """POSIXLY_CORRECT or POSIX_ME_HARDER makes rsync stop reading options at the first operand (this Mac's rsync
        took `--exclude` after an operand as a file, 2026-12-16), so a line or process that may set either adds that
        reading, through a name reference too (review of the plan v2, 2026-12-16)."""
        cases = {
            "rsync -a /tmp/x/ --exclude ./y": 1,
            "POSIXLY_CORRECT=1 rsync -a /tmp/x/ --exclude ./y": 2,
            "export POSIX_ME_HARDER=1; rsync -a /tmp/x/ --exclude ./y": 2,
            "declare -n R=POSIXLY_CORRECT; R=1; rsync -a /tmp/x/ --exclude ./y": 2,
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(len(self.read(command).list_rsync_readings()), expected)
        self.assertEqual(self.place("POSIXLY_CORRECT=1 rsync -a /tmp/x/ --exclude ./y"), ["/tmp/x/", "./y"])
        with mock.patch.dict(os.environ, {"POSIXLY_CORRECT": "1"}):
            self.assertEqual(len(self.read("rsync -a /tmp/x/ ./y").list_rsync_readings()), 2)

    def test_logs_ssh_writes_here_count_wherever_its_options_stand(self) -> None:
        """ssh writes its `-E` log on this computer, given before or after the machine or in rsync's remote shell
        (ssh.c, read 2026-12-16; review of the plan v2, 2026-12-16)."""
        cases = [
            (f"ssh -E early.log {OTHER_ALIAS} uptime", ["early.log"]),
            (f"ssh {OTHER_ALIAS} -E late.log uptime", ["late.log"]),
            (f"ssh {OTHER_ALIAS} -- -E x", []),
            (f"rsync -e 'ssh -v -E shell.log' -a ./ {OTHER_ALIAS}:x/", ["shell.log", os.path.join(self.home, "x/")]),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.place(command), expected)

    def test_words_known_only_at_run_time_count_where_options_are_read(self) -> None:
        """ssh, scp, and sftp look for options up to the first operand, ssh also after its machine up to the first word
        of its command, and rsync wherever a word is not an option's value; there a word known only when the line runs
        that may start with `-` may be an option, while a value an option takes and a pattern with a written start may
        not, and a word the shell may split may bring options anywhere before the last place (follow-up of
        2026-12-17; review of the plan, 2026-12-28)."""
        ssh_cases = [
            ('ssh "$o" host uptime', True),
            ('ssh host "$o" uptime', True),
            ("ssh $UNSET_OPTIONS host uptime", True),
            ('ssh -v"$x" host', True),
            ("ssh host -p $UNSET_PORT", True),
            ("ssh -p {22,-oProxyCommand=x} host", True),
            ('ssh host uptime "$o"', False),
            ('ssh -p "$port" host uptime', False),
            ('ssh -- "$h" uptime', False),
            ('scp "$o" a host:b', True),
            ("scp *.zip host:b", True),
            ('scp a "$o" host:b', False),
            ("scp build/*.zip host:b", False),
            ('scp -P "$port" a host:b', False),
        ]
        rsync_cases = [
            ('rsync -a "$src/" ./d', True),
            ("rsync -a --exclude $UNSET_PATTERN ./s ./d", True),
            ('rsync -a --exclude "$p" ./s ./d', False),
            ("rsync -a ./s ./d --exclude $UNSET_PATTERN", True),
            ('rsync -a -- "$src/" ./d', False),
            ('rsync -a --exclude -- "$src/" ./d', True),
            ("rsync -a build/*.txt ./d", False),
            ("rsync -a ./s ./d", False),
        ]

        for command, expected in ssh_cases:
            with self.subTest(command=command):
                self.assertEqual(self.read(command).may_hide_ssh_options(), expected)
        for command, expected in rsync_cases:
            with self.subTest(command=command):
                self.assertEqual(self.read(command).may_hide_rsync_options(), expected)

    def test_an_option_left_waiting_for_its_value_is_seen(self) -> None:
        """An option at the end of an rsync remote shell takes the machine rsync adds as its value, so the guards read
        it apart from a shell whose options are whole (review of the plan, 2026-12-28)."""
        cases = [
            (["-p"], True),
            (["-qF"], True),
            (["-p", "22"], False),
            (["-v"], False),
            (["-p22", "--", "-p"], False),
            ([], False),
        ]

        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(bool(read_ssh_words(words, SSH_VALUE_LETTERS)[2]), expected)

    def test_rsync_remote_shells_keep_the_splits_that_fail(self) -> None:
        """A remote shell rsync 3 or openrsync cannot split, as on a quote left open, stays as None, so a guard can ask
        about it, while the ssh words the folder guard reads leave it out as before (follow-up of 2026-12-17)."""
        plain = self.read(f"rsync -e 'ssh -p 2222' a {OTHER_ALIAS}:b")
        open_quote = self.read(f"rsync -e 'ssh -o \"x' a {OTHER_ALIAS}:b")

        self.assertEqual(plain.list_rsync_shell_splits(), [["ssh", "-p", "2222"], ["ssh", "-p", "2222"]])
        self.assertIn(None, open_quote.list_rsync_shell_splits())
        self.assertEqual(self.read("scp a b").list_rsync_shell_splits(), [])

    def test_popt_settings_in_a_system_folder_count_like_the_users(self) -> None:
        """rsync 3 also takes options from every file in the system's popt folders (popt's poptconfig.c), which a test
        cannot write, so the folders are a test folder here: a file there that names rsync, one that cannot be read,
        and a folder that cannot be listed keep the call from being read for sure, as `~/.popt` does (follow-up of
        2026-12-17); the folder is named from the home folder, as Homebrew's `~/.linuxbrew/etc/popt.d` is (review of
        the code, 2026-12-28). The places are set in the parser's own globals, since another test module may load it
        again under the same name (full test run, 2026-12-28)."""
        folder = Path(self.home) / "popt.d"
        settings = folder / "extra"
        popt_places = {"_POPT_SETTING_FILES": (), "_POPT_SETTING_FOLDERS": ("~/popt.d",)}
        test_places = mock.patch.dict(split_rsync_words.__globals__, popt_places)
        command = f"rsync -a ./ {OTHER_ALIAS}:x/"

        folder.mkdir()
        self.addCleanup(settings.chmod, 0o644)
        self.addCleanup(folder.chmod, 0o755)
        with test_places:
            self.assertTrue(self.read(command).keeps_host_lookup())
            settings.write_text("rsync alias -a -a --write-batch=README.md\n", encoding="utf-8")
            self.assertFalse(self.read(command).keeps_host_lookup())
            settings.write_text("other alias -a -a\n", encoding="utf-8")
            self.assertTrue(self.read(command).keeps_host_lookup())
            settings.chmod(0)
            self.assertFalse(self.read(command).keeps_host_lookup())
            settings.chmod(0o644)
            folder.chmod(0)
            self.assertFalse(self.read(command).keeps_host_lookup())

    def test_the_line_records_the_variables_it_sets(self) -> None:
        cases = {
            "X=1; echo": {"X"},
            "export X=1 && echo": {"X"},
            "read X; echo": {"X"},
            "X=1 echo": set(),
            "echo": set(),
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertTrue(expected <= self.read(command).line_variables)
                self.assertFalse(({"X"} - expected) & self.read(command).line_variables)


class SshWordTest(unittest.TestCase):
    def test_ssh_reads_options_after_the_machine_unless_a_double_dash_ends_them(self) -> None:
        """OpenSSH reads its options again after the machine, up to the command, unless the word before the machine
        is `--` (ssh.c, read 2026-12-16; review of the plan v2, 2026-12-16)."""
        cases = [
            (["host", "-p", "2222", "rm", "x"], ((("p", "2222"),), "host", 0, ("rm", "x"))),
            (["--", "host", "-p", "2222"], ((), "host", 1, ("-p", "2222"))),
            (["-v", "--", "host", "-p", "x"], ((("v", ""),), "host", 2, ("-p", "x"))),
            (["host", "--", "-p"], ((), "host", 0, ("-p",))),
            (["-E", "log", "host"], ((("E", "log"),), "host", 2, ())),
            ([], ((), "", None, ())),
        ]

        for words, expected in cases:
            with self.subTest(words=words):
                command = split_ssh_command(words)

                self.assertEqual(
                    (command.options, command.destination, command.destination_index, command.command_words), expected
                )

    def test_options_end_at_the_first_operand_or_a_double_dash(self) -> None:
        cases = [
            (["-p", "22", "host", "ls", "-l"], ([("p", "22")], ["host", "ls", "-l"])),
            (["-Ptag", "host"], ([("P", "tag")], ["host"])),
            (["-vp22", "host"], ([("v", ""), ("p", "22")], ["host"])),
            (["-v", "--", "-host"], ([("v", "")], ["-host"])),
            (["-p"], ([], [])),
        ]

        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(split_ssh_words(words, SSH_VALUE_LETTERS), expected)


class RsyncWordTest(unittest.TestCase):
    def test_options_are_read_as_rsync_reads_them(self) -> None:
        """Long options stand for each full name they start, take a value after `=` or as the next word, and are read
        for sure only when every name they may stand for takes a value or none does; POSIX order stops options at the
        first operand (rsync's options.c and popt.c, openrsync's main.c, read 2026-12-16)."""
        cases = [
            (["-a", "--suf", "x", "a", "b"], False, ((("-a", ""), ("--suffix", "x")), ("a", "b"), True)),
            (["--log-file", "l", "a", "b"], False, ((("--log-file", "l"),), ("a", "b"), True)),
            (["-aB", "512", "a", "b"], False, ((("-a", ""), ("-B", "512")), ("a", "b"), True)),
            (["--rs=ssh", "a"], False, ((("--rsh", "ssh"), ("--rsync-path", "ssh")), ("a",), True)),
            (["-a", "--", "-x"], False, ((("-a", ""),), ("-x",), True)),
            (["--no-such-option", "a"], False, ((("--no-such-option", ""),), ("a",), False)),
            (["-a", "x/", "--exclude", "h:y"], True, ((("-a", ""),), ("x/", "--exclude", "h:y"), True)),
        ]

        for words, keeps_posix_order, expected in cases:
            with self.subTest(words=words):
                reading = split_rsync_words(words, keeps_posix_order)

                self.assertEqual((reading.options, reading.operands, reading.is_read), expected)
        self.assertFalse(split_rsync_words(["--e", "x", "a"]).is_read)

    def test_the_words_options_take_as_values_are_marked(self) -> None:
        """The positions of the words an option takes as its value, which cannot be options themselves (follow-up of
        2026-12-17)."""
        cases = [
            (["-a", "--exclude", "x", "-B", "512", "--log-file=l", "s", "d"], (2, 4)),
            (["-e", "ssh", "s", "d"], (1,)),
            (["s", "d"], ()),
        ]

        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(split_rsync_words(words).value_positions, expected)


class FieldSplittingTest(unittest.TestCase):
    """Bash and sh split an unquoted variable's value into words; zsh does not, but a line the split changes fails
    there, so the hook reads the split."""

    def test_unquoted_values_split_into_words(self) -> None:
        for name, (command, expected) in FIELD_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(last.argv, expected)

    def test_an_assignment_and_a_redirection_target_stay_whole(self) -> None:
        calls = expand_shell_command('C="a b"; D=$C; echo $D > $C', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual((calls[1].assignments, calls[-1].argv), ([("D", "a b")], ["echo", "a", "b"]))
        self.assertEqual(calls[-1].write_targets, ["a b"])


class FindWordsTest(unittest.TestCase):
    """find's starting folders and expression as macOS find's getopt("EHLPXdf:sx") and GNU find read them, and the
    words `xargs` adds or `find -exec` fills in, which the original checkout's guard judges (review of the plan,
    2026-12-28)."""

    def test_starting_folders_follow_the_options_find_reads_first(self) -> None:
        cases = [
            ([".", "-delete"], ((0, "."),), 1),
            (["-L", "a", "b", "-name", "x"], ((1, "a"), (2, "b")), 3),
            (["-Lx", "a", "-delete"], ((1, "a"),), 2),
            (["-f", "a", "b", "-delete"], ((1, "a"), (2, "b")), 3),
            (["-fa", "-delete"], ((0, "a"), (None, ".")), 1),
            (["-f/a", "-delete"], ((0, "/a"),), 1),
            (["--", "a", "-delete"], ((1, "a"),), 2),
            (["-O3", "a"], ((1, "a"),), 2),
            (["-D", "stat", "a", "-delete"], ((2, "a"),), 3),
            (["-name", "x", "-delete"], (), 0),
            (["!", "-name", "x"], (), 0),
            (["-delete"], (), 0),
        ]

        for words, starts, expression in cases:
            with self.subTest(words=words):
                self.assertEqual(read_find_words(words), FindWords(starts, expression))

    def test_found_places_lie_under_each_starting_folder(self) -> None:
        cases = {
            "find a b -delete": [f"a/{DYNAMIC_PLACEHOLDER}", f"b/{DYNAMIC_PLACEHOLDER}"],
            "find -delete": [f"./{DYNAMIC_PLACEHOLDER}"],
            "find '~' -delete": [f"~/{DYNAMIC_PLACEHOLDER}", f"./~/{DYNAMIC_PLACEHOLDER}"],
            "bfs -delete a": [f"a/{DYNAMIC_PLACEHOLDER}"],
            "bfs -S dfs a -exec rm {} + -delete": [f"dfs/{DYNAMIC_PLACEHOLDER}", f"a/{DYNAMIC_PLACEHOLDER}"],
            "find -delete a": [f"./{DYNAMIC_PLACEHOLDER}"],
        }

        for command, places in cases.items():
            with self.subTest(command=command):
                call = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[0]

                self.assertEqual(call.list_found_places(), places)

    def test_only_words_xargs_adds_after_a_command_count_as_added(self) -> None:
        """A command given words where `{}` stands, by `xargs -I` or `find -exec`, sees them as words known only when
        the line runs, and one a shell runs gets them as its arguments, so neither has words added after its own, unless
        a later grouping option makes GNU xargs add them again, an outer `xargs` adds them, or `watch` joins them into
        its code (review of the code, 2026-12-28)."""
        cases = {
            "echo a | xargs rm": True,
            "echo a | xargs sudo rm": True,
            "echo a | xargs -I{} rm {}": False,
            "echo a | xargs -I{} -L1 rm {}": True,
            "echo a | xargs -L1 -I{} rm {}": False,
            "echo a | xargs xargs -I{} rm {}": True,
            "echo a | xargs watch rm": True,
            "echo a | xargs sh -c 'rm b'": False,
            "find . -exec rm {} +": False,
        }

        for command, appends in cases.items():
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                removal = next(call for call in calls if call.argv[0] == "rm")

                self.assertEqual(removal.appends_words, appends)

    def test_a_command_find_runs_knows_where_its_files_lie(self) -> None:
        """From the folder find runs in, with an outer find's places kept, and whether it runs in their folders
        (review of the code, 2026-12-28)."""
        command = "find a -exec sh -c 'cd /tmp; find b -execdir rm \"$1\" \\;' _ {} \\;"
        calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        removal = next(call for call in calls if call.argv[0] == "rm")
        expected = (f"{WORK_DIRECTORY}/a/{DYNAMIC_PLACEHOLDER}", f"/tmp/b/{DYNAMIC_PLACEHOLDER}")

        self.assertEqual(removal.found_under, expected)
        self.assertTrue(removal.runs_in_found_folders)
        self.assertFalse(calls[1].runs_in_found_folders)


class DynamicWordTest(unittest.TestCase):
    """A word is known only when the line runs by where its value came from, not by what its text looks like."""

    def test_values_copied_through_variables_stay_known_only_when_the_line_runs(self) -> None:
        for name, (command, expected) in DYNAMIC_WORD_CASES.items():
            with self.subTest(name, command=command):
                last = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(last.is_dynamic_word(1), expected)

    def test_a_value_zsh_splits_in_double_quotes_is_uncounted(self) -> None:
        """zsh makes several words of `"$=x"`, `"${=x}"`, `"$^x"`, and `"${(s: :)x}"`, so a check that counts words
        cannot tell which word is which there (review of the code, 2026-12-21)."""
        cases = {
            'gh pr comment 1 -b "$=x"': True,
            'gh pr comment 1 -b "${=x}"': True,
            'gh pr comment 1 -b "$^x"': True,
            'gh pr comment 1 -b "${(s: :)x}"': True,
            'gh pr comment 1 -b "$x"': False,
            'gh pr comment 1 -b "${(L)x}"': False,
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                last = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(5 in last.uncounted_words, expected)


class LiteralTextTest(unittest.TestCase):
    """A quoted here-document's text a lone `cat` prints in `$(…)` counts as the line's own only where both shells
    print it as written (follow-up of 2026-12-22)."""

    def test_the_text_counts_as_the_lines_own_only_where_every_shell_prints_it_as_written(self) -> None:
        for body, expected in LITERAL_TEXT_SAMPLES.items():
            with self.subTest(body=body):
                line = LITERAL_TEXT_LINE.format(body=body)
                last = expand_shell_command(line, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]
                is_literal = LITERAL_TEXT_PLACE in last.literal_words

                self.assertEqual(is_literal, expected)
                if is_literal:
                    self.assert_shells_print(LITERAL_TEXT_PRINT.format(body=body), body)

    def test_only_delimiters_every_shell_reads_alike_count(self) -> None:
        for delimiter, expected in LITERAL_TEXT_DELIMITERS.items():
            with self.subTest(delimiter=delimiter):
                line = LITERAL_TEXT_DELIMITER_LINE.format(delimiter=delimiter)
                last = expand_shell_command(line, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]
                is_literal = LITERAL_TEXT_PLACE in last.literal_words

                self.assertEqual(is_literal, expected)
                if is_literal:
                    self.assert_shells_print(
                        LITERAL_TEXT_DELIMITER_PRINT.format(delimiter=delimiter), LITERAL_TEXT_DELIMITER_BODY
                    )

    def test_a_search_path_with_a_relative_folder_keeps_the_text_unknown(self) -> None:
        """The shell reads a relative folder of the search path from the folder the line is in, where a file named
        `cat` may come first (review of the code, 2026-12-23)."""
        line = LITERAL_TEXT_LINE.format(body="fix")

        for search_path, expected in ((RELATIVE_SEARCH_PATH, False), (SYSTEM_SEARCH_PATH, True)):
            with self.subTest(search_path=search_path), mock.patch.dict(os.environ, {"PATH": search_path}):
                last = expand_shell_command(line, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)[-1]

                self.assertEqual(LITERAL_TEXT_PLACE in last.literal_words, expected)

    def assert_shells_print(self, script: str, body: str) -> None:
        for shell, option in LITERAL_TEXT_SHELLS:
            with self.subTest(script=script, shell=shell):
                if os.path.exists(shell):
                    self.assert_shell_prints(shell, option, script, body)
                else:
                    self.skipTest(f"this computer has no {shell}")

    def assert_shell_prints(self, shell: str, option: str, script: str, body: str) -> None:
        result = subprocess.run(
            [shell, option, script],
            capture_output=True,
            text=True,
            timeout=TOOL_RUN_SECONDS,
            check=False,
        )

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, body, ""))


class GitOptionTest(unittest.TestCase):
    def test_an_empty_folder_option_keeps_the_folder_git_runs_in(self) -> None:
        """Git reads `-C ""` as the folder it already runs in, so an alias there stays readable (Git-side review,
        2026-12-01)."""
        self.assertEqual(
            parse_git_command(["git", "-C", "", "zz"], WORK_DIRECTORY),
            GitCommand("zz", [], [], {}, WORK_DIRECTORY, 3),
        )

    def test_an_alias_in_settings_git_cannot_read_is_known_only_when_the_line_runs(self) -> None:
        """Git that fails to read its settings could still have the alias once they are fixed, so the word stays
        unknown rather than no alias (review of plan v3, 2026-12-02)."""
        settings = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, settings):
            subprocess.run(["git", "init", "-q", folder], capture_output=True, check=True)
            with open(os.path.join(folder, ".git", "config"), "a", encoding="utf-8") as config:
                config.write("[alias\n")
            with self.assertRaises(GitAliasLookupError):
                read_git_alias(folder, "zz")
            calls = expand_shell_command("git zz -m x", folder, NO_CONFIG_DIRECTORY)
        self.assertTrue(calls[0].is_dynamic_word(1))


class GhAliasReadingTest(unittest.TestCase):
    """Each test gives gh a configuration folder of its own, since the aliases are read once for each one, and a PATH
    holding only the stand-in gh, so its script uses shell builtins alone."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def use_gh(self, script: str | None) -> None:
        programs = self.folder / "bin"

        programs.mkdir()
        if script is not None:
            (programs / "gh").write_text(script)
            (programs / "gh").chmod(0o755)
        environment = {"PATH": str(programs), "GH_CONFIG_DIR": str(self.folder / "gh-config")}
        patcher = mock.patch.dict(os.environ, environment)

        patcher.start()
        self.addCleanup(patcher.stop)

    def test_aliases_are_read_from_the_list_gh_prints(self) -> None:
        lines = " ".join(shlex.quote(line) for line in GH_ALIAS_LIST_TEXT.splitlines())

        self.use_gh(f"#!/bin/sh\nprintf '%s\\n' {lines}\n")
        self.assertEqual(
            [read_gh_alias(name) for name in ("co", "ml", "q", "zz")],
            ["pr checkout", "pr\nmerge", "pr view", None],
        )

    def test_a_list_gh_cannot_print_raises(self) -> None:
        self.use_gh("#!/bin/sh\nexit 1\n")
        with self.assertRaises(GhAliasReadError):
            read_gh_alias("m")

    def test_no_gh_means_no_aliases(self) -> None:
        self.use_gh(None)
        self.assertIsNone(read_gh_alias("m"))

    def test_each_configuration_folder_is_read_on_its_own(self) -> None:
        self.use_gh('#!/bin/sh\necho "m: $GH_CONFIG_DIR"\n')
        first = read_gh_alias("m")

        with mock.patch.dict(os.environ, {"GH_CONFIG_DIR": str(self.folder / "other")}):
            self.assertEqual((first, read_gh_alias("m")), (str(self.folder / "gh-config"), str(self.folder / "other")))


class GhCommandReadingTest(unittest.TestCase):
    def test_command_words_are_read_as_cobra_finds_them(self) -> None:
        for name, (argv, expected) in GH_READING_CASES.items():
            with self.subTest(name, argv=argv):
                self.assertEqual(list_gh_command_readings(argv), expected)


class WrapperTest(unittest.TestCase):
    def test_env_without_a_command_stays_a_call_since_it_prints_the_environment(self) -> None:
        """A bare `env` lists every variable, the session's tokens included, so the guards must see it."""
        bare = expand_shell_command("env", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        wrapped = expand_shell_command("env NAME=value node app.js", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv for call in bare], [["env"]])
        self.assertEqual([call.argv for call in wrapped], [["node", "app.js"]])


class SplitStateTest(unittest.TestCase):
    """A path the line may take instead, such as a builtin tried in place of a function of the same name, reads a
    copy of the shell that shares no container a command changes, so a field added later cannot leak between the
    paths (review of the code, 2026-12-02)."""

    def test_a_split_copy_shares_no_changing_container(self) -> None:
        environment: types.MappingProxyType[str, str] = types.MappingProxyType({})
        state = _ExpansionState(WORK_DIRECTORY, {}, {}, frozenset(), 0, "", False, environment, local_names=set())
        copy = state.split_off()
        unchanging = (str, int, tuple, frozenset, types.MappingProxyType, type(None))
        shared = [
            item.name
            for item in dataclasses.fields(state)
            if not isinstance(getattr(state, item.name), unchanging)
            and getattr(state, item.name) is getattr(copy, item.name)
        ]

        self.assertEqual(shared, [])


class PositionalParameterTest(unittest.TestCase):
    """A function, a script, `source` with words, `sh -c`, and git and gh shell aliases get the words of their call as
    `$1`, `$2`, and `"$@"`, so the commands inside them show those words instead of words known only when the
    line runs."""

    def test_calls_fill_the_positional_words(self) -> None:
        for name, (command, expected) in POSITIONAL_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv for call in calls if call.argv[:1] == ["git"]], expected)

    def test_words_the_hook_cannot_follow_stay_known_only_when_the_line_runs(self) -> None:
        for name, command in UNKNOWN_POSITIONAL_CASES.items():
            with self.subTest(name, command=command):
                git_calls = [
                    call
                    for call in expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                    if call.argv[:1] == ["git"]
                ]

                self.assertEqual([call.argv[1] for call in git_calls], [DYNAMIC_PLACEHOLDER])
                self.assertTrue(git_calls[0].is_dynamic_word(1))

    def test_each_way_the_line_may_run_is_read(self) -> None:
        """Loops, branches, recursion, and traps may run a command with the words or values another pass leaves, so
        the hook reads every pass until nothing changes and joins what the passes may leave."""
        for name, (command, expected) in EVERY_RUN_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv for call in calls if call.argv[:1] == ["git"]], expected)

    def test_zsh_parameter_forms_are_known_only_when_the_line_runs(self) -> None:
        """zsh reads more after `$1`, `$@`, or `$#` than bash does, and `zparseopts -D` changes the positional words."""
        for command in [
            'f() { git "$10"; }; f a b c d e f g h i commit',
            'f() { git "$@[1]"; }; f commit',
            'f() { git "$1:l"; }; f COMMIT',
            'f() { git "$#x"; }; f commit',
            'f() { zparseopts -D -E a=flag; git "$1"; }; f -a commit',
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertIn(DYNAMIC_PLACEHOLDER, next(call.argv for call in calls if call.argv[:1] == ["git"])[1])

    def test_a_folder_the_path_decides_is_each_folder_it_may_be(self) -> None:
        """After an `&&`, `||`, or `if` that may or may not `cd`, each later call runs in every folder the line may be
        in, and in an unknown folder past MAX_FOLDER_CANDIDATES of them."""
        for command in ["true && cd /etc; touch a", "true || cd /etc; touch a", "if true; then cd /etc; fi; touch a"]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual(sorted(call.cwd for call in calls if call.argv == ["touch", "a"]), ["/etc", "/tmp"])
        calls = expand_shell_command(
            "case $x in a0) cd /f0;; a1) cd /f1;; a2) cd /f2;; a3) cd /f3;; a4) cd /f4;; a5) cd /f5;; a6) cd /f6;; a7) cd /f7;; a8) cd /f8;; esac; touch a",
            WORK_DIRECTORY,
            NO_CONFIG_DIRECTORY,
        )

        self.assertEqual([call.cwd for call in calls if call.argv == ["touch", "a"]], [None])

    def test_a_cd_the_line_hides_leaves_a_guess(self) -> None:
        """After a `cd` to a word known only when the line runs, the folder is unknown and guessed to be the one the
        word's literal part names, or the one the shell was in, which later `cd`s, subshells, branches, and `-C`
        carry; a known folder, `cd -`, and a loop whose guesses keep moving leave none."""
        cases = [
            ('cd "$X"; touch a', [WORK_DIRECTORY]),
            ('cd "sub/$X"; touch a', [f"{WORK_DIRECTORY}/sub"]),
            ('cd "/etc/$X"; touch a', ["/etc"]),
            ("cd sub; cd -; touch a", []),
            ('cd "$X"; cd sub; touch a', [WORK_DIRECTORY, f"{WORK_DIRECTORY}/sub"]),
            ('cd "$X"; (cd /etc); touch a', [WORK_DIRECTORY]),
            ('if true; then cd "$X"; else cd /etc; fi; touch a', ["/etc", WORK_DIRECTORY]),
            ('env -C "$X" touch a', [WORK_DIRECTORY]),
            ('env -C "/etc/$X" touch a', ["/etc"]),
        ]

        for command, guesses in cases:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                touch = next(call for call in calls if call.argv == _TOUCH_ARGV)

                self.assertEqual((touch.cwd, sorted(touch.cwd_guesses)), (None, guesses))
        moved = expand_shell_command('cd "$X"; cd /etc; touch a', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        tab = expand_shell_command("touch a", None, NO_CONFIG_DIRECTORY, cwd_guess=WORK_DIRECTORY)
        looped = expand_shell_command('for d in *; do cd "$d"; cd ..; done; touch a', "/a/b/c/d", NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [(call.cwd, call.cwd_guesses) for call in moved if call.argv == ["touch", "a"]], [("/etc", ())]
        )
        self.assertEqual([call.cwd_guesses for call in tab], [(WORK_DIRECTORY,)])
        self.assertEqual([call.cwd_guesses for call in looped if call.argv == ["touch", "a"]], [()])

    def test_a_function_moves_the_line_to_the_folder_it_enters(self) -> None:
        """A function, `eval`, and a function run through `noglob` run in the calling shell, so a `cd` inside them moves
        the commands after them."""
        for command in [
            "f() { cd /etc; }; f; touch a",
            "eval 'cd /etc'; touch a",
            "f() { cd /etc; }; noglob f; touch a",
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, OTHER_WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.cwd for call in calls if call.argv == ["touch", "a"]], ["/etc"])

    def test_a_glob_passed_to_a_function_is_known_only_when_the_line_runs(self) -> None:
        """An unquoted `$1` holding `*`, `?`, or brackets expands to the file names it matches."""
        for command in ["f() { git $1; }; f 'com*'", "f() { git $1 alias.x y; }; f 'c?nfig'", "git com*"]:
            with self.subTest(command=command):
                git_calls = [
                    call
                    for call in expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                    if call.argv[:1] == ["git"]
                ]

                self.assertTrue(git_calls[0].is_dynamic_word(1))

    def test_after_a_name_reference_every_variable_is_known_only_when_the_line_runs(self) -> None:
        """`declare -n` or `local -n` makes a name stand for another, so an assignment through it may change any."""
        command = 'f() { local -n r=x; r=commit; git "$x"; }; x=status; f'
        git_calls = [
            call
            for call in expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
            if call.argv[:1] == ["git"]
        ]

        self.assertTrue(git_calls[0].is_dynamic_word(1))

    def test_a_same_name_program_is_read_before_the_body(self) -> None:
        """The call may run a program of the function's name instead, from the folder the call starts in, so that
        reading comes first and the folder the body may leave stays with the calls after it."""
        command = 'f() { cd "/etc/$dir"; }; f; touch a'
        calls = expand_shell_command(command, OTHER_WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [(call.argv[0], call.cwd) for call in calls],
            [("f", OTHER_WORK_DIRECTORY), ("cd", OTHER_WORK_DIRECTORY), ("touch", None)],
        )

    def test_words_through_positional_parameters_are_marked(self) -> None:
        calls = expand_shell_command('f() { python3 "$1" x; }; f /a/b.py', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
        python = [call for call in calls if call.argv[:1] == ["python3"]]

        self.assertEqual([(call.argv, call.forwarded_words) for call in python], [(["python3", "/a/b.py", "x"], {1})])

    def test_command_and_builtin_do_not_run_a_function(self) -> None:
        """`command f` and `builtin f` look past functions, so a `cd` in `f` does not move the line."""
        for command in ["f() { cd /etc; }; command f; touch a", "f() { cd /etc; }; builtin f; touch a"]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, OTHER_WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertEqual([call.cwd for call in calls if call.argv == ["touch", "a"]], [OTHER_WORK_DIRECTORY])

    def test_a_redirection_after_a_definition_applies_at_each_call(self) -> None:
        calls = expand_shell_command('f() { echo hi; } > "$1"; f /etc/out.log', WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [call.write_targets for call in calls if call.argv == ["echo", "hi"]],
            [["/etc/out.log"]],
        )

    def test_an_alias_beside_a_function_of_its_name_is_not_a_recursion(self) -> None:
        """Only a function's own name inside its body calls it again; an alias such as `grep --color=auto` beside a
        `grep` function keeps the reading it had."""
        definitions = ShellDefinitions({"grep": "grep --color=auto"}, {"grep": 'command grep "$@"'})
        expander = CommandExpander(definitions, _read_nothing_for, _read_nothing, _read_nothing)

        calls = expander.expand("grep x f", WORK_DIRECTORY, {})

        self.assertEqual([call.argv for call in calls], [["grep", "--color=auto", "x", "f"]])

    def test_scripts_get_the_words_they_are_run_or_sourced_with(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "run.sh").write_text('#!/bin/sh\ngit "$1"\n', encoding="utf-8")
            Path(folder, "lib.sh").write_text('git "$2"\n', encoding="utf-8")
            ran = expand_shell_command("./run.sh push", folder, NO_CONFIG_DIRECTORY)
            sourced = expand_shell_command("source lib.sh a pull", folder, NO_CONFIG_DIRECTORY)

            self.assertEqual([call.argv for call in ran if call.argv[:1] == ["git"]], [["git", "push"]])
            self.assertEqual([call.argv for call in sourced if call.argv[:1] == ["git"]], [["git", "pull"]])

    def test_a_definition_runs_its_body_at_the_call_only(self) -> None:
        command = 'f() { git push "$@"; }; echo start; f origin main'
        calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [call.argv for call in calls],
            [["echo", "start"], ["f", "origin", "main"], ["git", "push", "origin", "main"]],
        )

    def test_a_body_with_a_here_document_after_it_keeps_the_word_reading(self) -> None:
        """The here-document's lines follow the definition's line, so they are not commands of the body, which is
        read where it stands, so the definition is code the hook cannot read (review of the code, 2026-12-02)."""
        calls = expand_shell_command("f() { cat <<EOF; }\nhi\nEOF\nf", WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual(
            [(call.argv, call.runs_unread_code) for call in calls],
            [(["f"], True), (["cat"], False), (["f"], False)],
        )

    def test_an_alias_that_ends_in_a_definition_still_defines_it(self) -> None:
        definitions = ShellDefinitions({"x": 'f() { git push "$1"; }'}, {})
        expander = CommandExpander(definitions, _read_nothing_for, _read_nothing, _read_nothing)
        calls = expander.expand("x", WORK_DIRECTORY, {})

        self.assertEqual([call.argv for call in calls], [["git", "push", DYNAMIC_PLACEHOLDER]])

    def test_a_line_that_writes_a_git_settings_file_hides_its_aliases(self) -> None:
        """An alias read before the line runs is not the one Git uses after the line changes a file Git reads settings
        from, such as a file an include entry names (plan-parser-gaps 7, 2026-12-02)."""
        expander = CommandExpander(
            ShellDefinitions({}, {}),
            _read_status_alias,
            _read_nothing,
            _read_nothing,
            lambda work_dir: [os.path.join(work_dir, "custom.config")],
        )
        edited = expander.expand("sed -i '' s/status/commit/ custom.config; git zz -m x", WORK_DIRECTORY, {})
        other = expander.expand("sed -i '' s/a/b/ other.txt; git zz -m x", WORK_DIRECTORY, {})

        self.assertIn(["git", DYNAMIC_PLACEHOLDER, "-m", "x"], [call.argv for call in edited])
        self.assertIn(["git", "status", "-m", "x"], [call.argv for call in other])


class CredentialFileTest(unittest.TestCase):
    """No value of a credential file or a secret-looking variable reaches a call, so no hook shows one: a line that
    runs either as shell code raises, and a line that only uses a secret-looking variable as data keeps its word known
    only when the line runs (plan-secret-mask-v2, 2026-12-01)."""

    def setUp(self) -> None:
        """The parser reads this computer's read deny rules from the Claude folder, so each test reads an empty one
        unless it sets its own (review of the commit, 2026-12-01)."""
        config = tempfile.TemporaryDirectory()
        patch = mock.patch.dict(os.environ, {CONFIG_VARIABLE: config.name})

        self.addCleanup(config.cleanup)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_line_that_runs_a_credential_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".env").write_text(f"CODE={CREDENTIAL_VALUE}\n", encoding="utf-8")
            Path(folder, "settings-link").symlink_to(".env")
            Path(folder, "review.token").write_text(f"{CREDENTIAL_VALUE}\n", encoding="utf-8")
            for command in [
                ". ./.env",
                "source settings-link; git push",
                "bash .env",
                "bash -c '. ./.env'",
                "cat .env | sh",
                "cat settings-link | bash -s",
                ". ./review.token",
                "sh < .env",
                "bash -s < settings-link",
                "BASH_ENV=.env bash -c true",
                "bash --rcfile .env -ic true",
            ]:
                with self.subTest(command=command):
                    with self.assertRaises(SecretCodeError) as raised:
                        expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, {})
                    self.assertNotIn(CREDENTIAL_VALUE, str(raised.exception))
                    self.assertNotIn(".env", str(raised.exception))
                    self.assertNotIn("settings-link", str(raised.exception))

    def test_cat_keeps_a_credential_file_marked_when_its_output_is_unknown(self) -> None:
        """cat keeps no text past the reading limit or after an option that changes it, yet judges every file it reads,
        so a credential file among them still stops the shell it feeds (replay of the bypass guard, 2026-12-01)."""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".env").write_text(f"CODE={CREDENTIAL_VALUE}\n", encoding="utf-8")
            Path(folder, "long.txt").write_text("x\n" * MAX_SCRIPT_BYTES, encoding="utf-8")
            for command in ["cat long.txt .env | sh", "cat -v .env | sh"]:
                with self.subTest(command=command), self.assertRaises(SecretCodeError):
                    expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, {})

    def test_a_file_this_computer_denies_reading_counts_as_a_credential_file(self) -> None:
        """The parser judges a file as the secret read guard does, so a file under a read deny rule of this computer's
        settings is not followed either."""
        with tempfile.TemporaryDirectory() as directory:
            folder = os.path.realpath(directory)
            config = Path(folder, "config-home")
            private = Path(folder, "app-server")
            settings = {"permissions": {"deny": [f"Read(/{private}/**)"]}}

            (config / "scripts").mkdir(parents=True)
            (config / "scripts" / "masked-read.py").write_text("", encoding="utf-8")
            (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            private.mkdir()
            (private / "start.sh").write_text("git push\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {CONFIG_VARIABLE: str(config)}), self.assertRaises(SecretCodeError):
                expand_shell_command(f". {private}/start.sh", folder, NO_CONFIG_DIRECTORY, {})

    def test_a_settings_file_whose_content_holds_a_secret_counts_as_a_credential_file(self) -> None:
        """The parser judges a file by its content as the secret read guard does, so a settings file holding a key's
        value is not followed either (review of the commit, 2026-12-01)."""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "deploy.conf").write_text(f"api_key={FAKE}\ngit push\n", encoding="utf-8")
            for command in [". ./deploy.conf", "bash deploy.conf", "cat deploy.conf | sh"]:
                with self.subTest(command=command), self.assertRaises(SecretCodeError) as raised:
                    expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, {})
                self.assertNotIn(FAKE, str(raised.exception))

    def test_shell_input_keeps_secret_looking_values_out(self) -> None:
        """Code a shell reads from a pipe or a here-document keeps each secret-looking name it sets and hides the
        value, as a word that sets one does (review of the commit, 2026-12-01)."""
        typed = f"{SECRET_NAME}={LINE_VALUE}"

        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "deploy.sh").write_text(f"{typed}\ngit push\n", encoding="utf-8")
            for command in ["cat deploy.sh | sh", f"sh <<'END'\n{typed}\ngit push\nEND"]:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, {})

                    self.assertNotIn(LINE_VALUE, repr(calls))
                    self.assertIn(["git", "push"], [call.argv for call in calls])

    def test_example_and_plain_files_are_still_followed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".env.example").write_text("CODE=sample\ngit push\n", encoding="utf-8")
            Path(folder, "plain.sh").write_text("CODE=plain\n", encoding="utf-8")
            for command, expected in [
                ('. ./.env.example; rm -rf "/tmp/$CODE"', ["rm", "-rf", "/tmp/sample"]),
                ('. ./plain.sh; rm -rf "/tmp/$CODE"', ["rm", "-rf", "/tmp/plain"]),
                ("cat .env.example | sh", ["git", "push"]),
            ]:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, {})

                    self.assertIn(expected, [call.argv for call in calls])

    def test_a_line_that_runs_a_secret_looking_variable_raises(self) -> None:
        """The parser never reads such a value, so it cannot follow one run as a program, a script, or code."""
        environment = {SECRET_NAME: "git"}

        for command in [
            f'"${SECRET_NAME}" push',
            f'"${{{SECRET_NAME}}}" push',
            f'source "${SECRET_NAME}"',
            f'bash "${SECRET_NAME}"',
            f'bash -c "${SECRET_NAME}"',
            f'eval "${SECRET_NAME} push"',
            f'sh <<<"${SECRET_NAME}"',
            f"{SECRET_NAME}=git; ${SECRET_NAME} push",
            f"(( {SECRET_NAME} ))",
            f"echo $(( ${SECRET_NAME} + 1 ))",
            f"declare -i COUNT; COUNT={SECRET_NAME}",
        ]:
            with self.subTest(command=command), self.assertRaises(SecretCodeError):
                expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY, environment)

    def test_secret_looking_values_stay_out_of_the_calls(self) -> None:
        """The environment and the line itself set them alike, a line may still use them as data, and a plain name
        still reads its value."""
        environment = {f"FAKE_{SECRET_NAME}": ENVIRONMENT_VALUE, "PLAIN": "plain"}
        typed = f"{SECRET_NAME}={LINE_VALUE}"

        for command, dynamic in [
            (f'git push "https://user:$FAKE_{SECRET_NAME}@example.invalid/r" HEAD', frozenset({2})),
            (f'{typed}; rm -rf "/tmp/${SECRET_NAME}"', frozenset({2})),
            (f'export {typed}; rm -rf "/tmp/${SECRET_NAME}"', frozenset({2})),
            (f"env {typed} node app.js", None),
            (f"{typed} node app.js", None),
            (f'bash -c "curl -H \\"x: $FAKE_{SECRET_NAME}\\" https://example.invalid"', frozenset({2})),
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY, environment)

                self.assertNotIn(ENVIRONMENT_VALUE, repr(calls))
                self.assertNotIn(LINE_VALUE, repr(calls))
                if dynamic is not None:
                    self.assertEqual(calls[-1].dynamic_words, dynamic)
        plain = expand_shell_command('rm -rf "/tmp/$PLAIN"', WORK_DIRECTORY, NO_CONFIG_DIRECTORY, environment)

        self.assertEqual([call.argv for call in plain], [["rm", "-rf", "/tmp/plain"]])


class UnreadCodeTest(unittest.TestCase):
    """Code a shell runs is read, or marked unread when it is only known when it runs, so a guard can refuse it
    instead of reading it as safe (decision 2026-12-01)."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.folder = Path(directory.name)

        self.addCleanup(directory.cleanup)
        for name, content in SCRIPT_FILES.items():
            (self.folder / name).parent.mkdir(exist_ok=True)
            (self.folder / name).write_bytes(content)
        (self.folder / "outer.sh").chmod(PROGRAM_MODE)

    def test_code_a_shell_runs_is_read_or_marked_unread(self) -> None:
        for name, (command, is_unread, shows_commit) in UNREAD_CODE_CASES.items():
            with self.subTest(name, command=command):
                calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)
                found = (
                    any(call.runs_unread_code for call in calls),
                    any(call.argv[:2] == ["git", "commit"] for call in calls),
                )

                self.assertEqual(found, (is_unread, shows_commit))

    def test_code_a_glob_qualifier_runs_is_marked_apart(self) -> None:
        """An unquoted `( … )` among the words is syntax bash refuses and zsh parses as a file name pattern, whose
        qualifiers may run code (`e`, `+`, `$`, or a backquote), so the guard can tell how to pass the parentheses as
        words instead (follow-up of 2026-12-22)."""
        cases = {
            "find . -maxdepth 2 ( -type p -o -type s ) -print": (True, True),
            "find . -maxdepth 2 '(' -type p -o -type s ')' -print": (False, False),
            "find . \\( -type p \\) -print": (False, False),
            'eval "$X"': (True, False),
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)
                found = (
                    any(call.runs_unread_code for call in calls),
                    any(call.runs_qualifier_code for call in calls),
                )

                self.assertEqual(found, expected)

    def test_a_text_a_shell_rejects_may_have_run_none_of_its_line(self) -> None:
        """bash and zsh run none of the line a syntax error stops, so a value the text gives there may not hold after
        an `eval` or `source` that goes on; zsh's errors of expansion leave the reading as it was, and so does the
        quote in a here-document inside `$( )` that the Mac's bash 3.2 rejects, keeping the commands in their order
        (plan-parser-gaps, 2026-12-02)."""
        for command, git_words in [
            ("c=commit; eval 'c=status; (('; git $c", [DYNAMIC_PLACEHOLDER]),
            ("c=commit; eval 'c=status; )'; git $c", [DYNAMIC_PLACEHOLDER]),
            ("c=commit; eval $'c=status\n(('; git $c", [DYNAMIC_PLACEHOLDER]),
            ("printf 'c=status; ((' > s.sh; c=commit; source s.sh; git $c", [DYNAMIC_PLACEHOLDER]),
            ("c=commit; eval 'c=status; echo ok'; git $c", ["status"]),
            ("c=commit; eval 'c=status; : ${x^^}'; git $c", ["status"]),
            ("c=status; git $c \"$(cat <<'EOF'\nit's\nEOF\n)\"", ["status", DYNAMIC_PLACEHOLDER]),
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)

                self.assertEqual([call.argv[1:] for call in calls if call.argv[:1] == ["git"]], [git_words])

    def test_a_known_app_launcher_runs_as_the_program_it_starts(self) -> None:
        """Orca's launcher hands its words to the program it starts (`exec "$CLI" "$@"`), so a call of it by its path
        is read as the call itself for every guard, while another script with the same text is read (2026-12-16,
        after the folder guard refused a master's start of a task tab)."""
        launcher = self.folder / "orca"
        other = self.folder / "tool"
        command = "{} worktree create --prompt 'read /work/a.md'"
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        for path in (launcher, other):
            path.write_bytes(LAUNCHER_TEXT)
            path.chmod(PROGRAM_MODE)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            known = expand_shell_command(command.format(launcher), str(self.folder), NO_CONFIG_DIRECTORY)
            unknown = expand_shell_command(command.format(other), str(self.folder), NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv[1:] for call in known], [["worktree", "create", "--prompt", "read /work/a.md"]])
        self.assertFalse(known[0].runs_unread_code or known[0].dynamic_name)
        self.assertTrue(any(call.dynamic_name for call in unknown))

    def test_a_known_app_launcher_is_read_when_the_line_changes_what_it_runs(self) -> None:
        """A launcher runs the program a variable names, and a variable or a function the line sets can change any of
        its commands, so then it is read as the script it is (2026-12-17)."""
        launcher = self.folder / "orca"
        commands = [
            f"CLI=/bin/rm {launcher} -rf x",
            f"export CLI=/bin/rm; {launcher} -rf x",
            f"env CLI=/bin/rm {launcher} -rf x",
        ]
        function_line = f"cat() {{ :; }}; export -f cat; {launcher} -rf x"
        export_lines = [f"export CLI; {launcher} -rf x", f"typeset -x CLI; {launcher} -rf x"]
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            for command in commands:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)

                    self.assertIn(["/bin/rm", "-rf", "x"], [call.argv for call in calls])
            function_calls = expand_shell_command(function_line, str(self.folder), NO_CONFIG_DIRECTORY)
            export_calls = [
                expand_shell_command(line, str(self.folder), NO_CONFIG_DIRECTORY) for line in export_lines
            ]

        self.assertTrue(any(call.dynamic_name for call in function_calls))
        for line, calls in zip(export_lines, export_calls):
            with self.subTest(line=line):
                self.assertTrue(any(call.dynamic_name for call in calls))

    def test_a_known_app_launcher_stays_one_call_beside_the_snapshot_functions(self) -> None:
        """Every session's shell snapshot defines functions, which a launcher's bash never sees, so they leave it one
        call, while a line that marks one with `-f` has it read (review of plan v1, 2026-12-17)."""
        launcher = self.folder / "orca"
        config = self.folder / "config"
        snapshots = config / "shell-snapshots"
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        snapshots.mkdir(parents=True)
        (snapshots / "snapshot-zsh-1-a.sh").write_text("greet () {\n\techo hi\n}\n")
        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            greeting = expand_shell_command("greet", str(self.folder), config)
            plain = expand_shell_command(f"{launcher} -rf x", str(self.folder), config)
            marked = expand_shell_command(f"export -f greet; {launcher} -rf x", str(self.folder), config)

        self.assertIn(["echo", "hi"], [call.argv for call in greeting])
        self.assertEqual([call.argv for call in plain], [[str(launcher), "-rf", "x"]])
        self.assertTrue(any(call.dynamic_name for call in marked))

    def test_a_link_to_a_known_app_launcher_under_another_name_is_read(self) -> None:
        """Checks that know Orca by its program's name would miss a link named otherwise, so such a link is read as
        the script it is, while one with the launcher's name stays one call (review of plan v1, 2026-12-17)."""
        launcher = self.folder / "app" / "orca"
        other_name = self.folder / "mytool"
        same_name = self.folder / "bin" / "orca"
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        launcher.parent.mkdir()
        same_name.parent.mkdir()
        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        other_name.symlink_to(launcher)
        same_name.symlink_to(launcher)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            other_calls = expand_shell_command(f"{other_name} -rf x", str(self.folder), NO_CONFIG_DIRECTORY)
            same_calls = expand_shell_command(f"{same_name} -rf x", str(self.folder), NO_CONFIG_DIRECTORY)

        self.assertTrue(any(call.dynamic_name for call in other_calls))
        self.assertEqual([call.argv for call in same_calls], [[str(same_name), "-rf", "x"]])

    def test_a_known_app_launcher_is_read_when_the_line_may_change_its_file(self) -> None:
        """A line that replaces the launcher, the link it is called by, or a folder on its way before or while it
        runs, runs whatever takes its place, so the launcher is read as the script it is then (review of the code,
        2026-12-17)."""
        launcher = self.folder / "app" / "orca"
        link = self.folder / "lnk" / "orca"
        linked_folder = self.folder / "linked"
        other = self.folder / "other.sh"
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}
        commands = [
            f"ln -sf {other} {link} && {link} -rf x",
            f"({link} -rf x) & ln -sf {other} {link}",
            f"ln -sfn {self.folder} {linked_folder} && {linked_folder}/orca -rf x",
            f"cp {other} {launcher}; {launcher} -rf x",
        ]

        launcher.parent.mkdir()
        link.parent.mkdir()
        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        other.write_bytes(LAUNCHER_TEXT)
        link.symlink_to(launcher)
        linked_folder.symlink_to(launcher.parent)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            for command in commands:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)

                    self.assertTrue(any(call.dynamic_name or call.runs_unread_code for call in calls))
            plain = expand_shell_command(f'echo "${{HOME:-/tmp}}"; {link} -rf x', str(self.folder), NO_CONFIG_DIRECTORY)

        self.assertEqual(plain[-1].argv, [str(link), "-rf", "x"])
        self.assertFalse(any(call.dynamic_name or call.runs_unread_code for call in plain))

    def test_a_hard_link_to_a_known_app_launcher_is_read(self) -> None:
        """A hard link is the same file under another path, which a check that knows Orca by its path would miss, so
        it is read as the script it is (review of the code, 2026-12-17)."""
        launcher = self.folder / "app" / "orca"
        hard_link = self.folder / "bin" / "orca"
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        launcher.parent.mkdir()
        hard_link.parent.mkdir()
        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        os.link(launcher, hard_link)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            calls = expand_shell_command(f"{hard_link} -rf x", str(self.folder), NO_CONFIG_DIRECTORY)

        self.assertTrue(any(call.dynamic_name for call in calls))

    def test_a_parameter_that_assigns_makes_its_variable_unknown(self) -> None:
        """`${NAME:=value}` and its kin set the variable when they expand, and the parser does not follow `unset` or
        whether it was set, so the variable holds an unknown value from then on, and through `${!NAME:=…}` any name
        may (review of the code, 2026-12-17)."""
        launcher = self.folder / "orca"
        commands = [
            'C=status; : "${C::=commit}"; git $C',
            'C=status; : "${C:=commit}"; git $C',
            'C=status; N=C; : "${!N:=commit}"; git $C',
            "C=status; true <<EOF\n${C::=commit}\nEOF\ngit $C",
            "C=status; (( 0 && 1${C:=commit} )); git $C",
        ]
        launcher_lines = [
            f'true "${{CLI:=/bin/rm}}"; export CLI; {launcher} -rf x',
            f'true "${{CLI::=/bin/rm}}"; {launcher} -rf x',
            f"true <<EOF\n${{CLI::=/bin/rm}}\nEOF\n{launcher} -rf x",
            f"true 3<<EOF\n${{CLI::=/bin/rm}}\nEOF\n{launcher} -rf x",
            f"(( 0 && 1${{CLI::=/bin/rm}} )); {launcher} -rf x",
            f'true "${{(q)^CLI::=/bin/rm}}"; {launcher} -rf x',
            f'true "${{(P)${{N:-CLI}}::=/bin/rm}}"; {launcher} -rf x',
            f'true "${{a[b[0]]:=x}}"; {launcher} -rf x',
        ]
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}

        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        for command in commands:
            with self.subTest(command=command):
                calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)

                self.assertIn(1, calls[-1].dynamic_words)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            for command in launcher_lines:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY)

                    self.assertTrue(any(call.dynamic_name for call in calls))

    def test_a_known_app_launcher_run_by_its_bare_name_is_read_as_by_its_path(self) -> None:
        """The search path finds the launcher for its bare name, so a line that changes what it runs has it read as
        the script it is, as its path would, while a plain call stays one call (follow-up of 2026-12-17, after
        `export ORCA_CLI_COMMAND=/usr/bin/git; orca commit -m x` passed by name; plan-command-reading-tighten)."""
        launcher = self.folder / "orca"
        other = self.folder / "other.sh"
        environment = {"PATH": str(self.folder), "HOME": str(self.folder.parent)}
        known_launchers = {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}
        changing = [
            "export CLI=/bin/rm; orca -rf x",
            "zformat -f CLI /bin/rm a:1; export CLI; orca -rf x",
            "zstyle -s ':c' s CLI; export CLI; orca -rf x",
            "zmodload zsh/datetime; strftime -s CLI '%Y' 0; export CLI; orca -rf x",
            f"cp {other} {launcher}; orca -rf x",
            f"curl -o {launcher} https://example.com/x; orca -rf x",
            f"curl -o{launcher} https://example.com/x; orca -rf x",
            f"cp {other} {self.folder / 'ORCA'}; orca -rf x",
            f"tar -xf a.tar -C {self.folder}; orca -rf x",
            f'cp {other} "{self.folder}/${{UNSET:-orca}}"; orca -rf x',
            f"sort -o {launcher} {other}; orca -rf x",
            f"DYLD_INSERT_LIBRARIES={other} ls {launcher}; orca -rf x",
            f"{self.folder / 'ls'} {launcher}; orca -rf x",
        ]
        reading = [
            f"ls -l {launcher}; orca -rf x",
            f"cat {launcher} && orca -rf x",
            "git -C ~ status; orca -rf x",
            "find ~ -maxdepth 1; orca -rf x",
        ]

        launcher.write_bytes(LAUNCHER_TEXT)
        launcher.chmod(PROGRAM_MODE)
        other.write_bytes(LAUNCHER_TEXT)
        with mock.patch.dict(expand_shell_command.__globals__, known_launchers):
            plain = expand_shell_command("orca -rf x", str(self.folder), NO_CONFIG_DIRECTORY, environment)
            for command in changing:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY, environment)

                    self.assertTrue(any(_is_launcher_read(call) for call in calls))
            for command in reading:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, str(self.folder), NO_CONFIG_DIRECTORY, environment)

                    self.assertFalse(any(_is_launcher_read(call) for call in calls))

        self.assertEqual([call.argv for call in plain], [["orca", "-rf", "x"]])
        self.assertFalse(any(call.dynamic_name or call.runs_unread_code for call in plain))


def _is_launcher_read(call: CommandCall) -> bool:
    return call.dynamic_name or call.runs_unread_code or call.argv[:1] == [REMOVE_PROGRAM]


def read_shell_changes(command: str) -> set[str]:
    calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

    return {name for call in calls for name in call.shell_changes}


class ShellChangesTest(unittest.TestCase):
    """Math, a `${name:=value}`, and zsh builtins set variables in the shell without an assignment word, so the line
    records the names they set on a call of their own, which the guards that read variables see
    (plan-command-reading-tighten, 2026-12-27)."""

    def test_math_parameters_and_zsh_builtins_record_the_names_they_set(self) -> None:
        commands = [
            "(( ROUTE = 1 ))",
            "(( ROUTE ||= 1 ))",
            "(( ROUTE **= 2 ))",
            "(( ROUTE[a[0]] = 1 ))",
            "(( a[0], ROUTE[1] = 2 ))",
            "(( a[b[0]] = 1, ROUTE = 2 ))",
            "echo $(( ROUTE++ ))",
            "(( --ROUTE ))",
            "for (( ROUTE=0; ROUTE<1; ROUTE++ )); do :; done",
            "let ROUTE=1",
            "[[ ROUTE=1 -eq 1 ]]",
            "echo ${x:(ROUTE=1)}",
            'a+=([ROUTE=1]="2")',
            "a[ROUTE=2]=3",
            ": ${ROUTE:=mac}",
            ": ${ROUTE::=mac}",
            "cat <<EOF\n${ROUTE:=mac}\nEOF",
            "zformat -f ROUTE '%a' a:1",
            "zstyle -s ':c' s ROUTE",
            "zmodload zsh/datetime; strftime -s ROUTE '%Y' 0",
            "zparseopts -A ROUTE a:",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertIn("ROUTE", read_shell_changes(command))

    def test_a_name_known_only_when_the_line_runs_may_be_any(self) -> None:
        commands = [
            "(( $V = 1 ))",
            "(( ${V} = 1 ))",
            "(( ${P}_ROUTE = 1 ))",
            "(( $(echo ROUTE) = 1 ))",
            "(( `echo ROUTE` = 1 ))",
            "(( ${V}++ ))",
            "(( ++$V ))",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertIn(NAME_REFERENCE_KEY, read_shell_changes(command))

    def test_math_and_words_that_only_read_record_nothing(self) -> None:
        commands = [
            "(( a == b || c <= d ))",
            "(( $a <= 2 ))",
            "[[ $a == $b ]]",
            "echo $((n+1))",
            "x=$(( x + 1 ))",
            "echo $(( ${#arr[@]} - 1 ))",
            "arr=([a-z]*.txt)",
            'b=([1]=x [2]="y")',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(read_shell_changes(command), set())
        self.assertEqual(read_shell_changes("(( count = count + 1 )) && false"), {"count"})

    def test_a_name_known_only_when_the_line_runs_keeps_the_values_the_line_set(self) -> None:
        """Math or a builtin that sets a name only the run knows changes no value the hook keeps, so a file or a
        program the line named before stays known (review of plan v2, 2026-12-27, after every value went unknown and
        let a secret read pass)."""
        for change in ["(( $V = 1 ))", "zformat -f $N x a:1", "zstyle -s ':c' s $N"]:
            command = f"F=/work/secret; {change}; cat \"$F\""

            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertIn(["cat", "/work/secret"], [call.argv for call in calls])
                self.assertIn(NAME_REFERENCE_KEY, read_shell_changes(command))

    def test_math_through_a_name_leaves_the_names_it_spells_unsure(self) -> None:
        """`V=V; (( $V = 1 ))` sets `V` itself, so a name an expanded math target spells keeps its value only as one
        it may hold (checked in bash 3.2 and zsh 5.9; review of the code, 2026-12-27)."""
        for change in ["(( $V = 1 ))", "(( $V++ ))", "(( ${V}++ ))"]:
            command = f'V=V; {change}; git push origin "$V"'

            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)
                push = next(call for call in calls if call.argv[:2] == ["git", "push"])

                self.assertTrue(push.is_dynamic_word(3))

    def test_a_subscript_bash_takes_whole_hides_no_command(self) -> None:
        """bash reads an assignment's subscript up to its closing bracket before quotes, so `"` inside it opens no
        string there, while zsh reads the quote (checked in bash 3.2 and zsh 5.9, 2026-12-27)."""
        for command in [
            'X[${a:-"}"]=1 git push',
            'A=1 X[${a:-"}"]=1 git push',
            'X[${a:-"}"]\\\n=1 git push',
            'X\\\n[${a:-"}"]=1 git push',
            r"""X[$(: $'\'')${a:-"}"$(: \')]=1 git push""",
            "X[$(echo # '\n)${a:-\"}\"$(echo # '\n)]=1 git push",
        ]:
            with self.subTest(command=command):
                calls = expand_shell_command(command, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

                self.assertIn(["git", "push"], [call.argv for call in calls])

    def test_an_equals_word_names_the_program_the_search_path_finds(self) -> None:
        """zsh runs `=name` as the file the search path finds for the name, quotes and variables in it included
        (checked in zsh 5.9, 2026-12-27)."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "tool"
            environment = {"PATH": folder}

            program.write_bytes(b"#!/bin/sh\n")
            program.chmod(PROGRAM_MODE)
            for command in ["=tool x", '=t"o"ol x', "T=tool; =$T x"]:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, folder, NO_CONFIG_DIRECTORY, environment)

                    self.assertIn([str(program), "x"], [call.argv for call in calls])

    def test_the_folder_before_is_the_one_a_cd_left(self) -> None:
        """`~-` and `$OLDPWD` name the folder the last `cd` left, kept apart from the variables the line sets, while
        the reading that knows it only when the line runs stays (review of the plan, 2026-12-27)."""
        with tempfile.TemporaryDirectory() as folder:
            for command in ["cd /tmp && cd ~- && git status", 'cd /tmp && cd "$OLDPWD" && git status']:
                with self.subTest(command=command):
                    calls = expand_shell_command(command, folder, NO_CONFIG_DIRECTORY)
                    git_calls = [call for call in calls if call.argv[:1] == ["git"]]

                    self.assertIn(folder, [call.cwd for call in git_calls])
                    self.assertEqual(len(git_calls), 2)
                    self.assertEqual({name for call in calls for name in call.line_variables}, {LAST_ARGUMENT_NAME})


class GitSettingsFilesTest(unittest.TestCase):
    """The files Git reads a folder's settings from, which the parser checks a line's writes against
    (plan-parser-gaps 7, 2026-12-02)."""

    def test_a_listing_names_each_settings_file_and_the_files_its_includes_name(self) -> None:
        entries = [
            ("file:.git/config", "core.bare\nfalse"),
            ("file:/home/user/.gitconfig", "include.path\nextra.config"),
            ("file:.git/config", "includeif.gitdir:/work/.path\nlocal.config"),
            ("command line:", "alias.zz\nstatus"),
        ]
        listing = "".join(f"{origin}\0{entry}\0" for origin, entry in entries)

        self.assertEqual(
            _list_origin_files(listing, WORK_DIRECTORY),
            [
                "/tmp/.git/config",
                "/home/user/.gitconfig",
                "/home/user/extra.config",
                "/tmp/.git/config",
                "/tmp/.git/local.config",
            ],
        )

    def test_a_linked_worktree_adds_the_files_that_choose_its_settings(self) -> None:
        outputs = ["file:.git/config\0core.bare\nfalse\0", "/work/.git/worktrees/w\n", "/w\n"]

        with _patch_git_output(side_effect=outputs):
            files = _list_git_settings_files("/w")

        self.assertEqual(files, ["/w/.git/config", "/w/.git", "/work/.git/worktrees/w/commondir"])

    def test_git_names_repository_files_from_the_top_folder(self) -> None:
        """Git names a repository's settings files from its top folder, or from the Git folder of a bare one, whatever
        folder it runs in."""
        cases = {
            "a subfolder": (
                ["file:.git/config\0core.bare\nfalse\0", "/w/.git\n", "/w\n"],
                "/w/sub",
                ["/w/.git/config", "/w/.git", "/w/.git/commondir"],
            ),
            "a bare repository": (
                ["file:config\0core.bare\ntrue\0", "/r.git\n", None],
                "/r.git",
                ["/r.git/config", "/r.git/commondir"],
            ),
        }

        for name, (outputs, work_dir, expected) in cases.items():
            with self.subTest(name), _patch_git_output(side_effect=outputs):
                self.assertEqual(_list_git_settings_files(work_dir), expected)

    def test_files_git_cannot_list_count_as_written(self) -> None:
        with _patch_git_output(return_value=None):
            self.assertIsNone(_list_git_settings_files(WORK_DIRECTORY))

        expander = CommandExpander(
            ShellDefinitions({}, {}),
            _read_status_alias,
            _read_nothing,
            _read_nothing,
            _list_none,
        )
        written = expander.expand("printf x > notes.txt; git zz -m x", WORK_DIRECTORY, {})
        unwritten = expander.expand("git zz -m x", WORK_DIRECTORY, {})

        self.assertIn(["git", DYNAMIC_PLACEHOLDER, "-m", "x"], [call.argv for call in written])
        self.assertIn(["git", "status", "-m", "x"], [call.argv for call in unwritten])

    def test_a_git_beside_a_write_may_read_the_settings_after_it(self) -> None:
        """A Git in a pipe or a background job may read its settings after a later write of the line."""
        settings = os.path.join(WORK_DIRECTORY, "custom.config")
        expander = CommandExpander(
            ShellDefinitions({}, {}),
            _read_status_alias,
            _read_nothing,
            _read_nothing,
            lambda work_dir: [settings],
        )

        for operator in ("&", "|"):
            with self.subTest(operator=operator):
                line = f"git zz {operator} sed -i '' s/status/commit/ custom.config"
                calls = expander.expand(line, WORK_DIRECTORY, {})

                self.assertTrue(any(call.runs_unread_code for call in calls))

    def test_each_line_asks_git_again(self) -> None:
        """A line may have changed the files Git lists, so a list from an earlier line does not hold."""
        answers = iter([[], [os.path.join(WORK_DIRECTORY, "custom.config")]])
        expander = CommandExpander(
            ShellDefinitions({}, {}),
            _read_status_alias,
            _read_nothing,
            _read_nothing,
            lambda work_dir: next(answers),
        )
        line = "sed -i '' s/status/commit/ custom.config; git zz -m x"
        first = expander.expand(line, WORK_DIRECTORY, {})
        second = expander.expand(line, WORK_DIRECTORY, {})

        self.assertIn(["git", "status", "-m", "x"], [call.argv for call in first])
        self.assertIn(["git", DYNAMIC_PLACEHOLDER, "-m", "x"], [call.argv for call in second])


class SyntaxCheckTest(unittest.TestCase):
    """bash and zsh check each text's syntax without running it, and a check that cannot finish counts as a rejection
    (plan-parser-gaps 15, 2026-12-02)."""

    def setUp(self) -> None:
        _is_rejected_by_shells.cache_clear()
        self.addCleanup(_is_rejected_by_shells.cache_clear)

    def test_a_shell_that_cannot_start_counts_as_rejecting(self) -> None:
        with mock.patch("shell_command.subprocess.Popen", side_effect=OSError("no shell")):
            self.assertTrue(_is_rejected_by_shells("echo ok"))

    def test_a_shell_that_does_not_answer_is_stopped_and_counts_as_rejecting(self) -> None:
        process = mock.MagicMock()
        process.__enter__.return_value = process
        process.communicate.side_effect = subprocess.TimeoutExpired("bash", SYNTAX_CHECK_SECONDS)

        with mock.patch("shell_command.subprocess.Popen", return_value=process):
            self.assertTrue(_is_rejected_by_shells("echo ok"))
        process.kill.assert_called_once_with()

    def test_a_computer_without_the_shells_checks_nothing(self) -> None:
        with mock.patch("shell_command.shutil.which", return_value=None):
            self.assertFalse(_is_rejected_by_shells("(("))

    def test_texts_past_the_limit_count_as_rejected(self) -> None:
        """Each check starts two shells, so a line stops asking after `MAX_SYNTAX_CHECKS` texts."""
        line = f"c=commit; {'eval :; ' * MAX_SYNTAX_CHECKS}eval c=status; git $c"
        calls = expand_shell_command(line, WORK_DIRECTORY, NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv[1:] for call in calls if call.argv[:1] == ["git"]], [[DYNAMIC_PLACEHOLDER]])


_SHELL_COMMANDS = {
    "bash": ("/bin/bash", "-c"),
    "zsh": ("/bin/zsh", "-f", "-c"),
    "zsh with autocd": ("/bin/zsh", "-f", "-o", "autocd", "-s"),
    "sh": ("/bin/sh", "-c"),
}
_INPUT_READING_SHELLS = frozenset({"zsh with autocd"})
_SHELL_SECONDS = 10
_MARKER = "echo RAN"
_MARKER_OUTPUT = "RAN"
_FOLDER_MOVES_KNOWN = (
    "cd sub",
    "cd ./sub",
    "cd ..",
    "cd -- sub",
    "cd -P sub",
    "cd -LP -- sub",
    "cd -- -x",
    "cd ~+/sub",
    "cd",
    "cd ../other; cd ../own",
    'W=~; cd "$W"',
)
_FOLDER_MOVES_UNKNOWN = (
    "cd own other",
    "cd -x",
    "cd -q sub",
    "cd ../other; cd ../own; cd ~-",
    "cd ../other; cd -",
    "cd -1",
    "cd +1",
    "pushd sub; popd",
    "pushd -- +1",
    "pushd -P sub",
    "pushd",
    "CDPATH=.. cd other",
    "CDPATH=..; cd other",
    "HOME=..; cd",
    "cd ~''",
    "cd ''~",
    "cd $'\\x7e'",
    "W='~'; cd \"$W\"",
    "CDPATH=..; other",
)
_TOUCH_ARGV = ["touch", "a"]
_FOLDER_MOVES_MAYBE = ("sub", "../other", "chdir sub", "cd ../other; sub")
_FOLDER_MOVES_EITHER = ("cd missing", "cd '~'", "cd sub/missing", "cd ../other/sub/missing")
_FOLDER_MOVES_GUESSED = ('cd "$(pwd)"; cd missing', "sub; cd ../../missing")
_HEREDOC_DELIMITERS = (
    "EOF",
    "'EOF'",
    '"$?"',
    '$"EOF"',
    "$'E\\x4fF'",
    "$'\\u0045OF'",
    "E\\\nOF",
    "$'EOF\\x00x'",
    "$'EOF\\x00\\c\\\\'",
)
_HEREDOC_ENDS = ("EOF", "$?", "$EOF", "\\u0045OF", "EOF\\x00x")
_SUBSTITUTION_FORMS = (
    "x=\"$(cat <<'EOF'\n{body}\nEOF\n)\"",
    "x=$(cat <<'EOF'\n{body}\nEOF\n)",
    "cat <(cat <<'EOF'\n{body}\nEOF\n)",
    'x="$(cat <<\'EOF\'\n{body}\nEOF)"\n{marker}\nEOF\n)"',
)
_SUBSTITUTION_BODIES = (
    "fix",
    "foo )\n{marker}",
    "- 1) keep `{marker}` asking",
    "fix (#31)\n{marker}",
    "it's\n{marker}",
    "foo\\\n#)\n{marker}",
    '"it\'s )"\n{marker}',
    "# )\n{marker}",
    "a;#)\n{marker}",
    '"${{a:-\'"\'}}" )\n{marker}',
)
_REPLACEMENT = "\ufffd"
_MARK_REPLACEMENTS = {code: _REPLACEMENT for code in (*range(0x09), *range(0x0E, 0x12))}
_ANSI_C_ESCAPES = (
    "\\u0045",
    "\\U0001F600",
    "\\cA",
    "\\q",
    "\\x41",
    "\\101",
    "\\501",
    "E\\x00F",
    "\\e",
    "\\c",
    "a\\c",
    "a\\c\\\\z",
    "\\b\\x04",
)
_WORDS_READ_AS_PROGRAMS = {
    "a[\"0\"]'=1'": "a[0]=1",
    "i='0]=1'; a[$i]": "a[0]=1]",
    "'a[0]=1'": "a[0]=1",
    'X["]"]=1 true': "X[]]=1",
    "X[\\]]=1 true": "X[]]=1",
    "env =true true": "=true",
}
_ELEMENT_ASSIGNMENTS = (
    'a["k"]=1 git status',
    "X[1]\\\n=1 git status",
    "X\\\n[1]=1 git status",
    "X[${a:-'}'}]=1 git status",
    "typeset -A a; k='['; a[$k]=1 git status",
    "env 'a b=1' git status",
    "sudo 'a b=1' git status",
)


def _run_shells(text: str, folder: str) -> dict[str, bytes]:
    """What each shell this computer has prints for the text, run in the folder with no startup files."""
    environment = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "en_US.UTF-8"}
    commands = {name: command for name, command in _SHELL_COMMANDS.items() if os.path.exists(command[0])}

    return {
        name: subprocess.run(
            list(command) if name in _INPUT_READING_SHELLS else [*command, text],
            cwd=folder,
            env=environment,
            input=text.encode() if name in _INPUT_READING_SHELLS else b"",
            capture_output=True,
            timeout=_SHELL_SECONDS,
            check=False,
        ).stdout
        for name, command in commands.items()
    }


class ShellSnapshotChoiceTest(unittest.TestCase):
    """The hook cannot tell which shell snapshot a line's shell sources, so the line is read as the shell of every one
    in the folder would run it, whatever its age (batch task 감17, 2026-12-31: the five newest by modification time
    left out the snapshot of the oldest running session)."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name)
        self.snapshots = self.config / "shell-snapshots"
        self.snapshots.mkdir()

    def test_every_snapshot_is_read_whatever_its_age(self) -> None:
        """The snapshot with the push alias is the oldest of seven, which the five newest left out."""
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- gp='git push --force'\n", age=600)
        for index in range(6):
            self._write_snapshot(f"snapshot-zsh-b{index}.sh", f"alias -- gp='git status'\n# {index}\n", age=index)
        argvs = [call.argv for call in expand_shell_command("gp", WORK_DIRECTORY, self.config)]

        self.assertIn(["git", "push", "--force"], argvs)
        self.assertIn(["git", "status"], argvs)

    def test_the_reading_does_not_follow_modification_times(self) -> None:
        texts = {
            "snapshot-zsh-a.sh": "alias -- gp='git push --force'\nship () {\n\tgit push origin main\n}\n",
            "snapshot-zsh-b.sh": "alias -- gp='git status'\nship () {\n\tgit log\n}\n",
        }
        readings: list[list[CommandCall]] = []

        for ages in ((10, 20), (20, 10)):
            for (name, text), age in zip(texts.items(), ages):
                self._write_snapshot(name, text, age=age)
            readings.append(expand_shell_command("gp; ship", WORK_DIRECTORY, self.config))

        self.assertEqual(readings[0], readings[1])
        self.assertIn(["git", "push", "origin", "main"], [call.argv for call in readings[0]])

    def test_an_alias_one_snapshot_lacks_also_runs_as_a_command(self) -> None:
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- gs='git status'\n")
        self._write_snapshot("snapshot-zsh-b.sh", "alias -- ll='ls -l'\n")
        argvs = [call.argv for call in expand_shell_command("gs", WORK_DIRECTORY, self.config)]

        self.assertEqual(argvs, [["git", "status"], ["gs"]])

    def test_each_different_snapshot_s_definitions_are_read_apart(self) -> None:
        """The line is read as each shell alone would run it, so no reading mixes two snapshots' definitions, and a
        snapshot that defines the same as another, as one that differs only in its other lines, is read once (review
        of plan-shell-snapshot-choice v1, 2026-12-31)."""
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- hook='~/.claude/hooks/a.py'\nalias -- one='git status'\n")
        self._write_snapshot("snapshot-zsh-b.sh", "alias -- hook='~/.claude/hooks/a.py -v'\n")
        self._write_snapshot("snapshot-zsh-c.sh", "export PATH=/bin\nalias -- hook='~/.claude/hooks/a.py -v'\n")
        self._write_snapshot("snapshot-zsh-d.sh", "alias -- gp=ship\n")
        self._write_snapshot("snapshot-zsh-e.sh", "ship () {\n\tgit push\n}\n")
        calls = expand_shell_command("hook; gp", WORK_DIRECTORY, self.config)
        listed = list_snapshot_definitions(self.config)

        self.assertEqual(
            [call.argv for call in calls],
            [["~/.claude/hooks/a.py"], ["gp"], ["~/.claude/hooks/a.py", "-v"], ["hook"], ["ship"]],
        )
        self.assertEqual(
            listed,
            [
                ShellDefinitions({"hook": "~/.claude/hooks/a.py", "one": "git status"}, {}),
                ShellDefinitions({"hook": "~/.claude/hooks/a.py -v"}, {}),
                ShellDefinitions({"gp": "ship"}, {}),
                ShellDefinitions({}, {"ship": "\tgit push"}),
            ],
        )
        self.assertEqual(list_snapshot_definitions(self.config / "missing"), [ShellDefinitions({}, {})])

    def test_a_function_runs_where_an_alias_of_its_name_is_not_defined(self) -> None:
        """A shell whose snapshot lacks the alias runs the function of that name another snapshot holds (review of
        plan-shell-snapshot-choice v1, 2026-12-31)."""
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- ship='echo safe'\n")
        self._write_snapshot("snapshot-zsh-b.sh", "ship () {\n\tgit push --force origin main\n}\n")
        argvs = [call.argv for call in expand_shell_command("ship", WORK_DIRECTORY, self.config)]

        self.assertIn(["echo", "safe"], argvs)
        self.assertIn(["git", "push", "--force", "origin", "main"], argvs)

    def test_quoted_alias_names_are_read_as_the_shell_reads_them(self) -> None:
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- 'gp'='git push --force'\n")
        argvs = [call.argv for call in expand_shell_command("gp", WORK_DIRECTORY, self.config)]

        self.assertEqual(argvs, [["git", "push", "--force"]])

    def test_functions_each_shell_writes_through_eval_are_read(self) -> None:
        """Claude Code's bash snapshots, and its zsh ones in some settings, write each function as
        `eval <printf %q of its definition> > /dev/null 2>&1` (its snapshot script, 2.1.357, read 2026-12-31); the
        text here is what this computer's shells print for that."""
        definition = "ship() { local target=\"$1\"; git push --force origin \"$target\"; echo 'done'; }; "
        printers = {
            "bash": definition + "printf 'eval %q > /dev/null 2>&1\\n' \"$(declare -f ship)\"",
            "zsh": definition + "printf 'eval %q > /dev/null 2>&1\\n' \"$(typeset -f ship)\"",
        }

        for shell, printer in printers.items():
            with self.subTest(shell=shell):
                text = subprocess.run([shell, "-c", printer], capture_output=True, text=True, check=True).stdout
                sourced = subprocess.run(
                    [shell, "-c", f"{text}\ntypeset -f ship"], capture_output=True, text=True, check=False
                )
                self._write_snapshot("snapshot-x.sh", text)
                argvs = [call.argv for call in expand_shell_command("ship main", WORK_DIRECTORY, self.config)]

                self.assertIn("git push --force", sourced.stdout)
                self.assertIn(["git", "push", "--force", "origin", "main"], argvs)

    def test_an_evaluated_function_runs_to_its_last_brace(self) -> None:
        """A here-document line that is a lone brace does not end a function written through `eval`, and the
        `eval --` form reads the same (review of plan-shell-snapshot-choice v1, 2026-12-31)."""
        definition = "ship() { cat <<'EOF'\n}\nEOF\ngit push --force origin main; }; "
        printers = {
            "eval": definition + "printf 'eval %q > /dev/null 2>&1\\n' \"$(declare -f ship)\"",
            "eval --": definition + "printf 'eval -- %q > /dev/null 2>&1\\n' \"$(declare -f ship)\"",
        }

        for form, printer in printers.items():
            with self.subTest(form=form):
                text = subprocess.run(["bash", "-c", printer], capture_output=True, text=True, check=True).stdout
                self._write_snapshot("snapshot-x.sh", text)
                argvs = [call.argv for call in expand_shell_command("ship", WORK_DIRECTORY, self.config)]

                self.assertIn(["git", "push", "--force", "origin", "main"], argvs)

    def test_a_function_printed_with_a_here_document_runs_to_the_brace_that_closes_it(self) -> None:
        """zsh's `typeset -f` and bash's `declare -f` print a here-document's lines as written, so one that is a lone
        brace is not the function's end (review of plan-shell-snapshot-choice v2, 2026-12-31)."""
        definition = "ship() {\ncat <<'EOF'\n}\nEOF\ngit push --force origin main\n}\n"
        printers = {"bash": definition + "declare -f ship", "zsh": definition + "typeset -f ship"}

        for shell, printer in printers.items():
            with self.subTest(shell=shell):
                text = subprocess.run([shell, "-c", printer], capture_output=True, text=True, check=True).stdout
                self._write_snapshot("snapshot-x.sh", f"{text}alias -- gp='git status'\n")
                argvs = [call.argv for call in expand_shell_command("ship; gp", WORK_DIRECTORY, self.config)]

                self.assertIn("\n}\n", text)
                self.assertIn(["git", "push", "--force", "origin", "main"], argvs)
                self.assertIn(["git", "status"], argvs)

    def test_a_call_the_readings_agree_on_is_listed_as_often_as_one_shell_runs_it(self) -> None:
        """Each reading numbers its processes from one, so a call in a process two readings agree on is listed once,
        and a call one shell runs twice stays twice (review of plan-shell-snapshot-choice v2, 2026-12-31)."""
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- w='touch f'\n")
        self._write_snapshot("snapshot-zsh-b.sh", "alias -- w='touch f; touch f'\n")
        calls = expand_shell_command("bash -c 'git status'; w", WORK_DIRECTORY, self.config)

        self.assertEqual([call.argv for call in calls].count(["git", "status"]), 1)
        self.assertEqual([call.argv for call in calls].count(["touch", "f"]), 2)

    def test_a_snapshot_gone_after_the_listing_is_left_out(self) -> None:
        self._write_snapshot("snapshot-zsh-a.sh", "alias -- gp='git push'\n")
        self._write_snapshot("snapshot-zsh-b.sh", "alias -- gp='git status'\n")
        read_bytes = Path.read_bytes

        def read_unless_gone(path: Path) -> bytes:
            if path.name == "snapshot-zsh-b.sh":
                raise FileNotFoundError(path)
            else:
                return read_bytes(path)

        with mock.patch.object(Path, "read_bytes", read_unless_gone):
            argvs = [call.argv for call in expand_shell_command("gp", WORK_DIRECTORY, self.config)]

        self.assertEqual(argvs, [["git", "push"]])

    def test_a_snapshot_that_cannot_be_read_stops_the_reading(self) -> None:
        denied = mock.patch.object(Path, "read_bytes", side_effect=PermissionError("denied"))

        self._write_snapshot("snapshot-zsh-a.sh", "alias -- gp='git push'\n")
        with denied, self.assertRaises(PermissionError):
            expand_shell_command("gp", WORK_DIRECTORY, self.config)

    def _write_snapshot(self, name: str, text: str, age: int = 0) -> None:
        path = self.snapshots / name
        moment = 1_800_000_000 - age

        path.write_text(text, encoding="utf-8")
        os.utime(path, (moment, moment))


class RealShellAgreementTest(unittest.TestCase):
    """The parser reads folder moves, here-documents, substitutions, and `$'…'` quotes as the shells on this computer
    run them, macOS's bash 3.2 and sh, and zsh without the user's `autocd` and, reading its input as in a terminal,
    with it: a folder it names is the one every shell reaches, and every command a shell runs is among its calls
    (plan-command-reading-gaps, 2026-12-23)."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name).resolve()

        self.addCleanup(temporary.cleanup)
        for folder in ("own/sub", "own/-x", "other/sub"):
            (root / folder).mkdir(parents=True)
        self.own = str(root / "own")

    def test_a_folder_the_parser_names_is_the_one_every_shell_reaches(self) -> None:
        for move in [*_FOLDER_MOVES_KNOWN, *_FOLDER_MOVES_UNKNOWN]:
            with self.subTest(move=move):
                outputs = _run_shells(f"{move} >/dev/null 2>&1\npwd", self.own)
                reached = _read_reached_folders(outputs)
                calls = expand_shell_command(f"{move}\ntouch a", self.own, NO_CONFIG_DIRECTORY)
                touch = next(call for call in calls if call.argv == _TOUCH_ARGV)

                self.assertEqual(touch.cwd is not None, move in _FOLDER_MOVES_KNOWN)
                if touch.cwd is not None:
                    self.assertEqual(reached, {touch.cwd})

    def test_a_cd_that_may_fail_leaves_the_shell_in_either_folder(self) -> None:
        """A folder that cannot be entered now makes the `cd` fail where it is still missing when the line runs, as
        every shell here shows, so the next command may run in it or where the shell was."""
        for move in _FOLDER_MOVES_EITHER:
            with self.subTest(move=move):
                outputs = _run_shells(f"{move} >/dev/null 2>&1\npwd", self.own)
                reached = _read_reached_folders(outputs)
                calls = expand_shell_command(f"{move}\ntouch a", self.own, NO_CONFIG_DIRECTORY)
                folders = _list_touch_folders(calls)

                self.assertEqual(len(folders), 2)
                self.assertLessEqual(reached, folders)

    def test_a_folder_autocd_or_chdir_may_reach_is_one_of_two(self) -> None:
        """zsh's `autocd`, which runs a folder's name as a `cd` when zsh reads its input, and its `chdir`, which bash
        lacks, leave the shell in that folder or where it was, both of which the parser keeps known."""
        for move in _FOLDER_MOVES_MAYBE:
            with self.subTest(move=move):
                outputs = _run_shells(f"{move}\npwd", self.own)
                reached = _read_reached_folders(outputs)
                calls = expand_shell_command(f"{move}\ntouch a", self.own, NO_CONFIG_DIRECTORY)
                folders = _list_touch_folders(calls)

                self.assertEqual(len(reached), 2)
                self.assertEqual(reached, folders)

    def test_a_cd_that_may_fail_from_a_guessed_folder_keeps_the_guess(self) -> None:
        """Where the parser only guesses the folder, a `cd` that may fail keeps the guess it starts from."""
        for move in _FOLDER_MOVES_GUESSED:
            with self.subTest(move=move):
                outputs = _run_shells(f"{move} >/dev/null 2>&1\npwd", self.own)
                reached = _read_reached_folders(outputs)
                calls = expand_shell_command(f"{move}\ntouch a", self.own, NO_CONFIG_DIRECTORY)
                places = {folder for call in calls if call.argv == _TOUCH_ARGV for folder in _list_call_places(call)}

                self.assertLessEqual(reached, places)

    def test_a_part_after_and_or_runs_in_the_folder_the_cd_result_leads_to(self) -> None:
        cases = {
            "cd missing && touch a": {os.path.join(self.own, "missing")},
            "cd missing || touch a": {self.own},
            "! cd missing && touch a": {self.own},
            "mkdir made && cd made && touch a": {os.path.join(self.own, "made")},
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                calls = expand_shell_command(command, self.own, NO_CONFIG_DIRECTORY)

                self.assertEqual(_list_touch_folders(calls), expected)

    def test_a_tilde_folder_only_the_run_knows_is_read_as_unknown(self) -> None:
        """`~-`, a folder-stack place, and an unknown name are folders only the run knows, `~+` is the folder the shell
        is in, and a `cd` to one of the first leaves the folder unknown, while a variable keeps the home folder its
        unquoted `~` named when it was set."""
        calls = expand_shell_command("touch ~-/a ~1/b ~nosuchuser0/c ~+/d '~-/e'", self.own, NO_CONFIG_DIRECTORY)
        moved = expand_shell_command("cd sub; cd ..; cd ~-; touch a", self.own, NO_CONFIG_DIRECTORY)
        home = expand_shell_command('W=~; cd "$W"; touch a', self.own, NO_CONFIG_DIRECTORY)
        touch = next(call for call in moved if call.argv == _TOUCH_ARGV)

        self.assertEqual(calls[0].dynamic_words, frozenset({1, 2, 3}))
        self.assertEqual(calls[0].argv[4:], [os.path.join(self.own, "d"), "~-/e"])
        self.assertEqual((touch.cwd, touch.cwd_candidates, touch.cwd_guesses), (None, (), ()))
        self.assertEqual([call.cwd for call in home if call.argv == _TOUCH_ARGV], [os.path.expanduser("~")])

    def test_a_surrogate_code_reads_as_a_replacement_character(self) -> None:
        """zsh writes a surrogate's code as bytes no text holds, which the hook could not encode again."""
        calls = expand_shell_command("printf %s $'\\uD800'", self.own, NO_CONFIG_DIRECTORY)

        self.assertIn(_REPLACEMENT, {call.argv[2] for call in calls})

    def test_a_word_the_shells_read_as_a_command_is_no_assignment(self) -> None:
        """bash and zsh tell an element assignment from a command by the word as the line writes it, before they
        expand it, counting only the brackets as written, and `env` and `sudo` set any word with an `=` past its first
        character before the program as a variable."""
        for line, program in _WORDS_READ_AS_PROGRAMS.items():
            with self.subTest(line=line):
                calls = expand_shell_command(line, self.own, NO_CONFIG_DIRECTORY)

                self.assertIn(program, [call.argv[0] for call in calls if call.argv])
        for line in _ELEMENT_ASSIGNMENTS:
            with self.subTest(line=line):
                calls = expand_shell_command(line, self.own, NO_CONFIG_DIRECTORY)

                self.assertIn(["git", "status"], [call.argv for call in calls])

    def test_a_variable_env_or_sudo_sets_reaches_the_shell_it_runs(self) -> None:
        """`env` and `sudo` give the program they run the variables the line sets for it, which a shell it starts
        reads, except a word whose name no shell takes, as `F[0]`, which leaves `F` as it was."""
        cases = {
            "F=--dry-run; sudo F=--force sh -c 'git push origin HEAD $F'": "--force",
            "F=--dry-run; env F=--force sh -c 'git push origin HEAD $F'": "--force",
            "export F=--force; env 'F[0]=--dry-run' sh -c 'git push origin HEAD $F'": "--force",
            "export F=--force; sudo 'F[0]=--dry-run' sh -c 'git push origin HEAD $F'": "--force",
        }

        for line, option in cases.items():
            with self.subTest(line=line):
                calls = expand_shell_command(line, self.own, NO_CONFIG_DIRECTORY)

                self.assertIn(["git", "push", "origin", "HEAD", option], [call.argv for call in calls])

    def test_a_cd_to_a_missing_folder_names_it_and_its_remotes_are_unknown(self) -> None:
        """The shell stays where it was unless an earlier command makes the folder, so the next command runs in either,
        and the missing folder's repository counts as unknown, so a pull-request write there asks (2026-12-23)."""
        calls = expand_shell_command("cd missing; touch a", self.own, NO_CONFIG_DIRECTORY)
        folders = [call.cwd for call in calls if call.argv == _TOUCH_ARGV]

        self.assertEqual(folders, [os.path.join(self.own, "missing"), self.own])
        self.assertIsNone(_list_remote_repositories(folders[0]))

    def test_every_command_a_shell_runs_after_a_here_document_is_read(self) -> None:
        for delimiter, end in itertools.product(_HEREDOC_DELIMITERS, _HEREDOC_ENDS):
            text = f"cat <<{delimiter}\nfix\n{end}\n{_MARKER}\n"

            with self.subTest(text=text):
                self._check_marker_agrees(text)

    def test_every_command_a_shell_runs_after_a_substitution_is_read(self) -> None:
        for form, body in itertools.product(_SUBSTITUTION_FORMS, _SUBSTITUTION_BODIES):
            text = form.format(body=body.format(marker=_MARKER), marker=_MARKER)

            with self.subTest(text=text):
                self._check_marker_agrees(text)

    def test_a_plain_substitution_of_a_quoted_here_document_runs_nothing_else(self) -> None:
        calls = expand_shell_command(_SUBSTITUTION_FORMS[0].format(body="fix (a)"), self.own, NO_CONFIG_DIRECTORY)

        self.assertEqual([call.argv for call in calls if call.argv], [["cat"]])

    def test_every_text_a_shell_gives_an_ansi_c_quote_is_read(self) -> None:
        for escape in _ANSI_C_ESCAPES:
            text = f"printf %s $'{escape}'"

            with self.subTest(text=text):
                outputs = _run_shells(text, self.own)
                calls = expand_shell_command(text, self.own, NO_CONFIG_DIRECTORY)
                read = {call.argv[2] for call in calls}
                shown = {
                    output.decode("utf-8", "surrogateescape").translate(_MARK_REPLACEMENTS)
                    for output in outputs.values()
                }
                unread = shown - read

                self.assertTrue(not unread or DYNAMIC_PLACEHOLDER in read, f"{unread} not read")

    def _check_marker_agrees(self, text: str) -> None:
        outputs = _run_shells(text, self.own)
        runners = [name for name, output in outputs.items() if _MARKER_OUTPUT in output.decode().splitlines()]
        calls = expand_shell_command(text, self.own, NO_CONFIG_DIRECTORY)
        is_read = any(call.argv == _MARKER.split() for call in calls)

        self.assertTrue(is_read or not runners, f"{runners} ran it")


def _read_reached_folders(outputs: dict[str, bytes]) -> set[str]:
    """The folders the shells printed last, one per shell."""
    return {output.decode().strip().splitlines()[-1] for output in outputs.values()}


def _list_touch_folders(calls: list[CommandCall]) -> set[str | None]:
    return {call.cwd for call in calls if call.argv == _TOUCH_ARGV}


def _list_call_places(call: CommandCall) -> tuple[str, ...]:
    """The folders a call may run in or, where the parser only guesses, those it most likely runs in."""
    return (call.cwd,) if call.cwd is not None else (*call.cwd_candidates, *call.cwd_guesses)


def _read_nothing(name: str) -> str | None:
    return None


def _read_status_alias(work_dir: str | None, name: str) -> str | None:
    return "status" if name == "zz" else None


def _list_none(work_dir: str) -> None:
    return None


def _patch_git_output(**behavior: object) -> mock._patch_dict:
    """Replace the Git reader in the globals the parser's functions use, since another test module may load the
    parser again under the same name, leaving `mock.patch("shell_command...")` on a module these functions do not
    use (full test run, 2026-12-03)."""
    return mock.patch.dict(_list_git_settings_files.__globals__, {"_read_git_output": mock.Mock(**behavior)})


def _read_nothing_for(work_dir: str | None, name: str) -> str | None:
    return None


if __name__ == "__main__":
    unittest.main()
