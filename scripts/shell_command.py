"""Expand a shell command line into the simple commands it would run.

PreToolUse hooks use this to see through quoting, chaining, command
substitution, here-documents, shell aliases and functions, wrappers
such as sudo or env, and commands handed to another shell (sh -c,
eval, source, shell scripts, git aliases). Expansion is conservative:
a construct that cannot be resolved still yields every command it
might run, and ExpansionLimitError is raised instead of giving up
silently when the expansion grows too deep.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fnmatch
import functools
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, TypeVar, Union
from urllib.parse import SplitResult, urlsplit

from patch_files import PATCH_PROGRAMS, PatchError, PatchFile, read_patch
from remote_hosts import (
    RSYNC_SCHEME,
    SECURE_COPY_SCHEME,
    SSH_PROGRAM,
    CopyTarget,
    HostJudge,
    place_copy_operand,
    read_copy_target,
    read_ssh_target,
)
from secret_files import is_secret_variable_name, names_secret_variable
from secret_paths import clear_resolved_stores, find_file_secret
from secret_text import list_assignment_spans

_Value = TypeVar("_Value")


GitAliasReader = Callable[[Optional[str], str], Optional[str]]
GhAliasReader = Callable[[str], Optional[str]]
TextFileReader = Callable[[str], Optional[str]]

VARIABLE_MARK = "\x00"
UNKNOWN_MARK = "\x01"
TEMP_FILE_MARK = "\x02"
SPLIT_VARIABLE_MARK = "\x03"
FIELD_BREAK = "\x04"
DYNAMIC_PART_MARK = "\x05"
ELEMENT_MARK = "\x06"
EMPTY_LIST_MARK = "\x07"
OPEN_COUNT_MARK = "\x08"
FORWARDED_MARK = "\x0e"
NUMBER_MARK = "\x0f"
DEFERRED_MARK = "\x10"
MATH_NUMBER_MARK = "\x11"
PARSER_MARKS = (
    VARIABLE_MARK,
    UNKNOWN_MARK,
    TEMP_FILE_MARK,
    SPLIT_VARIABLE_MARK,
    FIELD_BREAK,
    DYNAMIC_PART_MARK,
    ELEMENT_MARK,
    EMPTY_LIST_MARK,
    OPEN_COUNT_MARK,
    FORWARDED_MARK,
    NUMBER_MARK,
    DEFERRED_MARK,
    MATH_NUMBER_MARK,
)
NUMBER_PART = UNKNOWN_MARK + NUMBER_MARK
MATH_NUMBER_PART = UNKNOWN_MARK + MATH_NUMBER_MARK
DEFERRED_PART = UNKNOWN_MARK + DEFERRED_MARK
MARK_CHARACTERS = (
    VARIABLE_MARK,
    UNKNOWN_MARK,
    TEMP_FILE_MARK,
    SPLIT_VARIABLE_MARK,
    FIELD_BREAK,
    DYNAMIC_PART_MARK,
    ELEMENT_MARK,
    EMPTY_LIST_MARK,
    OPEN_COUNT_MARK,
    FORWARDED_MARK,
    NUMBER_MARK,
    DEFERRED_MARK,
    MATH_NUMBER_MARK,
)
WORD_PLACE_MARKS = (DYNAMIC_PART_MARK, ELEMENT_MARK, EMPTY_LIST_MARK, OPEN_COUNT_MARK, FORWARDED_MARK)
VALUE_KIND_MARKS = (NUMBER_MARK, DEFERRED_MARK, MATH_NUMBER_MARK)
DYNAMIC_PLACEHOLDER = "${...}"
ANY_MESSAGE_PATTERN = re.compile(b"")
ZSH_SYNTAX_ERROR_PATTERN = re.compile(rb"parse error|unmatched |closing brace expected")
SYNTAX_CHECKERS = (
    ("bash", ("--norc", "--noprofile", "-n"), ANY_MESSAGE_PATTERN),
    ("zsh", ("-f", "-n"), ZSH_SYNTAX_ERROR_PATTERN),
)
SYNTAX_CHECK_SECONDS = 2
SYNTAX_CHECK_CACHE_SIZE = 256
MAX_SYNTAX_CHECKS = 64
MARK_CHARACTER_PATTERN = re.compile(f"[{re.escape(''.join(MARK_CHARACTERS))}]")
MARK_STAND_IN = "x"
UNKNOWN_TEXT_START = "$"
COMMAND_SUBSTITUTION_OPEN = "$("
BACKTICK = "`"
BACKSLASH = "\\"
HEREDOC_QUOTE_PATTERN = re.compile(r'\\[\s\S]|"')
HEREDOC_QUOTE_ESCAPES = {'"': '\\"', '\\"': '\\\\\\"'}
LINE_BREAK = "\n"
NULL_CHARACTER = "\x00"
TEXT_ENCODING = "utf-8"
REPLACE_ERRORS = "replace"
GIT_CONFIG_FOUND = 0
GIT_CONFIG_NOT_FOUND = 1
_HEREDOC_EXPANSION_MARKS = ("$", BACKTICK, BACKSLASH)
VARIABLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FOR_WORD = "for"
SELECT_WORD = "select"
LOOP_KEYWORDS = frozenset({FOR_WORD, SELECT_WORD})
INPUT_READER_NAMES = frozenset({"read", "mapfile", "readarray"})
CURRENT_SHELL_PIPE_SHELLS = frozenset({"zsh", "ksh"})
LAST_WORD_SHELLS = frozenset({"bash", "zsh"})
GETOPTS_NAME = "getopts"
READ_NAME = "read"
REPLY_VARIABLE = "REPLY"
PRINTF_NAME = "printf"
PRINT_NAME = "print"
VARIABLE_OPTION = "-v"
VARIABLE_NAME_OPTIONS = frozenset({VARIABLE_OPTION, "-a"})
READER_OPTIONS_WITH_VALUE = {
    READ_NAME: frozenset({"-a", "-d", "-i", "-n", "-N", "-p", "-t", "-u"}),
    "mapfile": frozenset({"-C", "-c", "-d", "-n", "-O", "-s", "-u"}),
    "readarray": frozenset({"-C", "-c", "-d", "-n", "-O", "-s", "-u"}),
}
MAX_EXPANSION_DEPTH = 12
# uv's installer, the largest script a guarded line has run, follows 11,464 commands; the limit leaves it about 40%
# room (measured 2026-12-17).
MAX_EXPANDED_COMMANDS = 16000
MAX_SCRIPT_BYTES = 256 * 1024
_KNOWN_APP_LAUNCHERS = ("/Applications/Orca.app/Contents/Resources/bin/orca",)
_LAUNCHER_PROGRAM_VARIABLES = ("ORCA_CLI_COMMAND",)
_LAUNCHER_DATA_VARIABLES = ("ORCA_USER_DATA_PATH",)
_LAUNCHER_HOME_DATA_FOLDERS = ("Library/Application Support/Orca", "Library/Application Support/orca")
_LAUNCHER_RUNTIME_FOLDER = "runtime/bun-aot"
_LAUNCHER_INTERPRETER = "/usr/bin/env"
_LAUNCHER_SHELL_NAME = "bash"
_APP_BUNDLE_SUFFIX = ".app"
GIT_TIMEOUT_SECONDS = 3
SNAPSHOT_DIRECTORY_NAME = "shell-snapshots"
SNAPSHOT_FILE_PATTERN = "snapshot-*.sh"
_SUBSHELL_NUMBERS = itertools.count(1)
_NESTING_NUMBERS = itertools.count(1)
_PROCESS_NUMBERS = itertools.count(1)
BLANK_CHARACTERS = " \t"
WORD_BREAK_CHARACTERS = frozenset(" \t\n;&|()")
GLOB_ALTERNATIVE = "|"
GLOB_WORD_ENDS = frozenset(";&")
GLOB_QUALIFIER_CODE_CHARACTERS = frozenset("e+$`")
GLOB_FLAGS_START = "#"
EXPLICIT_QUALIFIERS_START = "#q"
GROUP_DEPTH_CHANGES = {"(": 1, ")": -1}
PROCESS_SUBSTITUTION_STARTS = ("<(", ">(")
ZSH_PROCESS_SUBSTITUTION_START = "=("
_EQUALS_PROGRAM_PATTERN = re.compile(r"=[A-Za-z0-9_\"'\\$]")
DOLLAR_GLOB_SUBST_PATTERN = re.compile(r"\$[\^=~]*~")
DOLLAR_FLAGGED_NAME_PATTERN = re.compile(r"\$([\^=~]+(?:[A-Za-z_][A-Za-z0-9_]*|[1-9][0-9]*|[0@*#?$!-]))")
ZSH_SPLITTING_PARAMETER_PATTERN = re.compile(r"([\^=~#+]*)(?:\(([^)]*)\))?([\^=~#+]*)")
ZSH_SPLITTING_FLAG_LETTERS = frozenset("sfzZ0@")
ZSH_SPLITTING_MARKS = frozenset("=^")
ZSH_SPLIT_FLAG = "="
ZSH_PARAMETER_SUFFIX_STARTS = ("[", ":")
PARAMETER_GLOB_SUBST_PATTERN = re.compile(r"(?:\([^)]*\))?[\^=~]*~")
PARAMETER_FLAGS_PATTERN = re.compile(r"[\^=~#]*\([^)]*\)")
GLOB_SUBST_OPTION = "globsubst"
OPTION_SETTING_COMMANDS = frozenset({"setopt", "unsetopt", "emulate"})
OPTION_PATTERN_CHARACTERS = frozenset("*?[")
TIME_WORD = "time"
REPEAT_WORD = "repeat"
ALWAYS_WORD = "always"
DASH_MODIFIER = "-"
COMMAND_END_CHARACTERS = frozenset(";&|)")
OPERATORS = (";;&", ";;", ";&", "&&", "||", "|&", "|", "&", ";")
PIPE_OPERATORS = frozenset({"|", "|&"})
REDIRECTION_PATTERN = re.compile(r"&>>|&>|\d*(?:<<<|<<-|<<|<>|<&|>&|>>|>\||<|>)")
HEREDOC_OPERATORS = frozenset({"<<", "<<-"})
# A here-document delimiter the lexer reads as the shells do, which expand nothing in it (review of the plan,
# 2026-12-23, after `<<"$?"` hid a command from the lexer).
_PLAIN_DELIMITER_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# How such a delimiter may be written: quotes and backslashes every shell reads alike, never `$'…'` or `$"…"`, which
# bash 3.2 and zsh read differently (review of the code, 2026-12-23).
_PLAIN_DELIMITER_SOURCE_PATTERN = re.compile(r"['\"\\A-Za-z0-9_]+")
# The characters of a here-document's text bash 3.2 reads while it looks for the end of `$(…)` (2026-12-23).
_BASH_SCANNED_CHARACTERS = frozenset("'\"`\\$")
# A `#` bash 3.2 takes for a comment while it looks for the end of `$(…)`: one that starts the text or a line or follows
# a blank, `)`, or another operator, to the end of its line (checked 2026-12-23; `(` before it keeps it text).
_BASH_COMMENT_PATTERN = re.compile(r"(?:^|(?<=[ \t);&|<>]))#[^\n]*", re.MULTILINE)
# The program `$(cat <<'EOF' … EOF)` runs, which prints the here-document's text (follow-up of 2026-12-22).
LITERAL_TEXT_PROGRAM = "cat"
FILE_OVERWRITE_OPERATOR = ">"
FILE_APPEND_OPERATOR = ">>"
FILE_CLOBBER_OPERATOR = ">|"
OUTPUTS_OVERWRITE_OPERATOR = "&>"
OUTPUTS_APPEND_OPERATOR = "&>>"
OUTPUT_COPY_OPERATOR = ">&"
READ_WRITE_OPERATOR = "<>"
FILE_READ_OPERATOR = "<"
FILE_REPLACING_OPERATORS = frozenset(
    {FILE_OVERWRITE_OPERATOR, FILE_CLOBBER_OPERATOR, OUTPUTS_OVERWRITE_OPERATOR, OUTPUT_COPY_OPERATOR}
)
FILE_APPEND_OPERATORS = frozenset({FILE_APPEND_OPERATOR, OUTPUTS_APPEND_OPERATOR})
FILE_WRITE_OPERATORS = FILE_REPLACING_OPERATORS | FILE_APPEND_OPERATORS | {READ_WRITE_OPERATOR}
FILE_READ_OPERATORS = frozenset({FILE_READ_OPERATOR, READ_WRITE_OPERATOR})
STANDARD_OUTPUT_DESCRIPTOR = "1"
READ_WRITE_OUTPUT_DESCRIPTORS = frozenset({STANDARD_OUTPUT_DESCRIPTOR})
TEE_APPEND_OPTION = "--append"
TEE_APPEND_LETTER = "a"
INPUT_DUPLICATION_OPERATOR = "<&"
STANDARD_INPUT_DESCRIPTORS = frozenset({"", "0"})
STANDARD_OUTPUT_DESCRIPTORS = frozenset({"", STANDARD_OUTPUT_DESCRIPTOR})
CLOSED_DESCRIPTOR_TARGET = "-"
NULL_DEVICE = "/dev/null"
DEVICE_FOLDER = "/dev/"
DUPLICATION_OPERATOR = ">&"
DUPLICATION_TARGET_PATTERN = re.compile(r"\d+-?|-")
NULL_DEVICE_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})
HERE_STRING_OPERATOR = "<<<"
STANDARD_INPUT_OPERATORS = HEREDOC_OPERATORS | FILE_READ_OPERATORS | {HERE_STRING_OPERATOR, INPUT_DUPLICATION_OPERATOR}
_PATCH_PROGRAM_WORDS = 2
_UNREAD_PATCH_ERROR = (
    "the patch reaches apply_patch from a file, another program, an unquoted here-document the shell expands, or"
    " words known only when the line runs"
)
NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ARRAY_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
SPECIAL_PARAMETER_CHARACTERS = frozenset("0123456789@*#?$!-")
NUMBER_PARAMETER_CHARACTERS = frozenset("#?$!")
POSITIONAL_FIRST_CHARACTERS = frozenset("123456789@*#")
POSITIONAL_NAME_PATTERN = re.compile(r"[1-9][0-9]*|[@*#]")
POSITIONAL_ALL = "@"
POSITIONAL_JOINED = "*"
POSITIONAL_COUNT = "#"
FORWARD_ALL_PATTERN = re.compile(r'1\+"\$(?:@|\{@\})"')
QUOTED_POSITIONAL_ALL = f"{VARIABLE_MARK}{POSITIONAL_ALL}{VARIABLE_MARK}"
SPLIT_POSITIONAL_LISTS = frozenset(
    {
        f"{SPLIT_VARIABLE_MARK}{POSITIONAL_ALL}{SPLIT_VARIABLE_MARK}",
        f"{SPLIT_VARIABLE_MARK}{POSITIONAL_JOINED}{SPLIT_VARIABLE_MARK}",
    }
)
GLOB_PATTERN = re.compile(r"[*?\[]")
_BRACE_EXPANSION = r"\{[^{}]*(?:,|\.\.)[^{}]*\}"
EXPANDING_PATTERN = re.compile(rf"[*?]|\[[^\]]+\]|{_BRACE_EXPANSION}")
_BRACE_PATTERN = re.compile(_BRACE_EXPANSION)
FIELD_SEPARATOR_VARIABLE = "IFS"
POSITIONAL_ARRAY_NAME = "argv"
POSITIONAL_ASSIGNMENT_PATTERN = re.compile(r"^(?:argv(?:\[[^\]]*\])?|[0-9]+)\+?=")
FUNCTION_HEADER_PATTERN = re.compile(r"\([ \t]*\)")
MAX_REPEATED_ROUNDS = 8
MAX_FILE_CONTENTS = 16
IF_WORD = "if"
THEN_WORD = "then"
ELIF_WORD = "elif"
ELSE_WORD = "else"
FI_WORD = "fi"
DO_WORD = "do"
DONE_WORD = "done"
MAX_FOLDER_CANDIDATES = 8
CASE_WORD = "case"
IN_WORD = "in"
CASE_HEADER_LENGTH = 3
HEADER_NAME_LENGTH = 2
ESAC_WORD = "esac"
GROUP_OPEN = "{"
GROUP_CLOSE = "}"
GROUP_OPEN_WORDS = frozenset({GROUP_OPEN})
BASH_CASE_CLOSERS = {IN_WORD: ESAC_WORD}
ZSH_CASE_CLOSERS = {**BASH_CASE_CLOSERS, GROUP_OPEN: GROUP_CLOSE}
CONDITIONAL_OPEN = "[["
CONDITIONAL_CLOSE = "]]"
CONDITIONAL_OPERATORS = ("&&", "||", "(", ")", "|", "&", "<", ">")
# Bash and zsh find the end of `$(( ))`, `(( ))`, `$[ ]`, and `${ }` by different rules (checked in bash 3.2 and zsh
# 5.9, 2026-12-01). In math bash skips quoted text and backtick substitutions and escapes any character after a
# backslash, where zsh reads quotes and backticks as plain characters and escapes only the characters below, the
# closing bracket, and in `$[ ]` any bracket. A `((` whose parenthesis closing the second `(` is not right before
# another `)` is a subshell or a command substitution in both, so `$(( ")" ))` runs `)` as a command in zsh.
ARITHMETIC_OPEN = "(("
ARITHMETIC_CLOSE = "))"
BRACKET_MATH_OPEN = "$["
ZSH_OUTPUT_BASE_OPEN = "[#"
BRACKET_MATH_CLOSE = "]"
PARAMETER_OPEN = "${"
PARAMETER_OPEN_PATTERN = re.compile(re.escape(PARAMETER_OPEN))
MATH_PARENTHESES = ("(", ")")
MATH_BRACKETS = ("[", BRACKET_MATH_CLOSE)
MATH_QUOTE_CHARACTERS = frozenset("'\"`")
TEXT_QUOTE_CHARACTERS = frozenset("'\"")
DOUBLE_QUOTE = '"'
DOUBLE_QUOTE_EXPANSION_CHARACTERS = frozenset("$`\\")
ZSH_MATH_ESCAPES = frozenset("$\\`\n")
ZSH_BRACKET_ESCAPES = frozenset("[](){}")
# Bash and zsh end `[[` and `]]` at a redirection too, as in `]]>out`, which writes `out` (checked 2026-12-01).
CONDITIONAL_BREAKS = WORD_BREAK_CHARACTERS | frozenset("<>")
CONDITIONAL_STOP = ";"
CONDITIONAL_WORD_LIMIT = 10_000
ARM_END = ";;"
CONDITION_LOOP_WORDS = frozenset({"while", "until"})
SHORT_LOOP_WORDS = LOOP_KEYWORDS | {"foreach"}
STRUCTURE_WORDS = CONDITION_LOOP_WORDS | {
    IF_WORD,
    THEN_WORD,
    ELIF_WORD,
    ELSE_WORD,
    FI_WORD,
    DO_WORD,
    DONE_WORD,
    ESAC_WORD,
    GROUP_OPEN,
    GROUP_CLOSE,
}
HEADER_OPENERS = LOOP_KEYWORDS | {CASE_WORD}
CASE_ARM_ENDS = frozenset({ARM_END, ";&", ";;&"})
AND_OPERATOR = "&&"
AND_OR_OPERATORS = frozenset({AND_OPERATOR, "||"})
BACKGROUND_OPERATOR = "&"
DO_STOPS = frozenset({DO_WORD})
DONE_STOPS = frozenset({DONE_WORD})
THEN_STOPS = frozenset({THEN_WORD})
ARM_STOPS = frozenset({ELIF_WORD, ELSE_WORD, FI_WORD})
FI_STOPS = frozenset({FI_WORD})
CASE_STOPS = frozenset({ESAC_WORD, ARM_END})
GROUP_STOPS = frozenset({GROUP_CLOSE})
TRAP_NAME = "trap"
TRAP_RESET_WORDS = frozenset({"-", ""})
TRAP_LIST_LETTERS = frozenset("lpP")
DECLARATION_NAMES = frozenset({"local", "typeset", "declare", "integer", "float", "readonly", "export"})
LOCAL_DECLARATION_NAMES = frozenset({"local", "typeset", "declare", "integer", "float"})
INTEGER_DECLARATION_LETTER = "i"
FLOAT_DECLARATION_LETTER = "F"
NUMBER_DECLARATION_LETTERS = {"integer": INTEGER_DECLARATION_LETTER, "float": FLOAT_DECLARATION_LETTER}
NUMBER_DECLARATION_NAMES = frozenset(NUMBER_DECLARATION_LETTERS)
EXPORT_DECLARATION_NAME = "export"
EXPORT_DECLARATION_LETTER = "x"
VALUE_KEEPING_DECLARATIONS = frozenset({EXPORT_DECLARATION_NAME, "readonly"})
LITERAL_DECLARATION_LETTERS = frozenset("rxg")
LISTING_DECLARATION_LETTERS = frozenset("pf")
FUNCTION_DECLARATION_LETTER = "f"
GLOBAL_DECLARATION_LETTER = "g"
LOCAL_NAME = "local"
CURRENT_SHELL_WRAPPERS = frozenset({"builtin", "command", "noglob", "nocorrect", TIME_WORD, DASH_MODIFIER})
FUNCTION_WRAPPERS = frozenset({"noglob", "nocorrect", TIME_WORD, DASH_MODIFIER})
LOOP_EXIT_NAMES = frozenset({"break", "continue"})
RETURN_NAME = "return"
REFERENCE_DECLARATION_LETTER = "n"
NAME_REFERENCE_KEY = f"{VARIABLE_MARK}name-reference"
_ANY_NAME_BOUND_KEY = f"{VARIABLE_MARK}any-name-bound"
_PREVIOUS_FOLDER_KEY = f"{VARIABLE_MARK}previous-folder"
_READING_KEYS = frozenset({_PREVIOUS_FOLDER_KEY})
SHIFT_NAME = "shift"
ZPARSEOPTS_NAME = "zparseopts"
_ZFORMAT_NAME = "zformat"
_ZSTYLE_NAME = "zstyle"
_STRFTIME_NAME = "strftime"
_VARED_NAME = "vared"
_ZSH_BINDER_NAMES = frozenset({_ZFORMAT_NAME, _ZSTYLE_NAME, _STRFTIME_NAME, _VARED_NAME})
_ZFORMAT_BINDING_OPTIONS = frozenset({"-f", "-a"})
_ZSTYLE_LOOKUP_OPTIONS = frozenset({"-s", "-b", "-a"})
_ZSTYLE_LIST_OPTION = "-g"
_STRFTIME_NAME_LETTERS = frozenset("s")
_ZPARSEOPTS_ARRAY_LETTERS = frozenset("aA")
_OPTIONS_END_WORDS = frozenset({"-", "--"})
SET_NAME = "set"
LET_NAME = "let"
TEST_NAMES = frozenset({"test", "["})
TEST_SEPARATORS = frozenset({"-a", "-o", "!", "(", ")", "]"})
TERMINAL_TEST_OPTION = "-t"
ARITHMETIC_TEST_OPERATORS = frozenset({"-eq", "-ne", "-lt", "-le", "-gt", "-ge"})
CONDITION_SEPARATORS = AND_OR_OPERATORS | {"!", "(", ")", CONDITIONAL_CLOSE}
INTEGER_DECLARATION_NAMES = LOCAL_DECLARATION_NAMES - NUMBER_DECLARATION_NAMES
MATH_DECLARATION_LETTERS = frozenset("iFE")
MATH_ATTRIBUTE_DECLARATIONS = INTEGER_DECLARATION_NAMES | VALUE_KEEPING_DECLARATIONS
ATTRIBUTE_REMOVAL_PREFIX = "+"
DECLARATION_OPTION_PREFIXES = "-+"
SUBSCRIPTED_NAME_SETTERS = INTEGER_DECLARATION_NAMES | {"export", READ_NAME, "unset", GETOPTS_NAME}
SUBSCRIPT_OPEN = "["
_LITERAL_SUBSCRIPT_MARKS = ('"', "'", "${", "`", "\\")
# A whole single-quoted span with no bracket, which both shells read as text inside a subscript, and the marks that
# may make bash's and zsh's ends of a subscript differ once such spans are left out.
_SUBSCRIPT_PLAIN_QUOTE_PATTERN = re.compile(r"(?<![$\\])'[^'\[\]]*'")
_SUBSCRIPT_UNIT_MARKS = ("'", '"', "`", "\\", "$(", "${", "[", "]")
SUBSCRIPT_CLOSE = "]"
LIST_SUBSCRIPTS = (POSITIONAL_ALL, POSITIONAL_JOINED)
SUBSCRIPT_START_PATTERN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*\[")
QUALIFIER_SUBSCRIPT_START_PATTERN = re.compile(re.escape(SUBSCRIPT_OPEN))
SUBSCRIPTED_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\[")
ELEMENT_ASSIGNMENT_OPERATOR_PATTERN = re.compile(r"\+?=")
SORT_PROGRAM = "sort"
_SORT_OUTPUT_OPTIONS = ("-o", "--output")
RG_PROGRAM = "rg"
_RG_PROGRAM_OPTIONS = ("--pre",)
# Programs that only read what they are given, which `command_reading.is_reading_call` and the launcher check share.
READING_PROGRAMS = frozenset(
    {
        "[",
        "[[",
        "b2sum",
        "basename",
        "break",
        "case",
        "cat",
        "cd",
        "cksum",
        "cmp",
        "column",
        "comm",
        "continue",
        "cut",
        "date",
        "declare",
        "df",
        "diff",
        "dirname",
        "du",
        "echo",
        "egrep",
        "exit",
        "export",
        "false",
        "fgrep",
        "file",
        "for",
        "getopts",
        "grep",
        "head",
        "jq",
        "local",
        "ls",
        "mapfile",
        "md5",
        "md5sum",
        "nl",
        "od",
        "pgrep",
        "popd",
        "printf",
        "ps",
        "pushd",
        "pwd",
        "read",
        "readarray",
        "readlink",
        "readonly",
        "realpath",
        "return",
        "rg",
        "select",
        "seq",
        "sha1sum",
        "sha224sum",
        "sha256sum",
        "sha384sum",
        "sha512sum",
        "shasum",
        "shift",
        "sleep",
        "stat",
        "tail",
        "test",
        "tr",
        "true",
        "typeset",
        "uname",
        "unset",
        "wc",
        "which",
    },
)
MATH_ASSIGNED_NAME_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_#${}`)])([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_$`])\s*(?:\[(?:[^\[\]]|\[[^\[\]]*\])*\])?\s*(?:<<|>>|\*\*|&&|\|\||\^\^|[-+*/%&^|])?=(?!=)|(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_$`])|(?<![A-Za-z0-9_#${}`)])([A-Za-z_][A-Za-z0-9_]*)\s*(?:\+\+|--)"
)
_MATH_EXPANDED_TARGET_PATTERN = re.compile(
    r"(?:[}`)]|\$[A-Za-z0-9_@*#?!$-]+)[A-Za-z0-9_]*\s*(?:\[(?:[^\[\]]|\[[^\[\]]*\])*\])?\s*(?:(?:<<|>>|\*\*|&&|\|\||\^\^|[-+*/%&^|])?=(?!=)|\+\+|--)|(?:\+\+|--)\s*[A-Za-z0-9_]*[$`]"
)
# Every name a math text may set, read loosely as before 2026-12-27, which also takes a name an expansion only spells
# out, as `V` in `$V = 1`, which sets `V` itself when it holds `V` (review of the code, 2026-12-27).
_MATH_TOUCHED_NAME_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_#])([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(?:<<|>>|[-+*/%&^|])?=(?!=)|(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*)\s*(?:\+\+|--)"
)
MATH_NAME_PATTERN = re.compile(r"(?<![A-Za-z0-9_#])[A-Za-z_][A-Za-z0-9_]*(?![A-Za-z0-9_])(?!\s*=(?!=))")
PARAMETER_FLAGS_PATTERN = re.compile(r"^\((?P<flags>[^)]*)\)")
PARAMETER_HEAD_PATTERN = re.compile(r"(?P<prefix>[#!]?)(?P<name>[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*])")
NESTED_PARAMETER_PATTERN = re.compile(r"\$\{?(?P<name>[A-Za-z_][A-Za-z0-9_]*)")
PARAMETER_DEFAULT_OPERATORS = frozenset("-=?+")
PARAMETER_OFFSET_SEPARATOR = ":"
INDIRECT_PREFIX = "!"
REEXPANSION_FLAG = "e"
ARITHMETIC_EXPANSION_OPEN = "$(("
_EXPANSION_STAND_IN = "$_"
EXPANSION_STARTS = ("$", BACKTICK)
REREAD_ORIGIN = "value read again"
ELEMENT_VALUES_SUFFIX = "[]"
ASSIGNMENT_PATTERN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=")
APPEND_ASSIGNMENT = "+="
MARKED_VARIABLE_PATTERN = re.compile(
    f"([{VARIABLE_MARK}{SPLIT_VARIABLE_MARK}])([A-Za-z_][A-Za-z0-9_]*|[1-9][0-9]*|[@*#])\\1",
)
FIELD_SEPARATOR_PATTERN = re.compile(r"[ \t\n]+")
ANSI_C_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}
ANSI_C_UNICODE_ESCAPES = frozenset({"u", "U"})
ANSI_C_CONTROL_ESCAPE = "c"
CONTROL_CHARACTER_BITS = 0x1F
MAX_CHARACTER_CODE = 0x10FFFF
REPLACEMENT_CHARACTER = "\ufffd"
MARK_REPLACEMENTS = {ord(mark): REPLACEMENT_CHARACTER for mark in PARSER_MARKS}
SURROGATE_CODES = range(0xD800, 0xE000)
BYTE_BITS = 0xFF
ANSI_C_QUOTE_OPEN = "$'"
LOCALE_QUOTE_OPEN = '$"'
LINE_CONTINUATION = "\\\n"
DOUBLE_QUOTE_ESCAPES = frozenset({"$", "`", '"', "\\"})
BASH_COMMENT_STARTS = frozenset({*BLANK_CHARACTERS, LINE_BREAK})
BASH_COMMENT_START = "#"
BASH_QUOTE_CHARACTERS = MATH_QUOTE_CHARACTERS
SINGLE_QUOTE = "'"
PARAMETER_CLOSE = GROUP_CLOSE
ANSI_C_NUMERIC_ESCAPE_PATTERN = re.compile(r"x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})")
ALIAS_LINE_PATTERN = re.compile(r"^alias (?:-- )?([^=\s]+)=(.*)$")
FUNCTION_START_PATTERN = re.compile(
    r"^(?:function\s+([^\s()]+)\s*(?:\(\))?|([^\s()]+)\s*\(\))\s*(\{)?\s*$"
)
FUNCTION_END_PATTERN = re.compile(r"^\}\s*$")
_FUNCTION_OPEN_BRACE = "{"
_EVALUATED_FUNCTION_LINE_PATTERN = re.compile(r"^eval (?:-- )?(.+) > /dev/null 2>&1$")
_SHELL_QUOTE_CHARACTERS = frozenset("'\"\\")
_HEREDOC_START_PATTERN = re.compile(r"(?<!<)<<-?(?!<)\s*['\"\\]?[A-Za-z_]")
FUNCTION_DEFINITION_PATTERN = re.compile(
    r"(?:function[ \t]+([A-Za-z_][A-Za-z0-9_.:-]*)(?:[ \t]*\([ \t]*\))?|([A-Za-z_][A-Za-z0-9_.:-]*)[ \t]*\([ \t]*\))\s*\{(?=\s)"
)
SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"})
SHELL_OPTIONS_WITH_ARGUMENT = frozenset({"--rcfile", "--init-file"})
NO_EXEC_LETTER = "n"
NO_EXEC_OPTION_NAME = "noexec"
INTERACTIVE_LETTER = "i"
UNKNOWN_PART_PATTERN = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z0-9_]+|.)?|[*?\[\]{}`]")
CURRENT_FOLDER_NAMES = frozenset({".", ".."})
PYTHON_PATTERN = re.compile(r"^python(?:\d+(?:\.\d+)?)?(?:\.exe)?$")
_PYTHON_FLAG_PATTERN = re.compile(r"-[bBdEhiIOPqRsSuvVx]+")
GIT_EXECUTABLES = frozenset({"git", "git.exe", "hub"})
GIT_REPOSITORY_OPTIONS = frozenset({"--git-dir", "--work-tree"})
GIT_OPTIONS_WITH_ARGUMENT = frozenset({
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--super-prefix",
})
GIT_BUILTIN_COMMANDS = frozenset({
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch",
    "bugreport", "bundle", "cat-file", "check-attr", "check-ignore",
    "check-mailmap", "check-ref-format", "checkout", "checkout-index",
    "cherry", "cherry-pick", "citool", "clean", "clone", "column", "commit",
    "commit-graph", "commit-tree", "config", "count-objects", "credential",
    "describe", "diagnose", "diff", "diff-files", "diff-index", "diff-tree",
    "difftool", "fast-export", "fast-import", "fetch", "fetch-pack",
    "filter-branch", "fmt-merge-msg", "for-each-ref", "for-each-repo",
    "format-patch", "fsck", "gc", "get-tar-commit-id", "grep", "gui",
    "hash-object", "help", "hook", "index-pack", "init", "instaweb",
    "interpret-trailers", "log", "ls-files", "ls-remote", "ls-tree",
    "mailinfo", "mailsplit", "maintenance", "merge", "merge-base",
    "merge-file", "merge-index", "merge-tree", "mergetool", "mktag", "mktree",
    "multi-pack-index", "mv", "name-rev", "notes", "pack-objects",
    "pack-refs", "patch-id", "prune", "prune-packed", "pull", "push",
    "range-diff", "read-tree", "rebase", "receive-pack", "reflog", "remote",
    "repack", "replace", "replay", "request-pull", "rerere", "reset",
    "restore", "rev-list", "rev-parse", "revert", "rm", "send-email",
    "send-pack", "shortlog", "show", "show-branch", "show-index", "show-ref",
    "sparse-checkout", "stage", "stash", "status", "stripspace", "submodule",
    "switch", "symbolic-ref", "tag", "unpack-file", "unpack-objects",
    "update-index", "update-ref", "update-server-info", "upload-archive",
    "upload-pack", "var", "verify-commit", "verify-pack", "verify-tag",
    "version", "whatchanged", "worktree", "write-tree",
})
GIT_ALIAS_PREFIX = "git-alias:"
GIT_SUBMODULE_FOREACH_OPTIONS = frozenset({"--recursive", "-q", "--quiet"})
GIT_REBASE_EXEC_OPTIONS = frozenset({"-x", "--exec"})
COPROCESS_WORD = "coproc"
RESERVED_LEADING_WORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!", "{", COPROCESS_WORD})
RESERVED_CLOSING_WORDS = frozenset({"fi", "done", "esac", "}", "]]"})
FUNCTION_KEYWORDS = frozenset({"function"})
COMMAND_START_WORDS = RESERVED_LEADING_WORDS | RESERVED_CLOSING_WORDS
TIMED_COMMAND_START_WORDS = COMMAND_START_WORDS | {TIME_WORD}
OPTION_END = "--"
SET_OPTION_END_WORDS = frozenset({OPTION_END, "-"})
SET_OPTION_NAME_LETTER = "o"
SET_ARRAY_LETTER = "A"
SUDO_OPTIONS_WITH_ARGUMENT = frozenset({
    "-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t",
    "--user", "--group", "--host", "--prompt", "--close-from", "--chdir",
    "--chroot", "--role", "--type", "--other-user", "--command-timeout",
})
EXEC_NAME = "exec"
EXEC_PROGRAM_NAME_OPTION = "-a"
PROGRAM_NAME_VARIABLE = "ARGV0"
CLAUDE_CODE_LINK = "~/.local/bin/claude"
CLAUDE_CODE_VERSIONS = "~/.local/share/claude/versions"
FIND_PROGRAM = "find"
GNU_FIND_PROGRAM = "gfind"
BFS_PROGRAM = "bfs"
EMBEDDED_TOOLS = {BFS_PROGRAM: FIND_PROGRAM, "ugrep": "ugrep"}
WRAPPER_OPTIONS_WITH_ARGUMENT = {
    DASH_MODIFIER: frozenset(),
    "nohup": frozenset(),
    "builtin": frozenset(),
    "noglob": frozenset(),
    "nocorrect": frozenset(),
    TIME_WORD: frozenset(),
    "unbuffer": frozenset(),
    "arch": frozenset(),
    "command": frozenset(),
    EXEC_NAME: frozenset({EXEC_PROGRAM_NAME_OPTION}),
    "nice": frozenset({"-n", "--adjustment"}),
    "caffeinate": frozenset({"-t", "-w"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "xcrun": frozenset({"-sdk", "--sdk", "-toolchain", "--toolchain"}),
    "doas": frozenset({"-u", "-C"}),
    "sudo": SUDO_OPTIONS_WITH_ARGUMENT,
}
WRAPPER_DIRECTORY_OPTIONS = frozenset({"-D", "--chdir"})
COMMAND_LOOKUP_OPTIONS = frozenset({"-v", "-V"})
TIMEOUT_NAMES = frozenset({"timeout", "gtimeout"})
TIMEOUT_OPTIONS_WITH_ARGUMENT = frozenset({"-s", "--signal", "-k", "--kill-after"})
ENV_OPTIONS_WITH_ARGUMENT = frozenset({"-u", "--unset", "-P"})
ENV_DIRECTORY_OPTIONS = frozenset({"-C", "--chdir"})
ENV_SHORT_SPLIT_OPTION = "-S"
ENV_SPLIT_OPTIONS = frozenset({ENV_SHORT_SPLIT_OPTION, "--split-string"})
ENV_IGNORE_ENVIRONMENT = "-"
ENV_LONG_UNSET_OPTION = "--unset"
ENV_CLEAR_OPTIONS = frozenset({"-i", "--ignore-environment", ENV_IGNORE_ENVIRONMENT})
ENV_UNSET_LETTER = "u"
ENV_CLEAR_LETTER = "i"
ENV_SWITCH_LETTERS = frozenset("0iv")
ENV_VARIABLE_START = "${"
ENV_ALL_OPTIONS_WITH_ARGUMENT = ENV_OPTIONS_WITH_ARGUMENT | ENV_DIRECTORY_OPTIONS | ENV_SPLIT_OPTIONS
XARGS_OPTIONS_WITH_ARGUMENT = frozenset({
    "-I", "-J", "-n", "-P", "-L", "-d", "-s", "-E", "-a", "-R", "-S",
    "--max-args", "--max-procs", "--max-lines", "--delimiter",
    "--max-chars", "--eof", "--arg-file",
})
XARGS_REPLACE_OPTIONS = ("-I", "-J")
XARGS_DEFAULT_REPLACE_OPTIONS = frozenset({"-i", "--replace"})
XARGS_SHORT_DEFAULT_REPLACE_OPTION = "-i"
XARGS_LONG_REPLACE_PREFIX = "--replace="
XARGS_GROUPING_OPTIONS = ("-L", "-l", "-n", "--max-lines", "--max-args")
XARGS_DEFAULT_REPLACEMENT = "{}"
XARGS_DEFAULT_COMMAND = "echo"
WATCH_OPTIONS_WITH_ARGUMENT = frozenset({"-n", "--interval", "-q", "--equexit"})
WATCH_EXEC_OPTIONS = frozenset({"-x", "--exec"})
FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
FIND_FOLDER_EXEC_ACTIONS = frozenset({"-execdir", "-okdir"})
FIND_EXEC_TERMINATORS = frozenset({";", "+"})
FIND_REPLACEMENT = "{}"
# GNU find as Homebrew installs it, and bfs, which takes find's words (bfs(1), read 2026-12-28).
FIND_PROGRAMS = frozenset({FIND_PROGRAM, GNU_FIND_PROGRAM, BFS_PROGRAM})
_FIND_LATER_OPERATORS = frozenset({")", ","})
FIND_REMOVING_ACTIONS = frozenset({"-delete", "-rm"})
FIND_NEGATIONS = frozenset({"-not", "!"})
FIND_GROUP_OPEN = "("
# The letters macOS find reads before its starting folders, `getopt("EHLPXdf:sx")` in find/main.c, GNU find's `-H -L
# -P` among them, and `-f`, which takes a starting folder; GNU find also reads `-D <options>` and `-O<level>` there
# (find(1) of macOS and GNU findutils, read 2026-12-28).
_FIND_LEADING_LETTERS = frozenset("EHLPXdsx")
_FIND_START_LETTER = "f"
_FIND_DEBUG_OPTION = "-D"
_FIND_LEVEL_PREFIX = "-O"
POPD_NAME = "popd"
PUSHD_NAME = "pushd"
CHDIR_NAME = "chdir"
FOLDER_STACK_NAMES = frozenset({PUSHD_NAME, POPD_NAME})
CD_NAMES = frozenset({"cd", CHDIR_NAME, *FOLDER_STACK_NAMES})
CD_OPTION_PATTERN = re.compile(r"-[LP]+")
FOLDER_STACK_PLACE_PATTERN = re.compile(r"[+-]\d+")
CD_SEARCH_VARIABLES = frozenset({"CDPATH", "cdpath"})
CD_SEARCH_PATH_VARIABLE = "CDPATH"
CD_UNSEARCHED_STARTS = frozenset({".", ".."})
HOME_TILDE = "~"
CURRENT_FOLDER_TILDE = "~+"
TILDE_QUOTE_STARTS = "'\"\\$"
EMPTY_QUOTES_PATTERN = re.compile(r"^(?:''|\"\")*")
QUOTED_TILDE_PATTERN = re.compile(r"(?:'|\"|\\|\$')~")
SUDO_NAME = "sudo"
HIDDEN_FOLDER_TILDE_PATTERN = re.compile(r"~(?:[+-]?\d+|-)")
_PREVIOUS_FOLDER_TILDE = "~-"
_PREVIOUS_FOLDER_PATTERN = re.compile(r"~-|OLDPWD")
ASSIGNED_LIST_SEPARATOR = ":"
PIPELINE_NEGATION = "!"
MKTEMP_PATTERN = re.compile(r"\s*mktemp(?:\s+(?:-[dqu]+|-[dqu]*t\s+[\w.-]+))*\s*")
TEMP_DIRECTORY_VARIABLE = "TMPDIR"
DEFAULT_TEMP_DIRECTORY = "/tmp"
CD_PREVIOUS_DIRECTORY = "-"
EVAL_NAME = "eval"
SOURCE_NAMES = frozenset({"source", "."})
ALIAS_BUILTIN = "alias"
PIPE_TEXT_COMMANDS = frozenset({"echo", "printf"})
PIPE_FILE_COMMANDS = frozenset({"cat"})
TEXT_COPYING_PROGRAMS = frozenset({"cat", "tee"})
INPUT_KEEPING_NAMES = frozenset(
    {
        ":",
        "[",
        "alias",
        "break",
        "case",
        "cd",
        "chmod",
        "continue",
        "declare",
        "echo",
        "exit",
        "export",
        "false",
        "float",
        "for",
        "hash",
        "integer",
        "local",
        "mkdir",
        "popd",
        "print",
        "printf",
        "pushd",
        "pwd",
        "readonly",
        "return",
        "rm",
        "set",
        "shift",
        "sleep",
        "test",
        "touch",
        "trap",
        "true",
        "type",
        "typeset",
        "umask",
        "unalias",
        "unset",
        "wait",
    },
)
ECHO_PROGRAM = "echo"
PRINTF_PROGRAM = "printf"
PRINT_FORMAT_LETTER = "f"
PRINT_RAW_LETTER = "r"
PRINT_OPTIONS_END = "-"
VARIABLE_LETTER = "v"
PRINT_OPTION_LETTERS = frozenset("abcCDfilmnNoOpPrRsSuvxXz")
PRINT_VALUE_LETTERS = frozenset("CfuvxX")
PRINT_KNOWN_OUTPUT_LETTERS = frozenset("fnrv")
PRINTF_OPTION_LETTERS = frozenset(VARIABLE_LETTER)
FORMAT_PRINT_NAMES = frozenset({PRINTF_NAME, PRINT_NAME})
READ_ESCAPE_PATTERN = re.compile(r"\\(.)", re.DOTALL)
PRINTF_NUMBER_FORMAT_PATTERN = re.compile(r"(?:%[-+ 0#]*[0-9]*(?:\.[0-9]*)?[diu]|\\[nt]|[0-9 .:/,+-])+")
PRINTF_TEXT_FORMAT_PATTERN = re.compile(r"(?:%[-0-9]*s|\\[nt]|[0-9 .:/,+-])+")
PRINTF_CONVERSION_PATTERN = re.compile(
    r"%(?:[0-9]+\$)?[-+ 0#']*(?P<width>\*(?:[0-9]+\$)?|[0-9]*)(?:\.(?P<precision>\*(?:[0-9]+\$)?|[0-9]*))?"
    r"(?:hh|ll|[hlLqjzZt])?(?P<kind>.)",
)
PRINTF_MATH_CONVERSIONS = frozenset("diouxXeEfFgGaAn")
PRINTF_OWN_TEXT = "%"
PRINTF_SIZE_FROM_ARGUMENT = "*"
PRINTF_POSITION_MARK = "$"
VARIABLE_OPTION_COMMANDS = frozenset({*FORMAT_PRINT_NAMES, CONDITIONAL_OPEN, *TEST_NAMES})
NUMBER_TEXT_PATTERN = re.compile(r"[0-9\s.+/:,-]*", re.ASCII)
NAMED_NUMBER_PATTERN = re.compile(f"[A-Za-z_][0-9{UNKNOWN_MARK}{NUMBER_MARK}]*{NUMBER_PART}")
PARAMETER_LENGTH_PATTERN = re.compile(r"#(?:[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?|[@*])?")
PARAMETER_FORM_PATTERN = re.compile(
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*|[#?$!])(?:\[(?P<subscript>[^\]]*)\])?(?P<rest>.*)",
    re.DOTALL,
)
PARAMETER_DEFAULT_PATTERN = re.compile(r":?[-=?](?P<operand>.*)", re.DOTALL)
PARAMETER_ALTERNATE_PATTERN = re.compile(r":?\+(?P<operand>.*)", re.DOTALL)
PARAMETER_ASSIGNMENT_PATTERN = re.compile(
    r"\$\{(?P<flags>[\^=~#]*(?:\([^)]*\))?)(?P<indirect>!?)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?(?:::=|:=|=)"
)
INDIRECT_PARAMETER_FLAG = "P"
PARAMETER_TRIM_PATTERN = re.compile(r"(?P<operator>##|#|%%|%)(?P<pattern>.*)", re.DOTALL)
PARAMETER_KEEPING_PATTERN = re.compile(r":(?=[0-9 ($]).*|\^{1,2}|,{1,2}", re.DOTALL)
PARAMETER_REFERENCE_PATTERN = re.compile(
    r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<bare>[A-Za-z_][A-Za-z0-9_]*))"
)
TRIM_PLAIN_CHARACTER = r"[A-Za-z0-9 .,:/=%_+]"
DIGIT_RANGE = "|".join(f"{low}-[{low}-9]" for low in "0123456789")
TRIM_SET_MEMBER = rf"\[:(?:digit|space|blank):\]|{DIGIT_RANGE}|{TRIM_PLAIN_CHARACTER}"
TRIM_PATTERN_PATTERN = re.compile(
    rf"(?:[*?]|\[[!^]?(?:\]|{TRIM_SET_MEMBER})(?:{TRIM_SET_MEMBER})*\]|{TRIM_PLAIN_CHARACTER}|-)*",
)
TRIM_TOKEN_PATTERN = re.compile(rf"(?P<wildcard>[*?])|\[(?P<negation>[!^]?)(?P<members>\]?(?:{TRIM_SET_MEMBER})*)\]|.")
TRIM_SET_MEMBER_PATTERN = re.compile(rf"(?P<range>{DIGIT_RANGE})|\[:[a-z]+:\]|.")
GLOB_WILDCARD_EXPRESSIONS = {"*": ".*", "?": "."}
GLOB_CLASS_EXPRESSIONS = {"[:digit:]": "0-9", "[:space:]": r"\s", "[:blank:]": r" \t"}
LITERAL_GLOB_PATTERN = re.compile(r"[^$`'\"\\]*")
INTEGER_SPECIAL_VARIABLES = frozenset({"RANDOM", "SECONDS", "HISTCMD", "UID", "EUID", "GID", "EGID", "SHLVL"})
NUMBER_VARIABLES = frozenset({"RANDOM", "SECONDS", "HISTCMD", "SHLVL", "LINENO", "PPID"})
MATH_SPECIAL_VARIABLES = frozenset(
    {
        *INTEGER_SPECIAL_VARIABLES,
        "OPTIND",
        "LINES",
        "COLUMNS",
        "TRY_BLOCK_ERROR",
        "TRY_BLOCK_INTERRUPT",
        "FUNCNEST",
        "SAVEHIST",
        "HISTSIZE",
        "KEYTIMEOUT",
        "LISTMAX",
        "MAILCHECK",
        "ERRNO",
        "ZLE_RPROMPT_INDENT",
    },
)
ZSH_MATH_OPERAND_NAMES = frozenset({"shift", "return", "exit", "break", "continue", REPEAT_WORD, "bye", "logout"})
READ_MATH_LETTERS = frozenset("tk")
READ_VALUE_LETTERS = frozenset("adinNptuk")
SHIFT_ARRAY_OPTION = "-p"
TEXT_SHAPE_DECLARATION_LETTERS = frozenset("LRZ")
MATCH_OPERATOR = "=~"
ASSIGNMENT_SEPARATOR = "="
APPEND_SUFFIX = "+"
MATCH_PATTERN_ENDS = frozenset({CONDITIONAL_CLOSE, *AND_OR_OPERATORS})
BASH_MATCH_ARRAY = "BASH_REMATCH"
ZSH_MATCH_ARRAY = "match"
MATCH_ARRAYS = (BASH_MATCH_ARRAY, ZSH_MATCH_ARRAY)
BASH_ARRAY_START = 0
ZSH_ARRAY_START = 1
WHOLE_MATCH_NAME = "MATCH"
LOCALE_SETTING_PATTERN = re.compile(r"(?:LC_[A-Z]+|LANG|LANGUAGE|TZ)=")
COUNT_PROGRAM = "wc"
COUNT_LETTERS = frozenset("clmwL")
SEQUENCE_PROGRAM = "seq"
SEQUENCE_WIDTH_OPTION = "-w"
SEQUENCE_PLAIN_LIMIT = 1000000
WHOLE_NUMBER_PATTERN = re.compile(r"[-+]?[0-9]+")
DATE_PROGRAM = "date"
DATE_OPTIONS = frozenset({"-u", "-j"})
DATE_NUMBER_CONVERSIONS = "sYmdHMSjuwyekIlCGgVUW"
DATE_NUMBER_FORMAT_PATTERN = re.compile(rf"\+(?:%[-_0]?[{DATE_NUMBER_CONVERSIONS}]|[0-9:./ -])+")
USER_ID_PROGRAM = "id"
USER_ID_LETTERS = frozenset("ugGr")
USER_ID_NUMBER_LETTERS = frozenset("ugG")
PROCESSOR_COUNT_PROGRAM = "nproc"
SYSTEM_PROGRAM_FOLDERS = frozenset({"/usr/bin", "/bin"})
ZSH_ARGUMENT_FLAGS = frozenset("gIjlrsZ_")
ZSH_MATH_FLAGS = frozenset("lrI")
ZSH_VALUE_MATH_FLAGS = frozenset("#P")
ZSH_PADDING_FLAGS = frozenset("lr")
ZSH_FLAG_DELIMITER_PAIRS = {"(": ")", "[": "]", "{": "}", "<": ">"}
READ_ARRAY_LETTER = "a"
SINGLE_VARIABLE_PATTERN = re.compile(
    f"(?P<mark>[{VARIABLE_MARK}{SPLIT_VARIABLE_MARK}])(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P=mark)"
)
PLAIN_OPERAND_STAND_IN = "operand"
ERROR_DESCRIPTOR = "2"
INPUT_DESCRIPTORS = frozenset({"", "0"})
NUMBER_STAND_IN = "0"
NUMBER_BRACE_PATTERN = re.compile(r"\{-?[0-9]+\.\.-?[0-9]+(?:\.\.-?[0-9]+)?\}")
SHORT_PREFIX_TRIM = "#"
SHORT_SUFFIX_TRIM = "%"
LONGEST_SUFFIX_TRIM = "%%"
DIGIT_PREFIX_TRIM_PATTERN = "[!0123456789]*"
DIGIT_PREFIX_PARAMETER_PATTERN = re.compile(
    rf"\$\{{[A-Za-z_][A-Za-z0-9_]*{re.escape(LONGEST_SUFFIX_TRIM + DIGIT_PREFIX_TRIM_PATTERN)}\}}",
)
PREFIX_TRIMS = frozenset({"#", "##"})
GROUP_START = "("
GROUP_END = ")"
DIGITS = "0123456789"
REGEX_CLASS_CHARACTERS = {"digit": DIGITS, "space": " \t\n", "blank": " \t"}
REGEX_CLASS_PATTERN = re.compile(r"\[:(?P<name>[a-z]+):\]")
REGEX_QUANTIFIER_PATTERN = re.compile(r"[*+?]|\{[0-9]*(?:,[0-9]*)?\}")
REGEX_ANCHORS = frozenset("^$|")
REGEX_ANY_CHARACTER = "."
REGEX_NEGATION = "^"
REGEX_RANGE = "-"
REGEX_EXPANSION_PATTERN = re.compile(r"\$[A-Za-z_{(0-9#?$!@*-]")
SEARCH_PATH_VARIABLE = "PATH"
SEARCH_PATH_ARRAY = "path"
SEARCH_PATH_SEPARATOR = ":"
PATH_SEPARATOR = "/"
HASH_ENTRY_SEPARATOR = "="
CURRENT_FOLDER_ENTRY = "."
HASH_NAME = "hash"
ALIAS_VALUE_SEPARATOR = "="
HASHED_PROGRAM_PREFIX = f"{VARIABLE_MARK}hashed:"
MISSING_PROGRAM_HANDLERS = frozenset({"command_not_found_handler", "command_not_found_handle"})
HASHED_ANY_PROGRAM = f"{HASHED_PROGRAM_PREFIX}{UNKNOWN_MARK}"
HASH_PATH_LETTER = "p"
GRAMMAR_OPTION_COMMANDS = frozenset({"setopt", "unsetopt", "emulate", "shopt"})
SET_OPTION_PATTERN = re.compile(r"[-+][A-Za-z]*o")
RUNNING_SHELL_OPTIONS = frozenset(
    {"errexit", "nounset", "pipefail", "xtrace", "verbose", "noclobber", "allexport", "monitor", "notify", "hashall"}
)
UNKNOWN_ALIAS = UNKNOWN_MARK
SHELL_BUILTIN_NAMES = frozenset(
    {
        ".",
        ":",
        "[",
        "alias",
        "bg",
        "break",
        "builtin",
        "cd",
        "command",
        "continue",
        "declare",
        "dirs",
        "disown",
        "echo",
        "enable",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "fc",
        "fg",
        "for",
        "getopts",
        "hash",
        "history",
        "jobs",
        "kill",
        "let",
        "local",
        "logout",
        "popd",
        "printf",
        "pushd",
        "pwd",
        "read",
        "readonly",
        "return",
        "select",
        "set",
        "shift",
        "source",
        "suspend",
        "test",
        "times",
        "trap",
        "true",
        "type",
        "typeset",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "wait",
    },
)
# Builtins of only one of the two shells, which run in the shell itself like the shared ones (bash 5.2 `compgen -b` on
# the laptop, 2026-12-14; zsh 5.9 `${(k)builtins}` with its usual modules, zshbuiltins and zshmodules manuals).
_BASH_ONLY_BUILTIN_NAMES = frozenset(
    {
        "bind",
        "caller",
        "compgen",
        "complete",
        "compopt",
        "help",
        "mapfile",
        "readarray",
        "shopt",
    },
)
_ZSH_ONLY_BUILTIN_NAMES = frozenset(
    {
        "autoload",
        "bindkey",
        "bye",
        "chdir",
        "compadd",
        "comparguments",
        "compcall",
        "compctl",
        "compdescribe",
        "compfiles",
        "compgroups",
        "compquote",
        "compset",
        "comptags",
        "comptry",
        "compvalues",
        "disable",
        "echotc",
        "echoti",
        "emulate",
        "float",
        "functions",
        "getln",
        "integer",
        "limit",
        "log",
        "print",
        "private",
        "pushln",
        "r",
        "rehash",
        "sched",
        "setopt",
        "strftime",
        "ttyctl",
        "unfunction",
        "unhash",
        "unlimit",
        "unsetopt",
        "vared",
        "whence",
        "where",
        "which",
        "zcompile",
        "zformat",
        "zle",
        "zmodload",
        "zparseopts",
        "zregexparse",
        "zstat",
        "zstyle",
    },
)
ANY_SHELL_BUILTIN_NAMES = SHELL_BUILTIN_NAMES | _BASH_ONLY_BUILTIN_NAMES | _ZSH_ONLY_BUILTIN_NAMES
ECHO_OPTION_PATTERN = re.compile(r"-[neE]+")
ECHO_NO_NEWLINE_LETTER = "n"
PRINTF_PIECE_PATTERN = re.compile(r"%%|%s|\\[nt\\'\"]|[^%\\]+")
PRINTF_VALUE = "%s"
PRINTF_PERCENT = "%%"
PRINTF_ESCAPES = {"\\n": "\n", "\\t": "\t", "\\\\": "\\", "\\'": "'", '\\"': '"'}
CAT_PLAIN_OPTIONS = frozenset({"-u", "-s"})
STANDARD_INPUT_OPERAND = "-"
BASH_NAME = "bash"
ZSH_NAME = "zsh"
BASH_ENV_VARIABLE = "BASH_ENV"
POSIX_ENV_VARIABLE = "ENV"
HOME_VARIABLE = "HOME"
ZDOTDIR_VARIABLE = "ZDOTDIR"
FISH_NAME = "fish"
FISH_INIT_LETTER = "C"
FISH_LONG_INIT_OPTION = "--init-command"
FISH_NO_CONFIG_LETTER = "N"
FISH_LONG_NO_CONFIG_OPTION = "--no-config"
FISH_CONFIG_VARIABLES = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_DATA_DIRS", "HOME")
ZSH_ENV_FILES = (".zshenv",)
ZSH_INTERACTIVE_FILES = (".zshrc",)
ZSH_LOGIN_FILES = (".zprofile", ".zlogin")
BASH_PROFILE_FILES = (".bash_profile", ".bash_login", ".profile")
BASH_RC_FILE = ".bashrc"
POSIX_PROFILE_FILES = (".profile",)
LOGIN_LETTER = "l"
ZSH_NO_RCS_LETTER = "f"
NAMED_OPTION_LETTER = "o"
NEGATED_OPTION_PREFIX = "no"
NO_RC_OPTION = "norc"
NO_PROFILE_OPTION = "noprofile"
RCS_OPTION = "rcs"
LOGIN_OPTION = "login"
INTERACTIVE_OPTION = "interactive"
POSIX_OPTION = "posix"
OPTION_NAME_SEPARATORS = ("-", "_")
STARTUP_ORIGIN_PREFIX = "startup "
FOLDER_MAKER_PROGRAM = "mkdir"
EVERY_OPERAND_WRITERS = frozenset({"rm", "rmdir", "unlink", "mv", "touch", FOLDER_MAKER_PROGRAM, "truncate"})
SECURE_COPY_PROGRAM = "scp"
DESTINATION_WRITERS = frozenset({"cp", "ln", "install", "rsync", SECURE_COPY_PROGRAM})
TEXTLESS_WRITERS = frozenset({"rm", "rmdir", "unlink", "touch", FOLDER_MAKER_PROGRAM})
FOLDER_MODE_LETTER = "m"
FOLDER_MODE_OPTION = "--mode"
TARGET_FOLDER_PROGRAMS = frozenset({"cp", "mv", "ln", "install"})
TARGET_FOLDER_OPTION = "--target-directory"
TARGET_FOLDER_LETTER = "t"
TARGET_FOLDER_VALUE_LETTERS = {"cp": "St", "mv": "St", "ln": "St", "install": "BSfgmot"}
MOVE_PROGRAM = "mv"
RSYNC_PROGRAM = "rsync"
RSYNC_REMOVE_OPTIONS = frozenset({"--remove-source-files", "--remove-sent-files"})
REMOTE_COPY_PROGRAMS = frozenset({RSYNC_PROGRAM, SECURE_COPY_PROGRAM})
SSH_VALUE_LETTERS = "BDEFIJLOPQRSWbceilmopw"
SECURE_COPY_VALUE_LETTERS = "DFJMPSXcilo"
SFTP_VALUE_LETTERS = "BbcDFiJloPRSsX"
_SFTP_PROGRAM = "sftp"
_SSH_FAMILY_VALUE_LETTERS = {
    SSH_PROGRAM: SSH_VALUE_LETTERS,
    SECURE_COPY_PROGRAM: SECURE_COPY_VALUE_LETTERS,
    _SFTP_PROGRAM: SFTP_VALUE_LETTERS,
}
SSH_LOG_LETTER = "E"
_PLAIN_SSH_LETTERS = frozenset("46AaCfGgKkNnqsTtVvXxYyBbceimp")
_PLAIN_SECURE_COPY_LETTERS = frozenset("12346ABCOTdpqrsvPcil")
_SECURE_COPY_SERVER_LETTERS = frozenset("ft")
INSTALLED_PROGRAM_FOLDERS = frozenset({"/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/local/bin", "/opt/homebrew/bin"})
_SHELL_QUOTING_CHARACTERS = frozenset("'\"\\")
_REMOTE_SHELL_QUOTES = "'\""
_REMOTE_SHELL_SEPARATOR = " "
_OPENRSYNC_SHELL_SEPARATORS = frozenset(" \t\n\v\f\r")
_SEARCH_PATH_NAMES = frozenset({SEARCH_PATH_VARIABLE, SEARCH_PATH_ARRAY, NAME_REFERENCE_KEY})
_OPTION_ALIAS_HOME_NAMES = frozenset({HOME_VARIABLE, NAME_REFERENCE_KEY})
# The folders Homebrew installs into: /usr/local on an Intel Mac, /opt/homebrew on Apple silicon, and Linuxbrew's
# shared and per-user folders (Homebrew's installation docs).
HOMEBREW_FOLDERS = ("/usr/local", "/opt/homebrew", "/home/linuxbrew/.linuxbrew", "~/.linuxbrew")
_POPT_SETTING_FILES = ("/etc/popt", *(folder + "/etc/popt" for folder in HOMEBREW_FOLDERS), "~/.popt")
_POPT_SETTING_FOLDERS = ("/etc/popt.d", *(folder + "/etc/popt.d" for folder in HOMEBREW_FOLDERS))
_RSYNC_SHELL_OPTIONS = frozenset({"-e", "--rsh"})
_RSYNC_SHELL_VARIABLE = "RSYNC_RSH"
_POSIX_ORDER_NAMES = frozenset({"POSIXLY_CORRECT", "POSIX_ME_HARDER", NAME_REFERENCE_KEY})
_RSYNC_SERVER_OPTIONS = frozenset({"--server", "--daemon"})
_RSYNC_VALUE_LETTERS = "@BMTef"
_RSYNC_VALUE_OPTIONS = frozenset(
    {
        "--address",
        "--backup-dir",
        "--block-size",
        "--bwlimit",
        "--cc",
        "--checksum-choice",
        "--checksum-seed",
        "--chmod",
        "--chmod-dest",
        "--chown",
        "--compare-dest",
        "--compare-dest-per-dir",
        "--compress-choice",
        "--compress-level",
        "--compress-threads",
        "--config",
        "--confine-root",
        "--contimeout",
        "--copy-as",
        "--copy-dest",
        "--copy-dest-per-dir",
        "--debug",
        "--dparam",
        "--early-input",
        "--exclude",
        "--exclude-from",
        "--file-transfer-budget",
        "--files-from",
        "--filter",
        "--groupmap",
        "--iconv",
        "--include",
        "--include-from",
        "--info",
        "--link-dest",
        "--log-file",
        "--log-file-format",
        "--log-format",
        "--max-alloc",
        "--max-delete",
        "--max-size",
        "--min-size",
        "--modify-window",
        "--nice",
        "--only-write-batch",
        "--out-format",
        "--outbuf",
        "--partial-dir",
        "--password-file",
        "--placement-log",
        "--port",
        "--protocol",
        "--read-batch",
        "--remote-option",
        "--rrsync-log-file",
        "--rsh",
        "--rsync-path",
        "--skip-compress",
        "--skip-dir-with",
        "--sockopts",
        "--stderr",
        "--stop-after",
        "--stop-at",
        "--stream-size",
        "--stream-timeout",
        "--suffix",
        "--sync-file",
        "--temp-dir",
        "--time-limit",
        "--timeout",
        "--usermap",
        "--write-batch",
        "--zc",
        "--zl",
        "--zt",
    }
)
_RSYNC_FLAG_OPTIONS = frozenset(
    {
        "--8-bit-output",
        "--acls",
        "--append",
        "--append-verify",
        "--archive",
        "--atimes",
        "--backup",
        "--blocking-io",
        "--cache",
        "--checksum",
        "--compress",
        "--copy-devices",
        "--copy-dirlinks",
        "--copy-links",
        "--copy-unsafe-links",
        "--crtimes",
        "--cvs-exclude",
        "--daemon",
        "--del",
        "--delay-symlinks",
        "--delay-updates",
        "--delete",
        "--delete-after",
        "--delete-before",
        "--delete-delay",
        "--delete-during",
        "--delete-excluded",
        "--delete-missing-args",
        "--detach",
        "--devices",
        "--dirs",
        "--drop-D",
        "--dry-run",
        "--executability",
        "--existing",
        "--extended-attributes",
        "--fake-super",
        "--force",
        "--from0",
        "--fsync",
        "--fuzzy",
        "--group",
        "--hard-links",
        "--help",
        "--human-readable",
        "--i-d",
        "--i-r",
        "--ignore-errors",
        "--ignore-existing",
        "--ignore-missing-args",
        "--ignore-non-existing",
        "--ignore-non-existing-directory",
        "--ignore-times",
        "--implied-dirs",
        "--inc-recursive",
        "--inplace",
        "--insecure-links",
        "--ipv4",
        "--ipv6",
        "--itemize-changes",
        "--keep-dirlinks",
        "--links",
        "--list-only",
        "--mkpath",
        "--motd",
        "--msgs2stderr",
        "--munge-links",
        "--new-compress",
        "--no-8",
        "--no-8-bit-output",
        "--no-A",
        "--no-D",
        "--no-H",
        "--no-J",
        "--no-N",
        "--no-O",
        "--no-R",
        "--no-S",
        "--no-U",
        "--no-W",
        "--no-X",
        "--no-acls",
        "--no-append",
        "--no-atimes",
        "--no-backup",
        "--no-blocking-io",
        "--no-bwlimit",
        "--no-c",
        "--no-cache",
        "--no-checksum",
        "--no-compress",
        "--no-contimeout",
        "--no-crtimes",
        "--no-d",
        "--no-delay-symlinks",
        "--no-delay-updates",
        "--no-detach",
        "--no-devices",
        "--no-dirs",
        "--no-drop-D",
        "--no-force",
        "--no-from0",
        "--no-fuzzy",
        "--no-g",
        "--no-group",
        "--no-h",
        "--no-hard-links",
        "--no-human-readable",
        "--no-i",
        "--no-i-d",
        "--no-i-r",
        "--no-iconv",
        "--no-ignore-errors",
        "--no-implied-dirs",
        "--no-inc-recursive",
        "--no-inplace",
        "--no-insecure-links",
        "--no-itemize-changes",
        "--no-l",
        "--no-links",
        "--no-m",
        "--no-mkpath",
        "--no-motd",
        "--no-msgs2stderr",
        "--no-munge-links",
        "--no-nice",
        "--no-numeric-ids",
        "--no-o",
        "--no-old-args",
        "--no-omit-dir-times",
        "--no-omit-link-times",
        "--no-one-file-system",
        "--no-open-noatime",
        "--no-owner",
        "--no-p",
        "--no-partial",
        "--no-perms",
        "--no-preserve-nodump",
        "--no-progress",
        "--no-protect-args",
        "--no-prune-empty-dirs",
        "--no-r",
        "--no-recursive",
        "--no-relative",
        "--no-s",
        "--no-secluded-args",
        "--no-sparse",
        "--no-specials",
        "--no-super",
        "--no-t",
        "--no-timeout",
        "--no-times",
        "--no-v",
        "--no-verbose",
        "--no-whole-file",
        "--no-write-devices",
        "--no-x",
        "--no-xattrs",
        "--no-y",
        "--no-z",
        "--numeric-ids",
        "--old-args",
        "--old-compress",
        "--old-d",
        "--old-dirs",
        "--omit-dir-times",
        "--omit-link-times",
        "--one-file-system",
        "--open-noatime",
        "--owner",
        "--partial",
        "--perms",
        "--preallocate",
        "--preserve-nodump",
        "--print-flist-chunk-size",
        "--progress",
        "--protect-args",
        "--prune-empty-dirs",
        "--qsort",
        "--quiet",
        "--recursive",
        "--relative",
        "--remove-sent-files",
        "--remove-source-files",
        "--safe-links",
        "--secluded-args",
        "--sender",
        "--server",
        "--size-only",
        "--sparse",
        "--specials",
        "--stats",
        "--stream-source",
        "--super",
        "--syslog-trace",
        "--time-only",
        "--times",
        "--trust-sender",
        "--update",
        "--update-links",
        "--verbose",
        "--version",
        "--whole-file",
        "--write-devices",
        "--xattrs",
    }
)
_RSYNC_OPTION_NAMES = _RSYNC_VALUE_OPTIONS | _RSYNC_FLAG_OPTIONS
_RSYNC_LOG_OPTIONS = frozenset({"--log-file", "--placement-log", "--rrsync-log-file"})
_RSYNC_BATCH_OPTIONS = frozenset({"--only-write-batch", "--write-batch"})
_RSYNC_BATCH_SCRIPT_SUFFIX = ".sh"
SHEBANG = "#!"
ENV_NAME = "env"
ORIGIN_SEPARATOR = " > "
SCRIPT_ORIGIN_PREFIX = "script "
TEE_PROGRAM = "tee"
IN_PLACE_EDITORS = frozenset({"sed", "gsed", "perl"})
_IN_PLACE_SHORT_OPTION = "i"
_MACOS_SED_IN_PLACE_SHORT_OPTION = "I"
_GNU_SED_OPTIONS_WITH_VALUE = frozenset({"l"})
_SED_IN_PLACE_OPTION = "--in-place"
_SED_SCRIPT_OPTIONS = frozenset({"e", "f"})
_SED_LONG_SCRIPT_OPTIONS = frozenset({"--expression", "--file"})
_SED_LONG_OPTIONS = (
    "--debug",
    "--expression",
    "--file",
    "--follow-symlinks",
    "--help",
    _SED_IN_PLACE_OPTION,
    "--line-length",
    "--null-data",
    "--posix",
    "--quiet",
    "--regexp-extended",
    "--sandbox",
    "--separate",
    "--silent",
    "--unbuffered",
    "--version",
    "--zero-terminated",
)
LONG_OPTION_PREFIX = "--"
_SED_BACKUP_SUFFIX_PREFIX = "."
_PERL_PROGRAM = "perl"
_PERL_PROGRAM_OPTIONS = frozenset({"e", "E"})
_PERL_OPTIONS_WITH_ARGUMENT = _PERL_PROGRAM_OPTIONS | frozenset({"I", "M", "m"})
_OPTION_VALUE_SEPARATOR = "="
OPTION_PREFIX = "-"
FIND_LEADING_OPTIONS = frozenset(f"{OPTION_PREFIX}{letter}" for letter in _FIND_LEADING_LETTERS)
PWD_VARIABLE = "PWD"
OLDPWD_VARIABLE = "OLDPWD"
LAST_ARGUMENT_NAME = "_"
LAST_WORD_UNSURE_NAMES = DECLARATION_NAMES | SOURCE_NAMES | {ALIAS_BUILTIN, EVAL_NAME, EXEC_NAME}
SHELL_ALIAS_MARK = "!"
GIT_CONFIG_SUBCOMMAND = "config"
GIT_ALIAS_SECTION = "alias."
GIT_ALIAS_SECTION_NAME = "alias"
GIT_INCLUDE_SECTIONS = ("include.", "includeif.")
GIT_SETTINGS_OPTIONS = ("--git-dir", "--config-env")
GIT_SETTINGS_VARIABLES = frozenset({"GIT_DIR", "GIT_COMMON_DIR", "HOME", "XDG_CONFIG_HOME"})
GIT_CONFIG_VARIABLE_PREFIX = "GIT_CONFIG"
GIT_CONFIG_FILE_SUFFIXES = ("/.gitconfig", "/.git/config", "/git/config", "/config.worktree")
GIT_SETTINGS_ORIGIN_PREFIX = "file:"
GIT_INCLUDE_KEY_PATTERN = re.compile(r"include(?:if\..+)?\.path")
GIT_FOLDER_OPTION = "--absolute-git-dir"
GIT_TOP_FOLDER_OPTION = "--show-toplevel"
GIT_FOLDER_FILE = ".git"
GIT_COMMON_FOLDER_FILE = "commondir"
_GIT_CONFIG_OPTIONS_WITH_VALUE = frozenset({"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"})
_GIT_CONFIG_SUBCOMMANDS = frozenset({"get", "list", "set", "unset", "edit", "rename-section", "remove-section"})
_GIT_CONFIG_READING_ACTIONS = frozenset({
    "get",
    "list",
    "--get",
    "--get-all",
    "--get-regexp",
    "--get-urlmatch",
    "--get-color",
    "--get-colorbool",
    "--list",
    "-l",
})
_GIT_CONFIG_EDIT_ACTIONS = frozenset({"edit", "--edit", "-e"})
_GIT_CONFIG_SECTION_ACTIONS = frozenset({"rename-section", "remove-section", "--rename-section", "--remove-section"})
_GIT_CONFIG_UNSET_ACTIONS = frozenset({"unset", "--unset", "--unset-all"})
_GIT_CONFIG_ACTIONS = (
    _GIT_CONFIG_READING_ACTIONS | _GIT_CONFIG_EDIT_ACTIONS | _GIT_CONFIG_SECTION_ACTIONS | _GIT_CONFIG_UNSET_ACTIONS
)
GH_EXECUTABLES = frozenset({"gh", "gh.exe"})
GH_ALIAS_PREFIX = "gh-alias:"
GH_ALIAS_COMMAND = "alias"
GH_ALIAS_SET = "set"
GH_ALIAS_SHELL_OPTIONS = frozenset({"-s", "--shell"})
GH_STANDARD_INPUT = "-"
GH_REPOSITORY_OPTIONS = frozenset({"-R", "--repo"})
GH_OPTION_VALUE_SEPARATOR = "="
GH_HELP_COMMAND = "help"
GH_HELP_OPTION = "--help"
GH_HELP_VALUE_PREFIX = GH_HELP_OPTION + GH_OPTION_VALUE_SEPARATOR
GH_SWITCH_OPTIONS = frozenset({GH_HELP_OPTION})
GH_TOP_SWITCH_OPTIONS = frozenset({GH_HELP_OPTION, "--version"})
GH_HELP_TOPICS = frozenset({"environment", "exit-codes", "formatting", "mintty", "reference", "telemetry"})
GH_FORWARDING_COMMANDS = frozenset({("copilot",), ("extension", "exec")})
GH_COMMAND_PATH_LENGTH = 2
GH_SHORT_OPTION_LENGTH = 2
GH_OPTION_STEPS = (1, 2)
GH_LITERAL_BLOCK = "|"
GH_ALIAS_READ_FAILURE = "gh의 별칭 목록을 읽지 못해 이 gh 명령이 무엇을 하는지 알 수 없습니다."
GH_ALIAS_LIST_COMMAND = ["gh", "alias", "list"]
GH_CONFIG_VARIABLES = ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "HOME")
GH_DATA_HOME_VARIABLE = "XDG_DATA_HOME"
GH_FOLDER_NAME = "gh"
GH_DEFAULT_DATA_PARTS = (".local", "share", GH_FOLDER_NAME)
GH_EXTENSIONS_FOLDER_NAME = "extensions"
GH_EXTENSION_PREFIX = "gh-"
GH_OFFICIAL_EXTENSION_STUBS = frozenset({"aw", "stack", "webhook"})
GH_LONE_HELP_MINIMUM_LENGTH = 3
GH_HELP_AS_WORD_GROUPS = frozenset({"copilot", "extension", "help"})
GH_LISTEN_SWITCHES = frozenset({"--follow"})
GH_LISTEN_VALUE_OPTIONS = frozenset({"--resource", "--event", "--count", "--timeout", "--jq", "-q", "--template", "-t"})
GH_HOST_VARIABLE = "GH_HOST"
GITHUB_HOST = "github.com"
GH_LOGIN_COMMAND = ["gh", "config", "get", "-h", GITHUB_HOST, "user"]
GH_LOGIN_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}")
GH_HIDDEN_COMMAND_PREFIX = "__"
GH_LOCAL_DATA_VARIABLE = "LOCALAPPDATA"
WINDOWS_OS_NAME = "nt"
GH_WINDOWS_DATA_FOLDER = "GitHub CLI"
GH_WORD_SEPARATORS = ("/", "\\")
GH_EVENT_LISTEN = ["event", "listen"]
GH_HELP_SWITCHES = frozenset({"-h", GH_HELP_OPTION})
GH_REPOSITORY_WRITE_SWITCHES: dict[tuple[str, ...], frozenset[str]] = {
    ("pr", "comment"): frozenset(
        {
            "-e",
            "--editor",
            "-w",
            "--web",
            "--edit-last",
            "--delete-last",
            "--yes",
            "--create-if-none",
            *GH_HELP_SWITCHES,
        }
    ),
    ("pr", "create"): frozenset(
        {
            "-d",
            "--draft",
            "-e",
            "--editor",
            "-w",
            "--web",
            "--fill-verbose",
            "-f",
            "--fill",
            "--fill-first",
            "--no-maintainer-edit",
            "--dry-run",
            *GH_HELP_SWITCHES,
        }
    ),
    ("pr", "edit"): frozenset({"--remove-milestone", *GH_HELP_SWITCHES}),
    ("pr", "close"): frozenset({"-d", "--delete-branch", *GH_HELP_SWITCHES}),
    ("pr", "ready"): frozenset({"--undo", *GH_HELP_SWITCHES}),
    ("pr", "reopen"): GH_HELP_SWITCHES,
    ("pr", "revert"): frozenset({"-d", "--draft", *GH_HELP_SWITCHES}),
    ("pr", "update-branch"): frozenset({"--rebase", *GH_HELP_SWITCHES}),
}
GH_REPOSITORY_WRITE_VALUE_OPTIONS: dict[tuple[str, ...], frozenset[str]] = {
    ("pr", "comment"): frozenset({"-b", "--body", "-F", "--body-file", "--attach", *GH_REPOSITORY_OPTIONS}),
    ("pr", "create"): frozenset(
        {
            "-t",
            "--title",
            "-b",
            "--body",
            "-F",
            "--body-file",
            "-B",
            "--base",
            "-H",
            "--head",
            "-r",
            "--reviewer",
            "-a",
            "--assignee",
            "-l",
            "--label",
            "-p",
            "--project",
            "-m",
            "--milestone",
            "--recover",
            "-T",
            "--template",
            "--attach",
            *GH_REPOSITORY_OPTIONS,
        }
    ),
    ("pr", "edit"): frozenset(
        {
            "-t",
            "--title",
            "-b",
            "--body",
            "-F",
            "--body-file",
            "-B",
            "--base",
            "--add-reviewer",
            "--remove-reviewer",
            "--add-assignee",
            "--remove-assignee",
            "--add-label",
            "--remove-label",
            "--add-project",
            "--remove-project",
            "-m",
            "--milestone",
            "--attach",
            *GH_REPOSITORY_OPTIONS,
        }
    ),
    ("pr", "close"): frozenset({"-c", "--comment", *GH_REPOSITORY_OPTIONS}),
    ("pr", "ready"): GH_REPOSITORY_OPTIONS,
    ("pr", "reopen"): frozenset({"-c", "--comment", *GH_REPOSITORY_OPTIONS}),
    ("pr", "revert"): frozenset({"-t", "--title", "-b", "--body", "-F", "--body-file", *GH_REPOSITORY_OPTIONS}),
    ("pr", "update-branch"): GH_REPOSITORY_OPTIONS,
}
# The pull-request writes that pass in the user's own repository, each with the switches that still ask in any form,
# `=false` included: `--delete-last` deletes a comment for good and `--rebase` rewrites the branch's history (decision
# 2026-12-06: `본인 저장소에서 되돌릴 수 있고 권한을 넓히지 않는 gh 쓰기는 묻지 않음`; 2026-12-22: `깃허브 관련해서도 필요한건
# 진행할수 았도록`). Both guards read this table; gh 2.107.0's other commands stay as each guard lists them.
GH_OWN_PULL_REQUEST_WRITES: dict[tuple[str, ...], frozenset[str]] = {
    ("pr", "close"): frozenset(),
    ("pr", "comment"): frozenset({"--delete-last"}),
    ("pr", "create"): frozenset(),
    ("pr", "edit"): frozenset(),
    ("pr", "ready"): frozenset(),
    ("pr", "reopen"): frozenset(),
    ("pr", "revert"): frozenset(),
    ("pr", "update-branch"): frozenset({"--rebase"}),
}
# `gh pr close -d` deletes the local branch with force and may switch the checkout, unless `-R` is written, when gh
# leaves this computer alone (gh 2.107.0 pkg/cmd/pr/close/close.go: `DeleteLocalBranch = !cmd.Flags().Changed("repo")`).
_GH_LOCAL_DELETING_SWITCHES: dict[tuple[str, ...], frozenset[str]] = {
    ("pr", "close"): frozenset({"-d", "--delete-branch"}),
}
_GH_TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
# The origin command_calls gives a call a package runner such as `uv run` or `npx` starts.
RUNNER_ORIGIN_PREFIX = "runner "
# The origin the parser gives a call a wrapper runs as another user, such as `sudo -u other` or `doas`, whose account,
# settings, and variables gh then reads (check of the pull request, 2026-12-22, after `sudo -u other gh pr ready 5`
# passed).
USER_SWITCHING_WRAPPERS = frozenset({"sudo", "doas"})
USER_ORIGIN_PREFIX = "user "
# The pull-request writes that ask when a word holds a command's output (`-c "$(env)"`), since gh publishes it; a
# quoted here-document's text passes as `_holds_command_output` reads it, and a body file (`--body-file`) passes.
# `create` and `edit` passed with such words until 2026-12-27, as the pull-request skill wrote their body through a
# here-document (check of the pull request, 2026-12-22), and ask with them now, as they did in the bypass guard
# (follow-up of 2026-12-27, after `gh pr create --body "$(env)"` passed the shell guard).
_GH_WRITES_NEEDING_KNOWN_WORDS = frozenset(
    {
        ("pr", "close"),
        ("pr", "comment"),
        ("pr", "create"),
        ("pr", "edit"),
        ("pr", "ready"),
        ("pr", "reopen"),
        ("pr", "revert"),
        ("pr", "update-branch"),
    },
)
# The options of those writes whose value gh publishes as written, unlike a file name it reads (gh 2.107.0 help).
_GH_TEXT_OPTIONS = frozenset({"-b", "--body", "-c", "--comment", "-t", "--title"})
_GH_CONFIG_FILE_NAMES = frozenset({"config.yml", "hosts.yml"})
_GH_CONFIG_FOLDER_NAME = "gh"
GH_ACCOUNT_VARIABLES = (*GH_CONFIG_VARIABLES, *_GH_TOKEN_VARIABLES)
_GH_AUTH_STATUS_SWITCHES = frozenset({"-a", "--active", "--no-refresh", "-t", "--show-token", GH_HELP_OPTION})
_GH_AUTH_STATUS_VALUE_OPTIONS = frozenset({"-h", "--hostname", "--jq", "--json", "--template"})
_GH_TOKEN_SWITCHES = frozenset({"-t", "--show-token"})
_GH_CONFIG_GET_SWITCHES = frozenset({GH_HELP_OPTION})
_GH_CONFIG_GET_VALUE_OPTIONS = frozenset({"-h", "--host"})
_GH_TOKEN_KEY = "oauth_token"
_GH_AUTH_STATUS = ("auth", "status")
_GH_CONFIG_GET = ("config", "get")
# Commands that print a stored GitHub credential whatever their options: `auth token`, and the hidden `auth
# git-credential`, which hands Git a `password=` line (gh 2.107.0 pkg/cmd/auth/gitcredential, read 2026-12-22).
_GH_CREDENTIAL_COMMANDS = frozenset({("auth", "token"), ("auth", "git-credential")})
GH_REPOSITORY_VARIABLE = "GH_REPO"
GH_OWNER_NAME_PARTS = 2
GH_HOST_OWNER_NAME_PARTS = 3
GH_ADDRESS_MARKS = (":", "@")
GH_WWW_PREFIX = "www."
GH_ADDRESS_SCHEME_PATTERN = re.compile(r"https?://", re.IGNORECASE)
GIT_REMOTE_URL_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
GIT_REMOTE_SCP_PATTERN = re.compile(r"(?:[^@/:\s]+@)?([^/:\s]+):/?([^/\s]+)/[^/\s]+/*")
WINDOWS_DRIVE_PATTERN = re.compile(r"[A-Za-z]:[/\\]")
GIT_FILE_SCHEME = "file"
GIT_REMOTE_LIST = ("remote", "-v")
_GIT_CONFIG_LIST = ("config", "--list")
_GIT_CONFIG_LIST_SEPARATOR = "="
_GH_RESOLVED_KEY_PATTERN = re.compile(r"remote\..+\.gh-resolved", re.IGNORECASE)
_GH_RESOLVED_BASE = "base"
GIT_REMOTE_FIELD_SEPARATOR = "\t"
GIT_REMOTE_KIND_SEPARATOR = " ("
GH_REPOSITORY_ADDRESS_PATTERN = re.compile(
    r"https?://(?:www\.)?github\.com/([^/\s]+)/[^/\s]+?(?:\.git)?/?", re.IGNORECASE
)
GH_PULL_REQUEST_ADDRESS_PATTERN = re.compile(
    r"https?://(?:[^@/\s]+@)?([^/:@\s]+)(?::\d+)?/([^/\s]+)/[^/\s]+/pull/\d+(?:[/?#]\S*)?", re.IGNORECASE
)
GH_SET_DEFAULT_COMMAND = ("repo", "set-default")
GH_VIEW_OPTIONS = frozenset({"-v", "--view"})
GH_RESOURCE_OPTIONS = frozenset({"--resource"})
GH_PULL_REQUEST_URL_PATTERN = re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+)/pull/\d+/?$", re.IGNORECASE)
GH_TIMEOUT_SECONDS = 5
GH_ALIAS_LINE_PATTERN = re.compile(r"^([^\s:#][^:]*):(?:\s+(.*))?$")
GH_BLOCK_INDICATORS = ("|", ">")
GH_SINGLE_QUOTE = "'"
GH_DOUBLE_QUOTE = '"'
GH_BUILTIN_COMMANDS = frozenset({
    "accessibility",
    "actions",
    "agent-task",
    "alias",
    "api",
    "attestation",
    "auth",
    "browse",
    "cache",
    "codespace",
    "completion",
    "config",
    "copilot",
    "credits",
    "discussion",
    "event",
    "extension",
    "gist",
    "gpg-key",
    "help",
    "issue",
    "label",
    "licenses",
    "org",
    "pr",
    "preview",
    "project",
    "release",
    "repo",
    "ruleset",
    "run",
    "search",
    "secret",
    "send-telemetry",
    "skill",
    "ssh-key",
    "status",
    "variable",
    "version",
    "workflow",
})
GH_COMMAND_ALIASES = {
    "a11y": "accessibility",
    "agent": "agent-task",
    "agent-tasks": "agent-task",
    "agents": "agent-task",
    "at": "attestation",
    "cs": "codespace",
    "ext": "extension",
    "extensions": "extension",
    "rs": "ruleset",
    "skills": "skill",
}
GH_SUBCOMMANDS: dict[tuple[str, ...], frozenset[str]] = {
    ("agent-task",): frozenset({"create", "list", "view"}),
    ("alias",): frozenset({"delete", "import", "list", "ls", "set"}),
    ("attestation",): frozenset({"download", "trusted-root", "verify"}),
    ("auth",): frozenset({"login", "logout", "refresh", "setup-git", "status", "switch", "token"}),
    ("cache",): frozenset({"delete", "list", "ls"}),
    ("codespace",): frozenset(
        {
            "code",
            "cp",
            "create",
            "delete",
            "edit",
            "jupyter",
            "list",
            "logs",
            "ls",
            "ports",
            "rebuild",
            "ssh",
            "stop",
            "view",
        }
    ),
    ("codespace", "ports"): frozenset({"forward", "visibility"}),
    ("config",): frozenset({"clear-cache", "get", "list", "ls", "set"}),
    ("discussion",): frozenset({"comment", "create", "edit", "list", "ls", "view"}),
    ("event",): frozenset({"listen", "subscription"}),
    ("event", "subscription"): frozenset({"create", "delete", "list", "ls", "view"}),
    ("extension",): frozenset(
        {"browse", "create", "exec", "install", "list", "ls", "remove", "search", "uninstall", "upgrade"}
    ),
    ("gist",): frozenset({"clone", "create", "delete", "edit", "list", "ls", "new", "rename", "view"}),
    ("gpg-key",): frozenset({"add", "delete", "list", "ls"}),
    ("issue",): frozenset(
        {
            "artifact",
            "close",
            "comment",
            "create",
            "delete",
            "develop",
            "edit",
            "list",
            "lock",
            "ls",
            "new",
            "pin",
            "reopen",
            "status",
            "transfer",
            "unlock",
            "unpin",
            "view",
        }
    ),
    ("issue", "artifact"): frozenset({"create", "delete", "download", "edit", "list", "ls", "new", "view"}),
    ("label",): frozenset({"clone", "create", "delete", "edit", "list", "ls"}),
    ("org",): frozenset({"list", "ls"}),
    ("pr",): frozenset(
        {
            "checkout",
            "checks",
            "close",
            "co",
            "comment",
            "create",
            "diff",
            "edit",
            "list",
            "lock",
            "ls",
            "merge",
            "new",
            "ready",
            "reopen",
            "revert",
            "review",
            "status",
            "unlock",
            "update-branch",
            "view",
        }
    ),
    ("preview",): frozenset({"prompter"}),
    ("project",): frozenset(
        {
            "close",
            "copy",
            "create",
            "delete",
            "edit",
            "field-create",
            "field-delete",
            "field-list",
            "item-add",
            "item-archive",
            "item-create",
            "item-delete",
            "item-edit",
            "item-list",
            "link",
            "list",
            "ls",
            "mark-template",
            "unlink",
            "view",
        }
    ),
    ("release",): frozenset(
        {
            "create",
            "delete",
            "delete-asset",
            "download",
            "edit",
            "list",
            "ls",
            "new",
            "upload",
            "verify",
            "verify-asset",
            "view",
        }
    ),
    ("repo",): frozenset(
        {
            "archive",
            "autolink",
            "clone",
            "create",
            "delete",
            "deploy-key",
            "edit",
            "fork",
            "gitignore",
            "license",
            "list",
            "ls",
            "new",
            "read-dir",
            "read-file",
            "rename",
            "set-default",
            "sync",
            "unarchive",
            "view",
        }
    ),
    ("repo", "autolink"): frozenset({"create", "delete", "list", "ls", "new", "view"}),
    ("repo", "deploy-key"): frozenset({"add", "delete", "list", "ls"}),
    ("repo", "gitignore"): frozenset({"list", "ls", "view"}),
    ("repo", "license"): frozenset({"list", "ls", "view"}),
    ("ruleset",): frozenset({"check", "list", "ls", "view"}),
    ("run",): frozenset({"cancel", "delete", "download", "list", "ls", "rerun", "view", "watch"}),
    ("search",): frozenset({"code", "commits", "issues", "prs", "repos"}),
    ("secret",): frozenset({"delete", "list", "ls", "remove", "set"}),
    ("skill",): frozenset({"add", "install", "list", "ls", "preview", "publish", "search", "show", "update"}),
    ("ssh-key",): frozenset({"add", "delete", "list", "ls"}),
    ("variable",): frozenset({"delete", "get", "list", "ls", "remove", "set"}),
    ("workflow",): frozenset({"disable", "enable", "list", "ls", "run", "view"}),
}


class GhGuard(str, Enum):
    """The two guards that judge gh calls: the shell guard in every mode of Claude Code and in Codex, the bypass guard
    in bypass mode, where it watches beside the app's own check."""

    SHELL = "shell"
    BYPASS = "bypass"


# The gh 2.107.0 commands both guards let through, by their full command path: each reads GitHub, prints this
# computer's gh settings, or saves what it reads in this folder, and none changes a repository, an account, or a
# setting (one table for both guards, follow-up of 2026-12-22).
GH_READ_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("alias", "list"),
        ("auth", "status"),
        ("cache", "list"),
        ("config", "get"),
        ("config", "list"),
        ("extension", "browse"),
        ("extension", "list"),
        ("extension", "search"),
        ("gist", "list"),
        ("gist", "view"),
        ("issue", "list"),
        ("issue", "status"),
        ("issue", "view"),
        ("label", "list"),
        ("org", "list"),
        ("pr", "checks"),
        ("pr", "diff"),
        ("pr", "list"),
        ("pr", "status"),
        ("pr", "view"),
        ("project", "list"),
        ("project", "view"),
        ("release", "download"),
        ("release", "list"),
        ("release", "view"),
        ("repo", "list"),
        ("repo", "view"),
        ("ruleset", "check"),
        ("ruleset", "list"),
        ("ruleset", "view"),
        ("run", "download"),
        ("run", "list"),
        ("run", "view"),
        ("run", "watch"),
        ("search", "code"),
        ("search", "commits"),
        ("search", "issues"),
        ("search", "prs"),
        ("search", "repos"),
        ("secret", "list"),
        ("status",),
        ("variable", "list"),
        ("workflow", "list"),
        ("workflow", "view"),
    }
)
# Commands that change only this computer, which the shell guard lets through while the bypass guard asks, as it asks
# before other changes Claude Code's own check would have asked about (decision 2026-12-22).
GH_LOCAL_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {("alias", "delete"), ("alias", "set"), ("pr", "checkout"), ("repo", "clone"), ("repo", "set-default")}
)
# Commands one guard lets through while the other asks, kept as each guard had them until the user decides whether
# both let them through, which would stop a question (decision 2026-12-20; follow-up of 2026-12-27). The shell guard's
# `auth token` prints a credential, which the secret read guard refuses on its own.
GH_ONE_GUARD_COMMANDS: dict[GhGuard, frozenset[tuple[str, ...]]] = {
    GhGuard.SHELL: frozenset(
        {
            ("auth", "token"),
            ("browse",),
            ("completion",),
            ("project", "field-list"),
            ("project", "item-list"),
            ("variable", "get"),
            ("version",),
        }
    ),
    GhGuard.BYPASS: frozenset(
        {
            ("agent-task", "list"),
            ("agent-task", "view"),
            ("attestation", "download"),
            ("codespace", "list"),
            ("codespace", "view"),
            ("discussion", "list"),
            ("discussion", "view"),
            ("gpg-key", "list"),
            ("ruleset", "ls"),
            ("skill", "list"),
            ("skill", "search"),
            ("ssh-key", "list"),
        }
    ),
}
_CREDENTIAL_FILE_MESSAGE = "this line runs a credential file as shell code, which the hook cannot follow without showing its values; load it with the program's own option, such as node --env-file or uv run --env-file, or ask the user to run the line"
_SECRET_CODE_MESSAGE = "this line runs a secret-looking variable's value as a command, a script, or math the shell reads again, which the hook cannot follow without showing the value; write the command out, or ask the user to run the line"
_TEXT_ENCODING = "utf-8"


class ExpansionLimitError(Exception):
    """Raised when a command expands deeper or wider than the hook can follow."""


class GhAliasReadError(Exception):
    """Raised when gh's alias list cannot be read, so a gh call is not taken as running no alias."""


class SecretCodeError(ExpansionLimitError):
    """Raised when a line runs a credential file, or a secret-looking variable's value, as shell code: following it
    would put the values in the calls a hook shows, so the line counts as one the hook cannot follow. The message
    names no file or value, since a file's name may be built from a value."""


@dataclass(frozen=True, eq=False)
class _DeferredPart:
    """A part of a word known only when the line runs that may still be a number, which the expander tells once it
    knows the variables: the commands of a substitution, or the text inside a `${ }` that reads a variable
    (plan-parser-math-values, 2026-12-03)."""

    commands: tuple[SimpleCommand, ...] = ()
    parameter: str = ""
    from_backticks: bool = False


@dataclass
class Word:
    """`open_count`: the word may become any number of words when the line runs, as an unquoted `$(...)`, glob, or
    brace expansion may, or a `"$@"` joined to other text. `deferred_parts` holds, in order, the parts its text
    marks for the expander to tell whether each is a number, and `source` the word as the line writes it.
    `unterminated`: a here-document's text that the line ended before its delimiter line. `assigns_element`: the line
    writes the word as an array element's assignment, its name, `[`, the `]` closing the subscript, and the `=` or
    `+=` after it outside quotes, which bash and zsh decide before they expand the word, so `a["0"]=1` assigns while
    `a["0"]'=1'` and `a[$i]` with `i='0]=1'` name commands (bash 3.2 and zsh 5.9, 2026-12-23). `names_program`:
    zsh reads an unquoted `=name` as the path of the program the search path finds for the name, which the word's
    text names, while bash keeps it as written (checked in zsh 5.9 and bash 3.2, 2026-12-27)."""

    text: str
    quoted: bool
    unquoted_prefix: str
    open_count: bool = False
    deferred_parts: tuple[_DeferredPart, ...] = field(default=(), compare=False, repr=False)
    source: str = field(default="", compare=False, repr=False)
    unterminated: bool = field(default=False, compare=False, repr=False)
    assigns_element: bool = field(default=False, compare=False, repr=False)
    names_program: bool = field(default=False, compare=False, repr=False)


@dataclass
class SimpleCommand:
    """One command of a line; `subshells` names the subshells it runs in, outermost first, so the expander can undo
    a `cd` made inside one when the line leaves it, as the shell does. `ends_case_arm` marks the last command of a
    `case` arm, `forgets_positional` the name of a function whose body is not a `{ }` group, and
    `first_command_index` where the commands its substitutions run start among the line's commands.
    `and_or` is the `&&` or `||` a command follows, by which the status of the commands before it decides whether
    it runs, and `level` the subshells its list runs in, leaving out the one a pipe adds; `feeds_pipe` marks a part
    before `|`, and `ends_pipe_apart` the last part of a pipe that bash and sh run in a subshell, either of which
    puts a compound command it opens or closes in a subshell, and `in_background` a command `&` ends. `math_texts`
    holds the math its `$(( ))`, `(( ))`, and `${ }` read, whose names the shell reads as math in turn when the
    command runs, and `reexpanded_names` the names whose values zsh's `${(e)name}` expands again. `array_values` holds
    the values each `name=(...)` gives an array, and whether `+=` adds them to those it has, and `subshell_inputs` the
    commands around each `( )` it runs in: the part of a pipe before the `(`, and the command holding the
    redirections after the `)`, which `closes_subshell` marks. `hides_code` marks code the hook cannot read ahead,
    such as what the qualifiers of a glob run, which `hides_qualifier_code` marks. `closes_compound` marks a command
    after which the next word starts a command: one that ends with a `[[ ]]` test or the `(( ))` of a `for`, and in
    zsh one that ends with a `}`, as in `if [[ -n $x ]] { git push }`, and zsh's `repeat` with its count, which
    `repeats_next` marks, as in `repeat 2 git push` (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""

    words: list[Word] = field(default_factory=list)
    heredocs: list[Word] = field(default_factory=list)
    here_strings: list[Word] = field(default_factory=list)
    piped_from: SimpleCommand | None = None
    redirections: list[_FileRedirection] = field(default_factory=list)
    subshells: tuple[int, ...] = ()
    function_definition: _FunctionDefinition | None = None
    ends_case_arm: bool = False
    forgets_positional: bool = False
    first_command_index: int | None = None
    and_or: str = ""
    level: tuple[int, ...] = ()
    feeds_pipe: bool = False
    ends_pipe_apart: bool = False
    math_texts: list[str] = field(default_factory=list)
    reexpanded_names: list[str] = field(default_factory=list)
    in_background: bool = False
    array_values: list[tuple[str, list[Word], bool]] = field(default_factory=list)
    closes_subshell: bool = False
    hides_code: bool = False
    hides_qualifier_code: bool = False
    closes_compound: bool = False
    repeats_next: bool = False
    subshell_inputs: dict[int, tuple[SimpleCommand | None, SimpleCommand]] = field(
        default_factory=dict,
        compare=False,
        repr=False,
    )

    def has_content(self) -> bool:
        return bool(self.words or self.heredocs or self.here_strings or self.redirections)


@dataclass
class CommandCall:
    """One simple command a line may run, with the files its redirections write and the text fed to its input.

    `stdin_texts` holds the here-documents, here-strings, and text piped
    from echo, printf, or cat that reach the program itself through any
    wrappers, with an empty text for any other program's output; a
    redirection target is "" when the line gives none, and `hides_stdin`
    says part of that text is known only when the line runs.
    `approximates_stdin` says part of it is only close to what the program
    gets: echo and printf output, whose escapes and options shells read
    differently, a file cat sends as it is before the line runs, or an unquoted
    here-document holding a `$`, a backquote, or a backslash, whose
    expansion the reader may not repeat exactly.
    `input_files` holds the files its `<` redirections feed to its input.
    `dynamic_words` and `dynamic_write_targets` hold the positions in
    `argv` and `write_targets` of words known only when the line runs
    (a command substitution, a variable the line or the environment does
    not set), whose text holds `${...}` or the variable's name.
    `uncounted_words` holds the positions of words that may stand for any
    number of words, such as an unquoted variable the shell splits, so
    the words after them may move.
    `rereads_text` marks a call read from text already read once: a
    loop's later round, a recursion, a function's later call, or a trap
    at the line's end, so a check that matches calls to places in the
    line counts each place once. `forwarded_words` holds the positions
    of words whose text came, at least in part, through `$1`, `"$@"`,
    or `$*`, so one word written in the line may reach several calls.
    `cwd_candidates` holds, while the expander reads the line, the folders
    a call may run in when the path the line takes decides it; the calls
    the expander returns have each of those folders as `cwd` instead.
    `cwd_guesses` holds, for a call whose folder the line hides, as after a
    `cd` to a word known only when the line runs, the folders it most likely
    runs in: the one that `cd`'s literal part names, or the one it ran in; a
    guess, which a check may refuse on but never take as the folder.
    `runs_unread_code` marks a shell, `eval`, or `source` call that runs code the hook
    could not read whole before the line runs: text known only then, or a
    file it cannot read, cut short, or a file the line may change first.
    `rereads_unknown_value` marks a call whose code is a value the shell
    reads again as math, which the hook cannot show to be a number.
    `runs_qualifier_code` marks unread code that the qualifiers of a zsh glob
    may run, as for an unquoted `( -type p -o -type s )` among the words, which
    bash refuses and zsh parses as file name pattern syntax, not as words a
    program gets (`bash -n` and `zsh -f -n`, 2026-12-28; follow-up of
    2026-12-22).
    `appends_words` marks a call that `xargs` adds the words it reads to, after
    its own, which `unknown_arguments` alone does not tell from words put
    where a replacement text such as `{}` stands; `found_under` holds the
    places the files lie that a `find` running the call found, for a
    command its `-exec` or kin runs, from the folder find ran in; and
    `runs_in_found_folders` marks one that `-execdir` or `-okdir` runs in
    the folder of each of them (review of the code, 2026-12-28).
    `process_lineage` numbers the processes the call runs in below the line's
    own shell, one for each program another process runs, such as a script
    run as a program or `sh -c`: a variable the call changes reaches only
    the calls whose lineage starts with it (2026-12-14).
    `line_variables` names the variables the line sets before the call, by an
    assignment, `export`, `read`, or their kin, whose values reach the
    program once exported, as `export RSYNC_RSH=…` reaches rsync (review of the
    plan, 2026-12-16).
    `line_changes_lookup` marks a call on a line that also runs something
    that may change what a machine lookup reads before or while the call
    runs, such as the ssh settings, a program's file, or rsync's popt
    settings, so none of its names counts as another computer's (review of
    the code, 2026-12-17).
    `tilde_folder_words` holds the positions of words whose leading `~` the
    line quotes, or one bash and zsh read apart, as in `touch '~'`, which
    may name a folder of that name where the call runs rather than the home
    folder (follow-up of 2026-12-23).
    `literal_words` holds the positions of words whose every part known only
    when the line runs is a quoted here-document's text a lone `cat` prints,
    as `"$(cat <<'EOF' … EOF)"`, which the line itself writes (follow-up of
    2026-12-22).
    `shell_changes` names the variables a call with no words changes in the
    shell that reads the command without an assignment word or a builtin
    showing it: math (`(( x = 1 ))`, `$(( x++ ))`, a subscript), a
    `${x:=value}`, or a zsh builtin that binds a name it is given, with
    `NAME_REFERENCE_KEY` for a name known only when the line runs, as in
    `(( $V = 1 ))` (plan-command-reading-tighten, 2026-12-27).
    """

    argv: list[str]
    assignments: list[tuple[str, str]]
    cwd: str | None
    dynamic_name: bool
    unknown_arguments: bool
    origin: str
    appends_words: bool = False
    found_under: tuple[str, ...] = ()
    runs_in_found_folders: bool = False
    write_targets: list[str] = field(default_factory=list)
    input_files: list[str] = field(default_factory=list)
    stdin_texts: list[str] = field(default_factory=list)
    hides_stdin: bool = False
    approximates_stdin: bool = False
    runs_unread_code: bool = False
    rereads_unknown_value: bool = False
    runs_qualifier_code: bool = False
    dynamic_words: frozenset[int] = frozenset()
    tilde_folder_words: frozenset[int] = frozenset()
    uncounted_words: frozenset[int] = frozenset()
    dynamic_write_targets: frozenset[int] = frozenset()
    rereads_text: bool = False
    forwarded_words: frozenset[int] = frozenset()
    cwd_candidates: tuple[str, ...] = ()
    cwd_guesses: tuple[str, ...] = ()
    line_variables: frozenset[str] = frozenset()
    line_changes_lookup: bool = False
    process_lineage: tuple[int, ...] = ()
    literal_words: frozenset[int] = frozenset()
    shell_changes: frozenset[str] = frozenset()

    @property
    def writes_file(self) -> bool:
        return bool(self.write_targets)

    @property
    def hides_words(self) -> bool:
        """Whether the program, one of its words, or a file it redirects to is known only when it runs."""
        return self.dynamic_name or bool(self.dynamic_words) or bool(self.dynamic_write_targets)

    @property
    def is_from_script_file(self) -> bool:
        """Whether the call comes from a script file on disk that the line runs or sources, not from the line itself."""
        return any(part.startswith(SCRIPT_ORIGIN_PREFIX) for part in self.origin.split(ORIGIN_SEPARATOR))

    def list_written_files(self) -> list[str]:
        """The files the call writes: its redirections, the operands of `tee`, the files in-place editors edit, and
        the files an `apply_patch` program's patch changes."""
        written_places = [(index, self.argv[index]) for index in self._list_written_word_indices()]

        return [
            *self.write_targets,
            *self._list_tilde_folder_readings(written_places),
            *(path for patch_file in self.read_patch_files() for path in patch_file.list_paths()),
        ]

    def read_patch_files(self) -> list[PatchFile]:
        """The files an `apply_patch` program changes, read from its one word or the text fed to its input; a call with
        more words writes nothing, since the program refuses it (Codex 0.163.0 standalone_executable.rs). A word known
        only when the line runs, words the line does not show, as `xargs` adds, and a patch fed from a file, another
        program, or text the shell expands raise PatchError, since the program may get another patch or another count
        of words, so a check refuses what it cannot read."""
        is_patch_program = self.read_program_name() in PATCH_PROGRAMS

        if is_patch_program and (self.unknown_arguments or bool(self.dynamic_words)):
            raise PatchError(_UNREAD_PATCH_ERROR)
        elif is_patch_program and len(self.argv) <= _PATCH_PROGRAM_WORDS:
            return read_patch(self._read_patch_text())
        else:
            return []

    def list_changed_operands(self) -> list[str]:
        """What file commands change, as the line writes them: every operand of `rm` or `touch`, the destination of
        `cp`, `ln`, rsync, or scp, every operand of an rsync that removes its sources, and the files rsync and ssh
        themselves write on this computer."""
        return [*self._list_own_files(), *self._list_operand_words()]

    def list_changed_files(self) -> list[str]:
        """Every file the call writes or changes: the files it writes and the operands file commands change."""
        return [path for path in [*self.list_written_files(), *self.list_changed_operands()] if path]

    def list_placed_files(self, is_elsewhere: HostJudge) -> list[str]:
        """Every file the call writes or changes on this computer, each rsync or scp target placed where it lands or
        left out as another computer's (2026-12-16: rsync's `host:folder/` read as a folder inside the current one
        refused a copy to another computer). Looking a machine up runs ssh and a name lookup, so only the guard that
        protects folders asks, and other readers take the words as the line writes them (review of the plan,
        2026-12-16). None is left out on a line that may change what the lookup reads (review of the code,
        2026-12-17)."""
        trusts_lookup = self._may_place_elsewhere() and not self.line_changes_lookup
        judge = is_elsewhere if trusts_lookup else _is_never_elsewhere
        placed = [place for word in self._list_operand_words() for place in self._place_operand(word, judge)]

        return [path for path in [*self.list_written_files(), *self._list_own_files(), *placed] if path]

    def list_filled_files(self) -> list[str]:
        """The files the call may leave new text in: the changed files apart from what a command only removes, creates
        empty, or makes a folder of, and from what `mv` moves away, none of which holds code the line can run."""
        program = self.read_program_name()
        operands = self._list_written_operand_places()
        moves = (program == MOVE_PROGRAM or self.removes_rsync_sources()) and not self._names_target_folder()

        if program in TEXTLESS_WRITERS:
            filled = []
        elif moves:
            filled = self._list_tilde_folder_readings(operands[-1:])
        else:
            filled = self._list_tilde_folder_readings(operands)
        return [path for path in [*self.list_written_files(), *self._list_own_files(), *filled] if path]

    def read_program_name(self) -> str:
        """The program's name without its folder, empty for a call without words."""
        return os.path.basename(self.argv[0]) if self.argv else ""

    def removes_rsync_sources(self) -> bool:
        """Whether rsync removes what it copies, by either name of the option or a start of one, in any way rsync may
        read the call."""
        options = (name for reading in self._list_own_rsync_readings() for name, _ in reading.options)

        return any(name in RSYNC_REMOVE_OPTIONS for name in options)

    def list_rsync_readings(self) -> list[RsyncWords]:
        """Each way rsync may read the call's words, for a caller that knows the call runs rsync: options anywhere, as
        rsync and openrsync take them by default, and also options only up to the first operand when the line or this
        process may set POSIXLY_CORRECT or POSIX_ME_HARDER, which make rsync's popt and openrsync's getopt_long stop
        there (popt.c, read 2026-12-16; this Mac's rsync took `--exclude` after an operand as a file under
        POSIXLY_CORRECT, 2026-12-16), since an `export` the line may run passes either on (review of the code,
        2026-12-16)."""
        words = self.argv[1:]

        if self._may_set_posix_order():
            return [split_rsync_words(words), split_rsync_words(words, keeps_posix_order=True)]
        else:
            return [split_rsync_words(words)]

    def list_rsync_shell_splits(self) -> list[list[str] | None]:
        """The words of each remote shell an rsync call is given, `-e`, `--rsh`, or `RSYNC_RSH`, as rsync 3 and as
        openrsync split it, since a guard cannot tell which rsync runs, with None for a split that fails, as on a quote
        left open; none for another program (follow-up of 2026-12-17)."""
        if self.read_program_name() == RSYNC_PROGRAM:
            return [
                split(shell)
                for shell in self._list_rsync_shells()
                for split in (_split_remote_shell, _split_openrsync_shell)
            ]
        else:
            return []

    def list_found_places(self) -> list[str]:
        """Where a find call's files lie: under each folder it starts from, or the current one with none, as a path
        whose part known only when it runs is `DYNAMIC_PLACEHOLDER`, and under a folder named `~` too for a quoted
        `~` the shell leaves as it is."""
        words = read_find_words(self.argv[1:])
        later = self._list_later_bfs_starts(words.expression_start) if self._runs_bfs() else []
        starts = [*words.starts, *later] or [(None, os.curdir)]

        return [place for index, start in starts for place in self._list_start_places(index, start)]


    def count_remote_command_words(self, is_elsewhere: HostJudge) -> int:
        """How many words at the end of an ssh call form the command it runs on another computer, whose paths are that
        computer's. None count unless ssh leaves the machine to the user's ssh settings (`keeps_host_lookup`) and
        nothing else on the line may change what the lookup reads, since another settings file, setting, tag, login,
        machine on the way, or shared connection may lead the name back here (decision 2026-12-16; review of the code,
        2026-12-16 and 2026-12-17). OpenSSH reads options after the machine name too, up to the command, unless `--`
        ends them before it (ssh.c, read 2026-12-16; `ssh -G localhost -p 2222` printed port 2222 on this Mac,
        2026-12-16)."""
        command = split_ssh_command(self.argv[1:])
        is_other_side = (
            self.read_program_name() == SSH_PROGRAM
            and self.keeps_host_lookup()
            and not self.line_changes_lookup
            and bool(command.destination)
            and is_elsewhere(read_ssh_target(command.destination))
        )

        return len(command.command_words) if is_other_side else 0

    def keeps_host_lookup(self) -> bool:
        """Whether an ssh, scp, or rsync call leaves the machine it reaches to the user's ssh settings and starts no
        program of the line's choosing here: an installed ssh, by its bare name on a line that leaves the search path
        as it is or from a system folder, run as the user, given only options that leave the machine to those settings
        and no word known only when the line runs that may hold one, or a copy as `_may_place_elsewhere` reads it;
        False for any other program (review of the code, 2026-12-16 and 2026-12-17)."""
        if self.read_program_name() == SSH_PROGRAM:
            letters = {letter for letter, _ in split_ssh_command(self.argv[1:]).options}

            return (
                self._runs_installed_program(SSH_PROGRAM)
                and not self.runs_as_another_user()
                and not self.may_hide_options()
                and letters <= _PLAIN_SSH_LETTERS
            )
        else:
            return self._may_place_elsewhere()
    def runs_as_another_user(self) -> bool:
        """Whether a wrapper runs the call as another user (`sudo`, `doas`), whose ssh settings, home folder, and
        gh account are that user's rather than those the guards read: `sudo rsync` reads root's ssh settings, which
        may lead a name back to this computer (follow-up of 2026-12-16)."""
        return any(part.startswith(USER_ORIGIN_PREFIX) for part in self.origin.split(ORIGIN_SEPARATOR))

    def may_hide_options(self) -> bool:
        """Whether a word known only when the line runs may be or hold an option, or bring more words, so the program
        may read its other words otherwise than the line shows (review of the code, 2026-12-16)."""
        hidden = (self.argv[index] for index in self.dynamic_words if index < len(self.argv))

        return self.dynamic_name or self.unknown_arguments or any(map(_may_hide_option, hidden))

    def may_hide_ssh_options(self) -> bool:
        """Whether a word known only when the line runs may be read as an option where ssh, scp, or sftp looks for one:
        each word not taken as an option's value, up to and with the first operand, and for ssh after its machine too,
        up to and with the first word of its command, unless `--` ends them (ssh.c and scp.c, read 2026-12-16), so a
        quoted value as in `-p "$port"` and a pattern with a written start as in `build/*.zip` do not count; a value
        that may become several words, as `-p $port` or a brace expansion, moves the words after it into those places,
        and so may a pattern that matches nothing (follow-up of 2026-12-17; reviews of the plan and the code,
        2026-12-28)."""
        program = self.read_program_name()
        value_letters = _SSH_FAMILY_VALUE_LETTERS.get(program, SSH_VALUE_LETTERS)
        places, value_places = _list_ssh_option_places(self.argv[1:], value_letters, program == SSH_PROGRAM)
        positions = [index + 1 for index in places]
        values = [index + 1 for index in value_places]

        return self._may_hide_options_at(positions, values, value_letters) or self._may_move_into_options(
            positions, value_letters
        )

    def may_hide_rsync_options(self) -> bool:
        """Whether a word known only when the line runs may be read as an option where rsync looks for one, which is
        every word before `--` that no way rsync may read the call takes as an option's value, since rsync reads options
        among its operands too, or may become several words in an option's value (follow-up of 2026-12-17; review of the
        plan, 2026-12-28)."""
        readings = [set(reading.value_positions) for reading in self.list_rsync_readings()]
        taken = set.union(*readings)
        values = set.intersection(*readings)
        end = next(
            (index for index, word in enumerate(self.argv[1:]) if word == OPTION_END and index not in taken),
            len(self.argv) - 1,
        )
        positions = [index + 1 for index in range(end) if index not in values]
        taken_values = [index + 1 for index in sorted(taken) if index < end]

        return self._may_hide_options_at(positions, taken_values, _RSYNC_VALUE_LETTERS)

    def may_set_variable(self, name: str) -> bool:
        """Whether the call, or the line before it, may set the variable: on the call, by an assignment, `export`, or
        `read` the line runs, or through a name reference, which may set any."""
        names = self.list_set_variables()

        return name in names or NAME_REFERENCE_KEY in names

    def may_set_rsync_shell(self) -> bool:
        """Whether the line sets `RSYNC_RSH` before the call, or a name reference that may set any variable, which an
        `export` passes on to rsync with a value the call does not show (review of the plan, 2026-12-16)."""
        return not self.line_variables.isdisjoint({_RSYNC_SHELL_VARIABLE, NAME_REFERENCE_KEY})

    def may_change_search_path(self) -> bool:
        """Whether PATH, or zsh's `path`, may differ for the call from the shell's own: set on the call or by the line,
        or through a name reference, which may set any variable; or whether a `hash` the line runs may tie a program's
        name to another file (review of the code, 2026-12-17)."""
        names = self.list_set_variables()

        return not names.isdisjoint(_SEARCH_PATH_NAMES) or any(name.startswith(HASHED_PROGRAM_PREFIX) for name in names)

    def _may_hide_options_at(self, positions: Sequence[int], values: Sequence[int], value_letters: str) -> bool:
        """Whether a word known only when the line runs may be an option at one of `positions` in `argv`, or may split
        into several words before the last of them or in one of the option values at `values`, which may hold options
        and move the words after it; a program name known only then and words another program adds count too."""
        last = max(positions, default=0)
        hidden = self.dynamic_words | self.uncounted_words
        may_split = any(index <= last and UNKNOWN_TEXT_START in self.argv[index] for index in self.uncounted_words)
        may_spread = any(index in self.uncounted_words for index in values)
        may_start = any(_may_start_option(self.argv[index], value_letters) for index in positions if index in hidden)

        return self.dynamic_name or self.unknown_arguments or may_split or may_spread or may_start

    def _may_move_into_options(self, positions: Sequence[int], value_letters: str) -> bool:
        """Whether a pattern of file names at one of `positions` in `argv` may match nothing, as bash's `nullglob` and
        zsh's `(N)` make it, while a word after it is or may be an option: the words after it then move forward, so
        that word may land where ssh and its kin read options, which they stop reading at the first operand (review of
        the code, 2026-12-28)."""
        hidden = self.dynamic_words | self.uncounted_words
        first = min(
            (index for index in positions if index in self.uncounted_words and GLOB_PATTERN.search(self.argv[index])),
            default=len(self.argv),
        )

        return any(
            word.startswith(OPTION_PREFIX) or (index in hidden and _may_start_option(word, value_letters))
            for index, word in enumerate(self.argv)
            if index > first
        )

    def _list_own_rsync_readings(self) -> list[RsyncWords]:
        return self.list_rsync_readings() if self.read_program_name() == RSYNC_PROGRAM else []

    def _list_tilde_folder_readings(self, places: Iterable[tuple[int | None, str]]) -> list[str]:
        """Each word whose leading `~` the line quotes, or bash and zsh read apart, also read as a folder of that name
        where the call runs, as `touch '~'` makes `./~` (bash 3.2 and zsh 5.9, 2026-12-28), besides the home folder
        each reader expands it to, so a check judges both places (follow-up of 2026-12-23, after `touch '~'` in an
        original checkout passed as a write to the home folder). A word is judged by its place in `argv`, so
        `cp '~/a' ~/a` writes only the home folder's `a`; a word without a place reads so when no plain word has its
        text (review of the code, 2026-12-28)."""
        plain_texts = {word for index, word in enumerate(self.argv) if index not in self.tilde_folder_words}
        folder_texts = {self.argv[index] for index in self.tilde_folder_words if index < len(self.argv)} - plain_texts

        return [
            reading
            for index, word in places
            for reading in _list_tilde_readings(
                word, word in folder_texts if index is None else index in self.tilde_folder_words
            )
        ]

    def _list_operand_words(self) -> list[str]:
        return self._list_tilde_folder_readings(self._list_written_operand_places())

    def _list_written_operand_places(self) -> list[tuple[int | None, str]]:
        """The operands file commands change, as the line writes them, each with its place in `argv`; rsync's and
        scp's read as each reads its options, so `rsync a/ b/ --exclude x` copies to `b/` and `scp x -- -y` to `-y`
        (rsync's options.c and OpenSSH's scp.c, read 2026-12-16), and every word that is no option for an rsync or scp
        from outside the system folders, which may be another program under that name (review of the code,
        2026-12-16). Those operands and the folders `-t` names come without a place, since the program's own reading
        gives them."""
        program = self.read_program_name()
        operands: list[tuple[int | None, str]] = [
            (index, word) for index, word in enumerate(self.argv) if index and not word.startswith(OPTION_PREFIX)
        ]

        if program in REMOTE_COPY_PROGRAMS:
            return [(None, word) for word in self._list_copy_operands([word for _, word in operands])]
        elif program == FOLDER_MAKER_PROGRAM:
            return self._list_folder_maker_operands()
        elif program in TARGET_FOLDER_PROGRAMS and self._names_target_folder():
            return [*operands, *((None, folder) for folder in self._list_target_folder_values())]
        elif program in EVERY_OPERAND_WRITERS:
            return operands
        elif program in DESTINATION_WRITERS and operands:
            return [operands[-1]]
        else:
            return []

    def _list_folder_maker_operands(self) -> list[tuple[int | None, str]]:
        """mkdir's operands without the mode an option gives before the first operand, as `-m 700`, `-pm 700`, or
        `--mode 700`, read so only for the installed mkdir with no word known only when the line runs that may hold an
        option, and only before any such word that may split into more words, as `-m 7$X` may give `-m 700 pwned`
        (follow-up of 2026-12-06, after `mkdir -p -m 700 <folder>` was refused for writing `700`; reviews of the plan
        and the code, 2026-12-28). This Mac's mkdir stops reading options at the first operand, so `mkdir a -m 755`
        makes `a`, `-m`, and `755` (checked 2026-12-28), while GNU mkdir reads options anywhere, so a mode word after
        an operand still counts as one, the stricter of the two readings."""
        reads_modes = self._runs_installed_program(FOLDER_MAKER_PROGRAM) and not self.may_hide_options()
        first_split = min(self.uncounted_words, default=len(self.argv))
        word_places = _find_folder_mode_places(self.argv[1:]) if reads_modes else frozenset()
        mode_places = {place + 1 for place in word_places if place + 1 < first_split}

        return [
            (index, word)
            for index, word in enumerate(self.argv)
            if index and index not in mode_places and not word.startswith(OPTION_PREFIX)
        ]

    def _list_copy_operand_lists(self) -> list[list[str]]:
        """An rsync or scp call's operands in each way the program may read its words."""
        if self.read_program_name() == SECURE_COPY_PROGRAM:
            return [split_ssh_words(self.argv[1:], SECURE_COPY_VALUE_LETTERS)[1]]
        else:
            return [list(reading.operands) for reading in self._list_own_rsync_readings()]

    def _list_own_files(self) -> list[str]:
        """The files rsync and ssh themselves write on this computer wherever the copy goes: rsync's log files, each
        batch file with the script rsync writes beside it (rsync(1)), and the log ssh's `-E` names, given to ssh or
        to rsync's remote shell, split as rsync 3 and as openrsync split it (ssh(1); review of the code, 2026-12-16)."""
        options = [option for reading in self._list_own_rsync_readings() for option in reading.options]
        logs = [value for name, value in options if name in _RSYNC_LOG_OPTIONS]
        batches = [value for name, value in options if name in _RSYNC_BATCH_OPTIONS]
        scripts = [batch + _RSYNC_BATCH_SCRIPT_SUFFIX for batch in batches if batch]
        ssh_logs = [
            value
            for words in self._list_ssh_word_lists()
            for letter, value in split_ssh_command(words).options
            if letter == SSH_LOG_LETTER
        ]

        return list(dict.fromkeys([*logs, *batches, *scripts, *ssh_logs]))

    def _list_ssh_word_lists(self) -> list[list[str]]:
        """The words after the program's name of each ssh the call runs on this computer: itself, or rsync's remote
        shells, split as rsync splits them."""
        if self.read_program_name() == SSH_PROGRAM:
            return [self.argv[1:]]
        else:
            return [
                words[1:]
                for words in self.list_rsync_shell_splits()
                if words and os.path.basename(words[0]) == SSH_PROGRAM
            ]

    def _place_operand(self, word: str, is_elsewhere: HostJudge) -> list[str]:
        """Where an operand lands on this computer: an rsync or scp target where `_place_copy_target` places it; other
        words, and every word of a call that runs as the receiving side, which reads them as this computer's paths, as
        written."""
        if self.read_program_name() not in REMOTE_COPY_PROGRAMS or self._is_copy_server():
            return [word]
        else:
            return self._place_copy_target(word, is_elsewhere)

    def _list_copy_operands(self, loose_words: list[str]) -> list[str]:
        """The operands an rsync or scp call changes: the sources it removes and where it copies to, or every word that
        is no option when the program comes from outside the system folders (review of the code, 2026-12-16)."""
        removed = (
            [word for words in self._list_copy_operand_lists() for word in words]
            if self.removes_rsync_sources()
            else []
        )

        if self._runs_installed_program(self.read_program_name()):
            return list(dict.fromkeys([*removed, *self._list_copy_destinations()]))
        else:
            return loose_words

    def _list_copy_destinations(self) -> list[str]:
        """Where an rsync or scp call may copy to, as the line writes it: the last operand in each way the program may
        read its words, and every operand, with every word that is no option, when its options cannot all be read or
        it runs as the receiving side, since any of them may then be where it writes (review of the code,
        2026-12-16)."""
        operand_lists = self._list_copy_operand_lists()

        if self._reads_copy_words():
            return list(dict.fromkeys(operands[-1] for operands in operand_lists if operands))
        else:
            loose_words = [word for word in self.argv[1:] if not word.startswith(OPTION_PREFIX)]

            return list(dict.fromkeys([*loose_words, *(word for operands in operand_lists for word in operands)]))

    def _place_copy_target(self, word: str, is_elsewhere: HostJudge) -> list[str]:
        """An rsync or scp operand where `place_copy_operand` places it, and also as written when a word known only
        when the line runs may hide its machine or login, as in `"$folder:file"`, which `./sub` makes a path here, when
        the program comes from outside the system folders, or when its words cannot all be read as it reads them, as
        when `xargs` adds words, since it may then read the word as a path here (review of the code, 2026-12-16)."""
        scheme = self._read_copy_scheme()
        target = read_copy_target(word, scheme)
        place = place_copy_operand(word, scheme, is_elsewhere)
        hides_machine = (
            target is not None
            and self.is_dynamic_text(word)
            and any(UNKNOWN_TEXT_START in part for part in (target.host, target.user))
        )
        is_other_program = not self._runs_installed_program(self.read_program_name())
        is_unread = is_other_program or not self._reads_copy_words()
        places = [word, place] if hides_machine or is_unread else [place]

        return [found for found in dict.fromkeys(places) if found is not None]

    def _read_copy_scheme(self) -> str:
        """The address scheme the copy program reads, `scp://` for scp and `rsync://` for rsync."""
        return SECURE_COPY_SCHEME if self.read_program_name() == SECURE_COPY_PROGRAM else RSYNC_SCHEME

    def _may_place_elsewhere(self) -> bool:
        """Whether an rsync or scp call's targets may be judged by the machines they name: the program comes by its
        bare name or from a system folder, runs as the user, whose ssh settings the lookup reads, every option is read
        as the program reads it, and none may send a name elsewhere than the user's ssh settings say (review of the
        code, 2026-12-16; follow-up of 2026-12-16 for `sudo`)."""
        return (
            self.read_program_name() in REMOTE_COPY_PROGRAMS
            and self._runs_installed_program(self.read_program_name())
            and not self.runs_as_another_user()
            and self._reads_copy_words()
            and not self._changes_host_lookup()
        )

    def _reads_copy_words(self) -> bool:
        """Whether an rsync or scp call's options are read as the program reads them: no word known only when the line
        runs may hold one, each long rsync option stands only for options that all take a value or all take none, and
        the call is not the receiving or serving side, and rsync may take no options from popt settings (review of the
        code, 2026-12-16 and 2026-12-17)."""
        readings = self._list_own_rsync_readings()

        return (
            all(reading.is_read for reading in readings)
            and not self.may_hide_options()
            and not self._is_copy_server()
            and not self._may_read_option_aliases()
        )

    def _is_copy_server(self) -> bool:
        """Whether an rsync or scp call runs as the side another computer starts, which reads its operands as this
        computer's paths: rsync's `--server` and `--daemon`, and scp's `-t` and `-f` (rsync's main.c and OpenSSH's
        scp.c, read 2026-12-16)."""
        rsync_options = (name for reading in self._list_own_rsync_readings() for name, _ in reading.options)
        copy_options = split_ssh_words(self.argv[1:], SECURE_COPY_VALUE_LETTERS)[0]

        if self.read_program_name() == SECURE_COPY_PROGRAM:
            return any(letter in _SECURE_COPY_SERVER_LETTERS for letter, _ in copy_options)
        else:
            return any(name in _RSYNC_SERVER_OPTIONS for name in rsync_options)

    def _may_set_posix_order(self) -> bool:
        """Whether rsync may run with POSIXLY_CORRECT or POSIX_ME_HARDER set: on the call, by the line, through a name
        reference, which may set any variable, or in this process, which the line's shell inherits."""
        names = {*self.list_set_variables(), *os.environ}

        return not names.isdisjoint(_POSIX_ORDER_NAMES)

    def _changes_host_lookup(self) -> bool:
        """Whether the call may send a name elsewhere than the user's ssh settings say: any scp option but those that
        leave the machine to the settings, an rsync remote shell other than such a plain ssh, and an `RSYNC_RSH` the
        line sets before the call or a name reference that may set it, which an `export` passes on, or a search path
        the line may change, which picks the ssh rsync starts by name (scp(1), rsync(1); review of the plan and the code,
        2026-12-16 and 2026-12-17)."""
        copy_options = split_ssh_words(self.argv[1:], SECURE_COPY_VALUE_LETTERS)[0]

        if self.read_program_name() == SECURE_COPY_PROGRAM:
            return not _PLAIN_SECURE_COPY_LETTERS.issuperset(letter for letter, _ in copy_options)
        else:
            return (
                self.may_set_rsync_shell()
                or self.may_change_search_path()
                or not all(map(_is_plain_ssh_shell, self._list_rsync_shells()))
            )

    def _runs_installed_program(self, name: str) -> bool:
        """Whether the call runs `name` from a folder of installed programs: written with such a folder, or by its bare
        name on a line that leaves the search path as it is, since a search path the line sets may find another file
        by that name first (review of the code, 2026-12-17)."""
        written = self.argv[0]

        return _is_system_program(written, name) and (written != name or not self.may_change_search_path())

    def _may_read_option_aliases(self) -> bool:
        """Whether rsync may take options the line does not show from popt settings, which rsync 3 reads as a client
        and openrsync does not (rsync's options.c, read 2026-12-17): a settings file gives rsync some, or the line may
        set HOME, which names the user's file (review of the code, 2026-12-17)."""
        sets_home = not self.list_set_variables().isdisjoint(_OPTION_ALIAS_HOME_NAMES)

        return self.read_program_name() == RSYNC_PROGRAM and (sets_home or _has_rsync_option_aliases())

    def list_set_variables(self) -> set[str]:
        """The variables set on the call or by the line before it, with the name reference mark when a name reference
        may set any."""
        return {*(name for name, _ in self.assignments), *self.line_variables}

    def _list_rsync_shells(self) -> list[str]:
        """The remote shells an rsync call is given: `-e` and `--rsh` in any way rsync may read the call, and
        `RSYNC_RSH` set on the call or inherited."""
        options = (option for reading in self._list_own_rsync_readings() for option in reading.options)
        given = [value for name, value in options if name in _RSYNC_SHELL_OPTIONS]
        assigned = [value for name, value in self.assignments if name == _RSYNC_SHELL_VARIABLE]
        inherited = os.environ.get(_RSYNC_SHELL_VARIABLE)

        return [*given, *assigned, *([inherited] if inherited else [])]

    def _names_target_folder(self) -> bool:
        """`-t folder` or `--target-directory`, which GNU `cp`, `mv`, `ln`, and `install` take to name the
        destination first, so the last operand is a source rather than where the files go; other programs, such as
        `rsync`, give `-t` another meaning (review of the plan, 2026-12-01)."""
        return self.read_program_name() in TARGET_FOLDER_PROGRAMS and bool(self._list_target_folder_values())

    def _list_target_folder_values(self) -> list[str]:
        """The folders `-t` names, separate, attached, or last in a group of letters, and `--target-directory` or a
        long option it begins, read as GNU's option reader does up to `--`, so `-tsub` and `-rt sub` name `sub`
        while the value of `-S` is not read as options (review of the plan, 2026-12-01)."""
        value_letters = TARGET_FOLDER_VALUE_LETTERS.get(self.read_program_name(), TARGET_FOLDER_LETTER)
        words = list(itertools.takewhile(lambda word: word != OPTION_END, self.argv[1:]))
        folders: list[str] = []
        index = 0

        while index < len(words):
            value, used = _read_target_folder_option(words, index, value_letters)

            folders.extend([] if value is None else [value])
            index += used
        return folders

    def is_dynamic_word(self, index: int) -> bool:
        return index in self.dynamic_words

    def knows_every_word(self) -> bool:
        return not (self.dynamic_name or self.dynamic_words or self.unknown_arguments)

    def read_installed_name(self) -> str:
        """The program's bare name as `read_installed_program_name` reads it, empty for a call with no words."""
        return read_installed_program_name(self.argv[0]) if self.argv else ""

    def is_dynamic_text(self, text: str) -> bool:
        """Whether a word or redirection target with this text is known only when the call runs, for checks that hold
        the text a reader returned rather than its position; an rsync or scp target counts in the place it names on
        this computer too."""
        dynamic_words = [self.argv[index] for index in self.dynamic_words]
        dynamic_readings = self._list_tilde_folder_readings((index, self.argv[index]) for index in self.dynamic_words)
        dynamic_targets = (self.write_targets[index] for index in self.dynamic_write_targets)
        copies = self.read_program_name() in REMOTE_COPY_PROGRAMS
        scheme = self._read_copy_scheme()
        dynamic_places = (
            [place_copy_operand(word, scheme, _is_never_elsewhere) for word in dynamic_words] if copies else []
        )

        return text in {*dynamic_readings, *dynamic_targets, *(place for place in dynamic_places if place is not None)}

    def _read_patch_text(self) -> str:
        if len(self.argv) == _PATCH_PROGRAM_WORDS:
            return self.argv[1]
        elif len(self.stdin_texts) == 1 and self._feeds_exact_text():
            return self.stdin_texts[0]
        else:
            raise PatchError(_UNREAD_PATCH_ERROR)

    def _feeds_exact_text(self) -> bool:
        return not self.hides_stdin and not self.approximates_stdin and not self.input_files

    def _runs_bfs(self) -> bool:
        return (
            self.read_program_name() == BFS_PROGRAM
            or read_embedded_tool(self.argv[0], self.assignments) == FIND_PROGRAM
        )

    def _list_later_bfs_starts(self, expression_start: int) -> list[tuple[int | None, str]]:
        """bfs takes folders among its expression too, as in `bfs -delete folder`, so there every word that is not an
        option, an operator, or part of a command `-exec` runs may be one, an option's value included (review of the
        code, 2026-12-28)."""
        words = self.argv[1:]
        starts: list[tuple[int | None, str]] = []
        in_command = False

        for index in range(expression_start, len(words)):
            word = words[index]

            if in_command:
                in_command = word not in FIND_EXEC_TERMINATORS
            elif word in FIND_EXEC_ACTIONS:
                in_command = True
            elif not starts_find_expression(word) and word not in _FIND_LATER_OPERATORS:
                starts.append((index, word))
        return starts

    def _list_start_places(self, index: int | None, start: str) -> list[str]:
        place = os.path.join(start, DYNAMIC_PLACEHOLDER)
        names_tilde_folder = index is not None and index + 1 in self.tilde_folder_words

        return [place, os.path.join(os.curdir, place)] if names_tilde_folder else [place]

    def _list_written_word_indices(self) -> list[int]:
        """The positions in `argv` of the files the program writes: `tee` operands and the files edited in place."""
        program = self.read_program_name()
        arguments = self.argv[1:]

        if program == TEE_PROGRAM:
            return [index + 1 for index, argument in enumerate(arguments) if not argument.startswith(OPTION_PREFIX)]
        elif program == _PERL_PROGRAM:
            return [index + 1 for index in _list_perl_file_indices(arguments)]
        elif program in IN_PLACE_EDITORS:
            return [index + 1 for index in _list_either_sed_file_indices(arguments)]
        else:
            return []


@dataclass(frozen=True)
class RsyncWords:
    """rsync's words in one way rsync may read them: its options, a long one under each full name its start may stand
    for, with their values; its operands; whether every option was read for sure; and the positions of the words an
    option took as its value."""

    options: tuple[tuple[str, str], ...]
    operands: tuple[str, ...]
    is_read: bool
    value_positions: tuple[int, ...] = ()


@dataclass(frozen=True)
class _SshWordWalk:
    """Where OpenSSH's option reader stopped in a list of words: the options with their values, the positions of the
    option words and of the values they took, where the words after the options start, whether a first operand
    stopped it rather than `--` or the end, and the letter still waiting for its value at the end, or ""."""

    options: list[tuple[str, str]]
    positions: list[int]
    values: list[int]
    rest_start: int
    has_operand: bool
    pending: str


@dataclass(frozen=True)
class SshCommand:
    """An ssh call's words as OpenSSH reads them: its options before and after the destination, the destination and
    its position among the words read, and the command it runs on the other machine."""

    options: tuple[tuple[str, str], ...]
    destination: str
    destination_index: int | None
    command_words: tuple[str, ...]


@dataclass(frozen=True)
class FindWords:
    """A find call's words as macOS and GNU find read them: each folder it starts from, with its position among the
    words, and where its expression starts."""

    starts: tuple[tuple[int | None, str], ...]
    expression_start: int


@dataclass
class GitCommand:
    subcommand: str
    arguments: list[str]
    global_options: list[str]
    config_values: dict[str, str]
    work_dir: str | None
    subcommand_index: int
    work_dir_text: str = ""

    def moves_repository(self) -> bool:
        """Whether a global option names the Git folder or work tree, so the call's repository is not the one its
        folder holds."""
        names = [option.split(_OPTION_VALUE_SEPARATOR, 1)[0] for option in self.global_options]

        return any(name in GIT_REPOSITORY_OPTIONS for name in names)


@dataclass
class ShellDefinitions:
    """The aliases and function bodies one shell snapshot gives, the last of a name winning as the shell's does."""

    aliases: dict[str, str]
    functions: dict[str, str]


@dataclass
class GitConfigChange:
    """A setting a `git config` call writes or removes: `name` is its key, or a section for a section rename or
    removal, and None when the call opens an editor and may change any setting; `value` is set only for a write."""

    name: str | None
    value: str | None


@dataclass
class _FileRedirection:
    """`descriptor` is the number written before the operator, "" when the line gives none."""

    operator: str
    target: Word
    descriptor: str = ""


class _CodeSource(str, Enum):
    """How much of the code a shell would run the line shows: all of it, none since the file is missing and runs
    nothing, a program file rather than shell text, only the part before the reading limit, nothing the hook can
    know before the line runs, or nothing since it is a credential file, which no shell may be given to run as code
    (plan-secret-mask-v2, 2026-12-01)."""

    COMPLETE = "complete"
    CREDENTIAL = "credential"
    MISSING = "missing"
    PROGRAM = "program"
    CUT_SHORT = "cut short"
    UNKNOWN = "unknown"


@dataclass
class _CodeText:
    """The code a file may hold when the line runs it, one text for each content the line may leave in it."""

    texts: tuple[str, ...]
    source: _CodeSource


@dataclass(frozen=True)
class _FileContents:
    """What a file the line writes may hold when a later command reads it: each text the line may leave in it, with
    `keeps_disk` when it may still hold what it holds now, and None for `texts` when the hook cannot know one of them,
    as for a write of text known only when the line runs or an append the shell may repeat."""

    texts: tuple[str, ...] | None
    keeps_disk: bool = False

    def join(self, other: _FileContents) -> _FileContents:
        """Either content, since the shell may take either path; past `MAX_FILE_CONTENTS` the hook stops counting
        them and the file holds text it cannot know."""
        if self.texts is None or other.texts is None:
            return UNKNOWN_FILE_CONTENTS
        else:
            return _make_file_contents([*self.texts, *other.texts], self.keeps_disk or other.keeps_disk)


UNKNOWN_FILE_CONTENTS = _FileContents(None)
UNWRITTEN_FILE_CONTENTS = _FileContents((), keeps_disk=True)


@dataclass(frozen=True)
class _FileWrite:
    """A command's write to a file: each text it may write, None when the hook cannot know one, by the redirection
    operator that says how, and `in_background` when a background job makes it, which may come after any later
    command of the line."""

    texts: list[str] | None
    operator: str
    in_background: bool


@dataclass(frozen=True)
class _SearchHit:
    """The file a search path finds for a name, and whether the line chose it, so the shell runs a script the line
    controls in place of a program the computer has."""

    path: _Argument
    chosen_by_line: bool


@dataclass(frozen=True)
class _OptionValue:
    """An option of a builtin that takes a value: `position` is the word that gives the value, which is the
    option's own word when `is_attached`, as in `-vname`, and the next word otherwise."""

    letter: str
    position: int
    text: str
    is_attached: bool


@dataclass
class _ConcurrentRead:
    """A file read that may come after later writes of the line: `any_time` for one in a background job, which may
    come after any of them, else after those in the pipes `pipes` numbers, with the command that reads, marked as
    running code the hook cannot know, or None for a command that only copies the text into the files `targets`
    holds."""

    any_time: bool
    pipes: frozenset[int]
    marker: CommandCall | None
    targets: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _CommandStdin:
    """What a command reads as its input, each text one input it may get: `own` the input it gives itself, None for
    none, and `texts` that, else its shell's."""

    own: list[_Argument] | None
    texts: list[_Argument]


def _make_file_contents(texts: Sequence[str], keeps_disk: bool = False) -> _FileContents:
    unique = tuple(dict.fromkeys(texts))
    count = len(unique) + (1 if keeps_disk else 0)

    return _FileContents(unique, keeps_disk) if count <= MAX_FILE_CONTENTS else UNKNOWN_FILE_CONTENTS


def _join_files(first: dict[str, _FileContents], second: dict[str, _FileContents]) -> dict[str, _FileContents]:
    """What each file may hold after either of two paths, one that has not written a file leaving what it holds now."""
    keys = [*first, *(key for key in second if key not in first)]
    joined = {
        key: first.get(key, UNWRITTEN_FILE_CONTENTS).join(second.get(key, UNWRITTEN_FILE_CONTENTS)) for key in keys
    }

    return {key: contents for key, contents in joined.items() if contents != UNWRITTEN_FILE_CONTENTS}


def _list_file_texts(contents: _FileContents, disk: _CodeText) -> list[str] | None:
    """Each text a file may hold, an empty one standing for a missing file, or None when the hook cannot know one;
    `disk` is what it holds now, read only when `contents` keeps it."""
    if contents.texts is None or (contents.keeps_disk and disk.source not in READ_STARTUP_SOURCES):
        return None
    elif contents.keeps_disk:
        return [*contents.texts, *(disk.texts or ("",))]
    else:
        return list(contents.texts)


def _extend_file_contents(current: list[str] | None, texts: list[str], repeats: bool) -> _FileContents:
    """An append adds to each text a file may hold, the count of appends being known only when the line runs where the
    shell may repeat them, as in a loop."""
    if current is None or repeats:
        return UNKNOWN_FILE_CONTENTS
    else:
        return _make_file_contents([content + text for content in current for text in texts])


def _is_at_or_below(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder + os.sep)


def _copies_text_to_files(command: SimpleCommand, arguments: list[_Argument]) -> bool:
    """Whether a command only copies what it reads to files or the screen, as `cat` and `tee` do when no pipe takes
    their output, so a read it makes runs no code."""
    name = arguments[0] if arguments else None
    is_copier = name is not None and not name.dynamic and os.path.basename(name.text) in TEXT_COPYING_PROGRAMS

    return is_copier and not command.feeds_pipe


def _keeps_input(command: SimpleCommand, arguments: list[_Argument]) -> bool:
    """Whether a command reads none of the input it gets: one that runs nothing past its reserved words and
    assignments, or a program such as `echo` or `cd`, with no word a substitution, which may read it, fills in."""
    words = arguments[_count_reserved_words(command.words) :]
    rest = words[len(list(itertools.takewhile(_is_leading_assignment, words))) :]
    is_keeping = not rest or os.path.basename(rest[0].text) in INPUT_KEEPING_NAMES

    return is_keeping and not any(word.dynamic for word in words)


def _find_file_contents(files: dict[str, _FileContents], key: str) -> _FileContents:
    """What the line may have left in a file, nothing known when a write the hook cannot follow reached it or a folder
    above it."""
    folders = [path for path, contents in files.items() if contents.texts is None and key.startswith(path + os.sep)]

    return UNKNOWN_FILE_CONTENTS if folders else files.get(key, UNWRITTEN_FILE_CONTENTS)


EXPANDED_SOURCES = frozenset({_CodeSource.COMPLETE})
UNREAD_DIRECT_SOURCES = frozenset({_CodeSource.UNKNOWN, _CodeSource.CUT_SHORT})
READ_STARTUP_SOURCES = frozenset({*EXPANDED_SOURCES, _CodeSource.MISSING})


@dataclass
class _FunctionDefinition:
    """A function a line defines, `name() { body; } > file`, whose body runs only when the line calls it, with the
    redirections after it applying to each call."""

    name: str
    body: str
    redirections: list[_FileRedirection] = field(default_factory=list)
    heredocs: list[Word] = field(default_factory=list)


@dataclass
class _ConditionalReading:
    """What the lexers reading one line share about its `[[` tests: the places, by text and position, where one was
    found unclosed, and how many more words they may read in tests, so a test nested in substitutions, each read by
    a lexer of its own, is read a bounded number of times however deep it goes."""

    unclosed: set[tuple[str, int]] = field(default_factory=set)
    words_left: int = CONDITIONAL_WORD_LIMIT


@dataclass
class _ShellReading:
    """Whose rules the lexers reading one line follow where bash and zsh end math, a `${ }`, or a command or process
    substitution at different places, or read a `$'…'` escape or a here-document's delimiter differently, and
    whether the line holds such a place, so the caller reads it by the other shell's rules too and counts the
    commands of both readings."""

    bash_rules: bool = False
    differs: bool = False

    def mark_difference(self) -> None:
        self.differs = True


@dataclass(frozen=True)
class SetOptions:
    """What `set` gets before its operands, by place among the words after `set`: the option letters, the names its
    `-o` options take, the array name zsh's `-A` takes, and where the operands start. Bash takes a name for each
    `o` of a word, so `set -oo errexit xtrace` turns both on (checked 2026-12-01); after zsh's `-A` name come the
    array's values."""

    letters: str
    name_places: tuple[int, ...]
    array_place: int | None
    operand_start: int


@dataclass(frozen=True)
class _OpenCompound:
    """A `{ }` group or a `case` a line has opened and not yet closed, with the word that closes it."""

    closer: str
    is_case: bool


@dataclass(frozen=True)
class _LexerMark:
    """Where a lexer stood before a reading it may take back."""

    index: int
    command_count: int
    pending_heredocs: list[_PendingHeredoc]
    open_count: bool
    open_compounds: tuple[_OpenCompound, ...]
    pattern_due: bool
    math_texts: tuple[str, ...]
    reexpanded_names: tuple[str, ...]


@dataclass
class _PendingHeredoc:
    delimiter: str
    strip_tabs: bool
    expands: bool
    owner: SimpleCommand


@dataclass
class _Argument:
    """`count_known`: the word stands for exactly one word, so the words after it keep their positions. `attributed`:
    a declaration such as `local -l` or `integer` gave the variable an attribute that changes the text later
    assignments give it, so those are known only when the line runs. `math_letters`: the attributes among those, as `-i`
    and zsh's `-F` and `-E` give, that make the shell read each value later assigned to the variable as math.
    `forwarded`: the text came, at least in part, from `$1`, `"$@"`, or `$*`, so one word written in the line may reach
    several calls this way. `split_apart`: bash split the word out of an unquoted variable's value, which zsh keeps
    whole. `reread_texts`: the texts a value known only when the line runs may have, as the arms of an `if` give it,
    which the shell may read again.
    `hides_credential`: the text is a credential file's, left unread, which no shell may be given to run.
    `approximate`: the text fed to a program's input is only close to what it gets, as `CommandCall.approximates_stdin`
    describes. `texts_known`: a value known only when the line runs whose every text is its own with a number in each
    part only the run knows, or one of `reread_texts`, so reading it again as math runs nothing the hook does not see
    (plan-parser-gaps, 2026-12-02). `whole_number`: a number math gave, which zsh may write with letters, as `16#FF`,
    `Inf`, or `1e+20`, so it reads back as the same number only whole, not cut or joined to other text (review of
    the code, 2026-12-03). `literal_text`: every part only the run knows is the text of a quoted here-document a lone
    `cat` prints in `$(…)`, which the line itself writes (`CommandExpander._is_literal_text_word`, follow-up of
    2026-12-22). `assigns_element`: the line writes the word as an array element's assignment, as `Word` says.
    `hides_folder`: the word starts with a `~` form whose folder only the run knows, as `~-`. `quotes_tilde`: the line
    writes the word's leading `~` in quotes or after a backslash, so it is no home folder in either shell.
    `unsure_tilde`: the word's leading `~` is a home folder in zsh but not in bash, as in `~''`, or comes from a value
    an expansion gave, which no shell expands again, while a variable's value keeps no `~` the assignment expanded."""

    text: str
    quoted: bool
    dynamic: bool
    unquoted_prefix: str
    count_known: bool = True
    attributed: bool = False
    math_letters: frozenset[str] = frozenset()
    forwarded: bool = False
    split_apart: bool = False
    reread_texts: tuple[str, ...] = ()
    hides_credential: bool = False
    approximate: bool = False
    texts_known: bool = False
    whole_number: bool = False
    literal_text: bool = False
    assigns_element: bool = field(default=False, compare=False)
    hides_folder: bool = field(default=False, compare=False)
    quotes_tilde: bool = field(default=False, compare=False)
    unsure_tilde: bool = field(default=False, compare=False)


@dataclass
class _PositionalParameters:
    """The words `$1`, `$2`, and `"$@"` stand for in a function, a script, or `sh -c` text; None where they are known
    only when the line runs: at the top of the line, in a command `find -exec` or `xargs` adds words to, and after a
    `shift` or `set` that may or may not run. `open_tail` says more words known only when the line runs may follow
    `words`, as after an unquoted `$(...)` or glob, which may stand for any number of words."""

    words: list[_Argument] | None = None
    open_tail: bool = False

    def forget(self) -> None:
        self.words = None
        self.open_tail = False

    def copy(self) -> _PositionalParameters:
        return _PositionalParameters(None if self.words is None else list(self.words), self.open_tail)

    def substitute(self, name: str, quoted: bool, splits: bool) -> str:
        """The text `$name` becomes, marked as a variable's value is; `"$@"` in a command word gives a field for each
        word, an empty one kept, and no word at all when there are none. A part known only when the line runs is
        marked as one that may stand for any number of words where the shell splits it."""
        words = self.words
        opens = OPEN_COUNT_MARK if splits and (not quoted or name == POSITIONAL_ALL) else ""

        if words is None:
            return opens + (NUMBER_PART if name == POSITIONAL_COUNT else UNKNOWN_MARK)
        elif name == POSITIONAL_COUNT:
            return NUMBER_PART if self.open_tail else str(len(words))
        elif name == POSITIONAL_ALL and quoted and splits:
            elements = [ELEMENT_MARK + _place_value(word, False) for word in words]
            tail = [ELEMENT_MARK + OPEN_COUNT_MARK + UNKNOWN_MARK] if self.open_tail else []

            return FIELD_BREAK.join([*elements, *tail]) or EMPTY_LIST_MARK
        elif name in (POSITIONAL_ALL, POSITIONAL_JOINED):
            return opens + UNKNOWN_MARK if self.open_tail else self._join_words(words, splits and not quoted)
        elif int(name) > len(words) and self.open_tail:
            return opens + UNKNOWN_MARK
        else:
            return _place_value(self._read_word(words, int(name)), splits and not quoted)

    @staticmethod
    def _join_words(words: list[_Argument], splits: bool) -> str:
        if splits:
            return FIELD_BREAK.join(_place_value(word, True) for word in words)
        else:
            joined = " ".join(word.text for word in words)
            dynamic = any(word.dynamic for word in words)

            return _place_value(_Argument(joined, False, dynamic, joined, forwarded=bool(words)), False)

    @staticmethod
    def _read_word(words: list[_Argument], number: int) -> _Argument:
        return words[number - 1] if number <= len(words) else _make_literal_argument("")


@dataclass
class _ShellStartup:
    """What decides the startup files a shell runs before its code, read from its options in order: `-i` and `-l`,
    bash's `--posix`, `--norc`, `--noprofile`, and the file `--rcfile` or `--init-file` names, and zsh's `-f`, with
    the same settings as `-o` names and long options (checked in bash 3.2, zsh 5.9, and ksh93, 2026-12-02); also
    zsh's `glob_subst`, which reads values as globs whose qualifiers may run code (checked in zsh 5.9, 2026-12-03)."""

    interactive: bool = False
    login: bool = False
    posix: bool = False
    no_rcs: bool = False
    no_rc: bool = False
    no_profile: bool = False
    no_config: bool = False
    glob_subst: bool = False
    named: list[_Argument] = field(default_factory=list)

    def read_option(self, option: str, named: str, value: list[_Argument]) -> None:
        """`named` is the word after an option holding `o`, and `value` the word after it, which only an option that
        takes a file uses."""
        is_long = option.startswith(OPTION_END)
        letters = "" if is_long else option[1:]
        sets = option.startswith(OPTION_PREFIX)

        self.interactive = sets if INTERACTIVE_LETTER in letters else self.interactive
        self.login = sets if LOGIN_LETTER in letters else self.login
        self.no_rcs = sets if ZSH_NO_RCS_LETTER in letters else self.no_rcs
        self.no_config = self.no_config or FISH_NO_CONFIG_LETTER in letters or option == FISH_LONG_NO_CONFIG_OPTION
        self.named.extend(value if option in SHELL_OPTIONS_WITH_ARGUMENT else [])
        if NAMED_OPTION_LETTER in letters:
            self._set_named_option(_normalize_option_name(named), sets)
        elif is_long:
            self._set_long_option(_normalize_option_name(option[len(OPTION_END) :]))

    def _set_long_option(self, name: str) -> None:
        if name == NO_RC_OPTION:
            self.no_rc = True
        elif name == NO_PROFILE_OPTION:
            self.no_profile = True
        else:
            self._set_named_option(name, True)

    def _set_named_option(self, name: str, sets: bool) -> None:
        """zsh reads `noNAME` as NAME turned the other way."""
        negated = name.startswith(NEGATED_OPTION_PREFIX)
        base = name[len(NEGATED_OPTION_PREFIX) :] if negated else name
        setting = sets != negated

        if base == RCS_OPTION:
            self.no_rcs = not setting
        elif base == LOGIN_OPTION:
            self.login = setting
        elif base == INTERACTIVE_OPTION:
            self.interactive = setting
        elif base == POSIX_OPTION:
            self.posix = setting
        elif base == GLOB_SUBST_OPTION:
            self.glob_subst = setting


@dataclass
class _ShellInput:
    """The input `exec <file` gives the rest of a shell, shared by every state of that shell as its variables are,
    and new in each process, which starts from the input its command gives it (review of the plan, 2026-12-01)."""

    texts: tuple[_Argument, ...] | None = None


_FolderPlace = tuple[Optional[str], tuple[str, ...], tuple[str, ...]]


@dataclass(frozen=True)
class _CdOutcomes:
    """The folders a `cd` that may fail leaves the shell in: `reached` when it succeeds, `origin` when it fails, and
    `either` when the line goes on whatever its result."""

    reached: _FolderPlace
    origin: _FolderPlace
    either: _FolderPlace


@dataclass
class _ExpansionState:
    cwd: str | None
    variables: dict[str, _Argument]
    aliases: dict[str, tuple[str | None, ...]]
    active_names: frozenset[str]
    depth: int
    origin: str
    unknown_arguments: bool
    environment: Mapping[str, str]
    appends_words: bool = False
    found_under: tuple[str, ...] = ()
    runs_in_found_folders: bool = False
    command_variables: dict[str, _Argument] = field(default_factory=dict)
    functions: dict[str, tuple[_FunctionDefinition, ...]] = field(default_factory=dict)
    positional: _PositionalParameters = field(default_factory=_PositionalParameters)
    local_names: set[str] | None = None
    running_functions: frozenset[str] = frozenset()
    recursed: frozenset[str] = frozenset()
    last_part_in_subshell: bool = False
    sets_last_word: bool = True
    cwd_candidates: tuple[str, ...] = ()
    cwd_guesses: tuple[str, ...] = ()
    stdin: tuple[_Argument, ...] = ()
    shell_input: _ShellInput = field(default_factory=_ShellInput)
    files: dict[str, _FileContents] = field(default_factory=dict)
    command_input: tuple[_Argument, ...] | None = None
    process_lineage: tuple[int, ...] = ()
    cd_outcomes: _CdOutcomes | None = None

    def take_folder(self, other: _ExpansionState) -> None:
        """Move to the folder, or the folders, another state of the same shell reached."""
        self.cwd = other.cwd
        self.cwd_candidates = other.cwd_candidates
        self.cwd_guesses = other.cwd_guesses

    def move_into(self, path: str) -> None:
        """`cd` to a path the line gives from each folder the shell may be in, or from each folder it guesses."""
        moved = list(dict.fromkeys(join_directory(folder, path) for folder in _list_folders(self) or [None]))
        known = tuple(folder for folder in moved if folder is not None)
        guessed = [join_directory(folder, path) for folder in self.cwd_guesses]

        self.cwd, self.cwd_candidates = (moved[0], ()) if len(moved) == 1 else (None, known)
        self.cwd_guesses = () if _list_folders(self) else tuple(dict.fromkeys(folder for folder in guessed if folder))

    def move_out_of_sight(self, target: str) -> None:
        """`cd` to a word known only when the line runs: the shell may then be anywhere, most likely where
        `guess_folders` says."""
        guesses = self.guess_folders(target)

        self.cwd, self.cwd_candidates, self.cwd_guesses = None, (), guesses

    def forget_folder(self) -> None:
        """`cd -`: the folder before is not kept, so the shell may be anywhere, with nothing to guess."""
        self.cwd, self.cwd_candidates, self.cwd_guesses = None, (), ()

    def record_cd_outcomes(self, origin: _FolderPlace) -> None:
        """After a `cd` from `origin`: a folder it reaches that cannot be entered when the hook reads the line, one that
        is missing, a file, or closed to this user, makes the `cd` fail and leave the shell where it was, as every
        shell does, unless an earlier command makes it, as `mkdir d && cd d` does (bash 3.2 and zsh 5.9,
        2026-12-23); the shell may then be in either, and the part after a `&&` or `||` that follows the `cd` in the
        one its result leads to."""
        reached = _read_folders(self)

        if not all(map(_can_enter_directory, _list_guessed_folders(self))):
            either = _join_folder_places(reached, origin)

            self.cwd, self.cwd_candidates, self.cwd_guesses = either
            self.cd_outcomes = _CdOutcomes(reached, origin, either)

    def move_or_stay(self, target: _Argument) -> None:
        """zsh's `autocd` runs a command of one word that names a folder as a `cd` to it, where bash runs it as a
        program, and zsh's `chdir` is a `cd` that bash lacks: the shell may then be in that folder or where it was,
        one of them when the hook knows both, or else most likely either."""
        folders = _list_guessed_folders(self)
        joined = [join_directory(folder, _read_cd_folder(target)) for folder in folders]
        moved = self.guess_folders(target.text) if target.dynamic else tuple(folder for folder in joined if folder)
        guesses = tuple(dict.fromkeys([*moved, *folders]))

        if _list_folders(self) and not target.dynamic and all(joined):
            self.cwd, self.cwd_candidates, self.cwd_guesses = _join_folder_places(
                (None, moved, ()), _read_folders(self)
            )
        else:
            self.cwd, self.cwd_candidates = None, ()
            self.cwd_guesses = guesses if len(guesses) <= MAX_FOLDER_CANDIDATES else ()

    def guess_folders(self, target: str) -> tuple[str, ...]:
        """Where a move to `target`, a path known only when the line runs, most likely goes: the folder its literal
        part names or, for a path that starts unknown, such as `"$(git rev-parse --show-toplevel)"`, the folder the
        shell is in now; more than MAX_FOLDER_CANDIDATES guesses leave none."""
        folders = _list_guessed_folders(self)
        guesses = [find_literal_folder(target, folder) for folder in folders or [None]]
        known = tuple(dict.fromkeys(folder for folder in guesses if folder))

        return known if len(known) <= MAX_FOLDER_CANDIDATES else ()

    def enter(self, origin: str, name: str) -> _ExpansionState:
        if self.depth >= MAX_EXPANSION_DEPTH:
            raise ExpansionLimitError(f"expansion deeper than {MAX_EXPANSION_DEPTH} levels at {origin}")
        else:
            combined_origin = f"{self.origin}{ORIGIN_SEPARATOR}{origin}" if self.origin else origin
            return dataclasses.replace(
                self,
                active_names=self.active_names | {name},
                depth=self.depth + 1,
                origin=combined_origin,
            )

    def enter_process(
        self,
        origin: str,
        name: str,
        last_part_in_subshell: bool = True,
        sets_last_word: bool = False,
    ) -> _ExpansionState:
        """Enter a program another process runs, such as `sh -c`, whose variables and aliases do not come back;
        the programs `hash` named stay with the shell that named them;
        `last_part_in_subshell` says its shell runs the last part of a pipe in a subshell, as bash and sh do, and
        `sets_last_word` that it sets `$_` after each command, as bash and zsh do and the `sh` of Debian and
        Ubuntu, dash, does not: there `$_` keeps the value the process started with (checked in dash 0.5.12,
        2026-12-01)."""
        child = self.enter(origin, name)
        given = {**self.variables, **self.command_variables, LAST_ARGUMENT_NAME: _make_hidden_argument()}
        variables = {key: value for key, value in given.items() if not key.startswith(HASHED_PROGRAM_PREFIX)}

        return dataclasses.replace(
            child,
            variables=variables,
            aliases=dict(self.aliases),
            process_lineage=(*self.process_lineage, next(_PROCESS_NUMBERS)),
            appends_words=False,
            command_variables={},
            functions=dict(self.functions),
            positional=_PositionalParameters(),
            local_names=None,
            last_part_in_subshell=last_part_in_subshell,
            sets_last_word=sets_last_word,
            shell_input=_ShellInput(),
            command_input=None,
        )

    def assign(self, name: str, value: _Argument) -> None:
        """Set a variable, whose value an attribute a declaration gave it, as `local -l` does, makes known only when
        the line runs."""
        current = self.variables.get(name)

        self.variables[name] = current if current is not None and current.attributed else value

    def bind_positional(self, words: Sequence[_Argument]) -> _ExpansionState:
        """The same shell with `$1`, `$2`, and `"$@"` standing for `words`, which stay unknown in a command `find
        -exec` or `xargs` runs, since those add words only when the line runs; from a word that may stand for any
        number of words, such as an unquoted `$(...)`, on, they are known only when the line runs too."""
        exact = [
            dataclasses.replace(word, forwarded=True)
            for word in itertools.takewhile(lambda word: word.count_known, words)
        ]
        known = _PositionalParameters(exact, len(exact) < len(words))

        return dataclasses.replace(self, positional=_PositionalParameters() if self.unknown_arguments else known)

    def take_snapshot(self) -> _ShellSnapshot:
        return _ShellSnapshot(
            self.cwd,
            dict(self.variables),
            dict(self.functions),
            self.positional.copy(),
            self.cwd_candidates,
            dict(self.aliases),
            dict(self.files),
            self.shell_input.texts,
            self.cwd_guesses,
        )

    def restore(self, snapshot: _ShellSnapshot) -> None:
        """Put a state back in place, since the states of one shell share their variables, functions, aliases, and
        words."""
        self.cwd = snapshot.cwd
        self.cwd_candidates = snapshot.cwd_candidates
        self.cwd_guesses = snapshot.cwd_guesses
        self.variables.clear()
        self.variables.update(snapshot.variables)
        self.functions.clear()
        self.functions.update(snapshot.functions)
        self.aliases.clear()
        self.aliases.update(snapshot.aliases)
        self.positional.words = snapshot.positional.copy().words
        self.positional.open_tail = snapshot.positional.open_tail
        self.files.clear()
        self.files.update(snapshot.files)
        self.shell_input.texts = snapshot.shell_input

    def leave_subshell(self, entry: _ShellSnapshot) -> None:
        """Get back the state a subshell started with, except the files it wrote, which stay written."""
        self.restore(dataclasses.replace(entry, files=dict(self.files)))

    def split_off(self) -> _ExpansionState:
        """A copy of this shell for a path the line may take instead, such as a builtin in place of a function of the
        same name, which copies every container a command changes, so that path changes nothing here (review of the
        code, 2026-12-02)."""
        return dataclasses.replace(
            self,
            variables=dict(self.variables),
            aliases=dict(self.aliases),
            command_variables=dict(self.command_variables),
            functions=dict(self.functions),
            positional=self.positional.copy(),
            local_names=None if self.local_names is None else set(self.local_names),
            files=dict(self.files),
            shell_input=_ShellInput(self.shell_input.texts),
        )

    def take_input(self, texts: Sequence[_Argument]) -> tuple[tuple[_Argument, ...], _ShellInput]:
        """Read `texts` as the input while a command or compound command with an input of its own runs, which an
        `exec <` in it changes only until it ends (checked in bash 3.2, zsh 5.9, and dash, 2026-12-02); returns the
        input the shell had, for `give_back_input`."""
        outer = (self.stdin, self.shell_input)

        self.stdin, self.shell_input = tuple(texts), _ShellInput()
        return outer

    def give_back_input(self, outer: tuple[tuple[_Argument, ...], _ShellInput]) -> None:
        self.stdin, self.shell_input = outer

    def with_input(self, texts: Sequence[_Argument] | None) -> _ExpansionState:
        """The same shell reading `texts` as its input, as `take_input` describes, or this state for None."""
        if texts is None:
            return self
        else:
            return dataclasses.replace(self, stdin=tuple(texts), shell_input=_ShellInput())

    @contextlib.contextmanager
    def keep_command_input(self, texts: tuple[_Argument, ...] | None) -> Iterator[None]:
        """Let eval, a function, or a sourced file the current command runs read `texts` as the input the command
        gives itself, until the command ends."""
        outer = self.command_input

        self.command_input = texts
        try:
            yield
        finally:
            self.command_input = outer

    def read_input(self) -> tuple[_Argument, ...]:
        """The input a command of this shell reads when it gives itself none."""
        return self.shell_input.texts if self.shell_input.texts is not None else self.stdin

    def mark_input_read(self) -> None:
        """A command that may read part of the shell's input leaves the rest known only when the line runs, as
        `read -n 1` leaves the rest for the next command (checked in bash 3.2 in the review of the code, 2026-12-02);
        an empty input stays empty."""
        has_text = any(text.text or text.dynamic for text in self.read_input())
        unknown = (_make_unknown_text(),)

        if has_text:
            self._replace_input(unknown)

    def _replace_input(self, texts: tuple[_Argument, ...]) -> None:
        """Change the input the next command of this shell reads, which `exec <` gave it or it started with."""
        if self.shell_input.texts is not None:
            self.shell_input.texts = texts
        else:
            self.stdin = texts

    def mark_last_word_unsure(self, *values: _Argument | None) -> None:
        """Make `$_` known only when the line runs, as any of the given values or the one it had."""
        self.variables[LAST_ARGUMENT_NAME] = _make_unsure_argument(self.variables.get(LAST_ARGUMENT_NAME), *values)

    def reads_math(self, name: str) -> bool:
        """Whether the shell reads a value given to the variable as math, as for one declared with `-i`, or with
        zsh's `-F` or `-E`, and as both shells do for their special integer variables, as zsh does for `SECONDS` and
        bash for `OPTIND` (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""
        return name in MATH_SPECIAL_VARIABLES or _reads_math(self.variables.get(name))


@dataclass
class _ShellSnapshot:
    """What commands change in the shell they run in, put back when a subshell ends and joined where the shell may
    take different paths, such as the arms of an `if` or the rounds of a loop; `cwd_candidates` holds the folders
    the shell may be in when those paths leave it in different ones, `cwd_guesses` those it most likely is in when
    a path hides its folder, `aliases` each definition an alias may have,
    None standing for none, `files` what the files the line wrote may hold, and `shell_input` the input `exec <` gave
    the shell."""

    cwd: str | None
    variables: dict[str, _Argument]
    functions: dict[str, tuple[_FunctionDefinition, ...]]
    positional: _PositionalParameters
    cwd_candidates: tuple[str, ...] = ()
    aliases: dict[str, tuple[str | None, ...]] = field(default_factory=dict)
    files: dict[str, _FileContents] = field(default_factory=dict)
    shell_input: tuple[_Argument, ...] | None = None
    cwd_guesses: tuple[str, ...] = ()

    def join(self, other: _ShellSnapshot) -> _ShellSnapshot:
        """A value both states agree on stays, any other is known only when the line runs, a function or an alias
        keeps every body either state gives it, and a file every content; an input both states do not share is known
        only when the line runs."""
        names = [*self.variables, *(name for name in other.variables if name not in self.variables)]
        function_names = [*self.functions, *(name for name in other.functions if name not in self.functions)]
        variables = {name: _join_values(self.variables.get(name), other.variables.get(name)) for name in names}
        functions = {
            name: _merge_definitions(self.functions.get(name, ()), other.functions.get(name, ()))
            for name in function_names
        }
        positional = self.positional.copy() if self.positional == other.positional else _PositionalParameters()
        cwd, candidates, guesses = _join_folders(self, other)
        shell_input = self.shell_input if self.shell_input == other.shell_input else (_make_unknown_text(),)

        return _ShellSnapshot(
            cwd,
            variables,
            functions,
            positional,
            candidates,
            _join_aliases(self, other),
            _join_files(self.files, other.files),
            shell_input,
            guesses,
        )

    def drop_last_word(self) -> _ShellSnapshot:
        variables = {name: value for name, value in self.variables.items() if name != LAST_ARGUMENT_NAME}

        return dataclasses.replace(self, variables=variables)

    def overlay(self, before: _ShellSnapshot, after: _ShellSnapshot) -> _ShellSnapshot:
        """This state with what another path of the shell changed, going from `before` to `after`, in place of its own
        values, so a join with it leaves the values that path changed known only when the line runs."""
        moved = _read_folders(after) != _read_folders(before)
        cwd, candidates, guesses = _read_folders(after if moved else self)
        variables = _overlay_changes(self.variables, before.variables, after.variables)
        functions = _overlay_changes(self.functions, before.functions, after.functions)
        aliases = _overlay_changes(self.aliases, before.aliases, after.aliases)
        files = _overlay_changes(self.files, before.files, after.files)
        shell_input = after.shell_input if after.shell_input != before.shell_input else self.shell_input

        return _ShellSnapshot(
            cwd, variables, functions, self.positional.copy(), candidates, aliases, files, shell_input, guesses
        )


@dataclass
class _PendingTrap:
    """A trap the line sets, with the join of every state the shell it was set in passes through after setting it,
    any of which a signal may find."""

    text: str
    state: _ExpansionState
    reached: _ShellSnapshot


@dataclass
class _CompoundEnds:
    """The commands holding a compound command's first and last reserved words: the pipe before the first, and the
    input redirection after the last, give the whole compound command its input."""

    opener: SimpleCommand
    closer: SimpleCommand


NO_COMPOUND_ENDS = _CompoundEnds(SimpleCommand(), SimpleCommand())


@dataclass
class _Loop:
    """`while`, `until`, `for`, or `select`: `head` is the condition or the word list read before each round, and
    `level` the subshells the loop runs in."""

    head: list[_Node]
    body: list[_Node]
    level: tuple[int, ...]
    ends: _CompoundEnds


@dataclass
class _Branches:
    """An `if` with its `elif` arms, each condition running when the ones before it fail."""

    arms: list[tuple[list[_Node], list[_Node]]]
    otherwise: list[_Node] | None
    level: tuple[int, ...]
    ends: _CompoundEnds


@dataclass
class _Case:
    """A `case`, whose arms may run one, none, or one after another; also commands whose order the hook cannot
    tell."""

    head: list[_Node]
    arms: list[list[_Node]]
    level: tuple[int, ...]
    ends: _CompoundEnds


@dataclass
class _Group:
    """A `{ }` group, or a compound command that is a part of a pipe, which with `in_subshell` runs in a subshell, so
    the state its commands leave is put back after it; the second has no reserved words of its own, so its `ends`
    are `NO_COMPOUND_ENDS`."""

    body: list[_Node]
    in_subshell: bool
    level: tuple[int, ...]
    ends: _CompoundEnds


@dataclass
class _AndOr:
    """Commands joined by `&&` and `||`: `first` always runs, and each later part runs after `&&` when the list
    before it succeeded and after `||` when it failed; a part holds the rest of a pipe it starts."""

    first: list[_Node]
    rest: list[tuple[str, list[_Node]]]
    level: tuple[int, ...]


_Node = Union[SimpleCommand, _Loop, _Branches, _Case, _Group, _AndOr]


@dataclass
class _StructureToken:
    """A reserved word of a compound command, `;;` ending a `case` arm, or, with no word, the command itself;
    `and_or` holds, on the first token of a command, the `&&` or `||` it follows, and `trailing` marks a `}` after
    a command's other words, which zsh reads as closing a group."""

    word: str
    command: SimpleCommand
    and_or: str = ""
    trailing: bool = False


class _StructureError(Exception):
    """Raised when a line's reserved words do not pair up as the hook reads them."""


class _StructureReader:
    """Group a line's commands into the loops, `if` arms, and `case` arms their reserved words make, so each can be
    read as often, and from the states, the shell may run it with."""

    def __init__(self, commands: list[SimpleCommand]) -> None:
        self._tokens = [token for command in commands for token in _list_structure_tokens(command)]
        self._index = 0

    def read(self) -> list[_Node]:
        return self._read_list(frozenset())

    def _read_list(self, stops: frozenset[str]) -> list[_Node]:
        """`;;` outside a `case`, and a `}` after a command's words outside a group, which bash reads as a word, end
        nothing."""
        nodes: list[_Node] = []

        while self._index < len(self._tokens) and self._tokens[self._index].word not in stops:
            token = self._tokens[self._index]

            self._index += 1
            if token.word != ARM_END and not token.trailing:
                _add_to_list(nodes, token, self._read_node(token))
        if stops and self._index >= len(self._tokens):
            raise _StructureError(f"no {' or '.join(sorted(stops))} to end a compound command")
        else:
            return nodes

    def _read_node(self, token: _StructureToken) -> _Node:
        if not token.word:
            return token.command
        elif token.word in CONDITION_LOOP_WORDS:
            return self._read_loop([], token.command)
        elif token.word in LOOP_KEYWORDS:
            return self._read_loop([self._take_command()], token.command)
        elif token.word == IF_WORD:
            return self._read_branches(token.command)
        elif token.word == CASE_WORD:
            return self._read_case(token.command)
        elif token.word == GROUP_OPEN:
            return self._read_group(token.command)
        elif token.word == REPEAT_WORD:
            raise _StructureError("zsh's repeat runs the command after it a number of times")
        else:
            raise _StructureError(f"{token.word} outside the compound command it ends")

    def _read_loop(self, head: list[_Node], opener: SimpleCommand) -> _Node:
        condition = self._read_list(DO_STOPS)

        self._expect(DO_WORD)
        body = self._read_list(DONE_STOPS)
        closer = self._expect(DONE_WORD)

        loop = _Loop([*head, *condition], body, opener.subshells, _CompoundEnds(opener, closer))

        return _place_in_pipe(loop, opener, closer)

    def _read_branches(self, opener: SimpleCommand) -> _Node:
        arms: list[tuple[list[_Node], list[_Node]]] = []
        ending = _StructureToken(ELIF_WORD, opener)

        while ending.word == ELIF_WORD:
            condition = self._read_list(THEN_STOPS)

            self._expect(THEN_WORD)
            arms.append((condition, self._read_list(ARM_STOPS)))
            ending = self._take_token()
        if ending.word == ELSE_WORD:
            otherwise: list[_Node] | None = self._read_list(FI_STOPS)
            closer = self._expect(FI_WORD)
        else:
            otherwise = None
            closer = ending.command
        branches = _Branches(arms, otherwise, opener.subshells, _CompoundEnds(opener, closer))

        return _place_in_pipe(branches, opener, closer)

    def _read_case(self, opener: SimpleCommand) -> _Node:
        head: list[_Node] = [self._take_command()]
        arms: list[list[_Node]] = []
        ending = _StructureToken(ARM_END, opener)

        while ending.word == ARM_END:
            arms.append(self._read_list(CASE_STOPS))
            ending = self._take_token()
        case = _Case(head, arms, opener.subshells, _CompoundEnds(opener, ending.command))

        return _place_in_pipe(case, opener, ending.command)

    def _read_group(self, opener: SimpleCommand) -> _Group:
        body = self._read_list(GROUP_STOPS)
        closer = self._expect(GROUP_CLOSE)

        in_subshell = opener.ends_pipe_apart or closer.feeds_pipe

        return _Group(body, in_subshell, opener.subshells, _CompoundEnds(opener, closer))

    def _take_command(self) -> SimpleCommand:
        token = self._tokens[self._index] if self._index < len(self._tokens) else None

        if token is None or token.word:
            raise _StructureError("a compound command without its first command")
        else:
            self._index += 1
            return token.command

    def _take_token(self) -> _StructureToken:
        token = self._tokens[self._index]

        self._index += 1
        return token

    def _expect(self, word: str) -> SimpleCommand:
        """The command holding the reserved word the compound command needs next."""
        token = self._take_token()

        if token.word != word:
            raise _StructureError(f"no {word} where the compound command needs one")
        else:
            return token.command


@dataclass
class _SubshellTracker:
    """The subshells the commands read so far run in, each with the state it started with, and the input the shell
    had before each one that reads an input of its own."""

    current: tuple[int, ...] = ()
    entered: dict[int, _ShellSnapshot] = field(default_factory=dict)
    outer_inputs: dict[int, tuple[tuple[_Argument, ...], _ShellInput]] = field(default_factory=dict)

    def move(
        self,
        following: tuple[int, ...],
        state: _ExpansionState,
        read_input: Callable[[int], list[_Argument] | None] | None = None,
    ) -> None:
        """Leave the subshells the next command does not run in, getting their starting state back but for the files
        they wrote, then enter the ones it does, each reading the input `read_input` finds for it. After a subshell
        bash keeps `$_` from before it while zsh empties it (checked in bash 3.2 and zsh 5.9, 2026-12-01), so it is
        known only when the line runs."""
        for number in reversed([number for number in self.current if number not in following]):
            inside = state.variables.get(LAST_ARGUMENT_NAME)

            state.leave_subshell(self.entered.pop(number))
            if number in self.outer_inputs:
                state.give_back_input(self.outer_inputs.pop(number))
            state.mark_last_word_unsure(inside)
        entering = [number for number in following if number not in self.entered]

        if entering:
            snapshot = state.take_snapshot()

            self.entered.update({number: snapshot for number in entering})
        for number in entering:
            texts = read_input(number) if read_input is not None else None

            if texts is not None:
                self.outer_inputs[number] = state.take_input(texts)
        self.current = following

    def leave_inner(self, level: tuple[int, ...], state: _ExpansionState) -> None:
        """Leave the subshells entered inside a compound command that runs in `level`, entering none."""
        self.move(tuple(number for number in self.current if number in level), state)

    def copy(self) -> _SubshellTracker:
        return _SubshellTracker(self.current, dict(self.entered), dict(self.outer_inputs))


class _Lexer:
    def __init__(
        self,
        text: str,
        last_part_in_subshell: bool = False,
        conditional_reading: _ConditionalReading | None = None,
        shell_reading: _ShellReading | None = None,
    ) -> None:
        """`last_part_in_subshell`: the shell runs a pipe's last part in a subshell too, as bash and sh do; zsh, the
        tool shell, runs it in the current shell. `conditional_reading`: what the lexer reading the text around
        this one knows about its `[[` tests. `shell_reading`: whose rules end math and `${ }` in the line this text
        is part of."""
        self._text = text
        self._last_part_in_subshell = last_part_in_subshell
        self._index = 0
        self._commands: list[SimpleCommand] = []
        self._pending_heredocs: list[_PendingHeredoc] = []
        self._subshells: list[int] = []
        self._open_count = False
        self._deferred_parts: list[_DeferredPart] = []
        self._open_compounds: list[_OpenCompound] = []
        self._pattern_due = False
        self._conditional_reading = conditional_reading or _ConditionalReading()
        self._shell_reading = shell_reading or _ShellReading()
        self._non_arithmetic: set[int] = set()
        self._math_texts: list[str] = []
        self._reexpanded_names: list[str] = []

    def parse(self) -> list[SimpleCommand]:
        self._parse_sequence("")
        return self._commands

    def read_single_word(self) -> str:
        self._skip_blanks()
        return restore_marks(self._read_word().text)

    def read_marked_text(self) -> tuple[str, tuple[str, ...]]:
        """The text read as the inside of double quotes, with its variables and substitutions marked, and the inside of
        each `${ }` it leaves to the expander."""
        text = self._read_double_quoted("")

        return text, tuple(part.parameter for part in self._deferred_parts)

    def _read_heredoc_delimiter(self) -> str:
        """The line that ends a here-document, from the word after `<<` as written: the shells only remove its quotes,
        so a `$`, a backtick, or a substitution in it stays text, as in `"$?"`; `$'…'` reads its escapes, and zsh
        keeps the `$` of `$"…"`, which bash and sh remove (bash 3.2, zsh 5.9, and sh, 2026-12-23)."""
        parts: list[str] = []

        while self._index < len(self._text):
            character = self._text[self._index]

            if self._text.startswith(LINE_CONTINUATION, self._index):
                self._index += len(LINE_CONTINUATION)
            elif character == BACKSLASH:
                parts.append(self._text[self._index + 1 : self._index + 2])
                self._index += 2
            elif character == SINGLE_QUOTE:
                parts.append(self._read_single_quoted())
            elif self._text.startswith(ANSI_C_QUOTE_OPEN, self._index):
                parts.append(self._read_ansi_c_quoted())
            elif self._text.startswith(LOCALE_QUOTE_OPEN, self._index):
                self._shell_reading.mark_difference()
                parts.append("" if self._shell_reading.bash_rules else "$")
                self._index += 1
            elif character == DOUBLE_QUOTE:
                self._index += 1
                parts.append(self._read_delimiter_double_quoted())
            else:
                parts.append(character)
                self._index += 1
        return "".join(parts)

    def scan_substitutions(self) -> list[SimpleCommand]:
        """The commands the substitutions in a text run, single-quoted ones included, and a command without words
        holding the math and the names to expand again it reads."""
        self._read_double_quoted("")
        self._finish(SimpleCommand())
        return self._commands

    def scan_glob_text(self) -> list[SimpleCommand]:
        """The commands a text zsh reads as one unquoted glob runs, blanks in it included, as the inside of an unquoted
        `${ }`: its substitutions, the code the qualifiers of its globs run, and a command without words holding the
        math and the names to expand again it reads."""
        while self._index < len(self._text):
            if self._is_at_glob_group():
                self._read_glob_group()
            elif self._is_word_break():
                self._index += 1
            else:
                self._read_word()
        self._finish(SimpleCommand())
        return self._commands

    def _parse_sequence(self, terminator: str) -> None:
        current = SimpleCommand()

        while self._index < len(self._text) and not self._is_at_terminator(terminator):
            current = self._parse_next(current)
        if self._is_at_terminator(terminator):
            self._index += len(terminator)
        self._finish(current)

    def _parse_next(self, current: SimpleCommand) -> SimpleCommand:
        character = self._text[self._index]

        if current.first_command_index is None:
            current.first_command_index = len(self._commands)
        if character in BLANK_CHARACTERS:
            self._index += 1
            return current
        elif self._text.startswith("\\\n", self._index):
            self._index += 2
            return current
        elif character == "\n" and self._is_before_header_end(current):
            self._index += 1
            return current
        elif character == "\n":
            self._index += 1
            self._finish(current)
            self._read_heredoc_bodies()
            return _start_after_line_break(current)
        elif character == "#":
            self._skip_comment()
            return current
        elif self._pattern_due and not self._is_at_case_end():
            return self._read_case_pattern(current)
        elif current.closes_compound and not self._is_at_command_end():
            self._finish(current)
            self._skip_always_word(current)
            return SimpleCommand()
        elif (
            self._text.startswith(ARITHMETIC_OPEN, self._index)
            and _is_arithmetic_start(current)
            and self._read_arithmetic(self._index)
        ):
            current.closes_compound = _is_loop_header(current)
            return current
        elif character == "(" and self._is_at_array_value(current):
            self._read_array_value(current)
            return current
        elif self._is_at_conditional_open(current) and self._read_conditional(current):
            return current
        elif character == "(" and _is_at_loop_list(current.words):
            return self._read_loop_list(current)
        elif character == "(" and self._is_at_function_header(current):
            self._index = self._text.index(")", self._index) + 1
            current.forgets_positional = True
            self._finish(current)
            return SimpleCommand()
        elif character == "(" and self._is_at_glob_word(current):
            current.words.append(self._read_glob_groups(Word("", False, "")))
            return current
        elif character == "(":
            self._index += 1
            self._finish(current)
            return self._read_subshell_list(current.piped_from)
        elif character == ")":
            self._index += 1
            self._finish(current)
            return SimpleCommand()
        elif self._is_process_substitution():
            current.words.append(self._read_word())
            return current
        elif REDIRECTION_PATTERN.match(self._text, self._index):
            self._read_redirection(current)
            return current
        elif character in ";&|":
            return self._read_operator(current)
        elif self._is_at_function_definition(current):
            return self._read_function_definition(current)
        else:
            current.words.append(self._read_word(self._is_at_assignment_place(current)))
            if self._is_glob_joinable(current):
                current.words[-1] = self._read_glob_groups(current.words[-1])
            self._note_compound_word(current)
            return current

    def _is_at_command_end(self) -> bool:
        """A separator, or a redirection, which still belongs to the command before it."""
        return (
            self._text[self._index] in COMMAND_END_CHARACTERS
            or REDIRECTION_PATTERN.match(self._text, self._index) is not None
        )

    def _note_compound_word(self, current: SimpleCommand) -> None:
        """A `}` or `esac` closes only the innermost group or `case` the line opened, and after `case word in`, or zsh's
        `case word {`, the words up to the next `)` are a pattern. zsh also reads a `}` after other words as closing a
        group, and `repeat` with its count before a command it runs that many times, where bash reads words and a
        command named `repeat` (checked in bash 3.2 and zsh 5.9, 2026-12-03), so such a line is read both ways."""
        last = current.words[-1]
        start_count = _count_command_start_words(current.words[:-1])
        starts_command = start_count == len(current.words) - 1
        is_zsh = not self._shell_reading.bash_rules
        case_closers = ZSH_CASE_CLOSERS if is_zsh else BASH_CASE_CLOSERS
        case_closer = _find_case_closer(current.words[start_count:], case_closers)

        if case_closer is not None:
            self._open_compounds.append(_OpenCompound(case_closer, True))
            self._pattern_due = True
            if last.text == GROUP_OPEN:
                self._shell_reading.mark_difference()
        elif _is_unquoted(last, GROUP_OPEN) and starts_command:
            self._open_compounds.append(_OpenCompound(GROUP_CLOSE, False))
        elif _is_unquoted(last, GROUP_CLOSE) and (starts_command or is_zsh):
            self._close_compound(GROUP_CLOSE)
            current.closes_compound = is_zsh
            if not starts_command:
                self._shell_reading.mark_difference()
        elif _is_unquoted(last, ESAC_WORD) and starts_command:
            self._close_compound(ESAC_WORD)
        elif _is_unquoted(last, REPEAT_WORD) and starts_command and is_zsh:
            self._read_repeat_count(current)

    def _close_compound(self, closer: str) -> None:
        """A closing word ends the innermost compound command the line opened when it is that command's closer."""
        if self._open_compounds and self._open_compounds[-1].closer == closer:
            self._open_compounds.pop()
            self._pattern_due = False

    def _read_repeat_count(self, current: SimpleCommand) -> None:
        """zsh's `repeat` takes the next word as its count, and the command after the count starts a command of its
        own, as in `repeat 2 git push` or `repeat 2 { git push }` (checked in zsh 5.9, 2026-12-03)."""
        self._skip_blanks()
        if self._index < len(self._text) and not self._is_word_break():
            current.words.append(self._read_word())
            current.repeats_next = True
            current.closes_compound = True
            self._shell_reading.mark_difference()

    def _skip_always_word(self, closed: SimpleCommand) -> None:
        """zsh reads `always` right after the `}` of a group as the start of the group that runs after it, and as a
        name anywhere else, even after a `;` (checked in zsh 5.9, 2026-12-03)."""
        end = self._index + len(ALWAYS_WORD)

        if (
            _is_unquoted(closed.words[-1], GROUP_CLOSE)
            and self._text.startswith(ALWAYS_WORD, self._index)
            and self._ends_at(end, WORD_BREAK_CHARACTERS)
        ):
            self._index = end
            self._shell_reading.mark_difference()

    def _skip_blanks(self) -> None:
        while self._index < len(self._text) and self._text[self._index] in BLANK_CHARACTERS:
            self._index += 1

    def _is_in_case(self) -> bool:
        return bool(self._open_compounds) and self._open_compounds[-1].is_case

    def _is_at_case_end(self) -> bool:
        closer = self._open_compounds[-1].closer if self._is_in_case() else ESAC_WORD
        end = self._index + len(closer)

        return self._text.startswith(closer, self._index) and self._ends_at(end, WORD_BREAK_CHARACTERS)

    def _ends_at(self, position: int, breaks: frozenset[str]) -> bool:
        return position == len(self._text) or self._text[position] in breaks

    def _read_case_pattern(self, current: SimpleCommand) -> SimpleCommand:
        """The words of a `case` pattern, up to its `)`, are matched rather than run, so they make no command, while
        the commands a substitution in one runs stay among the line's commands."""
        self._finish(current)
        self._pattern_due = False
        if self._text.startswith("(", self._index):
            self._index += 1
        while self._index < len(self._text) and self._text[self._index] != ")":
            if self._is_word_break():
                self._index += 1
            else:
                self._read_word()
        self._index += 1
        return SimpleCommand()

    def _is_at_conditional_open(self, current: SimpleCommand) -> bool:
        """A `[[` that starts a command and was not already found unclosed at this place, so a test nested in
        substitutions is read a bounded number of times."""
        return (
            self._text.startswith(CONDITIONAL_OPEN, self._index)
            and self._ends_at(self._index + len(CONDITIONAL_OPEN), CONDITIONAL_BREAKS)
            and _is_command_start(current.words)
            and (self._text, self._index) not in self._conditional_reading.unclosed
            and self._conditional_reading.words_left > 0
        )

    def _read_conditional(self, current: SimpleCommand) -> bool:
        """Inside `[[ ]]` the shell reads `&&`, `||`, parentheses, `<`, and `>` as parts of the test rather than as
        joined commands, a subshell, or redirections, so they stay words of the `[[` command, while the commands a
        substitution in it runs stay among the line's commands. Bash and zsh read on over line breaks and comments
        until `]]` and refuse the whole text, running none of it, when a `;` or its end comes first (checked
        2026-12-01). Such a test, a line break while a here-document waits for its body, or a test past the shared
        word limit takes the reading back, and the words are read as before, which finds every command the shell
        may run there."""
        mark = self._mark_place()
        words = [Word(CONDITIONAL_OPEN, False, CONDITIONAL_OPEN)]

        self._index += len(CONDITIONAL_OPEN)
        while self._is_inside_conditional():
            word = self._read_conditional_word()

            if word is not None:
                words.append(word)
                self._conditional_reading.words_left -= 1
        if self._index < len(self._text) and self._is_at_conditional_close():
            current.words.extend([*words, Word(CONDITIONAL_CLOSE, False, CONDITIONAL_CLOSE)])
            current.closes_compound = True
            self._index += len(CONDITIONAL_CLOSE)
            return True
        else:
            self._conditional_reading.unclosed.add((self._text, mark.index))
            self._return_to(mark)
            return False

    def _mark_place(self) -> _LexerMark:
        return _LexerMark(
            self._index,
            len(self._commands),
            list(self._pending_heredocs),
            self._open_count,
            tuple(self._open_compounds),
            self._pattern_due,
            tuple(self._math_texts),
            tuple(self._reexpanded_names),
        )

    def _return_to(self, mark: _LexerMark) -> None:
        self._index = mark.index
        del self._commands[mark.command_count :]
        self._pending_heredocs = mark.pending_heredocs
        self._open_count = mark.open_count
        self._open_compounds = list(mark.open_compounds)
        self._pattern_due = mark.pattern_due
        self._math_texts = list(mark.math_texts)
        self._reexpanded_names = list(mark.reexpanded_names)

    def _read_conditional_word(self) -> Word | None:
        """One word of a conditional expression, an operator that joins, groups, or compares its tests included; None
        for the blanks, line breaks, and comments between them."""
        operator = next((item for item in CONDITIONAL_OPERATORS if self._text.startswith(item, self._index)), None)

        if self._text[self._index] in " \t\n":
            self._index += 1
            return None
        elif self._text[self._index] == "#":
            self._skip_comment()
            return None
        elif self._text.startswith("\\\n", self._index):
            self._index += 2
            return None
        elif operator is not None and not self._is_process_substitution():
            self._index += len(operator)
            return Word(operator, False, operator)
        else:
            return self._read_word()

    def _is_inside_conditional(self) -> bool:
        return (
            self._index < len(self._text)
            and not self._is_at_conditional_close()
            and self._text[self._index] != CONDITIONAL_STOP
            and not (self._text[self._index] == "\n" and self._pending_heredocs)
            and self._conditional_reading.words_left > 0
        )

    def _is_at_conditional_close(self) -> bool:
        end = self._index + len(CONDITIONAL_CLOSE)

        return self._text.startswith(CONDITIONAL_CLOSE, self._index) and self._ends_at(end, CONDITIONAL_BREAKS)

    def _finish(self, command: SimpleCommand) -> None:
        """Add a command with what it holds, an `(( ))` that reads only math included."""
        if command.has_content() or command.function_definition or self._math_texts or self._reexpanded_names:
            command.math_texts = self._math_texts
            command.reexpanded_names = self._reexpanded_names
            self._math_texts = []
            self._reexpanded_names = []
            ends_pipe = self._last_part_in_subshell and command.piped_from is not None
            pipe_subshell = (self._take_subshell_number(),) if ends_pipe else ()

            command.subshells = (*self._subshells, *pipe_subshell)
            command.level = tuple(self._subshells)
            command.ends_pipe_apart = ends_pipe
            if command.function_definition:
                command.function_definition.redirections = command.redirections
                command.function_definition.heredocs = command.heredocs
            self._split_reserved_words(command)
            self._commands.append(command)

    def _split_reserved_words(self, command: SimpleCommand) -> None:
        """The commands a substitution in a command runs come before it but after its leading reserved words, as
        `else` in `else echo $(git x)`, so those words become a command of their own ahead of them, keeping whether
        the `&&` or `||` before the command or that it ends a pipe, which then holds for the compound command they
        open."""
        start = command.first_command_index
        count = _count_reserved_words(command.words)

        if start is not None and start < len(self._commands) and 0 < count < len(command.words):
            reserved = SimpleCommand(
                words=command.words[:count],
                subshells=tuple(self._subshells),
                and_or=command.and_or,
                level=tuple(self._subshells),
                ends_pipe_apart=command.ends_pipe_apart,
            )

            self._commands.insert(start, reserved)
            command.words = command.words[count:]
            command.and_or = ""

    def _read_function_definition(self, current: SimpleCommand) -> SimpleCommand:
        """Keep `name() { body; }` as a definition whose body runs at each call, ending the reserved words before it,
        such as `then`, as a command of their own; the definition gathers the redirections after it, and one that
        starts the command stays after the `&&`, `||`, or `|` before it. A body this reading cannot close is read
        word by word as before."""
        match = FUNCTION_DEFINITION_PATTERN.match(self._text, self._index)
        body_start = match.end() if match else self._index
        body_end = self._find_function_body_end(body_start)

        if match and body_end is not None:
            definition = _FunctionDefinition(match.group(1) or match.group(2), self._text[body_start:body_end])

            self._index = body_end + 1
            self._finish(current)
            return SimpleCommand(
                function_definition=definition,
                piped_from=None if current.words else current.piped_from,
                and_or="" if current.words else current.and_or,
            )
        else:
            current.words.append(self._read_word())
            return current

    def _find_function_body_end(self, start: int) -> int | None:
        """Where the `}` closing a function body is: one that starts a command and closes no `{` group the body
        opens. None when the line ends first or a here-document of the body is still to read after it."""
        lexer = self._make_inner_lexer(self._text)
        current = SimpleCommand()
        depth = 0

        lexer._index = start
        while lexer._index < len(lexer._text):
            if lexer._is_at_reserved_brace(current, GROUP_CLOSE):
                if depth == 0:
                    return None if lexer._pending_heredocs else lexer._index
                else:
                    depth -= 1
                    lexer._index += 1
            elif lexer._is_at_reserved_brace(current, GROUP_OPEN):
                depth += 1
                lexer._index += 1
            else:
                current = lexer._parse_next(current)
        return None

    def _is_at_function_definition(self, current: SimpleCommand) -> bool:
        """A definition starts a command; one read while a here-document waits for its body is left to the word
        reading, since the body lines that follow belong to that here-document."""
        starts_command = _is_command_start(current.words) and not self._pending_heredocs

        return starts_command and bool(FUNCTION_DEFINITION_PATTERN.match(self._text, self._index))

    def _is_at_function_header(self, current: SimpleCommand) -> bool:
        """`name()` before a body that is not a `{ }` group, as `name() ( body )`, which this reading does not keep
        as a definition."""
        names = _list_function_names(current.words)

        return bool(names) and bool(FUNCTION_HEADER_PATTERN.match(self._text, self._index))

    def _is_at_glob_group(self) -> bool:
        """A `(` right where the reading stands that holds something, as an empty `()` ends the name of a function."""
        return self._text.startswith("(", self._index) and not FUNCTION_HEADER_PATTERN.match(self._text, self._index)

    def _is_at_glob_word(self, current: SimpleCommand) -> bool:
        """A `(` among the words of a command starts a glob in zsh, as in `ls (a|b)*` or `git (x)(N) push`, which runs
        `git push` where no name matches, and an error in bash, while one where a command starts opens a subshell
        (checked in zsh 5.9 and bash 3.2, 2026-12-03)."""
        return not _is_command_start(current.words) and self._is_at_glob_group()

    def _is_glob_joinable(self, current: SimpleCommand) -> bool:
        """Whether `( )` groups right after the word just read join it as a glob: not after reserved words, the name an
        array's values follow, or a word math starts after, as in `for((`."""
        is_math = self._text.startswith(ARITHMETIC_OPEN, self._index) and _is_arithmetic_start(current)

        return not _is_command_start(current.words) and not is_math and not self._is_at_array_value(current)

    def _read_glob_groups(self, word: Word) -> Word:
        """Read the `( )` groups right after a word and the text joined to them, which zsh reads as one glob, whose
        names only the run knows, and bash as an error (checked in zsh 5.9 and bash 3.2, 2026-12-03). The text of each
        group outside its substitutions is also read as commands, as fish runs a `( )` and the hook read it as a
        subshell before, so no command read before is lost."""
        while self._is_at_glob_group():
            plain = self._read_glob_group()

            self._add_subshell_commands(self._make_inner_lexer(plain).parse())
            if not self._is_at_glob_group():
                word = self._join_glob_text(dataclasses.replace(word, text=word.text + UNKNOWN_MARK, open_count=True))
        return word

    def _join_glob_text(self, word: Word) -> Word:
        """zsh keeps the text right after a glob's `( )` groups in the same word, as in `q(x)y`."""
        if self._index < len(self._text) and not self._is_word_break():
            following = self._read_word()

            return dataclasses.replace(following, text=word.text + following.text, unquoted_prefix="", open_count=True)
        else:
            return word

    def _read_glob_group(self) -> str:
        """Read the `( )` group of a glob that starts where the reading stands, and return its text with each
        substitution as a value only the run knows. zsh runs code for each name where an `e` or `+` stands in a group
        of qualifiers, and reads the qualifiers after the substitutions in them, which may give such a letter (checked
        in zsh 5.9, 2026-12-03), so either is code the hook cannot read ahead; it reads each subscript of the
        qualifiers as math."""
        start = self._index + 1

        self._index = start
        plain, holds_pattern = self._walk_glob_group()
        group = self._text[start : self._index]
        qualifiers = _find_qualifiers(group, holds_pattern)

        if self._text.startswith(")", self._index):
            self._index += 1
        self._math_texts.extend(_find_qualifier_subscripts(qualifiers))
        if not GLOB_QUALIFIER_CODE_CHARACTERS.isdisjoint(qualifiers):
            self._add_hidden_qualifier_code(f"({group})")
        return plain

    def _walk_glob_group(self) -> tuple[str, bool]:
        """Read a group of a glob up to its `)` with the lexer's own readers, as zsh reads it: blanks, line breaks, `|`,
        `<`, and `>` stay in the word, a `;` or `&` ends it even inside the group, and the substitutions in it run,
        `<( )` and `>( )` too (checked in zsh 5.9, 2026-12-03). Returns its text with each substitution as a value only
        the run knows, and whether it holds a `|` or an inner group, which make zsh read it as a pattern."""
        plain: list[str] = []
        depth = 0
        holds_pattern = False

        while self._index < len(self._text) and self._text[self._index] not in GLOB_WORD_ENDS:
            character = self._text[self._index]
            start = self._index

            if character == ")" and depth == 0:
                break
            elif character == BACKSLASH:
                self._index += 2
            elif character == "'":
                self._read_single_quoted()
            elif character == '"':
                self._index += 1
                self._read_double_quoted('"')
            elif character == "`":
                self._read_backtick()
            elif character == "$":
                self._read_dollar(False)
            elif self._is_process_substitution():
                self._read_process_substitution()
            else:
                depth += GROUP_DEPTH_CHANGES.get(character, 0)
                holds_pattern = holds_pattern or character == "(" or (character == GLOB_ALTERNATIVE and depth == 0)
                self._index += 1
            piece = self._text[start : self._index]

            plain.append(UNKNOWN_MARK if _is_substituted(piece) else piece)
        return "".join(plain), holds_pattern

    def _add_hidden_code(self, text: str) -> None:
        """Code the hook cannot read ahead, as a command of its own among those the line runs."""
        self._add_subshell_commands([SimpleCommand(words=[Word(text, True, "")], hides_code=True)])

    def _add_hidden_qualifier_code(self, text: str) -> None:
        """Code a glob's qualifiers run, which the hook cannot read ahead, as a command of its own."""
        hidden = SimpleCommand(words=[Word(text, True, "")], hides_code=True, hides_qualifier_code=True)

        self._add_subshell_commands([hidden])

    def _is_at_reserved_brace(self, current: SimpleCommand, brace: str) -> bool:
        """`{` and `}` are reserved words only where a command starts, which is also right after another reserved
        word such as `then` or `fi`."""
        following = self._text[self._index + 1 : self._index + 2]
        starts_command = all(not word.quoted and word.text in COMMAND_START_WORDS for word in current.words)
        is_word = not following or following in WORD_BREAK_CHARACTERS

        return starts_command and is_word and self._text.startswith(brace, self._index)

    def _parse_subshell(self) -> int:
        """Read a subshell, whose commands keep the values they read again, apart from those read around it; returns
        its number."""
        outer_math = self._math_texts
        outer_names = self._reexpanded_names
        number = self._take_subshell_number()

        self._math_texts = []
        self._reexpanded_names = []
        self._subshells.append(number)
        self._parse_sequence(")")
        self._subshells.pop()
        self._math_texts = outer_math
        self._reexpanded_names = outer_names
        return number

    def _read_subshell_list(self, piped_from: SimpleCommand | None) -> SimpleCommand:
        """Read `( list )`, whose commands read the input the redirections after its `)` give, else the pipe before
        it; those redirections go to the command returned, which the reading of the line goes on filling."""
        start = len(self._commands)
        number = self._parse_subshell()
        following = SimpleCommand(closes_subshell=True)

        for command in self._commands[start:]:
            if number in command.subshells:
                command.subshell_inputs[number] = (piped_from, following)
        return following

    def _add_subshell_commands(self, commands: list[SimpleCommand]) -> None:
        """Commands a substitution runs, each in a subshell of its own inside the current ones."""
        number = self._take_subshell_number()

        for command in commands:
            command.subshells = (*self._subshells, number, *command.subshells)
        self._commands.extend(commands)

    def _make_inner_lexer(self, text: str) -> _Lexer:
        """A lexer for text this line runs inside its own, such as a substitution's, sharing what is known of its
        `[[` tests and whose rules end its math."""
        return _Lexer(text, conditional_reading=self._conditional_reading, shell_reading=self._shell_reading)

    def _take_subshell_number(self) -> int:
        """A number no other subshell in this process has, so subshells read by nested lexers never share one."""
        return next(_SUBSHELL_NUMBERS)

    def _read_operator(self, current: SimpleCommand) -> SimpleCommand:
        """A command after `&&` or `||` runs by the status of the commands before it; a part before `|`, a function
        definition too, runs in a subshell of its own."""
        operator = next(item for item in OPERATORS if self._text.startswith(item, self._index))
        is_pipe = operator in PIPE_OPERATORS
        following = SimpleCommand(and_or=operator if operator in AND_OR_OPERATORS else "")

        self._index += len(operator)
        self._finish(current)
        if operator in CASE_ARM_ENDS and self._commands:
            self._commands[-1].ends_case_arm = True
        if operator in CASE_ARM_ENDS:
            self._pattern_due = self._is_in_case()
        if is_pipe and (current.words or current.function_definition or current.closes_subshell):
            following.piped_from = current
            current.subshells = (*current.subshells, self._take_subshell_number())
            current.feeds_pipe = True
        current.in_background = operator == BACKGROUND_OPERATOR
        return following

    def _read_redirection(self, current: SimpleCommand) -> None:
        match = REDIRECTION_PATTERN.match(self._text, self._index)
        matched = match.group()
        operator = matched.lstrip("0123456789")
        descriptor = matched[: len(matched) - len(operator)]

        self._index = match.end()
        self._skip_blanks()
        has_target = self._index < len(self._text) and not self._is_word_break()
        target = self._read_word() if has_target else Word("", False, "")

        if operator in HEREDOC_OPERATORS:
            delimiter = self._make_inner_lexer(target.source)._read_heredoc_delimiter()
            pending = _PendingHeredoc(delimiter, operator == "<<-", not target.quoted, current)
            self._pending_heredocs.append(pending)
        else:
            target = self._read_glob_groups(target)
        if operator == HERE_STRING_OPERATOR:
            current.here_strings.append(target)
        if operator in FILE_WRITE_OPERATORS or operator in STANDARD_INPUT_OPERATORS:
            current.redirections.append(_FileRedirection(operator, target, descriptor))

    def _read_delimiter_double_quoted(self) -> str:
        """The inside of double quotes in a here-document's delimiter, where a backslash escapes only `$`, a backtick,
        `"`, a backslash, or a line break, and nothing is expanded."""
        parts: list[str] = []

        while self._index < len(self._text) and self._text[self._index] != DOUBLE_QUOTE:
            escaped = self._read_double_quote_escape()

            if escaped is not None:
                parts.append(escaped)
            else:
                parts.append(self._text[self._index])
                self._index += 1
        self._index += 1
        return "".join(parts)

    def _read_double_quote_escape(self) -> str | None:
        """What a backslash at the reading position gives inside double quotes, past it: nothing for a line
        continuation, the next character when it is one a backslash escapes there; None, reading nothing, otherwise."""
        following = self._text[self._index + 1 : self._index + 2]

        if self._text[self._index] != BACKSLASH:
            return None
        elif following == LINE_BREAK:
            self._index += 2
            return ""
        elif following in DOUBLE_QUOTE_ESCAPES:
            self._index += 2
            return following
        else:
            return None

    def _read_heredoc_bodies(self) -> None:
        """The shell expands a here-document before its command runs, so the values its body reads again are read
        with the command's own, ahead of what the command changes."""
        for pending in self._pending_heredocs:
            body, is_terminated = self._read_heredoc_body(pending)

            pending.owner.heredocs.append(Word(body, not pending.expands, "", unterminated=not is_terminated))
            if pending.expands:
                commands = self._make_inner_lexer(body).scan_substitutions()

                self._add_subshell_commands(_move_value_reads(commands, pending.owner))
        self._pending_heredocs = []

    def _read_heredoc_body(self, pending: _PendingHeredoc) -> tuple[str, bool]:
        """The here-document's text, and whether a delimiter line ended it before the line did."""
        lines: list[str] = []
        is_terminated = False

        while self._index < len(self._text) and not is_terminated:
            end = self._text.find("\n", self._index)
            line_end = end if end >= 0 else len(self._text)
            line = self._text[self._index:line_end]
            compared = line.lstrip("\t") if pending.strip_tabs else line

            self._index = line_end + 1
            if compared == pending.delimiter:
                is_terminated = True
            else:
                lines.append(line)
        return "\n".join(lines), is_terminated

    def _is_at_assignment_place(self, current: SimpleCommand) -> bool:
        """Whether a word here may assign, as only words before a command's name do."""
        rest = current.words[_count_command_start_words(current.words) :]

        return all(ASSIGNMENT_PATTERN.match(word.unquoted_prefix) or word.assigns_element for word in rest)

    def _is_at_literal_subscript(self, word_start: int) -> bool:
        """Whether the `[` here starts an element assignment's subscript that bash ends by counting brackets as
        written, quotes and substitutions included, where zsh reads them as quotes and substitutions, as in
        `X[${a:-"}"]=1 git push`, which bash runs and zsh refuses (checked in bash 3.2 and zsh 5.9, 2026-12-27)."""
        name = _fold_line_continuations(self._text[word_start : self._index])
        end = _find_literal_subscript_end(self._text, self._index)
        span = self._text[self._index : end] if end >= 0 else ""
        operator_start = _skip_line_continuations(self._text, end) if end >= 0 else end
        differs = (
            end >= 0
            and NAME_PATTERN.fullmatch(name) is not None
            and ELEMENT_ASSIGNMENT_OPERATOR_PATTERN.match(self._text, operator_start) is not None
            and any(mark in span for mark in _LITERAL_SUBSCRIPT_MARKS)
            and not _reads_subscript_alike(_fold_line_continuations(span[1:-1]))
        )

        if differs:
            self._shell_reading.mark_difference()
        return differs and self._shell_reading.bash_rules

    def _read_word(self, assignment_place: bool = False) -> Word:
        """Read one word, keeping whether it may become any number of words; a substitution inside it reads words of
        its own, so the outer word's reading is put back after it."""
        parts: list[str] = []
        prefix: list[str] = []
        bare: list[str] = []
        start = self._index
        quoted = False
        literal = True
        outer_open_count = self._open_count
        outer_parts = self._deferred_parts

        self._open_count = False
        self._deferred_parts = []
        while self._index < len(self._text) and not self._is_word_break():
            character = self._text[self._index]

            if self._text.startswith("\\\n", self._index):
                self._index += 2
            elif character == BACKSLASH:
                parts.append(self._text[self._index + 1:self._index + 2])
                self._index += 2
                quoted = True
                literal = False
            elif character == "'":
                parts.append(self._read_single_quoted())
                quoted = True
                literal = False
            elif character == '"':
                self._index += 1
                parts.append(self._read_double_quoted('"'))
                quoted = True
                literal = False
            elif character == "`":
                parts.append(self._read_backtick())
                literal = False
                self._open_count = True
            elif character == "$":
                text, is_quoted = self._read_dollar(False)

                parts.append(text)
                quoted = quoted or is_quoted
                literal = False
                self._open_count = self._open_count or (not is_quoted and _opens_field_count(text))
            elif character in "<>" or self._is_at_zsh_process_substitution(start):
                parts.append(self._read_process_substitution())
                literal = False
            elif character == SUBSCRIPT_OPEN and assignment_place and self._is_at_literal_subscript(start):
                end = _find_literal_subscript_end(self._text, self._index)
                parts.append(self._text[self._index : end])
                self._index = end
                literal = False
            else:
                parts.append(character)
                bare.append(character)
                self._index += 1
                if literal:
                    prefix.append(character)
        open_count = self._open_count or _expands_bare_text("".join(bare)) or _joins_positional_list(parts)
        deferred_parts = tuple(self._deferred_parts)

        self._open_count = outer_open_count
        self._deferred_parts = outer_parts
        if self._index == start:
            self._index += 1
        source = self._text[start : self._index]
        assigns_element = _is_element_assignment_source(source)
        names_program = _EQUALS_PROGRAM_PATTERN.match(source) is not None
        text = "".join(parts)

        if names_program:
            self._shell_reading.mark_difference()
        if names_program and not self._shell_reading.bash_rules:
            return Word(
                text[1:], quoted, "".join(prefix)[1:], open_count, deferred_parts, source, names_program=True
            )
        else:
            return Word(
                "".join(parts), quoted, "".join(prefix), open_count, deferred_parts, source, False, assigns_element
            )

    def _is_at_zsh_process_substitution(self, word_start: int) -> bool:
        """zsh runs `=( )` that starts a word as a process substitution, as in `cat =(cmd)`, which bash rejects (checked
        in zsh 5.9 and bash 3.2, 2026-12-03)."""
        return self._index == word_start and self._text.startswith(ZSH_PROCESS_SUBSTITUTION_START, self._index)

    def _read_single_quoted(self) -> str:
        end = self._text.find("'", self._index + 1)
        closing = end if end >= 0 else len(self._text)
        content = self._text[self._index + 1:closing]

        self._index = closing + 1
        return content

    def _read_double_quoted(self, closing: str) -> str:
        parts: list[str] = []

        while self._index < len(self._text) and not (closing and self._text[self._index] == closing):
            character = self._text[self._index]
            escaped = self._read_double_quote_escape()

            if escaped is not None:
                parts.append(escaped)
            elif character == "$":
                parts.append(self._read_dollar(True)[0])
            elif character == "`":
                parts.append(self._read_backtick())
            else:
                parts.append(character)
                self._index += 1
        if closing and self._index < len(self._text):
            self._index += 1
        return "".join(parts)

    def _read_dollar(self, inside_double_quotes: bool) -> tuple[str, bool]:
        """Read a `$` form; outside double quotes, zsh's `$~name` reads the value as a glob, whose qualifiers may run
        code only the run knows (checked in zsh 5.9, 2026-12-03). zsh reads `$=name`, `$^name`, and `$~name` as
        `${=name}` and its kin, inside double quotes too, so `$=x` splits the value into words as `${=x}` does,
        where bash reads plain text (checked in zsh 5.9, 2026-12-21, after `x='commit -m m'; git $=x` passed the commit
        check)."""
        following = self._text[self._index + 1:self._index + 2]
        glob_subst_match = None if inside_double_quotes else DOLLAR_GLOB_SUBST_PATTERN.match(self._text, self._index)
        flagged_match = DOLLAR_FLAGGED_NAME_PATTERN.match(self._text, self._index)

        if glob_subst_match:
            self._add_hidden_code(glob_subst_match.group())
        if following == "'" and not inside_double_quotes:
            return self._read_ansi_c_quoted(), True
        elif following == '"' and not inside_double_quotes:
            self._index += 2
            return self._read_double_quoted('"'), True
        elif self._text.startswith(ARITHMETIC_OPEN, self._index + 1) and self._read_arithmetic(self._index + 1):
            return self._mark_math_result(), False
        elif self._text.startswith(BRACKET_MATH_OPEN, self._index) and self._read_bracket_math():
            return self._mark_math_result(), False
        elif following == "(":
            body_start = self._index + 2
            start = len(self._commands)

            self._read_parenthesized_code(body_start)
            return self._mark_command_substitution(self._text[body_start : self._index - 1], start), False
        elif following == "{":
            return self._read_braced_parameter(inside_double_quotes), False
        elif flagged_match:
            parameter = flagged_match.group(1)
            name = parameter.lstrip(ZSH_SPLIT_FLAG)
            flags = parameter[: len(parameter) - len(name)]
            is_whole_value = not self._text.startswith(ZSH_PARAMETER_SUFFIX_STARTS, flagged_match.end())

            self._index = flagged_match.end()
            self._read_zsh_subscript()
            if is_whole_value and flags == ZSH_SPLIT_FLAG and NAME_PATTERN.fullmatch(name):
                return _mark_variable(name, False), False
            else:
                self._open_count = self._open_count or _splits_in_zsh(parameter)
                return self._defer_part(_DeferredPart(parameter=parameter)), False
        elif NAME_PATTERN.match(self._text, self._index + 1):
            match = NAME_PATTERN.match(self._text, self._index + 1)

            self._index = match.end()
            self._read_zsh_subscript()
            return _mark_variable(match.group(), inside_double_quotes), False
        elif following and following in POSITIONAL_FIRST_CHARACTERS and not self._is_at_zsh_parameter_form(following):
            self._index += 2
            return _mark_variable(following, inside_double_quotes), False
        elif following and following in SPECIAL_PARAMETER_CHARACTERS:
            self._index += 2
            return NUMBER_PART if following in NUMBER_PARAMETER_CHARACTERS else UNKNOWN_MARK, False
        else:
            self._index += 1
            return "$", False

    def _mark_math_result(self) -> str:
        """The mark for what the math just read gives: a number zsh may write with letters, as `16#FF`, `Inf`, or
        `1e+20`, which reads back as the same number only whole, or text the hook cannot know after zsh's `[##16]`,
        which writes `FF` for 255 (checked in zsh 5.9, 2026-12-03)."""
        return UNKNOWN_MARK if ZSH_OUTPUT_BASE_OPEN in self._math_texts[-1] else MATH_NUMBER_PART

    def _read_zsh_subscript(self) -> None:
        """Keep the subscript zsh reads as math right after a name, as in `$name[$i]`, where bash reads plain text
        after the name, and the substitutions zsh runs there inside quotes too (checked in zsh 5.9, 2026-12-03)."""
        if self._text.startswith(SUBSCRIPT_OPEN, self._index):
            end = _find_closing_bracket(self._text, self._index + 1, *MATH_BRACKETS)
            subscript = self._text[self._index + 1 : end]

            self._math_texts.append(subscript)
            if MATH_QUOTE_CHARACTERS & set(subscript):
                self._add_subshell_commands(self._make_inner_lexer(subscript).scan_substitutions())

    def _is_at_zsh_parameter_form(self, following: str) -> bool:
        """zsh reads `$10` as the tenth word, `$#name` as a length, `$@[1]` as a subscript, and `$1:h` as a modifier,
        where bash reads `${1}0` and plain text after the parameter, so either reading may be the one that runs."""
        after = self._text[self._index + 2 : self._index + 4]
        first, second = after[:1], after[1:2]

        return (
            (following.isdigit() and first.isdigit())
            or (following == POSITIONAL_COUNT and (first.isalnum() or first == "_"))
            or first == "["
            or (first == ":" and second.isalpha())
        )

    def _read_ansi_c_quoted(self) -> str:
        """The text of a `$'…'`, which bash ends at a null character, where zsh keeps it (bash 3.2 and zsh 5.9,
        2026-12-23), with each character that is one of the parser's own marks, as `$'\\b'` or `$'\\x04'` gives, read
        as a replacement character so it never passes for one."""
        parts: list[str] = []
        end = _skip_bash_quote(self._text, self._index + 1, True) - 1

        self._index += 2
        while self._index < end:
            character = self._text[self._index]

            if character == BACKSLASH and self._index + 1 < end:
                parts.append(self._read_ansi_c_escape(end))
            else:
                parts.append(character)
                self._index += 1
        self._index = end + 1
        text = "".join(parts)

        if NULL_CHARACTER in text:
            self._shell_reading.mark_difference()
        kept = text.partition(NULL_CHARACTER)[0] if self._shell_reading.bash_rules else text

        return kept.translate(MARK_REPLACEMENTS)

    def _read_ansi_c_escape(self, end: int) -> str:
        """One escape of a `$'…'`: bash 3.2 keeps `\\u` and `\\U` and an escape it does not know as written and reads
        `\\cX` as a control character, where zsh reads the code `\\u` gives and drops the backslash of the others
        (bash 3.2 and zsh 5.9, 2026-12-23), and `\\c` at the quote's end as a backslash; an octal code keeps its last
        byte, as both shells do, and a code past Unicode's last or a surrogate reads as a replacement character. The
        quote ends at `end`, where both shells find it first, pairing each backslash with the next character, so `\\c`
        before an escaped backslash, as in `$'\\c\\\\'`, leaves that backslash's own as written (bash 3.2.57,
        2026-12-23)."""
        following = self._text[self._index + 1]
        numeric_match = ANSI_C_NUMERIC_ESCAPE_PATTERN.match(self._text, self._index + 1, end)
        bash_rules = self._shell_reading.bash_rules
        is_unicode = following in ANSI_C_UNICODE_ESCAPES
        control_letter = self._text[self._index + 2 : min(self._index + 3, end)]

        if is_unicode or not (following in ANSI_C_ESCAPES or numeric_match):
            self._shell_reading.mark_difference()
        if following in ANSI_C_ESCAPES:
            self._index += 2
            return ANSI_C_ESCAPES[following]
        elif numeric_match and not (bash_rules and is_unicode):
            digits = next(group for group in numeric_match.groups() if group)
            code = int(digits, 8) & BYTE_BITS if numeric_match.group(4) else int(digits, 16)

            self._index = numeric_match.end()
            return chr(code) if code <= MAX_CHARACTER_CODE and code not in SURROGATE_CODES else REPLACEMENT_CHARACTER
        elif bash_rules and following == ANSI_C_CONTROL_ESCAPE and control_letter not in ("", SINGLE_QUOTE):
            self._index += 3
            return chr(ord(control_letter) & CONTROL_CHARACTER_BITS)
        elif bash_rules and following == ANSI_C_CONTROL_ESCAPE:
            self._index += 2
            return BACKSLASH
        else:
            self._index += 2
            return BACKSLASH + following if bash_rules else following

    def _read_braced_parameter(self, inside_double_quotes: bool) -> str:
        start = self._index + len(PARAMETER_OPEN)
        end = self._find_parameter_end(start, inside_double_quotes)
        inner = self._text[start:end]

        self._index = end + 1
        if NAME_PATTERN.fullmatch(inner) or POSITIONAL_NAME_PATTERN.fullmatch(inner):
            return _mark_variable(inner, inside_double_quotes)
        elif inner.startswith(ZSH_SPLIT_FLAG) and NAME_PATTERN.fullmatch(inner[len(ZSH_SPLIT_FLAG) :]):
            return _mark_variable(inner[len(ZSH_SPLIT_FLAG) :], False)
        elif FORWARD_ALL_PATTERN.fullmatch(inner):
            return _mark_variable(POSITIONAL_ALL, True)
        else:
            self._open_count = self._open_count or POSITIONAL_ALL in inner or _splits_in_zsh(inner)
            self._math_texts.extend(_find_parameter_math(inner))
            self._reexpanded_names.extend(_find_reexpanded_names(inner))
            self._read_parameter_body(inner, inside_double_quotes)
            if PARAMETER_LENGTH_PATTERN.fullmatch(inner):
                return NUMBER_PART
            else:
                return self._defer_part(_DeferredPart(parameter=inner))

    def _read_parameter_body(self, inner: str, inside_double_quotes: bool) -> None:
        """The commands the inside of a `${ }` runs: its substitutions and, outside double quotes, the code the
        qualifiers of a glob in it run, as zsh reads the value after `-` or `+` and a nested `${ }` as a glob there
        and `${~name}` reads the value as one (checked in zsh 5.9, 2026-12-03); the flags in `( )` that start it are
        no glob."""
        if inside_double_quotes:
            self._add_subshell_commands(self._make_inner_lexer(inner).scan_substitutions())
        else:
            flags = PARAMETER_FLAGS_PATTERN.match(inner)
            rest_start = flags.end() if flags else 0

            if PARAMETER_GLOB_SUBST_PATTERN.match(inner):
                self._add_hidden_code(f"${{{inner}}}")
            self._add_subshell_commands(self._make_inner_lexer(inner[:rest_start]).scan_substitutions())
            self._add_subshell_commands(self._make_inner_lexer(inner[rest_start:]).scan_glob_text())

    def _find_parameter_end(self, start: int, inside_double_quotes: bool) -> int:
        """Where the `}` ending a `${` is, from the position after it. Both shells skip escaped characters, double
        quotes, single quotes outside double quotes, and a nested `${ }` there; bash also skips single quotes inside
        double quotes and backtick substitutions, which zsh reads as plain characters, and zsh counts a bare `{`
        outside double quotes, which bash does not (checked in bash 3.2 and zsh 5.9, 2026-12-01)."""
        depth = 0
        index = start

        while index < len(self._text) and not (depth == 0 and self._text[index] == "}"):
            step, depth_change = self._read_parameter_character(index, inside_double_quotes)

            index += step
            depth += depth_change
        return min(index, len(self._text))

    def _read_parameter_character(self, index: int, inside_double_quotes: bool) -> tuple[int, int]:
        """How far the character at a position in a `${ }` reaches, and by how much it changes the braces left open."""
        character = self._text[index]
        bash_rules = self._shell_reading.bash_rules
        is_bare_brace = character == GROUP_OPEN and not inside_double_quotes
        is_skipped_quote = (
            character == '"'
            or (character == "'" and (bash_rules or not inside_double_quotes))
            or (character == "`" and bash_rules)
        )
        differs = character == "`" or (character == "'" and inside_double_quotes) or is_bare_brace

        if differs:
            self._shell_reading.mark_difference()
        if character == BACKSLASH:
            return 2, 0
        elif is_skipped_quote:
            return self._find_closing_quote(index) + 1 - index, 0
        elif self._text.startswith(PARAMETER_OPEN, index):
            return len(PARAMETER_OPEN), 1
        elif is_bare_brace and not bash_rules:
            return 1, 1
        elif character == GROUP_CLOSE:
            return 1, -1
        else:
            return 1, 0

    def _find_closing_quote(self, index: int) -> int:
        """Where the quote closing the one at a position is, or the text's end, past the characters a backslash
        escapes in double quotes and backticks."""
        quote = self._text[index]
        end = index + 1

        while end < len(self._text) and self._text[end] != quote:
            end += 2 if quote != "'" and self._text[end] == BACKSLASH else 1
        return min(end, len(self._text))

    def _read_backtick(self) -> str:
        end = self._find_closing_quote(self._index)
        inner = re.sub(r"\\([`\\$])", r"\1", self._text[self._index + 1:end])
        commands = self._make_inner_lexer(inner).parse()

        self._index = end + 1
        self._add_subshell_commands(commands)
        return self._defer_part(_DeferredPart(commands=tuple(commands), from_backticks=True))

    def _mark_command_substitution(self, body: str, start: int) -> str:
        """`mktemp` without a template of its own makes its file in the temporary folder, so that part of a word is
        known; any other substitution's output is known only when it runs, and the expander tells from the commands
        read from `start` on whether it is a number."""
        if MKTEMP_PATTERN.fullmatch(body):
            return TEMP_FILE_MARK
        else:
            return self._defer_part(_DeferredPart(commands=tuple(self._commands[start:])))

    def _defer_part(self, part: _DeferredPart) -> str:
        self._deferred_parts.append(part)
        return DEFERRED_PART

    def _read_process_substitution(self) -> str:
        self._read_parenthesized_code(self._index + 2)
        return UNKNOWN_MARK

    def _read_parenthesized_code(self, body_start: int) -> None:
        """Read the code of a `$( )`, `<( )`, or `>( )` from its first character to past its `)`. zsh reads it as
        commands, here-documents included, while bash 3.2, the macOS /bin/bash, ends it where its parentheses balance
        as text, so a `)` in a here-document's text, such as `EOF)` or `1)`, may end it there and run the rest as
        commands (bash 3.2.57 and zsh 5.9, 2026-12-23)."""
        bash_end = _find_bash_substitution_end(self._text, body_start)

        if self._shell_reading.bash_rules and bash_end is not None:
            self._add_subshell_commands(self._make_inner_lexer(self._text[body_start:bash_end]).parse())
            self._index = bash_end + 1
        else:
            self._index = body_start
            self._parse_subshell()
            if bash_end is not None and bash_end != self._index - 1:
                self._shell_reading.mark_difference()

    def _read_arithmetic(self, start: int) -> bool:
        """Read the arithmetic `((` at a position with the substitutions it runs, which bash and zsh run anywhere in
        it, inside quotes too (checked in bash 3.2 and zsh 5.9, 2026-12-01), or take the reading back and return
        False where the shell reads a subshell or a command substitution instead. A position found not to be
        arithmetic is remembered, so text read again after a reading around it is taken back is not walked again."""
        mark = self._mark_place()
        is_arithmetic = (
            start not in self._non_arithmetic
            and self._read_math(start + len(ARITHMETIC_OPEN), *MATH_PARENTHESES)
            and self._text.startswith(ARITHMETIC_CLOSE, self._index)
        )

        if is_arithmetic:
            self._math_texts.append(self._text[start + len(ARITHMETIC_OPEN) : self._index])
            self._index += len(ARITHMETIC_CLOSE)
        else:
            self._non_arithmetic.add(start)
            self._return_to(mark)
        return is_arithmetic

    def _read_bracket_math(self) -> bool:
        """Read the old `$[ ]` form of `$(( ))`, which bash and zsh still run (checked in bash 3.2 and zsh 5.9,
        2026-12-01), or take the reading back and return False when it does not close."""
        mark = self._mark_place()
        math_start = self._index + len(BRACKET_MATH_OPEN)
        is_closed = self._read_math(math_start, *MATH_BRACKETS)

        if is_closed:
            self._math_texts.append(self._text[math_start : self._index])
            self._index += len(BRACKET_MATH_CLOSE)
        else:
            self._return_to(mark)
        return is_closed

    def _read_math(self, start: int, opening: str, closing: str) -> bool:
        """Read math from a position up to the `closing` that ends it, past the brackets it opens, with the
        substitutions it runs, False when the text ends first."""
        depth = 0
        inside_backtick = False

        self._index = start
        while self._index < len(self._text) and not (depth == 0 and self._text[self._index] == closing):
            character = self._text[self._index]

            if character in (opening, closing):
                depth += 1 if character == opening else -1
                self._index += 1
            elif character == BACKSLASH:
                self._read_math_escape(closing)
            elif character == "$":
                self._read_dollar(inside_double_quotes=True)
            elif character in MATH_QUOTE_CHARACTERS:
                inside_backtick = self._read_math_quote(character, inside_backtick)
            else:
                self._index += 1
        return self._index < len(self._text)

    def _read_math_escape(self, closing: str) -> None:
        """Bash escapes any character after a backslash in math, and zsh only some, so `\\(` opens a parenthesis in
        zsh."""
        escaped = self._text[self._index + 1 : self._index + 2]
        bracket_escapes = ZSH_BRACKET_ESCAPES if closing == BRACKET_MATH_CLOSE else frozenset()
        escapes_in_zsh = escaped in ZSH_MATH_ESCAPES | bracket_escapes | {closing}

        if not escapes_in_zsh:
            self._shell_reading.mark_difference()
        self._index += 2 if escapes_in_zsh or self._shell_reading.bash_rules else 1

    def _read_math_quote(self, character: str, inside_backtick: bool) -> bool:
        """Bash skips quoted text and backtick substitutions as it looks for the end of math, and zsh reads them as
        plain characters; both run the substitutions inside them. Returns whether zsh's reading is inside a backtick
        substitution after the character, whose commands it reads at the opening backtick."""
        bash_rules = self._shell_reading.bash_rules
        is_backtick = character == "`"

        self._shell_reading.mark_difference()
        if bash_rules and is_backtick:
            self._read_backtick()
        elif bash_rules and character == "'":
            self._add_subshell_commands(self._make_inner_lexer(self._read_single_quoted()).scan_substitutions())
        elif bash_rules:
            self._index += 1
            self._read_double_quoted('"')
        elif is_backtick and not inside_backtick:
            self._add_backtick_commands()
        else:
            self._index += 1
        return inside_backtick != (is_backtick and not bash_rules)

    def _add_backtick_commands(self) -> None:
        """Read the commands of the backtick substitution at the position, moving only past its opening backtick, as
        zsh reads the rest of it as plain math."""
        opening = self._index

        self._read_backtick()
        self._index = opening + 1

    def _is_at_array_value(self, current: SimpleCommand) -> bool:
        """`name=(` with nothing between: the words up to `)` are the values of an array rather than a command."""
        last = current.words[-1] if current.words else None
        is_name = last is not None and not last.quoted and ARRAY_NAME_PATTERN.fullmatch(last.text) is not None

        return is_name and self._text[self._index - 1] == "="

    def _read_array_value(self, current: SimpleCommand) -> None:
        """Read the values of `name=(...)`, keeping the commands a substitution in one runs among the line's commands,
        and the values for the math that reads the array's elements again; the hook does not follow which element
        holds which value, so the name's own value is known only when the line runs (review of the plan,
        2026-12-01)."""
        values = self._read_list_words()
        name = current.words[-1]

        current.words[-1] = dataclasses.replace(name, text=f"{name.text}{UNKNOWN_MARK}{OPEN_COUNT_MARK}")
        current.array_values.append((name.text.rstrip("+="), values, name.text.endswith("+=")))

    def _read_list_words(self) -> list[Word]:
        """The words of a `( )` list up to its `)`, each a glob, past comments, as an array's values or the list of
        zsh's short loop."""
        words: list[Word] = []

        self._index += 1
        while self._index < len(self._text) and self._text[self._index] != ")":
            if self._text[self._index] == "#":
                self._skip_comment()
            elif self._is_at_glob_group():
                words.append(self._read_glob_groups(Word("", False, "")))
            elif self._is_word_break():
                self._index += 1
            else:
                words.append(self._read_glob_groups(self._read_word()))
        self._index += 1
        return words

    def _read_loop_list(self, current: SimpleCommand) -> SimpleCommand:
        """zsh's `for name (words) cmd`, `foreach name (words) ... end`, and `select name (words) cmd` take the words
        in the `( )` as the loop's list, as `in words;` does, and start the body right after the `)` (checked in zsh
        5.9, 2026-12-03)."""
        current.words.extend(self._read_list_words())
        self._finish(current)
        return SimpleCommand()

    def _is_before_header_end(self, current: SimpleCommand) -> bool:
        """A `case word`, `for name`, or `select name` may put line breaks and comments before the `in` that ends its
        header, and zsh's `case word` before its `{`, so such a line break does not end the command (POSIX shell
        grammar; bash 3.2, zsh 5.9, sh, and dash, checked 2026-12-17, after uv's installer put `in` on the line after
        `case :$PATH:` and it was read as a command of its own)."""
        start_count = _count_command_start_words(current.words)
        texts = [None if word.quoted else word.text for word in current.words[start_count:]]

        return (
            len(texts) == HEADER_NAME_LENGTH
            and not self._pending_heredocs
            and self._read_next_word() in self._list_header_enders(texts[0])
        )

    def _list_header_enders(self, keyword: str | None) -> frozenset[str]:
        if keyword == CASE_WORD:
            return frozenset(BASH_CASE_CLOSERS if self._shell_reading.bash_rules else ZSH_CASE_CLOSERS)
        elif keyword in LOOP_KEYWORDS:
            return frozenset({IN_WORD})
        else:
            return frozenset()

    def _read_next_word(self) -> str:
        """The next word after blanks, line breaks, and comments, read without moving."""
        start = self._find_next_word_start(self._index)
        end = start

        while end < len(self._text) and self._text[end] not in WORD_BREAK_CHARACTERS:
            end += 1
        return self._text[start:end]

    def _find_next_word_start(self, index: int) -> int:
        """Where the next word starts after the index, past blanks, line breaks, joined lines, and comments."""
        while index < len(self._text):
            if self._text[index] in BLANK_CHARACTERS or self._text[index] == "\n":
                index += 1
            elif self._text.startswith("\\\n", index):
                index += 2
            elif self._text[index] == "#":
                end = self._text.find("\n", index)
                index = end if end >= 0 else len(self._text)
            else:
                break
        return index

    def _skip_comment(self) -> None:
        end = self._text.find("\n", self._index)

        self._index = end if end >= 0 else len(self._text)

    def _is_at_terminator(self, terminator: str) -> bool:
        return bool(terminator) and self._text.startswith(terminator, self._index)

    def _is_process_substitution(self) -> bool:
        return self._text[self._index] in "<>" and self._text[self._index + 1:self._index + 2] == "("

    def _is_word_break(self) -> bool:
        character = self._text[self._index]

        if character in WORD_BREAK_CHARACTERS:
            return True
        elif character in "<>":
            return not self._is_process_substitution()
        else:
            return False


class _Nesting:
    """The parts of one kind the expander is reading inside of, such as parts the shell may repeat, each numbered
    apart from every other part."""

    def __init__(self) -> None:
        self._entered: list[int] = []

    @contextlib.contextmanager
    def enter(self, applies: bool = True) -> Iterator[None]:
        """Count one more such part while the block runs, or none when the part is not of the kind."""
        depth = len(self._entered)

        if applies:
            self._entered.append(next(_NESTING_NUMBERS))
        try:
            yield
        finally:
            del self._entered[depth:]

    def is_inside(self) -> bool:
        return bool(self._entered)

    def list_entered(self) -> frozenset[int]:
        return frozenset(self._entered)


class CommandExpander:
    """Turn a command line into CommandCall entries, one per simple command it may run."""

    def __init__(
        self,
        definitions: ShellDefinitions,
        read_git_alias: GitAliasReader,
        read_gh_alias: GhAliasReader,
        read_text_file: TextFileReader,
        list_git_settings: Callable[[str], Sequence[str] | None] | None = None,
        is_app_launcher: Callable[[str], bool] | None = None,
    ) -> None:
        self._definitions = definitions
        self._read_git_alias = read_git_alias
        self._read_gh_alias = read_gh_alias
        self._read_text_file = read_text_file
        self._is_app_launcher = is_app_launcher or _is_no_app_launcher
        self._list_git_settings = list_git_settings or _list_git_settings_files
        self._git_settings_files: dict[str, Sequence[str] | None] = {}
        self._syntax_checks = 0
        self._grammar_changed = False
        self._unread_function_names: set[str] = set()
        self._initial_functions: dict[str, tuple[_FunctionDefinition, ...]] = {}
        self._marks_functions = False
        self._assigns_by_parameter = False
        self._exports_names = False
        self._changed_git_aliases: set[str] = set()
        self._hides_all_git_aliases = False
        self._unknown_write_endings: list[str] = []
        self._overridden_pipes: set[int] = set()
        self._repeats = _Nesting()
        self._pipes = _Nesting()
        self._background_jobs = _Nesting()
        self._background_writes: set[str] = set()
        self._pipe_writes: dict[int, set[str]] = {}
        self._concurrent_reads: dict[str, list[_ConcurrentRead]] = {}
        self._shell_change_frames: list[set[str]] = []
        self._outside_calls: list[CommandCall] = []
        self._follows_previous_folder = False
        self._command_reads: dict[int, list[_ConcurrentRead]] = {}
        self._late_read_markers: dict[int, CommandCall] = {}
        self._running_commands: list[tuple[SimpleCommand, list[_Argument], _ExpansionState]] = []
        self._gh_aliases: dict[str, _Argument] = {}
        self._uncalled_functions: dict[int, tuple[_FunctionDefinition, _ExpansionState]] = {}
        self._pending_traps: list[_PendingTrap] = []
        self._seen_traps: dict[tuple[str, int], _ExpansionState] = {}
        self._read_definitions: dict[int, _FunctionDefinition] = {}
        self._loop_exits: list[list[_ShellSnapshot]] = []
        self._return_states: list[list[_ShellSnapshot]] = []
        self._expanded_count = 0
        self._handlers = {
            SHIFT_NAME: self._expand_positional_change,
            ZPARSEOPTS_NAME: self._expand_option_parser,
            TRAP_NAME: self._expand_trap,
            SET_NAME: self._expand_set,
            FOR_WORD: self._expand_variable_reader,
            SELECT_WORD: self._expand_variable_reader,
            READ_NAME: self._expand_variable_reader,
            "mapfile": self._expand_variable_reader,
            "readarray": self._expand_variable_reader,
            GETOPTS_NAME: self._expand_variable_reader,
            PRINTF_NAME: self._expand_variable_reader,
            PRINT_NAME: self._expand_variable_reader,
            ENV_NAME: self._expand_env,
            "xargs": self._expand_xargs,
            **dict.fromkeys(FIND_PROGRAMS, self._expand_find),
            "watch": self._expand_watch,
            EVAL_NAME: self._expand_eval,
            ALIAS_BUILTIN: self._expand_alias_definition,
            HASH_NAME: self._expand_hash,
        }
        self._handlers.update({name: self._expand_zsh_binder for name in _ZSH_BINDER_NAMES})
        self._handlers.update({name: self._expand_loop_exit for name in LOOP_EXIT_NAMES})
        self._handlers[RETURN_NAME] = self._expand_return
        self._handlers.update({name: self._expand_wrapper for name in WRAPPER_OPTIONS_WITH_ARGUMENT})
        self._handlers.update({name: self._expand_declaration for name in DECLARATION_NAMES})
        self._handlers.update({name: self._expand_timeout for name in TIMEOUT_NAMES})
        self._handlers.update({name: self._expand_shell for name in SHELL_NAMES})
        self._handlers.update({name: self._expand_source for name in SOURCE_NAMES})
        self._handlers.update({name: self._expand_cd for name in CD_NAMES})
        self._handlers.update({name: self._expand_git for name in GIT_EXECUTABLES})
        self._handlers.update({name: self._expand_gh for name in GH_EXECUTABLES})

    def expand(
        self,
        text: str,
        cwd: str | None,
        environment: Mapping[str, str] | None = None,
        cwd_guess: str | None = None,
    ) -> list[CommandCall]:
        """The calls a line may run, reading variables the line does not set from `environment`, the process's own
        when none is given, so a caller can leave out values it must not show; `cwd_guess` is the folder a line whose
        folder is unknown most likely starts in, such as a terminal tab's last known one. A line that names the folder
        before (`~-`, `$OLDPWD`) is read a second time with that folder known after each `cd` the line makes from a
        known folder, and the calls of both readings count, since the shell has it while the first reading leaves it
        unknown (plan-command-reading-tighten, 2026-12-27, after `cd /other && touch ~-/AGENTS.md` wrote to the
        original checkout unasked)."""
        self._follows_previous_folder = False
        calls = self._expand_line(text, cwd, environment, cwd_guess)

        if _PREVIOUS_FOLDER_PATTERN.search(_fold_line_continuations(text)):
            self._follows_previous_folder = True
            following = self._expand_line(text, cwd, environment, cwd_guess)
            calls.extend(call for call in following if call not in calls)
        return calls

    def _expand_line(
        self,
        text: str,
        cwd: str | None,
        environment: Mapping[str, str] | None,
        cwd_guess: str | None,
    ) -> list[CommandCall]:
        state = _ExpansionState(
            cwd=cwd,
            cwd_guesses=(cwd_guess,) if cwd is None and cwd_guess else (),
            variables={},
            aliases={name: (value,) for name, value in self._definitions.aliases.items()},
            active_names=frozenset(),
            depth=0,
            origin="",
            unknown_arguments=False,
            environment=os.environ if environment is None else environment,
            functions={name: (_FunctionDefinition(name, body),) for name, body in self._definitions.functions.items()},
        )

        self._uncalled_functions = {}
        self._changed_git_aliases = set()
        self._hides_all_git_aliases = False
        self._unknown_write_endings = []
        self._git_settings_files = {}
        self._syntax_checks = 0
        self._grammar_changed = False
        self._unread_function_names = set()
        self._initial_functions = dict(state.functions)
        self._marks_functions = False
        self._assigns_by_parameter = False
        self._exports_names = False
        self._overridden_pipes = set()
        self._background_writes = set()
        self._pipe_writes = {}
        self._concurrent_reads = {}
        self._shell_change_frames = []
        self._outside_calls = []
        self._command_reads = {}
        self._late_read_markers = {}
        self._running_commands = []
        self._pending_traps = []
        self._seen_traps = {}
        self._read_definitions = {}
        self._loop_exits = []
        self._return_states = []
        calls = self._expand_text(text, state)

        while self._pending_traps or self._uncalled_functions:
            calls.extend(self._expand_pending_traps())
            calls.extend(self._expand_uncalled_functions())
        calls.extend(self._late_read_markers.values())
        return [placed for call in calls for placed in _place_in_each_folder(call)]

    def _expand_pending_traps(self) -> list[CommandCall]:
        """A trap also runs when a signal comes after any later command of the shell it was set in, or when that shell
        exits, so it is read again from the join of every state the shell passes through after setting it."""
        calls: list[CommandCall] = []

        while self._pending_traps:
            trap = self._pending_traps.pop(0)

            trap.state.restore(trap.reached.join(trap.state.take_snapshot()))
            calls.extend(_mark_reread(self._expand_trap_action(trap.text, trap.state)))
        return calls

    def _keep_trap_states(self, state: _ExpansionState) -> None:
        """A signal may come after any command, so each trap set in the shell a command runs in keeps the state it
        leaves; the states of one shell share their variables."""
        for trap in self._pending_traps:
            if trap.state.variables is state.variables:
                trap.reached = trap.reached.join(state.take_snapshot())

    def _expand_uncalled_functions(self) -> list[CommandCall]:
        """A function the line defines but never calls by name may still run, from a trap or under a name known only
        when the line runs, so its body counts once with its arguments unknown."""
        calls: list[CommandCall] = []

        while self._uncalled_functions:
            _, (definition, state) = self._uncalled_functions.popitem()

            calls.extend(self._run_definition(definition, state, _forget_positional))
        return calls

    def _expand_text(self, text: str, state: _ExpansionState) -> list[CommandCall]:
        """Expand each command in the order, and as often, as the shell may run it; leaving a subshell restores the
        state its commands started with. A line bash reads otherwise than zsh runs the commands of either reading, as
        the arms of a `case`. A text either shell rejects runs none of the line it stops at, while bash runs the
        lines before it, and the rest of an `eval` or `source` caller, or a trap, may run after it, so the text
        leaves the state any of its pipes may leave, in either reading (plan-parser-gaps, 2026-12-02; review of the
        code, 2026-12-03). A text that may give a variable a value through a `${ }`, here-documents and math included,
        keeps every app launcher of the line read as its script (review of the code, 2026-12-17)."""
        commands, bash_commands = _read_both_ways(text, state.last_part_in_subshell)

        self._assigns_by_parameter = self._assigns_by_parameter or _may_assign_by_parameter(text)
        if self._is_rejected(text):
            return self._expand_each_stoppable([commands, *([bash_commands] if bash_commands else [])], state)
        else:
            return self._expand_readings(commands, bash_commands, state)

    def _is_rejected(self, text: str) -> bool:
        """Whether a shell rejects the text, or may: the shells check it with their default grammar, which an alias or
        a grammar option the line set before changes, and past `MAX_SYNTAX_CHECKS` texts in a line, each of which
        starts two shells, the hook stops asking; either way the text counts as rejected, which reads it in order and
        only widens what it may leave (review of the code, 2026-12-03)."""
        self._syntax_checks += 1

        return self._syntax_checks > MAX_SYNTAX_CHECKS or self._grammar_changed or _is_rejected_by_shells(text)

    def _expand_each_stoppable(
        self,
        readings: list[list[SimpleCommand]],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """Each reading of a rejected text, as commands that may stop before any pipe, each from the state the text
        starts in, keeping the input a compound command's redirection gives; the text leaves the state any reading
        leaves."""
        start = state.take_snapshot()
        calls = self._expand_stoppable(_read_structure(readings[0]), state)
        ends = state.take_snapshot()

        for reading in readings[1:]:
            state.restore(start)
            calls.extend(self._expand_stoppable(_read_structure(reading), state))
            ends = ends.join(state.take_snapshot())
        state.restore(ends)
        return calls

    def _expand_function_body(self, body: str, state: _ExpansionState) -> list[CommandCall]:
        """A body the shell read with the text that defines it, so its syntax was checked there."""
        commands, bash_commands = _read_both_ways(body, state.last_part_in_subshell)

        return self._expand_readings(commands, bash_commands, state)

    def _expand_readings(
        self,
        commands: list[SimpleCommand],
        bash_commands: list[SimpleCommand],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        nodes: list[_Node] = (
            [_Case([], [_read_structure(commands), _read_structure(bash_commands)], (), NO_COMPOUND_ENDS)]
            if bash_commands
            else _read_structure(commands)
        )

        return self._expand_structure(nodes, state)

    def _expand_structure(self, nodes: list[_Node], state: _ExpansionState) -> list[CommandCall]:
        tracker = _SubshellTracker()
        calls = self._expand_nodes(nodes, state, tracker)

        tracker.move((), state)
        return calls

    def _expand_stoppable(self, nodes: list[_Node], state: _ExpansionState) -> list[CommandCall]:
        """Commands read in order that may stop before any pipe, leaving the state the text started with or the one
        any of its pipes left."""
        tracker = _SubshellTracker()
        stops = state.take_snapshot()
        calls: list[CommandCall] = []

        for pipe in _group_pipes(nodes):
            calls.extend(self._expand_nodes(list(pipe), state, tracker))
            stops = stops.join(state.take_snapshot())
        tracker.move((), state)
        state.restore(stops.join(state.take_snapshot()))
        return calls

    def _expand_nodes(self, nodes: list[_Node], state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """The parts of a pipe run at the same time, each beside the others, and a pipe `&` ends or `coproc` starts, or
        one in a `( )` `&` ends, is a background job, which may read and write its files after any later command of
        the line."""
        calls: list[CommandCall] = []

        for pipe in _group_pipes(nodes):
            in_job = any(_is_sent_to_background(part) or _runs_in_background_subshell(part) for part in pipe)

            with self._background_jobs.enter(in_job), self._pipes.enter(len(pipe) > 1):
                for node in pipe:
                    calls.extend(self._expand_job_part(node, state, tracker))
        return calls

    def _expand_job_part(self, node: _Node, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """A command `&` ends or `coproc` starts runs in a subshell of its own, so the state it leaves is put back
        after it."""
        if _is_sent_to_background(node):
            return self._expand_in_subshell(functools.partial(self._expand_node, node, state), state, tracker)
        else:
            return self._expand_node(node, state, tracker)

    def _expand_node(self, node: _Node, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        if isinstance(node, SimpleCommand):
            tracker.move(node.subshells, state, functools.partial(self._read_subshell_input, node, state))
            calls = self._expand_command(node, state)

            self._keep_trap_states(state)
            return calls
        elif isinstance(node, _AndOr):
            return self._expand_and_or(node, state, tracker)
        else:
            return self._expand_compound(node, state, tracker)

    def _expand_compound(
        self,
        node: _Loop | _Branches | _Case | _Group,
        state: _ExpansionState,
        tracker: _SubshellTracker,
    ) -> list[CommandCall]:
        """A compound command reads as its input the input redirection after its last reserved word, else the pipe
        before its first."""
        texts = self._read_list_input(node.ends.opener.piped_from, node.ends.closer, state)

        if texts is not None:
            return self._expand_compound_with_input(node, texts, state, tracker)
        else:
            return self._expand_compound_body(node, state, tracker)

    def _expand_compound_with_input(
        self,
        node: _Loop | _Branches | _Case | _Group,
        texts: list[_Argument],
        state: _ExpansionState,
        tracker: _SubshellTracker,
    ) -> list[CommandCall]:
        """The compound command's first command then reads its input no more than the others do, and an `exec <` in
        it lasts until it ends."""
        outer = state.take_input(texts)

        self._overridden_pipes.add(id(node.ends.opener))
        try:
            calls = self._expand_compound_body(node, state, tracker)

            tracker.leave_inner(node.level, state)
            return calls
        finally:
            self._overridden_pipes.discard(id(node.ends.opener))
            state.give_back_input(outer)

    def _expand_compound_body(
        self,
        node: _Loop | _Branches | _Case | _Group,
        state: _ExpansionState,
        tracker: _SubshellTracker,
    ) -> list[CommandCall]:
        if isinstance(node, _Loop):
            return self._expand_loop(node, state, tracker)
        elif isinstance(node, _Branches):
            return self._expand_branches(node, state, tracker)
        elif isinstance(node, _Case):
            return self._expand_case(node, state, tracker)
        else:
            return self._expand_group(node, state, tracker)

    def _read_subshell_input(
        self, command: SimpleCommand, state: _ExpansionState, number: int
    ) -> list[_Argument] | None:
        piped_from, redirected_by = command.subshell_inputs.get(number, (None, None))

        return self._read_list_input(piped_from, redirected_by, state)

    def _read_list_input(
        self,
        piped_from: SimpleCommand | None,
        redirected_by: SimpleCommand | None,
        state: _ExpansionState,
    ) -> list[_Argument] | None:
        """The input commands run together read: the input redirection after them, else the pipe before them, else
        None for the shell's own."""
        redirected = self._read_redirected_input(redirected_by, state) if redirected_by is not None else None

        if redirected is not None:
            return redirected
        elif piped_from is not None:
            return self._read_command_output(piped_from, state)
        else:
            return None

    def _expand_and_or(self, and_or: _AndOr, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """Whether a command succeeds is known only when it runs, so each part after `&&` runs from the states in which
        the list before it may have succeeded, each part after `||` from those in which it may have failed, and the
        list leaves any of them."""
        state.cd_outcomes = None
        calls = self._expand_nodes(and_or.first, state, tracker)

        tracker.move(and_or.level, state)
        start_succeeded, start_failed = _read_outcomes(and_or.first, state)
        succeeded, failed = [start_succeeded], [start_failed]

        for operator, nodes in and_or.rest:
            state.restore(functools.reduce(_ShellSnapshot.join, succeeded if operator == AND_OPERATOR else failed))
            state.cd_outcomes = None
            calls.extend(self._expand_nodes(nodes, state, tracker))
            tracker.move(and_or.level, state)
            after_succeeded, after_failed = _read_outcomes(nodes, state)
            succeeded, failed = (
                ([after_succeeded], [*failed, after_failed])
                if operator == AND_OPERATOR
                else ([*succeeded, after_succeeded], [after_failed])
            )
        state.restore(functools.reduce(_ShellSnapshot.join, [*succeeded, *failed]))
        return calls

    def _expand_loop(self, loop: _Loop, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """A loop may run its body any number of times, so it is read again from the states earlier rounds leave
        until they stop changing, and it leaves any state its condition or body may leave, including the one a
        `break` or `continue` in it is read in."""
        exits: list[_ShellSnapshot] = []

        def read_round() -> tuple[list[CommandCall], list[_ShellSnapshot]]:
            calls = self._expand_nodes(loop.head, state, tracker)

            tracker.move(loop.level, state)
            after_head = state.take_snapshot()

            calls.extend(self._expand_nodes(loop.body, state, tracker))
            tracker.move(loop.level, state)
            return calls, [after_head, state.take_snapshot(), *exits]

        self._loop_exits.append(exits)
        try:
            return self._repeat_until_stable(state, read_round)
        finally:
            self._loop_exits.pop()

    def _expand_group(self, group: _Group, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """A group in a subshell gets back the state it started with, its commands tracking their own subshells
        apart from the ones around it."""
        if group.in_subshell:
            return self._expand_in_subshell(functools.partial(self._expand_nodes, group.body, state), state, tracker)
        else:
            return self._expand_nodes(group.body, state, tracker)

    def _expand_in_subshell(
        self,
        expand: Callable[[_SubshellTracker], list[CommandCall]],
        state: _ExpansionState,
        tracker: _SubshellTracker,
    ) -> list[CommandCall]:
        """Read commands that run in a subshell: they track their own subshells apart from the ones around them, and
        the state they leave is put back but for the files they wrote."""
        entry = state.take_snapshot()
        inner = tracker.copy()
        calls = expand(inner)
        inside = state.variables.get(LAST_ARGUMENT_NAME)

        inner.leave_inner(tracker.current, state)
        state.leave_subshell(entry)
        state.mark_last_word_unsure(inside)
        return calls

    def _expand_branches(
        self,
        branches: _Branches,
        state: _ExpansionState,
        tracker: _SubshellTracker,
    ) -> list[CommandCall]:
        """Each arm runs from the state its condition leaves, and the `if` leaves the state of any arm, or of the last
        condition when no arm runs."""
        calls: list[CommandCall] = []
        reached: list[_ShellSnapshot] = []

        for condition, body in branches.arms:
            calls.extend(self._expand_nodes(condition, state, tracker))
            tracker.move(branches.level, state)
            after_condition = state.take_snapshot()

            calls.extend(self._expand_nodes(body, state, tracker))
            tracker.move(branches.level, state)
            reached.append(state.take_snapshot())
            state.restore(after_condition)
        if branches.otherwise is not None:
            calls.extend(self._expand_nodes(branches.otherwise, state, tracker))
            tracker.move(branches.level, state)
        reached.append(state.take_snapshot())
        state.restore(functools.reduce(_ShellSnapshot.join, reached))
        return calls

    def _expand_case(self, case: _Case, state: _ExpansionState, tracker: _SubshellTracker) -> list[CommandCall]:
        """Each arm may run from the state the head leaves, or after another arm falls through to it, so the arms are
        read from the joined states they leave until those stop changing."""
        head_calls = self._expand_nodes(case.head, state, tracker)

        def read_round() -> tuple[list[CommandCall], list[_ShellSnapshot]]:
            start = state.take_snapshot()
            calls: list[CommandCall] = []
            reached: list[_ShellSnapshot] = []

            for arm in case.arms:
                state.restore(start)
                calls.extend(self._expand_nodes(arm, state, tracker))
                tracker.move(case.level, state)
                reached.append(state.take_snapshot())
            return calls, reached

        return head_calls + self._repeat_until_stable(state, read_round)

    def _repeat_until_stable(
        self,
        state: _ExpansionState,
        read_round: Callable[[], tuple[list[CommandCall], list[_ShellSnapshot]]],
    ) -> list[CommandCall]:
        """Read a part again from the join of its starting state and every state it reached, until that join stops
        changing; the part then leaves the last join, which holds every state it may leave. `$_` changes with nearly
        every command, so each reading starts with it known only when the line runs, a change to it alone reads the
        part no further, and the part leaves it as any value it reached, such as a loop condition's last word. Folder
        guesses that still change after the second reading are dropped, so a loop such as `cd "$d"; ...; cd ..`,
        whose guesses climb a folder with each reading, stops with none to guess."""
        calls: list[CommandCall] = []
        joined = state.take_snapshot()

        with self._repeats.enter():
            for round_number in range(MAX_REPEATED_ROUNDS):
                state.restore(joined)
                state.mark_last_word_unsure()
                round_calls, reached = read_round()
                following = functools.reduce(_ShellSnapshot.join, reached, joined)

                calls.extend(round_calls if round_number == 0 else _mark_reread(round_calls))
                if following.drop_last_word() == joined.drop_last_word():
                    state.restore(following)
                    return calls
                elif round_number > 0 and following.cwd_guesses != joined.cwd_guesses:
                    joined = dataclasses.replace(following, cwd_guesses=())
                else:
                    joined = following
            raise ExpansionLimitError(
                f"state still changing after {MAX_REPEATED_ROUNDS} readings of a loop or recursion"
            )

    def _expand_command(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """A call with no words names the variables the command changes in its shell where no word of it shows them,
        as math and `${name:=value}` do (plan-command-reading-tighten, 2026-12-27)."""
        self._shell_change_frames.append(set())
        try:
            calls = self._read_command(command, state)
        finally:
            changes = self._shell_change_frames.pop()
        return [*self._make_shell_change_calls(changes, state), *calls]

    def _read_command(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        if command.function_definition is not None:
            return self._define_function(command.function_definition, state)
        elif command.forgets_positional:
            return self._define_standing_function(command, state)
        elif command.hides_code:
            return self._expand_hidden_code(command, state)
        elif command.repeats_next:
            return self._expand_repeat_count(command, state)
        else:
            return self._expand_simple_command(command, state)

    def _define_standing_function(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """`name()` before a body that is not a `{ }` group defines the function and runs nothing, but the hook
        reads such a body where it stands, as if it ran there, so the definition is code it cannot read, and `$1`
        there and after it is known only when the line runs; none of the 23,627 commands of the week before 2026-12-02
        wrote one (review of the code, 2026-12-02)."""
        arguments = [self._resolve_word(word, state) for word in command.words]
        names = [argument for argument in arguments if not self._is_reserved(argument, FUNCTION_KEYWORDS)]

        self._add_unread_function_names(names)
        state.positional.forget()
        state.mark_last_word_unsure()
        return self._make_unread_call(arguments, state)

    def _expand_unread_function_keyword(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`function` with a name the lexer does not read as a definition, as zsh's `function 'cat' { … }` or
        `function /bin/cat { … }` in both shells, still defines a function of each word before its `{`, zsh's
        `function a 'cat' { … }` defining both, so those names are code the hook cannot read; the body is read where
        it stands, as for `name() ( body )` (reviews of the code, 2026-12-23, after such a `cat` passed a
        pull-request comment)."""
        body_start = next(
            (index for index, argument in enumerate(arguments) if self._is_reserved(argument, GROUP_OPEN_WORDS)),
            len(arguments),
        )

        self._add_unread_function_names(arguments[1:body_start])
        state.positional.forget()
        state.mark_last_word_unsure()
        return [
            *self._make_unread_call(arguments[:body_start], state),
            *self._expand_arguments(arguments[body_start:], assignments, stdin_texts, state),
        ]

    def _add_unread_function_names(self, names: list[_Argument]) -> None:
        """Keep the names of functions the hook cannot read, so a program of that name counts as redefined
        (`_is_redefined_program`), a path's file name too, as callers that ask about `tee` or `cat` pass the name
        without its folder; a name known only when the line runs may be any."""
        texts = [DYNAMIC_PLACEHOLDER if name.dynamic else name.text for name in names]

        self._unread_function_names.update(texts, map(os.path.basename, texts))

    def _expand_hidden_code(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """Code the hook cannot read ahead: what a glob's `e` or `+` qualifier, or one a substitution gives, runs for
        each name it finds, and the values zsh's `$~name` or `${~name}` reads as a glob; the replay of the 23,627
        commands of the week before 2026-12-02 refused no line for it (2026-12-03)."""
        arguments = [self._resolve_word(word, state) for word in command.words]
        calls = self._make_unread_call(arguments, state)

        return [dataclasses.replace(call, runs_qualifier_code=command.hides_qualifier_code) for call in calls]

    def _expand_repeat_count(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """zsh's `repeat` and its count run no command themselves, but zsh reads the count as math, as it does the
        number `shift` takes, so the substitutions in a subscript there run and a value only the run knows is code the
        hook cannot read; the commands a substitution in the count runs are the line's own (checked in zsh 5.9,
        2026-12-03; plan-parser-math-values, 2026-12-05)."""
        arguments = [argument for word in command.words for argument in self._resolve_fields(word, state)]
        words = [argument.text for argument in arguments]
        math_values = [arguments[index] for index in _find_math_word_indexes(words)]

        self._running_commands.append((command, arguments, state))
        try:
            math_calls = self._expand_math(_list_math_words(words), state, set())

            return [*math_calls, *self._mark_unknown_values(math_values, state)]
        finally:
            self._running_commands.pop()

    def _make_unread_call(self, arguments: list[_Argument], state: _ExpansionState) -> list[CommandCall]:
        return [_mark_unread(self._make_call(arguments, [], state), True)]

    def _define_function(self, definition: _FunctionDefinition, state: _ExpansionState) -> list[CommandCall]:
        """A definition runs nothing itself; its body runs at each call, or once at the end of the line when nothing
        calls it. bash keeps `$_` past it while zsh empties it (checked in bash 3.2 and zsh 5.9, 2026-12-01)."""
        state.functions[definition.name] = (definition,)
        state.mark_last_word_unsure()
        self._uncalled_functions[id(definition)] = (
            definition,
            dataclasses.replace(_forget_positional(state), command_input=None),
        )
        return []

    def _expand_simple_command(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """A file read while the command's words and input are read counts as read by the command."""
        arguments = [argument for word in command.words for argument in self._resolve_fields(word, state)]

        self._running_commands.append((command, arguments, state))
        try:
            return self._run_simple_command(command, arguments, state)
        finally:
            self._running_commands.pop()

    def _note_shell_changes(self, names: Iterable[str]) -> None:
        """Keep the names the command being read changes in its shell through math, a `${name:=value}`, or a zsh
        builtin, which no assignment word or builtin call shows (plan-command-reading-tighten, 2026-12-27)."""
        if self._shell_change_frames:
            self._shell_change_frames[-1].update(names)

    def _make_shell_change_calls(self, changes: set[str], state: _ExpansionState) -> list[CommandCall]:
        marker = dataclasses.replace(self._make_call([], [], state), shell_changes=frozenset(changes))

        return [marker] if changes else []

    def _run_simple_command(
        self,
        command: SimpleCommand,
        arguments: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """Resolve the redirection targets before the command runs, as the shell does, so a `cd` or an assignment in
        the command does not reach them. A command of input redirections alone still reads them, as its written
        targets are still written: zsh shows the file through `$READNULLCMD` (`more`), and bash reads `$(< file)` as
        `$(cat file)` (bash(1); zsh 5.9 and bash 3.2 checked 2026-12-17)."""
        reread_calls = self._expand_value_reads(command, state)
        stdin = self._read_stdin(command, state)
        targets = self._resolve_write_targets(command.redirections, state)
        sources = self._resolve_input_files(command.redirections, state)
        cwd = state.cwd
        received = state.read_input()

        with state.keep_command_input(None if stdin.own is None else tuple(stdin.own)):
            expanded = self._expand_arguments(arguments, [], stdin.texts, state)
        readers = expanded or ([self._make_call([], [], state)] if sources else [])
        calls = [_add_input_files(call, sources, cwd) for call in readers]

        if stdin.own is None and state.read_input() == received and not _keeps_input(command, arguments):
            state.mark_input_read()
        array_calls = self._keep_array_values(command, state)
        if command.piped_from is not None or command.in_background or (command.has_content() and not arguments):
            state.mark_last_word_unsure()
        placed = (
            [_add_write_targets(call, targets, cwd) for call in calls or [self._make_call([], [], state)]]
            if targets
            else calls
        )

        self._record_line_writes(command, placed, state)
        return [*reread_calls, *array_calls, *placed]

    def _record_line_writes(self, command: SimpleCommand, calls: list[CommandCall], state: _ExpansionState) -> None:
        """Keep what the command writes, so a file the line runs later is read as the line leaves it: the output a
        redirection of standard output receives, the input `tee` copies, and nothing known for the files other
        commands change, or for any file at all once the line writes one only the run names; `tee` with no input
        writes an empty file. A file a command copies a file's text into is kept with each read of that file that a
        later write may overtake."""
        writes = [redirection for redirection in command.redirections if redirection.operator in FILE_WRITE_OPERATORS]
        outputs = self._read_command_output(command, state) if writes else [_make_unknown_text()]
        is_known = not any(output.dynamic for output in outputs)
        in_background = self._background_jobs.is_inside() or command.in_background
        reads = self._command_reads.pop(id(command), [])
        copies: list[str | None] = []

        for redirection in writes:
            target = self._resolve_word(redirection.target, state)
            receives_output = redirection.descriptor in _list_output_descriptors(redirection.operator)
            texts = [output.text for output in outputs] if is_known and receives_output else None
            write = _FileWrite(texts, redirection.operator, in_background)

            if _is_file_write(redirection.operator, target.text):
                key = self._note_line_write(target, state.cwd, write, state)

                copies.extend([key] if receives_output else [])
        for call in calls:
            program = call.read_program_name()
            is_tee = program == TEE_PROGRAM and not self._is_redefined_program(program, state)
            copied = None if call.hides_stdin or not is_tee else (list(call.stdin_texts) or [""])
            operator = FILE_APPEND_OPERATOR if is_tee and _appends_tee(call) else FILE_OVERWRITE_OPERATOR
            copy = _FileWrite(copied, operator, in_background)

            for target in _list_line_changed_targets(call):
                copies.append(self._note_line_write(target, call.cwd, copy, state))
        for read in reads:
            read.targets.extend(key for key in copies if key is not None)

    def _note_line_write(
        self,
        target: _Argument,
        cwd: str | None,
        write: _FileWrite,
        state: _ExpansionState,
    ) -> str | None:
        """A write may not happen, as when the file is read-only, `set -C` keeps it, or the command runs no time at
        all, so the file may still hold what it held before (checked in bash 3.2, zsh 5.9, and dash, 2026-12-02); two
        writes that may run at the same time, one of them in a background job or both in one pipe, may mix their
        texts, leaving text the hook cannot know (review of the code, 2026-12-02). Returns the file's key, None for a
        file only the run names."""
        path = None if target.dynamic else join_directory(cwd, target.text)

        if path is None:
            self._unknown_write_endings.append(_read_known_ending(target.text))
            self._mark_overtaken_reads(None, state)
            return None
        else:
            key = os.path.realpath(path)
            before = state.files.get(key, UNWRITTEN_FILE_CONTENTS)
            pipe_writes = [self._pipe_writes.setdefault(number, set()) for number in self._pipes.list_entered()]
            overlaps = key in self._background_writes or any(key in written for written in pipe_writes)
            after = UNKNOWN_FILE_CONTENTS if overlaps else self._write_file_contents(key, before, write)

            state.files[key] = before.join(after)
            for written in pipe_writes:
                written.add(key)
            if write.in_background:
                self._background_writes.add(key)
            self._mark_overtaken_reads(key, state)
            self._hides_all_git_aliases = self._hides_all_git_aliases or key.endswith(GIT_CONFIG_FILE_SUFFIXES)
            return key

    def _mark_overtaken_reads(self, key: str | None, state: _ExpansionState) -> None:
        """A command that read a file, or a file in a folder this write reaches, in a background job, or in a part of a
        pipe the write is a part of too, may read it after this write, which the hook did not show it: one that runs or
        sends on what it read runs code the hook cannot know, and one that copies it into files leaves text the hook
        cannot know there (review of the code, 2026-12-02); a write only the run names may reach any file
        `_may_hold_unknown_write` names."""
        pipes = self._pipes.list_entered()

        for read_key, reads in self._concurrent_reads.items():
            reaches = _is_at_or_below(read_key, key) if key is not None else self._may_hold_unknown_write(read_key)
            overtaken = [read for read in reads if reaches and (read.any_time or read.pipes & pipes)]

            for read in overtaken:
                self._late_read_markers.update([(id(read), read.marker)] if read.marker is not None else [])
                state.files.update((target, UNKNOWN_FILE_CONTENTS) for target in read.targets)

    def _note_concurrent_read(self, key: str, runs_code: bool) -> None:
        """Keep a read of a file that may come after a later write of the line, with the command that makes it, told
        apart when it only copies the text into files, as `cat file >copy` does (review of the code, 2026-12-02)."""
        if self._running_commands and (self._background_jobs.is_inside() or self._pipes.is_inside()):
            command, arguments, state = self._running_commands[-1]
            copies = not runs_code and _copies_text_to_files(command, arguments)
            marker = None if copies else _mark_unread(self._make_call(arguments, [], state), True)
            read = _ConcurrentRead(self._background_jobs.is_inside(), self._pipes.list_entered(), marker)

            self._concurrent_reads.setdefault(key, []).append(read)
            self._command_reads.setdefault(id(command), []).append(read)

    def _write_file_contents(self, key: str, before: _FileContents, write: _FileWrite) -> _FileContents:
        """What the file holds once the write is done: text the hook cannot know, or `<>`, which writes over the
        start of the file a number of bytes the hook does not count, leaves text it cannot know (review of the code,
        2026-12-02)."""
        if write.texts is None or write.operator == READ_WRITE_OPERATOR:
            return UNKNOWN_FILE_CONTENTS
        elif write.operator in FILE_REPLACING_OPERATORS:
            return _make_file_contents(write.texts)
        else:
            disk = self._read_disk_code(key) if before.keeps_disk else _CodeText((), _CodeSource.MISSING)
            current = _list_file_texts(before, disk)

            return _extend_file_contents(current, write.texts, self._repeats.is_inside())

    def _resolve_write_targets(self, redirections: list[_FileRedirection], state: _ExpansionState) -> list[_Argument]:
        resolved = [
            (redirection.operator, self._resolve_word(redirection.target, state))
            for redirection in redirections
            if redirection.operator in FILE_WRITE_OPERATORS
        ]

        return [target for operator, target in resolved if _is_file_write(operator, target.text)]

    def _resolve_input_files(self, redirections: list[_FileRedirection], state: _ExpansionState) -> list[_Argument]:
        """The files input redirections read: a command's, and a function definition's own, which apply on each call
        (review of plan v1, 2026-12-17, after `f() { cat; } < .env; f` showed the file unseen)."""
        return [
            self._resolve_word(redirection.target, state)
            for redirection in redirections
            if redirection.operator in FILE_READ_OPERATORS
        ]

    def _expand_arguments(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        finds_functions: bool = True,
    ) -> list[CommandCall]:
        """`finds_functions` is false after `command`, `builtin`, and the programs that run another program, such as
        `env` or `sudo`, none of which runs a shell function of the name."""
        element_calls = self._expand_element_assignments(arguments, state)
        count = len(list(itertools.takewhile(_is_leading_assignment, arguments)))
        all_assignments = assignments + [_split_assignment(argument.text) for argument in arguments[:count]]
        assigned = [self._split_known_assignment(index, arguments, state) for index in range(count)]
        remaining = arguments[count:]

        self._expanded_count += 1
        self._check_expansion_budget()
        if remaining:
            command_calls = self._expand_with_command_variables(
                remaining,
                all_assignments,
                stdin_texts,
                state,
                assigned,
                finds_functions,
            )

            return [*element_calls, *command_calls]
        elif all_assignments:
            reread_calls: list[CommandCall] = []

            for name, value in [*((name, _make_literal_argument(text)) for name, text in assignments), *assigned]:
                reread_calls.extend(self._assign_variable(name, value, state))
            if any(name == POSITIONAL_ARRAY_NAME for name, _ in assigned):
                state.positional.forget()
            state.mark_last_word_unsure()
            return [*element_calls, *reread_calls, self._make_call([], all_assignments, state)]
        else:
            return element_calls

    def _expand_with_command_variables(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        assigned: list[tuple[str, _Argument]],
        finds_functions: bool,
    ) -> list[CommandCall]:
        """Assignments before a command reach only the process it starts, such as `C=commit sh -c 'git $C'`; zsh
        reads one to a variable that holds `-i` as math first (checked in zsh 5.9, 2026-12-03)."""
        previous = state.command_variables
        reread_calls = self._expand_prefix_math(assigned, state)

        state.command_variables = {**previous, **dict(assigned)}
        try:
            return [*reread_calls, *self._expand_named(arguments, assignments, stdin_texts, state, finds_functions)]
        finally:
            state.command_variables = previous

    def _expand_prefix_math(self, assigned: list[tuple[str, _Argument]], state: _ExpansionState) -> list[CommandCall]:
        """The commands zsh runs as it gives the assignments before a command their values in turn, reading one to a
        variable that holds `-i` as math with the values the ones before it gave (checked in zsh 5.9, 2026-12-03
        and 2026-12-05). The assignments last only while the command runs, so the hook takes back what they
        changed, which leaves a name their math sets with its earlier value, as bash does (checked in bash 3.2,
        2026-12-05)."""
        snapshot = state.take_snapshot()
        calls = [call for name, value in assigned for call in self._assign_variable(name, value, state)]

        state.leave_subshell(snapshot)
        return calls

    def _expand_named(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        finds_functions: bool = True,
    ) -> list[CommandCall]:
        """A command runs the substitutions in the words it reads as math, which the shell expands as it reads them,
        and in the subscripts of the names it sets or tests; `_expand_arguments` reads the leading element assignments
        before it."""
        words = [argument.text for argument in arguments]
        math_calls = self._expand_math(_list_math_words(words), state, set())
        math_values = [arguments[index] for index in _find_math_word_indexes(words)]
        hidden_name_indexes = [
            index
            for index in _find_name_word_indexes(words)
            if DYNAMIC_PLACEHOLDER in words[index].partition(ASSIGNMENT_SEPARATOR)[0]
        ]
        name_texts = {index: self._list_word_texts(index, arguments, state) for index in hidden_name_indexes}
        known_names = [text for texts in name_texts.values() if texts is not None for text in texts]
        unknown_names = [arguments[index] for index, texts in name_texts.items() if texts is None]
        name_calls = self._expand_math(_list_subscripted_names(known_names), state, set())
        unknown_calls = self._mark_unknown_values([*math_values, *unknown_names], state)
        named_calls = self._expand_named_command(arguments, assignments, stdin_texts, state, finds_functions)

        if words[:1] == [CONDITIONAL_OPEN]:
            self._record_matches(state)
        return [*math_calls, *name_calls, *unknown_calls, *named_calls]

    def _list_word_texts(self, index: int, arguments: list[_Argument], state: _ExpansionState) -> list[str] | None:
        """The texts a word may have when it is one variable with plain text around it, every value of which is a
        text the line gives, or None when the run may give it any text. The command's words end with its arguments,
        after any keyword such as `do` before them."""
        words = self._read_running_words()
        position = len(words) - len(arguments) + index
        written = words[position].text if 0 <= position < len(words) else ""
        reference = SINGLE_VARIABLE_PATTERN.search(written)
        before = written[: reference.start()] if reference is not None else ""
        after = written[reference.end() :] if reference is not None else ""
        texts = _list_reference_texts(reference.group("name"), state) if reference is not None else None
        is_plain = MARK_CHARACTER_PATTERN.search(before + after) is None
        is_placed = arguments[index].text == before + DYNAMIC_PLACEHOLDER + after

        if texts is not None and is_plain and is_placed:
            return [before + text + after for text in texts]
        else:
            return None

    def _split_known_assignment(
        self,
        index: int,
        arguments: list[_Argument],
        state: _ExpansionState,
    ) -> tuple[str, _Argument]:
        """A leading assignment's name and value, which keeps the texts the line gives the variable it copies, as
        `for c in 40 abc; do COLUMNS=$c tput cols; done` gives `COLUMNS` one of those. An element's value leaves
        the name holding the texts it held or the new one, as zsh's `path[1]=…` changes `PATH` and bash's
        `PATH[0]=…` sets it (bash 3.2 and zsh 5.9, 2026-12-23)."""
        name, value = _split_assigned_argument(arguments[index])
        texts = self._list_word_texts(index, arguments, state) if value.dynamic else None

        if arguments[index].assigns_element:
            return name, _make_unsure_argument(_read_variable(name, state), value)
        elif texts is None:
            return name, value
        else:
            given = tuple(sorted({text.partition(ASSIGNMENT_SEPARATOR)[2] for text in texts}))

            return name, dataclasses.replace(value, text=DYNAMIC_PLACEHOLDER, reread_texts=given, texts_known=True)

    def _record_matches(self, state: _ExpansionState) -> None:
        """Give the names a `=~` match sets, `BASH_REMATCH` in bash and `MATCH` and `match` in zsh, the whole match
        and each group, as numbers where the pattern written in the line matches only numbers; each may still hold
        what it held before, as when the match fails or the shell does not set it (plan-parser-math-values,
        2026-12-03)."""
        for source in _list_match_patterns(self._read_running_words()):
            classes = _list_match_classes(source)
            values = [
                _make_number_argument() if is_number else _make_hidden_argument() for is_number in classes or [False]
            ]

            _record_match_values(state, BASH_MATCH_ARRAY, values, BASH_ARRAY_START)
            _record_match_values(state, ZSH_MATCH_ARRAY, values[1:] or [_make_hidden_argument()], ZSH_ARRAY_START)
            state.assign(WHOLE_MATCH_NAME, _keep_earlier_value(_read_variable(WHOLE_MATCH_NAME, state), values[0]))
            if classes is None:
                for array in MATCH_ARRAYS:
                    _add_element_value(state, array, _make_hidden_argument())

    def _expand_named_command(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        finds_functions: bool,
    ) -> list[CommandCall]:
        name = arguments[0]

        _check_script_word(name)
        if self._is_reserved(name, RESERVED_LEADING_WORDS) or self._is_reserved(name, RESERVED_CLOSING_WORDS):
            return self._expand_arguments(arguments[1:], assignments, stdin_texts, state)
        elif self._is_reserved(name, FUNCTION_KEYWORDS):
            return self._expand_unread_function_keyword(arguments, assignments, stdin_texts, state)
        elif self._is_expandable_name(name, state.aliases, state):
            return self._expand_alias(arguments, assignments, stdin_texts, state)
        else:
            calls = self._expand_program(arguments, assignments, stdin_texts, state, finds_functions)

            if os.path.basename(name.text) != CONDITIONAL_OPEN:
                _record_last_word(arguments, state)
            return calls

    def _expand_program(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        finds_functions: bool,
    ) -> list[CommandCall]:
        """A command that is not an alias: a function, a builtin or program the hook reads, a script, or another
        program. A file `hash` or a search path the line changed names is read along with the program, as `hash -r`,
        a new search path, `command -p`, or a program another one starts, such as `env`, finds the program
        instead (review of the code, 2026-12-03)."""
        name = arguments[0]
        base = read_embedded_tool(name.text, assignments) or os.path.basename(name.text)
        moved = self._find_moved_program(name, state)
        launcher = self._find_named_launcher(name, state) if moved is None else None
        self._grammar_changed = self._grammar_changed or _changes_grammar(base, arguments)

        if POSITIONAL_ASSIGNMENT_PATTERN.match(name.unquoted_prefix):
            state.positional.forget()
            return [self._make_call(arguments, assignments, state, stdin_texts)]
        elif finds_functions and self._is_function_name(name, state):
            return self._expand_function(arguments, assignments, stdin_texts, state)
        elif finds_functions and self._is_recursive_call(name, state):
            return self._expand_recursive_call(arguments, assignments, stdin_texts, state)
        elif moved is not None:
            script_calls = self._expand_script_program(moved, arguments, assignments, stdin_texts, state)

            return [*script_calls, *self._expand_named_program(base, arguments, assignments, stdin_texts, state)]
        elif launcher is not None:
            return self._expand_script_program(launcher, arguments, assignments, stdin_texts, state)
        else:
            return self._expand_named_program(base, arguments, assignments, stdin_texts, state)

    def _find_named_launcher(self, name: _Argument, state: _ExpansionState) -> _Argument | None:
        """The launcher this computer knows that a bare program name runs, as the search path finds `orca`, read as it
        is read by its path, so a line that changes what it runs is read the same way whichever name it uses
        (follow-up of 2026-12-17, after `export ORCA_CLI_COMMAND=/usr/bin/git; orca commit -m x` passed while its path
        form was refused). Only a name a known launcher has is looked up, since every other program would cost the
        hook a search of each folder."""
        is_launcher_name = not name.dynamic and name.text in {os.path.basename(path) for path in _KNOWN_APP_LAUNCHERS}
        hit = self._find_search_path_hit(name.text, state) if is_launcher_name else None
        is_launcher = hit is not None and not hit.path.dynamic and self._is_app_launcher(hit.path.text)

        return hit.path if hit is not None and is_launcher else None

    def _expand_named_program(
        self,
        base: str,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A builtin or program the hook reads, a script named by its path, or another program."""
        name = arguments[0]
        handler = self._handlers.get(base)
        is_autocd = not handler and _moves_by_autocd(arguments, state)

        if handler and not name.dynamic:
            return handler(arguments, assignments, stdin_texts, state)
        elif PATH_SEPARATOR in name.text and not name.dynamic and not is_autocd:
            return self._expand_script_program(name, arguments, assignments, stdin_texts, state)
        else:
            call = self._make_call(arguments, assignments, state, stdin_texts)

            if is_autocd:
                origin = _read_folders(state)

                _move_by_autocd(name, assignments, state)
                self._keep_previous_folder(origin, state)
            return [_mark_unread(call, _may_turn_on_glob_subst(base, arguments))]

    def _expand_script_program(
        self,
        script: _Argument,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A file run as a program, read as the script it is. An app launcher this computer knows, such as Orca's
        `orca`, runs as the program it starts, as a compiled program or its bare name would: the parser cannot follow
        the words it hands on (`"$@"`), which made every Orca command run by its path look hidden (replay of 7 days of
        commands, 2026-11-30), and every guard reads it the same way, since the folder guard still read it and refused
        a master's start of a task tab whose brief named another session's folder (2026-12-16). A launcher still runs
        what the line hands it, so one started after the line sets a variable or a function is read as the script it is,
        and so is one the line may change first, through the file, a link on its way, or a folder above it (reviews of
        the code, 2026-12-17)."""
        path = join_directory(state.cwd, script.text)
        is_launcher = (
            path is not None
            and not assignments
            and not self._changes_program_environment(state)
            and self._is_app_launcher(path)
        )
        handed = self._list_handed_files(state) if is_launcher else []
        files = [*([path] if path is not None else []), *handed]
        places = [place for file in files for place in _list_launcher_places(file)]
        is_unchanged = (
            path is not None
            and self._is_unchanged_by_line(places, state)
            and not self._may_change_handed_folders(path, handed, state)
        )

        if is_launcher:
            self._note_launcher_reads(places)
        if is_launcher and is_unchanged:
            return [self._make_call(arguments, assignments, state, stdin_texts)]
        else:
            script_words = _list_words_after(arguments, 1)
            entered = state.enter_process(script.text, f"run:{script.text}").bind_positional(script_words)
            script_state = dataclasses.replace(entered, stdin=tuple(stdin_texts))
            script_calls, source = self._expand_script_file(script, script_state, True)
            call = self._make_call(arguments, assignments, state, stdin_texts)

            return [*script_calls, _mark_unread(call, source in UNREAD_DIRECT_SOURCES)]

    def _changes_program_environment(self, state: _ExpansionState) -> bool:
        """Whether the line set a variable or a function that a program it starts may see, since that can change what a
        launcher runs: Orca's runs the program `ORCA_CLI_COMMAND` names, `PATH` picks the shell its first line names,
        `BASH_ENV` runs a file before it, and an exported function replaces a command it calls (Orca 1.4 launcher and
        bash(1), read 2026-12-17). The shell snapshot's own functions do not count, since every session has them and a
        launcher's bash sees only functions exported to it; one the line defines, changes, or marks with `-f` does
        (review of plan v1, 2026-12-17). Any text of the line that may assign through a `${ }` counts as setting one,
        since the parser does not follow every place such an assignment may sit, and so does exporting a name without a
        value, as `typeset -x` already did, since the value it hands on may come from a builtin the parser does not
        model, such as zsh's `zformat -f` (reviews of the code, 2026-12-17)."""
        names = {*state.variables, *state.command_variables} - {LAST_ARGUMENT_NAME, *_READING_KEYS}
        changes_functions = self._marks_functions or state.functions != self._initial_functions

        return (
            self._assigns_by_parameter
            or self._exports_names
            or changes_functions
            or any(not name.startswith(HASHED_PROGRAM_PREFIX) for name in names)
        )

    def _expand_hash(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`hash -p file name` in bash, its options read as getopt reads `dlp:rt`, and `hash name=file` in zsh make the
        shell run that file for the name; a name only the run knows may be any program (review of the code,
        2026-12-03)."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        path, operands = _read_hash_words(arguments[1:])

        for operand in operands:
            name, separator, entry = operand.text.partition(HASH_ENTRY_SEPARATOR)

            if DYNAMIC_PLACEHOLDER in name and (path is not None or not separator or operand.dynamic):
                state.variables[HASHED_ANY_PROGRAM] = _make_unknown_text()
            elif path is not None:
                state.variables[f"{HASHED_PROGRAM_PREFIX}{operand.text}"] = path
            elif separator:
                state.variables[f"{HASHED_PROGRAM_PREFIX}{name}"] = dataclasses.replace(operand, text=entry)
        return [call]

    def _expand_alias(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """Each definition the alias may have runs from the state the alias starts in, None standing for the name run
        as a command and `UNKNOWN_ALIAS` for text only the run knows, which runs code the hook cannot know
        (plan-parser-gaps 3, 2026-12-02), and the alias leaves the state any of them leaves."""
        name = arguments[0].text
        child = state.enter(f"alias {name}", name)
        start = child.take_snapshot()
        calls: list[CommandCall] = []
        reached: list[_ShellSnapshot] = []

        for definition in state.aliases[name]:
            child.restore(start)
            if definition is None:
                calls.extend(self._expand_arguments(arguments, assignments, stdin_texts, child))
            elif definition == UNKNOWN_ALIAS:
                calls.append(_mark_unread(self._make_call(arguments, assignments, child, stdin_texts), True))
            else:
                calls.extend(self._expand_alias_text(definition, arguments, assignments, stdin_texts, child))
            reached.append(child.take_snapshot())
        child.restore(functools.reduce(_ShellSnapshot.join, reached))
        state.take_folder(child)
        return calls

    def _expand_alias_text(
        self,
        text: str,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        child: _ExpansionState,
    ) -> list[CommandCall]:
        """An alias bash reads otherwise than zsh runs the commands of either reading, each from the state the alias
        starts in, and leaves the state either one leaves."""
        parsed, bash_parsed = _read_both_ways(text)
        start = child.take_snapshot()
        calls = self._expand_alias_reading(parsed, arguments, assignments, stdin_texts, child)

        if bash_parsed:
            after_zsh_reading = child.take_snapshot()

            child.restore(start)
            calls.extend(self._expand_alias_reading(bash_parsed, arguments, assignments, stdin_texts, child))
            child.restore(after_zsh_reading.join(child.take_snapshot()))
        return calls

    def _expand_alias_reading(
        self,
        parsed: list[SimpleCommand],
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        child: _ExpansionState,
    ) -> list[CommandCall]:
        """An alias that ends in a function definition still defines it, the words after the alias then forming a
        command of their own."""
        commands = parsed if parsed and parsed[-1].function_definition is None else [*parsed, SimpleCommand()]
        calls: list[CommandCall] = []
        last = commands[-1]
        rest = (
            arguments[1:] if len(commands) == 1 else [_forget_read_ahead_values(argument) for argument in arguments[1:]]
        )

        for command in commands[:-1]:
            calls.extend(self._expand_command(command, child))
        last_words = [argument for word in last.words for argument in self._resolve_fields(word, child)]
        last_input = self._read_stdin(last, child)
        last_stdin = last_input.texts + stdin_texts
        command_input = tuple(last_stdin) if last_input.own is not None else child.command_input

        calls.extend(self._expand_value_reads(last, child))
        with child.keep_command_input(command_input):
            calls.extend(self._expand_arguments([*last_words, *rest], assignments, last_stdin, child))
        return calls

    def _expand_function(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """The call may run the program or builtin of the function's name instead, as where the function is not
        defined when it runs, so that is read first from the state the call starts in, on a copy, and what it changes
        is known only when the line runs."""
        name = arguments[0].text
        words = _list_words_after(arguments, 1)
        entry = state.take_snapshot()
        same_name_command = dataclasses.replace(state.split_off(), active_names=state.active_names | {name})
        same_name_calls = self._expand_named(arguments, assignments, stdin_texts, same_name_command)
        body_calls = self._run_function(name, state, lambda child: child.bind_positional(words))
        reached = state.take_snapshot()

        state.restore(reached.join(reached.overlay(entry, same_name_command.take_snapshot())))
        return same_name_calls + body_calls

    def _expand_recursive_call(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A function that calls itself may go any number of calls deep, so its body is read again, with its words
        known only when the line runs, until the state it leaves stops changing; calls inside that reading stop
        there."""
        name = arguments[0].text
        recursing = dataclasses.replace(state, recursed=state.recursed | {name})

        def read_round() -> tuple[list[CommandCall], list[_ShellSnapshot]]:
            return self._run_function(name, recursing, _forget_positional), [recursing.take_snapshot()]

        calls = _mark_reread(self._repeat_until_stable(recursing, read_round))

        state.take_folder(recursing)
        return [*calls, self._make_call(arguments, assignments, state, stdin_texts)]

    def _run_function(
        self,
        name: str,
        state: _ExpansionState,
        bind: Callable[[_ExpansionState], _ExpansionState],
    ) -> list[CommandCall]:
        """Run each body the function may have from the same state, leaving any state one of them may leave. As the
        body starts, bash keeps `$_` while zsh sets it to the call's last word (checked in bash 3.2 and zsh 5.9,
        2026-12-01), which the shell sets again once the call returns."""
        state.mark_last_word_unsure()
        return self._expand_alternatives(
            state.functions[name],
            state,
            lambda definition: self._run_definition(definition, state, bind),
        )

    def _expand_alternatives(
        self,
        alternatives: Sequence[_Value],
        state: _ExpansionState,
        expand: Callable[[_Value], list[CommandCall]],
    ) -> list[CommandCall]:
        """Read each body a function may have, or each text a file may hold, from the same state, leaving any state
        one of them may leave."""
        entry = state.take_snapshot()
        calls: list[CommandCall] = []
        reached: list[_ShellSnapshot] = []

        for alternative in alternatives:
            state.restore(entry)
            calls.extend(expand(alternative))
            reached.append(state.take_snapshot())
        state.restore(functools.reduce(_ShellSnapshot.join, reached) if reached else entry)
        return calls

    def _run_definition(
        self,
        definition: _FunctionDefinition,
        state: _ExpansionState,
        bind: Callable[[_ExpansionState], _ExpansionState],
    ) -> list[CommandCall]:
        """A body runs in the caller's shell: its `cd` stays after it, while its `local` names and the assignments
        written before the call, set once as it starts, get back the values they had before; the redirections after
        the definition apply to each call."""
        local_names = set(state.command_variables)
        before = dict(state.variables)
        entered = bind(state.enter(f"function {definition.name}", definition.name))
        running = entered.running_functions | {definition.name}
        replaced = dataclasses.replace(
            entered, local_names=local_names, running_functions=running, command_variables={}
        )
        defined_input = self._read_redirected_input(definition, replaced)
        child = replaced.with_input(defined_input if defined_input is not None else state.command_input)
        targets = self._resolve_write_targets(definition.redirections, child)
        sources = self._resolve_input_files(definition.redirections, child)

        for name, value in state.command_variables.items():
            state.assign(name, value)
        calls = self._read_returning(lambda: self._expand_function_body(definition.body, child), child)

        if id(definition) in self._read_definitions:
            calls = _mark_reread(calls)
        self._read_definitions[id(definition)] = definition
        self._uncalled_functions.pop(id(definition), None)
        for local_name in local_names:
            if local_name in before:
                state.variables[local_name] = before[local_name]
            else:
                state.variables.pop(local_name, None)
        if sources:
            calls = [_add_input_files(call, sources, state.cwd) for call in calls or [self._make_call([], [], child)]]
        if targets:
            calls = [_add_write_targets(call, targets, state.cwd) for call in calls or [self._make_call([], [], child)]]
        state.take_folder(child)
        return calls

    def _read_returning(self, read: Callable[[], _Value], state: _ExpansionState) -> _Value:
        """Read a function body or a sourced file, where a `return` leaves the rest unread, so the state each `return`
        is read in is one the reading may leave."""
        returns: list[_ShellSnapshot] = []

        self._return_states.append(returns)
        try:
            read_result = read()
        finally:
            self._return_states.pop()
        state.restore(functools.reduce(_ShellSnapshot.join, returns, state.take_snapshot()))
        return read_result

    def _expand_loop_exit(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`break` and `continue` leave the rest of a round unread, so the state they are read in is one the loops
        around them may leave or start a round from; bash lets one in a function end the caller's loop."""
        snapshot = state.take_snapshot()

        for exits in self._loop_exits:
            exits.append(snapshot)
        return [self._make_call(arguments, assignments, state, stdin_texts)]

    def _expand_return(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        if self._return_states:
            self._return_states[-1].append(state.take_snapshot())
        return [self._make_call(arguments, assignments, state, stdin_texts)]

    def _expand_wrapper(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = os.path.basename(arguments[0].text)
        options_with_argument = WRAPPER_OPTIONS_WITH_ARGUMENT[name]
        end = _find_options_end(arguments, options_with_argument)
        work_dir = state.cwd
        work_dir_text = ""
        lookup_only = False
        program_names: list[tuple[str, str]] = []

        for index in range(1, end):
            option, _, inline_value = arguments[index].text.partition("=")

            lookup_only = lookup_only or (name == "command" and option in COMMAND_LOOKUP_OPTIONS)
            if option in WRAPPER_DIRECTORY_OPTIONS and name == "sudo":
                work_dir = _option_directory(arguments, index, inline_value, work_dir)
                work_dir_text = os.path.join(work_dir_text, inline_value or _text_at(arguments, index + 1))
            if name == EXEC_NAME and option == EXEC_PROGRAM_NAME_OPTION and index + 1 < end:
                program_names = [(PROGRAM_NAME_VARIABLE, arguments[index + 1].text)]
        given = arguments[_skip_option_end(arguments, end) :]
        assigned, rest = _split_program_assignments(given) if name == SUDO_NAME else ([], given)

        program_names.extend((variable, value.text) for variable, value in assigned)

        if name == EXEC_NAME and not rest:
            state.shell_input.texts = tuple(stdin_texts)
        if lookup_only or not rest:
            return []
        else:
            guesses = () if work_dir else state.guess_folders(work_dir_text)
            origin = _add_user_origin(state.origin, name)
            child = dataclasses.replace(state, cwd=work_dir, cwd_guesses=guesses, origin=origin)
            child = _give_program_variables(child, assigned) if assigned else child
            finds_functions = name in FUNCTION_WRAPPERS
            calls = self._expand_arguments(rest, [*assignments, *program_names], stdin_texts, child, finds_functions)

            if name in CURRENT_SHELL_WRAPPERS:
                state.take_folder(child)
            return calls

    def _expand_timeout(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, TIMEOUT_OPTIONS_WITH_ARGUMENT)
        duration_index = _skip_option_end(arguments, end)

        return self._expand_arguments(arguments[duration_index + 1 :], assignments, stdin_texts, state, False)

    def _expand_env(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, ENV_ALL_OPTIONS_WITH_ARGUMENT, ENV_IGNORE_ENVIRONMENT, _takes_env_value)
        work_dir = state.cwd
        work_dir_text = ""
        split_text = ""
        split_dynamic = False
        cleared: list[str] = []

        for index in _list_env_option_indexes(arguments, end):
            text = arguments[index].text
            option, _, inline_value = text.partition("=")

            cleared.extend(_list_env_cleared(arguments, index, state.environment))
            if option in ENV_DIRECTORY_OPTIONS:
                work_dir = _option_directory(arguments, index, inline_value, work_dir)
                work_dir_text = os.path.join(work_dir_text, inline_value or _text_at(arguments, index + 1))
            elif option in ENV_SPLIT_OPTIONS:
                source = index if inline_value else index + 1
                split_text = inline_value or _text_at(arguments, index + 1)
                split_dynamic = source < len(arguments) and arguments[source].dynamic
            elif text.startswith(ENV_SHORT_SPLIT_OPTION) and len(text) > len(ENV_SHORT_SPLIT_OPTION):
                split_text = text[len(ENV_SHORT_SPLIT_OPTION) :]
                split_dynamic = arguments[index].dynamic
        rest = arguments[_skip_option_end(arguments, end) :]
        words = [*_make_env_split_arguments(split_text, split_dynamic), *rest]
        assigned, rest = _split_program_assignments(words)
        given = [
            *assignments,
            *((name, "") for name in cleared),
            *((name, value.text) for name, value in assigned),
        ]
        moved = dataclasses.replace(
            state,
            cwd=work_dir,
            cwd_guesses=() if work_dir else state.guess_folders(work_dir_text),
        )
        child = _give_program_variables(moved, assigned)

        if rest:
            return self._expand_arguments(rest, given, stdin_texts, child, False)
        else:
            return [self._make_call(arguments, assignments, state, stdin_texts)]

    def _expand_variable_reader(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A loop or a reading builtin sets variables to values known only when the line runs, so a value an earlier
        assignment gave them no longer holds: `C=status; for C in commit; do git $C; done` commits. bash reads each
        value it gives a variable declared with `-i` as math (checked in bash 3.2 and 5.2, 2026-12-01), as zsh does,
        also for an element of such an array and for the whole text `printf -v` or zsh's `print -v` makes (checked in
        bash 3.2 and zsh 5.9, 2026-12-05), so a value the hook cannot know is code it cannot read (checked in bash 3.2
        and zsh 5.9, 2026-12-03). A readonly name keeps its value, which the builtin cannot change, so a name that
        has one may still hold it (review of the code, 2026-12-03). An element the builtin sets keeps the value among
        its array's, which later math reads through the array's name (review of the code, 2026-12-05)."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        words = [argument.text for argument in arguments]
        targets = _list_read_targets(words)
        names = [target for target in targets if VARIABLE_NAME_PATTERN.match(target)]
        arrays = [_read_array_name(target) for target in targets if SUBSCRIPTED_NAME_PATTERN.match(target)]
        reads_math = any(state.reads_math(_read_array_name(target)) for target in targets)
        reads_numbers = words[:1] == [READ_NAME] and bool(stdin_texts) and all(map(_is_number_like, stdin_texts))
        given = _make_number_argument() if reads_numbers else _read_given_value(arguments)
        values = _list_written_values(words, stdin_texts, given) if reads_math else []
        sources = _list_read_sources(arguments, stdin_texts, given) if reads_math else []
        reread_calls = [*self._expand_math(values, state, set()), *self._mark_unknown_values(sources, state)]

        for name in names:
            state.assign(name, _keep_earlier_value(_read_variable(name, state), given))
        for array in arrays:
            _add_element_value(state, array, given)
        if POSITIONAL_ARRAY_NAME in names:
            state.positional.forget()
        return [*reread_calls, call]

    def _expand_xargs(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """xargs runs the command once for each group of words it reads, a count known only when it runs; words an
        outer `xargs` adds reach the command through this one too (review of the code, 2026-12-28)."""
        end = _find_options_end(arguments, XARGS_OPTIONS_WITH_ARGUMENT)
        default_command = [_Argument(XARGS_DEFAULT_COMMAND, False, False, XARGS_DEFAULT_COMMAND)]
        replacement = _read_xargs_replacement(arguments[1:end])
        appends = state.appends_words or not replacement or _cancels_xargs_replacement(arguments[1:end])
        child = dataclasses.replace(state, unknown_arguments=True, appends_words=appends)
        rest = _mark_replaced_words(arguments[_skip_option_end(arguments, end) :], replacement) or default_command

        with self._repeats.enter():
            calls = self._expand_arguments(rest, assignments, [], child, False)
        return calls

    def _expand_find(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`-exec` and its kin run their command once for each file found, under the folders find starts from, which
        `-execdir` and `-okdir` run it in, and an outer find's places stay (review of the code, 2026-12-28)."""
        calls = [self._make_call(arguments, assignments, state)]
        places = list(dict.fromkeys([*state.found_under, *_anchor_found_places(calls[0].list_found_places(), state)]))
        child = dataclasses.replace(state, unknown_arguments=True, found_under=tuple(places))
        index = 1

        while index < len(arguments):
            if arguments[index].text in FIND_EXEC_ACTIONS:
                terminators = [
                    position
                    for position in range(index + 1, len(arguments))
                    if arguments[position].text in FIND_EXEC_TERMINATORS
                ]
                end = terminators[0] if terminators else len(arguments)
                command = _mark_replaced_words(arguments[index + 1 : end], FIND_REPLACEMENT)
                in_found = child.runs_in_found_folders or arguments[index].text in FIND_FOLDER_EXEC_ACTIONS
                action_child = dataclasses.replace(child, runs_in_found_folders=in_found)

                with self._repeats.enter():
                    calls.extend(self._expand_arguments(command, [], [], action_child, False))
                index = end
            index += 1
        return calls

    def _expand_watch(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """watch runs its command again and again until it is stopped; without `-x` it joins its words, those `xargs`
        adds included, into code a shell runs (review of the code, 2026-12-28)."""
        end = _find_options_end(arguments, WATCH_OPTIONS_WITH_ARGUMENT)
        exec_mode = any(argument.text in WATCH_EXEC_OPTIONS for argument in arguments[1:end])
        rest = arguments[_skip_option_end(arguments, end):]

        with self._repeats.enter():
            if exec_mode:
                calls = self._expand_arguments(rest, assignments, [], state, False)
            else:
                text = " ".join(argument.text for argument in rest)
                inner = dataclasses.replace(state.enter_process("watch", "watch"), appends_words=state.appends_words)
                calls = self._expand_text(text, inner)
        return calls

    def _expand_shell(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A shell runs the startup files the line chooses, then the code `-c` gives, a file, or its input. The shell's
        call is marked when any of that code is text the line does not show whole, and a shell that `find` or `xargs`
        hands words only the run knows takes them as its code or script when nothing else gives one. With `-n` or `-o
        noexec` last set and no `-i`, it only reads that code and runs none of it, startup files included (checked in
        bash 3.2 and zsh 5.9, 2026-12-01), unless a word only the run knows stands where the shell reads options, which
        may clear it (review of the plan, 2026-12-01)."""
        name = os.path.basename(arguments[0].text)
        separates_last_part = name not in CURRENT_SHELL_PIPE_SHELLS
        entered = state.enter_process(
            f"{name} -c", f"shell:{state.depth}", separates_last_part, name in LAST_WORD_SHELLS
        )
        child = dataclasses.replace(entered, stdin=tuple(stdin_texts))
        index = 1
        command_mode = False
        stdin_mode = False
        no_exec = False
        hides_options = False
        startup = _ShellStartup()
        call = self._make_call(arguments, assignments, state, stdin_texts)

        while index < len(arguments) and _is_shell_option(arguments[index].text):
            option = arguments[index].text
            letters = option[1:] if not option.startswith(OPTION_END) else ""
            takes_value = option in SHELL_OPTIONS_WITH_ARGUMENT or "o" in letters or "O" in letters
            named = arguments[index + 1].text if "o" in letters and index + 1 < len(arguments) else ""
            sets = option.startswith(OPTION_PREFIX)

            hides_options = hides_options or (takes_value and _is_dynamic_at(arguments, index + 1))
            command_mode = command_mode or "c" in letters
            stdin_mode = stdin_mode or "s" in letters
            no_exec = sets if NO_EXEC_LETTER in letters or named == NO_EXEC_OPTION_NAME else no_exec
            startup.read_option(option, named, arguments[index + 1 : index + 2])
            index += 2 if takes_value else 1
            if option == OPTION_END:
                break
        positional = arguments[index:]
        hides_options = hides_options or _may_hold_options(arguments, index, stdin_texts)
        runs_nothing = no_exec and not startup.interactive and not hides_options
        startup_calls, startup_unread = (
            ([], False) if runs_nothing else self._expand_startup_files(name, startup, child)
        )

        if runs_nothing:
            code_calls = []
            is_unread = False
        elif command_mode and positional:
            text_state = child.bind_positional(_list_words_after(arguments, index + 2))
            code_calls = self._expand_text(positional[0].text, text_state)
            is_unread = positional[0].dynamic
        elif positional and not stdin_mode:
            script_state = child.bind_positional(_list_words_after(arguments, index + 1))

            _check_script_word(positional[0])
            code_calls, source = self._expand_script_file(positional[0], script_state, False)
            is_unread = source != _CodeSource.COMPLETE
        else:
            stdin_state = dataclasses.replace(child.bind_positional(_list_words_after(arguments, index)), stdin=())

            for text in stdin_texts:
                _check_shell_input(text)
            code_calls = self._expand_alternatives(
                stdin_texts,
                stdin_state,
                lambda text: self._expand_text(text.text, stdin_state),
            )
            is_unread = any(text.dynamic for text in stdin_texts) or (state.unknown_arguments and not stdin_mode)
        init_calls, init_unread = self._expand_fish_init(arguments, child) if name == FISH_NAME else ([], False)
        return [
            _mark_unread(call, is_unread or startup_unread or init_unread or startup.glob_subst),
            *startup_calls,
            *init_calls,
            *code_calls,
        ]

    def _expand_fish_init(self, arguments: list[_Argument], state: _ExpansionState) -> tuple[list[CommandCall], bool]:
        """fish runs each `-C` or `--init-command` text after its startup files and before its code, reading options
        among its other words until `--` (fish 4.9.3 documentation, plan-parser-gaps 13, 2026-12-02)."""
        texts = _list_fish_init_texts(arguments)
        calls = [call for text in texts for call in self._expand_text(text.text, state)]

        return calls, any(text.dynamic for text in texts)

    def _expand_startup_files(
        self,
        name: str,
        startup: _ShellStartup,
        state: _ExpansionState,
    ) -> tuple[list[CommandCall], bool]:
        """The files a shell runs before its code that the line chooses, as `_list_startup_files` lists them; the
        user's own startup files stay out, as part of the computer rather than of the line. A missing file runs
        nothing; one the hook cannot read whole marks the shell."""
        files = _list_startup_files(name, startup, {**state.variables, **state.command_variables})
        codes = [(operand, self._read_code_text(operand, state, True)) for operand in files]
        calls: list[CommandCall] = []

        for _, code in codes:
            _check_code_source(code)
        for operand, code in codes:
            startup_state = state.enter(f"{STARTUP_ORIGIN_PREFIX}{operand.text}", f"startup:{operand.text}")
            texts = code.texts if code.source in EXPANDED_SOURCES else ()
            expand = functools.partial(self._expand_text, state=startup_state)

            calls.extend(self._expand_alternatives(texts, startup_state, expand))
        return calls, any(code.source not in READ_STARTUP_SOURCES for _, code in codes)

    def _expand_eval(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        text = " ".join(argument.text for argument in arguments[1:])
        child = state.enter(EVAL_NAME, f"eval:{state.depth}").with_input(state.command_input)
        calls = self._expand_text(text, child)
        is_unread = any(argument.dynamic for argument in arguments[1:])
        marker = [_mark_unread(self._make_call(arguments, assignments, state), True)] if is_unread else []

        state.take_folder(child)
        return [*marker, *calls]

    def _expand_source(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`source file words` runs the file with `$1`, `$2` standing for the words; without words it keeps the
        caller's. A `--` before the file only ends the options, in bash, zsh, sh, and ksh alike (checked 2026-12-02)."""
        call = self._make_call(arguments, assignments, state)
        place = 2 if len(arguments) > 2 and arguments[1].text == OPTION_END and not arguments[1].dynamic else 1
        script_state = (
            state.bind_positional(_list_words_after(arguments, place + 1)) if len(arguments) > place + 1 else state
        ).with_input(state.command_input)

        if len(arguments) > place:
            _check_script_word(arguments[place])
            file_calls, is_unread = self._expand_source_files(arguments[place], script_state)
        else:
            file_calls, is_unread = [], False
        state.take_folder(script_state)
        return [_mark_unread(call, is_unread), *file_calls]

    def _expand_source_files(self, operand: _Argument, state: _ExpansionState) -> tuple[list[CommandCall], bool]:
        """Each file `source` may read, from the state it starts in, leaving the state any of them leaves, and whether
        one of them holds code the hook cannot read."""
        start = state.take_snapshot()
        calls: list[CommandCall] = []
        reached: list[_ShellSnapshot] = []
        is_unread = False

        for file in self._list_source_files(operand, state):
            state.restore(start)
            read_file = functools.partial(self._expand_script_file, file, state, False)
            file_calls, source = self._read_returning(read_file, state)
            calls.extend(file_calls)
            is_unread = is_unread or source != _CodeSource.COMPLETE
            reached.append(state.take_snapshot())
        state.restore(functools.reduce(_ShellSnapshot.join, reached))
        return calls, is_unread

    def _expand_positional_change(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`shift` may run in a loop or behind a test, and zsh's `zparseopts -D` takes the options it reads out of the
        positional words, so after either the hook no longer knows what `$1` stands for."""
        call = self._make_call(arguments, assignments, state, stdin_texts)

        state.positional.forget()
        return [call]

    def _expand_option_parser(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """zsh's `zparseopts` changes the positional words with `-D` and sets the arrays its `-a`, `-A`, and specs
        name."""
        calls = self._expand_zsh_binder(arguments, assignments, stdin_texts, state)

        state.positional.forget()
        return calls

    def _expand_zsh_binder(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """zsh builtins that set a variable they are given by name to a value only the run knows: `zformat -f`,
        `zstyle -s`, `strftime -s`, `zparseopts`, and `vared` (checked in zsh 5.9, 2026-12-27), which can change what
        a program the line starts later runs, as Orca's launcher runs `ORCA_CLI_COMMAND` (follow-up of
        2026-12-17)."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        words = [DYNAMIC_PLACEHOLDER if argument.dynamic else argument.text for argument in arguments]
        names = [
            name if VARIABLE_NAME_PATTERN.fullmatch(name) else NAME_REFERENCE_KEY
            for name in _list_zsh_bound_names(words)
        ]

        for name in names:
            _give_unsure_value(name, state)
        self._note_shell_changes(names)
        return [call]

    def _expand_set(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`set -- words` and `set word` replace the positional words; `set -e` and `set -o name` leave them; zsh's
        `set -A name words` and `set +A name words` set the array they name instead, whose value is then known only
        when the line runs, and a name known only then may be any variable's. `set -o globsubst` makes later values
        globs whose qualifiers may run code only the run knows."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        options = read_set_options([argument.text for argument in arguments[1:]])

        if options.array_place is not None:
            _forget_set_array(arguments[options.array_place + 1], state)
        elif options.operand_start < len(arguments) - 1:
            state.positional.forget()
        return [_mark_unread(call, _may_turn_on_glob_subst(SET_NAME, arguments))]

    def _expand_trap(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`trap 'text' SIGNAL` runs the text when the signal comes or the shell exits: it is read now, as if a signal
        came at once, which the line may outlive, and again at the end of the line from every state it may find; `-`,
        an empty text, or a number resets the signals instead, and `-p` or `-l` only lists them. Options end at the
        first other word or `--`, so a text after `--` that starts with a dash is still the text (review of the plan,
        2026-12-01)."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        end = _find_options_end(arguments, frozenset())
        lists_only = any(TRAP_LIST_LETTERS.intersection(argument.text[1:]) for argument in arguments[1:end])
        operands = arguments[_skip_option_end(arguments, end) :]
        action = operands[0].text if len(operands) > 1 and not lists_only else ""
        key = (action, id(state))
        is_unread = len(operands) > 1 and operands[0].dynamic

        if action not in TRAP_RESET_WORDS and not action.isdigit():
            if key not in self._seen_traps:
                self._seen_traps[key] = state
                self._pending_traps.append(_PendingTrap(action, state, state.take_snapshot()))
            return [_mark_unread(call, is_unread), *self._expand_trap_action(action, state)]
        else:
            return [call]

    def _expand_trap_action(self, text: str, state: _ExpansionState) -> list[CommandCall]:
        """A trap runs in the shell it was set in, with words known only when the line runs, when a signal comes, which
        may be after any later command, as a background job's writes may be; the line goes on from the state it may
        leave or the one before it."""
        entry = state.take_snapshot()
        child = _forget_positional(state.enter(TRAP_NAME, f"trap:{state.depth}"))

        with self._background_jobs.enter():
            calls = self._expand_text(text, child)
        state.take_folder(child)
        state.restore(entry.join(state.take_snapshot()))
        return calls

    def _expand_declaration(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`local`, `typeset`, `declare`, `export`, and their kin set the variables they name: a value written out
        stays known unless an option such as `-i`, `-l`, or `-a` gives the name an attribute that changes how it
        reads, which keeps every later value known only when the line runs, and a name without one is empty
        afterwards, except for `export` and `readonly`; after `-n`, a name refers to another, through which any
        variable may change. In a function, `local` names, and `typeset` and `declare` ones without `-g`, get their
        values back when it returns; outside one, bash refuses `local` while zsh takes it, so its value is known
        only when the line runs. `-p` and `-f` only show or mark. bash reads a value as math when `declare`,
        `typeset`, or `local` gives `-i` or any declaration sets a variable that holds it, which `+i` takes away
        (checked in bash 3.2 and 5.2, 2026-12-01). zsh also does for `export` and `readonly` with `-i`, for `-F`,
        `-E`, `integer`, and `float`, and reads the value a name holds as math when a declaration gives it one of
        them; bash's `-F` only lists functions, so a name it is given with no value is read as zsh does. zsh's `+i`
        leaves `-F` and `-E` in place, so the hook keeps which of them a name holds, and an element a declaration
        assigns, as `typeset 'a[1]=...'`, is kept among its array's values, the array taking any attribute given
        (checked in bash 3.2 and zsh 5.9, 2026-12-05)."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        name = os.path.basename(arguments[0].text)
        words = [argument.text for argument in arguments[1:]]
        letters = _read_declaration_letters(words)
        removed = _read_declaration_letters(words, ATTRIBUTE_REMOVAL_PREFIX)
        given_math = _list_given_math_letters(name, words)
        options = [argument for argument in arguments[1:] if _is_shell_option(argument.text)]
        operands = [argument for argument in arguments[1:] if not _is_shell_option(argument.text)]
        local_names = state.local_names
        is_local = name in LOCAL_DECLARATION_NAMES and GLOBAL_DECLARATION_LETTER not in letters
        is_known_scope = local_names is not None or name != LOCAL_NAME
        attributed = not letters <= LITERAL_DECLARATION_LETTERS or name in NUMBER_DECLARATION_NAMES
        shapes_text = bool(letters & TEXT_SHAPE_DECLARATION_LETTERS) or any(map(_gives_text_shape, words))
        keeps_text = not attributed and is_known_scope
        changed = [] if letters & LISTING_DECLARATION_LETTERS else operands
        reread_calls = self._mark_unknown_values(options, state)

        if FUNCTION_DECLARATION_LETTER in letters and operands:
            self._marks_functions = True
        if (name == EXPORT_DECLARATION_NAME or EXPORT_DECLARATION_LETTER in letters) and changed:
            self._exports_names = True
        if changed and REFERENCE_DECLARATION_LETTER in letters:
            state.variables[NAME_REFERENCE_KEY] = _make_hidden_argument()
        for argument in changed:
            written_name, separator, value = argument.text.partition(ASSIGNMENT_SEPARATOR)
            variable = written_name.rstrip(APPEND_SUFFIX)
            target = _read_array_name(variable)
            is_name = VARIABLE_NAME_PATTERN.match(variable) is not None
            assigned = _split_assigned_argument(argument)[1] if separator else None
            is_append = written_name.endswith(APPEND_SUFFIX)
            math_letters = given_math | (_read_math_letters(state.variables.get(target)) - removed)

            if assigned is not None and math_letters:
                reread_calls.extend(self._expand_math([value], state, set()))
                reread_calls.extend(self._mark_unknown_values([assigned], state))
            elif given_math and is_name:
                reread_calls.extend(self._expand_math([variable], state, set()))
                reread_calls.extend(self._mark_unknown_rereads([variable], state))
            if variable == POSITIONAL_ARRAY_NAME:
                state.positional.forget()
            elif is_name:
                if is_local and local_names is not None:
                    local_names.add(variable)
                if attributed:
                    state.variables[variable] = _make_attributed_argument(math_letters, shapes_text)
                elif assigned is not None and keeps_text and not is_append:
                    state.assign(variable, assigned)
                elif assigned is not None or name not in VALUE_KEEPING_DECLARATIONS:
                    state.assign(variable, _make_declared_argument(assigned, is_append, variable, state))
            elif VARIABLE_NAME_PATTERN.match(target):
                if attributed:
                    held = state.variables.get(target)
                    attribute = _make_attributed_argument(math_letters, shapes_text)

                    state.variables[target] = _join_values(held, attribute)
                if assigned is not None:
                    _add_element_value(state, target, assigned)
                    state.assign(target, _make_unsure_argument(_read_variable(target, state), assigned))
        return [*reread_calls, call]

    def _expand_alias_definition(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A definition takes effect from the next line the shell reads, so a call later on the same line still runs
        what the name ran before (checked in bash 3.2 and zsh 5.9, 2026-12-01); the alias keeps that reading beside
        the new one, and may change how the shell reads later text. A word whose name only the run knows may define
        any alias, which runs code the hook cannot know (review of the code, 2026-12-03)."""
        call = self._make_call(arguments, assignments, state)
        hides_name = any(
            argument.dynamic and DYNAMIC_PLACEHOLDER in argument.text.partition(ALIAS_VALUE_SEPARATOR)[0]
            for argument in arguments[1:]
        )
        calls = [_mark_unread(call, hides_name)]

        self._grammar_changed = True
        for argument in arguments[1:]:
            name, separator, value = argument.text.partition(ALIAS_VALUE_SEPARATOR)

            if separator and not _is_option(argument.text):
                definition = UNKNOWN_ALIAS if argument.dynamic else value

                state.aliases[name] = tuple(dict.fromkeys([*state.aliases.get(name, (None,)), definition]))
                calls.extend(self._expand_text(value, state.enter(f"alias {name}", f"alias-definition:{name}")))
        return calls

    def _expand_cd(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """`cd`, `pushd`, and `popd` move the shell to the folder bash and zsh both reach, and leave it unknown where
        they differ or only the run knows it: a folder stack, the folder before (`-`, `~-`), zsh's two-word `cd`,
        which swaps a part of the folder's path, an option one shell lacks, a `HOME` the line sets, or a `CDPATH`
        either shell searches; zsh's `chdir`, which bash lacks, may leave the shell where it was (bash 3.2 and zsh
        5.9, 2026-12-23)."""
        name = os.path.basename(arguments[0].text)
        operands = _read_cd_operands(name, arguments[1:])
        call = self._make_call(arguments, assignments, state)
        origin = _read_folders(state)
        target = operands[0] if operands else _Argument(HOME_TILDE, False, False, HOME_TILDE)
        is_unsure = operands is None or len(operands) > 1 or name == POPD_NAME or (name == PUSHD_NAME and not operands)

        if (
            is_unsure
            or target.hides_folder
            or target.unsure_tilde
            or _is_unsure_cd_target(target.text, assignments, state)
        ):
            state.forget_folder()
        elif name == CHDIR_NAME:
            state.move_or_stay(target)
        elif target.dynamic:
            state.move_out_of_sight(target.text)
        else:
            state.move_into(_read_cd_folder(target))
            state.record_cd_outcomes(origin)
        self._keep_previous_folder(origin, state)
        return [call]

    def _keep_previous_folder(self, origin: _FolderPlace, state: _ExpansionState) -> None:
        """In the second reading of a line that names the folder before, a `cd`, `pushd`, `popd`, or `autocd` from a
        known folder keeps it as `$OLDPWD` and `~-`, as zsh, the tool shell, does when the move succeeds, which the
        first reading's unknown folder before does not show; a move from one of several folders leaves them unknown.
        The folder sits under a key of its own, apart from the variables the line sets (review of the plan,
        2026-12-27)."""
        cwd, candidates, _ = origin
        folder = _make_literal_argument(cwd) if cwd is not None and not candidates else None

        if self._follows_previous_folder:
            state.variables[_PREVIOUS_FOLDER_KEY] = folder or _make_hidden_argument()

    def _expand_git(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        call = self._make_call(arguments, assignments, state)
        git_command = parse_git_command(call.argv, state.cwd)
        alias_value = self._find_git_alias(arguments, git_command, state) if git_command else None

        if not git_command:
            return [call]
        elif alias_value is not None:
            return self._expand_git_alias(arguments, git_command, alias_value, assignments, stdin_texts, state) + [call]
        else:
            self._record_git_aliases(arguments, git_command)
            return [call] + self._expand_git_nested(git_command, state)

    def _record_git_aliases(self, arguments: list[_Argument], git_command: GitCommand) -> None:
        """Note the aliases a `git config` call in the line changes. Git reads an alias from several files in turn, and
        a change may go to another file, sit behind a test, or fail, so an alias the line changes stays known only when
        the line runs, and so does every alias after a change that may reach any of them: an editor, the alias
        section itself, an include, or a word only the run knows (review of the plan, 2026-12-01)."""
        is_config = git_command.subcommand == GIT_CONFIG_SUBCOMMAND
        changes = list_git_config_changes(git_command.arguments) if is_config else []
        names = [change.name.lower() if change.name else None for change in changes]
        hides_value = is_config and any(argument.dynamic for argument in arguments[git_command.subcommand_index + 1 :])
        hides_all = hides_value or any(_reaches_every_git_alias(name) for name in names)

        self._hides_all_git_aliases = self._hides_all_git_aliases or hides_all
        self._changed_git_aliases.update(
            name[len(GIT_ALIAS_SECTION) :] for name in names if name and name.startswith(GIT_ALIAS_SECTION)
        )

    def _expand_gh(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """gh expands an alias in its command word, as Git does in its subcommand."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        texts = [argument.text for argument in arguments]
        position = _find_gh_command_position(texts)
        candidates = sorted({reading[0] for reading in list_gh_command_readings(texts) if reading})
        found = [(index, self._find_gh_alias(arguments[index], state)) for index in candidates]
        aliases = [(index, value) for index, value in found if value is not None]

        if aliases:
            expanded = [
                expanded_call
                for index, value in aliases
                for expanded_call in self._expand_gh_alias(arguments, index, value, assignments, stdin_texts, state)
            ]

            return [*expanded, call]
        else:
            self._record_gh_alias(arguments[position:], stdin_texts)
            return [call]

    def _expand_gh_alias(
        self,
        arguments: list[_Argument],
        position: int,
        value: _Argument,
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A shell alias runs its text with `sh -c`, which gets the words after the alias's name as `$1`, `$2`; any
        other alias fills them into its text the way gh does."""
        name = arguments[position].text
        origin = f"gh alias {name}"
        active_name = f"{GH_ALIAS_PREFIX}{name}"

        if value.text.startswith(SHELL_ALIAS_MARK):
            words = _list_words_after(arguments, position + 1)
            shell_state = state.enter_process(origin, active_name).bind_positional(words)

            return self._expand_text(value.text[1:], shell_state)
        else:
            replaced = [*arguments[:position], *_fill_gh_alias(value, arguments[position + 1 :])]

            return self._expand_arguments(replaced, assignments, stdin_texts, state.enter(origin, active_name))

    def _find_gh_alias(self, name: _Argument, state: _ExpansionState) -> _Argument | None:
        """gh refuses an alias named like one of its commands, so a command's name needs no lookup."""
        is_candidate = (
            not name.dynamic
            and not _is_option(name.text)
            and name.text not in GH_BUILTIN_COMMANDS
            and f"{GH_ALIAS_PREFIX}{name.text}" not in state.active_names
        )

        if not is_candidate:
            return None
        elif name.text in self._gh_aliases:
            return self._gh_aliases[name.text]
        else:
            return _make_configured_argument(self._read_gh_alias(name.text))

    def _record_gh_alias(self, command_words: list[_Argument], stdin_texts: list[_Argument]) -> None:
        """Keep an alias `gh alias set` defines in the line; one whose text is known only when it runs expands to
        words known only then."""
        words = command_words[2:]
        positionals = [word for word in words if not _is_option(word.text)]
        is_definition = [word.text for word in command_words[:2]] == [GH_ALIAS_COMMAND, GH_ALIAS_SET]

        if is_definition and len(positionals) >= 2 and not positionals[0].dynamic:
            is_shell = any(word.text in GH_ALIAS_SHELL_OPTIONS for word in words)

            self._gh_aliases[positionals[0].text] = _read_gh_alias_definition(positionals[1], stdin_texts, is_shell)

    def _expand_git_alias(
        self,
        arguments: list[_Argument],
        git_command: GitCommand,
        value: _Argument,
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = git_command.subcommand
        origin = f"git alias {name}"
        active_name = f"{GIT_ALIAS_PREFIX}{name}"

        if value.text.startswith(SHELL_ALIAS_MARK):
            words = _list_words_after(arguments, git_command.subcommand_index + 1)
            shell_state = state.enter_process(origin, active_name).bind_positional(words)

            return self._expand_text(f'{value.text[1:]} "$@"', shell_state)
        else:
            index = git_command.subcommand_index
            replaced = [*arguments[:index], *_make_split_arguments(value.text, value.dynamic), *arguments[index + 1 :]]

            return self._expand_arguments(replaced, assignments, stdin_texts, state.enter(origin, active_name))

    def _expand_git_nested(self, git_command: GitCommand, state: _ExpansionState) -> list[CommandCall]:
        arguments = git_command.arguments
        child = dataclasses.replace(
            state,
            cwd=git_command.work_dir,
            cwd_guesses=() if git_command.work_dir else state.guess_folders(git_command.work_dir_text),
        )

        if git_command.subcommand == "submodule" and "foreach" in arguments:
            command_words = arguments[arguments.index("foreach") + 1:]
            rest = [argument for argument in command_words if argument not in GIT_SUBMODULE_FOREACH_OPTIONS]
            nested = dataclasses.replace(
                child.enter("git submodule foreach", f"git-nested:{state.depth}"),
                last_part_in_subshell=True,
            )

            return self._expand_text(" ".join(rest), nested)
        elif git_command.subcommand == "rebase":
            texts = find_option_values(arguments, GIT_REBASE_EXEC_OPTIONS)
            nested = dataclasses.replace(
                child.enter("git rebase --exec", f"git-nested:{state.depth}"),
                last_part_in_subshell=True,
            )

            return [call for text in texts for call in self._expand_text(text, nested)]
        elif git_command.subcommand == "bisect" and arguments[:1] == ["run"]:
            nested_arguments = [_Argument(argument, False, False, argument) for argument in arguments[1:]]
            nested = child.enter("git bisect run", f"git-nested:{state.depth}")
            return self._expand_arguments(nested_arguments, [], [], nested, False)
        else:
            return []

    def _expand_script_file(
        self,
        operand: _Argument,
        state: _ExpansionState,
        executed_directly: bool,
    ) -> tuple[list[CommandCall], _CodeSource]:
        """A file run directly runs in the shell its first line names, sh when it names none, and a first line naming
        another program makes it that program's file; a sourced one, or one a shell is given, runs in that shell. Says
        how much of the code the line shows, so the caller marks a run of code it cannot read. A credential file is not
        followed, since its values would reach the calls a hook shows (plan-secret-mask-v2, 2026-12-01)."""
        code = self._read_code_text(operand, state, True)
        full_path = join_directory(state.cwd, operand.text)
        shell_texts = [
            text
            for text in code.texts
            if not (executed_directly and text.startswith(SHEBANG) and not _has_shell_shebang(text))
        ]

        def expand_shell_text(text: str) -> list[CommandCall]:
            entered = state.enter(f"{SCRIPT_ORIGIN_PREFIX}{operand.text}", f"script:{full_path}")
            script_state = _enter_script_shell(entered, text) if executed_directly else entered
            calls = self._expand_text(text, script_state)

            state.take_folder(script_state)
            return calls

        if code.source == _CodeSource.CREDENTIAL:
            raise SecretCodeError(_CREDENTIAL_FILE_MESSAGE)
        elif code.source in EXPANDED_SOURCES:
            source = _CodeSource.COMPLETE if shell_texts else _CodeSource.PROGRAM

            return self._expand_alternatives(shell_texts, state, expand_shell_text), source
        else:
            return [], code.source

    def _read_stdin(self, command: SimpleCommand, state: _ExpansionState) -> _CommandStdin:
        own_input = self._read_own_input(command, state)
        texts = own_input if own_input is not None else self._read_inherited_input(state)

        return _CommandStdin(own_input, texts)

    def _read_own_input(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument] | None:
        """The input a command gives itself: the last redirection of descriptor 0, since each replaces the one before
        it, else what a pipe sends, unless the pipe feeds a compound command the command opens, which then reads it
        for all its commands; None for neither."""
        redirected = self._read_redirected_input(command, state)

        if redirected is not None:
            return redirected
        elif command.piped_from is not None and id(command) not in self._overridden_pipes:
            return self._read_command_output(command.piped_from, state)
        else:
            return None

    def _read_inherited_input(self, state: _ExpansionState) -> list[_Argument]:
        """The input of the shell a command runs in: the one `exec` gave it, else the input of the process or the
        compound command it runs in, which is empty for the line itself, as the tools give a command none (review of
        the plan, 2026-12-01)."""
        return list(state.read_input())

    def _read_redirected_input(
        self,
        owner: SimpleCommand | _FunctionDefinition,
        state: _ExpansionState,
    ) -> list[_Argument] | None:
        """The input the redirections of a command, or of a function definition, give it, None for none."""
        bodies = iter(owner.heredocs)
        inputs = [
            (redirection, next(bodies, None) if redirection.operator in HEREDOC_OPERATORS else None)
            for redirection in owner.redirections
            if redirection.operator in STANDARD_INPUT_OPERATORS
        ]
        standard = [
            (redirection, body) for redirection, body in inputs if redirection.descriptor in STANDARD_INPUT_DESCRIPTORS
        ]

        return self._read_redirection_input(*standard[-1], state) if standard else None

    def _read_redirection_input(
        self,
        redirection: _FileRedirection,
        body: Word | None,
        state: _ExpansionState,
    ) -> list[_Argument]:
        """A here-document or here-string as the shell expands it, each text a file may hold as the line leaves it,
        nothing from a closed descriptor, and text known only when the line runs from any other descriptor."""
        if redirection.operator in HEREDOC_OPERATORS:
            return [self._resolve_heredoc(body, state) if body is not None else _make_unknown_text()]
        elif redirection.operator == HERE_STRING_OPERATOR:
            return [self._resolve_word(redirection.target, state)]
        elif redirection.operator == INPUT_DUPLICATION_OPERATOR and redirection.target.text == CLOSED_DESCRIPTOR_TARGET:
            return [_make_literal_text("")]
        elif redirection.operator == INPUT_DUPLICATION_OPERATOR:
            return [_make_unknown_text()]
        else:
            return self._read_code_file(self._resolve_word(redirection.target, state), state)

    def _resolve_heredoc(self, word: Word, state: _ExpansionState) -> _Argument:
        """A here-document whose delimiter is quoted stays as written; any other expands variables and commands as
        double quotes do, though a double quote in it stays as written, and a `${name:=value}` in it sets the name as
        the shell does while it reads the text (review of the code, 2026-12-17)."""
        if word.quoted:
            return _Argument(word.text, True, False, "")
        else:
            marked, parameters = _Lexer(_escape_heredoc_quotes(word.text)).read_marked_text()
            resolved = self._resolve_word(Word(marked, True, ""), state)
            approximates = resolved.approximate or any(mark in word.text for mark in _HEREDOC_EXPANSION_MARKS)

            for parameter in parameters:
                self._note_shell_changes(_assign_by_parameter(parameter, state))
            return dataclasses.replace(resolved, approximate=approximates)

    def _read_command_output(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        """Each text echo, printf, or cat may print, the text being known only when the line runs for an output the
        hook cannot work out: an escape or format it does not follow, a file it cannot read whole, or any other
        program's output (review of the plan, 2026-12-01). echo and printf output and a file's text count as only close
        to what a program reading them gets, as `CommandCall.approximates_stdin` describes. The program follows the
        reserved words, `coproc` among them, which in zsh runs the whole pipe it starts, so the next part still reads
        this output (checked in zsh 5.9, 2026-12-02)."""
        words = command.words[_count_reserved_words(command.words) :]
        arguments = [self._resolve_word(word, state) for word in words]
        name = os.path.basename(arguments[0].text) if arguments else ""

        if arguments and self._is_redefined_program(arguments[0].text, state):
            return [_make_unknown_text()]
        elif name == ECHO_PROGRAM:
            return [dataclasses.replace(_read_echo_output(arguments[1:]), approximate=True)]
        elif name == PRINTF_PROGRAM:
            return [dataclasses.replace(_read_printf_output(arguments[1:]), approximate=True)]
        elif name in PIPE_FILE_COMMANDS:
            return self._read_cat_output(command, arguments[1:], state)
        else:
            return [_make_unknown_text()]

    def _read_cat_output(
        self,
        command: SimpleCommand,
        arguments: list[_Argument],
        state: _ExpansionState,
    ) -> list[_Argument]:
        """cat copies its files, or its input with none or for `-`; an option other than unbuffered or squeezing blank
        lines changes the text in ways the hook does not follow, and so does a copy past the reading limit."""
        options = [argument for argument in arguments if _is_option(argument.text) and argument.text != OPTION_END]
        operands = [argument for argument in arguments if argument not in options and argument.text != OPTION_END]
        outputs, hides_credential = self._read_cat_texts(command, operands, state)

        if any(option.dynamic or option.text not in CAT_PLAIN_OPTIONS for option in options) or outputs is None:
            return [_Argument("", False, True, "", hides_credential=hides_credential)]
        elif operands:
            return outputs
        else:
            return self._read_stdin(command, state).texts or [_make_literal_text("")]

    def _read_cat_texts(
        self,
        command: SimpleCommand,
        operands: list[_Argument],
        state: _ExpansionState,
    ) -> tuple[list[_Argument] | None, bool]:
        """Each text cat may print, its files read in turn until they pass the reading limit, None past it or past
        `MAX_FILE_CONTENTS` texts: the hook cannot read that much as code anyway, and keeping it all cost hundreds of
        megabytes on a cat of many transcripts (replay, 2026-12-01). Each file is still judged on its own, keeping no
        text past the limit, so whether any of them is a credential file stays known however the output reads (replay
        of the bypass guard, 2026-12-01)."""
        choices: list[list[_Argument]] = []
        size = 0
        hides_credential = False

        for operand in operands:
            texts = (
                self._read_stdin(command, state).texts
                if operand.text == STANDARD_INPUT_OPERAND
                else self._read_code_file(operand, state)
            ) or [_make_literal_text("")]

            hides_credential = hides_credential or any(text.hides_credential for text in texts)
            if size < MAX_SCRIPT_BYTES:
                choices.append(texts)
                size += max(len(text.text) for text in texts)
        outputs = [
            _join_texts(combination)
            for combination in itertools.islice(itertools.product(*choices), MAX_FILE_CONTENTS + 1)
        ]

        return (outputs if size < MAX_SCRIPT_BYTES and len(outputs) <= MAX_FILE_CONTENTS else None), hides_credential

    def _read_code_file(self, operand: _Argument, state: _ExpansionState) -> list[_Argument]:
        """Each text a file may hold as input; a credential file's stays unread, marked so that no shell runs it
        (plan-secret-mask-v2, 2026-12-01)."""
        code = self._read_code_text(operand, state, False)
        is_unknown = code.source != _CodeSource.COMPLETE

        if code.source == _CodeSource.CREDENTIAL:
            return [_Argument("", False, True, "", hides_credential=True)]
        else:
            return [_Argument(text, False, is_unknown, "", approximate=True) for text in code.texts or ("",)]

    def _read_code_text(self, operand: _Argument, state: _ExpansionState, runs_code: bool) -> _CodeText:
        """Each text a file may hold when the line runs it, as the commands before leave it, a write that may sit
        behind a test leaving what it held before too; nothing known when the line wrote it with text the hook cannot
        know, wrote a file only the run names, or the path depends on the run (review of the plan, 2026-12-01); a
        credential file stays one whatever the line wrote to it. `runs_code` is false for a file read as input,
        whose reader decides whether it runs it."""
        path = None if operand.dynamic else join_directory(state.cwd, operand.text)

        if path is None:
            return _CodeText((), _CodeSource.UNKNOWN)
        else:
            return self._read_code_path(path, state, runs_code)

    def _read_code_path(self, path: str, state: _ExpansionState, runs_code: bool) -> _CodeText:
        disk = self._read_disk_code(path)
        key = os.path.realpath(path)
        contents = _find_file_contents(state.files, key)
        texts = _list_file_texts(contents, disk)

        self._note_concurrent_read(key, runs_code)
        if disk.source == _CodeSource.CREDENTIAL:
            return disk
        elif self._may_hold_unknown_write(path):
            return _CodeText((), _CodeSource.UNKNOWN)
        elif contents == UNWRITTEN_FILE_CONTENTS:
            return disk
        elif texts is None:
            return _CodeText((), _CodeSource.UNKNOWN)
        else:
            return _CodeText(tuple(texts), _CodeSource.COMPLETE)

    def _may_hold_unknown_write(self, path: str) -> bool:
        """Whether a write to a file only the run names may have reached this one: any file once such a write's name
        ends in a part the run fills in, else a file whose name, or the name of a folder above it, ends as that
        write's does, since a copy into a folder the run names fills the files in it (review of the plan,
        2026-12-01)."""
        names = {*_list_path_names(path), *_list_path_names(os.path.realpath(path))}

        return any(name.endswith(ending) for ending in self._unknown_write_endings for name in names)

    def _read_disk_code(self, path: str) -> _CodeText:
        """A file's text now: a credential file by the secret read guard's judgment of its place, name, and the text
        read here, missing when no file is there, a program when it holds a null byte, cut short at the reading limit,
        and unknown for anything else the hook cannot read, a device or a pipe included, which reading could block
        on."""
        is_device = path.startswith(DEVICE_FOLDER) and path != NULL_DEVICE
        is_special = (
            path != NULL_DEVICE and os.path.exists(path) and not os.path.isfile(path) and not os.path.isdir(path)
        )
        content = None if is_device or is_special else self._read_text_file(path)

        if content is None and (is_device or is_special or os.path.isfile(path)):
            return _CodeText((), _CodeSource.UNKNOWN)
        elif _is_credential_file(path, content or ""):
            return _CodeText((), _CodeSource.CREDENTIAL)
        elif content is None:
            return _CodeText((), _CodeSource.MISSING)
        elif NULL_CHARACTER in content:
            return _CodeText((), _CodeSource.PROGRAM)
        elif len(content.encode(TEXT_ENCODING, errors=REPLACE_ERRORS)) >= MAX_SCRIPT_BYTES:
            return _CodeText((content,), _CodeSource.CUT_SHORT)
        else:
            return _CodeText((content,), _CodeSource.COMPLETE)

    def _find_git_alias(
        self,
        arguments: list[_Argument],
        git_command: GitCommand,
        state: _ExpansionState,
    ) -> _Argument | None:
        """An alias `-c` sets is known only when it runs if any word before the subcommand is, and so is any alias
        when such a word may name the repository or a setting, as `git -C "$REPO" zz` or `git -c "$(...)" zz`, or when
        the line runs it in a folder only the run decides, whose repository may set its own, rather than read from the
        checking process's own folder (review of the code, 2026-11-30)."""
        name = git_command.subcommand
        configured = git_command.config_values.get(f"{GIT_ALIAS_SECTION}{name.lower()}")
        is_candidate = name not in GIT_BUILTIN_COMMANDS and f"{GIT_ALIAS_PREFIX}{name}" not in state.active_names
        hides_options = any(argument.dynamic for argument in arguments[: git_command.subcommand_index])

        if not is_candidate:
            return None
        elif configured is not None:
            return _Argument(configured, False, hides_options, configured)
        elif (
            hides_options
            or self._hides_all_git_aliases
            or name.lower() in self._changed_git_aliases
            or git_command.work_dir is None
            or _moves_git_settings(git_command, state)
            or self._writes_git_settings(git_command.work_dir, state)
        ):
            return _make_hidden_argument()
        else:
            return self._look_up_git_alias(git_command.work_dir, name)

    def _look_up_git_alias(self, work_dir: str, name: str) -> _Argument | None:
        """An alias Git could not be asked about is known only when the line runs, not taken for no alias."""
        try:
            return _make_configured_argument(self._read_git_alias(work_dir, name))
        except GitAliasLookupError:
            return _make_hidden_argument()

    def _writes_git_settings(self, work_dir: str, state: _ExpansionState) -> bool:
        """Whether the line wrote a file Git reads the folder's settings from, so an alias there is known only when
        the line runs (plan-parser-gaps 7, 2026-12-02); Git lists those files once per folder, once the line wrote or
        runs Git in a pipe or a background job, which may read them after a later write (review of the code,
        2026-12-03), and files it cannot list count as written."""
        writes = bool(self._unknown_write_endings) or any(
            contents != UNWRITTEN_FILE_CONTENTS for contents in state.files.values()
        )
        runs_beside = self._background_jobs.is_inside() or self._pipes.is_inside()

        if writes or runs_beside:
            files = self._read_git_settings_files(work_dir)

            for path in files or []:
                self._note_concurrent_read(os.path.realpath(path), True)
            return files is None or any(self._is_line_written(path, state) for path in files)
        else:
            return False

    def _read_git_settings_files(self, work_dir: str) -> Sequence[str] | None:
        if work_dir not in self._git_settings_files:
            self._git_settings_files[work_dir] = self._list_git_settings(work_dir)
        return self._git_settings_files[work_dir]

    def _keep_array_values(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """Keep the values `name=(...)` gives, as math that reads an element runs the substitutions its value hides,
        as with `a[0]=...` (review of the plan, 2026-12-01); bash reads each value it gives an array declared with
        `-i` as math as it assigns it (plan-parser-gaps 9, 2026-12-02)."""
        calls: list[CommandCall] = []

        for array, words, appends in command.array_values:
            subscripts = [subscript for word in words for subscript in _find_value_subscripts(word)]
            values = [self._resolve_word(word, state) for word in words]
            own = state.variables.get(array)

            calls.extend(self._expand_math(subscripts, state, set()))
            if state.reads_math(array):
                texts = _list_all_value_texts(values)

                calls.extend(self._expand_math(texts, state, set()))
                calls.extend(self._mark_unknown_values(values, state))
            for value in values:
                _add_element_value(state, array, value)
            if own is not None and not appends:
                state.variables[array] = _give_word_texts(own, values)
        return calls

    def _expand_value_reads(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """The commands a command's own math and zsh's `${(e)name}` run as it reads them. The shell ran the
        substitutions written in that math already, so only the values of the names it reads are read again; a
        `${name:=value}` there sets the name before the math reads it (review of the code, 2026-12-17)."""
        names = [name for text in command.math_texts for name in _list_math_names(text)]
        values = [text for name in dict.fromkeys(names) for text in _list_reread_texts(name, state)]
        unknown_calls = self._mark_unknown_rereads([*names, *command.reexpanded_names], state)
        math_calls = self._expand_math(values, state, set(names))
        assigned = [name for text in command.math_texts for name in _list_math_assigned_names(text)]
        touched = [name for text in command.math_texts for name in _list_math_touched_names(text)]

        self._record_math_assignments(assigned, touched, state)
        for parameter in [parameter for text in command.math_texts for parameter in _list_parameter_texts(text)]:
            self._note_shell_changes(_assign_by_parameter(parameter, state))
        return [*unknown_calls, *math_calls, *self._expand_reexpansions(command.reexpanded_names, state)]

    def _expand_math(self, texts: list[str], state: _ExpansionState, read_names: set[str]) -> list[CommandCall]:
        """The commands math runs as the shell reads it: bash expands each array subscript in it, running the
        substitutions there, and reads the value of each name in it as math in turn, while a substitution outside a
        subscript stays text, so `x='a[$(cmd)]'; : $((x))` runs `cmd` and `x='$(cmd)'; : $((x))` does not (checked
        in bash 3.2 and 5.2 and zsh 5.9, 2026-12-01). Each name's values are read once, in each text the line may give
        them, and every text counts against the expansion limit. A name the math sets may still hold its earlier
        value, where the line skips the assignment or only one shell reads the value as math, as zsh reads a value
        `-F` gives and bash does not (review of the code, 2026-12-05)."""
        calls: list[CommandCall] = []
        pending = list(texts)
        assigned: list[str] = []
        touched: list[str] = []

        while pending:
            text = pending.pop()

            self._expanded_count += 1
            self._check_expansion_budget()
            calls.extend(self._expand_subscripts(text, state))
            assigned.extend(_list_math_assigned_names(text))
            touched.extend(_list_math_touched_names(text))
            for name in _list_math_names(text):
                if name not in read_names:
                    pending.extend(_list_reread_texts(name, state))
                    calls.extend(self._mark_unknown_rereads([name], state))
                read_names.add(name)
        self._record_math_assignments(assigned, touched, state)
        return calls

    def _record_math_assignments(self, assigned: list[str], touched: list[str], state: _ExpansionState) -> None:
        _assign_math_numbers([*assigned, *touched], state)
        self._note_shell_changes(assigned)

    def _mark_unknown_rereads(self, names: list[str], state: _ExpansionState) -> list[CommandCall]:
        """A command that reads the value of a name again as math runs code the hook cannot know when the value may
        hold text the hook cannot know (plan-parser-gaps 8, 2026-12-02)."""
        values = [value for name in dict.fromkeys(names) for value in _list_held_values(name, state)]

        return self._mark_unknown_values(values, state)

    def _mark_unknown_values(self, values: list[_Argument], state: _ExpansionState) -> list[CommandCall]:
        """The running command, marked as running code the hook cannot know, when the shell reads again a value that
        may hold text the hook cannot know."""
        if self._running_commands:
            _, arguments, running_state = self._running_commands[-1]
        else:
            arguments, running_state = [], state
        if any(_holds_unknown_text(value) for value in values):
            call = self._make_call(arguments, [], running_state)

            return [dataclasses.replace(call, runs_unread_code=True, rereads_unknown_value=True)]
        else:
            return []

    def _expand_subscripts(self, text: str, state: _ExpansionState) -> list[CommandCall]:
        return [
            call
            for subscript in _find_subscripts(text)
            if _has_expansion(subscript)
            for call in self._expand_rerun_substitutions(subscript, state)
        ]

    def _expand_reexpansions(self, names: list[str], state: _ExpansionState) -> list[CommandCall]:
        """zsh's `${(e)name}` runs every substitution in the value once more, and `${(Qe)name}` first takes one
        level of quotes away, so a quoted `\\$(cmd)` runs too (checked in zsh 5.9, 2026-12-01); each value is read
        both as written and with that level taken away."""
        return [
            call
            for name in dict.fromkeys(names)
            for value_text in _list_reread_texts(name, state)
            for text in dict.fromkeys([value_text, _remove_quote_level(value_text)])
            if _has_expansion(text)
            for call in self._expand_rerun_substitutions(text, state)
        ]

    def _assign_variable(self, name: str, value: _Argument, state: _ExpansionState) -> list[CommandCall]:
        """Assign a value, which the shell reads as math first when the variable holds `-i`, or zsh's `-F` or `-E`
        (checked in bash 3.2, 2026-12-01, and zsh 5.9, 2026-12-05). The value of `name=(...)` stands for the array's
        words, which `_keep_array_values` reads one by one, so only another value is marked when it may hold text
        the hook cannot know."""
        reads_math = state.reads_math(name)
        number_texts = _list_value_texts(value) if reads_math else []
        checks_value = reads_math and value.count_known and name not in self._list_array_assignments()
        unknown_calls = self._mark_unknown_values([value], state) if checks_value else []
        calls = [*self._expand_math(number_texts, state, set()), *unknown_calls]

        state.assign(name, value)
        return calls

    def _list_array_assignments(self) -> set[str]:
        command = self._read_running_command()

        return {array for array, _, _ in command.array_values} if command is not None else set()

    def _read_running_command(self) -> SimpleCommand | None:
        return self._running_commands[-1][0] if self._running_commands else None

    def _read_running_words(self) -> list[Word]:
        """The words of the running command as the line writes them, before the expander resolves them."""
        command = self._read_running_command()

        return command.words if command is not None else []

    def _expand_element_assignments(self, arguments: list[_Argument], state: _ExpansionState) -> list[CommandCall]:
        """The leading words that assign array elements, as `a[x]=1 b[y]=2`, each in turn: bash expands the
        subscript and reads it as math, reads a value given to an array declared with `-i` as math too, and keeps
        the value, which later math reads through the array's name (checked in bash 3.2 and 5.2, 2026-12-01)."""
        calls: list[CommandCall] = []
        given = dict(state.command_variables)

        for argument in itertools.takewhile(_is_leading_assignment, arguments):
            element = _split_element_assignment(argument.text)

            if element is None:
                name, value = _split_assigned_argument(argument)
                given[name] = value
            else:
                calls.extend(self._expand_element_assignment(element, argument.texts_known, given, state))
        return calls

    def _expand_element_assignment(
        self,
        element: tuple[str, str, str],
        texts_known: bool,
        given: dict[str, _Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """One element assignment, whose subscript reads the values the words before it gave, as `x=... a[x]=1` does
        (plan-parser-gaps 10, 2026-12-02)."""
        array, subscript, text = element
        value = _Argument(text, False, DYNAMIC_PLACEHOLDER in text, text, texts_known=texts_known)
        reads_math = state.reads_math(array)
        read = [given[name] for name in _list_math_names(subscript) if name in given]
        number_texts = _list_value_texts(value) if reads_math else []
        read_texts = _list_all_value_texts(read)
        held_texts = _list_reread_texts(array, state)
        calls = self._expand_math([f"{array}[{subscript}]", *read_texts, *held_texts], state, {array})

        calls.extend(self._mark_unknown_values([*read, *([value] if reads_math else [])], state))
        _add_element_value(state, array, value)
        return [*calls, *self._expand_math(number_texts, state, set())]

    def _expand_rerun_substitutions(self, text: str, state: _ExpansionState) -> list[CommandCall]:
        """Run the substitutions a text holds as the shell runs them when it reads the text again, each in a subshell,
        by both shells' rules where those find different ones, then the math they read."""
        commands, bash_commands = _read_both_ways(text, read=_Lexer.scan_substitutions)
        entry = state.take_snapshot()
        calls = self._expand_readings(commands, bash_commands, state.enter(REREAD_ORIGIN, f"reread:{state.depth}"))

        state.leave_subshell(entry)
        return calls

    def _resolve_word(self, word: Word, state: _ExpansionState) -> _Argument:
        word, hides_folder = _hide_tilde_folders(word, state)
        text = self._substitute_variables(self._settle_deferred_parts(word, state), state, False)
        argument = _make_resolved_argument(text, word.quoted, word.unquoted_prefix)
        quotes_tilde, unsure_tilde = _read_leading_tilde(word, argument.text)

        return dataclasses.replace(
            argument,
            assigns_element=word.assigns_element,
            hides_folder=hides_folder,
            quotes_tilde=quotes_tilde,
            unsure_tilde=unsure_tilde,
        )

    def _resolve_fields(self, word: Word, state: _ExpansionState) -> list[_Argument]:
        """The words a command word becomes: bash and sh split an unquoted variable's value at blanks and drop an
        unquoted word that comes out empty, but leave an assignment whole. zsh splits neither, so the hook reads the
        split, which only adds words a zsh line would fail on."""
        if word.names_program:
            named = self._resolve_word(dataclasses.replace(word, names_program=False), state)

            return [self._find_program_path(named, state)]
        elif ASSIGNMENT_PATTERN.match(word.unquoted_prefix) or word.assigns_element:
            return [self._resolve_word(word, state)]
        else:
            word, hides_folder = _hide_tilde_folders(word, state)
            substituted = self._substitute_variables(self._settle_deferred_parts(word, state), state, True)
            fields = [part for part in substituted.split(FIELD_BREAK) if _holds_field(part)]
            split_apart = len(fields) > 1 and SPLIT_VARIABLE_MARK in word.text
            resolved = [
                _make_resolved_argument(part, word.quoted, word.unquoted_prefix if index == 0 else "")
                for index, part in enumerate(fields)
            ]
            quotes_tilde, unsure_tilde = _read_leading_tilde(word, resolved[0].text) if resolved else (False, False)
            arguments = [
                dataclasses.replace(
                    argument,
                    split_apart=split_apart,
                    hides_folder=hides_folder and index == 0,
                    quotes_tilde=quotes_tilde and index == 0,
                    unsure_tilde=unsure_tilde and index == 0,
                )
                for index, argument in enumerate(resolved)
            ]

            if word.open_count or OPEN_COUNT_MARK in substituted:
                return [_mark_count_unknown(argument) for argument in arguments] or [_make_open_argument()]
            elif arguments or not word.quoted or _is_empty_list(substituted):
                return self._mark_literal_text(word, arguments, state)
            else:
                return [_make_resolved_argument("", True, "")]

    def _mark_literal_text(self, word: Word, arguments: list[_Argument], state: _ExpansionState) -> list[_Argument]:
        if len(arguments) == 1 and arguments[0].dynamic and self._is_literal_text_word(word, state):
            return [dataclasses.replace(arguments[0], literal_text=True)]
        else:
            return arguments

    def _is_literal_text_word(self, word: Word, state: _ExpansionState) -> bool:
        """Whether every part of a word known only when the line runs is the text of a quoted here-document a lone
        `cat` prints in `$(…)` (`_prints_literal_text`), with no variable or other substitution beside them, so its
        text is the line's own. The verdict reads the word's parts, never a mark in its text, which an ANSI-C quote
        could forge (review of the plan, 2026-12-23)."""
        pieces = word.text.split(DEFERRED_PART)
        counts_match = len(pieces) == len(word.deferred_parts) + 1
        is_plain_rest = MARK_CHARACTER_PATTERN.search("".join(pieces)) is None

        return (
            bool(word.deferred_parts)
            and counts_match
            and is_plain_rest
            and not word.open_count
            and all(self._prints_literal_text(part, state) for part in word.deferred_parts)
        )

    def _prints_literal_text(self, part: _DeferredPart, state: _ExpansionState) -> bool:
        """Whether a substitution prints only text the line writes: `$(…)`, not backticks, running a lone `cat` the
        line and the user's settings leave as the program on disk, whose only input and redirection is one
        here-document (`_feeds_literal_heredoc`)."""
        is_readable = not (part.from_backticks or self._grammar_changed or _has_relative_search_folder(state))
        pipe = _read_one_pipe(part.commands) if is_readable else []
        program = self._read_part_program(pipe[0], state) if len(pipe) == 1 else None

        return program == (LITERAL_TEXT_PROGRAM, []) and _feeds_literal_heredoc(pipe[0])

    def _settle_deferred_parts(self, word: Word, state: _ExpansionState) -> str:
        """The word's text with each part the lexer left to the expander marked a number when it is one and unknown
        otherwise; a text whose marks no longer match its parts, as after a rewrite, leaves every part unknown. A part
        that assigns, as `${name:=value}` does, sets its name as the shell does while it reads the word."""
        pieces = word.text.split(DEFERRED_PART)
        counts_match = len(pieces) == len(word.deferred_parts) + 1
        marks = [
            self._mark_deferred_part(word.deferred_parts[index], state) if counts_match else UNKNOWN_MARK
            for index in range(len(pieces) - 1)
        ]

        for part in word.deferred_parts:
            self._note_shell_changes(_assign_by_parameter(part.parameter, state))
        return pieces[0] + "".join(mark + piece for mark, piece in zip(marks, pieces[1:]))

    def _mark_deferred_part(self, part: _DeferredPart, state: _ExpansionState) -> str:
        if part.commands:
            return NUMBER_PART if self._prints_numbers(part.commands, state) else UNKNOWN_MARK
        else:
            return _mark_parameter(part.parameter, state)

    def _prints_numbers(self, commands: tuple[SimpleCommand, ...], state: _ExpansionState) -> bool:
        """Whether a substitution prints only numbers: one pipe, in a substitution that defines no function, whose last
        part runs a program `_prints_numbers_alone` accepts. A program that passes on or picks from what it reads,
        such as `head`, `cut`, `tr`, `sed`, or `awk`, never counts, since each reads its options and operands its own
        way on each computer; leaving them out refused no more lines of a week's commands (outside review, 2026-12-05;
        plan-parser-math-values, 2026-12-06)."""
        pipe = _read_one_pipe(commands)
        program = self._read_part_program(pipe[-1], state) if pipe else None

        return program is not None and _prints_numbers_alone(*program)

    def _read_part_program(self, part: SimpleCommand, state: _ExpansionState) -> tuple[str, list[_Argument]] | None:
        """The program a part of a pipe runs and its words, when they can be read: a name or a file in a system
        folder the line does not redefine, after settings of the locale only, writing its output to the pipe; None
        otherwise."""
        arguments = [argument for word in part.words for argument in self._resolve_part_word(word, state)]
        settings = list(itertools.takewhile(_is_leading_assignment, arguments))
        program = arguments[len(settings) :]
        written = program[0].text if program else ""
        name = os.path.basename(written) if os.path.dirname(written) in SYSTEM_PROGRAM_FOLDERS else written
        sets_locale_only = all(LOCALE_SETTING_PATTERN.match(setting.text) for setting in settings)
        is_plain = bool(program) and not program[0].dynamic and PATH_SEPARATOR not in name and sets_locale_only
        is_redefined = self._is_redefined_program(written, state)
        is_readable = is_plain and not part.in_background and not _changes_output(part) and not is_redefined

        if is_readable:
            return name, program[1:]
        else:
            return None

    def _resolve_part_word(self, word: Word, state: _ExpansionState) -> list[_Argument]:
        """A word of a part of a pipe as `_prints_numbers_alone` reads it. A variable whose every value is one of
        texts the line gives, none of which starts with `-` or holds a blank or a glob, stands for an operand: one word
        when quoted, and at most one when not, which an empty value removes, so it never takes an option's place."""
        fields = self._resolve_fields(word, state)
        reference = SINGLE_VARIABLE_PATTERN.fullmatch(word.text)
        texts = _list_reference_texts(reference.group("name"), state) if reference is not None else None
        is_plain = texts is not None and all(map(_is_plain_operand, texts))
        is_resolved = len(fields) == 1 and not fields[0].dynamic and fields[0].count_known

        if reference is None or is_resolved or not is_plain:
            return fields
        else:
            quoted = reference.group("mark") == VARIABLE_MARK
            stand_in = _Argument(PLAIN_OPERAND_STAND_IN, quoted, True, PLAIN_OPERAND_STAND_IN, count_known=quoted)

            return [stand_in]

    def _substitute_variables(self, text: str, state: _ExpansionState, splits: bool) -> str:
        """The text with each variable's value in place and its parts known only when the line runs marked; with
        `splits`, the blanks in an unquoted variable's value become field breaks. Once the line sets `IFS`, an
        unquoted value splits where only the run knows, and `"$*"` joins with a character only the run knows."""
        changes_splitting = _changes_field_splitting(state)

        def substitute(match: re.Match[str]) -> str:
            name = match.group(2)
            quoted = match.group(1) == VARIABLE_MARK

            if changes_splitting and splits and not quoted:
                return OPEN_COUNT_MARK + UNKNOWN_MARK
            elif changes_splitting and name == POSITIONAL_JOINED:
                return UNKNOWN_MARK
            elif POSITIONAL_NAME_PATTERN.fullmatch(name):
                return state.positional.substitute(name, quoted, splits)
            else:
                return _place_variable(name, state, splits and not quoted)

        return MARKED_VARIABLE_PATTERN.sub(substitute, text).replace(TEMP_FILE_MARK, _describe_temp_file(state))

    def _make_call(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        state: _ExpansionState,
        stdin_texts: Sequence[_Argument] = (),
    ) -> CommandCall:
        argv = [_hide_secret_assignment(argument.text) for argument in arguments]
        dynamic_words = frozenset(
            index for index, argument in enumerate(arguments) if argument.dynamic or argv[index] != argument.text
        )

        call = CommandCall(
            argv=argv,
            assignments=[_hide_secret_value(name, value) for name, value in assignments],
            cwd=state.cwd,
            dynamic_name=bool(arguments) and arguments[0].dynamic,
            unknown_arguments=state.unknown_arguments,
            origin=state.origin,
            appends_words=state.appends_words,
            found_under=state.found_under,
            runs_in_found_folders=state.runs_in_found_folders,
            process_lineage=state.process_lineage,
            stdin_texts=[_hide_secret_assignments(text.text) for text in stdin_texts],
            hides_stdin=any(text.dynamic for text in stdin_texts),
            approximates_stdin=any(text.approximate for text in stdin_texts),
            dynamic_words=dynamic_words,
            uncounted_words=frozenset(index for index, argument in enumerate(arguments) if not argument.count_known),
            forwarded_words=frozenset(index for index, argument in enumerate(arguments) if argument.forwarded),
            literal_words=frozenset(index for index, argument in enumerate(arguments) if argument.literal_text),
            tilde_folder_words=frozenset(
                index for index, argument in enumerate(arguments) if _may_name_tilde(argument)
            ),
            cwd_candidates=state.cwd_candidates if state.cwd is None else (),
            cwd_guesses=() if _list_folders(state) else state.cwd_guesses,
            line_variables=_list_line_variables(state),
        )

        # The launcher check reads every program the line runs before the launcher; only here are all its calls made.
        if arguments and (arguments[0].dynamic or os.path.basename(arguments[0].text) not in SHELL_BUILTIN_NAMES):
            self._outside_calls.append(call)
        return call

    def _check_expansion_budget(self) -> None:
        if self._expanded_count > MAX_EXPANDED_COMMANDS:
            raise ExpansionLimitError(f"more than {MAX_EXPANDED_COMMANDS} commands to follow")

    def _is_reserved(self, name: _Argument, words: frozenset[str]) -> bool:
        return not name.quoted and name.text in words

    def _is_expandable_name(self, name: _Argument, definitions: Mapping[str, object], state: _ExpansionState) -> bool:
        return not name.quoted and not name.dynamic and name.text in definitions and name.text not in state.active_names

    def _is_function_name(self, name: _Argument, state: _ExpansionState) -> bool:
        """The shell finds a function by a command's first word quoted or not, as `"$@"` passes it; only an alias needs
        it unquoted."""
        return not name.dynamic and name.text in state.functions and name.text not in state.active_names

    def _is_recursive_call(self, name: _Argument, state: _ExpansionState) -> bool:
        """A function's own name inside its body; an alias of the same name, as `alias grep='grep --color'` beside a
        `grep` function, is not a recursion."""
        is_running = name.text in state.functions and name.text in state.running_functions

        return not name.dynamic and is_running and name.text not in state.recursed

    def _is_redefined_program(self, name: str, state: _ExpansionState) -> bool:
        """Whether the shell may run something other than the program of the name, whose output the hook works out: a
        function or alias of the name, or, for a name that is neither a builtin nor a reserved word in both bash and
        zsh, which then look it up nowhere, a file a search path or `hash` the line changes may find first, or the
        function the line defines for a program the search path does not find, zsh's `command_not_found_handler` or
        the `command_not_found_handle` of bash 4 and later (plan-parser-gaps 2, 2026-12-02; the shared names checked
        in bash 3.2 and zsh 5.9, 2026-12-03)."""
        is_alias = any(definition is not None for definition in state.aliases.get(name, ()))
        is_function = name in state.functions
        is_hashed = f"{HASHED_PROGRAM_PREFIX}{name}" in state.variables or HASHED_ANY_PROGRAM in state.variables
        is_lookup = PATH_SEPARATOR not in name and name not in SHELL_BUILTIN_NAMES
        is_moved = is_lookup and (_changes_search_path(state) or is_hashed)
        is_handled = is_lookup and not MISSING_PROGRAM_HANDLERS.isdisjoint(state.functions)
        is_unread_function = name in self._unread_function_names or DYNAMIC_PLACEHOLDER in self._unread_function_names

        return is_alias or is_function or is_moved or is_handled or is_unread_function

    def _find_moved_program(self, name: _Argument, state: _ExpansionState) -> _Argument | None:
        """The file the shell runs for a program name when the line chose it: one `hash` gave the name, or the first
        one a search path the line changed finds in a relative folder or the line wrote; None for a builtin, a path, or
        a program the computer has where the search path finds it (plan-parser-gaps 6, 2026-12-02)."""
        hashed = state.variables.get(f"{HASHED_PROGRAM_PREFIX}{name.text}") or state.variables.get(HASHED_ANY_PROGRAM)
        is_lookup = not name.dynamic and PATH_SEPARATOR not in name.text and name.text not in SHELL_BUILTIN_NAMES

        if not is_lookup:
            return None
        elif hashed is not None:
            return hashed
        elif _changes_search_path(state):
            hit = self._find_search_path_hit(name.text, state)

            return hit.path if hit is not None and hit.chosen_by_line else None
        else:
            return None

    def _find_program_path(self, name: _Argument, state: _ExpansionState) -> _Argument:
        """The path zsh gives `=name`, also when quotes or a variable give the name, as in `=g"i"t` or `=$CMD`: the
        file the search path finds for the name, or the name itself when none is found, where zsh runs nothing, though
        the hook reads the name as the program it may still be (checked in zsh 5.9, 2026-12-27)."""
        hit = None if name.dynamic else self._find_search_path_hit(name.text, state)

        return hit.path if hit is not None else name

    def _find_search_path_hit(self, name: str, state: _ExpansionState) -> _SearchHit | None:
        """The first file of the name the search path finds, counting the files the line writes, and whether the line
        chose it: one in a relative folder, such as the empty entry or `.`, or one the line wrote. A search path only
        the run knows, as a changed zsh `path` array gives, finds a file only the run knows."""
        search_path = state.command_variables.get(SEARCH_PATH_VARIABLE) or _read_variable(SEARCH_PATH_VARIABLE, state)
        changes_array = SEARCH_PATH_ARRAY in state.variables or SEARCH_PATH_ARRAY in state.command_variables

        if search_path is None:
            return None
        elif search_path.dynamic or changes_array:
            return _SearchHit(_make_unknown_text(), True)
        else:
            return self._find_folder_hit(name, search_path.text.split(SEARCH_PATH_SEPARATOR), state)

    def _find_folder_hit(self, name: str, entries: list[str], state: _ExpansionState) -> _SearchHit | None:
        for entry in entries:
            folder = join_directory(state.cwd, entry or CURRENT_FOLDER_ENTRY)
            path = os.path.join(folder, name) if folder is not None else None
            written = path is not None and self._is_line_written(path, state)

            if path is None:
                return _SearchHit(_make_unknown_text(), True)
            elif written or (os.path.exists(path) and not os.path.isdir(path)):
                return _SearchHit(_make_literal_argument(path), written or not os.path.isabs(entry))
        return None

    def _list_handed_files(self, state: _ExpansionState) -> list[str]:
        """The programs Orca's launcher may hand its words to besides its app's own: the one `ORCA_CLI_COMMAND` names,
        and `env` and the bash its first line finds on the search path (Orca 1.4 launcher, read 2026-12-27)."""
        named = [_read_variable(name, state) for name in _LAUNCHER_PROGRAM_VARIABLES]
        search_path = _read_variable(SEARCH_PATH_VARIABLE, state)
        is_known = search_path is not None and not search_path.dynamic
        entries = search_path.text.split(SEARCH_PATH_SEPARATOR) if search_path is not None and is_known else []
        folders = [join_directory(state.cwd, entry or CURRENT_FOLDER_ENTRY) for entry in entries]
        programs = [value.text for value in named if value is not None and _is_known_absolute(value)]
        shells = [os.path.join(folder, _LAUNCHER_SHELL_NAME) for folder in folders if folder is not None]

        return [*programs, _LAUNCHER_INTERPRETER, *shells]

    def _may_change_handed_folders(self, path: str, handed: list[str], state: _ExpansionState) -> bool:
        """Whether the line may change what Orca's launcher runs inside its app or the runtime folders it looks in, or
        a program it hands its words to, through a write the hook follows or one another program makes that the hook
        does not model, which counts once any of its words names such a place or it runs inside one, as `curl -o`,
        `tar -x -C`, or `ditto` may (follow-up of 2026-12-17; plan-command-reading-tighten, 2026-12-27)."""
        folders = self._list_handed_folders(path, state)
        files = sorted({file for place in [path, *handed] for file in (place, os.path.realpath(place))})
        home = _read_known_home(state)

        return any(self._is_line_written_within(folder, state) for folder in folders) or any(
            _names_handed_place(call, files, folders, home) for call in self._outside_calls
        )

    def _list_handed_folders(self, path: str, state: _ExpansionState) -> list[str]:
        """The launcher's app, whose programs it runs, and the runtime folders under the data folders it looks in."""
        real = os.path.realpath(path)
        bundle_end = real.find(_APP_BUNDLE_SUFFIX + os.sep)
        data = [_read_variable(name, state) for name in _LAUNCHER_DATA_VARIABLES]
        home = _read_known_home(state)
        roots = [value.text for value in data if value is not None and _is_known_absolute(value)]
        home_roots = [os.path.join(home, folder) for folder in _LAUNCHER_HOME_DATA_FOLDERS] if home is not None else []
        bundles = [real[: bundle_end + len(_APP_BUNDLE_SUFFIX)]] if bundle_end >= 0 else []

        return [*bundles, *(os.path.join(root, _LAUNCHER_RUNTIME_FOLDER) for root in [*roots, *home_roots])]

    def _is_line_written_within(self, folder: str, state: _ExpansionState) -> bool:
        real = os.path.realpath(folder)
        written = [key for key, contents in state.files.items() if contents != UNWRITTEN_FILE_CONTENTS]

        return self._is_line_written(folder, state) or any(
            _is_within(key, place) for key in written for place in (folder, real)
        )

    def _note_launcher_reads(self, places: list[str]) -> None:
        """A write in a background job or the same pipe that may run while a launcher's file, link, or folder is read
        turns that read into one of code the hook could not read (review of the code, 2026-12-17)."""
        for place in places:
            self._note_concurrent_read(os.path.realpath(place), True)

    def _is_unchanged_by_line(self, places: list[str], state: _ExpansionState) -> bool:
        """Whether the line leaves each place as it is now, as far as the hook can tell (review of the code, 2026-12-17,
        after `ln -sf other /tmp/orca && /tmp/orca` ran the other file)."""
        return not any(self._is_line_written(place, state) for place in places)

    def _is_line_written(self, path: str, state: _ExpansionState) -> bool:
        key = os.path.realpath(path)

        return _find_file_contents(state.files, key) != UNWRITTEN_FILE_CONTENTS or self._may_hold_unknown_write(path)

    def _list_source_files(self, operand: _Argument, state: _ExpansionState) -> list[_Argument]:
        """The files `source name` may read: for a name with no `/`, bash reads the first file its search path finds,
        else the one in the current folder, zsh's `source` the current folder's first, and dash and zsh's `.` only
        the search path's, so the hook reads each that is there (checked in bash 3.2, zsh 5.9, and dash,
        2026-12-02)."""
        local = join_directory(state.cwd, operand.text)
        is_present = local is not None and (self._is_line_written(local, state) or os.path.isfile(local))
        is_named = not operand.dynamic and PATH_SEPARATOR not in operand.text
        hit = self._find_search_path_hit(operand.text, state) if is_named else None
        files = [*([hit.path] if hit is not None else []), *([operand] if is_present else [])]

        return files or [operand]


def read_embedded_tool(program: str, assignments: Sequence[tuple[str, str]]) -> str:
    """The tool Claude Code's own program runs as when started under a tool's name, as the shell functions it puts in
    place of `find` and `grep` start it with `ARGV0=bfs` or `ARGV0=ugrep` (shell snapshot, read 2026-11-30), or ""
    for any other call."""
    tool = dict(assignments).get(PROGRAM_NAME_VARIABLE, "")

    return EMBEDDED_TOOLS.get(tool, "") if _is_claude_code_program(program) else ""


def _is_claude_code_program(word: str) -> bool:
    path = os.path.expanduser(word)

    return path == os.path.expanduser(CLAUDE_CODE_LINK) or os.path.dirname(path) == os.path.expanduser(
        CLAUDE_CODE_VERSIONS,
    )


def find_script_index(argv: list[str], script_name: str) -> int:
    """Where a call names a script, run directly or by a Python interpreter with only flags before it, or -1; an
    option that takes code, a module, or a value, such as `-c'...'`, means the script is only a word of that code
    (review of the code, 2026-12-01)."""
    names = [os.path.basename(argument) for argument in argv]

    if names[:1] == [script_name]:
        return 0
    elif names and PYTHON_PATTERN.match(names[0]) and script_name in names[1:]:
        position = names.index(script_name, 1)
        return position if all(_PYTHON_FLAG_PATTERN.fullmatch(argument) for argument in argv[1:position]) else -1
    else:
        return -1


def parse_git_command(argv: list[str], cwd: str | None) -> GitCommand | None:
    if not argv or os.path.basename(argv[0]) not in GIT_EXECUTABLES:
        return None
    else:
        return _parse_git_options(argv, cwd)


def _parse_git_options(argv: list[str], cwd: str | None) -> GitCommand | None:
    """An empty `-C` keeps the folder Git runs in, as git(1) documents (Git-side review, 2026-12-01)."""
    index = 1
    work_dir = cwd
    work_dir_text = ""
    global_options: list[str] = []
    config_values: dict[str, str] = {}

    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        value = _text_value_at(argv, index + 1)

        if option == "-C":
            work_dir = join_directory(work_dir, value) if value else work_dir
            work_dir_text = os.path.join(work_dir_text, value)
            index += 2
        elif option == "-c":
            key, _, config_value = value.partition("=")
            config_values[key.lower()] = config_value
            global_options.extend([option, value])
            index += 2
        elif option in GIT_OPTIONS_WITH_ARGUMENT:
            global_options.extend([option, value])
            index += 2
        else:
            global_options.append(option)
            index += 1
    if index < len(argv):
        return GitCommand(argv[index], argv[index + 1 :], global_options, config_values, work_dir, index, work_dir_text)
    else:
        return None


def expand_shell_command(
    command: str,
    cwd: str | None,
    config_directory: Path,
    environment: Mapping[str, str] | None = None,
    read_file: Callable[[str], str | None] | None = None,
    cwd_guess: str | None = None,
    *,
    definitions: ShellDefinitions | None = None,
) -> list[CommandCall]:
    """The calls a command line may run, with the user's shell aliases and functions and git aliases followed, reading
    each script it runs with `read_file` (`_read_text_file` when none is given) except the app launchers this
    computer knows, and with `cwd_guess` as the folder a line whose folder is unknown most likely starts in. Every
    guard reads its line here before judging it, so the store list kept for one judgment starts afresh here. The hook
    cannot tell which shell snapshot the line's shell sources, so the line is read once with each different one's
    `definitions` as that shell alone would run it, never mixing two snapshots' definitions as no shell does
    (batch task 감17 and review of its plan v1, 2026-12-31), and the readings are joined (`join_readings`)."""
    clear_resolved_stores()
    definition_sets = list_snapshot_definitions(config_directory) if definitions is None else [definitions]
    readers = (read_git_alias, read_gh_alias, read_file or _read_text_file)
    expanders = [
        CommandExpander(snapshot, *readers, is_app_launcher=is_known_app_launcher) for snapshot in definition_sets
    ]

    return join_readings([expander.expand(command, cwd, environment, cwd_guess) for expander in expanders])


def join_readings(readings: Sequence[Sequence[CommandCall]]) -> list[CommandCall]:
    """The calls of every reading, each call as many times as the reading that has it most often, so a line that runs
    no definition the snapshots disagree on gives the calls one reading gives, and a check that counts a call's
    repeats sees as many as one shell makes (review of plan-shell-snapshot-choice v2, 2026-12-31). Calls are compared
    by their text form, since their list fields make them unhashable, with each reading's processes numbered again
    from one (`_number_processes_from_one`)."""
    most_per_reading: Counter[str] = Counter()
    calls: list[CommandCall] = []

    for reading in readings:
        count_in_reading: Counter[str] = Counter()

        for call in _number_processes_from_one(reading):
            key = repr(call)

            count_in_reading[key] += 1
            if count_in_reading[key] > most_per_reading[key]:
                calls.append(call)
        most_per_reading |= count_in_reading
    return calls


def list_array_value_texts(text: str) -> list[str]:
    """The text of each value a command text gives an array with `name=(...)`, which no call carries, so a reader of
    what a text starts can read each one again (review of the code, 2026-12-17)."""
    return [
        restore_marks(word.text)
        for command in _Lexer(text).parse()
        for _, words, _ in command.array_values
        for word in words
    ]


@functools.cache
def expand_bare_command(command: str) -> list[CommandCall]:
    """The calls a command line may run read by the shell's grammar alone: in no known folder and without this
    computer's shell definitions, Git and gh aliases, files, or variables, as a command for another machine is read,
    which that machine does not share (review of the code, 2026-11-30), and as text a program hands a shell is read
    to see what it starts (2026-12-17); each text is read once, since several checks read the same one."""
    expander = CommandExpander(ShellDefinitions({}, {}), _read_nothing, _read_nothing, _read_nothing)

    return expander.expand(command, None, {})


def _read_nothing(*_: str | None) -> None:
    return None


def _is_no_app_launcher(_: str) -> bool:
    return False


def _list_either_sed_file_indices(arguments: list[str]) -> list[int]:
    """Union both sed readings in argument order because the executable's flavor is unknown, a file named twice
    counting once."""
    file_indices: set[int] = set()
    first_indices: dict[str, int] = {}

    for macos_options in (True, False):
        file_indices.update(_list_sed_file_indices(arguments, macos_options))
    for index in sorted(file_indices):
        first_indices.setdefault(arguments[index], index)
    return list(first_indices.values())


def _list_sed_file_indices(arguments: list[str], macos_options: bool) -> list[int]:
    """The positions of the files one sed reading edits in place, none when that reading is not in place.

    macOS sed takes the argument after a bare `-i` as the backup suffix and stops reading
    options at its first operand; GNU sed takes only an attached suffix and reads options
    anywhere before `--`. An empty or dot-led argument after `-i` is a suffix in both, since
    GNU sed fails on such a script and edits nothing. macOS sed also edits in place with `-I`,
    which GNU sed lacks, and GNU sed's `-l` takes a value where macOS sed's takes none.
    """
    operand_indices: list[int] = []
    has_script = False
    has_in_place_option = False
    options_ended = False
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if options_ended:
            operand_indices.append(index)
        elif argument == OPTION_END:
            options_ended = True
        elif argument.startswith(LONG_OPTION_PREFIX):
            name, separator, _ = argument.partition(_OPTION_VALUE_SEPARATOR)
            option = _resolve_sed_long_option(name)

            if option in _SED_LONG_SCRIPT_OPTIONS:
                has_script = True
                if not separator:
                    index += 1
            elif option == _SED_IN_PLACE_OPTION:
                has_in_place_option = True
        elif argument.startswith(OPTION_PREFIX) and argument != OPTION_PREFIX:
            position = 1

            while position < len(argument):
                option = argument[position]

                if option in _SED_SCRIPT_OPTIONS:
                    has_script = True
                    if position == len(argument) - 1:
                        index += 1
                    break
                elif option in _GNU_SED_OPTIONS_WITH_VALUE and not macos_options:
                    if position == len(argument) - 1:
                        index += 1
                    break
                elif option == _IN_PLACE_SHORT_OPTION or (macos_options and option == _MACOS_SED_IN_PLACE_SHORT_OPTION):
                    has_in_place_option = True
                    if position == len(argument) - 1 and index + 1 < len(arguments):
                        suffix = arguments[index + 1]

                        if macos_options or not suffix or suffix.startswith(_SED_BACKUP_SUFFIX_PREFIX):
                            index += 1
                    break
                else:
                    position += 1
        else:
            operand_indices.append(index)
            options_ended = macos_options
        index += 1
    if has_in_place_option:
        file_indices = operand_indices if has_script else operand_indices[1:]

        return [file_index for file_index in file_indices if arguments[file_index]]
    else:
        return []


def _resolve_sed_long_option(name: str) -> str:
    """GNU sed accepts any unambiguous abbreviation of a long option, such as `--in` for `--in-place`."""
    matches = [option for option in _SED_LONG_OPTIONS if option.startswith(name)]

    if name in matches:
        return name
    elif len(matches) == 1:
        return matches[0]
    else:
        return name


def _list_perl_file_indices(arguments: list[str]) -> list[int]:
    """The positions of the files perl edits in place, none without an in-place option.

    perl stops reading options at its first operand, which is the program file when no
    `-e` or `-E` gave the program.
    """
    has_program = False
    has_in_place_option = False
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if argument == OPTION_END:
            index += 1
            break
        elif argument.startswith(OPTION_PREFIX) and argument != OPTION_PREFIX:
            position = 1

            while position < len(argument):
                option = argument[position]

                if option == _IN_PLACE_SHORT_OPTION:
                    has_in_place_option = True
                    break
                elif option in _PERL_OPTIONS_WITH_ARGUMENT:
                    has_program = has_program or option in _PERL_PROGRAM_OPTIONS
                    if position == len(argument) - 1:
                        index += 1
                    break
                else:
                    position += 1
        else:
            break
        index += 1
    if has_in_place_option:
        start = index if has_program else index + 1

        return [position for position in range(start, len(arguments)) if arguments[position]]
    else:
        return []


def _is_file_write(operator: str, target: str) -> bool:
    """Whether a redirection can create or change a file: an output to a target other than a null device or descriptor."""
    is_duplication = operator == DUPLICATION_OPERATOR and DUPLICATION_TARGET_PATTERN.fullmatch(target) is not None

    return operator in FILE_WRITE_OPERATORS and target not in NULL_DEVICE_TARGETS and not is_duplication


def _number_processes_from_one(reading: Sequence[CommandCall]) -> list[CommandCall]:
    """The calls with their processes numbered in the order the reading first names them, so two readings that agree
    on a process give it the same number where the expander's numbers run on across readings. A process of one
    reading may then share its number with an unrelated one of another, which only puts more calls in one lineage,
    and the one check that follows lineage, `is_orca_rerouted`, then finds a routing change reaching more Orca calls
    and asks more, never less (review of plan-shell-snapshot-choice v2, 2026-12-31)."""
    numbers: dict[int, int] = {}

    return [
        dataclasses.replace(
            call,
            process_lineage=tuple(numbers.setdefault(number, len(numbers) + 1) for number in call.process_lineage),
        )
        if call.process_lineage
        else call
        for call in reading
    ]


def list_snapshot_definitions(config_directory: Path) -> list[ShellDefinitions]:
    """The definitions of each shell snapshot, each different set once, or one empty set when there is no snapshot."""
    snapshots = [
        _read_snapshot(content.decode(_TEXT_ENCODING, errors=REPLACE_ERRORS).splitlines())
        for content in dict.fromkeys(_read_snapshots(config_directory / SNAPSHOT_DIRECTORY_NAME))
    ]
    different = [snapshot for index, snapshot in enumerate(snapshots) if snapshot not in snapshots[:index]]

    return different or [ShellDefinitions({}, {})]


def _read_snapshots(snapshot_directory: Path) -> list[bytes]:
    """Every snapshot in the folder, in name order. The folder held one for each running Claude Code process (six
    files for six processes, 2026-12-31), and the hook cannot tell which one its session's shell sources, so none is
    chosen by when it was written: the five newest by modification time left out the oldest running session's
    (2026-12-31). A folder that is not there holds none, and a snapshot gone between the listing and the read is left
    out, as one its process removed; any other failure to read raises, so no guard judges a line without the
    definitions its shell may have."""
    try:
        names = sorted(fnmatch.filter(os.listdir(snapshot_directory), SNAPSHOT_FILE_PATTERN))
    except FileNotFoundError:
        return []
    else:
        contents = [_read_existing_bytes(snapshot_directory / name) for name in names]

        return [content for content in contents if content is not None]


def _read_existing_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _read_snapshot(lines: list[str]) -> ShellDefinitions:
    definitions = ShellDefinitions({}, {})
    index = 0

    while index < len(lines):
        index = _read_snapshot_entry(lines, index, definitions)
    return definitions


def _read_snapshot_entry(lines: list[str], index: int, definitions: ShellDefinitions) -> int:
    """One alias, one function, or one function Claude Code writes as `eval <quoted definition> > /dev/null 2>&1`, as
    its bash snapshots do for every function and its zsh ones in some settings (the snapshot script of Claude Code
    2.1.357, read 2026-12-31). Names are read as the shell reads the quoted ones `alias` and `typeset -f` print."""
    line = lines[index]
    alias_match = ALIAS_LINE_PATTERN.match(line)
    function_match = FUNCTION_START_PATTERN.match(line)
    evaluated_match = _EVALUATED_FUNCTION_LINE_PATTERN.match(line)

    if alias_match:
        definitions.aliases[_read_snapshot_name(alias_match.group(1))] = decode_shell_word(alias_match.group(2))
        return index + 1
    elif function_match:
        body_end = _find_function_end(lines, index)

        _add_snapshot_function(lines[index:body_end], function_match, definitions)
        return body_end + 1
    elif evaluated_match:
        _read_evaluated_function(decode_shell_word(evaluated_match.group(1)).splitlines(), definitions)
        return index + 1
    else:
        return index + 1


def _read_evaluated_function(lines: list[str], definitions: ShellDefinitions) -> None:
    function_match = FUNCTION_START_PATTERN.match(lines[0]) if lines else None

    if function_match:
        _add_snapshot_function(lines[: _find_function_end(lines, 0)], function_match, definitions)


def _find_function_end(lines: list[str], start: int) -> int:
    """The line of the lone brace that closes the function whose header is at `start`, or the line count when there is
    none. A here-document in the body may hold a lone brace, which zsh's `typeset -f` and bash's `declare -f` print
    as written (zsh 5.9, 2026-12-31), so then the close is the first lone brace the shell's grammar reads as one;
    looking for here-documents only decides whether to ask the grammar, since `<<<` or `$(( a << b ))` read as
    one would end the body at the file's end (review of plan-shell-snapshot-choice v1 and v2, 2026-12-31)."""
    later_braces = (index for index in range(start + 1, len(lines)) if FUNCTION_END_PATTERN.match(lines[index]))
    first_brace = next(later_braces, len(lines))
    may_hold_heredoc = any(_HEREDOC_START_PATTERN.search(line) for line in lines[start:first_brace])
    lone_braces = itertools.chain([first_brace], later_braces)
    closing_braces = (end for end in lone_braces if _is_whole_function("\n".join(lines[start : end + 1])))

    return next(closing_braces, first_brace) if may_hold_heredoc else first_brace


@functools.cache
def _is_whole_function(text: str) -> bool:
    """Whether the text is one whole function definition; each snapshot repeats most functions of the others, so each
    text is read once."""
    commands = _Lexer(text).parse()

    return bool(commands) and commands[0].function_definition is not None


def _read_snapshot_name(word: str) -> str:
    """A name as the shell reads it, read through the quotes only when it has any, since decoding every one of the
    hundreds of names six snapshots hold took most of their reading (2026-12-31)."""
    return decode_shell_word(word) if _SHELL_QUOTE_CHARACTERS.intersection(word) else word


def _add_snapshot_function(lines: list[str], header: re.Match[str], definitions: ShellDefinitions) -> None:
    """A function from its header line through the line before its closing brace; the opening brace stands on the
    header or alone on the next line, which bash's `declare -f` writes with a space after it."""
    name = _read_snapshot_name(header.group(1) or header.group(2))
    is_brace_alone = not header.group(3) and [line.strip() for line in lines[1:2]] == [_FUNCTION_OPEN_BRACE]

    definitions.functions[name] = "\n".join(lines[2:] if is_brace_alone else lines[1:])


def decode_shell_word(raw: str) -> str:
    return _Lexer(raw).read_single_word()


def restore_marks(text: str) -> str:
    restored = MARKED_VARIABLE_PATTERN.sub(_restore_marked_name, text)
    unmarked = _remove_marks(restored, VALUE_KIND_MARKS)

    return unmarked.replace(UNKNOWN_MARK, DYNAMIC_PLACEHOLDER).replace(TEMP_FILE_MARK, DYNAMIC_PLACEHOLDER)


def _restore_marked_name(match: re.Match[str]) -> str:
    """A variable shows by its name; a positional parameter, which only a call binds, shows as known only when the
    line runs."""
    name = match.group(2)

    return DYNAMIC_PLACEHOLDER if POSITIONAL_NAME_PATTERN.fullmatch(name) else f"${name}"


def list_gh_command_readings(argv: list[str]) -> list[list[int]]:
    """The positions of the first two command words gh may run, in each way gh may find them (see
    `_list_gh_word_readings`)."""
    readings = _list_gh_word_readings(argv, _is_short_gh_path)

    return sorted(list(words) for words in {words for words, _ in readings})


def is_gh_help_call(call: CommandCall, trusts_unknown_commands: bool = False) -> bool:
    """A gh call that only prints help, read as gh 2.103.3 finds its command (cobra 1.10.2, read 2026-11-30): in
    every way gh may read it, each word of the command path names one of gh's own commands, and the words left for
    that command turn its help flag on, which gh checks before the command runs. A word known only when the line runs
    may be `--help=false` or `--`, so a call holding one never counts. With `trusts_unknown_commands`, which a
    caller gives only where `may_trust_gh_help` holds, plain words followed by `--help` alone count too
    (`_is_lone_gh_help`)."""
    is_gh = bool(call.argv) and os.path.basename(call.argv[0]) in GH_EXECUTABLES
    knows_every_word = call.knows_every_word()
    readings = _list_gh_word_readings(call.argv, _names_gh_command) if is_gh and knows_every_word else set()
    is_listed_help = bool(readings) and all(_reads_gh_help(call.argv, words, stop) for words, stop in readings)

    return is_listed_help or (trusts_unknown_commands and is_gh and knows_every_word and _is_lone_gh_help(call.argv))


def _is_lone_gh_help(argv: list[str]) -> bool:
    """`gh <words> --help` with nothing else, where gh 2.107.0 prints help or an unknown-command error and runs
    nothing: gh turns off flag parsing, and so runs `--help` as a word, only for extensions, official extension stubs,
    aliases, `copilot`, `extension exec`, and cobra's hidden `__complete` (root.go, extension.go, alias.go,
    official_extension_stub.go, copilot.go, extension/command.go, read 2026-12-17). Extensions and stubs exist only as a
    first word, while gh hangs an alias of several words under the command its leading words name (root.go adds
    `repo review-probe` as `review-probe` under `repo`, and it runs on `--help` too). So a first word naming one of
    gh's own groups other than those may have any words after it, as a subcommand newer than the guard's list would,
    unless an alias hangs under that group, and an unknown first word must stand alone and be no alias, installed
    extension, stub, or hidden command; a command newer than the list, as `gh event` was, then prints its help without a
    question. gh's settings folders must be absolute, since the hook reads aliases from its own folder."""
    words = argv[1:-1]
    first = GH_COMMAND_ALIASES.get(words[0], words[0]) if words else ""
    is_plain = (
        len(argv) >= GH_LONE_HELP_MINIMUM_LENGTH
        and argv[-1] == GH_HELP_OPTION
        and all(word and not _is_option(word) for word in words)
        and _reads_gh_settings_here(os.environ)
    )

    if is_plain and first in GH_BUILTIN_COMMANDS:
        return first not in GH_HELP_AS_WORD_GROUPS and not _reaches_gh_alias(first)
    elif is_plain:
        return len(words) == 1 and _is_unknown_gh_command(words[0])
    else:
        return False


def _reaches_gh_alias(group: str) -> bool:
    """Whether an alias of several words hangs under one of gh's own groups: gh adds it under the command its leading
    words name (root.go, alias/shared/validations.go, read 2026-12-17), so any such alias keeps the group's words from
    counting as help, whatever subcommands the guard's list knows (review of the code, 2026-12-17)."""
    names = [_split_gh_alias_name(name) for name in _read_gh_aliases(_read_gh_configuration(os.environ))]

    return any(len(name) > 1 and GH_COMMAND_ALIASES.get(name[0], name[0]) == group for name in names)


def _split_gh_alias_name(name: str) -> list[str]:
    """gh splits an alias name as a shell would and refuses one it cannot split; such a name splits at spaces here,
    which keeps its first word for `_reaches_gh_alias`."""
    try:
        return shlex.split(name)
    except ValueError:
        return name.split()


def _reads_gh_settings_here(environment: Mapping[str, str]) -> bool:
    """gh reads a relative settings folder from the folder the line runs in, which the hook's own `gh alias list` and
    `gh config get` may not share (reviews of the code, 2026-12-17)."""
    return all(os.path.isabs(value) for value in _read_gh_configuration(environment) if value)


def _read_gh_configuration(environment: Mapping[str, str]) -> tuple[str | None, ...]:
    return tuple(environment.get(variable) for variable in GH_CONFIG_VARIABLES)


def listens_to_own_repository(call: CommandCall, environment: Mapping[str, str]) -> bool:
    """`gh event listen` on a pull request of a repository the signed-in GitHub account owns. It subscribes that
    account to the pull request's events for a day and deletes, publishes, or runs nothing (gh 2.107.0
    pkg/cmd/event/listen/listen.go, read 2026-12-17), a reversible write in the user's own repository that widens no
    access (decision 2026-12-06: `본인 저장소에서 되돌릴 수 있고 권한을 넓히지 않는 gh 쓰기는 묻지 않음 … 남의 저장소는
    그대로 묻음`). Its words are read against listen's own option table, so an option that takes the next word as its
    value cannot hide `--subscription` or a second resource; a call that sets any variable, a GitHub host other than
    github.com, another owner, or an account gh cannot name still asks. The guards let it pass only on a line that
    leaves gh's settings as the hook reads them (`may_trust_gh_help`)."""
    knows_every_word = call.knows_every_word()
    sets_variables = bool(call.assignments) or bool(call.line_variables - {LAST_ARGUMENT_NAME})
    host = environment.get(GH_HOST_VARIABLE, GITHUB_HOST)
    is_listen = (
        call.argv[1:3] == GH_EVENT_LISTEN
        and knows_every_word
        and not sets_variables
        and host == GITHUB_HOST
        and _reads_gh_settings_here(environment)
    )
    options = _read_gh_options(call.argv[3:], GH_LISTEN_SWITCHES, GH_LISTEN_VALUE_OPTIONS) if is_listen else None
    resources = [found.value for found in options.values if found.name in GH_RESOURCE_OPTIONS] if options else []
    match = GH_PULL_REQUEST_URL_PATTERN.match(resources[0]) if len(resources) == 1 else None
    is_alone = options is not None and not options.operands

    return is_alone and match is not None and _is_own_repository((GITHUB_HOST, match.group(1).lower()), environment)


def writes_other_repository(call: CommandCall, environment: Mapping[str, str], line_moves_repository: bool) -> bool:
    """A gh write the guards let through in the user's own repository (`GH_OWN_PULL_REQUEST_WRITES`) that names a
    repository the signed-in GitHub account does not own, on github.com or any other host: through
    `-R`/`--repo`, `GH_REPO`, or a pull request address. The decision of 2026-12-06 kept other people's repositories
    asking (`… 남의 저장소는 그대로 묻음`), while these passed with any `-R` (found 2026-12-17). A call whose options gh
    reads otherwise than the guard can, or whose repository a word known only when the line runs may name, counts as
    naming another, and so does a line where another call may change the repository gh picks
    (`line_moves_repository`); one that names none writes where gh's own default points, as it did before."""
    readings = list_gh_command_readings(call.argv) if _is_gh_call(call) else []

    return any(_names_other_repository(call, reading, environment, line_moves_repository) for reading in readings)


def _names_other_repository(
    call: CommandCall,
    reading: list[int],
    environment: Mapping[str, str],
    line_moves_repository: bool,
) -> bool:
    command = _name_gh_command([call.argv[index] for index in reading])
    values = GH_REPOSITORY_WRITE_VALUE_OPTIONS.get(command)
    switches = GH_REPOSITORY_WRITE_SWITCHES.get(command, frozenset())
    positions = _list_option_positions(call, reading)
    options = _read_gh_options([call.argv[index] for index in positions], switches, values) if values else None
    targets = _list_gh_targets(call, positions, options, environment) if options else None

    if values is None:
        return False
    elif options is None or targets is None or line_moves_repository or _hides_gh_target(call, positions, options):
        return True
    else:
        picked = targets or _list_remote_repositories(call.cwd)

        return picked is None or not all(_is_own_repository(target, environment) for target in picked)


def is_own_pull_request_write(
    call: CommandCall,
    environment: Mapping[str, str],
    line_moves_repository: bool,
    line_changes_gh: bool,
    trusts_literal_text: bool,
) -> bool:
    """A pull-request write of `GH_OWN_PULL_REQUEST_WRITES` in a repository the signed-in github.com account owns, which
    both guards let through (decisions 2026-12-06 and 2026-12-22). Every way gh may read the command words must name a
    listed command, the words must read against its option table with none of its asking switches, a switch that
    deletes a local branch needs `-R`/`--repo`, and the repository gh writes to, named or picked from the folder's
    remotes, must be the account's own (`writes_other_repository`). A line that may change the account, token, or
    settings gh uses or a program it runs (`line_changes_gh`, `GhLine.changes_gh`), a settings folder gh reads
    elsewhere, a gh a package runner starts, which may load variables from a file the guard does not read (`uv run
    --env-file`), and one a wrapper runs as another user (`sudo`, `doas`) ask, since the hook reads the account from
    its own settings (review of the code and check of the pull request, 2026-12-22)."""
    commands = [_name_reading(call, reading) for reading in _list_gh_readings(call)] if _is_gh_call(call) else []
    is_listed = bool(commands) and all(command in GH_OWN_PULL_REQUEST_WRITES for command in commands)

    return (
        is_listed
        and not line_changes_gh
        and not call.runs_as_another_user()
        and not any(part.startswith(RUNNER_ORIGIN_PREFIX) for part in call.origin.split(ORIGIN_SEPARATOR))
        and _reads_gh_settings_here(environment)
        and not list_pull_request_write_risks(call, trusts_literal_text)
        and not writes_other_repository(call, environment, line_moves_repository)
    )


class PullRequestWriteRisk(str, Enum):
    """Why a listed pull-request write still asks in the user's own repository, for the ask tests its question names."""

    REWRITES = "rewrites"
    DELETES_HERE = "deletes here"
    UNREAD = "unread"
    COMMAND_OUTPUT = "command output"


def list_pull_request_write_risks(call: CommandCall, trusts_literal_text: bool) -> frozenset[PullRequestWriteRisk]:
    """The risks of a gh call's listed pull-request writes, read in every way gh may read its command words: an asking
    switch in any form (`--delete-last` deletes a comment for good, `--rebase` rewrites the branch), a switch that
    deletes the local branch without `-R`/`--repo`, words the command's option table cannot read, and, for
    `_GH_WRITES_NEEDING_KNOWN_WORDS`, words that hold a command's output; `trusts_literal_text` says no call of the line
    may change what such a `cat` runs (`GhLine.trusts_literal_text`), so a quoted here-document's text is the line's
    own."""
    return frozenset(
        risk for reading in _list_gh_readings(call) for risk in _list_reading_risks(call, reading, trusts_literal_text)
    )


def _list_reading_risks(call: CommandCall, reading: list[int], trusts_literal_text: bool) -> list[PullRequestWriteRisk]:
    command = _name_reading(call, reading)
    asking_switches = GH_OWN_PULL_REQUEST_WRITES.get(command)

    if asking_switches is not None:
        return _list_listed_write_risks(call, reading, command, asking_switches, trusts_literal_text)
    else:
        return []


def _list_listed_write_risks(
    call: CommandCall,
    reading: list[int],
    command: tuple[str, ...],
    asking_switches: frozenset[str],
    trusts_literal_text: bool,
) -> list[PullRequestWriteRisk]:
    switches = GH_REPOSITORY_WRITE_SWITCHES.get(command, frozenset())
    values = GH_REPOSITORY_WRITE_VALUE_OPTIONS.get(command, frozenset())
    words = _list_option_words(call, reading)
    options = _read_gh_options(words, switches, values)
    set_switches = _list_gh_switches(words, switches, values)
    names_repository = options is not None and any(found.name in GH_REPOSITORY_OPTIONS for found in options.values)
    deletes_here = bool(set_switches & _GH_LOCAL_DELETING_SWITCHES.get(command, frozenset())) and not names_repository

    if options is None:
        return [PullRequestWriteRisk.UNREAD]
    else:
        holds_output = _holds_command_output(call, reading, command, options, trusts_literal_text)

        return [
            *([PullRequestWriteRisk.REWRITES] if set_switches & asking_switches else []),
            *([PullRequestWriteRisk.DELETES_HERE] if deletes_here else []),
            *([PullRequestWriteRisk.COMMAND_OUTPUT] if holds_output else []),
        ]


def _holds_command_output(
    call: CommandCall,
    reading: list[int],
    command: tuple[str, ...],
    options: _GhOptionWords,
    trusts_literal_text: bool,
) -> bool:
    """Whether a write of `_GH_WRITES_NEEDING_KNOWN_WORDS` has a word holding a command's output: command substitution
    (`$(…)` or backticks), process substitution, or a variable the line set from one, which the parser writes as
    `DYNAMIC_PLACEHOLDER`. A variable the session holds passes where an option such as `--body` takes it, as
    decided on 2026-12-17. A quoted here-document's text a lone `cat` prints (`CommandCall.literal_words`) passes as
    the value of a text option (`_GH_TEXT_OPTIONS`) on a line that runs only gh and such `cat` calls, but not as a
    file name, which gh would read and publish, nor attached to a short option, where an empty text leaves the option
    to take the next word (follow-up of 2026-12-22; review of the plan, 2026-12-23)."""
    positions = _list_option_positions(call, reading)
    text_places = {
        positions[found.place]
        for found in options.values
        if found.name in _GH_TEXT_OPTIONS and not _may_be_empty_bare_value(found)
    }
    literal_places = text_places & call.literal_words if trusts_literal_text else set()
    holds_output = any(DYNAMIC_PLACEHOLDER in call.argv[place] for place in positions if place not in literal_places)

    return command in _GH_WRITES_NEEDING_KNOWN_WORDS and holds_output


def is_gh_settings_file(path: str) -> bool:
    folder, name = os.path.split(path)

    return name in _GH_CONFIG_FILE_NAMES and os.path.basename(folder) == _GH_CONFIG_FOLDER_NAME


def is_passed_gh_command(command: tuple[str, ...], guard: GhGuard) -> bool:
    """Whether a guard lets a gh command path through by the shared table: a listed command, a top-level command such
    as `status` whatever words follow it, or a group alone, which prints its help, where the shell guard passes a group
    with any command it passes and the bypass guard one whose every command it passes, as each guard did before the
    table (follow-up of 2026-12-27)."""
    passed = _list_passed_gh_commands(guard)
    subcommands = GH_SUBCOMMANDS.get(command)

    if command[:1] and command[:1] not in GH_SUBCOMMANDS:
        return command[:1] in passed
    elif subcommands is None:
        return command in passed
    elif guard == GhGuard.SHELL:
        return any((*command, name) in passed for name in subcommands)
    else:
        return all((*command, name) in passed for name in subcommands)


def _list_passed_gh_commands(guard: GhGuard) -> frozenset[tuple[str, ...]]:
    local = GH_LOCAL_COMMANDS if guard == GhGuard.SHELL else frozenset()

    return GH_READ_COMMANDS | local | GH_ONE_GUARD_COMMANDS[guard]


def read_gh_commands(call: CommandCall) -> list[tuple[str, ...]]:
    """The command path of each way gh may read a call's command words, a top-level alias such as `cs` replaced."""
    return [_name_reading(call, reading) for reading in _list_gh_readings(call)]


def _list_gh_readings(call: CommandCall) -> list[list[int]]:
    """The positions of the command words in each way gh may read them, for a program named gh in any letter case."""
    return list_gh_command_readings(call.argv) if _names_gh_program(call) else []


def _name_reading(call: CommandCall, reading: list[int]) -> tuple[str, ...]:
    return _name_gh_command([call.argv[index] for index in reading])


def _list_option_words(call: CommandCall, reading: list[int]) -> list[str]:
    """The words after the program that one reading does not take for command words."""
    return [call.argv[index] for index in _list_option_positions(call, reading)]


def _list_option_positions(call: CommandCall, reading: list[int]) -> list[int]:
    return [index for index in range(1, len(call.argv)) if index not in reading]


def _list_gh_switches(words: list[str], switches: frozenset[str], value_options: frozenset[str]) -> frozenset[str]:
    """The switches gh's words set, as pflag reads them: `--name` and `--name=value`, and each letter of a short bundle
    before the first that takes a value, which reads the rest of the word or the next word (pflag parseSingleShortArg);
    for words `_read_gh_options` reads."""
    found: set[str] = set()
    index = 0

    while index < len(words) and words[index] != OPTION_END:
        word = words[index]
        name, separator, _ = word.partition(GH_OPTION_VALUE_SEPARATOR)
        takes_next = False

        if word.startswith(LONG_OPTION_PREFIX):
            found.update({name} & switches)
            takes_next = name in value_options and not separator
        elif _is_option(word):
            letters = word[1:]
            stop = next(
                (place for place, letter in enumerate(letters) if f"{OPTION_PREFIX}{letter}" not in switches),
                len(letters),
            )
            found.update(f"{OPTION_PREFIX}{letter}" for letter in letters[:stop])
            takes_next = stop == len(letters) - 1 and f"{OPTION_PREFIX}{letters[stop]}" in value_options
        index += 2 if takes_next else 1
    return frozenset(found)


def prints_gh_credential(call: CommandCall) -> bool:
    """Whether a gh call may print a stored GitHub credential: `auth token`, the hidden `auth git-credential`, `auth
    status` with `-t`/`--show-token` in any form, `=false` and bundles such as `-at` included, and `config get` of
    `oauth_token`, which gh reads from its keyring (gh 2.107.0, read 2026-12-22); a word known only when the line runs,
    or one the option table cannot read, counts as printing (follow-up of 2026-12-22, after `--show-token=true` and
    `config get oauth_token` passed the secret check)."""
    return any(_reads_gh_credential(call, reading) for reading in _list_gh_readings(call))


def _reads_gh_credential(call: CommandCall, reading: list[int]) -> bool:
    command = _name_reading(call, reading)
    positions = _list_option_positions(call, reading)
    words = _list_option_words(call, reading)
    hides_words = call.unknown_arguments or bool(call.uncounted_words) or any(map(call.is_dynamic_word, positions))

    if command in _GH_CREDENTIAL_COMMANDS:
        return True
    elif command == _GH_AUTH_STATUS:
        options = _read_gh_options(words, _GH_AUTH_STATUS_SWITCHES, _GH_AUTH_STATUS_VALUE_OPTIONS)
        set_switches = _list_gh_switches(words, _GH_AUTH_STATUS_SWITCHES, _GH_AUTH_STATUS_VALUE_OPTIONS)

        return hides_words or options is None or bool(set_switches & _GH_TOKEN_SWITCHES)
    elif command == _GH_CONFIG_GET:
        options = _read_gh_options(words, _GH_CONFIG_GET_SWITCHES, _GH_CONFIG_GET_VALUE_OPTIONS)
        keys = [words[place] for place in options.operands] if options is not None else []

        return hides_words or options is None or _GH_TOKEN_KEY in keys
    else:
        return False


def _list_remote_repositories(folder: str | None) -> list[tuple[str, str]] | None:
    """The hosts and owners of the network remotes of a folder's repository, among which gh picks the repository a
    call names none of: a fork's upstream may be the one it picks, so a folder with another owner's remote asks
    (decision of the shared-configuration master, 2026-12-17). None when the folder is known only when the line runs,
    or cannot be entered now, since an earlier command may make it as a clone of any repository (2026-12-23); a
    folder outside any repository has none, since gh then finds no repository to write to. The repository `gh repo
    set-default` recorded for a remote counts too, since gh picks it over the remote's own address even when no remote
    holds it, as a fork's parent (review of the code, 2026-12-22)."""
    if folder is None or not _can_enter_directory(folder):
        return None
    elif _read_git_folder(folder, GIT_FOLDER_OPTION) is None:
        return []
    else:
        owners = _read_remote_owners(_read_git_output(["git", "-C", folder, *GIT_REMOTE_LIST]))
        resolved = _read_resolved_owners(_read_git_output(["git", "-C", folder, *_GIT_CONFIG_LIST]))

        return None if owners is None or resolved is None else [*owners, *resolved]


def _read_resolved_owners(listing: str | None) -> list[tuple[str, str]] | None:
    """The owners of the repositories gh recorded for the remotes in `remote.<name>.gh-resolved`: `base` means the
    remote's own address, and any other value names `[HOST/]OWNER/REPO` (gh 2.107.0 git/client.go, context/remote.go,
    read 2026-12-22); None when Git could not list its settings or a value cannot be read."""
    settings = [line.partition(_GIT_CONFIG_LIST_SEPARATOR) for line in (listing or "").splitlines()]
    values = [
        value for key, _, value in settings if _GH_RESOLVED_KEY_PATTERN.fullmatch(key) and value != _GH_RESOLVED_BASE
    ]
    owners = [_read_repository_name(value, GITHUB_HOST) for value in values]

    return None if listing is None or not all(owners) else [owner for owner in owners if owner]


def _read_remote_owners(listing: str | None) -> list[tuple[str, str]] | None:
    """The owners in a `git remote -v` listing, or None when Git could not list them or one cannot be read; a remote
    on this computer's disk is no repository gh picks."""
    lines = listing.splitlines() if listing is not None else []
    urls = dict.fromkeys(
        line.partition(GIT_REMOTE_FIELD_SEPARATOR)[2].rpartition(GIT_REMOTE_KIND_SEPARATOR)[0] for line in lines
    )
    owners = [_read_remote_owner(url) for url in urls if not is_disk_remote(url)]

    return None if listing is None or not all(owners) else [owner for owner in owners if owner]


def is_disk_remote(url: str) -> bool:
    """A remote Git reads from this computer's disk: a `file://` address, or a path, which has no colon, a slash
    before its first colon, or a Windows drive; any other address, and any `host:path` form however many folders its
    path has, is a network remote (git-clone(1) "GIT URLS", review of the code, 2026-12-21, after
    `git@github.com:someone/r.git/` was read as a path)."""
    head, separator, _ = url.partition(":")

    if GIT_REMOTE_URL_PATTERN.match(url):
        return head.lower() == GIT_FILE_SCHEME
    else:
        return not separator or PATH_SEPARATOR in head or WINDOWS_DRIVE_PATTERN.match(url) is not None


def _read_remote_owner(url: str) -> tuple[str, str] | None:
    """The host and owner of a network remote, `ssh://git@github.com/o/r.git` and `git@github.com:o/r.git` alike."""
    scp = None if GIT_REMOTE_URL_PATTERN.match(url) else GIT_REMOTE_SCP_PATTERN.fullmatch(url)
    parsed = _split_url(url) if scp is None else None
    parts = [part for part in parsed.path.split(PATH_SEPARATOR) if part] if parsed is not None else []

    if scp is not None:
        return (scp.group(1).lower(), scp.group(2).lower())
    elif parsed is not None and parsed.hostname and len(parts) >= GH_OWNER_NAME_PARTS:
        return (parsed.hostname.lower(), parts[0].lower())
    else:
        return None


def _split_url(url: str) -> SplitResult | None:
    """The parts of an address, or None for one Python cannot split, such as `ssh://[x/o/r`, whose owner is unknown
    (checklist review, 2026-12-21)."""
    try:
        return urlsplit(url)
    except ValueError:
        return None


def _hides_gh_target(call: CommandCall, positions: list[int], options: _GhOptionWords) -> bool:
    """Whether a word known only when the line runs may name the repository: any such word but the value of an option
    other than `-R`/`--repo`, which gh takes as that value whatever it holds, so `--body "$(cat …)"` names none, and
    any word that may stand for several words, which moves the words after it. A value attached to a short option
    without `=` counts only when written text comes before its unknown part, since an empty one leaves the option to
    take the next word, as `-b"$(true)" -b -Rsomeone/else` would (reviews of the code, 2026-12-17)."""
    value_places = {
        positions[found.place]
        for found in options.values
        if found.name not in GH_REPOSITORY_OPTIONS and not _may_be_empty_bare_value(found)
    }

    return (
        call.dynamic_name
        or call.unknown_arguments
        or bool(call.dynamic_words - value_places)
        or bool(call.uncounted_words)
    )


def _may_be_empty_bare_value(found: _GhOptionValue) -> bool:
    return found.is_bare and found.value.startswith(UNKNOWN_TEXT_START)


def _list_gh_targets(
    call: CommandCall,
    positions: list[int],
    options: _GhOptionWords,
    environment: Mapping[str, str],
) -> list[tuple[str, str]] | None:
    """The hosts and owners of the repositories a call names: `-R`/`--repo` and the session's `GH_REPO`, with its
    `GH_HOST` as the host of a name without one (go-gh repository.ParseWithHost), and a pull request address among its
    operands, which gh reads before any repository (pr/shared/finder.go); None when one cannot be read. A line that
    sets either variable asks before this (`moves_gh_repository`). An operand that is no address names a pull request
    or branch in the repository gh picks."""
    host = environment.get(GH_HOST_VARIABLE, GITHUB_HOST)
    variable = environment.get(GH_REPOSITORY_VARIABLE)
    operands = [call.argv[positions[place]] for place in options.operands]
    names = [found.value for found in options.values if found.name in GH_REPOSITORY_OPTIONS]
    targets = [
        *(_read_repository_name(name, host) for name in [*names, *([variable] if variable else [])]),
        *(_read_pull_request_address(operand) for operand in operands if GH_ADDRESS_SCHEME_PATTERN.match(operand)),
    ]

    return [target for target in targets if target] if all(targets) else None


def _read_repository_name(name: str, host: str) -> tuple[str, str] | None:
    """The host and owner of a repository as gh reads `-R` and `GH_REPO`: `OWNER/REPO` on `host`, `HOST/OWNER/REPO`,
    or a github.com address; any other address counts as unreadable, which makes the caller ask."""
    address = GH_REPOSITORY_ADDRESS_PATTERN.fullmatch(name)
    parts = name.split(PATH_SEPARATOR)
    is_address = any(mark in name for mark in GH_ADDRESS_MARKS)

    if address:
        return (GITHUB_HOST, address.group(1).lower())
    elif not is_address and len(parts) == GH_OWNER_NAME_PARTS and all(parts):
        return (host.lower(), parts[0].lower())
    elif not is_address and len(parts) == GH_HOST_OWNER_NAME_PARTS and all(parts):
        return (parts[0].lower(), parts[1].lower())
    else:
        return None


def _read_pull_request_address(address: str) -> tuple[str, str] | None:
    """The host and owner of a pull request address as gh's ParseURL reads it, user and port aside
    (pr/shared/finder.go); None for one it does not read as a pull request's."""
    match = GH_PULL_REQUEST_ADDRESS_PATTERN.fullmatch(address)

    return (match.group(1).lower(), match.group(2).lower()) if match else None


def is_own_github_owner(owner: str, environment: Mapping[str, str]) -> bool:
    """Whether the account gh is signed in to on github.com is this owner, read from gh's own settings without a
    network call; GitHub names do not depend on case (decision 2026-12-06: `남의 저장소는 그대로 묻음`). A relative
    settings folder counts as another owner's, since gh reads it from the folder the line runs in (code review,
    2026-12-22)."""
    return _reads_gh_settings_here(environment) and _is_own_repository((GITHUB_HOST, owner.lower()), environment)


def has_only_own_remotes(folder: str | None, environment: Mapping[str, str]) -> bool:
    """Whether a folder is in a repository whose network remotes, among which gh picks the one a call names none of, all
    belong to the signed-in github.com account; False when the folder is known only when the line runs, outside any
    repository, or Git cannot list its remotes (code review, 2026-12-22)."""
    is_repository = folder is not None and _read_git_folder(folder, GIT_FOLDER_OPTION) is not None
    remotes = _list_remote_repositories(folder) if is_repository else None

    return (
        remotes is not None
        and _reads_gh_settings_here(environment)
        and all(_is_own_repository(target, environment) for target in remotes)
    )


def _is_own_repository(target: tuple[str, str], environment: Mapping[str, str]) -> bool:
    host, owner = target
    login = _read_github_login(_read_gh_configuration(environment))

    return host.removeprefix(GH_WWW_PREFIX) == GITHUB_HOST and login is not None and owner == login


def changes_gh_default_repository(call: CommandCall) -> bool:
    """`gh repo set-default` other than `--view`, which changes the repository later gh calls in the folder pick
    (review of the code, 2026-12-17)."""
    readings = list_gh_command_readings(call.argv) if _is_gh_call(call) else []
    commands = {_name_gh_command([call.argv[index] for index in reading]) for reading in readings}

    return GH_SET_DEFAULT_COMMAND in commands and not any(word in GH_VIEW_OPTIONS for word in call.argv)


def _is_gh_call(call: CommandCall) -> bool:
    return _names_gh_program(call) and not call.dynamic_name


def _names_gh_program(call: CommandCall) -> bool:
    """Whether the program's name ends in gh's, whatever its case, which macOS's file system ignores, and whatever
    folder a word known only when the line runs names (review of the code, 2026-12-22, after `GH auth token` passed);
    for checks that ask, not for those that let a call pass."""
    return bool(call.argv) and os.path.basename(call.argv[0]).casefold() in GH_EXECUTABLES


@dataclass(frozen=True)
class _GhOptionValue:
    """A value option's name, the position of the word its value is in, the value, and whether the value is attached to
    a short option without `=` (`is_bare`), where an empty value leaves the option to take the next word."""

    name: str
    place: int
    value: str
    is_bare: bool


@dataclass(frozen=True)
class _GhOptionWords:
    """The value options one gh command's words give, and the positions of the words no option reads."""

    values: list[_GhOptionValue]
    operands: list[int]


@dataclass(frozen=True)
class _GhOption:
    """One option word as pflag reads it: the value option it ends in, none for switches alone, the value written in
    it, whether that value is attached without `=`, and whether the value is the next word instead."""

    name: str | None
    value: str
    is_bare: bool
    takes_next: bool


_GH_SWITCHES_ONLY = _GhOption(None, "", False, False)


def _read_gh_options(
    words: list[str],
    switches: frozenset[str],
    value_options: frozenset[str],
) -> _GhOptionWords | None:
    """The words of one gh command read as pflag reads them, or None when a word is an option the command does not
    have, an option lacks its value, or `--` ends the options, which the guards do not follow."""
    found: list[_GhOptionValue] = []
    operands = []
    index = 0

    while index < len(words):
        is_option = _is_option(words[index])
        option = _read_gh_option(words[index], switches, value_options) if is_option else None
        lacks_value = option is not None and option.takes_next and index + 1 == len(words)

        if words[index] == OPTION_END or (is_option and option is None) or lacks_value:
            return None
        elif option is None:
            operands.append(index)
            index += 1
        elif option.name is not None and option.takes_next:
            found.append(_GhOptionValue(option.name, index + 1, words[index + 1], False))
            index += 2
        elif option.name is not None:
            found.append(_GhOptionValue(option.name, index, option.value, option.is_bare))
            index += 1
        else:
            index += 1
    return _GhOptionWords(found, operands)


def _read_gh_option(word: str, switches: frozenset[str], value_options: frozenset[str]) -> _GhOption | None:
    name, separator, value = word.partition(GH_OPTION_VALUE_SEPARATOR)
    is_long = word.startswith(LONG_OPTION_PREFIX)

    if is_long and name in switches:
        return _GH_SWITCHES_ONLY
    elif is_long and name in value_options:
        return _GhOption(name, value, False, not separator)
    elif is_long:
        return None
    else:
        return _read_gh_short_options(word[1:], switches, value_options)


def _read_gh_short_options(
    letters: str,
    switches: frozenset[str],
    value_options: frozenset[str],
) -> _GhOption | None:
    """A bundle of short options, which pflag reads letter by letter until one takes a value: the rest of the word,
    after an `=` right after the letter, or else the next word; an `=` after a switch gives that switch its value
    (pflag parseSingleShortArg)."""
    stop = next(
        (place for place, letter in enumerate(letters) if f"{OPTION_PREFIX}{letter}" not in switches),
        len(letters),
    )
    name = f"{OPTION_PREFIX}{letters[stop]}" if stop < len(letters) else None
    rest = letters[stop + 1 :]
    is_bare = not rest.startswith(GH_OPTION_VALUE_SEPARATOR) or len(rest) == 1
    attached = rest if is_bare else rest.removeprefix(GH_OPTION_VALUE_SEPARATOR)
    gives_switch_value = stop > 0 and letters[stop : stop + 1] == GH_OPTION_VALUE_SEPARATOR

    if name is None or gives_switch_value:
        return _GH_SWITCHES_ONLY
    elif name in value_options:
        return _GhOption(name, attached, is_bare and bool(attached), not attached)
    else:
        return None


@functools.cache
def _read_github_login(configuration: tuple[str | None, ...]) -> str | None:
    """The account gh is signed in to on github.com, lowercase, read from gh's own settings without a network call;
    none when gh cannot say, which makes the caller ask. `configuration` keys the cache only."""
    try:
        result = subprocess.run(
            GH_LOGIN_COMMAND,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    else:
        login = result.stdout.strip().lower() if result.returncode == 0 else ""

        return login if GH_LOGIN_PATTERN.fullmatch(login) else None


def _list_gh_word_readings(
    argv: list[str],
    takes_word: Callable[[list[str]], bool],
) -> set[tuple[tuple[int, ...], int]]:
    """Each way gh may find its command words, as cobra does: at each level it removes the words taken so far, reads
    the rest again from the start with that level's options, and takes the first other word while `takes_word`
    accepts the words taken so far with it. An option gh may not define at a level may take the next word as its
    value or not, so both readings count. Each reading holds the positions of the words taken and the position where
    finding stopped."""
    readings: set[tuple[tuple[int, ...], int]] = set()
    pending: list[tuple[int, tuple[int, ...]]] = [(1, ())]
    seen: set[tuple[int, tuple[int, ...]]] = set()

    while pending:
        current = pending.pop()
        index, words = current
        is_done = index >= len(argv) or argv[index] == OPTION_END

        seen.add(current)
        if is_done:
            readings.add((words, index))
        elif _is_option(argv[index]):
            steps = _list_gh_option_steps(argv[index], not words)
            following = [(_move_gh_position(index, step, words), words) for step in steps]

            pending.extend(state for state in following if state not in seen)
        elif takes_word([*(argv[position] for position in words), argv[index]]):
            taken = (*words, index)

            pending.append((_move_gh_position(0, 1, taken), taken))
        else:
            readings.add((words, index))
    return readings


def _move_gh_position(index: int, step: int, words: tuple[int, ...]) -> int:
    """The position `step` words after `index`, counting only words not taken as command words, since gh removes
    each command word before it reads the rest again."""
    position = index

    for _ in range(step):
        position += 1
        while position in words:
            position += 1
    return position


def _is_short_gh_path(words: list[str]) -> bool:
    return len(words) <= GH_COMMAND_PATH_LENGTH


def _is_unknown_gh_command(word: str) -> bool:
    """A first word gh finds no command for: no alias, no installed extension, no official extension stub, which
    offers to install its extension instead of printing help (gh 2.107.0 pkg/extensions/official.go), and no hidden
    command such as cobra's `__complete`, which reads `--help` as a word."""
    return (
        not _is_option(word)
        and not word.startswith(GH_HIDDEN_COMMAND_PREFIX)
        and not any(separator in word for separator in GH_WORD_SEPARATORS)
        and word not in GH_OFFICIAL_EXTENSION_STUBS
        and not _is_installed_gh_extension(word)
        and read_gh_alias(word) is None
    )


def _is_installed_gh_extension(name: str) -> bool:
    """gh looks for extensions only in its data folder's `extensions`, as `gh-<name>`, and never on the search
    path (gh 2.107.0 extension manager and go-gh 2.17.1 DataDir, read 2026-12-17). A relative data folder counts as
    holding one, since gh reads it from the folder the line runs in, which the hook may not share."""
    data_folder = os.environ.get(GH_DATA_HOME_VARIABLE)
    local_data = os.environ.get(GH_LOCAL_DATA_VARIABLE) if os.name == WINDOWS_OS_NAME else None
    base = (
        Path(data_folder, GH_FOLDER_NAME)
        if data_folder
        else Path(local_data, GH_WINDOWS_DATA_FOLDER)
        if local_data
        else Path.home().joinpath(*GH_DEFAULT_DATA_PARTS)
    )
    extension = base / GH_EXTENSIONS_FOLDER_NAME / f"{GH_EXTENSION_PREFIX}{name}"

    return not base.is_absolute() or os.path.lexists(extension)


def _names_gh_command(words: list[str]) -> bool:
    """Whether the words name one of gh's own commands: a top-level name, or a subcommand of the group before it."""
    *group, last = words

    if group:
        return last in GH_SUBCOMMANDS.get(_name_gh_command(group), frozenset())
    else:
        return last in GH_BUILTIN_COMMANDS or last in GH_COMMAND_ALIASES


def _name_gh_command(words: list[str]) -> tuple[str, ...]:
    """The command path with a top-level alias such as `cs` replaced by its command; only top-level groups have one."""
    if words:
        return (GH_COMMAND_ALIASES.get(words[0], words[0]), *words[1:])
    else:
        return ()


def _reads_gh_help(argv: list[str], words: tuple[int, ...], stop: int) -> bool:
    """`gh help` about what `_names_gh_help_subject` accepts, since gh runs an extension it is asked about with
    `--help` added; or one of gh's own commands, other than those that read their words themselves, with `--help`
    as a flag in the words left for it."""
    command = _name_gh_command([argv[index] for index in words])
    arguments = [argv[index] for index in range(1, len(argv)) if index not in words]

    if command == (GH_HELP_COMMAND,):
        return _names_gh_help_subject([*argv[:1], *arguments])
    else:
        return (
            _finds_gh_command(argv, words, stop)
            and command not in GH_FORWARDING_COMMANDS
            and _has_gh_help_flag(arguments)
        )


def _names_gh_help_subject(line: list[str]) -> bool:
    """What `gh help` is asked about, read as a command line of its own: gh itself, a help topic, or one of gh's own
    commands. An option may change what it reads, so a line with one never counts."""
    arguments = line[1:]
    readings = _list_gh_word_readings(line, _names_gh_command)
    is_topic = len(arguments) == 1 and arguments[0] in GH_HELP_TOPICS
    has_option = any(_is_option(argument) for argument in arguments)

    return not has_option and (is_topic or all(_finds_gh_command(line, words, stop) for words, stop in readings))


def _finds_gh_command(argv: list[str], words: tuple[int, ...], stop: int) -> bool:
    """Whether finding ended on one of gh's own commands: on the last word, or on a command that takes no
    subcommand, so the next word is its argument. A word after gh itself or a command group may name an alias, an
    extension, or a subcommand newer than the list."""
    command = _name_gh_command([argv[index] for index in words])
    stops_on_word = stop < len(argv) and argv[stop] != OPTION_END
    is_group = not command or command in GH_SUBCOMMANDS

    return not stops_on_word or not is_group


def _has_gh_help_flag(arguments: list[str]) -> bool:
    """Whether `--help` stands as a flag in a command's words, before `--`. The flag parser gives an option that
    takes a value the next word whatever it looks like, and a short group such as `-ch` may end in one, so only the
    first word, a word that is not an option, or a long option with its value attached before `--help` keeps it a
    flag. `--help=<value>` anywhere may turn it off, since an option before `--` may take `--` as its value and
    leave the words after it to the flag parser."""
    end = arguments.index(OPTION_END) if OPTION_END in arguments else len(arguments)
    flags = [index for index in range(end) if arguments[index] == GH_HELP_OPTION]
    sets_help_value = any(argument.startswith(GH_HELP_VALUE_PREFIX) for argument in arguments)

    return not sets_help_value and any(index == 0 or not _may_take_gh_value(arguments[index - 1]) for index in flags)


def _may_take_gh_value(word: str) -> bool:
    has_attached_value = word.startswith(LONG_OPTION_PREFIX) and GH_OPTION_VALUE_SEPARATOR in word

    return _is_option(word) and word != GH_HELP_OPTION and not has_attached_value


def _list_gh_option_steps(option: str, is_top_level: bool) -> tuple[int, ...]:
    """An option that may take the next word as its value may be read both ways, as cobra reads an option it does
    not know; a repository option always takes it. Where gh finds commands it defines `--help` as a switch at every
    level and `--version` at the top level only, and `-h` nowhere, so `-h` may take a word too."""
    switches = GH_TOP_SWITCH_OPTIONS if is_top_level else GH_SWITCH_OPTIONS
    is_bare = option.startswith(LONG_OPTION_PREFIX) or len(option) == GH_SHORT_OPTION_LENGTH
    may_take_value = is_bare and GH_OPTION_VALUE_SEPARATOR not in option and option not in switches

    if may_take_value:
        return GH_OPTION_STEPS[1:] if option in GH_REPOSITORY_OPTIONS else GH_OPTION_STEPS
    else:
        return GH_OPTION_STEPS[:1]


def _find_gh_command_position(argv: list[str]) -> int:
    """The position of gh's command word, after the repository options gh accepts before it."""
    index = 1

    while index < len(argv) and _is_option(argv[index]):
        index += 2 if argv[index] in GH_REPOSITORY_OPTIONS else 1
    return index


def list_git_config_changes(arguments: list[str]) -> list[GitConfigChange]:
    """The settings a `git config` call writes or removes, from the words after `config`; none when it only reads.

    Both the action options (`--unset`) and the subcommands of Git 2.46 (`unset`) are read, and a call
    with no action sets its second word as the value of its first.
    """
    actions: list[str] = []
    positionals: list[str] = []
    index = 0

    while index < len(arguments):
        argument = arguments[index]
        is_subcommand = not (actions or positionals) and argument in _GIT_CONFIG_SUBCOMMANDS

        if argument == OPTION_END:
            positionals.extend(arguments[index + 1 :])
            break
        elif argument in _GIT_CONFIG_ACTIONS or is_subcommand:
            actions.append(argument)
        elif argument in _GIT_CONFIG_OPTIONS_WITH_VALUE:
            index += 1
        elif not _is_option(argument):
            positionals.append(argument)
        index += 1
    return _read_git_config_changes(actions[0] if actions else "", positionals)


def _read_git_config_changes(action: str, positionals: list[str]) -> list[GitConfigChange]:
    if action in _GIT_CONFIG_READING_ACTIONS or (not action and len(positionals) < 2):
        return []
    elif action in _GIT_CONFIG_EDIT_ACTIONS:
        return [GitConfigChange(None, None)]
    elif action in _GIT_CONFIG_SECTION_ACTIONS:
        return [GitConfigChange(name, None) for name in positionals[:2]]
    elif action in _GIT_CONFIG_UNSET_ACTIONS:
        return [GitConfigChange(name, None) for name in positionals[:1]]
    elif len(positionals) >= 2:
        return [GitConfigChange(positionals[0], positionals[1])]
    else:
        return []


def read_gh_alias(name: str) -> str | None:
    """The alias gh defines under a name, read once for each gh configuration with `gh alias list`."""
    return _read_gh_aliases(_read_gh_configuration(os.environ)).get(name)


@functools.cache
def _read_gh_aliases(configuration: tuple[str | None, ...]) -> dict[str, str]:
    """`configuration` keys the cache only. A missing gh means no aliases; any other failure raises, since an alias
    the list hides could run a merge."""
    try:
        result = subprocess.run(
            GH_ALIAS_LIST_COMMAND,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return {}
    except (OSError, subprocess.SubprocessError) as error:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE) from error
    if result.returncode == 0:
        return _parse_gh_alias_list(result.stdout)
    else:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE)


def _parse_gh_alias_list(text: str) -> dict[str, str]:
    """Read the YAML map `gh alias list` prints: plain, quoted, and block values."""
    aliases: dict[str, str] = {}
    lines = text.splitlines()
    index = 0

    while index < len(lines):
        match = GH_ALIAS_LINE_PATTERN.match(lines[index])
        block: list[str] = []

        index += 1
        if match is None:
            raise GhAliasReadError(GH_ALIAS_READ_FAILURE)
        else:
            while index < len(lines) and lines[index][:1].isspace():
                block.append(lines[index].strip())
                index += 1
            aliases[match.group(1)] = _read_gh_alias_value(match.group(2) or "", block)
    return aliases


def _read_gh_alias_value(value: str, block: list[str]) -> str:
    if value.startswith(GH_BLOCK_INDICATORS):
        return ("\n" if value.startswith(GH_LITERAL_BLOCK) else " ").join(block)
    elif value.startswith(GH_SINGLE_QUOTE) and value.endswith(GH_SINGLE_QUOTE) and len(value) > 1:
        return value[1:-1].replace(GH_SINGLE_QUOTE * 2, GH_SINGLE_QUOTE)
    elif value.startswith(GH_DOUBLE_QUOTE):
        return _read_gh_double_quoted(value)
    else:
        return value


def _read_gh_double_quoted(value: str) -> str:
    try:
        decoded = json.loads(value)
    except ValueError as error:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE) from error
    if isinstance(decoded, str):
        return decoded
    else:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE)


def _fill_gh_alias(value: _Argument, rest: list[_Argument]) -> list[_Argument]:
    """The words gh runs for an alias: with a `$` in its text the call's words fill `$1`, `$2` and are used up,
    otherwise they follow the text. A word known only when it runs makes every word so, as it may split."""
    has_placeholders = "$" in value.text
    text = value.text
    dynamic = value.dynamic or any(argument.dynamic or not argument.count_known for argument in rest)

    for number, argument in enumerate(rest, start=1):
        text = text.replace(f"${number}", argument.text) if has_placeholders else text
    words = _make_split_arguments(text, dynamic)

    return words if has_placeholders else [*words, *rest]


def _read_gh_alias_definition(expansion: _Argument, stdin_texts: list[_Argument], is_shell: bool) -> _Argument:
    """The text `gh alias set` stores: `-` reads it from standard input, and `--shell` marks a shell alias."""
    reads_input = expansion.text == GH_STANDARD_INPUT
    hides_input = not stdin_texts or any(text.dynamic for text in stdin_texts)
    is_unknown = expansion.dynamic or (reads_input and hides_input)
    text = "".join(text.text for text in stdin_texts).strip() if reads_input else expansion.text
    marked = f"{SHELL_ALIAS_MARK}{text}" if is_shell and not text.startswith(SHELL_ALIAS_MARK) else text

    return _Argument(marked, False, is_unknown, marked)


def _make_configured_argument(text: str | None) -> _Argument | None:
    """A value read from the configuration or the environment, which the line itself does not hide."""
    return _make_literal_argument(text) if text is not None else None


def _make_literal_argument(text: str) -> _Argument:
    return _Argument(text, False, False, text)


def _make_hidden_argument() -> _Argument:
    return _Argument(DYNAMIC_PLACEHOLDER, False, True, DYNAMIC_PLACEHOLDER)


def _make_attributed_argument(math_letters: frozenset[str], shapes_text: bool) -> _Argument:
    """The value of a name a declaration gave an attribute, known only when the line runs: a number for one that
    reads its values as math, which keeps only the number, unless the declaration also gives zsh an output base or a
    width, as `typeset -i 16 -R 2` gives `FF` for 255, and otherwise text the hook cannot know (checked in zsh 5.9,
    2026-12-03)."""
    is_number = bool(math_letters) and not shapes_text

    return dataclasses.replace(
        _make_hidden_argument(),
        attributed=True,
        math_letters=math_letters,
        texts_known=is_number,
        whole_number=is_number,
    )


def _make_declared_argument(
    assigned: _Argument | None,
    is_append: bool,
    name: str,
    state: _ExpansionState,
) -> _Argument:
    """The value a declaration the hook cannot follow gives a name, such as `local` outside a function, which bash
    refuses and zsh takes: the value written or the one before, its texts known when theirs are, while an append
    joins the two into text neither may hold."""
    if is_append:
        return _make_hidden_argument()
    else:
        return _make_unsure_argument(_read_variable(name, state), assigned)


def _make_open_argument() -> _Argument:
    """A word known only when the line runs that may stand for any number of words."""
    return dataclasses.replace(_make_hidden_argument(), count_known=False)


def _make_split_arguments(text: str, dynamic: bool) -> list[_Argument]:
    """The words an unquoted text splits into, each known only when it runs when the text is."""
    return [_Argument(word, False, dynamic, word) for word in _split_words(text)]


def _make_env_split_arguments(text: str, dynamic: bool) -> list[_Argument]:
    """The words `env -S` splits its text into, also given attached as `-S'...'`: env fills in `${NAME}` itself
    when it runs, so a word holding one is known only then (`man env`, macOS, read 2026-11-30; review of the code,
    2026-11-30)."""
    arguments = _make_split_arguments(text, dynamic)

    return [
        dataclasses.replace(argument, dynamic=argument.dynamic or ENV_VARIABLE_START in argument.text)
        for argument in arguments
    ]


def _split_assigned_argument(argument: _Argument) -> tuple[str, _Argument]:
    name, value = _split_assignment(argument.text)

    return name, dataclasses.replace(argument, text=value, unquoted_prefix=value)


def _split_program_assignment(argument: _Argument) -> tuple[str, _Argument]:
    """The name and value of a word `env` or `sudo` sets for the program it runs: the text before its first `=`, as
    written, since neither reads an array element or `+=`, as `env 'F[0]=x'` sets a variable named `F[0]` (macOS env
    and sudo, 2026-12-23)."""
    name, _, value = argument.text.partition(ASSIGNMENT_SEPARATOR)

    return name, dataclasses.replace(argument, text=value, unquoted_prefix=value)


def _split_program_assignments(words: list[_Argument]) -> tuple[list[tuple[str, _Argument]], list[_Argument]]:
    """The variables `env` or `sudo` sets from the words before the program's name, and the words from it on."""
    count = len(list(itertools.takewhile(_is_program_assignment, words)))

    return [_split_program_assignment(word) for word in words[:count]], words[count:]


def _give_program_variables(state: _ExpansionState, assigned: list[tuple[str, _Argument]]) -> _ExpansionState:
    """The state a program `env` or `sudo` runs reads, with the variables the line gives it and those they set, of
    which a shell the program starts reads only the ones with a name a shell takes."""
    named = {name: value for name, value in assigned if _is_name(name)}

    return dataclasses.replace(
        state,
        variables={**state.variables, **state.command_variables, **named},
        command_variables={},
    )


def _add_write_targets(call: CommandCall, targets: list[_Argument], cwd: str | None) -> CommandCall:
    """Add a command's redirection targets to a call it runs, keeping which of them are known only when it runs. The
    shell opens them before the command runs, so a call in another folder, as after a `cd` inside `bash -c`, gets
    the relative ones joined to the folder the command started in."""
    readings = [
        (target, text) for target in targets for text in _list_tilde_readings(target.text, _may_name_tilde(target))
    ]
    start = len(call.write_targets)
    dynamic = {start + offset for offset, (target, _) in enumerate(readings) if target.dynamic}
    texts = [_join_write_target(cwd, text) if call.cwd != cwd else text for _, text in readings]

    return dataclasses.replace(
        call,
        write_targets=[*call.write_targets, *texts],
        dynamic_write_targets=call.dynamic_write_targets | dynamic,
    )


def _may_name_tilde(argument: _Argument) -> bool:
    return argument.quotes_tilde or argument.unsure_tilde


def _list_tilde_readings(text: str, may_name_folder: bool) -> list[str]:
    """A word as the guards read it, and also as a folder named `~` where the call runs when the line quotes its
    leading `~` or the shells read it apart."""
    return [text, os.path.join(os.curdir, text)] if may_name_folder else [text]


def _add_input_files(call: CommandCall, sources: list[_Argument], cwd: str | None) -> CommandCall:
    """Add the files a command's `<` redirections feed to a call it runs, opened like its write targets before the
    command runs."""
    texts = [_join_write_target(cwd, source.text) if call.cwd != cwd else source.text for source in sources]

    return dataclasses.replace(call, input_files=[*call.input_files, *texts]) if texts else call


def _add_user_origin(origin: str, wrapper: str) -> str:
    """The origin of the calls a wrapper runs: a wrapper that runs them as another user adds its own part."""
    part = f"{USER_ORIGIN_PREFIX}{wrapper}"

    if wrapper not in USER_SWITCHING_WRAPPERS:
        return origin
    elif origin:
        return f"{origin}{ORIGIN_SEPARATOR}{part}"
    else:
        return part


def _join_write_target(cwd: str | None, target: str) -> str:
    return os.path.join(cwd, target) if cwd is not None and is_relative_path(target) else target


def is_relative_path(path: str) -> bool:
    """Whether a path is taken from the folder a command runs in, `~` counting as absolute."""
    return not os.path.isabs(os.path.expanduser(path))


def _describe_temp_file(state: _ExpansionState) -> str:
    """The text a `$(mktemp)` stands for: the temporary folder the line or the environment sets, or `/tmp` without
    one, with a name known only when it runs."""
    folder = _read_variable(TEMP_DIRECTORY_VARIABLE, state)

    if folder is None:
        return f"{DEFAULT_TEMP_DIRECTORY}/{UNKNOWN_MARK}"
    elif folder.dynamic or not os.path.isabs(folder.text):
        return UNKNOWN_MARK
    else:
        return f"{folder.text.rstrip('/')}/{UNKNOWN_MARK}"


def _read_variable(name: str, state: _ExpansionState) -> _Argument | None:
    """A variable as the line sets it, keeping whether its value is known only when the line runs, else as the
    environment does; the shell keeps `PWD` at the folder it is in, and `OLDPWD` is known only when it runs. Once the
    line declares a name reference (`declare -n`), an assignment through it may change any variable, so each is known
    only when the line runs. A secret-looking name is known only when the line runs wherever it is set, so no hook
    shows its value (plan-secret-mask-v2, 2026-12-01). `$_` is the last word of the command the shell ran before, as
    the line sets it; the hook process's own `_` tells nothing of it. Only the special variables bash and zsh both set
    to a number whatever the environment holds count as numbers, since bash 3.2 takes `UID` and `GID` and zsh takes
    `BASHPID` from the environment (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""
    if NAME_REFERENCE_KEY in state.variables or is_secret_variable_name(name):
        return None
    elif name == LAST_ARGUMENT_NAME:
        return state.variables.get(LAST_ARGUMENT_NAME)
    elif name in state.variables:
        return state.variables[name]
    elif name == PWD_VARIABLE:
        return _make_configured_argument(state.cwd)
    elif name == OLDPWD_VARIABLE:
        return state.variables.get(_PREVIOUS_FOLDER_KEY)
    elif name in NUMBER_VARIABLES:
        return _make_number_argument()
    else:
        return _make_configured_argument(state.environment.get(name))


def find_literal_folder(path: str, folder: str | None) -> str | None:
    """The folder that the literal part of a path, before its first part known only when the line runs, names: from
    `folder` for a relative path, and None when that folder is unknown."""
    literal = _expand_tilde(path.split(UNKNOWN_TEXT_START, 1)[0], folder)
    parent = literal.rpartition(os.sep)[0] if literal is not None else ""

    if literal is None:
        return None
    elif os.path.isabs(literal):
        return parent or os.sep
    elif folder is not None:
        return os.path.normpath(os.path.join(folder, parent)) if parent else folder
    else:
        return None


def join_directory(base: str | None, path: str) -> str | None:
    expanded = _expand_tilde(path, base)

    if not path or "$" in path or expanded is None:
        return None
    elif os.path.isabs(expanded):
        return os.path.normpath(expanded)
    elif base:
        return os.path.normpath(os.path.join(base, expanded))
    else:
        return None


def _expand_tilde(path: str, base: str | None) -> str | None:
    """A path with its leading `~` form expanded: `~+` is the folder the shell is in, and a form the hook cannot
    expand is None, as `~-`, the folder before, zsh's `~1`, a folder-stack place, or a name no user has, which may be
    one of zsh's named folders (bash 3.2 and zsh 5.9, 2026-12-23)."""
    head, _, rest = path.partition(os.sep)
    expanded = os.path.expanduser(path)

    if head == CURRENT_FOLDER_TILDE:
        return os.path.join(base, rest) if base is not None else None
    elif expanded.startswith(HOME_TILDE):
        return None
    else:
        return expanded


def _read_cd_operands(name: str, words: list[_Argument]) -> list[_Argument] | None:
    """The folder words of a `cd`, `chdir`, `pushd`, or `popd`, after the options both bash and zsh take, `-L` and
    `-P` of `cd`, and a `--` that ends them; None when the shells read a word differently: another option, which one
    of them refuses or reads otherwise, as zsh's `-q` or bash's `pushd -n`, a word that starts with `-` and is no
    option, which zsh takes as a folder, or a folder-stack place such as `-1` or `+1`, which zsh's `pushd` takes as
    one even after `--` (bash 3.2 and zsh 5.9, 2026-12-23)."""
    start = next(
        (index for index, word in enumerate(words) if not _is_option(word.text) or word.text == OPTION_END), len(words)
    )
    operands = words[start + 1 :] if words[start : start + 1] and words[start].text == OPTION_END else words[start:]
    has_known_options = all(
        name not in FOLDER_STACK_NAMES and CD_OPTION_PATTERN.fullmatch(word.text) and not word.dynamic
        for word in words[:start]
    )
    has_stack_place = any(FOLDER_STACK_PLACE_PATTERN.fullmatch(word.text) for word in operands)

    return operands if has_known_options and not has_stack_place else None


def _is_unsure_cd_target(target: str, assignments: list[tuple[str, str]], state: _ExpansionState) -> bool:
    """Whether a `cd` to a written folder may reach another than the one it names: `-`, the folder before; `~` once
    the line sets `HOME`; or a relative folder a `CDPATH` or zsh's `cdpath` may find first, which bash searches
    before the folder the shell is in (bash 3.2 and zsh 5.9, 2026-12-23)."""
    set_names = _list_set_names(assignments, state)
    is_home_changed = not set_names.isdisjoint({HOME_VARIABLE, NAME_REFERENCE_KEY}) and target.startswith(HOME_TILDE)
    is_searched = not os.path.isabs(target) and not target.startswith(HOME_TILDE)
    is_searched = is_searched and target.split(os.sep, 1)[0] not in CD_UNSEARCHED_STARTS

    return target == CD_PREVIOUS_DIRECTORY or is_home_changed or (_has_cd_search(set_names, state) and is_searched)


def _list_set_names(assignments: list[tuple[str, str]], state: _ExpansionState) -> set[str]:
    return {*_list_line_variables(state), *state.command_variables, *(name for name, _ in assignments)}


def _list_line_variables(state: _ExpansionState) -> frozenset[str]:
    """The names the line set, with `NAME_REFERENCE_KEY` once math or a zsh builtin gave a value to a name only the
    run knows, which sits under a key of its own so that no value the line set before goes unknown (review of plan
    v2, 2026-12-27)."""
    names = frozenset(state.variables) - _READING_KEYS - {_ANY_NAME_BOUND_KEY}

    return names | {NAME_REFERENCE_KEY} if _ANY_NAME_BOUND_KEY in state.variables else names


def _has_cd_search(set_names: set[str], state: _ExpansionState) -> bool:
    """Whether `cd` may search a `CDPATH` or zsh's `cdpath`: the line sets one, or a name reference that may reach
    one, or the session holds one."""
    has_search_names = not set_names.isdisjoint({*CD_SEARCH_VARIABLES, NAME_REFERENCE_KEY})

    return has_search_names or bool(state.environment.get(CD_SEARCH_PATH_VARIABLE))


def _moves_by_autocd(arguments: list[_Argument], state: _ExpansionState) -> bool:
    """Whether zsh's `autocd`, which the user's shell turns on, may run a command as a `cd`: a lone written word that
    names a folder, or that a `CDPATH` may find, and no builtin or program the search path finds. zsh does so only
    for commands it reads from its input, as in a terminal, not for `zsh -c` text, which the AI tools run, so a word
    only the run knows, which would leave the folder unknown for each command after it there, counts as a program
    (zsh 5.9, 2026-12-23)."""
    name = arguments[0]
    folders = (join_directory(folder, name.text) for folder in _list_folders(state))
    names_folder = any(folder is not None and os.path.isdir(folder) for folder in folders)
    is_searched = PATH_SEPARATOR not in name.text and _has_cd_search(_list_set_names([], state), state)
    is_command = name.text in SHELL_BUILTIN_NAMES or (
        PATH_SEPARATOR not in name.text and shutil.which(name.text) is not None
    )

    return len(arguments) == 1 and not name.dynamic and (names_folder or is_searched) and not is_command


def _move_by_autocd(name: _Argument, assignments: list[tuple[str, str]], state: _ExpansionState) -> None:
    """A folder name zsh's `autocd` runs as a `cd` leaves the shell there or, when that fails, where it was; one a
    `CDPATH` may find leaves the folder unknown, as for `cd`."""
    if _is_unsure_cd_target(name.text, assignments, state):
        state.forget_folder()
    else:
        state.move_or_stay(name)


def read_git_alias(work_dir: str | None, name: str) -> str | None:
    location = ["-C", work_dir] if work_dir else []
    command = ["git", *location, "config", "--get", f"alias.{name}"]

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        raise GitAliasLookupError(name) from error
    if result.returncode == GIT_CONFIG_FOUND:
        return result.stdout.strip() or None
    elif result.returncode == GIT_CONFIG_NOT_FOUND:
        return None
    else:
        raise GitAliasLookupError(name)


class GitAliasLookupError(Exception):
    """Git could not say whether the alias exists, as when it fails or the settings cannot be read."""


def _list_git_settings_files(work_dir: str) -> list[str] | None:
    """The files Git reads settings from in a folder: those `git config --list --show-origin` names, the files their
    `include.path` and `includeIf.*.path` entries name, which Git reads once they exist, and the repository's `.git`
    file and `commondir`, which choose a linked worktree's settings (plan-parser-gaps 7, 2026-12-02); None when Git
    cannot list them. Git names the repository's files from its top folder, or from the Git folder of a bare
    repository, whatever folder it runs in (review of the code, 2026-12-03)."""
    listing = _read_git_output(["git", "-C", work_dir, "config", "--list", "--show-origin", "-z"])
    git_folder = _read_git_folder(work_dir, GIT_FOLDER_OPTION)
    top_folder = _read_git_folder(work_dir, GIT_TOP_FOLDER_OPTION)
    layout_files = [
        *([os.path.join(top_folder, GIT_FOLDER_FILE)] if top_folder else []),
        *([os.path.join(git_folder, GIT_COMMON_FOLDER_FILE)] if git_folder else []),
    ]
    origin_folder = top_folder or git_folder or work_dir
    origin_files = _list_origin_files(listing, origin_folder) if listing is not None else []

    return None if listing is None else list(dict.fromkeys([*origin_files, *layout_files]))


def _read_git_folder(work_dir: str, option: str) -> str | None:
    output = _read_git_output(["git", "-C", work_dir, "rev-parse", option])
    folder = output.strip() if output is not None else ""

    return folder or None


def _list_origin_files(listing: str, work_dir: str) -> list[str]:
    """The settings files a `git config --list --show-origin -z` listing names, each from the folder Git names them
    from, and the files their include entries name, from the including file's folder."""
    fields = listing.split("\0")
    files: list[str] = []

    for origin, entry in zip(fields[0::2], fields[1::2]):
        key, _, value = entry.partition("\n")
        path = os.path.join(work_dir, origin[len(GIT_SETTINGS_ORIGIN_PREFIX) :])

        if origin.startswith(GIT_SETTINGS_ORIGIN_PREFIX):
            files.append(path)
        if origin.startswith(GIT_SETTINGS_ORIGIN_PREFIX) and GIT_INCLUDE_KEY_PATTERN.fullmatch(key):
            files.append(os.path.join(os.path.dirname(path), os.path.expanduser(value)))
    return files


def _read_git_output(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    else:
        return result.stdout if result.returncode == 0 else None


def _mark_unread(call: CommandCall, is_unread: bool) -> CommandCall:
    return dataclasses.replace(call, runs_unread_code=True) if is_unread else call


def _make_unknown_text() -> _Argument:
    return _Argument("", False, True, "")


def _list_line_changed_targets(call: CommandCall) -> list[_Argument]:
    """The files a call changes besides its redirections; a patch the hook cannot read changes files only the run
    names, so any file the line runs later may hold what it wrote."""
    try:
        paths = [path for path in call.list_filled_files() if path not in call.write_targets]
    except PatchError:
        return [_make_unknown_text()]
    else:
        return [_Argument(path, False, call.is_dynamic_text(path), "") for path in paths]


def _make_literal_text(text: str) -> _Argument:
    return _Argument(text, False, False, "")


def _join_texts(texts: Sequence[_Argument]) -> _Argument:
    """Texts read one after another, marked as a credential file's when any of them is."""
    hides_credential = any(text.hides_credential for text in texts)
    approximate = any(text.approximate for text in texts)

    return _Argument(
        "".join(text.text for text in texts),
        False,
        any(text.dynamic for text in texts),
        "",
        hides_credential=hides_credential,
        approximate=approximate,
    )


def _join_argument(folder: _Argument, name: str) -> _Argument:
    return _Argument(os.path.join(folder.text, name), False, folder.dynamic, "")


def _normalize_option_name(name: str) -> str:
    """zsh ignores case, `_`, and `-` in an option's name."""
    return functools.reduce(lambda text, separator: text.replace(separator, ""), OPTION_NAME_SEPARATORS, name.lower())


def _list_startup_files(name: str, startup: _ShellStartup, variables: dict[str, _Argument]) -> list[_Argument]:
    """The startup files a shell reads that the line chooses: those its options name and those in the folders and
    variables the line sets. Where versions differ, such as bash 5 reading `ENV` in POSIX mode where bash 3.2 reads
    `.bashrc`, the list holds every file one of them reads, so a version the hook did not check is not missed."""
    home = [variables[HOME_VARIABLE]] if HOME_VARIABLE in variables else []

    if name == ZSH_NAME:
        folders = [variables[ZDOTDIR_VARIABLE]] if ZDOTDIR_VARIABLE in variables else home
        return _list_zsh_startup_files(startup, folders)
    elif name == FISH_NAME:
        return [*_list_posix_startup_files(startup, home, variables), *_list_fish_config(startup, variables)]
    elif name == BASH_NAME:
        return _list_bash_startup_files(startup, home, variables)
    else:
        return _list_posix_startup_files(startup, home, variables)


def _list_zsh_startup_files(startup: _ShellStartup, folders: list[_Argument]) -> list[_Argument]:
    """`.zshenv` always, `.zshrc` when interactive, and `.zprofile` and `.zlogin` for a login shell, none of them
    with `-f`; zsh reads neither `ENV` nor `BASH_ENV`."""
    interactive_files = ZSH_INTERACTIVE_FILES if startup.interactive else ()
    login_files = ZSH_LOGIN_FILES if startup.login else ()
    file_names = () if startup.no_rcs else (*ZSH_ENV_FILES, *interactive_files, *login_files)

    return [_join_argument(folder, file_name) for folder in folders for file_name in file_names]


def _list_bash_startup_files(
    startup: _ShellStartup,
    home: list[_Argument],
    variables: dict[str, _Argument],
) -> list[_Argument]:
    """`BASH_ENV` when not interactive and not in POSIX mode, `ENV` when interactive in POSIX mode, the profiles for a
    login shell unless `--noprofile`, and the named rc file or `.bashrc` for an interactive shell that is not a login
    shell unless `--norc`."""
    environment_files = _list_variable_file(variables, BASH_ENV_VARIABLE, not startup.interactive and not startup.posix)
    posix_files = _list_variable_file(variables, POSIX_ENV_VARIABLE, startup.interactive and startup.posix)
    profile_names = BASH_PROFILE_FILES if startup.login and not startup.no_profile else ()
    reads_rc = startup.interactive and not startup.login and not startup.no_rc
    rc_files = (startup.named or [_join_argument(folder, BASH_RC_FILE) for folder in home]) if reads_rc else []

    return [
        *environment_files,
        *posix_files,
        *(_join_argument(folder, file_name) for folder in home for file_name in profile_names),
        *rc_files,
    ]


def _list_posix_startup_files(
    startup: _ShellStartup,
    home: list[_Argument],
    variables: dict[str, _Argument],
) -> list[_Argument]:
    """`ENV` when interactive and `.profile` for a login shell, as sh, dash, and ksh read them."""
    environment_files = _list_variable_file(variables, POSIX_ENV_VARIABLE, startup.interactive)
    profile_names = POSIX_PROFILE_FILES if startup.login else ()

    return [*environment_files, *(_join_argument(folder, file_name) for folder in home for file_name in profile_names)]


def _list_fish_config(startup: _ShellStartup, variables: dict[str, _Argument]) -> list[_Argument]:
    """fish reads `config.fish` and the `conf.d` folders under the folders `XDG_CONFIG_HOME`, `XDG_DATA_HOME`,
    `XDG_DATA_DIRS`, and `HOME` name unless `-N`, so a folder the line sets runs files only the run knows (fish
    4.9.3 documentation, plan-parser-gaps 13, 2026-12-02); the sh `ENV` check stays, refusing more."""
    sets_folder = any(name in variables for name in FISH_CONFIG_VARIABLES)

    return [_make_hidden_argument()] if sets_folder and not startup.no_config else []


def _list_fish_init_texts(arguments: list[_Argument]) -> list[_Argument]:
    """The texts `-C` and `--init-command` give fish, as the next word, after `=`, or joined to the letter."""
    words = list(itertools.takewhile(lambda argument: argument.text != OPTION_END, arguments[1:]))
    texts: list[_Argument] = []

    for index, argument in enumerate(words):
        name, separator, value = argument.text.partition(_OPTION_VALUE_SEPARATOR)
        is_short = argument.text.startswith(OPTION_PREFIX) and not argument.text.startswith(OPTION_END)
        letters = argument.text[1:] if is_short else ""
        attached = letters[letters.find(FISH_INIT_LETTER) + 1 :] if FISH_INIT_LETTER in letters else ""
        following = words[index + 1 : index + 2]

        if _is_fish_init_option(name):
            texts.extend([dataclasses.replace(argument, text=value)] if separator else following)
        elif FISH_INIT_LETTER in letters:
            texts.extend([dataclasses.replace(argument, text=attached)] if attached else following)
    return texts


def _is_fish_init_option(name: str) -> bool:
    """fish's option reader, a port of GNU getopt, takes the start of a long option for the whole when no other
    option starts so, so `--init` gives an init command; a start other options share, which fish refuses, counts
    too (not run, as neither computer has fish, 2026-12-03)."""
    return len(name) > len(OPTION_END) and FISH_LONG_INIT_OPTION.startswith(name)


def _list_variable_file(variables: dict[str, _Argument], name: str, is_read: bool) -> list[_Argument]:
    return [variables[name]] if is_read and name in variables else []


def read_printed_text(call: CommandCall) -> str | None:
    """What an echo or printf call prints, when the hook can tell before the line runs: every word known, an echo
    with no backslash, which zsh and bash print alike, or a printf whose format holds only what
    `_apply_printf_format` follows; None for another program, a local one named echo or printf included
    (`read_installed_program_name`), or any other text."""
    printed = _read_printed_argument(call) if call.knows_every_word() else _make_unknown_text()

    return None if printed.dynamic else printed.text


def _read_printed_argument(call: CommandCall) -> _Argument:
    program = call.read_installed_name()
    arguments = [_make_literal_text(word) for word in call.argv[1:]]

    if program == ECHO_PROGRAM:
        return _read_echo_output(arguments)
    elif program == PRINTF_PROGRAM:
        return _read_printf_output(arguments)
    else:
        return _make_unknown_text()


def _read_echo_output(arguments: list[_Argument]) -> _Argument:
    """echo's output, known only when the line runs if a word holds a backslash, which zsh's echo and `echo -e` turn
    into other characters."""
    options = list(itertools.takewhile(lambda argument: ECHO_OPTION_PATTERN.fullmatch(argument.text), arguments))
    operands = arguments[len(options) :]
    ending = "" if any(ECHO_NO_NEWLINE_LETTER in option.text for option in options) else LINE_BREAK

    if any(argument.dynamic for argument in arguments) or any(BACKSLASH in operand.text for operand in operands):
        return _make_unknown_text()
    else:
        return _make_literal_text(" ".join(operand.text for operand in operands) + ending)


def _read_printf_output(arguments: list[_Argument]) -> _Argument:
    operands = arguments[1:] if arguments and arguments[0].text == OPTION_END else arguments
    is_plain = bool(operands) and not operands[0].text.startswith(OPTION_PREFIX)

    return _format_printf_operands(operands) if is_plain else _make_unknown_text()


def _format_printf_operands(operands: list[_Argument]) -> _Argument:
    """What printf prints for its format and the words after it. It is known only when the line runs if the hook
    cannot apply the format, or if a word is known only then."""
    text = _apply_printf_format(operands[0].text, [operand.text for operand in operands[1:]]) if operands else None

    if text is None or any(operand.dynamic for operand in operands):
        return _make_unknown_text()
    else:
        return _make_literal_text(text)


def _apply_printf_format(form: str, values: list[str]) -> str | None:
    """printf's output for a format of only `%s`, `%%`, and the escapes for a line break, a tab, a backslash, and
    quotes, the format repeating while values are left, as printf does; None for any other format."""
    pieces = PRINTF_PIECE_PATTERN.findall(form)
    takes_values = PRINTF_VALUE in pieces
    rounds = max(1, -(-len(values) // pieces.count(PRINTF_VALUE))) if takes_values else 1
    remaining = iter(values)
    output = [
        next(remaining, "") if piece == PRINTF_VALUE else _format_printf_piece(piece)
        for _ in range(rounds)
        for piece in pieces
    ]

    return "".join(output) if "".join(pieces) == form else None


def _format_printf_piece(piece: str) -> str:
    return "%" if piece == PRINTF_PERCENT else PRINTF_ESCAPES.get(piece, piece)


def _escape_heredoc_quotes(body: str) -> str:
    """A here-document's body written as the inside of double quotes, where a double quote ends the text and a
    backslash before one is dropped, while in the body both stay as written."""
    return HEREDOC_QUOTE_PATTERN.sub(lambda match: HEREDOC_QUOTE_ESCAPES.get(match.group(), match.group()), body)


def read_find_words(words: Sequence[str]) -> FindWords:
    """The folders find starts from and where its expression starts, after the options it reads first, bundled as
    getopt allows, `-f` with its folder, and `--`, which ends them (review of the plan, 2026-12-28: `find -Lx`,
    `find -f/folder`, and `find -- folder` were read as starting from the current folder)."""
    starts: list[tuple[int | None, str]] = []
    index = 0

    while index < len(words) and _is_find_leading_word(words[index]):
        given, index = _read_find_leading_word(words, index)
        starts.extend(given)
    index += 1 if words[index : index + 1] == [OPTION_END] else 0
    end = next((place for place in range(index, len(words)) if starts_find_expression(words[place])), len(words))

    return FindWords((*starts, *((place, words[place]) for place in range(index, end))), end)


def starts_find_expression(word: str) -> bool:
    return word.startswith(OPTION_PREFIX) or word in FIND_NEGATIONS or word == FIND_GROUP_OPEN


def _is_find_leading_word(word: str) -> bool:
    letters = word[len(OPTION_PREFIX) :]
    before_start = letters.partition(_FIND_START_LETTER)[0]
    is_letters = word.startswith(OPTION_PREFIX) and bool(letters) and set(before_start) <= _FIND_LEADING_LETTERS
    is_level = word.startswith(_FIND_LEVEL_PREFIX) and word != _FIND_LEVEL_PREFIX

    return word == _FIND_DEBUG_OPTION or is_level or is_letters


def _read_find_leading_word(words: Sequence[str], index: int) -> tuple[list[tuple[int | None, str]], int]:
    """The starting folder a leading option gives, if any, and the position after the words it takes; a word such as
    `-follow` gives macOS find the folder `ollow` and GNU find an expression from the current folder, so both count,
    while one holding `/` names no GNU expression."""
    word = words[index]
    _, has_start, attached = word[len(OPTION_PREFIX) :].partition(_FIND_START_LETTER)

    if word == _FIND_DEBUG_OPTION:
        return [], index + 2
    elif word.startswith(_FIND_LEVEL_PREFIX) or not has_start:
        return [], index + 1
    elif attached:
        return [(index, attached), *([] if os.sep in attached else [(None, os.curdir)])], index + 1
    else:
        return [(index + 1, words[index + 1])] if index + 1 < len(words) else [], index + 2


def _anchor_found_places(places: list[str], state: _ExpansionState) -> list[str]:
    """Where find's files lie from each folder the shell may be in, so a command find runs that moves elsewhere first
    still has them where find looked (review of the code, 2026-12-28: `cd /tmp` in `-exec sh -c` moved them)."""
    folders: tuple[str | None, ...] = _list_guessed_folders(state) or (None,)

    return [_anchor_found_place(place, folder) for place in places for folder in folders]


def _anchor_found_place(place: str, folder: str | None) -> str:
    if folder is not None and is_relative_path(place):
        return os.path.join(folder, place)
    else:
        return place


def _read_xargs_replacement(options: list[_Argument]) -> str:
    """The text xargs replaces with each input in its command, "" when it adds the input as words instead."""
    replacements = [_read_replacement_option(text, value) for text, value in _list_xargs_options(options)]

    return next((replacement for replacement in reversed(replacements) if replacement is not None), "")


def _cancels_xargs_replacement(options: list[_Argument]) -> bool:
    """Whether an option that groups lines or words follows the last one that sets a replacement text: GNU xargs uses
    the last of them and adds the input as words again, apart from `-n1` (Linux manual page xargs(1), read
    2026-12-28), which counts here too, while macOS xargs keeps the replacement (review of the code, 2026-12-28)."""
    texts = [text for text, _ in _list_xargs_options(options)]
    replacing = [index for index, text in enumerate(texts) if _read_replacement_option(text, "") is not None]

    return bool(replacing) and any(text.startswith(XARGS_GROUPING_OPTIONS) for text in texts[replacing[-1] + 1 :])


def _list_xargs_options(options: list[_Argument]) -> list[tuple[str, str]]:
    """Each option xargs reads, with the word after it, its value when it takes one."""
    pairs: list[tuple[str, str]] = []
    index = 0

    while index < len(options):
        text = options[index].text

        pairs.append((text, options[index + 1].text if index + 1 < len(options) else ""))
        index += 2 if text in XARGS_OPTIONS_WITH_ARGUMENT else 1
    return pairs


def _read_replacement_option(text: str, value: str) -> str | None:
    """The replacement text an xargs option sets, or None for an option that sets none."""
    if text in XARGS_REPLACE_OPTIONS:
        return value
    elif text.startswith(XARGS_REPLACE_OPTIONS):
        return text[2:]
    elif text in XARGS_DEFAULT_REPLACE_OPTIONS:
        return XARGS_DEFAULT_REPLACEMENT
    elif text.startswith(XARGS_SHORT_DEFAULT_REPLACE_OPTION):
        return text[2:]
    elif text.startswith(XARGS_LONG_REPLACE_PREFIX):
        return text[len(XARGS_LONG_REPLACE_PREFIX) :]
    else:
        return None


def _forget_read_ahead_values(argument: _Argument) -> _Argument:
    """The words after an alias of several commands were read before them, while the shell runs those commands first,
    so a function they define may change what a `$(cat …)` in those words runs (review of the code, 2026-12-23), or
    what a `$(wc -l <file)` the hook reads as a number prints (2026-12-23)."""
    return dataclasses.replace(argument, literal_text=False, texts_known=False, whole_number=False)


def _mark_replaced_words(arguments: list[_Argument], replacement: str) -> list[_Argument]:
    """The words `find` or `xargs` put a file name or an input into are known only when the line runs."""
    return [
        dataclasses.replace(_forget_read_ahead_values(argument), dynamic=True)
        if replacement and replacement in argument.text
        else argument
        for argument in arguments
    ]


def _reaches_every_git_alias(name: str | None) -> bool:
    return name is None or name == GIT_ALIAS_SECTION_NAME or name.startswith(GIT_INCLUDE_SECTIONS)


def _moves_git_settings(git_command: GitCommand, state: _ExpansionState) -> bool:
    """Whether the call may read its settings from somewhere other than the folder it runs in shows: a repository
    named apart from the folder, settings named on the line or in a variable, or a home folder the line moves."""
    variables = {*state.variables, *state.command_variables}
    by_option = any(option.startswith(GIT_SETTINGS_OPTIONS) for option in git_command.global_options)
    by_include = any(key.lower().startswith(GIT_INCLUDE_SECTIONS) for key in git_command.config_values)
    by_variable = any(
        name in GIT_SETTINGS_VARIABLES or name.startswith(GIT_CONFIG_VARIABLE_PREFIX) for name in variables
    )

    return by_option or by_include or by_variable


def _list_path_names(path: str) -> list[str]:
    return [name for name in path.split(os.sep) if name]


def _read_known_ending(text: str) -> str:
    """The end of a path only the run names after its last part the run fills in, within its last name: whatever
    the run fills in, the file's name ends with it; empty when the path ends in such a part or a slash."""
    ends = [match.end() for match in UNKNOWN_PART_PATTERN.finditer(text)]
    ending = text[ends[-1] :].rpartition(PATH_SEPARATOR)[2] if ends else ""

    return "" if ending in CURRENT_FOLDER_NAMES else ending


def _read_text_file(path: str) -> str | None:
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_SCRIPT_BYTES)
    except OSError:
        return None
    return data.decode(_TEXT_ENCODING, errors="replace")


def _is_known_absolute(value: _Argument | None) -> bool:
    return value is not None and not value.dynamic and os.path.isabs(value.text)


def _is_within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _read_known_home(state: _ExpansionState) -> str | None:
    home = _read_variable(HOME_VARIABLE, state)

    return home.text if home is not None and _is_known_absolute(home) else None


def _names_handed_place(call: CommandCall, files: list[str], folders: list[str], home: str | None) -> bool:
    """Whether a program call that may write names one of the files a launcher hands its words to, a path inside one
    of its folders, or a folder above one, as `tar -x -C /Applications` replaces an app, as a word, an option's value
    after `=` or after a short option's letter, or runs inside one of those folders; macOS folders ignore case, so the
    names are compared without it, and a program that only reads changes none (review of plan v2, 2026-12-27). A word
    known only when the line runs names the folder its written part gives, and the home folder and those above it
    count only as themselves, since everyday commands name `~` (review of the code, 2026-12-27)."""
    texts = [text for index, word in enumerate(call.argv) if index > 0 for text in _list_word_paths(word) if text]
    paths = [_find_named_path(text, call.cwd) for text in texts]
    named = [path.casefold() for path in paths if path is not None and path != os.sep]
    handed = [place.casefold() for place in [*files, *folders]]
    above_home = [path for path in named if home is not None and _is_within(home.casefold(), path)]
    runs_within = call.cwd is not None and any(_is_within(call.cwd.casefold(), folder) for folder in handed)
    names_place = any(
        _is_within(path, place) or (_is_within(place, path) and path not in above_home)
        for path in named
        for place in handed
    )

    return (names_place or runs_within) and not _is_listed_reader(call)


def _find_named_path(text: str, folder: str | None) -> str | None:
    if UNKNOWN_TEXT_START in text:
        return find_literal_folder(text, folder)
    else:
        joined = join_directory(folder, text)

        return os.path.normpath(joined) if joined is not None else None


def _is_listed_reader(call: CommandCall) -> bool:
    """Whether a call runs a listed reading program by its bare name or from a system program folder, with its name
    known, no variable set for it, since one such as `DYLD_INSERT_LIBRARIES` loads other code, and no option that
    writes or runs another program (review of the code, 2026-12-27)."""
    is_known = bool(call.argv) and not call.dynamic_name and not call.is_dynamic_word(0)
    program = call.read_installed_name() if is_known else ""

    return program in READING_PROGRAMS and not call.assignments and not writes_through_option(program, call.argv[1:])


def read_installed_program_name(word: str) -> str:
    """A program's bare name; a path counts only in the system's own program folders, since a local script can carry
    a reading program's name."""
    folder, name = os.path.split(word)

    return name if not folder or folder in INSTALLED_PROGRAM_FOLDERS else ""


def writes_through_option(program: str, arguments: list[str]) -> bool:
    """Whether a reading program's options make it write a file or run another program, as `sort -o` and `rg --pre`
    do."""
    if program == SORT_PROGRAM:
        return any(argument.startswith(_SORT_OUTPUT_OPTIONS) for argument in arguments)
    elif program == RG_PROGRAM:
        return any(argument.startswith(_RG_PROGRAM_OPTIONS) for argument in arguments)
    else:
        return False


def _list_word_paths(word: str) -> list[str]:
    """The paths a word may name: itself, its value after `=`, and the value a short option takes joined to its
    letter, as `-o/Applications/Orca.app`."""
    attached = word[2:] if word.startswith(OPTION_PREFIX) and not word.startswith(OPTION_END) else ""

    return [word, word.partition(ASSIGNMENT_SEPARATOR)[2], attached]


def is_known_app_launcher(path: str) -> bool:
    """Whether a path is a launcher an installed app ships whose whole work is to start a program of that app with
    the words it gets: Orca's `orca` runs the session's own Orca command or the app's program with its command-line
    script (`exec "$SESSION_CLI" "$@"`, read 2026-11-30). A script that only sits in an app's folder is read like
    any other, since an app folder can be made anywhere (review of the code, 2026-11-30). A link to it under another
    name is read too, since checks that know Orca by its program's name would miss it (review of plan v1, 2026-12-17),
    and so is a hard link with its name in another folder."""
    return any(
        os.path.basename(path) == os.path.basename(launcher) and _leads_to_file(path, launcher)
        for launcher in _KNOWN_APP_LAUNCHERS
    )


def _leads_to_file(path: str, other: str) -> bool:
    """Whether a path is the other file or a symbolic link to it. A hard link elsewhere is the same file under another
    folder, from which the launcher finds the app it starts, so a link in a made-up `.app` folder would start that
    folder's program (review of the code, 2026-12-17)."""
    resolved = os.path.realpath(os.path.expanduser(path))

    return os.path.isfile(resolved) and resolved == os.path.realpath(other)


def _is_credential_file(path: str, content: str) -> bool:
    """Whether the secret read guard keeps the file, or the one a link leads to, from the conversation, judged on the
    text the parser read, so a second read that finds other text cannot decide it (review of plan-secret-mask-v2,
    2026-12-01)."""
    head = content.encode(_TEXT_ENCODING)

    return any(
        find_file_secret(candidate, lambda: head) is not None
        for candidate in dict.fromkeys([path, os.path.realpath(path)])
    )


def _check_script_word(argument: _Argument) -> None:
    """A line may not run a secret-looking variable's value as a command or a script, which the hook could follow only
    by showing the value (review of plan-secret-mask-v2, 2026-12-01)."""
    if _is_secret_reference(argument):
        raise SecretCodeError(_SECRET_CODE_MESSAGE)


def _check_code_source(code: _CodeText) -> None:
    """A shell may not run a credential file as its code, which the hook could follow only by showing its values."""
    if code.source == _CodeSource.CREDENTIAL:
        raise SecretCodeError(_CREDENTIAL_FILE_MESSAGE)


def _check_shell_input(text: _Argument) -> None:
    """A shell may not be given a credential file to run, which the hook could follow only by showing its values."""
    if text.hides_credential:
        raise SecretCodeError(_CREDENTIAL_FILE_MESSAGE)


def _is_secret_reference(argument: _Argument) -> bool:
    """Whether a word known only when the line runs holds a secret-looking variable, whose value the parser never
    reads."""
    return argument.dynamic and names_secret_variable(argument.text)


def _hide_secret_assignment(text: str) -> str:
    """A word that sets a secret-looking variable, as `export` or `make` is given one, keeps its name and hides its
    value (review of plan-secret-mask-v2, 2026-12-01)."""
    match = ASSIGNMENT_PATTERN.match(text)

    if match is not None and is_secret_variable_name(match.group(1)):
        return text[: match.end()] + DYNAMIC_PLACEHOLDER
    else:
        return text


def _hide_secret_assignments(text: str) -> str:
    """Shell code fed to a shell's input, from a pipe or a here-document, keeps each secret-looking name it sets and
    hides the value, as a word that sets one does (review of the commit for plan-secret-mask-v2, 2026-12-01)."""
    spans = list(list_assignment_spans(text))
    starts = [0, *(span.end for span in spans)]
    pieces = [piece for start, span in zip(starts, spans) for piece in (text[start : span.start], DYNAMIC_PLACEHOLDER)]

    return "".join([*pieces, text[starts[-1] :]])


def _hide_secret_value(name: str, value: str) -> tuple[str, str]:
    return (name, DYNAMIC_PLACEHOLDER) if is_secret_variable_name(name) else (name, value)


def _count_leading_assignments(texts: list[str]) -> int:
    count = 0

    while count < len(texts) and ASSIGNMENT_PATTERN.match(texts[count]):
        count += 1
    return count


def _mark_variable(name: str, inside_double_quotes: bool) -> str:
    """Mark a variable reference, telling an unquoted one, whose value the shell splits at blanks, from a quoted one."""
    mark = VARIABLE_MARK if inside_double_quotes else SPLIT_VARIABLE_MARK

    return f"{mark}{name}{mark}"


def _place_variable(name: str, state: _ExpansionState, splits: bool) -> str:
    value = _read_variable(name, state)

    if value is None:
        return f"{OPEN_COUNT_MARK if splits else ''}{DYNAMIC_PART_MARK}${name}"
    else:
        return _place_value(value, splits)


def _place_value(value: _Argument, splits: bool) -> str:
    """A value's text in a word, marked when it is known only when the line runs; with `splits`, split at blanks into
    fields, as an unquoted value is. bash splits it and expands globs in it while zsh does neither, so such a value,
    or one known only when the line runs, may stand for any number of words. A value that came through `$1` or
    `"$@"` keeps that mark on each word."""
    mark = DYNAMIC_PART_MARK if value.dynamic else ""
    forwarded = FORWARDED_MARK if value.forwarded else ""
    number_part = MATH_NUMBER_PART if value.whole_number else NUMBER_PART

    if _is_number_value(value):
        return f"{OPEN_COUNT_MARK if splits else ''}{forwarded}{number_part}"
    elif splits:
        fields = FIELD_SEPARATOR_PATTERN.split(value.text)
        opens = value.dynamic or len(fields) > 1 or bool(GLOB_PATTERN.search(value.text))
        joined = FIELD_BREAK.join(forwarded + (_mark_hidden_field(field) if mark else field) for field in fields)

        return f"{OPEN_COUNT_MARK}{joined}" if opens else joined
    else:
        return forwarded + mark + value.text


def _holds_field(part: str) -> bool:
    """Whether a part between field breaks is a word: one with text, or a word of `"$@"`, kept even when empty."""
    return ELEMENT_MARK in part or bool(
        _remove_marks(part, (DYNAMIC_PART_MARK, EMPTY_LIST_MARK, OPEN_COUNT_MARK, FORWARDED_MARK)),
    )


def _is_empty_list(text: str) -> bool:
    """Whether a quoted word is only `"$@"` with no words, which gives no word at all."""
    marks = (EMPTY_LIST_MARK, DYNAMIC_PART_MARK, OPEN_COUNT_MARK, FORWARDED_MARK)

    return EMPTY_LIST_MARK in text and not _remove_marks(text, marks)


def _remove_marks(text: str, marks: Sequence[str]) -> str:
    return functools.reduce(lambda remaining, mark: remaining.replace(mark, ""), marks, text)


def _changes_field_splitting(state: _ExpansionState) -> bool:
    """Whether the line sets `IFS`, for the whole shell or for the command being read."""
    return FIELD_SEPARATOR_VARIABLE in state.variables or FIELD_SEPARATOR_VARIABLE in state.command_variables


def _splits_in_zsh(parameter: str) -> bool:
    """Whether zsh may make several words of a parameter even inside double quotes: `$=x` and `${=x}` split it,
    `$^x` joins each element to the text around it, and the flags `s`, `f`, `z`, `0`, and `@` split it or keep
    an array's elements apart (zsh 5.9, checked 2026-12-21, after `gh pr comment 1 -b "$=x"` hid `-R` in x), and
    so does `Z`, which splits as `z` does; the marks may stand before the flags too, as in `${~(s: :)x}` (second
    review of the code, 2026-12-22)."""
    match = ZSH_SPLITTING_PARAMETER_PATTERN.match(parameter)
    flags = (match.group(2) or "") if match else ""
    marks = (match.group(1) + match.group(3)) if match else ""

    return not ZSH_SPLITTING_FLAG_LETTERS.isdisjoint(flags) or not ZSH_SPLITTING_MARKS.isdisjoint(marks)


def _opens_field_count(text: str) -> bool:
    """Whether an unquoted `$` part may become any number of words: a substitution, or `$@` and `$*`."""
    return UNKNOWN_MARK in text or text in SPLIT_POSITIONAL_LISTS


def _expands_bare_text(text: str) -> bool:
    """Whether a word's unquoted text holds a glob or brace expansion."""
    return EXPANDING_PATTERN.search(text) is not None


def _joins_positional_list(parts: list[str]) -> bool:
    """Whether `"$@"` shares its word with other text, even an empty `""`, which turns a missing list into a word."""
    return any(QUOTED_POSITIONAL_ALL in part for part in parts) and parts != [QUOTED_POSITIONAL_ALL]


def _list_words_after(arguments: Sequence[_Argument], start: int) -> list[_Argument]:
    """The words from `start` on, or one word of unknown count when a word before them may stand for any number of
    words, which moves them."""
    if all(argument.count_known for argument in arguments[:start]):
        return list(arguments[start:])
    else:
        return [_make_open_argument()]


def _mark_reread(calls: list[CommandCall]) -> list[CommandCall]:
    return [dataclasses.replace(call, rereads_text=True) for call in calls]


def _forget_positional(state: _ExpansionState) -> _ExpansionState:
    return dataclasses.replace(state, positional=_PositionalParameters())


def _join_values(first: _Argument | None, second: _Argument | None) -> _Argument:
    """A value both states agree on, else one known only when the line runs that may have the texts of either,
    keeping an attribute either gave it."""
    if first is not None and first == second:
        return first
    elif any(value is not None and value.attributed for value in (first, second)):
        math_letters = _read_math_letters(first) | _read_math_letters(second)

        return dataclasses.replace(_make_unsure_argument(first, second), attributed=True, math_letters=math_letters)
    else:
        return _make_unsure_argument(first, second)


def _list_folders(state: _ShellSnapshot | _ExpansionState) -> tuple[str, ...]:
    return _list_place_folders(_read_folders(state))


def _list_place_folders(place: _FolderPlace) -> tuple[str, ...]:
    cwd, candidates, _ = place

    return (cwd,) if cwd is not None else candidates


def _read_outcomes(nodes: list[_Node], state: _ExpansionState) -> tuple[_ShellSnapshot, _ShellSnapshot]:
    """The states a part of a `&&` and `||` list leaves when it succeeds and when it fails: those a lone `cd` that may
    fail leaves, swapped by a `!` before it, or the one it leaves either way."""
    after = state.take_snapshot()
    outcomes, state.cd_outcomes = state.cd_outcomes, None
    command = nodes[0] if len(nodes) == 1 and isinstance(nodes[0], SimpleCommand) else None

    if command is None or outcomes is None or _read_folders(after) != outcomes.either:
        return after, after
    else:
        succeeded = _replace_folders(after, outcomes.reached)
        failed = _replace_folders(after, outcomes.origin)
        reserved = [word.text for word in command.words[: _count_reserved_words(command.words)]]

        return (failed, succeeded) if PIPELINE_NEGATION in reserved else (succeeded, failed)


def _can_enter_directory(folder: str) -> bool:
    """Whether a `cd` to the folder succeeds now: it is a folder this user may search."""
    return os.path.isdir(folder) and os.access(folder, os.X_OK)


def _list_guessed_folders(state: _ShellSnapshot | _ExpansionState) -> tuple[str, ...]:
    """The folders the shell may be in, or else those it most likely is in."""
    return _list_folders(state) or state.cwd_guesses


def _read_folders(state: _ShellSnapshot | _ExpansionState) -> _FolderPlace:
    return state.cwd, state.cwd_candidates, state.cwd_guesses


def _replace_folders(snapshot: _ShellSnapshot, place: _FolderPlace) -> _ShellSnapshot:
    cwd, candidates, guesses = place

    return dataclasses.replace(snapshot, cwd=cwd, cwd_candidates=candidates, cwd_guesses=guesses)


def _join_folders(first: _ShellSnapshot, second: _ShellSnapshot) -> _FolderPlace:
    return _join_folder_places(_read_folders(first), _read_folders(second))


def _join_folder_places(first: _FolderPlace, second: _FolderPlace) -> _FolderPlace:
    """The folders either state may be in, one folder when they agree; a state whose folder is unknown, or more than
    MAX_FOLDER_CANDIDATES folders, leave it unknown, guessed to be any folder either state may be in or guesses; a
    state with nothing to guess, or more than MAX_FOLDER_CANDIDATES guesses, leave none."""
    sides = [_list_place_folders(first), _list_place_folders(second)]
    folders = tuple(dict.fromkeys(folder for side in sides for folder in side))
    guessed = [sides[0] or first[2], sides[1] or second[2]]
    guesses = tuple(dict.fromkeys(folder for side in guessed for folder in side))
    is_guessed = all(guessed) and len(guesses) <= MAX_FOLDER_CANDIDATES

    if not all(sides) or len(folders) > MAX_FOLDER_CANDIDATES:
        return None, (), guesses if is_guessed else ()
    elif len(folders) == 1:
        return folders[0], (), ()
    else:
        return None, folders, ()


def _place_in_each_folder(call: CommandCall) -> list[CommandCall]:
    """A call whose folder depends on the path the line takes runs in each folder it may be in, so every check sees a
    folder it knows; the copies after the first count as read again, so a check that counts places in the line
    counts the call's place once."""
    if call.cwd is None and call.cwd_candidates:
        return [
            dataclasses.replace(call, cwd=folder, cwd_candidates=(), rereads_text=call.rereads_text or index > 0)
            for index, folder in enumerate(call.cwd_candidates)
        ]
    else:
        return [call]


def _overlay_changes(own: dict[str, _Value], before: dict[str, _Value], after: dict[str, _Value]) -> dict[str, _Value]:
    """`own` with each name whose value differs from `before` to `after` given its `after` value, or left out when
    `after` has none."""
    changed = {name for name in {*before, *after} if before.get(name) != after.get(name)}
    kept = {name: value for name, value in own.items() if name not in changed}

    return {**kept, **{name: after[name] for name in changed if name in after}}


def _merge_definitions(
    first: tuple[_FunctionDefinition, ...],
    second: tuple[_FunctionDefinition, ...],
) -> tuple[_FunctionDefinition, ...]:
    return (*first, *(definition for definition in second if definition not in first))


def _list_function_names(words: list[Word]) -> list[Word]:
    """The names `name()` or `function name()` defines, after any reserved words, or none for words that are not
    such a header. A quoted name counts, `'function'` too, and so do several, as zsh defines `'cat'() { … }` and
    each of `tail cat() { … }`, which bash refuses (reviews of the code, 2026-12-23)."""
    rest = words[_count_reserved_words(words) :]
    names = [word for word in rest if word.quoted or word.text not in FUNCTION_KEYWORDS]

    return [] if any("=" in name.text for name in names) else names


def _count_reserved_words(words: list[Word]) -> int:
    """How many words at the start of a command are reserved words, such as `then` or `do`."""
    return _count_leading_words(words, COMMAND_START_WORDS)


def _count_command_start_words(words: list[Word]) -> int:
    """How many words at the start of a command leave a command start after them: reserved words and `time`, as in
    `time if [[ -n $x ]] git push` (checked in zsh 5.9, 2026-12-03). The lexer reads every command start by this
    count, while the expander reads `time` as a command that runs the one after it."""
    return _count_leading_words(words, TIMED_COMMAND_START_WORDS)


def _count_leading_words(words: list[Word], start_words: frozenset[str]) -> int:
    return len(list(itertools.takewhile(lambda word: not word.quoted and word.text in start_words, words)))


def _find_case_closer(words: list[Word], case_closers: dict[str, str]) -> str | None:
    """The word that closes the `case` these words open, as `case word in` does, or None."""
    texts = [None if word.quoted else word.text for word in words]
    is_header = len(texts) == CASE_HEADER_LENGTH and texts[0] == CASE_WORD

    return case_closers.get(texts[-1] or "") if is_header else None


def _list_structure_tokens(command: SimpleCommand) -> list[_StructureToken]:
    """The reserved words of a command that open, divide, or close a compound command, then the command itself;
    `for`, `select`, and `case` open one with the command they start, a `}` after its other words may close a
    group, as zsh reads it, and `;;` after a command ends a `case` arm."""
    count = _count_reserved_words(command.words)
    name = command.words[count] if count < len(command.words) else None
    last = command.words[-1] if len(command.words) > count else None
    reserved = [word.text for word in command.words[:count] if word.text in STRUCTURE_WORDS]
    repeat = [REPEAT_WORD] if command.repeats_next else []
    opener = [name.text] if name is not None and not name.quoted and name.text in HEADER_OPENERS else []
    closes_group = last is not None and not last.quoted and last.text == GROUP_CLOSE
    arm_end = [ARM_END] if command.ends_case_arm else []
    tokens = [
        *(_StructureToken(word, command) for word in [*reserved, *repeat, *opener]),
        _StructureToken("", command),
        *([_StructureToken(GROUP_CLOSE, command, trailing=True)] if closes_group else []),
        *(_StructureToken(word, command) for word in arm_end),
    ]

    tokens[0].and_or = command.and_or
    return tokens


def _add_to_list(nodes: list[_Node], token: _StructureToken, node: _Node) -> None:
    """A command after `&&` or `||` joins the list of the command before it, and a later part of a pipe the part of
    that list it follows."""
    last = nodes[-1] if nodes else None

    if token.and_or and isinstance(last, _AndOr):
        last.rest.append((token.and_or, [node]))
    elif token.and_or and last is not None:
        nodes[-1] = _AndOr([last], [(token.and_or, [node])], token.command.level)
    elif token.command.piped_from is not None and isinstance(last, _AndOr):
        last.rest[-1][1].append(node)
    else:
        nodes.append(node)


def _place_in_pipe(node: _Node, opener: SimpleCommand, closer: SimpleCommand) -> _Node:
    """A compound command before `|`, or after it in bash and sh, runs in a subshell of its own."""
    return (
        _Group([node], True, opener.subshells, NO_COMPOUND_ENDS)
        if opener.ends_pipe_apart or closer.feeds_pipe
        else node
    )


def _group_pipes(nodes: list[_Node]) -> list[list[_Node]]:
    """The parts of each pipe among the nodes, a node alone when it is no part of one. A node in a `( )` that is a
    part of a pipe counts as a part of it, which may take in a command before it in the `( )`, so the hook then
    reads that command as running beside the others too."""
    pipes: list[list[_Node]] = []

    for index, node in enumerate(nodes):
        if index > 0 and _feeds_pipe(nodes[index - 1]):
            pipes[-1].append(node)
        else:
            pipes.append([node])
    return pipes


def _is_sent_to_background(node: _Node) -> bool:
    """Whether `&` ends the node or `coproc` starts it, either of which runs it in a subshell of its own in the
    background; `coproc` before a list of `&&` and `||` takes only its first command."""
    if isinstance(node, SimpleCommand):
        return node.in_background or _starts_coprocess(node)
    elif isinstance(node, _AndOr):
        return _find_last_command(node).in_background
    else:
        return _find_last_command(node).in_background or _starts_coprocess(node.ends.opener)


def _feeds_pipe(node: _Node) -> bool:
    """Whether the node, or a `( )` it runs in, is a part before `|`."""
    last = _find_last_command(node)

    return last.feeds_pipe or any(closer.feeds_pipe for _, closer in last.subshell_inputs.values())


def _find_last_command(node: _Node) -> SimpleCommand:
    """The command holding the operator after a node: its last reserved word, or its last command."""
    if isinstance(node, SimpleCommand):
        return node
    elif isinstance(node, _AndOr):
        return _find_last_command(node.rest[-1][1][-1])
    elif isinstance(node, _Group) and node.ends is NO_COMPOUND_ENDS:
        return _find_last_command(node.body[-1])
    else:
        return node.ends.closer


def _starts_coprocess(command: SimpleCommand) -> bool:
    return any(word.text == COPROCESS_WORD for word in command.words[: _count_reserved_words(command.words)])


def _runs_in_background_subshell(node: _Node) -> bool:
    """Whether the node runs in a `( )` that `&` ends."""
    return any(closer.in_background for _, closer in _find_last_command(node).subshell_inputs.values())


def _start_after_line_break(previous: SimpleCommand) -> SimpleCommand:
    """The command after a line break, which still follows the `&&`, `||`, or `|` that ended the line when no
    command came between them."""
    is_empty = not (previous.words or previous.redirections or previous.heredocs or previous.here_strings)

    if is_empty and previous.function_definition is None:
        return SimpleCommand(piped_from=previous.piped_from, and_or=previous.and_or)
    else:
        return SimpleCommand()


def _read_structure(commands: list[SimpleCommand]) -> list[_Node]:
    """A line whose reserved words do not pair up as the hook reads them is read as commands that may run in any
    order, any number of times."""
    try:
        return _StructureReader(commands).read()
    except _StructureError:
        return _read_in_any_order(commands)


def _read_in_any_order(commands: list[SimpleCommand]) -> list[_Node]:
    """Commands that may each run, in any order, any number of times."""
    return [_Case([], [[command] for command in commands], (), NO_COMPOUND_ENDS)]


@functools.lru_cache(maxsize=SYNTAX_CHECK_CACHE_SIZE)
def _is_rejected_by_shells(text: str) -> bool:
    """Whether bash or zsh, the shells the hook reads a text as, finds a syntax error in it with `-n`, which reads
    the text and runs none of it, startup files included (checked in bash 3.2 and zsh 5.9, 2026-12-01). zsh `-n`
    also reports some errors of expansion, such as a bad substitution or a builtin it lacks, so only its syntax error
    messages count (zsh 5.9, 2026-12-02). A shell this computer lacks is left out, one that does not answer in time
    counts as rejecting, and marks for parts only the run knows stand as a plain letter, since zsh rejects the
    `${...}` they show as."""
    data = MARK_CHARACTER_PATTERN.sub(MARK_STAND_IN, text).encode("utf-8", "surrogateescape")
    checkers = [(path, options, pattern) for name, options, pattern in SYNTAX_CHECKERS if (path := shutil.which(name))]

    return any(_finds_syntax_error([path, *options], data, pattern) for path, options, pattern in checkers)


def _finds_syntax_error(command: list[str], data: bytes, pattern: re.Pattern[bytes]) -> bool:
    """Whether a shell's `-n` reports a syntax error; one that cannot start counts as reporting one, and leaving the
    block closes its pipes and waits for it."""
    try:
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={},
        ) as process:
            return _read_syntax_check(process, data, pattern)
    except OSError:
        return True


def _read_syntax_check(process: subprocess.Popen[bytes], data: bytes, pattern: re.Pattern[bytes]) -> bool:
    """A shell that does not answer in time is stopped and counts as reporting an error."""
    try:
        _, errors = process.communicate(data, timeout=SYNTAX_CHECK_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        return True
    else:
        return process.returncode != 0 and pattern.search(errors) is not None


def _find_bash_substitution_end(text: str, start: int) -> int | None:
    """Where bash 3.2, the macOS /bin/bash, ends a `$( )`, `<( )`, or `>( )` whose code starts at `start`: it
    balances parentheses over the text, here-documents' text included, past quotes, backtick substitutions, escapes,
    and comments, a `#` starting one only at the code's start or after a blank or a line break, and folds a line
    continuation first; inside double quotes only a backslash, a backtick, `$(`, and `${` count (bash 3.2.57,
    2026-12-23). None when the text ends first, which bash rejects."""
    depth = 1
    index = start
    previous = LINE_BREAK

    while index < len(text) and depth > 0:
        character = text[index]
        is_continuation = text.startswith(LINE_CONTINUATION, index)

        if is_continuation:
            index += len(LINE_CONTINUATION)
        elif character == BACKSLASH:
            index += 2
        elif character == BASH_COMMENT_START and previous in BASH_COMMENT_STARTS:
            index = len(text) if text.find(LINE_BREAK, index) < 0 else text.find(LINE_BREAK, index)
        elif _starts_bash_quote(text, index):
            index = _skip_bash_quote_at(text, index)
        else:
            depth += {"(": 1, ")": -1}.get(character, 0)
            index += 1
        previous = previous if is_continuation else character
    return index - 1 if depth == 0 else None


def _starts_bash_quote(text: str, index: int) -> bool:
    return text.startswith(ANSI_C_QUOTE_OPEN, index) or text[index] in BASH_QUOTE_CHARACTERS


def _skip_bash_quote_at(text: str, index: int) -> int:
    """The position after a quote that starts at `index`, a `$'…'` included, as bash 3.2 reads a substitution."""
    if text.startswith(ANSI_C_QUOTE_OPEN, index):
        return _skip_bash_quote(text, index + 1, True)
    else:
        return _skip_bash_quote(text, index, text[index] != SINGLE_QUOTE)


def _skip_bash_quote(text: str, index: int, escapes: bool) -> int:
    """The position after the quote closing the one at `index` as bash 3.2 reads a substitution, or the text's end:
    a backslash escapes the next character where `escapes` holds, and double quotes skip a `$( )`, a `${ }`, and a
    backtick substitution whole, as `"${a:-'"'}"` is one quoted text (bash 3.2.57, 2026-12-23)."""
    quote = text[index]
    end = index + 1

    while end < len(text) and text[end] != quote:
        is_double = quote == DOUBLE_QUOTE
        nested = (
            _find_bash_substitution_end(text, end + len(COMMAND_SUBSTITUTION_OPEN))
            if is_double and text.startswith(COMMAND_SUBSTITUTION_OPEN, end)
            else None
        )

        if escapes and text[end] == BACKSLASH:
            end += 2
        elif nested is not None:
            end = nested + 1
        elif is_double and text.startswith(PARAMETER_OPEN, end):
            end = _find_bash_parameter_end(text, end + len(PARAMETER_OPEN)) + 1
        elif is_double and text[end] == BACKTICK:
            end = _skip_bash_quote(text, end, True)
        else:
            end += 1
    return min(end + 1, len(text) + 1)


def _find_bash_parameter_end(text: str, start: int) -> int:
    """Where the `}` closing a `${` whose inside starts at `start` is, as bash 3.2 reads it, or the text's end: past
    escapes, quotes, `$( )`, and inner `${ }`, so a quoted `}` or `"` inside does not end it (bash 3.2.57,
    2026-12-23)."""
    index = start

    while index < len(text) and text[index] != PARAMETER_CLOSE:
        character = text[index]

        if character == BACKSLASH:
            index += 2
        elif _starts_bash_quote(text, index):
            index = _skip_bash_quote_at(text, index)
        elif text.startswith(COMMAND_SUBSTITUTION_OPEN, index):
            end = _find_bash_substitution_end(text, index + len(COMMAND_SUBSTITUTION_OPEN))
            index = len(text) if end is None else end + 1
        elif text.startswith(PARAMETER_OPEN, index):
            index = _find_bash_parameter_end(text, index + len(PARAMETER_OPEN)) + 1
        else:
            index += 1
    return min(index, len(text))


def _fold_line_continuations(source: str) -> str:
    """A word as the line writes it without the line continuations bash and zsh drop before reading it, outside
    single quotes and `$'…'`, where they stay."""
    parts: list[str] = []
    index = 0

    while index < len(source):
        if source.startswith(LINE_CONTINUATION, index):
            end = index + len(LINE_CONTINUATION)
        elif source.startswith(ANSI_C_QUOTE_OPEN, index):
            end = _skip_bash_quote(source, index + 1, True)
        elif source[index] == SINGLE_QUOTE:
            end = _skip_bash_quote(source, index, False)
        elif source[index] == BACKSLASH:
            end = index + 2
        else:
            end = index + 1
        parts.append("" if source.startswith(LINE_CONTINUATION, index) else source[index:end])
        index = end
    return "".join(parts)


def _read_both_ways(
    text: str,
    last_part_in_subshell: bool = False,
    read: Callable[[_Lexer], list[SimpleCommand]] = _Lexer.parse,
) -> tuple[list[SimpleCommand], list[SimpleCommand]]:
    """The commands of a line as zsh, the tool shell, reads it, and as bash reads it when the line holds a place
    where they end math or a `${ }` differently and the readings find different commands, otherwise no second
    list; either reading may be the one that runs. `read` reads the text as a line or, with
    `_Lexer.scan_substitutions`, as text whose substitutions run."""
    reading = _ShellReading()
    commands = read(_Lexer(text, last_part_in_subshell, shell_reading=reading))

    if reading.differs:
        bash_commands = read(_Lexer(text, last_part_in_subshell, shell_reading=_ShellReading(bash_rules=True)))
        is_same = _describe_commands(bash_commands) == _describe_commands(commands)

        return commands, [] if is_same else bash_commands
    else:
        return commands, []


def _describe_commands(commands: list[SimpleCommand]) -> list[tuple[SimpleCommand, int | None]]:
    """Commands with their subshells numbered by first appearance and the command each is piped from given by its
    place, so two readings that find the same commands compare equal."""
    numbers: dict[int, int] = {}
    places = {id(command): place for place, command in enumerate(commands)}

    return [
        (
            dataclasses.replace(
                command,
                subshells=_renumber_subshells(command.subshells, numbers),
                level=_renumber_subshells(command.level, numbers),
                piped_from=None,
            ),
            None if command.piped_from is None else places.get(id(command.piped_from)),
        )
        for command in commands
    ]


def _renumber_subshells(subshells: tuple[int, ...], numbers: dict[int, int]) -> tuple[int, ...]:
    return tuple(numbers.setdefault(number, len(numbers)) for number in subshells)


def read_set_options(words: Sequence[str]) -> SetOptions:
    letters = ""
    name_places: list[int] = []
    array_place: int | None = None
    index = 0

    while index < len(words) and array_place is None and _is_set_option(words[index]):
        option_letters = words[index][1:]
        name_count = option_letters.count(SET_OPTION_NAME_LETTER)

        letters += option_letters
        name_places.extend(range(index + 1, min(index + 1 + name_count, len(words))))
        array_place = index + 1 if SET_ARRAY_LETTER in option_letters and index + 1 < len(words) else None
        index += 1 + name_count
    return SetOptions(letters, tuple(name_places), array_place, min(index, len(words)))


def _is_set_option(word: str) -> bool:
    """Whether a word given to `set` is an option, as `-e` or `+o`, rather than `--`, `-`, or an operand."""
    return word.startswith(("-", "+")) and word not in SET_OPTION_END_WORDS and len(word) > 1


def _forget_set_array(argument: _Argument, state: _ExpansionState) -> None:
    """The array zsh's `set -A` sets is known only when the line runs, and a name known only then may be any
    variable's."""
    name = argument.text.partition("[")[0]

    if not argument.dynamic and VARIABLE_NAME_PATTERN.fullmatch(name):
        state.assign(name, _make_open_argument())
    else:
        state.variables[NAME_REFERENCE_KEY] = _make_hidden_argument()


def _mark_hidden_field(field: str) -> str:
    """Mark a word split from a value known only in part, when the word holds an unknown part, written `${...}` or
    as the variable's name."""
    return f"{DYNAMIC_PART_MARK}{field}" if UNKNOWN_TEXT_START in field else field


def _make_resolved_argument(text: str, quoted: bool, unquoted_prefix: str) -> _Argument:
    """A word as the shell gives it, known only when the line runs where a part of it is; a number math gave stays
    one only as the whole word or the whole value `name=` gives, not one `name+=` joins to the text before."""
    dynamic = DYNAMIC_PART_MARK in text or UNKNOWN_MARK in text
    body = _remove_marks(text, WORD_PLACE_MARKS)
    assignment = ASSIGNMENT_PATTERN.match(body)
    value_start = assignment.end() if assignment and not assignment.group().endswith(APPEND_ASSIGNMENT) else 0
    is_whole_math = body[value_start:] == MATH_NUMBER_PART
    number_count = text.count(NUMBER_PART) + (1 if is_whole_math else 0)
    all_numbers = DYNAMIC_PART_MARK not in text and text.count(UNKNOWN_MARK) == number_count
    texts_known = dynamic and all_numbers and not NAMED_NUMBER_PATTERN.search(text) and not GLOB_PATTERN.search(text)
    marks = (*WORD_PLACE_MARKS, *VALUE_KIND_MARKS)
    shown = _remove_marks(text, marks).replace(UNKNOWN_MARK, DYNAMIC_PLACEHOLDER)

    return _Argument(
        shown,
        quoted,
        dynamic,
        unquoted_prefix,
        forwarded=FORWARDED_MARK in text,
        texts_known=texts_known,
        whole_number=is_whole_math,
    )


def _list_match_patterns(words: list[Word]) -> list[str]:
    """The pattern after each `=~` as the line writes it, up to the end of the `[[` or the `&&` or `||` after
    it; the lexer reads its parentheses as words of their own, and the blanks it drops between them are characters
    that match numbers anyway."""
    starts = [index + 1 for index, word in enumerate(words) if word.text == MATCH_OPERATOR and not word.quoted]
    patterns = [
        list(itertools.takewhile(lambda word: word.text not in MATCH_PATTERN_ENDS, words[start:])) for start in starts
    ]

    return ["".join(word.source or word.text for word in pattern) for pattern in patterns]


def _record_match_values(state: _ExpansionState, array: str, values: list[_Argument], first_index: int) -> None:
    """Give an array the values a match sets, its first element at `first_index`, each keeping the value it held,
    and a bash array's name, which reads its element 0, the first value."""
    for offset, value in enumerate(values):
        element = f"{array}{SUBSCRIPT_OPEN}{offset + first_index}{SUBSCRIPT_CLOSE}"

        state.variables[element] = _keep_earlier_value(state.variables.get(element), value)
        _add_element_value(state, array, value)
    if first_index == BASH_ARRAY_START:
        state.assign(array, _keep_earlier_value(_read_variable(array, state), values[0]))


def _list_pipe(last: SimpleCommand) -> list[SimpleCommand]:
    """The parts of the pipe a command ends, first to last."""
    parts = [last]

    while parts[0].piped_from is not None:
        parts.insert(0, parts[0].piped_from)
    return parts


def _read_one_pipe(commands: Sequence[SimpleCommand]) -> list[SimpleCommand]:
    """The parts of a substitution's commands when they are one pipe and define no function; empty otherwise."""
    parts = [command for command in commands if command.has_content()]
    pipe = _list_pipe(parts[-1]) if parts else []
    defines_function = any(command.function_definition is not None for command in commands)
    same_parts = all(first is second for first, second in zip(pipe, parts))
    is_one_pipe = bool(pipe) and len(pipe) == len(parts) and same_parts

    return pipe if is_one_pipe and not defines_function else []


def _feeds_literal_heredoc(part: SimpleCommand) -> bool:
    """Whether a part's only input and redirection is one here-document whose text is the line's own in every shell:
    its delimiter a plain name with a quote in it, so no shell expands the text (POSIX Shell Command Language 2.7.4),
    which the lexer reads as the shells do only for such a name (review of the plan, 2026-12-23, after `<<"$?"`), a
    delimiter line ending the text, and a text bash 3.2 reads the same way (`_is_bash_safe_text`)."""
    heredoc = part.heredocs[0] if len(part.heredocs) == 1 else None
    redirection = part.redirections[0] if len(part.redirections) == 1 else None
    is_input = (
        redirection is not None
        and redirection.operator in HEREDOC_OPERATORS
        and redirection.descriptor in STANDARD_INPUT_DESCRIPTORS
        and _PLAIN_DELIMITER_PATTERN.fullmatch(redirection.target.text) is not None
        and _PLAIN_DELIMITER_SOURCE_PATTERN.fullmatch(redirection.target.source) is not None
    )

    return (
        heredoc is not None
        and is_input
        and heredoc.quoted
        and not heredoc.unterminated
        and not part.here_strings
        and _is_bash_safe_text(heredoc.text)
    )


def _is_bash_safe_text(text: str) -> bool:
    """Whether bash 3.2, the Mac's /bin/bash and /bin/sh, ends a `$(…)` holding a here-document of this text where
    zsh and the lexer do: it finds the end by matching parentheses and quotes before reading the here-document, so a
    quote, backtick, backslash, or `$` in the text, an unbalanced parenthesis, or a parenthesis after a `#` it takes
    for a comment, which hides the rest of that line, may end the substitution elsewhere and run the rest as code
    (checked in bash 3.2 and zsh 5.9, 2026-12-23: the text `foo )$(echo x)` ran `echo x` in bash and stayed text in
    zsh; `(#31)` stays text, while `a #(` on a line ended the substitution early)."""
    steps = [GROUP_DEPTH_CHANGES[character] for character in text if character in GROUP_DEPTH_CHANGES]
    depths = list(itertools.accumulate(steps))
    is_balanced = all(depth >= 0 for depth in depths) and (not depths or depths[-1] == 0)
    hides_parenthesis = any(
        not GROUP_DEPTH_CHANGES.keys().isdisjoint(comment) for comment in _BASH_COMMENT_PATTERN.findall(text)
    )

    return _BASH_SCANNED_CHARACTERS.isdisjoint(text) and is_balanced and not hides_parenthesis


def _changes_output(part: SimpleCommand) -> bool:
    """Whether a part sends its output elsewhere or joins its errors to it; reading its input, and sending its
    errors to a file or closing them, leave its output as it is."""
    return not all(map(_keeps_output, part.redirections))


def _keeps_output(redirection: _FileRedirection) -> bool:
    """Whether a redirection leaves the output as it is: reading the input, or sending the errors to a file, closing
    them, or copying them to a descriptor other than the output, which `2>&1`, `2>&01`, and a descriptor only the
    run knows may be."""
    target = redirection.target.text
    reads_input = redirection.operator in STANDARD_INPUT_OPERATORS and redirection.descriptor in INPUT_DESCRIPTORS
    copies_elsewhere = target == CLOSED_DESCRIPTOR_TARGET or (
        target.isascii() and target.isdigit() and target.lstrip(NUMBER_STAND_IN) != STANDARD_OUTPUT_DESCRIPTOR
    )
    leaves_output = redirection.operator != OUTPUT_COPY_OPERATOR or copies_elsewhere
    moves_errors = redirection.descriptor == ERROR_DESCRIPTOR and redirection.operator in FILE_WRITE_OPERATORS

    return reads_input or (moves_errors and leaves_output)


def _prints_numbers_alone(name: str, words: list[_Argument]) -> bool:
    """Whether a program prints only numbers whatever it reads: `wc` counting its input, `seq` without a format,
    `date` with a format the Mac and GNU tools both print as numbers, `id` showing user or group numbers, `nproc`,
    `echo` of numbers alone, and `printf` of numbers. The Mac's `seq` prints a million and more as `1e+06` and
    small fractions as `1e-05`, whose `e` math may read as a name once a later step keeps it alone (checked on macOS,
    2026-12-05; outside review, 2026-12-05), so only whole numbers below a million count, and the Mac's `sh` prints
    `echo -n 5` as `-n 5`, whose `n` math reads as a name (live test, 2026-12-05)."""
    if name == COUNT_PROGRAM:
        parsed = _read_short_options(words, COUNT_LETTERS)

        return parsed is not None and not parsed[1]
    elif name == SEQUENCE_PROGRAM:
        operands = [word for word in words if word.dynamic or word.text != SEQUENCE_WIDTH_OPTION]

        return 0 < len(operands) <= 3 and all(map(_is_small_whole_number, operands))
    elif name == DATE_PROGRAM:
        formats = [word.text for word in words if word.text not in DATE_OPTIONS]
        is_written = not any(word.dynamic for word in words)

        return is_written and len(formats) == 1 and DATE_NUMBER_FORMAT_PATTERN.fullmatch(formats[0]) is not None
    elif name == USER_ID_PROGRAM:
        parsed = _read_short_options(words, USER_ID_LETTERS)
        letters = set(parsed[0]) if parsed is not None else set()

        return parsed is not None and not parsed[1] and bool(letters & USER_ID_NUMBER_LETTERS)
    elif name == PROCESSOR_COUNT_PROGRAM:
        return not words
    elif name == ECHO_PROGRAM:
        return all(map(_is_number_like, words))
    elif name == PRINTF_PROGRAM:
        return _prints_number_format(words)
    else:
        return False


def _prints_number_format(words: list[_Argument]) -> bool:
    """A format written in the line that prints only numbers, or prints only its words when each is a number. The
    shells' `printf` reads the word after `--` as the format, and no other option is read here, so a format that may
    start with `-` counts as none (outside review, 2026-12-05)."""
    operands = words[1:] if words[:1] and not words[0].dynamic and words[0].text == OPTION_END else words
    form = operands[0] if operands else None

    if form is None or _may_be_option(form):
        return False
    else:
        is_text_format = not form.dynamic and PRINTF_TEXT_FORMAT_PATTERN.fullmatch(form.text) is not None

        return _is_number_format(form) or (is_text_format and all(map(_is_number_like, operands[1:])))


def _is_number_format(form: _Argument) -> bool:
    """Whether a `printf` format written in the line prints only numbers."""
    return not form.dynamic and PRINTF_NUMBER_FORMAT_PATTERN.fullmatch(form.text) is not None


def _is_plain_operand(text: str) -> bool:
    """Whether a text stays one operand, or none when empty: not an option, and without a blank, a glob, or a part
    only the run knows."""
    has_unknown = DYNAMIC_PLACEHOLDER in text or MARK_CHARACTER_PATTERN.search(text) is not None
    splits = FIELD_SEPARATOR_PATTERN.search(text) is not None or GLOB_PATTERN.search(text) is not None

    return not text.startswith(OPTION_PREFIX) and not has_unknown and not splits


def _read_short_options(
    words: list[_Argument],
    letters: frozenset[str],
) -> tuple[list[str], list[_Argument]] | None:
    """A program's option letters and its operands, when GNU tools and the Mac's read them alike: GNU tools read
    options after operands too, until `--`, while the Mac's, and GNU's with `POSIXLY_CORRECT` set, read every word
    from the first operand on as an operand (review, 2026-12-03). None when a word that may be an option comes after
    an operand, holds a letter outside `letters`, or may become any number of words."""
    options: list[str] = []
    operands: list[_Argument] = []
    ended = False

    for word in words:
        may_be_option = not ended and _may_be_option(word)
        is_known_option = not word.dynamic and not word.text.startswith(OPTION_END) and set(word.text[1:]) <= letters

        if (not word.count_known and word.text != PLAIN_OPERAND_STAND_IN) or (may_be_option and operands):
            return None
        elif not may_be_option:
            operands.append(word)
        elif word.text == OPTION_END:
            ended = True
        elif is_known_option:
            options.extend(word.text[1:])
        else:
            return None
    return options, operands


def _may_be_option(word: _Argument) -> bool:
    """Whether a word may start with `-` when the line runs; `-` alone names the input."""
    starts_with_dash = word.text.startswith(OPTION_PREFIX) or word.text.startswith(DYNAMIC_PLACEHOLDER)

    return word.text != STANDARD_INPUT_OPERAND and starts_with_dash


def _is_number_text(text: str) -> bool:
    """Whether a text is only numbers and blanks, a part of it the line does not know being a number; such text holds
    no name, subscript, or substitution, so math that reads it again runs nothing (plan-parser-math-values
    "먼저 정한 것", 2026-12-03)."""
    return NUMBER_TEXT_PATTERN.fullmatch(text.replace(DYNAMIC_PLACEHOLDER, NUMBER_STAND_IN)) is not None


def _is_small_whole_number(value: _Argument) -> bool:
    """Whether every text a value may have is a whole number below a million either way, which `seq` prints in full
    on the Mac and in GNU tools alike."""
    is_known = not value.dynamic or value.texts_known

    return is_known and all(map(_is_small_whole_number_text, (value.text, *value.reread_texts)))


def _is_small_whole_number_text(text: str) -> bool:
    return WHOLE_NUMBER_PATTERN.fullmatch(text) is not None and abs(int(text)) < SEQUENCE_PLAIN_LIMIT


def _is_number_like(value: _Argument) -> bool:
    """Whether every text a value may have is numbers, and so is every part of it: a number math gave is one only
    whole, since zsh writes it as `Inf` or `1e-20`, whose first letter a slice leaves as a name
    (outside review, 2026-12-05)."""
    return _is_number_when_whole(value) and not value.whole_number


def _is_number_when_whole(value: _Argument) -> bool:
    """Whether every text a value may have is a number as a whole: its own text, a part only the run knows being a
    number, and each text it may have instead."""
    is_known = not value.dynamic or value.texts_known

    return is_known and all(map(_is_number_text, (value.text, *value.reread_texts)))


def _is_number_item(item: _Argument) -> bool:
    """Whether each word a loop item stands for is a number: numbers, or a brace expansion of numbers."""
    shown = NUMBER_BRACE_PATTERN.sub(NUMBER_STAND_IN, item.text)
    has_unknown = DYNAMIC_PLACEHOLDER in shown and not item.texts_known

    return not has_unknown and _is_number_text(shown)


def _may_assign_by_parameter(text: str) -> bool:
    """Whether a `${ }` in a text may give a variable a value: one holding a `=` before it closes, as
    `${name:=value}`, zsh's `${name::=value}`, and their forms with flags, subscripts, or a name another `${ }`
    gives do; a default or pattern holding `=` counts too, which only keeps a launcher read as its script."""
    return ASSIGNMENT_SEPARATOR in text and any(
        ASSIGNMENT_SEPARATOR in inside for inside in _list_parameter_texts(text)
    )


def _list_parameter_texts(text: str) -> list[str]:
    """The inside of each `${ }` in a text, nested ones included."""
    return [_read_parameter_inside(text, match.end()) for match in PARAMETER_OPEN_PATTERN.finditer(text)]


def _read_parameter_inside(text: str, start: int) -> str:
    """The inside of the `${ }` whose text starts at the index, up to the brace that closes it, counting the braces it
    nests, or to the text's end when none does."""
    depths = itertools.accumulate((character == GROUP_OPEN) - (character == GROUP_CLOSE) for character in text[start:])
    end = next((start + offset for offset, depth in enumerate(depths) if depth < 0), len(text))

    return text[start:end]


def _list_path_and_folders(path: str) -> list[str]:
    return [path, *map(str, Path(path).parents)]


def _list_launcher_places(path: str) -> list[str]:
    """A launcher's file, the file a link there leads to, and each folder above either, any of which a line may change
    before the launcher runs."""
    return [*_list_path_and_folders(path), *_list_path_and_folders(os.path.realpath(path))]


def _assign_by_parameter(parameter: str, state: _ExpansionState) -> list[str]:
    """`${name:=value}`, `${name=value}`, and zsh's `${name::=value}`, also inside another `${ }`, give the name
    a value the hook leaves unknown, and through bash's `${!name:=value}` or zsh's `(P)` flag they give one to the name
    the value names, so any name may then hold one (review of the code, 2026-12-17, after
    `${ORCA_CLI_COMMAND:=/usr/bin/git}` set the program Orca's launcher runs); the names it gives a value, with
    `NAME_REFERENCE_KEY` for any."""
    matches = PARAMETER_ASSIGNMENT_PATTERN.finditer(f"{PARAMETER_OPEN}{parameter}{GROUP_CLOSE}")
    names = [
        NAME_REFERENCE_KEY
        if match.group("indirect") or INDIRECT_PARAMETER_FLAG in match.group("flags")
        else match.group("name")
        for match in matches
    ]

    for name in names:
        _give_hidden_value(name, state)
    return names


def _give_unsure_value(name: str, state: _ExpansionState) -> None:
    """A builtin that sets a name to a value only the run knows leaves the name holding that value or the ones it held,
    so a check that reads the value still sees what the line set before; one whose name only the run knows changes no
    value the hook keeps, which the line's shell changes record instead (review of plan v2, 2026-12-27: making every
    value unknown let a secret read and a moved program pass)."""
    if name == NAME_REFERENCE_KEY:
        _mark_any_name_bound(state)
    else:
        state.assign(name, _make_unsure_argument(*_list_held_values(name, state), _make_hidden_argument()))


def _mark_any_name_bound(state: _ExpansionState) -> None:
    state.variables[_ANY_NAME_BOUND_KEY] = _make_hidden_argument()


def _give_hidden_value(name: str, state: _ExpansionState) -> None:
    if name == NAME_REFERENCE_KEY:
        state.variables[NAME_REFERENCE_KEY] = _make_hidden_argument()
    else:
        state.assign(name, _make_hidden_argument())


def _mark_parameter(inner: str, state: _ExpansionState) -> str:
    """The mark for what a `${ }` gives: a number for a name or an element that holds one, kept by a default that is
    a number too, a trim, an offset, which starts with a digit, a blank, `(`, or `$`, where zsh reads a letter as a
    modifier giving a path or other text, as in `${x:a}` (checked in zsh 5.9, 2026-12-03), and `::=`, `:&`, `:/`,
    `:^`, `:#`, `:|`, and `:*` as forms that assign or give other text (outside review, 2026-12-05), or a change
    of case, or for a trim of known texts that
    leaves numbers; a number math gave only as it is or with such a default, since cutting `Inf` or `16#FF` leaves a
    name; and otherwise text the hook cannot know."""
    form = PARAMETER_FORM_PATTERN.fullmatch(inner)
    values = _list_parameter_values(form.group("name"), form.group("subscript"), state) if form is not None else []
    rest = form.group("rest") if form is not None else ""
    is_whole = any(value.whole_number for value in values)
    takes_operand = any(pattern.fullmatch(rest) for pattern in (PARAMETER_DEFAULT_PATTERN, PARAMETER_ALTERNATE_PATTERN))

    if form is None or not _keeps_numbers(rest, values, state) or (is_whole and rest and not takes_operand):
        return UNKNOWN_MARK
    elif is_whole or takes_operand:
        return MATH_NUMBER_PART
    else:
        return NUMBER_PART


def _list_parameter_values(name: str, subscript: str | None, state: _ExpansionState) -> list[_Argument]:
    """The values a name, or one of its elements, may hold: a special parameter's number, the element a `=~` match
    set, or any value the line gives the name or its elements."""
    element = f"{name}{SUBSCRIPT_OPEN}{subscript}{SUBSCRIPT_CLOSE}" if subscript is not None else None

    if name in NUMBER_PARAMETER_CHARACTERS:
        return [_make_number_argument()]
    elif element is not None and element in state.variables:
        return [state.variables[element]]
    else:
        return _list_held_values(name, state)


def _keeps_numbers(rest: str, values: list[_Argument], state: _ExpansionState) -> bool:
    holds_numbers = all(map(_is_number_when_whole, values))
    default = PARAMETER_DEFAULT_PATTERN.fullmatch(rest)
    alternate = PARAMETER_ALTERNATE_PATTERN.fullmatch(rest)
    trim = PARAMETER_TRIM_PATTERN.fullmatch(rest)

    if not rest or PARAMETER_KEEPING_PATTERN.fullmatch(rest):
        return holds_numbers
    elif default is not None:
        return holds_numbers and _is_number_operand(default.group("operand"), state)
    elif alternate is not None:
        return _is_number_operand(alternate.group("operand"), state)
    elif trim is not None:
        operator, pattern = trim.group("operator"), trim.group("pattern")

        return holds_numbers or _keeps_leading_digits(operator, pattern) or _trims_to_numbers(values, operator, pattern)
    else:
        return False


def _keeps_leading_digits(operator: str, pattern: str) -> bool:
    """Whether a trim leaves only the digits a value starts with, whatever the value holds: `${n%%[!0123456789]*}`
    removes everything from the first character that is not a digit, an invalid byte included, in bash and zsh alike
    (checked in bash 3.2 and zsh 5.9, 2026-12-05). The hook takes only the digits written out, as a range such as
    `0-9` follows the locale's order (bash manual, "Pattern Matching")."""
    return operator == LONGEST_SUFFIX_TRIM and pattern == DIGIT_PREFIX_TRIM_PATTERN


def _is_number_operand(operand: str, state: _ExpansionState) -> bool:
    """Whether the word after a default's operator is a number: written as one, or a variable that holds one."""
    unquoted = "".join(character for character in operand if character not in TEXT_QUOTE_CHARACTERS)
    reference = PARAMETER_REFERENCE_PATTERN.fullmatch(unquoted)

    if reference is not None:
        name = reference.group("braced") or reference.group("bare")

        return all(map(_is_number_when_whole, _list_held_values(name, state)))
    else:
        return LITERAL_GLOB_PATTERN.fullmatch(unquoted) is not None and _is_number_text(unquoted)


def _trims_to_numbers(values: list[_Argument], operator: str, pattern: str) -> bool:
    """Whether trimming each text a value may have, with a pattern written in the line, leaves numbers; a text
    outside ASCII, which a shell may match by bytes, never does."""
    known = [_list_known_texts(value) for value in values]
    texts = [text for found in known for text in found or ()]
    glob = _translate_trim_pattern(pattern)

    if glob is None or not values or None in known or not all(map(str.isascii, texts)):
        return False
    else:
        return all(_is_number_text(_trim_text(text, operator, glob)) for text in texts)


def _translate_trim_pattern(pattern: str) -> re.Pattern[str] | None:
    """The regular expression for a trim pattern bash and zsh read alike: `*`, `?`, plain characters, and bracket
    sets of plain characters, digit ranges, and the digit and blank classes, which `!` or `^` may negate; None for
    any other pattern, such as zsh's `(a|b)` and `<1-9>`, the forms `extglob` and `extendedglob` add, and a letter
    range, which some locales read with capitals inside. Python's `fnmatch` reads `[^0-9]` as a set holding `^`
    (review of the code, 2026-12-03)."""
    if not pattern.isascii() or TRIM_PATTERN_PATTERN.fullmatch(pattern) is None:
        return None
    else:
        return re.compile("".join(map(_translate_trim_token, TRIM_TOKEN_PATTERN.finditer(pattern))), re.DOTALL)


def _translate_trim_token(token: re.Match[str]) -> str:
    if token.group("wildcard"):
        return GLOB_WILDCARD_EXPRESSIONS[token.group("wildcard")]
    elif token.group("members") is not None:
        members = "".join(map(_translate_set_member, TRIM_SET_MEMBER_PATTERN.finditer(token.group("members"))))

        return f"[{'^' if token.group('negation') else ''}{members}]"
    else:
        return re.escape(token.group())


def _translate_set_member(member: re.Match[str]) -> str:
    """A bracket set member as a regular expression's: a digit range as written, a class as the characters it holds,
    and a character escaped."""
    if member.group("range"):
        return member.group()
    else:
        return GLOB_CLASS_EXPRESSIONS.get(member.group(), re.escape(member.group()))


def _list_known_texts(value: _Argument) -> tuple[str, ...] | None:
    """The texts a value may have when the line knows each of them, other than numbers, which stay numbers."""
    is_one_of = value.texts_known and value.text == DYNAMIC_PLACEHOLDER
    has_unknown = any(DYNAMIC_PLACEHOLDER in text for text in value.reread_texts)

    if not value.dynamic:
        return (value.text,)
    elif is_one_of and not has_unknown:
        return value.reread_texts
    else:
        return None


def _list_reference_texts(name: str, state: _ExpansionState) -> list[str] | None:
    """Every text a variable may hold when each of its values is one the line gives, or None when the run may give
    it any text."""
    texts = [_list_known_texts(value) for value in _list_held_values(name, state)]
    is_known = bool(texts) and all(found is not None for found in texts)

    return [text for found in texts if found is not None for text in found] if is_known else None


def _trim_text(text: str, operator: str, glob: re.Pattern[str]) -> str:
    """A text without the shortest or longest start or end the pattern matches, or the whole text when none does."""
    cuts = list(range(len(text) + 1))

    if operator in PREFIX_TRIMS:
        order = cuts if operator == SHORT_PREFIX_TRIM else cuts[::-1]

        return next((text[cut:] for cut in order if glob.fullmatch(text[:cut])), text)
    else:
        order = cuts[::-1] if operator == SHORT_SUFFIX_TRIM else cuts

        return next((text[:cut] for cut in order if glob.fullmatch(text[cut:])), text)


def _list_match_classes(source: str) -> list[bool] | None:
    """For a `=~` pattern as the line writes it, whether the whole match and each group, in order, match only numbers
    and blanks; None for a pattern that holds a part only the run knows."""
    tokens = _split_pattern(source)
    groups: list[set[str] | None] = [set()]
    open_groups = [0]

    if tokens is None:
        return None
    else:
        for kind, characters in tokens:
            if kind == GROUP_START:
                groups.append(set())
                open_groups.append(len(groups) - 1)
            elif kind == GROUP_END and len(open_groups) > 1:
                open_groups.pop()
            else:
                for group in open_groups:
                    matched = groups[group]

                    groups[group] = None if matched is None or characters is None else matched | characters
        return [group is not None and all(map(_is_number_text, group)) for group in groups]


def _split_pattern(source: str) -> list[tuple[str, frozenset[str] | None]] | None:
    """The parts of an extended regular expression as the line writes it: each group's start and end, and the
    characters each other part may match, None for any; a quoted or escaped character matches itself, and quantifiers
    and anchors match none. None for a pattern that holds an expansion."""
    tokens: list[tuple[str, frozenset[str] | None]] = []
    index = 0

    while index < len(source):
        character = source[index]
        quantifier = REGEX_QUANTIFIER_PATTERN.match(source, index)
        end = _find_quote_end(source, index)

        if REGEX_EXPANSION_PATTERN.match(source, index) or end < 0:
            return None
        elif end > index:
            tokens.append(("", frozenset(source[index + 1 : end])))
            index = end + 1
        elif character == "\\":
            tokens.append(("", frozenset(source[index + 1 : index + 2])))
            index += 2
        elif character == SUBSCRIPT_OPEN:
            index, characters = _read_bracket_set(source, index + 1)

            tokens.append(("", characters))
        elif character in (GROUP_START, GROUP_END):
            tokens.append((character, frozenset()))
            index += 1
        elif quantifier is not None:
            index = quantifier.end()
        else:
            tokens.append(("", None if character == REGEX_ANY_CHARACTER else frozenset(character) - REGEX_ANCHORS))
            index += 1
    return tokens


def _find_quote_end(source: str, index: int) -> int:
    """Where the quoted part starting at `index` ends; `index` itself when none starts there, and -1 for a quote
    without its end or a double-quoted part that expands something."""
    quote = source[index]
    end = source.find(quote, index + 1) if quote in TEXT_QUOTE_CHARACTERS else index
    expands = quote == DOUBLE_QUOTE and bool(DOUBLE_QUOTE_EXPANSION_CHARACTERS & set(source[index:end]))

    return -1 if expands else end


def _read_bracket_set(source: str, index: int) -> tuple[int, frozenset[str] | None]:
    """The characters a bracket set matches and where it ends: digit ranges, characters, and the digit and blank
    classes; None for a negated set or any other range or class, which may match a name's letters."""
    negated = source.startswith(REGEX_NEGATION, index)
    start = index + len(REGEX_NEGATION) if negated else index
    characters: set[str] = set()
    is_known = not negated
    position = start

    while position < len(source) and (source[position] != SUBSCRIPT_CLOSE or position == start):
        named = REGEX_CLASS_PATTERN.match(source, position)
        low, dash, high = (
            source[position : position + 1],
            source[position + 1 : position + 2],
            source[position + 2 : position + 3],
        )

        if named is not None:
            characters |= set(REGEX_CLASS_CHARACTERS.get(named.group("name"), ""))
            is_known = is_known and named.group("name") in REGEX_CLASS_CHARACTERS
            position = named.end()
        elif dash == REGEX_RANGE and high not in ("", SUBSCRIPT_CLOSE):
            characters |= set(DIGITS[DIGITS.find(low) : DIGITS.find(high) + 1])
            is_known = is_known and low in DIGITS and high in DIGITS
            position += 3
        else:
            characters.add(low)
            position += 1
    return position + 1, frozenset(characters) if is_known else None


def _mark_count_unknown(argument: _Argument) -> _Argument:
    """A word that may stand for any number of words; one holding a glob or brace pattern stands for the file names
    or words it expands to, known only when the line runs."""
    dynamic = argument.dynamic or EXPANDING_PATTERN.search(argument.text) is not None

    return dataclasses.replace(argument, count_known=False, dynamic=dynamic)


def _list_read_targets(words: list[str]) -> list[str]:
    """The variables a loop sets (its first word), `getopts` sets (its second operand), `read` and `mapfile` set
    (their operands, and `REPLY` for `read` without one), `printf` and zsh's `print` set (their `-v` names), and
    `-v` or `-a` names, as the line writes them, an array element with its subscript."""
    name = os.path.basename(words[0]) if words else ""
    named = find_option_values(words[1:], VARIABLE_NAME_OPTIONS)
    operands = _list_reader_operands(words[1:], READER_OPTIONS_WITH_VALUE.get(name, VARIABLE_NAME_OPTIONS))

    if name in LOOP_KEYWORDS:
        return words[1:2]
    elif name == GETOPTS_NAME:
        return operands[1:2]
    elif name in FORMAT_PRINT_NAMES:
        return _list_print_variables(words)
    elif name == READ_NAME and not named and not operands:
        return [REPLY_VARIABLE]
    else:
        return [*named, *operands]


def _list_zsh_bound_names(words: list[str]) -> list[str]:
    """The names a zsh builtin that binds variables sets, as written: `zformat -f name` and `-a name`, `zstyle -s
    context style name` (`-b`, `-a` too) and `-g name`, `strftime -s name`, also in `-rs name`, the `-a` and `-A`
    arrays of `zparseopts`, also as `-aname`, and the arrays its specs name after `=`, and the last word of `vared`
    (checked in zsh 5.9, 2026-12-27)."""
    name = os.path.basename(words[0]) if words else ""
    rest = words[1:]

    if name == _ZFORMAT_NAME:
        return rest[1:2] if rest[:1] and rest[0] in _ZFORMAT_BINDING_OPTIONS else []
    elif name == _ZSTYLE_NAME and rest[:1] == [_ZSTYLE_LIST_OPTION]:
        return rest[1:2]
    elif name == _ZSTYLE_NAME:
        return rest[3:4] if rest[:1] and rest[0] in _ZSTYLE_LOOKUP_OPTIONS else []
    elif name == _STRFTIME_NAME:
        return _list_option_letter_values(rest, _STRFTIME_NAME_LETTERS)[1]
    elif name == ZPARSEOPTS_NAME:
        operand_start, arrays = _list_option_letter_values(rest, _ZPARSEOPTS_ARRAY_LETTERS)
        specs = [
            spec.rpartition(ASSIGNMENT_SEPARATOR)[2] for spec in rest[operand_start:] if ASSIGNMENT_SEPARATOR in spec
        ]

        return [*arrays, *specs]
    else:
        return rest[-1:]


def _list_option_letter_values(words: list[str], letters: frozenset[str]) -> tuple[int, list[str]]:
    """Where a builtin's options end and the values of those that take one, given as the rest of a group of letters or
    the next word, as zsh's `-rs name` and `-aname` do."""
    values: list[str] = []
    index = 0

    while index < len(words) and words[index].startswith(OPTION_PREFIX) and words[index] not in _OPTIONS_END_WORDS:
        group = words[index][1:]
        letter = next((position for position, character in enumerate(group) if character in letters), -1)
        attached = group[letter + 1 :] if letter >= 0 else ""

        if letter >= 0 and not attached:
            values.extend(words[index + 1 : index + 2])
            index += 1
        values.extend([attached] if attached else [])
        index += 1
    return index + (index < len(words) and words[index] in _OPTIONS_END_WORDS), values


def _list_print_variables(words: list[str]) -> list[str]:
    """The names `print -v` and `printf -v` set, also in `-nv name` and `-vname` (checked in bash 3.2 and zsh 5.9,
    2026-12-03)."""
    return [value.text for value in _read_print_options(words)[0] if value.letter == VARIABLE_LETTER]


def _list_print_formats(values: list[_OptionValue]) -> list[str]:
    return [value.text for value in values if value.letter == PRINT_FORMAT_LETTER]


def _read_print_options(words: list[str]) -> tuple[list[_OptionValue], int]:
    """The options of `print` or `printf` that take a value and the position of the first operand: zsh's `print`
    takes a value after `C`, `f`, `u`, `v`, `x`, and `X`, and `printf` after `v` in bash and zsh."""
    if os.path.basename(words[0]) == PRINT_NAME:
        return _read_option_values(words, PRINT_VALUE_LETTERS, PRINT_OPTION_LETTERS)
    else:
        return _read_option_values(words, PRINTF_OPTION_LETTERS, PRINTF_OPTION_LETTERS)


def _read_option_values(
    words: list[str],
    value_letters: frozenset[str],
    option_letters: frozenset[str] | None = None,
) -> tuple[list[_OptionValue], int]:
    """Each option a builtin's words give that takes a value, joined to the letter or in the next word, as in
    `-nv name` and `-vname`, and the position where the operands start: after `--`, at the first word that is not
    an option, or, for a builtin whose letters are given, at a word with another letter before its value, as zsh's
    `printf` takes `-%d` for its format (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""
    values: list[_OptionValue] = []
    index = 1

    while index < len(words) and _is_option(words[index]) and words[index] != OPTION_END:
        letters = words[index][1:]
        letter_index = next((position for position, letter in enumerate(letters) if letter in value_letters), None)
        flags = letters if letter_index is None else letters[: letter_index + 1]
        is_attached = letter_index is not None and letter_index + 1 < len(letters)
        value_word_index = index if is_attached else index + 1

        if option_letters is not None and not set(flags) <= option_letters:
            break
        elif letter_index is not None and value_word_index < len(words):
            text = letters[letter_index + 1 :] if is_attached else words[value_word_index]

            values.append(_OptionValue(letters[letter_index], value_word_index, text, is_attached))
        index += 1 if letter_index is None or is_attached else 2
    return values, index + (1 if words[index : index + 1] == [OPTION_END] else 0)


def _list_reader_operands(words: list[str], options_with_value: frozenset[str]) -> list[str]:
    operands: list[str] = []
    index = 0

    while index < len(words):
        if words[index] in options_with_value:
            index += 2
        elif _is_option(words[index]):
            index += 1
        else:
            operands.append(words[index])
            index += 1
    return operands


def _split_assignment(text: str) -> tuple[str, str]:
    """An assignment's name and value; an element's name is its array's, as `a` in `a[x=1]=2`, and its value is known
    only when the line runs where a subscript's value hides where the subscript ends, as zsh's `a[$k]=1` with `k='['`
    does."""
    element = _split_element_assignment(text)
    subscripted = SUBSCRIPTED_NAME_PATTERN.match(text)
    name, _, value = text.partition("=")

    if element is not None:
        return element[0], element[2]
    elif subscripted is not None and not ASSIGNMENT_PATTERN.match(text):
        return text[: subscripted.end() - len(SUBSCRIPT_OPEN)], UNKNOWN_MARK
    else:
        return name.rstrip("+"), value


def _split_words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def find_option_values(arguments: list[str], options: frozenset[str]) -> list[str]:
    return [value for _, value in find_option_positions(arguments, options)]


def count_option_mentions(arguments: list[str], options: frozenset[str]) -> int:
    return sum(1 for argument in arguments if argument.partition(_OPTION_VALUE_SEPARATOR)[0] in options)


def find_option_positions(arguments: list[str], options: frozenset[str]) -> list[tuple[int, str]]:
    """Each value given to the options, with its position in `arguments`."""
    positions: list[tuple[int, str]] = []

    for index, argument in enumerate(arguments):
        option, separator, inline_value = argument.partition("=")

        if option in options and separator:
            positions.append((index, inline_value))
        elif argument in options and index + 1 < len(arguments):
            positions.append((index + 1, arguments[index + 1]))
    return positions


def _list_env_cleared(arguments: list[_Argument], index: int, environment: Mapping[str, str]) -> list[str]:
    """The variables an env option clears: `-u NAME`, `-uNAME`, `--unset[=]NAME`, and every variable for `-i`,
    `--ignore-environment`, or `-`, also inside a group of short switches such as `-iu NAME` (GNU env manual; review,
    2026-12-12)."""
    text = arguments[index].text
    option, _, inline_value = text.partition("=")
    group = _split_env_switch_group(text)

    if text in ENV_CLEAR_OPTIONS:
        return list(environment)
    elif option == ENV_LONG_UNSET_OPTION:
        return [inline_value or _text_at(arguments, index + 1)]
    elif group is not None:
        switches, has_unset, name = group
        unset = [name or _text_at(arguments, index + 1)] if has_unset else []

        return [*(environment if ENV_CLEAR_LETTER in switches else []), *unset]
    else:
        return []


def _split_env_switch_group(text: str) -> tuple[str, bool, str] | None:
    """A group of env's short switches, as `-iu`, `-uNAME`, or `-0i`: the switches before `u`, whether `u` follows,
    and the name attached to it; None for any other word."""
    is_short = text.startswith(OPTION_PREFIX) and not text.startswith(LONG_OPTION_PREFIX)
    switches, unset_letter, name = text[1:].partition(ENV_UNSET_LETTER)

    return (switches, bool(unset_letter), name) if is_short and set(switches) <= ENV_SWITCH_LETTERS else None


def _list_env_option_indexes(arguments: list[_Argument], end: int) -> list[int]:
    """The positions of env's options before its command, without the words they take as values, so `env -C -i` reads
    `-i` as a folder (review, 2026-12-12)."""
    indexes: list[int] = []
    index = 1

    while index < end:
        indexes.append(index)
        index += 2 if _takes_env_value(arguments[index].text) else 1
    return indexes


def _takes_env_value(text: str) -> bool:
    """Whether an env option takes the next word: the listed options, and a switch group ending in `u`, as `-iu NAME`."""
    group = _split_env_switch_group(text)

    return text in ENV_ALL_OPTIONS_WITH_ARGUMENT or (group is not None and group[1] and not group[2])


def _find_options_end(
    arguments: list[_Argument],
    options_with_argument: frozenset[str],
    bare_option: str = "",
    takes_value: Callable[[str], bool] | None = None,
) -> int:
    index = 1

    while index < len(arguments) and _is_wrapper_option(arguments[index].text, bare_option):
        text = arguments[index].text

        index += 2 if text in options_with_argument or (takes_value is not None and takes_value(text)) else 1
    return min(index, len(arguments))


def _skip_option_end(arguments: list[_Argument], end: int) -> int:
    return end + 1 if end < len(arguments) and arguments[end].text == OPTION_END else end


def _option_directory(arguments: list[_Argument], index: int, inline_value: str, base: str | None) -> str | None:
    value_argument = arguments[index + 1] if index + 1 < len(arguments) else None

    if inline_value:
        return join_directory(base, inline_value)
    elif value_argument and not value_argument.dynamic:
        return join_directory(base, value_argument.text)
    else:
        return None


def _text_at(arguments: list[_Argument], index: int) -> str:
    return arguments[index].text if index < len(arguments) else ""


def _text_value_at(values: list[str], index: int) -> str:
    return values[index] if index < len(values) else ""


def _is_option(text: str) -> bool:
    return text.startswith("-") and len(text) > 1


def _appends_tee(call: CommandCall) -> bool:
    """Whether `tee` adds to its files rather than replacing them, as `-a` and `--append` make it do; GNU tee takes
    any start of `--append` past the dashes, as `--app`, no other option of it starting with `a`."""
    options = itertools.takewhile(lambda word: word != OPTION_END, call.argv[1:])

    return any(
        (len(word) > len(LONG_OPTION_PREFIX) and TEE_APPEND_OPTION.startswith(word))
        or (_is_option(word) and not word.startswith(LONG_OPTION_PREFIX) and TEE_APPEND_LETTER in word)
        for word in options
    )


def _list_output_descriptors(operator: str) -> frozenset[str]:
    """The descriptors whose redirection takes a command's standard output: `<>` with none opens standard input."""
    return READ_WRITE_OUTPUT_DESCRIPTORS if operator == READ_WRITE_OPERATOR else STANDARD_OUTPUT_DESCRIPTORS


def _is_short_option(text: str) -> bool:
    return _is_option(text) and not text.startswith(OPTION_END)


def split_ssh_words(arguments: Sequence[str], value_letters: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The options, each letter with its value, and the words from the first operand on, as ssh and its kin read
    them: OpenSSH's option reader stops at the first operand or at `--` (ssh.c and scp.c, read 2026-12-16)."""
    options, rest, _ = read_ssh_words(arguments, value_letters)

    return options, rest


def read_ssh_words(arguments: Sequence[str], value_letters: str) -> tuple[list[tuple[str, str]], list[str], str]:
    """`split_ssh_words` with the letter still waiting for its value at the end, or "" when none waits, which then
    takes the next word a program adds, as rsync adds the machine after its remote shell, so `-e 'ssh -p'` reads the
    machine as the port and the word after it as the machine (ssh.c; review of the plan, 2026-12-28)."""
    walk = _walk_ssh_words(arguments, value_letters)

    return walk.options, list(arguments[walk.rest_start :]), walk.pending


def _walk_ssh_words(arguments: Sequence[str], value_letters: str) -> _SshWordWalk:
    """One pass of OpenSSH's option reader over `arguments`, up to the first operand or `--` (ssh.c and scp.c, read
    2026-12-16), for the readers that need its options, their places, or where it stopped."""
    options: list[tuple[str, str]] = []
    positions: list[int] = []
    values: list[int] = []
    pending = ""

    for index, argument in enumerate(arguments):
        if pending:
            options.append((pending, argument))
            values.append(index)
            pending = ""
        elif argument == OPTION_END:
            return _SshWordWalk(options, positions, values, index + 1, False, "")
        elif _is_short_option(argument):
            group, pending = _read_option_group(argument[1:], value_letters)
            options.extend(group)
            positions.append(index)
        else:
            return _SshWordWalk(options, positions, values, index, True, "")
    return _SshWordWalk(options, positions, values, len(arguments), False, pending)


def _read_option_group(letters: str, value_letters: str) -> tuple[list[tuple[str, str]], str]:
    """A group's letters with their values, and the letter whose value is the next word, or "" when none waits."""
    position = next((index for index, letter in enumerate(letters) if letter in value_letters), len(letters))
    flags = [(letter, "") for letter in letters[:position]]
    value = letters[position + 1 :]

    if position == len(letters):
        return flags, ""
    elif value:
        return [*flags, (letters[position], value)], ""
    else:
        return flags, letters[position]


def _list_ssh_option_places(
    arguments: Sequence[str],
    value_letters: str,
    reads_after_operand: bool,
) -> tuple[list[int], list[int]]:
    """The positions among `arguments` where ssh or one of its kin looks for an option, and those of the words it takes
    as option values: each word not taken as a value, up to and with the first operand, which ends them as `--` does,
    and when `reads_after_operand`, as for ssh's machine, again after it up to and with the first word of its command,
    unless `--` came before the machine (ssh.c and scp.c, read 2026-12-16), as `split_ssh_command` reads them."""
    walk = _walk_ssh_words(arguments, value_letters)
    operand = walk.rest_start
    later, later_values = (
        _list_ssh_option_places(arguments[operand + 1 :], value_letters, False)
        if walk.has_operand and reads_after_operand
        else ([], [])
    )
    shifted = [operand + 1 + place for place in later]
    shifted_values = [operand + 1 + place for place in later_values]

    if walk.has_operand:
        return [*walk.positions, operand, *shifted], [*walk.values, *shifted_values]
    else:
        return walk.positions, walk.values


def split_ssh_command(arguments: Sequence[str]) -> SshCommand:
    """ssh's words as OpenSSH reads them: options up to the destination, more options after it up to the command
    unless the word before the destination is `--`, and the command it runs on the other machine (ssh.c, read
    2026-12-16), so `ssh host -p 2222 rm x` sends `rm x` (review of the code, 2026-12-16)."""
    options, rest = split_ssh_words(arguments, SSH_VALUE_LETTERS)
    index = len(arguments) - len(rest)
    is_ended = index > 0 and arguments[index - 1] == OPTION_END
    later, command = ([], rest[1:]) if is_ended else split_ssh_words(rest[1:], SSH_VALUE_LETTERS)

    return SshCommand((*options, *later), rest[0] if rest else "", index if rest else None, tuple(command))


def split_rsync_words(words: Sequence[str], keeps_posix_order: bool = False) -> RsyncWords:
    """rsync's options and operands, read as rsync's option readers do: options may follow operands unless
    `keeps_posix_order`, as POSIXLY_CORRECT makes them stop at the first operand; a long option takes its value
    after `=` or as the next word and stands for each full name it starts, since openrsync, the rsync this Mac runs,
    takes the start of a name (`--versio` printed its version, 2026-12-16) while rsync takes whole names; a group of
    letters ends at the first letter that takes a value, and `--` ends the options (rsync's options.c and popt.c,
    openrsync's main.c, read 2026-12-16). A long option that names no option, or options of which some take a value
    and some do not, leaves the call not read for sure (review of the code, 2026-12-16)."""
    options: list[tuple[str, str]] = []
    operands: list[str] = []
    value_positions: list[int] = []
    is_read = True
    remaining = iter(enumerate(words))

    for _, word in remaining:
        if operands and keeps_posix_order:
            operands.append(word)
        elif word == OPTION_END:
            operands.extend(rest for _, rest in remaining)
        elif word.startswith(LONG_OPTION_PREFIX):
            written, separator, value = word.partition(_OPTION_VALUE_SEPARATOR)
            names = _list_rsync_option_names(written)
            takes_values = {name in _RSYNC_VALUE_OPTIONS for name in names}
            option_value = (
                _take_option_value(remaining, value_positions) if takes_values == {True} and not separator else value
            )

            is_read = is_read and len(takes_values) == 1
            options.extend((name, option_value) for name in names or [written])
        elif _is_short_option(word):
            group, pending = _read_option_group(word[1:], _RSYNC_VALUE_LETTERS)
            letters = [*group, *([(pending, _take_option_value(remaining, value_positions))] if pending else [])]

            options.extend((OPTION_PREFIX + letter, value) for letter, value in letters)
        else:
            operands.append(word)
    return RsyncWords(tuple(options), tuple(operands), is_read, tuple(value_positions))


def _take_option_value(remaining: Iterator[tuple[int, str]], value_positions: list[int]) -> str:
    """The next word, which an option takes as its value, with its position added to `value_positions`; "" when no
    word is left."""
    taken = next(remaining, None)

    if taken is None:
        return ""
    else:
        value_positions.append(taken[0])
        return taken[1]


def _list_rsync_option_names(written: str) -> list[str]:
    """The full rsync option names a long option may stand for: itself when some rsync has it, and otherwise each one
    it starts, as getopt_long(3) takes a start of a name."""
    if written in _RSYNC_OPTION_NAMES:
        return [written]
    else:
        return sorted(name for name in _RSYNC_OPTION_NAMES if name.startswith(written))


def _may_hide_option(word: str) -> bool:
    """Whether a word known only when the line runs may be or hold an option, or stand for several words: it starts
    with unknown text, it is an option whose name holds some, or it holds a brace expansion or a pattern of file names,
    which the shell may turn into words that start with `-` or into more words, so later words move (bash(1); review of
    the code, 2026-12-17)."""
    is_option = word.startswith(OPTION_PREFIX)

    return (
        word.startswith(UNKNOWN_TEXT_START)
        or EXPANDING_PATTERN.search(word.replace(DYNAMIC_PLACEHOLDER, "")) is not None
        or (is_option and UNKNOWN_TEXT_START in word.partition(_OPTION_VALUE_SEPARATOR)[0])
    )


def _may_start_option(word: str, value_letters: str) -> bool:
    """Whether a word known only when the line runs may be read as an option of the run's choosing, or move the words
    after it: it starts with unknown text, a pattern of file names, or a brace expansion, which may become words that
    start with `-` (bash(1)); it is an option whose name holds some, for a group of letters before the first that takes
    a value (follow-up of 2026-12-17); it is a group of letters with a brace expansion anywhere, or a long option with
    one that starts before its `=`, whose words may each have other letters, names, or values, as
    `-{p22,oProxyCommand=x}` gives `-p22 -oProxyCommand=x`, while `--exclude={a,b}` only repeats the option; or its
    letters end in one that takes a value given only as unknown text, which may be empty, so that letter takes the next
    word and the words after it move, as `-l"$EMPTY"` does (reviews of the code, 2026-12-28)."""
    text = word.replace(DYNAMIC_PLACEHOLDER, "")
    brace = _BRACE_PATTERN.search(text)

    if word.startswith(LONG_OPTION_PREFIX):
        name, value = word.partition(_OPTION_VALUE_SEPARATOR)[0], ""
        spreads = brace is not None and brace.start() < len(text.partition(_OPTION_VALUE_SEPARATOR)[0])
    elif word.startswith(OPTION_PREFIX):
        letters = word[len(OPTION_PREFIX) :]
        position = next((index for index, letter in enumerate(letters) if letter in value_letters), len(letters))
        name, value = letters[:position], letters[position + 1 :]
        spreads = brace is not None
    else:
        name, value, spreads = "", "", False
    return (
        word.startswith(UNKNOWN_TEXT_START)
        or EXPANDING_PATTERN.match(word) is not None
        or UNKNOWN_TEXT_START in name
        or EXPANDING_PATTERN.search(name) is not None
        or spreads
        or value.startswith(UNKNOWN_TEXT_START)
    )


def _is_plain_ssh_shell(text: str) -> bool:
    """Whether an rsync remote shell is ssh itself, by its bare name or from a system folder, given only options that
    leave the machine to the user's ssh settings and none still waiting for its value, which would take the machine
    rsync adds (review of the plan, 2026-12-28), and written without quotes or backslashes, which rsync and openrsync
    may split by rules of their own, and with no blank but spaces, since openrsync also splits at tabs and line ends
    where rsync 3 does not (rsync(1), ssh(1), openrsync's fargs.c; review of the plan and the code, 2026-12-16 and
    2026-12-17)."""
    words = _split_remote_shell(text) or []
    options, operands, pending = read_ssh_words(words[1:], SSH_VALUE_LETTERS)
    letters = {letter for letter, _ in options}
    is_ssh = bool(words) and _is_system_program(words[0], SSH_PROGRAM)
    is_plain_text = _SHELL_QUOTING_CHARACTERS.isdisjoint(text) and text.isprintable()

    return is_ssh and not operands and letters <= _PLAIN_SSH_LETTERS and is_plain_text and not pending


def _split_remote_shell(text: str) -> list[str] | None:
    """An rsync remote shell's words as rsync splits them: at spaces outside quotes, either quote grouping, a quote
    written twice inside its quotes standing for one, and backslashes kept; None when a quote does not close (rsync's
    main.c, read 2026-12-16)."""
    words: list[list[str]] = []
    quote = ""
    is_between = True
    index = 0

    while index < len(text):
        character = text[index]
        is_doubled = bool(quote) and text.startswith(quote * 2, index)

        if not quote and character == _REMOTE_SHELL_SEPARATOR:
            is_between = True
            index += 1
        else:
            words.extend([[]] if is_between else [])
            is_between = False
            if is_doubled:
                words[-1].append(character)
                index += 2
            elif character == quote:
                quote = ""
                index += 1
            elif not quote and character in _REMOTE_SHELL_QUOTES:
                quote = character
                index += 1
            else:
                words[-1].append(character)
                index += 1
    return None if quote else ["".join(word) for word in words]


def _split_openrsync_shell(text: str) -> list[str] | None:
    """An rsync remote shell's words as openrsync splits them: at each run of C blanks, a quote dropped up to the same
    quote, except the opening quote of a part right after a part closed by the same quote, so `'a''b'` is `a'b`; a blank
    first gives an empty word; None when a quote does not close (Apple openrsync 184's fargs.c, read 2026-12-17)."""
    characters = list(text)
    words: list[str] = []
    start = 0
    index = 0
    last_quote = ""

    while index < len(characters):
        character = characters[index]

        if character in _OPENRSYNC_SHELL_SEPARATORS:
            words.append("".join(characters[start:index]))
            while index + 1 < len(characters) and characters[index + 1] in _OPENRSYNC_SHELL_SEPARATORS:
                index += 1
            start = index + 1
            last_quote = ""
            index += 1
        elif character in _REMOTE_SHELL_QUOTES:
            is_kept = index != start and character == last_quote
            search = index + 1 if is_kept else index

            del characters[index : index + (0 if is_kept else 1)]
            if character not in characters[search:]:
                return None
            else:
                index = characters.index(character, search)
                del characters[index]
                last_quote = character
        else:
            index += 1
    return [*words, *(["".join(characters[start:])] if len(characters) > start else [])]


def _is_system_program(written: str, name: str) -> bool:
    """Whether a program comes by its bare name, which the shell finds on PATH, or from a system folder, rather than
    from a file the line may have put in place of the real one (review of the code, 2026-12-16)."""
    return written == name or written in {os.path.join(folder, name) for folder in INSTALLED_PROGRAM_FOLDERS}


def _has_rsync_option_aliases() -> bool:
    """Whether a popt settings file gives rsync aliases or programs to run, read as popt reads a line, whose first word
    names the program (popt's poptconfig.c): the system's files and folders where popt may look and the user's
    `~/.popt`; one that cannot be read counts, since it may."""
    try:
        folders = [folder for folder in map(os.path.expanduser, _POPT_SETTING_FOLDERS) if os.path.isdir(folder)]
        paths = [
            *map(os.path.expanduser, _POPT_SETTING_FILES),
            *(os.path.join(folder, name) for folder in folders for name in sorted(os.listdir(folder))),
        ]
        texts = [
            Path(path).read_text(encoding=TEXT_ENCODING, errors="replace") for path in paths if os.path.isfile(path)
        ]

        return any(line.split()[:1] == [RSYNC_PROGRAM] for text in texts for line in text.splitlines())
    except OSError:
        return True


def _is_never_elsewhere(_target: CopyTarget) -> bool:
    """The judge for a call that may send a name elsewhere than the user's ssh settings say, and for reading a word
    without looking it up: every machine counts as this computer, so the guards still judge a write there."""
    return False


def _is_wrapper_option(text: str, bare_option: str) -> bool:
    return text != OPTION_END and (_is_option(text) or bool(bare_option) and text == bare_option)


def _find_parameter_math(inner: str) -> list[str]:
    """The parts of a `${ }` the shell reads as math: an element's subscript, an offset and a length after `:`,
    the name an indirect `${!name}` reads a name from, whose subscript bash expands in turn (checked in bash 3.2
    and 5.2, 2026-12-01), the arguments zsh's `l`, `r`, and `I` flags take, and the name whose value zsh's `#` flag
    reads as math and its `P` flag as a name, whose subscript it reads as math (checked in zsh 5.9, 2026-12-03)."""
    flags = PARAMETER_FLAGS_PATTERN.match(inner)
    rest = inner[flags.end() :] if flags else inner
    letters, flag_texts = _read_flags(flags.group("flags")) if flags else ("", [])
    reads_value = bool(ZSH_VALUE_MATH_FLAGS.intersection(letters))
    head = PARAMETER_HEAD_PATTERN.match(rest)
    name_end = head.end() if head else 0
    has_subscript = rest.startswith(SUBSCRIPT_OPEN, name_end)
    subscript_end = _find_closing_bracket(rest, name_end + 1, *MATH_BRACKETS) if has_subscript else name_end
    subscript = rest[name_end + 1 : subscript_end] if has_subscript else ""
    after = rest[subscript_end + 1 :] if has_subscript else rest[name_end:]
    lists_names = subscript in LIST_SUBSCRIPTS or after.startswith(LIST_SUBSCRIPTS)
    is_indirect = head is not None and head.group("prefix") == INDIRECT_PREFIX and not lists_names
    has_offset = after.startswith(PARAMETER_OFFSET_SEPARATOR) and after[1:2] not in PARAMETER_DEFAULT_OPERATORS
    subscripts = [subscript] if subscript and subscript not in LIST_SUBSCRIPTS else []
    indirect_names = [head.group("name")] if head is not None and (is_indirect or reads_value) else []
    offsets = [after[len(PARAMETER_OFFSET_SEPARATOR) :]] if has_offset else []

    return [*subscripts, *indirect_names, *offsets, *flag_texts]


def _read_flags(flags: str) -> tuple[str, list[str]]:
    """The letters of zsh's flags, and the arguments they read as math: the width `l` and `r` pad to, before the
    texts they pad with, and the match `I` picks, each between a delimiter and its pair, or the same character
    again."""
    letters: list[str] = []
    texts: list[str] = []
    index = 0

    while index < len(flags):
        flag = flags[index]
        opening = flags[index + 1 : index + 2]

        index += 1
        letters.append(flag)
        if flag in ZSH_ARGUMENT_FLAGS:
            argument, index = _read_flag_argument(flags, index)

            texts.extend([argument] if flag in ZSH_MATH_FLAGS else [])
        while flag in ZSH_PADDING_FLAGS and opening and flags.startswith(opening, index):
            _, index = _read_flag_argument(flags, index)
    return "".join(letters), texts


def _read_flag_argument(flags: str, start: int) -> tuple[str, int]:
    """A flag's argument from its opening delimiter, and the position after the one that closes it."""
    opening = flags[start : start + 1]
    closing = ZSH_FLAG_DELIMITER_PAIRS.get(opening, opening)
    end = flags.find(closing, start + 1) if opening else -1
    stop = end if end >= 0 else len(flags)

    return flags[start + 1 : stop], stop + 1


def _find_reexpanded_names(inner: str) -> list[str]:
    """The name whose value zsh's `e` flag expands again, as in `${(e)name}`, `${(Qe)name}`, `${(e)${name}}`, or
    `${(e)name[key]}`, whose array's element values it may read."""
    flags = PARAMETER_FLAGS_PATTERN.match(inner)
    rest = inner[flags.end() :] if flags else ""
    head = NESTED_PARAMETER_PATTERN.match(rest) or PARAMETER_HEAD_PATTERN.match(rest)
    is_reexpanded = flags is not None and REEXPANSION_FLAG in flags.group("flags")

    return [head.group("name")] if is_reexpanded and head is not None else []


def _list_math_words(words: list[str]) -> list[str]:
    """The words a command reads as math: `let`'s words, the numbers `[[` compares, the word after `-t` in `[[`, `[`,
    and `test` in zsh, and the names with a subscript that `[[ -v`, `[ -v`, `read`, `getopts`, `printf -v`,
    `print -v`, `unset`, and the declarations other than `readonly` set or test, whose subscript the shell expands.
    `[` and `test` compare numbers without math, and `mapfile` and `readonly` leave a subscript as written (checked in
    bash 3.2 and 5.2 and zsh 5.9, 2026-12-01; `unset` and `print -v` with the array set, and `-t`, 2026-12-03). A
    builtin that sets names has every word read here, an option's value included, since a subscript written in the
    line is read wherever the builtin may take it as a name, while `_find_name_word_indexes` gives only the places a
    name goes, for words known only when the line runs."""
    name = os.path.basename(words[0])
    indexed = [words[index] for index in _find_math_word_indexes(words)]

    if name == CONDITIONAL_OPEN:
        sides = [*_list_compared_sides(words), *_list_terminal_operands(words)]

        return [*_join_sides(words, sides), *_list_tested_names(words)]
    elif name in TEST_NAMES:
        return [*_list_tested_names(words), *_join_sides(words, _list_terminal_operands(words))]
    elif name in SUBSCRIPTED_NAME_SETTERS:
        return _list_subscripted_names(words[1:])
    elif name in FORMAT_PRINT_NAMES:
        return [*_list_subscripted_names(_list_print_variables(words)), *indexed]
    else:
        return indexed


def _find_math_word_indexes(words: list[str]) -> list[int]:
    """The positions of the words a command reads whole as math, whose value the shell reads again: `let`'s words,
    the sides `[[` compares as numbers, and in zsh the word after `-t` in `[[`, `[`, and `test`, the count
    `shift`, `return`, `exit`, `break`, `continue`, and `repeat` take, also after `--`, the values of `read -t`
    and `read -k`, which zsh takes as a name when they are not digits, and the words a `printf` or `print -f` format
    shows as numbers (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""
    name = os.path.basename(words[0]) if words else ""
    operands = [index for index in range(1, len(words)) if words[index] != SHIFT_ARRAY_OPTION or name != SHIFT_NAME]
    counted = operands[1:] if operands and words[operands[0]] == OPTION_END else operands

    if name == LET_NAME:
        return list(range(1, len(words)))
    elif name == CONDITIONAL_OPEN:
        sides = [*_list_compared_sides(words), *_list_terminal_operands(words)]

        return [index for side in sides for index in side]
    elif name in TEST_NAMES:
        return [index for side in _list_terminal_operands(words) for index in side]
    elif name in ZSH_MATH_OPERAND_NAMES:
        return counted[:1]
    elif name == READ_NAME:
        values = _read_option_values(words, READ_VALUE_LETTERS)[0]

        return [value.position for value in values if value.letter in READ_MATH_LETTERS]
    elif name in FORMAT_PRINT_NAMES:
        return _find_formatted_number_indexes(words)
    else:
        return []


def _list_compared_sides(words: list[str]) -> list[list[int]]:
    """The positions of the words on each side of `-eq` and its kin in `[[`, up to the `&&`, `||`, `!`, or
    parenthesis around them."""
    clauses = [
        [index for index, _ in group]
        for is_separator, group in itertools.groupby(
            enumerate(words[1:], 1),
            lambda pair: pair[1] in CONDITION_SEPARATORS,
        )
        if not is_separator
    ]
    operators = [[index for index in clause if words[index] in ARITHMETIC_TEST_OPERATORS] for clause in clauses]

    return [
        side
        for clause, found in zip(clauses, operators)
        if found
        for side in (clause[: clause.index(found[0])], clause[clause.index(found[0]) + 1 :])
    ]


def _list_terminal_operands(words: list[str]) -> list[list[int]]:
    """The positions of the words after each `-t` in `[[`, `[`, and `test`, up to the next `&&`, `||`, `-a`, `-o`,
    `!`, parenthesis, or closing bracket, which zsh reads as math for the number of the descriptor it tests and bash
    as plain digits (checked in zsh 5.9 and bash 3.2, 2026-12-03)."""
    separators = CONDITION_SEPARATORS if os.path.basename(words[0]) == CONDITIONAL_OPEN else TEST_SEPARATORS
    starts = [index + 1 for index, word in enumerate(words) if word == TERMINAL_TEST_OPTION]
    sides = [
        list(itertools.takewhile(lambda index: words[index] not in separators, range(start, len(words))))
        for start in starts
    ]

    return [side for side in sides if side]


def _join_sides(words: list[str], sides: list[list[int]]) -> list[str]:
    """The words of each side joined, since neither `[[` nor zsh splits a value at blanks as the hook reads it."""
    return [" ".join(words[index] for index in side) for side in sides]


def _find_name_word_indexes(words: list[str]) -> list[int]:
    """The positions of the words a builtin takes as names to set or test, whose subscript the shell reads as math:
    the operands of declarations, `export`, and `unset`, `getopts`' name, the names `read` fills and the array
    `read -a` fills, and the word after `-v` in `printf`, `print`, and a test (checked in bash 3.2 and zsh 5.9,
    2026-12-03)."""
    name = os.path.basename(words[0]) if words else ""
    operands = [index for index in range(1, len(words)) if not _is_shell_option(words[index])]

    if name == GETOPTS_NAME:
        return operands[1:2]
    elif name == READ_NAME:
        values, start = _read_option_values(words, READ_VALUE_LETTERS)

        return [*(value.position for value in values if value.letter == READ_ARRAY_LETTER), *range(start, len(words))]
    elif name in SUBSCRIPTED_NAME_SETTERS:
        return operands
    elif name in FORMAT_PRINT_NAMES:
        return [value.position for value in _read_print_options(words)[0] if value.letter == VARIABLE_LETTER]
    elif name in VARIABLE_OPTION_COMMANDS:
        return [index + 1 for index in range(1, len(words) - 1) if words[index] == VARIABLE_OPTION]
    else:
        return []


def _find_formatted_number_indexes(words: list[str]) -> list[int]:
    """The positions of the words a `printf` or `print -f` format shows as numbers, or gives as a width or a
    precision, which zsh reads as math, or names a variable for `%n` to set, the format starting again for words left
    over; every word after a format only the run knows or one that picks words by position, as `%1$d` does, and,
    for `print`, after a word only the run knows where an option may be, since it may give `-f` (checked in zsh
    5.9, 2026-12-03)."""
    values, start = _read_print_options(words)
    formats = _list_print_formats(values)
    is_print = os.path.basename(words[0]) == PRINT_NAME
    first_operand = words[start] if start < len(words) else ""
    may_be_option = DYNAMIC_PLACEHOLDER in first_operand and words[start - 1 : start] != [OPTION_END]
    form = (formats[-1:] or [""])[0] if is_print else first_operand
    conversions = [
        conversion
        for conversion in PRINTF_CONVERSION_PATTERN.finditer(form)
        if conversion.group("kind") != PRINTF_OWN_TEXT
    ]
    slots = [
        is_math
        for conversion in conversions
        for is_math in (
            *([True] if conversion.group("width").startswith(PRINTF_SIZE_FROM_ARGUMENT) else []),
            *([True] if (conversion.group("precision") or "").startswith(PRINTF_SIZE_FROM_ARGUMENT) else []),
            conversion.group("kind") in PRINTF_MATH_CONVERSIONS,
        )
    ]
    picks_by_position = any(PRINTF_POSITION_MARK in conversion.group() for conversion in conversions)
    arguments = range(start if is_print else start + 1, len(words))

    if DYNAMIC_PLACEHOLDER in form or (picks_by_position and any(slots)):
        return list(arguments)
    elif is_print and may_be_option:
        return list(range(start if form else start + 1, len(words)))
    else:
        return [index for count, index in enumerate(arguments) if slots and slots[count % len(slots)]]


def _list_tested_names(words: list[str]) -> list[str]:
    """The names with a subscript `-v` tests."""
    return _list_subscripted_names([following for word, following in zip(words, words[1:]) if word == VARIABLE_OPTION])


def _list_subscripted_names(words: list[str]) -> list[str]:
    """The names with a subscript the words set or test, up to the bracket that closes the subscript, so an `=`
    inside it stays and the value after it is left out."""
    closings = [(word, _find_subscript_close(word)) for word in words]

    return [word[: closing + 1] for word, closing in closings if closing is not None]


def _list_read_values(words: list[str], stdin_texts: list[_Argument]) -> list[str]:
    """The texts a reading builtin may give its variables: a loop's words after `in`, the format and words after the
    options of `printf -v name` and zsh's `print -v name`, and the input of `read` and `mapfile`."""
    name = os.path.basename(words[0])

    if name in LOOP_KEYWORDS:
        return words[words.index(IN_WORD) + 1 :] if IN_WORD in words else []
    elif name in FORMAT_PRINT_NAMES:
        values, start = _read_print_options(words)

        return [*_list_print_formats(values), *words[start:]]
    else:
        return [text for argument in stdin_texts for text in _list_value_texts(argument)]


def _list_read_sources(arguments: list[_Argument], stdin_texts: list[_Argument], given: _Argument) -> list[_Argument]:
    """The values a reading builtin may give its variables: a loop's words after `in`, the input of `read` and
    `mapfile`, and otherwise the value the hook works out, as for what `printf -v name` prints; text only the run
    knows for the positional words a loop without `in` takes and the input a line does not give."""
    words = [argument.text for argument in arguments]
    name = os.path.basename(words[0])

    if name in LOOP_KEYWORDS:
        return arguments[3:] if IN_WORD in words[2:3] else [_make_hidden_argument()]
    elif name in INPUT_READER_NAMES:
        return stdin_texts or [_make_hidden_argument()]
    else:
        return [given]


def _has_expansion(text: str) -> bool:
    return any(start in text for start in EXPANSION_STARTS)


def _remove_quote_level(text: str) -> str:
    """The text with one level of quotes and backslashes taken away, as zsh's `Q` flag does, or the text itself when
    its quotes do not close."""
    try:
        return " ".join(shlex.split(text))
    except ValueError:
        return text


def _list_math_names(text: str) -> list[str]:
    """The names math reads, outside command substitutions and leaving out a name it assigns, as `x` in `x=1`, and a
    name whose leading digits alone the text keeps, as `${n%%[!0123456789]*}` does, which gives math only digits."""
    kept = DIGIT_PREFIX_PARAMETER_PATTERN.sub(NUMBER_STAND_IN, _remove_command_substitutions(text))

    return MATH_NAME_PATTERN.findall(kept)


def _list_math_assigned_names(text: str) -> list[str]:
    """The names math sets, as `x` in `x=2`, `x+=2`, `x++`, or `x[i]=2`, outside command substitutions, which run in a
    subshell; math gives them numbers the hook does not work out (review of the plan, 2026-12-01). Math whose target is
    an expansion, as in `$V = 1`, `${V}++`, or `$(cmd) = 1`, sets the name the expansion gives, which the hook
    leaves unknown (plan-command-reading-tighten, 2026-12-27)."""
    matches = MATH_ASSIGNED_NAME_PATTERN.finditer(_remove_command_substitutions(text))
    names = [next(name for name in match.groups() if name) for match in matches]

    return [*names, *([NAME_REFERENCE_KEY] if _sets_math_name_through_expansion(text) else [])]


def _list_math_touched_names(text: str) -> list[str]:
    """The names a math text may change read loosely, and every name it expands where it sets a name an expansion
    spells, as `V` in `(( ${V}++ ))`; they keep their values plus a number, so that no value the hook read as unsure
    before 2026-12-27 reads as known now, while only the names math surely sets count as the line's shell changes
    (review of the code, 2026-12-27)."""
    kept = _remove_command_substitutions(text)
    loose = [next(name for name in match.groups() if name) for match in _MATH_TOUCHED_NAME_PATTERN.finditer(kept)]
    is_spelled = _sets_math_name_through_expansion(text)
    spelled = [match.group("name") for match in NESTED_PARAMETER_PATTERN.finditer(kept)] if is_spelled else []

    return [*loose, *spelled]


def _sets_math_name_through_expansion(text: str) -> bool:
    return _MATH_EXPANDED_TARGET_PATTERN.search(_remove_command_substitutions(text, _EXPANSION_STAND_IN)) is not None


def _assign_math_numbers(names: list[str], state: _ExpansionState) -> None:
    """The names math assigns hold the numbers it gives them, or what they held before where the line skips the
    assignment, as `(( 0 && (x=1) ))` and `(( 1 ? 2 : (x=1) ))` do (checked in bash 3.2 and zsh 5.9, 2026-12-03);
    math that assigns through a name known only when the line runs changes no value the hook keeps, which the line's
    shell changes record instead (review of plan v2, 2026-12-27)."""
    for name in names:
        if name == NAME_REFERENCE_KEY:
            _mark_any_name_bound(state)
        else:
            state.assign(name, _make_unsure_argument(*_list_held_values(name, state), _make_math_number_argument()))


def _remove_command_substitutions(text: str, stand_in: str = "") -> str:
    """The text without its command substitutions, whose words are commands the shell runs rather than math, each
    replaced by `stand_in`."""
    parts: list[str] = []
    index = 0

    while index < len(text):
        if text.startswith(COMMAND_SUBSTITUTION_OPEN, index) and not text.startswith(ARITHMETIC_EXPANSION_OPEN, index):
            index = _find_closing_bracket(text, index + len(COMMAND_SUBSTITUTION_OPEN), *MATH_PARENTHESES) + 1
            parts.append(stand_in)
        elif text[index] == BACKTICK:
            closing = text.find(BACKTICK, index + 1)
            index = len(text) if closing < 0 else closing + 1
            parts.append(stand_in)
        else:
            parts.append(text[index])
            index += 1
    return "".join(parts)


def _find_value_subscripts(word: Word) -> list[str]:
    """The subscript of an array value written `[key]=value` in `name=( … )`, which bash reads as math for an
    indexed array, as zsh does, so `a+=([x=1]=2)` and `a+=([x=1]="2")` set `x` (checked in bash 3.2 and zsh 5.9,
    2026-12-27); a glob such as `[a-z]*.txt` holds no `]=` after its brackets and is none."""
    source = word.source or word.text
    end = _find_literal_subscript_end(source, 0) if source.startswith(SUBSCRIPT_OPEN) else -1
    is_subscript = end > 0 and ELEMENT_ASSIGNMENT_OPERATOR_PATTERN.match(source, end) is not None

    return [source[1 : end - 1]] if is_subscript else []


def _find_subscripts(text: str) -> list[str]:
    """The subscripts of the array elements a text names, as `x` in `a[x]`, the outermost ones only, each up to the
    `]` that closes it or the text's end."""
    return _find_subscripts_after(text, SUBSCRIPT_START_PATTERN)


def _find_subscripts_after(text: str, start_pattern: re.Pattern[str]) -> list[str]:
    """The text after each match of `start_pattern`, which ends in a `[`, up to the `]` that closes it, past the
    pairs inside it, or the text's end."""
    subscripts: list[str] = []
    match = start_pattern.search(text)

    while match is not None:
        end = _find_closing_bracket(text, match.end(), *MATH_BRACKETS)

        subscripts.append(text[match.end() : end])
        match = start_pattern.search(text, end + 1)
    return subscripts


def _find_closing_bracket(text: str, start: int, opening: str, closing: str) -> int:
    """Where the bracket closing one opened just before `start` is, past the pairs inside it, or the text's end."""
    depth = 0
    index = start

    while index < len(text) and not (depth == 0 and text[index] == closing):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
        index += 1
    return index


def _find_qualifiers(group: str, holds_pattern: bool) -> str:
    """The qualifiers a group of a glob gives: all of `(#q…)`, none of a group of flags `(#…)` or of one holding a `|`
    or an inner group, which zsh reads as a pattern, and all of any other group (zsh 5.9 documentation, checked
    2026-12-03)."""
    if group.startswith(EXPLICIT_QUALIFIERS_START):
        return group[len(EXPLICIT_QUALIFIERS_START) :]
    elif group.startswith(GLOB_FLAGS_START) or holds_pattern:
        return ""
    else:
        return group


def _is_substituted(piece: str) -> bool:
    """Whether a piece of text the lexer read gives a value only the run knows: a substitution, a variable, or a
    process substitution."""
    return _has_expansion(piece) or piece.startswith(PROCESS_SUBSTITUTION_STARTS)


def _is_command_start(words: list[Word]) -> bool:
    """Whether a command starts after these words: none, reserved words, and `time`, as in `time ! (cmd)` (checked in
    zsh 5.9, 2026-12-03)."""
    return _count_command_start_words(words) == len(words)


def _is_loop_header(current: SimpleCommand) -> bool:
    """Whether a `((` here, or the `(( ))` just read, is the header of a counting `for`, after which bash and zsh
    read a command, as in `for ((i = 0; i < 2; i++)) { git push; }` (checked in bash 3.2 and zsh 5.9, 2026-12-03)."""
    rest = current.words[_count_command_start_words(current.words) :]

    return len(rest) == 1 and _is_unquoted(rest[0], FOR_WORD)


def _is_unquoted(word: Word, text: str) -> bool:
    return not word.quoted and word.text == text


def _is_at_loop_list(words: list[Word]) -> bool:
    """Whether a `(` after these words holds the list of zsh's short loop: `for`, `foreach`, or `select` and the
    names it sets."""
    texts = [None if word.quoted else word.text for word in words[_count_command_start_words(words) :]]
    names = texts[1:]

    return bool(names) and texts[0] in SHORT_LOOP_WORDS and all(_is_name(text) and text != IN_WORD for text in names)


def _is_name(text: str | None) -> bool:
    return text is not None and NAME_PATTERN.fullmatch(text) is not None


def _find_folder_mode_places(words: list[str]) -> frozenset[int]:
    """Where the separate words mkdir mode options take stand among the options before the first operand, `--`, or a
    lone `-`."""
    places: set[int] = set()
    index = 0

    while index < len(words) and _is_folder_maker_option(words[index]):
        if _takes_separate_mode(words[index]):
            places.add(index + 1)
            index += 2
        else:
            index += 1
    return frozenset(places)


def _is_folder_maker_option(word: str) -> bool:
    return word.startswith(OPTION_PREFIX) and word not in (OPTION_END, OPTION_PREFIX)


def _takes_separate_mode(word: str) -> bool:
    """`--mode`, or a short bundle whose first `m` is its last letter, as `-m` and `-pm`; `-m700` holds its mode."""
    letters = word[len(OPTION_PREFIX) :]
    is_short = not word.startswith(LONG_OPTION_PREFIX)

    return word == FOLDER_MODE_OPTION or (is_short and letters.find(FOLDER_MODE_LETTER) == len(letters) - 1)


def _find_qualifier_subscripts(qualifiers: str) -> list[str]:
    """The subscripts in the qualifiers of a glob, which zsh reads as math, as `1,$n` in `*(om[1,$n])`."""
    return _find_subscripts_after(qualifiers, QUALIFIER_SUBSCRIPT_START_PATTERN)


def _split_element_assignment(text: str) -> tuple[str, str, str] | None:
    closing = _find_subscript_close(text)
    operator = ELEMENT_ASSIGNMENT_OPERATOR_PATTERN.match(text, closing + 1) if closing is not None else None

    if closing is not None and operator:
        opening = text.index(SUBSCRIPT_OPEN)

        return text[:opening], text[opening + len(SUBSCRIPT_OPEN) : closing], text[operator.end() :]
    else:
        return None


def _find_subscript_close(text: str) -> int | None:
    """Where the subscript of a name the text starts with closes, past an `=` or brackets inside it, or None when
    the text does not start with a name and `[`."""
    start = SUBSCRIPTED_NAME_PATTERN.match(text)

    if start:
        return _find_closing_bracket(text, start.end(), *MATH_BRACKETS)
    else:
        return None


def _add_element_value(state: _ExpansionState, array: str, value: _Argument) -> None:
    """Keep each value the line gives an array's elements, under a key no variable name takes."""
    key = f"{array}{ELEMENT_VALUES_SUFFIX}"

    state.variables[key] = _make_unsure_argument(state.variables.get(key), value)


def _list_held_values(name: str, state: _ExpansionState) -> list[_Argument]:
    """The values a name may hold, with those the line gives its array's elements; once the line declares a name
    reference, an assignment through it may give any name a value only the run knows."""
    if NAME_REFERENCE_KEY in state.variables:
        return [_make_hidden_argument()]
    else:
        values = [_read_variable(name, state), state.variables.get(f"{name}{ELEMENT_VALUES_SUFFIX}")]

        return [value for value in values if value is not None]


def _is_leading_assignment(argument: _Argument) -> bool:
    """A word the shell takes as an assignment: a name and `=` outside quotes, or an array element's assignment as
    the line writes it (`Word.assigns_element`), whatever text its subscript's value gives."""
    return bool(ASSIGNMENT_PATTERN.match(argument.unquoted_prefix)) or argument.assigns_element


def _is_program_assignment(argument: _Argument) -> bool:
    """A word `env` or `sudo` sets as a variable for the program it runs: a word before the program's name with an
    `=` after its first character, whether or not the shell would take the name, as `env 'a b=1' git` runs git
    (macOS env and sudo, 2026-12-23). A word that starts with `=` is none, since `env =ls` sets no variable and zsh
    reads an unquoted `=ls` as the path of the `ls` program."""
    return argument.text.find(ASSIGNMENT_SEPARATOR) > 0


def _reads_subscript_alike(inner: str) -> bool:
    """Whether both shells surely end a subscript at the same `]`: outside whole `'…'` quotes with no bracket in them,
    which both read as text, as in `a['$(cmd)']`, its text holds no other quote, backslash, substitution, or bracket.
    Any other shape reads both ways, since a scan short of zsh's own reading missed `$'…'`, a comment in `$( )`, and
    `$(( ))` (reviews of plan v2 and of the code, 2026-12-27)."""
    outside = _SUBSCRIPT_PLAIN_QUOTE_PATTERN.sub("", inner)

    return not any(mark in outside for mark in _SUBSCRIPT_UNIT_MARKS)


def _skip_line_continuations(text: str, start: int) -> int:
    """Where the text goes on past the line continuations at `start`, which both shells drop before reading."""
    index = start

    while text.startswith(LINE_CONTINUATION, index):
        index += len(LINE_CONTINUATION)
    return index


def _find_literal_subscript_end(text: str, start: int) -> int:
    """Where the subscript whose `[` is at `start` ends, past its `]`, counting the brackets as written, or -1 when
    none closes it."""
    depth = 0

    for index in range(start, len(text)):
        depth += {SUBSCRIPT_OPEN: 1, BRACKET_MATH_CLOSE: -1}.get(text[index], 0)
        if depth == 0:
            return index + 1
    return -1


def _is_element_assignment_source(source: str) -> bool:
    """Whether a word as the line writes it assigns an array element: past the name and `[`, bash counts the brackets
    as written, quotes, escapes, and substitutions included, and needs an `=` or `+=` right after the `]` that closes
    them, so `X["]"]=1` and `X[${a:-]}]=1` are no assignments while `X[${a:-"}"]=1` is one (bash 3.2.57,
    2026-12-23), once the line continuations both shells drop first are gone, as in `X[1]\\<newline>=1`."""
    source = _fold_line_continuations(source)
    start = SUBSCRIPTED_NAME_PATTERN.match(source)
    depth = 1
    index = start.end() if start else len(source)

    while index < len(source) and depth > 0:
        depth += {SUBSCRIPT_OPEN: 1, BRACKET_MATH_CLOSE: -1}.get(source[index], 0)
        index += 1
    return start is not None and depth == 0 and ELEMENT_ASSIGNMENT_OPERATOR_PATTERN.match(source, index) is not None


def _hide_tilde_folders(word: Word, state: _ExpansionState) -> tuple[Word, bool]:
    """A word with each `~` form the shell expands written out, at its unquoted start, or at an assignment value's start
    and after each `:` in it: `~+` is the folder the shell is in, and `~-`, the folder before, a folder-stack place
    such as `~1`, or a name no user has, which zsh may take as a named folder, are folders only the run knows, and an
    assignment, an array element's included, keeps `~` and `~user` as the folders they name, as both shells do when
    they assign, while elsewhere they stay for the reader of the path; and whether the word starts with such a folder
    (bash 3.2 and zsh 5.9, 2026-12-23)."""
    prefix = word.unquoted_prefix
    value_start = _find_assigned_value_start(word)
    is_assignment = value_start is not None
    first = value_start or 0
    separators = [index + 1 for index in range(first, len(prefix)) if prefix[index] == ASSIGNED_LIST_SEPARATOR]
    starts = [first, *separators] if is_assignment else [0]
    ends = (os.sep, ASSIGNED_LIST_SEPARATOR) if is_assignment else (os.sep,)
    text, kept, hides_folder = word.text, len(prefix), False

    for start in reversed(starts):
        found = [index for index in (prefix.find(end, start) for end in ends) if index >= 0]
        end = min(found) if found else (len(prefix) if prefix == word.text else start)
        folder = _read_tilde_folder(prefix[start:end], state, is_assignment)

        if folder is not None:
            text, kept = text[:start] + folder + text[end:], start
            hides_folder = hides_folder or (start == 0 and folder == UNKNOWN_MARK)
    return dataclasses.replace(word, text=text, unquoted_prefix=prefix[:kept]), hides_folder


def _find_assigned_value_start(word: Word) -> int | None:
    """Where the value of an assignment the word makes starts, an array element's included, or None."""
    prefix = word.unquoted_prefix
    assignment = ASSIGNMENT_PATTERN.match(prefix)
    closing = _find_subscript_close(prefix) if word.assigns_element else None
    operator = ELEMENT_ASSIGNMENT_OPERATOR_PATTERN.match(prefix, closing + 1) if closing is not None else None

    if assignment:
        return assignment.end()
    elif operator:
        return operator.end()
    else:
        return None


def _read_tilde_folder(head: str, state: _ExpansionState, in_value: bool) -> str | None:
    """The folder a `~` form stands for, as `_hide_tilde_folders` says, or None where it stays; in an assignment, a
    `HOME` the line sets makes `~` known only when the line runs."""
    sets_home = not _list_set_names([], state).isdisjoint({HOME_VARIABLE, NAME_REFERENCE_KEY})

    if not head.startswith(HOME_TILDE):
        return None
    elif head == CURRENT_FOLDER_TILDE:
        return state.cwd if state.cwd is not None else UNKNOWN_MARK
    elif head == _PREVIOUS_FOLDER_TILDE and _is_known_absolute(state.variables.get(_PREVIOUS_FOLDER_KEY)):
        return state.variables[_PREVIOUS_FOLDER_KEY].text
    elif HIDDEN_FOLDER_TILDE_PATTERN.fullmatch(head) or os.path.expanduser(head) == head:
        return UNKNOWN_MARK
    elif in_value and head == HOME_TILDE and sets_home:
        return UNKNOWN_MARK
    elif in_value:
        return os.path.expanduser(head)
    else:
        return None


def _read_cd_folder(target: _Argument) -> str:
    """The folder a written `cd` target names: a `~` the line quotes is a folder of that name, as `cd '~'` enters
    `./~` (bash 3.2 and zsh 5.9, 2026-12-23)."""
    return os.path.join(os.curdir, target.text) if target.quotes_tilde else target.text


def _read_leading_tilde(word: Word, text: str) -> tuple[bool, bool]:
    """Whether the `~` a word's resolved text starts with is a folder of that name in both shells, as the line writes
    it in quotes or after a backslash, as in `'~'`, `"~/x"`, `\\~`, or `$'~'`, and whether the shells may differ or
    the hook cannot tell: bash expands only a `~` that starts the word with no quote up to the first `/`, zsh one no
    quote covers, after empty quotes too, as in `~''` or `''~`, and neither one an expansion gives, as `"$W"` with
    `W='~'` (bash 3.2 and zsh 5.9, 2026-12-23)."""
    source = _fold_line_continuations(word.source)
    unquoted = EMPTY_QUOTES_PATTERN.sub("", source, count=1)
    head = source.split(os.sep, 1)[0]
    is_quoted = QUOTED_TILDE_PATTERN.match(unquoted) is not None

    if not text.startswith(HOME_TILDE):
        return False, False
    elif unquoted.startswith(HOME_TILDE):
        return False, unquoted != source or any(character in head for character in TILDE_QUOTE_STARTS)
    else:
        return is_quoted, not is_quoted


def _read_given_value(arguments: list[_Argument]) -> _Argument:
    """The value a loop or a reading builtin gives its variables: known only when the line runs, with a loop's known
    words after `in` as the texts it may have, or the output of `printf -v name` or zsh's `print -v name` when the
    hook can work it out."""
    words = [argument.text for argument in arguments]
    name = os.path.basename(words[0]) if words else ""

    if name in LOOP_KEYWORDS and IN_WORD in words[2:3]:
        items = arguments[3:]
        texts = tuple(sorted({item.text for item in items if not item.dynamic}))
        is_known = all((item.count_known or _is_number_item(item)) and not _holds_unknown_text(item) for item in items)
        is_whole = any(item.whole_number for item in items)

        return dataclasses.replace(
            _make_hidden_argument(),
            reread_texts=texts,
            texts_known=is_known,
            whole_number=is_whole,
        )
    elif name in FORMAT_PRINT_NAMES and _list_print_variables(words):
        return _read_print_value(arguments)
    else:
        return _make_hidden_argument()


def _read_hash_words(words: list[_Argument]) -> tuple[_Argument | None, list[_Argument]]:
    """The file `hash -p` gives, joined to its letter or in the next word, and the names after the options."""
    path = None
    index = 0

    while index < len(words) and _is_option(words[index].text) and words[index].text != OPTION_END:
        letters = words[index].text[1:]
        at = letters.find(HASH_PATH_LETTER)

        if at >= 0 and letters[at + 1 :]:
            path = dataclasses.replace(words[index], text=letters[at + 1 :])
        elif at >= 0 and index + 1 < len(words):
            index += 1
            path = words[index]
        index += 1
    if index < len(words) and words[index].text == OPTION_END:
        index += 1
    return path, words[index:]


def _changes_grammar(base: str, arguments: list[_Argument]) -> bool:
    """Whether a builtin may change how the shell reads later text, as zsh's `ignore_close_braces` or bash's
    `extglob` do: `setopt`, `unsetopt`, `emulate`, `shopt`, and `set -o` with an option other than those that
    only change how commands run."""
    words = [argument.text for argument in arguments[1:]]
    named = [words[index + 1] for index, option in enumerate(words[:-1]) if SET_OPTION_PATTERN.fullmatch(option)]

    sets_grammar = base == SET_NAME and any(name not in RUNNING_SHELL_OPTIONS for name in named)

    return base in GRAMMAR_OPTION_COMMANDS or sets_grammar


def _may_turn_on_glob_subst(base: str, arguments: list[_Argument]) -> bool:
    """Whether a builtin may turn on zsh's `glob_subst`, which reads each value a later `$name` gives as a glob whose
    qualifiers may run code (checked in zsh 5.9, 2026-12-03): `setopt`, `unsetopt`, or `emulate` with a word naming
    the option either way, a pattern of names, or a word only the run knows, and `set` with such a name after `-o`."""
    if base in OPTION_SETTING_COMMANDS:
        words = arguments[1:]
    elif base == SET_NAME:
        places = read_set_options([argument.text for argument in arguments[1:]]).name_places
        words = [arguments[place + 1] for place in places]
    else:
        words = []
    return any(word.dynamic or _may_name_glob_subst(word.text) for word in words)


def _may_name_glob_subst(text: str) -> bool:
    return GLOB_SUBST_OPTION in _normalize_option_name(text) or not OPTION_PATTERN_CHARACTERS.isdisjoint(text)


def _list_written_values(words: list[str], stdin_texts: list[_Argument], given: _Argument) -> list[str]:
    """The texts a reading builtin may write to its variables, which the shell reads as math for one that holds
    `-i`: only the output of `printf -v` or `print -v` when the hook works it out, and otherwise each text it may
    give, `read`'s input also as `read` leaves it without `-r`, each backslash dropped and the character after it
    kept (checked in bash 3.2 and zsh 5.9, 2026-12-05)."""
    name = os.path.basename(words[0])
    given_texts = _list_value_texts(given)

    if name in FORMAT_PRINT_NAMES and not given.dynamic:
        return given_texts
    else:
        texts = [*_list_read_values(words, stdin_texts), *given_texts]
        unescaped = [_remove_read_escapes(text) for text in texts] if name == READ_NAME else []

        return list(dict.fromkeys([*texts, *unescaped]))


def _remove_read_escapes(text: str) -> str:
    """`read` without `-r` drops a backslash and keeps the character after it, except a line break, which it drops
    too."""
    return READ_ESCAPE_PATTERN.sub(lambda match: "" if match.group(1) == LINE_BREAK else match.group(1), text)


def _keep_earlier_value(earlier: _Argument | None, given: _Argument) -> _Argument:
    return given if earlier is None else _make_unsure_argument(earlier, given)


def _read_print_value(arguments: list[_Argument]) -> _Argument:
    """The value `printf -v name` or zsh's `print -v name` gives: its output when the hook can work it out, a number
    for a `printf` format of numbers only, and otherwise a value only the run knows."""
    words = [argument.text for argument in arguments]
    values, start = _read_print_options(words)
    is_print = os.path.basename(words[0]) == PRINT_NAME
    output = _read_print_output(arguments, values, start) if is_print else _format_printf_operands(arguments[start:])

    if not output.dynamic:
        return _make_literal_argument(output.text)
    elif not is_print and any(map(_is_number_format, arguments[start : start + 1])):
        return _make_number_argument()
    else:
        return _make_hidden_argument()


def _read_print_output(arguments: list[_Argument], values: list[_OptionValue], start: int) -> _Argument:
    """What zsh's `print` gives: its words after the `-` that may end its options, joined by blanks, or its `-f`
    format applied to them as `printf` does, when its other options are only `-n` and `-r` and, without `-r`, no
    word holds a backslash, which it reads as an escape (checked in zsh 5.9, 2026-12-05); otherwise known only when
    the line runs."""
    words = [argument.text for argument in arguments]
    letters = _list_print_letters(words, values, start)
    formats = _list_print_formats(values)
    operands = words[start + 1 :] if words[start : start + 1] == [PRINT_OPTIONS_END] else words[start:]
    has_escape = PRINT_RAW_LETTER not in letters and any(BACKSLASH in operand for operand in operands)
    is_dynamic = any(argument.dynamic for argument in arguments)
    is_known = letters <= PRINT_KNOWN_OUTPUT_LETTERS and not has_escape and not is_dynamic

    if is_known and formats:
        output = _apply_printf_format(formats[-1], operands)
    elif is_known:
        output = " ".join(operands)
    else:
        output = None
    return _make_unknown_text() if output is None else _make_literal_text(output)


def _list_print_letters(words: list[str], values: list[_OptionValue], start: int) -> set[str]:
    """The option letters `print` or `printf` words give before the operands, each word read up to the letter that
    takes a value, whose value follows it or fills the next word."""
    value_words = {value.position for value in values if not value.is_attached}
    option_words = [word for position, word in enumerate(words[1:start], 1) if position not in value_words]
    flags = {
        letter
        for word in option_words
        if word != OPTION_END
        for letter in itertools.takewhile(lambda character: character not in PRINT_VALUE_LETTERS, word[1:])
    }

    return flags | {value.letter for value in values}


def _has_relative_search_folder(state: _ExpansionState) -> bool:
    """Whether the search path the line starts with holds an empty or relative folder, which the shell reads from
    the folder the line is in, so a `cd` may put a file of a program's name first (review of the code,
    2026-12-23)."""
    folders = state.environment.get(SEARCH_PATH_VARIABLE, "").split(os.pathsep)

    return not all(map(os.path.isabs, folders))


def _changes_search_path(state: _ExpansionState) -> bool:
    names = (SEARCH_PATH_VARIABLE, SEARCH_PATH_ARRAY)

    return any(name in state.variables or name in state.command_variables for name in names)


def _list_reread_texts(name: str, state: _ExpansionState) -> list[str]:
    """The texts a variable may hold, with the values the line gives its array's elements. The shell reads them again
    as math or zsh's `${(e)name}`, running what they hide, so a secret-looking name, whose value the parser never
    reads, raises as running it as code does (plan-secret-mask-v2 merged with the re-read checks, 2026-12-01)."""
    if is_secret_variable_name(name):
        raise SecretCodeError(_SECRET_CODE_MESSAGE)
    else:
        values = [_read_variable(name, state), state.variables.get(f"{name}{ELEMENT_VALUES_SUFFIX}")]

        return [text for value in values if value is not None for text in _list_value_texts(value)]


def _list_value_texts(value: _Argument) -> list[str]:
    """The texts a value may have: its own, unless it is known only when the line runs, and the others it may have."""
    own = [] if value.text == DYNAMIC_PLACEHOLDER else [value.text]

    return [*own, *value.reread_texts]


def _list_all_value_texts(values: Iterable[_Argument]) -> list[str]:
    return [text for value in values for text in _list_value_texts(value)]


def _make_unsure_argument(*values: _Argument | None) -> _Argument:
    """A value known only when the line runs, which may have the texts of any of the given values."""
    texts = set(_list_all_value_texts(value for value in values if value is not None))
    texts_known = not any(value is not None and _holds_unknown_text(value) for value in values)
    whole_number = any(value is not None and value.whole_number for value in values)

    return dataclasses.replace(
        _make_hidden_argument(),
        reread_texts=tuple(sorted(texts)),
        texts_known=texts_known,
        whole_number=whole_number,
    )


def _give_word_texts(own: _Argument, values: list[_Argument]) -> _Argument:
    """The value `name=(...)` gives the name itself, known only when the line runs, as `$name` reads the first word
    in bash and all of them in zsh, so its texts are those of the words and known when theirs are."""
    merged = _make_unsure_argument(*values)

    return dataclasses.replace(own, reread_texts=merged.reread_texts, texts_known=merged.texts_known)


def _make_number_argument() -> _Argument:
    return dataclasses.replace(_make_hidden_argument(), texts_known=True)


def _make_math_number_argument() -> _Argument:
    return dataclasses.replace(_make_number_argument(), whole_number=True)


def _is_number_value(value: _Argument) -> bool:
    return value.dynamic and _is_number_when_whole(value)


def _holds_unknown_text(value: _Argument) -> bool:
    """Whether a value may hold text the hook cannot know: one known only when the line runs whose texts are neither
    numbers nor ones the line gives it, which the shell runs the substitutions of when it reads it again as math
    (plan-parser-gaps 8, 2026-12-02)."""
    return value.dynamic and not value.texts_known


def _record_last_word(arguments: list[_Argument], state: _ExpansionState) -> None:
    """Keep `$_`, the last word of the command that ran, where bash and zsh agree on it (checked in bash 3.2 and zsh
    5.9, 2026-12-01): a `for`, `select`, or `case` head sets none, and a declaration, `alias`, `eval`, `source`,
    or `exec`, also behind `builtin`, `command`, or `time`, sets it by rules that differ, as a word bash splits or
    a glob does, so after those it is known only when the line runs, as it is throughout a shell that does not set
    it, such as dash."""
    name = _find_wrapped_name(arguments)
    last = arguments[-1]
    is_certain = last.count_known and not last.dynamic and not last.split_apart and state.sets_last_word

    if name in HEADER_OPENERS:
        state.mark_last_word_unsure()
    elif name in LAST_WORD_UNSURE_NAMES or not is_certain:
        state.mark_last_word_unsure(last)
    else:
        state.variables[LAST_ARGUMENT_NAME] = last


def _find_wrapped_name(arguments: list[_Argument]) -> str:
    """The name of the command that wrappers such as `builtin`, `command -p`, or `time` run, or the first name when
    the words hold nothing past them."""
    names = [os.path.basename(argument.text) for argument in arguments]
    wrapped = itertools.dropwhile(lambda name: name in CURRENT_SHELL_WRAPPERS or name.startswith(OPTION_PREFIX), names)

    return next(wrapped, names[0])


def _is_arithmetic_start(current: SimpleCommand) -> bool:
    """`((` opens an arithmetic command at a command's start, after reserved words such as `if`, `do`, or `!`, after
    `time`, and after `for`, which it turns into a counting loop (checked in bash 3.2 and zsh 5.9, 2026-12-01)."""
    return _is_command_start(current.words) or _is_loop_header(current)


def _move_value_reads(commands: list[SimpleCommand], owner: SimpleCommand) -> list[SimpleCommand]:
    """The commands a here-document's substitutions run, with the math and the names to expand again its body reads
    moved onto the command it feeds, which reads them before it runs."""
    last = commands[-1] if commands else None

    if last is not None and not last.words and not last.subshells:
        owner.math_texts.extend(last.math_texts)
        owner.reexpanded_names.extend(last.reexpanded_names)
        return commands[:-1]
    else:
        return commands


def _join_aliases(first: _ShellSnapshot, second: _ShellSnapshot) -> dict[str, tuple[str | None, ...]]:
    """Every definition either state gives an alias, None standing for a state that gives it none."""
    names = dict.fromkeys([*first.aliases, *second.aliases])

    return {
        name: tuple(dict.fromkeys([*first.aliases.get(name, (None,)), *second.aliases.get(name, (None,))]))
        for name in names
    }


def _read_declaration_letters(words: list[str], prefixes: str = DECLARATION_OPTION_PREFIXES) -> set[str]:
    """The attribute letters a declaration's options name, `-` giving each and `+` taking it away."""
    return {
        letter
        for word in words
        if _is_shell_option(word) and word != OPTION_END and word[0] in prefixes
        for letter in word[1:]
    }


def _gives_text_shape(word: str) -> bool:
    """Whether a declaration's word gives zsh an output base or a width, as `16` in `-i 16`, `-i16`, or `-R2`."""
    return word.isdigit() or (_is_shell_option(word) and any(character.isdigit() for character in word))


def _reads_math(value: _Argument | None) -> bool:
    return bool(_read_math_letters(value))


def _read_array_name(target: str) -> str:
    """The variable a target names: an array element's array, or the name itself."""
    return target.partition(SUBSCRIPT_OPEN)[0]


def _read_math_letters(value: _Argument | None) -> frozenset[str]:
    return frozenset() if value is None else value.math_letters


def _list_given_math_letters(name: str, words: list[str]) -> frozenset[str]:
    """The attributes a declaration gives that make the shell read values as math: the one zsh's `integer` or
    `float` gives, or those its options leave given."""
    if name in NUMBER_DECLARATION_LETTERS:
        return frozenset(NUMBER_DECLARATION_LETTERS[name])
    elif name in MATH_ATTRIBUTE_DECLARATIONS:
        return _apply_math_options(words)
    else:
        return frozenset()


def _apply_math_options(words: list[str]) -> frozenset[str]:
    """The math attributes a declaration's options leave given, read in order as zsh does, so `+i -i` gives `-i`
    and `-i +i` gives nothing (checked in zsh 5.9, 2026-12-05); bash gives neither, so this reads as much as either
    shell."""
    given: frozenset[str] = frozenset()

    for word in words:
        is_option = _is_shell_option(word) and word != OPTION_END
        named = MATH_DECLARATION_LETTERS.intersection(word[1:]) if is_option else frozenset()
        given = given | named if word.startswith(OPTION_PREFIX) else given - named
    return given


def _is_shell_option(text: str) -> bool:
    return (text.startswith("-") or text.startswith("+")) and len(text) > 1


def _read_target_folder_option(words: list[str], index: int, value_letters: str) -> tuple[str | None, int]:
    """The folder the option at `index` names, or None, with how many words it takes: a long option that begins
    `--target-directory` takes the text after `=` or the next word, and in a group of short letters the first letter
    that takes a value takes the rest of the group or the next word."""
    word = words[index]
    name, separator, inline = word.partition("=")
    following = words[index + 1] if index + 1 < len(words) else ""
    letters = word[1:] if _is_short_option(word) else ""
    position = next((place for place, letter in enumerate(letters) if letter in value_letters), None)

    if len(name) > len(OPTION_END) and name.startswith(OPTION_END) and TARGET_FOLDER_OPTION.startswith(name):
        return (inline, 1) if separator else (following, 2)
    elif position is None:
        return None, 1
    else:
        attached = letters[position + 1 :]
        value = attached or following
        used = 1 if attached else 2

        return (value if letters[position] == TARGET_FOLDER_LETTER else None), used


def _is_dynamic_at(arguments: list[_Argument], index: int) -> bool:
    return index < len(arguments) and arguments[index].dynamic


def _may_hold_options(arguments: list[_Argument], index: int, stdin_texts: list[_Argument]) -> bool:
    """Whether the word a shell stopped reading options at is known only when the line runs and may be options, such
    as `+n`, that change what the words after it or the input do; one quoted word with nothing after it and no input
    leaves the shell nothing to run either way, and a word that starts with known text other than a dash or a plus is
    the script's name, after which the shell reads no options."""
    text = arguments[index].text if index < len(arguments) else ""
    may_be_option = text.startswith(("-", "+")) or UNKNOWN_PART_PATTERN.match(text) is not None
    stops_on_unknown = _is_dynamic_at(arguments, index) and may_be_option and arguments[index - 1].text != OPTION_END

    return stops_on_unknown and (not arguments[index].count_known or index + 1 < len(arguments) or bool(stdin_texts))


def _has_shell_shebang(content: str) -> bool:
    return _read_shebang_shell(content) in SHELL_NAMES


def _enter_script_shell(state: _ExpansionState, content: str) -> _ExpansionState:
    shell = _read_shebang_shell(content)
    separates_last_part = shell not in CURRENT_SHELL_PIPE_SHELLS

    return dataclasses.replace(
        state,
        last_part_in_subshell=separates_last_part,
        sets_last_word=shell in LAST_WORD_SHELLS,
    )


def _read_shebang_shell(content: str) -> str:
    """The program a file's first line runs it with, read past `env`; "" when the file has no such line."""
    first_line = content.split("\n", 1)[0]
    words = first_line[len(SHEBANG):].split() if first_line.startswith(SHEBANG) else []
    interpreter = os.path.basename(words[0]) if words else ""
    arguments = [word for word in words[1:] if not word.startswith("-")]

    if interpreter == ENV_NAME:
        return os.path.basename(arguments[0]) if arguments else ""
    else:
        return interpreter
