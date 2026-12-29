"""Judge secrets at read time: which commands and reads would show a secret, so the read guard refuses them or masks
what they show before the conversation records it. Which values in a text are secrets is judged in secret_text.py,
and which files hold secrets in secret_paths.py, which the shell command parser shares.

Claude Code saves every tool result in the session's transcript and attaches recently read files again after a
compaction, so a secret a tool shows stays there (checked with fake values on Claude Code 2.1.332, 2026-11-30). The
commit check (secret_files.py) judges added lines narrowly so that it rarely stops a commit by mistake; reading is
judged more broadly here, since a value masked by mistake costs a second look through masked-read.py, while a value
shown by mistake must be rotated. The rules were measured on the tool results of the week before 2026-11-30 (plan v2).
"""

from __future__ import annotations

import fnmatch
import functools
import glob
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from urllib.parse import unquote, urlparse

from command_reading import (
    LINE_BREAK,
    RUN_TIME_PREFIX,
    SSH_FAMILY,
    URL_SCHEME_PATTERN,
    VALUE_SEPARATOR,
    is_distinctive_end,
    is_hidden,
    is_remote,
    is_short_option,
    is_unplaced_path,
    join_cwd,
    join_folder,
    list_code_strings,
    list_operands,
    names_action,
    read_program,
)
from remote_hosts import SSH_PROGRAM
from secret_files import (
    is_secret_variable_name,
    names_secret_variable,
)
from secret_paths import (
    DENIED_HERE_DETAIL,
    PUBLIC_KEY_SUFFIX,
    WHOLE_FOLDER_SUFFIX,
    SecretFinding,
    SecretKind,
    find_file_secret,
    is_credential_store,
    is_denied_here,
    is_in_store_folder,
    is_within_denied_rule,
    judge_file_name,
    list_credential_stores,
    list_resolved_stores,
    names_denied_folder,
    read_file_bytes,
    resolve_path,
)
from secret_text import (
    is_path_value,
    is_placeholder,
    list_field_spans,
    list_json_secrets,
)
from secret_walks import (
    BothFilters,
    FolderRead,
    GlobFilter,
    NameFilter,
    clear_walks,
    list_walked_secrets,
    matches_name_glob,
)
from shell_command import (
    FIND_EXEC_ACTIONS,
    FIND_EXEC_TERMINATORS,
    FIND_GROUP_OPEN,
    FIND_LEADING_OPTIONS,
    FIND_NEGATIONS,
    FIND_PROGRAM,
    FIND_PROGRAMS,
    LONG_OPTION_PREFIX,
    LOOP_KEYWORDS,
    OPTION_END,
    OPTION_PREFIX,
    CommandCall,
    find_script_index,
    is_gh_help_call,
    parse_git_command,
    prints_gh_credential,
    split_ssh_command,
    starts_find_expression,
)
from skill_gate_records import get_config_directory

_KNOWN_VALUE_MIN_LENGTH = 6
_STORE_READ_LIMIT = 64 * 1024
_WILDCARD_MARK = "*"
_WILDCARD_MARKS = (_WILDCARD_MARK, "?", "[")
_DECODE_ERRORS = "replace"
_TEXT_ENCODING = "utf-8"
_PATH_SEPARATOR = "/"
_HOME_PATH_PATTERN = re.compile(r"/(?:home|Users)/[^/]+/(?P<rest>.+)|/root/(?P<root_rest>.+)")
_HOME_PREFIX = "~/"
_CONTENT_FREE_PROGRAMS = frozenset(
    {
        "ls",
        "stat",
        "file",
        "test",
        "[",
        "[[",
        "wc",
        "du",
        "echo",
        "printf",
        "touch",
        "chmod",
        "chown",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "df",
    }
)
_NAME_ONLY_GIT_ACTIONS = frozenset({"check-ignore", "ls-files", "status", "rm"})
_INPUT_ONLY_PROGRAMS = frozenset({"cd", "pwd", "cut", "tr", "head", "tail", "uniq"})
_NON_SHOWING_SHELL_WORDS = frozenset(
    {
        "case",
        "local",
        "typeset",
        "declare",
        "integer",
        "float",
        "readonly",
        "export",
        "return",
        "exit",
        "break",
        "continue",
        "shift",
        "unset",
        "getopts",
        "true",
        "false",
        ":",
        "cd",
        "pushd",
        "popd",
        "pwd",
    }
)
_TREE_PROGRAM = "tree"
_TREE_CONTENT_OPTIONS = ("--fromfile", "--fromtabfile", "--hintro", "--houtro", "--infofile", "--info", "--gitfile")
_NAME_LIST_LONG_OPTIONS = {
    "du": ("--files0-from",),
    "wc": ("--files0-from",),
    "file": ("--files-from", "--magic-file"),
}
_NAME_LIST_LETTERS = {"file": frozenset("fm")}
_FIND_NAME_LIST_OPTION = "-files0-from"
_NO_MATCH_PATTERN = r"(?!)"
_FIND_PATTERN_TESTS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"}
)
_FIND_PRUNE = "-prune"
_SECRET_PRINTING_ACTIONS = (
    ("op", "read"),
    ("op", "item", "get"),
    ("aws", "configure", "get"),
    ("aws", "configure", "export-credentials"),
    ("gcloud", "auth", "print-access-token"),
    ("gcloud", "auth", "print-identity-token"),
    ("git", "credential", "fill"),
    ("npm", "token"),
)
KEYCHAIN_PROGRAM = "security"
_KEYCHAIN_DUMP = "dump-keychain"
_KEYCHAIN_LOOKUPS = frozenset({"find-generic-password", "find-internet-password"})
_KEYCHAIN_PRINT_LETTERS = frozenset({"w", "g"})
_ENVIRONMENT_LISTERS = frozenset({"printenv", "env", "set", "export"})
_DECLARING_PROGRAMS = frozenset({"declare", "typeset"})
# `declare +x` turns an attribute off, and given no name prints the variables, values included (review of the code,
# 2026-12-06).
_ATTRIBUTE_OFF_PREFIX = "+"
_NAME_REFERENCE_LETTER = "n"
_SET_PROGRAM = "set"
_EXPORT_PROGRAM = "export"
_EXPORT_PRINT_OPTION = "-p"
_FILE_VALUE_PREFIX = "@"
_SSH_KEY_OPTION = "-i"
_DEVICE_FOLDER = "/dev/"
_STORE_FOLDER_DETAIL = "inside a credential folder"
_MASKED_READ_SCRIPT = "masked-read.py"
_SCRIPTS_FOLDER = "scripts"
_INSTALLED_SCRIPT_PARTS = (".claude", _SCRIPTS_FOLDER, _MASKED_READ_SCRIPT)
_CONSUMING_PROGRAMS = frozenset({"source", ".", "ssh-add", "ssh-keygen", *SSH_FAMILY})
_MOVING_PROGRAMS = frozenset(
    {
        "cp",
        "mv",
        "ln",
        "rsync",
        "install",
        "ditto",
        "trash",
        "rm",
        "shred",
        "zip",
        "unzip",
        "tar",
        "mkdir",
        "rmdir",
        "open",
    }
)
_SHOWING_GIT_ACTIONS = frozenset(
    {
        "annotate",
        "archive",
        "blame",
        "cat-file",
        "diff",
        "difftool",
        "format-patch",
        "grep",
        "log",
        "range-diff",
        "show",
        "whatchanged",
    }
)
_IN_PLACE_EDITORS = frozenset({"sed", "gsed"})
_UNZIP_PROGRAM = "unzip"
_UNZIP_PRINT_LETTERS = frozenset({"p", "c"})
_TAR_PROGRAMS = frozenset({"tar", "bsdtar", "gtar"})
_TAR_PRINT_LETTER = "O"
_TAR_PRINT_OPTION = "--to-stdout"
_IN_PLACE_LETTER = "i"
_IN_PLACE_OPTION = "--in-place"
_OUTPUT_DEVICES = ("/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/1", "/dev/fd/2")
_GREP_FAMILY = ("grep", "egrep", "fgrep", "ggrep")
_RIPGREP_PROGRAM = "rg"
_AG_PROGRAM = "ag"
_UGREP_PROGRAM = "ugrep"
_PATTERN_FIRST_PROGRAMS = frozenset(
    {*_GREP_FAMILY, _RIPGREP_PROGRAM, _AG_PROGRAM, _UGREP_PROGRAM, "jq", "awk", "gawk", "sed", "gsed", "perl"}
)
_SEARCH_TEXT_OPTIONS = frozenset({"-e", "--regexp"})
_TEXT_VALUE_OPTIONS = {
    **dict.fromkeys((*_GREP_FAMILY, _RIPGREP_PROGRAM, _AG_PROGRAM, _UGREP_PROGRAM), _SEARCH_TEXT_OPTIONS),
    **dict.fromkeys(("sed", "gsed"), frozenset({"-e", "--expression"})),
    "diff": frozenset({"--label", "-L"}),
}
_EXCLUDED_NAME_OPTIONS = {
    **dict.fromkeys((*_GREP_FAMILY, _UGREP_PROGRAM), frozenset({"--exclude", "--exclude-dir"})),
    _AG_PROGRAM: frozenset({"--ignore", "--ignore-dir"}),
    "ack": frozenset({"--ignore-file", "--ignore-dir", "--ignore-directory"}),
    "diff": frozenset({"-x", "--exclude"}),
}
_GLOB_SHORT_OPTION = "-g"
_GLOB_OPTION = "--glob"
_GLOB_OPTIONS = frozenset({_GLOB_SHORT_OPTION, _GLOB_OPTION, "--iglob"})
_GLOB_NEGATIONS = {_RIPGREP_PROGRAM: ("!",), _UGREP_PROGRAM: ("!", "^")}
_GLOB_LIST_PROGRAMS = frozenset({_UGREP_PROGRAM})
_GLOB_LIST_SEPARATOR = ","
_PATTERN_LETTERS = frozenset("ef")
_LONG_PATTERN_OPTIONS = ("--regexp", "--file", "--from-file", "--expression", "--source")
_GLOB_LETTER = "g"
_FIND_OR_WORDS = frozenset({"-o", "-or"})
_FIND_GROUP_CLOSE = ")"
_FIND_BARE_WORDS = frozenset(
    {
        "-print",
        "-print0",
        "-ls",
        "-depth",
        "-xdev",
        "-mount",
        "-follow",
        "-empty",
        "-true",
        "-false",
        "-nouser",
        "-nogroup",
        "-readable",
        "-writable",
        "-executable",
        "-delete",
        "-quit",
    }
)

_CURRENT_FOLDER = "."
_ACK_PROGRAM = "ack"
_DIFF_PROGRAM = "diff"
_RGREP_PROGRAM = "rgrep"
_GREP_LIKE_PROGRAMS = (*_GREP_FAMILY, _RGREP_PROGRAM, _UGREP_PROGRAM)
# ack and rgrep also take the pattern first; they count here only for the folders they search, so the words they name
# stay judged as before (review of the code, 2026-12-29: counting them for named files too let `ack .env notes.txt`
# pass, which goes to the user as its own change)
_SEARCH_PATTERN_FIRST_PROGRAMS = _PATTERN_FIRST_PROGRAMS | {_ACK_PROGRAM, _RGREP_PROGRAM}
# ripgrep, ag, ack, and rgrep search the folder they run in, or the folders they get, whole (their manuals, read
# 2026-12-29); grep, ugrep, and diff only with their recursive options.
_ALWAYS_WALKING_PROGRAMS = frozenset({_RIPGREP_PROGRAM, _AG_PROGRAM, _ACK_PROGRAM, _RGREP_PROGRAM})
_INPUT_READING_SEARCHES = frozenset({_RIPGREP_PROGRAM, _AG_PROGRAM, _ACK_PROGRAM})
_RIPGREP_SETTINGS_VARIABLE = "RIPGREP_CONFIG_PATH"
_NO_SETTINGS_OPTION = "--no-config"
_NO_IGNORE_OPTION = "--no-ignore"
_NO_DEREFERENCE_OPTION = "--no-dereference"
_ACK_NO_RECURSE_DEPTH = 1
_GLOB_FILTER_PROGRAMS = frozenset({_RIPGREP_PROGRAM, _UGREP_PROGRAM})
_RECURSIVE_LETTERS = {**dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset("rR")), _DIFF_PROGRAM: frozenset("r")}
_RECURSIVE_OPTIONS = ("--recursive", "--dereference-recursive")
_DIRECTORIES_OPTIONS = dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset({"-d", "--directories"}))
_DIRECTORIES_LONG_OPTION = "--directories"
_RECURSE_ACTION = "recurse"
_NAMES_ONLY_LETTERS = {
    **dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset("lLcq")),
    _RIPGREP_PROGRAM: frozenset("lcq"),
    _AG_PROGRAM: frozenset("lLcg"),
    _ACK_PROGRAM: frozenset("lLcfg"),
    _DIFF_PROGRAM: frozenset("q"),
}
_NAMES_ONLY_OPTIONS = {
    **dict.fromkeys(
        _GREP_LIKE_PROGRAMS,
        frozenset({"--files-with-matches", "--files-without-match", "--count", "--quiet", "--silent"}),
    ),
    _RIPGREP_PROGRAM: frozenset(
        {"--files-with-matches", "--files-without-match", "--files", "--count", "--count-matches", "--quiet"}
    ),
    _AG_PROGRAM: frozenset({"--files-with-matches", "--files-without-matches", "--count"}),
    _ACK_PROGRAM: frozenset({"--files-with-matches", "--files-without-matches", "--count"}),
    _DIFF_PROGRAM: frozenset({"--brief"}),
}
_UNRESTRICTED_LETTER = "u"
_UNRESTRICTED_OPTION = "--unrestricted"
_HIDDEN_UNRESTRICTED_COUNT = 2
_HIDDEN_OPTION = "--hidden"
_RIPGREP_HIDDEN_LETTERS = frozenset(".")
_AG_UNRESTRICTED_LETTERS = frozenset(_UNRESTRICTED_LETTER)
_AG_NO_IGNORE_LETTERS = frozenset("U")
_AG_NO_IGNORE_OPTION = "--skip-vcs-ignores"
_ACK_NO_RECURSE_LETTERS = frozenset("n")
_ACK_NO_RECURSE_OPTIONS = ("--no-recurse",)
_ACK_NAME_FILTER = "is:"
_INCLUDE_OPTIONS = dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset({"--include"}))
_SKIPPED_FILE_OPTIONS = {
    **dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset({"--exclude"})),
    _AG_PROGRAM: frozenset({"--ignore"}),
    _ACK_PROGRAM: frozenset({"--ignore-file"}),
    _DIFF_PROGRAM: frozenset({"-x", "--exclude"}),
}
_SKIPPED_FOLDER_OPTIONS = {
    **dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset({"--exclude-dir"})),
    _AG_PROGRAM: frozenset({"--ignore", "--ignore-dir"}),
    _ACK_PROGRAM: frozenset({"--ignore-dir", "--ignore-directory"}),
    _DIFF_PROGRAM: frozenset({"-x", "--exclude"}),
}
_LINK_LETTERS = {
    **dict.fromkeys(_GREP_LIKE_PROGRAMS, frozenset("RS")),
    _RIPGREP_PROGRAM: frozenset("L"),
    _AG_PROGRAM: frozenset("f"),
}
_LINK_OPTIONS = {
    **dict.fromkeys(_GREP_LIKE_PROGRAMS, ("--dereference-recursive",)),
    _RIPGREP_PROGRAM: ("--follow",),
    _AG_PROGRAM: ("--follow",),
    _ACK_PROGRAM: ("--follow",),
}
_DEPTH_OPTIONS = {
    _RIPGREP_PROGRAM: frozenset({"-d", "--max-depth", "--maxdepth"}),
    _AG_PROGRAM: frozenset({"--depth"}),
}
# ag counts the folders it goes down, its `--depth 0` reading the folder's own files (its search_dir, which starts at
# depth 0), one less than ripgrep's `--max-depth` (review of the code, 2026-12-29)
_DEPTH_OFFSETS = {_AG_PROGRAM: 1}
_ANY_NAME = "*"
_FIND_LINK_OPTION = "-L"
_FIND_FOLLOW_WORD = "-follow"
_FIND_MAX_DEPTH_WORD = "-maxdepth"
_FIND_NAME_TESTS = frozenset({"-name", "-iname"})
_FIND_REGEX_TESTS = frozenset({"-regex", "-iregex"})
_FIND_CASE_FOLDING_TESTS = frozenset({"-iname", "-ipath", "-iwholename", "-iregex"})


@dataclass(frozen=True)
class _OptionGrammar:
    """How a program reads its options: the short letters every common build of that name reads as flags or rejects,
    those every build that knows them reads with a value, and the long options that take none. Any other option may
    take the next word as its value, which keeps more words to judge rather than fewer, so a letter the builds of one
    name read apart, as GNU grep's `-X` takes a value where macOS grep's is a flag, is in neither set; `-C` takes a
    value in macOS grep (`C:` in its option string, and `grep -C a file` reads `a` as the count, checked 2026-12-17)
    as in GNU grep's manual, though the usage line writes `-C[num]`; ugrep, whose `-O` takes a value where macOS
    grep's is a flag and whose `-C` its option list gives an optional value, has a grammar of its own. Read from the
    programs' option lists (reviews of the code, 2026-12-17)."""

    flag_letters: frozenset[str] = frozenset()
    value_letters: frozenset[str] = frozenset()
    long_flags: frozenset[str] = frozenset()


_NO_OPTION_GRAMMAR = _OptionGrammar()
_GREP_GRAMMAR = _OptionGrammar(
    frozenset("0123456789EFGHIJLMOPRSTUVWYZabchijklnopqrsuvwxyz"),
    frozenset("ABCDdefm"),
    frozenset(
        {
            "--recursive",
            "--dereference-recursive",
            "--ignore-case",
            "--no-ignore-case",
            "--invert-match",
            "--word-regexp",
            "--line-regexp",
            "--count",
            "--files-with-matches",
            "--files-without-match",
            "--line-number",
            "--with-filename",
            "--no-filename",
            "--only-matching",
            "--quiet",
            "--silent",
            "--no-messages",
            "--extended-regexp",
            "--fixed-strings",
            "--basic-regexp",
            "--perl-regexp",
            "--text",
            "--null",
            "--null-data",
            "--byte-offset",
            "--initial-tab",
            "--line-buffered",
            "--color",
            "--colour",
        }
    ),
)
_UGREP_GRAMMAR = replace(
    _GREP_GRAMMAR,
    flag_letters=frozenset("EFGHILPRSTUVabchilnoqrsvwxz"),
    value_letters=frozenset("ABDdefm"),
)
_OPTION_GRAMMARS = {
    **dict.fromkeys(_GREP_FAMILY, _GREP_GRAMMAR),
    _UGREP_PROGRAM: _UGREP_GRAMMAR,
    _RIPGREP_PROGRAM: _OptionGrammar(
        frozenset(".0FHILNPSUVabchilnopqsuvwxz"),
        frozenset("ABCEMTdefgjmrt"),
        frozenset(
            {
                "--hidden",
                "--no-ignore",
                "--no-ignore-vcs",
                "--no-config",
                "--ignore-case",
                "--smart-case",
                "--case-sensitive",
                "--fixed-strings",
                "--invert-match",
                "--word-regexp",
                "--line-regexp",
                "--files-with-matches",
                "--files-without-match",
                "--files",
                "--count",
                "--count-matches",
                "--line-number",
                "--no-line-number",
                "--with-filename",
                "--no-filename",
                "--only-matching",
                "--quiet",
                "--follow",
                "--text",
                "--multiline",
                "--pcre2",
                "--unrestricted",
                "--null",
                "--heading",
                "--no-heading",
                "--json",
                "--vimgrep",
                "--pretty",
                "--search-zip",
                "--no-messages",
            }
        ),
    ),
    _AG_PROGRAM: _OptionGrammar(
        frozenset("0HLQSUacfilnorstuvwz"),
        frozenset("ABCGWgmp"),
        frozenset(
            {
                "--hidden",
                "--ignore-case",
                "--smart-case",
                "--case-sensitive",
                "--literal",
                "--word-regexp",
                "--invert-match",
                "--count",
                "--files-with-matches",
                "--files-without-matches",
                "--unrestricted",
                "--all-types",
                "--all-text",
                "--follow",
                "--search-zip",
                "--skip-vcs-ignores",
                "--recurse",
                "--norecurse",
                "--group",
                "--nogroup",
                "--color",
                "--nocolor",
                "--null",
            }
        ),
    ),
    "ack": _OptionGrammar(
        frozenset("1HILQRScfhiklnorsvwx"),
        frozenset("ABCgm"),
        frozenset(
            {
                "--ignore-case",
                "--smart-case",
                "--no-smart-case",
                "--invert-match",
                "--word-regexp",
                "--literal",
                "--count",
                "--files-with-matches",
                "--files-without-matches",
                "--with-filename",
                "--no-filename",
                "--recurse",
                "--no-recurse",
                "--follow",
                "--nofollow",
                "--color",
                "--nocolor",
                "--heading",
                "--noheading",
                "--group",
                "--nogroup",
                "--column",
                "--nocolumn",
                "--sort-files",
                "--print0",
                "--passthru",
            }
        ),
    ),
    "diff": _OptionGrammar(
        frozenset("BEHNPTZabcdefhilnpqrstuvwy"),
        frozenset("CDFILSUWXx"),
        frozenset(
            {
                "--recursive",
                "--brief",
                "--new-file",
                "--unidirectional-new-file",
                "--text",
                "--ignore-case",
                "--no-ignore-case",
                "--ignore-all-space",
                "--ignore-space-change",
                "--ignore-blank-lines",
                "--ignore-tab-expansion",
                "--ignore-trailing-space",
                "--ignore-file-name-case",
                "--no-ignore-file-name-case",
                "--side-by-side",
                "--normal",
                "--report-identical-files",
                "--expand-tabs",
                "--initial-tab",
                "--minimal",
                "--speed-large-files",
                "--strip-trailing-cr",
                "--suppress-common-lines",
                "--left-column",
                "--show-c-function",
                "--paginate",
                "--no-dereference",
                "--unified",
                "--context",
                "--color",
            }
        ),
    ),
    **dict.fromkeys(
        ("sed", "gsed"),
        _OptionGrammar(
            frozenset("Eanrsuz"),
            frozenset("efil"),
            frozenset(
                {
                    "--quiet",
                    "--silent",
                    "--regexp-extended",
                    "--separate",
                    "--unbuffered",
                    "--null-data",
                    "--posix",
                    "--debug",
                    "--sandbox",
                    "--follow-symlinks",
                    "--in-place",
                }
            ),
        ),
    ),
    _TREE_PROGRAM: _OptionGrammar(
        frozenset("ACDFJNQRSUXacdfghilnpqrstuvx"),
        frozenset("HILPTo"),
        frozenset(
            {
                "--noreport",
                "--dirsfirst",
                "--filesfirst",
                "--prune",
                "--matchdirs",
                "--ignore-case",
                "--inodes",
                "--device",
                "--du",
                "--si",
                "--fflinks",
                "--nolinks",
                "--gitignore",
            }
        ),
    ),
}


class _FindWordKind(str, Enum):
    """What a word of a find expression is, as one letter, so the shapes of an expression that leave a pattern out read
    as patterns over those letters."""

    PATTERN_TEST = "P"
    NEGATION = "N"
    AND = "A"
    OR = "O"
    LIST = ","
    GROUP_OPEN = "("
    GROUP_CLOSE = ")"
    PRUNE = "R"
    RUN = "X"
    OTHER = "T"
    UNKNOWN = "U"


_FIND_LIST_WORD = ","
_FIND_AND_WORDS = frozenset({"-a", "-and"})
_FIND_VALUE_WORDS = frozenset(
    {
        "-type",
        "-xtype",
        "-user",
        "-group",
        "-uid",
        "-gid",
        "-size",
        "-perm",
        "-mtime",
        "-atime",
        "-ctime",
        "-mmin",
        "-amin",
        "-cmin",
        "-newer",
        "-anewer",
        "-cnewer",
        "-samefile",
        "-inum",
        "-links",
        "-maxdepth",
        "-mindepth",
        "-fstype",
        "-fprint",
        "-fprint0",
        "-fls",
        "-printf",
        "-lname",
        "-ilname",
        "-regextype",
    }
)
_FIND_WORD_KINDS = {
    **dict.fromkeys(_FIND_BARE_WORDS, _FindWordKind.OTHER),
    **dict.fromkeys(FIND_NEGATIONS, _FindWordKind.NEGATION),
    **dict.fromkeys(_FIND_AND_WORDS, _FindWordKind.AND),
    **dict.fromkeys(_FIND_OR_WORDS, _FindWordKind.OR),
    _FIND_PRUNE: _FindWordKind.PRUNE,
    FIND_GROUP_OPEN: _FindWordKind.GROUP_OPEN,
    _FIND_GROUP_CLOSE: _FindWordKind.GROUP_CLOSE,
    _FIND_LIST_WORD: _FindWordKind.LIST,
}
_FIND_PRUNE_SHAPE = re.compile(r"(?:P|\(P(?:OP)*\))RO|\(PR\)O")
_FIND_UNSURE_KINDS = frozenset("O,()U")
_PATHSPEC_SHORT_MAGIC_PATTERN = re.compile(r":[/!^]*[!^]")
_PATHSPEC_LONG_MAGIC_PATTERN = re.compile(r":\(([^)]*)\)")
_PATHSPEC_MAGIC_SEPARATOR = ","
_PATHSPEC_EXCLUDE = "exclude"
_LITERAL_PATHSPECS_OPTION = "--literal-pathspecs"
_LITERAL_PATHSPECS_VARIABLE = "GIT_LITERAL_PATHSPECS"
_OBJECT_PATH_SEPARATOR = ":"
_FILE_URL_PREFIX = "file://"
_WILDCARD_MATCH_LIMIT = 256
_SECRET_NAME_SAMPLES = (
    ".env",
    ".env.local",
    ".env.production",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "credentials",
    ".credentials.json",
    "auth.json",
    "hosts.yml",
    "device.token",
    "server.key",
)
_CONSUMING_LONG_OPTIONS = frozenset(
    {
        "--env-file",
        "--netrc-file",
        "--config",
        "--secret",
        "--password-file",
        "--key",
        "--cert",
        "--identity-file",
        "--credentials",
        "--kubeconfig",
        "--token-file",
    }
)
_CONSUMING_SHORT_OPTIONS = {"curl": frozenset({"-K", "-E"})}
_PRINTING_REASON = "`{command}` prints stored credentials"


class _ProgramUse(str, Enum):
    """What a program does with the files a call names, which decides whether their content reaches its output."""

    SHOWS = "shows"
    LISTS = "lists names"
    CONSUMES = "consumes"
    MOVES = "moves"
    EDITS = "edits in place"


def list_known_values() -> frozenset[str]:
    """The secret values this computer holds where a tool may show them without a field name: the session's variables
    with secret names, which Orca and other apps fill, and the secret fields of the listed stores. They stay in the
    hook's memory and are never written anywhere. Their names already mark them as secrets, so any value long enough
    to tell apart from ordinary text counts, short passwords and plain words included (review of the code,
    2026-12-01)."""
    variables = [value for name, value in os.environ.items() if is_secret_variable_name(name)]
    stored = [value for path in _list_store_files() for value in _read_store_values(path)]

    return frozenset(value for value in [*variables, *stored] if _is_known_value(value))


def _list_store_files() -> list[str]:
    """The listed stores that are single small files on this computer; folders and patterns are left to the shape
    rules, and a private key is masked by its shape."""
    paths = [
        os.path.expanduser(store)
        for store in list_credential_stores()
        if not any(mark in store for mark in _WILDCARD_MARKS)
    ]

    return [path for path in paths if os.path.isfile(path) and os.path.getsize(path) <= _STORE_READ_LIMIT]


def _read_store_values(path: str) -> list[str]:
    """The secret values a store holds; a store this process cannot read adds none, since the shape rules still apply
    and a failure here must not hide every result."""
    try:
        with open(path, encoding=_TEXT_ENCODING, errors=_DECODE_ERRORS) as handle:
            text = handle.read(_STORE_READ_LIMIT)
    except OSError:
        text = ""
    json_values = [value for _path, value in list_json_secrets(text)]
    field_values = [text[span.start : span.end] for span in list_field_spans(text, True)]

    return [*json_values, *field_values]


def _is_known_value(value: str) -> bool:
    return len(value) >= _KNOWN_VALUE_MIN_LENGTH and not is_placeholder(value) and not is_path_value(value)


def uses_secret(call: CommandCall) -> bool:
    """Whether a call prints stored credentials, names a variable that holds one, or names a secret file, possible
    ones included; the masked reader's files count as names only, since it prints none of their values."""
    named = [] if _sees_names_only(call) or _is_masked_read_call(call) else _list_named_files(_list_read_words(call))
    texts = [*call.argv, *call.write_targets, *call.stdin_texts]

    return (
        _prints_secrets(call)
        or any(map(names_secret_variable, texts))
        or any(is_secret_file(path, call.cwd, not is_remote(call)) for path in [*named, *call.list_written_files()])
    )


def list_secret_reads(calls: Sequence[CommandCall]) -> list[str]:
    """Each place where a command would show a secret: a command that prints stored credentials, a secret file it
    hands to a program that shows it, and one fed to a program's input with `<`. A program that only sees names, uses
    a file without printing it, moves it, or edits it in place passes, and so does the masked reader; a listing of the
    environment passes too, and the masking after the call hides its values (plan v2). A loop's list counts only when
    a program of the line shows a word known only at run time, such as the loop's variable, since a loop that moves
    or deletes the files it lists shows none of them (seven days of replayed calls, 2026-12-01), and never when every
    call of the line keeps names only, as a size count over each match of `.gemini/*` does (2026-12-17). A call that
    reads every file under a folder shows the secret files it would reach there (`_list_walked_reads`), walked afresh
    for each judgment."""
    clear_walks()
    shows_unknown = not all(map(_keeps_names_only, calls)) and any(map(_shows_unknown_word, calls))
    printed = [_describe_printing(call) for call in calls if _prints_stored_secrets(call)]
    shown = [
        finding.describe()
        for call in calls
        if shows_unknown or read_program(call) not in LOOP_KEYWORDS
        for finding in _list_shown_secrets(call)
    ]
    fed = [finding.describe() for call in calls for finding in _list_fed_secrets(call)]
    walked = [line for call in calls for line in _list_walked_reads(call)]

    return [*printed, *shown, *fed, *walked]


def list_certain_secrets(paths: Sequence[str], cwd: str | None, is_local: bool) -> list[SecretFinding]:
    """The paths that are secret files for certain, each judged once; a possible secret on another machine is left
    out, since a guard that refuses could not tell it from a plain file."""
    findings = [find_secret_file(path, cwd, is_local) for path in dict.fromkeys(paths)]

    return [finding for finding in findings if finding is not None and finding.is_certain()]


def _read_object_path(text: str) -> str:
    """The path after the last ":" of a word that is no web address, as Git's `HEAD:.env` and scp's `host:.env`
    name a file."""
    return "" if URL_SCHEME_PATTERN.match(text) else text.rpartition(_OBJECT_PATH_SEPARATOR)[2]


def read_file_url_path(text: str) -> str:
    """The local path a `file://` address names, or "" for any other text."""
    return unquote(urlparse(text).path) if text.startswith(_FILE_URL_PREFIX) else ""


def _is_masked_read_call(call: CommandCall) -> bool:
    """A call that runs the installed masked reader, which prints no value it cannot show safely; on another machine
    the script is known by its place in the configuration folder."""
    index = find_script_index(call.argv, _MASKED_READ_SCRIPT)
    script = call.argv[index] if index >= 0 else ""

    if not script:
        return False
    elif is_remote(call):
        return Path(script).parts[-len(_INSTALLED_SCRIPT_PARTS) :] == _INSTALLED_SCRIPT_PARTS
    else:
        return resolve_path(join_cwd(call, script)) == resolve_path(
            str(get_config_directory() / _SCRIPTS_FOLDER / _MASKED_READ_SCRIPT)
        )


def _sees_names_only(call: CommandCall) -> bool:
    git_command = parse_git_command(call.argv, call.cwd)

    return (
        (read_program(call) in _CONTENT_FREE_PROGRAMS and not _reads_name_list(call))
        or (git_command is not None and git_command.subcommand in _NAME_ONLY_GIT_ACTIONS)
        or _finds_names_only(call)
        or _lists_tree_names(call)
    )


def _lists_tree_names(call: CommandCall) -> bool:
    """tree prints the names in the folders it gets, so `-I .env` and `-P .env` name no file it shows (2026-12-17);
    it shows a file's content when it reads a listing from one (`--fromfile`, `--fromtabfile`), copies one into its
    HTML (`--hintro`, `--houtro`), or prints comments from one (`--infofile`, `--info`, `--gitfile`), each also
    when shortened (tree(1); review of plan v1, 2026-12-17). After `--` every word is a folder, as `-- --info` is
    (review of the code, 2026-12-17)."""
    words = call.argv[1:]
    end = next(
        (
            index
            for index, word in enumerate(words)
            if word == OPTION_END and not _takes_word_before(_TREE_PROGRAM, words, index)
        ),
        len(words),
    )

    return read_program(call) == _TREE_PROGRAM and not any(
        _starts_long_option(word, _TREE_CONTENT_OPTIONS) for word in words[:end]
    )


def _reads_name_list(call: CommandCall) -> bool:
    """Whether a program that otherwise shows only names reads a file of names or rules, whose lines its messages
    print, as `du --files0-from=.env` and `file -f .env` do with each line they cannot open (review of the code,
    2026-12-17); a long option also counts when shortened, as getopt takes it."""
    program = read_program(call)
    options = _NAME_LIST_LONG_OPTIONS.get(program, ())
    letters = _NAME_LIST_LETTERS.get(program, frozenset())

    return any(
        _starts_long_option(word, options) or (is_short_option(word) and not letters.isdisjoint(word[1:]))
        for word in call.argv[1:]
    )


def _starts_long_option(word: str, options: Sequence[str]) -> bool:
    """Whether a word is one of the long options or a start of one, with or without its value; a start several options
    share counts too, as the program may take it for any of them."""
    name = word.partition(VALUE_SEPARATOR)[0]

    return (
        len(name) > len(LONG_OPTION_PREFIX)
        and name.startswith(LONG_OPTION_PREFIX)
        and any(option.startswith(name) for option in options)
    )


def _finds_names_only(call: CommandCall) -> bool:
    """find prints the names it finds and shows content only through a program it runs on them (`-exec` and its kin),
    so its tests name no file it shows; an ssh search's `-not -path '*/node_modules/*'` was refused as the secret
    names that pattern could match (2026-12-01). GNU find's `-files0-from` reads its folders from a file, whose lines
    its messages print (review of the code, 2026-12-17)."""
    arguments = call.argv[1:]

    return (
        read_program(call) == FIND_PROGRAM
        and FIND_EXEC_ACTIONS.isdisjoint(arguments)
        and _FIND_NAME_LIST_OPTION not in arguments
    )


def _list_read_words(call: CommandCall) -> list[str]:
    """The words after the program, without the key file ssh and its kin sign in with, which they read themselves
    like a program reading its own settings, and without the names the call leaves out."""
    arguments = call.argv[1:]
    key_files = (
        {index + 1 for index, argument in enumerate(arguments) if argument == _SSH_KEY_OPTION}
        if read_program(call) in SSH_FAMILY
        else set()
    )

    return _drop_exclusions(call, [argument for index, argument in enumerate(arguments) if index not in key_files])


def _list_named_files(words: Sequence[str]) -> list[str]:
    """The files the words may name: each word, the value after "=", the file after "@" that curl and its kin read,
    the path after a Git revision's or a remote copy's ":", as in `HEAD:.env`, and the path a `file://` address
    names."""
    names = [
        name
        for word in words
        for value in [word.split(VALUE_SEPARATOR, 1)[-1]]
        for name in (
            word,
            value,
            value.rsplit(_FILE_VALUE_PREFIX, 1)[-1],
            _read_object_path(value),
            read_file_url_path(value),
        )
    ]

    return [
        name for name in dict.fromkeys(names) if name and not name.startswith(OPTION_PREFIX) and not is_hidden(name)
    ]


def is_secret_file(path: str, cwd: str | None, is_local: bool) -> bool:
    return find_secret_file(path, cwd, is_local) is not None


def find_secret_file(path: str, cwd: str | None, is_local: bool) -> SecretFinding | None:
    """Judge both the requested path and the one its links lead to, since a link must not lose the protection of the
    name it was asked by; a device such as /dev/stdout, which may lead to the hook's own output, holds no file to
    judge. A file on another machine or in a folder only the run decides is judged by its name and the
    end of a store's path, where a name whose files hold credentials only sometimes is a possible secret. A file that
    cannot be read raises, so a guard refuses or asks instead of reading it as clean (plan v2; the stores and the
    unknown folders by review of the code, 2026-11-30)."""
    full_path = join_folder(cwd, path)

    if URL_SCHEME_PATTERN.match(path) or os.path.abspath(full_path).startswith(_DEVICE_FOLDER):
        return None
    elif is_local and not is_unplaced_path(full_path):
        candidates = dict.fromkeys([os.path.abspath(full_path), os.path.realpath(full_path)])
        findings = [finding for finding in map(_judge_local_file, candidates) if finding is not None]

        return findings[0] if findings else None
    else:
        finding = _judge_unread_file(full_path)

        return replace(finding, path=path) if finding is not None else None


def _judge_local_file(path: str) -> SecretFinding | None:
    """A file is judged as the shell parser judges one it would follow; a folder counts only inside a store folder or
    above what this computer's own rules refuse, and a device or pipe holds nothing to hide."""
    if _is_judged_as_file(path):
        return find_file_secret(path, functools.cache(functools.partial(read_file_bytes, path)))
    elif os.path.isdir(path):
        return SecretFinding(path, SecretKind.STORE, _STORE_FOLDER_DETAIL) if is_in_store_folder(path) else None
    else:
        return None


def _is_judged_as_file(path: str) -> bool:
    """A path this computer's rules refuse and a public key are judged before what lies there, as a file is, and so is
    a path where nothing lies yet."""
    return (
        is_denied_here(path)
        or path.lower().endswith(PUBLIC_KEY_SUFFIX)
        or os.path.isfile(path)
        or not os.path.exists(path)
    )


def _judge_unread_file(path: str) -> SecretFinding | None:
    """A path in another machine's home folder, such as /home/alice/.npmrc, is matched to the store list as a path in
    this one's (review of the code, 2026-12-01)."""
    home_path = _read_home_path(path)
    is_store = (
        _may_be_credential_store(path)
        if is_unplaced_path(path)
        else is_credential_store(path) or (bool(home_path) and is_credential_store(home_path))
    )

    if is_denied_here(path) and not is_unplaced_path(path):
        return SecretFinding(path, SecretKind.STORE, DENIED_HERE_DETAIL)
    elif path.lower().endswith(PUBLIC_KEY_SUFFIX):
        return None
    elif is_store:
        return SecretFinding(path, SecretKind.STORE, "")
    else:
        return _judge_unread_name(path)


def _judge_unread_name(path: str) -> SecretFinding | None:
    """The name rules alone, where a name the commit check would decide by its content is a possible secret."""
    content_reads: list[str] = []
    named = judge_file_name(path, functools.partial(_note_content_read, content_reads, path))

    if named is None and content_reads:
        return SecretFinding(path, SecretKind.POSSIBLE, "")
    else:
        return named


def _read_home_path(path: str) -> str:
    found = _HOME_PATH_PATTERN.fullmatch(path)

    return f"{_HOME_PREFIX}{found.group('rest') or found.group('root_rest')}" if found is not None else ""


def _may_be_credential_store(path: str) -> bool:
    """Whether what can be read of a path in an unknown folder matches an end of a store's path that tells it apart,
    from a part that holds a name rather than only a wildcard."""
    end = path.removeprefix(RUN_TIME_PREFIX).casefold()
    resolved = list_resolved_stores()
    folders = [f"{store}{WHOLE_FOLDER_SUFFIX}" for store in resolved if _is_store_folder(store)]
    whole = [store.removesuffix(WHOLE_FOLDER_SUFFIX) for store in resolved if store.endswith(WHOLE_FOLDER_SUFFIX)]

    return _compile_store_ends((*resolved, *folders, *whole)).match(end) is not None


def _is_store_folder(store: str) -> bool:
    """A store written as a folder without `/**`, whose files Claude Code refuses too (plan v2's condition,
    2026-12-17)."""
    return not any(mark in store for mark in _WILDCARD_MARKS) and os.path.isdir(store)


@functools.cache
def _compile_store_ends(stores: tuple[str, ...]) -> re.Pattern[str]:
    """One pattern for every distinctive end of the stores' paths, since matching each end alone compiled it again for
    every path once there were more ends than fnmatch keeps compiled (273 against 256, which made uv's installer take
    35 seconds to judge, 2026-12-17)."""
    parts_list = [Path(store).parts for store in stores]
    tails = dict.fromkeys(
        os.path.join(*parts[index:])
        for parts in parts_list
        for index in range(1, len(parts))
        if parts[index].strip(_WILDCARD_MARK) and is_distinctive_end(parts, index)
    )
    pattern = "|".join(f"(?:{fnmatch.translate(tail)})" for tail in tails)

    return re.compile(pattern or _NO_MATCH_PATTERN)


def _note_content_read(content_reads: list[str], path: str) -> None:
    content_reads.append(path)


def _prints_secrets(call: CommandCall) -> bool:
    """A command that prints stored credentials, or a listing of the environment, which holds the session's tokens."""
    return _prints_stored_secrets(call) or _lists_environment(call)


def _prints_stored_secrets(call: CommandCall) -> bool:
    """A command that prints stored credentials, or a keychain lookup that prints the password."""
    program = read_program(call)
    operands = list_operands(call)
    letters = {letter for argument in call.argv[1:] if is_short_option(argument) for letter in argument[1:]}

    if program == KEYCHAIN_PROGRAM:
        return operands[:1] == [_KEYCHAIN_DUMP] or (
            bool(operands) and operands[0] in _KEYCHAIN_LOOKUPS and bool(letters & _KEYCHAIN_PRINT_LETTERS)
        )
    else:
        return not is_gh_help_call(call) and (
            any(names_action(call, action) for action in _SECRET_PRINTING_ACTIONS) or prints_gh_credential(call)
        )


def _lists_environment(call: CommandCall) -> bool:
    """printenv, env, declare, and typeset given no name or a secret one, bare set, and export with nothing but -p
    print the variables that hold the session's tokens; declare and typeset only set what `n=255` names (Mac record
    of `typeset -i16 n=255`, 2026-12-06), while env given only values still prints every variable."""
    program = read_program(call)
    names = [operand for operand in list_operands(call) if VALUE_SEPARATOR not in operand]

    if program == _SET_PROGRAM:
        return len(call.argv) == 1
    elif program == _EXPORT_PROGRAM:
        return all(argument == _EXPORT_PRINT_OPTION for argument in call.argv[1:])
    elif program in _DECLARING_PROGRAMS:
        return _lists_declared_variables(call)
    elif program in _ENVIRONMENT_LISTERS:
        return not names or any(map(is_secret_variable_name, names))
    else:
        return False


def _lists_declared_variables(call: CommandCall) -> bool:
    """declare and typeset print the variables when given no name or a secret one. A name reference (`-n r=TOKEN`)
    makes `r` stand for the variable its value names, and an option known only when the line runs may be `-n` or
    `-p` (review of the code, 2026-12-06)."""
    options = [word for word in call.argv[1:] if word.startswith(OPTION_PREFIX)]
    declared = [
        operand.split(VALUE_SEPARATOR, 1)[0]
        for operand in list_operands(call)
        if not operand.startswith(_ATTRIBUTE_OFF_PREFIX)
    ]
    makes_reference = any(_NAME_REFERENCE_LETTER in option[1:] for option in options)

    return (
        call.hides_words
        or call.unknown_arguments
        or makes_reference
        or not declared
        or any(map(is_secret_variable_name, declared))
    )


def _describe_printing(call: CommandCall) -> str:
    command = " ".join([read_program(call), *list_operands(call)[:2]])

    return _PRINTING_REASON.format(command=command)


def _list_shown_secrets(call: CommandCall) -> list[SecretFinding]:
    """A program that uses, moves, or edits a file still shows it when the call sends it to the terminal, as `scp
    host:.env /dev/stdout` does."""
    use = _read_program_use(call)
    is_shown = use == _ProgramUse.SHOWS or (use != _ProgramUse.LISTS and _names_output_device(call))
    is_local = not is_remote(call)

    if is_shown:
        return [*list_certain_secrets(_list_shown_paths(call), call.cwd, is_local), *_list_code_secrets(call, is_local)]
    else:
        return []


def _list_code_secrets(call: CommandCall, is_local: bool) -> list[SecretFinding]:
    """The secret files the strings in an interpreter's inline code may name. A string naming a folder that only holds
    a folder this computer's rules refuse deeper down, as `'~'` and `'/'` do where code builds a path or splits
    text, counts no more (user decision 2026-12-20, "2. 추천대로 해줘": 좁혀서 빼기, after three such commands were
    refused on 2026-12-17); one naming that folder or a path in it, also by the folder's last name alone, still does,
    so `os.path.join(home, ".config", "ttogallae-server", "x")` is refused (review of plan v2, 2026-12-17), and so does
    one that ends as a store's path does, its leading `/` left out, as `'/.config/gh/hosts.yml'` added to the home
    folder does (plan v2's condition, missed in the code until its review, 2026-12-21)."""
    strings = [text for text in list_code_strings(call) if _may_be_path(call, text)]
    paths = [expanded for text in strings for expanded in _expand_wildcards(call, text)]
    findings = [finding for finding in list_certain_secrets(paths, call.cwd, is_local) if not _only_holds_rule(finding)]
    named = [SecretFinding(text, SecretKind.STORE, DENIED_HERE_DETAIL) for text in strings if names_denied_folder(text)]
    ends = [SecretFinding(text, SecretKind.STORE, "") for text in strings if _ends_as_code_store(text)]

    return [*findings, *named, *ends]


def _list_walked_reads(call: CommandCall) -> list[str]:
    """The secret files under the folders a call reads whole, as `grep -r`, ripgrep, and a find that runs a program
    on what it finds do; the files it names are judged apart (`_list_shown_secrets`). A folder on another machine or
    in one only the run decides is not walked, and a wildcard stands for the folders it matches."""
    read = None if is_remote(call) else _read_folder_read(call)
    folders = _list_local_folders(call, read.folders) if read is not None else ()

    if read is not None and folders:
        return list_walked_secrets(replace(read, folders=folders), call.cwd)
    else:
        return []


def _list_local_folders(call: CommandCall, written: tuple[str, ...]) -> tuple[str, ...]:
    """The folders the written ones stand for on this computer, a wildcard for each folder it matches."""
    return tuple(
        folder for word in written for folder in _expand_wildcards(call, word) if _is_local_folder(call, folder)
    )


def _is_local_folder(call: CommandCall, folder: str) -> bool:
    full_folder = os.path.expanduser(join_cwd(call, folder))

    return not is_unplaced_path(full_folder) and os.path.isdir(full_folder)


def _read_folder_read(call: CommandCall) -> FolderRead | None:
    """How a call reads every file under folders, or None for a call that reads none or shows only names."""
    program = read_program(call)
    words = call.argv[1:]

    if program in FIND_PROGRAMS:
        return _read_find_folder_read(call, words)
    elif _shows_walked_files(program, words) and program in _GLOB_FILTER_PROGRAMS:
        return _read_globbed_folder_read(call, program, words)
    elif _shows_walked_files(program, words):
        return _read_named_folder_read(call, program, words)
    else:
        return None


def _shows_walked_files(program: str, words: list[str]) -> bool:
    return _walks_folders(program, words) and not _lists_names_only(program, words)


def _walks_folders(program: str, words: list[str]) -> bool:
    """ripgrep, ag, ack, and rgrep search folders unless told not to; grep, ugrep, and diff only with their recursive
    options, grep and ugrep also with `-d recurse` (their manuals)."""
    options = _list_option_words(program, words)

    if program in _ALWAYS_WALKING_PROGRAMS:
        return True
    elif program in _RECURSIVE_LETTERS:
        return (
            _has_letter(program, options, _RECURSIVE_LETTERS[program])
            or any(_starts_long_option(word, _RECURSIVE_OPTIONS) for word in options)
            or _RECURSE_ACTION in _list_option_values(program, words, _DIRECTORIES_OPTIONS.get(program, frozenset()))
            or any(_gives_recurse(word) for word in options)
        )
    else:
        return False


def _gives_recurse(word: str) -> bool:
    """A shortened `--directories=recurse`, as `--dir=recurse`, which getopt takes for the whole option."""
    name, separator, value = word.partition(VALUE_SEPARATOR)

    return bool(separator) and value == _RECURSE_ACTION and _starts_long_option(name, (_DIRECTORIES_LONG_OPTION,))


def _lists_names_only(program: str, words: list[str]) -> bool:
    """Whether a searching program prints only the names of the files it reads or their counts, as `grep -rl` does;
    only whole long options count, since a shortened one may be another option."""
    options = _list_option_words(program, words)
    long_options = _NAMES_ONLY_OPTIONS.get(program, frozenset())

    return _has_letter(program, options, _NAMES_ONLY_LETTERS.get(program, frozenset())) or any(
        word.partition(VALUE_SEPARATOR)[0] in long_options for word in options
    )


def _read_globbed_folder_read(call: CommandCall, program: str, words: list[str]) -> FolderRead:
    """ripgrep skips hidden files and what Git's ignore rules list unless told not to; `-u` once reads ignored
    files, twice hidden ones too, a settings file `RIPGREP_CONFIG_PATH` names may say either, and a glob that keeps
    a path overrides both for it (ripgrep's guide, "Automatic filtering" and "Manual filtering: globs"). ugrep
    reads hidden files and no ignore file unless told (ugrep's manual)."""
    options = _list_option_words(program, words)
    loosened = sum(
        _read_option_letters(program, word).count(_UNRESTRICTED_LETTER) for word in options if is_short_option(word)
    )
    loosened_long = sum(_starts_long_option(word, (_UNRESTRICTED_OPTION,)) for word in options)
    globs = _list_globs(program, words)
    is_ripgrep = program == _RIPGREP_PROGRAM
    reads_settings = is_ripgrep and _reads_ripgrep_settings(call, options)
    unrestricted = loosened + loosened_long
    no_ignore = unrestricted > 0 or reads_settings or any(_is_no_ignore_option(word) for word in options)
    hidden = (
        unrestricted >= _HIDDEN_UNRESTRICTED_COUNT
        or reads_settings
        or _has_letter(program, options, _RIPGREP_HIDDEN_LETTERS)
        or any(_starts_long_option(word, (_HIDDEN_OPTION,)) for word in options)
    )
    glob_filter = GlobFilter(tuple(globs))

    return FolderRead(
        folders=_list_searched_folders(call, program, words),
        reads_hidden=not is_ripgrep or hidden,
        follows_ignore_files=is_ripgrep and not no_ignore,
        follows_links=_follows_links(program, options),
        max_depth=_read_max_depth(program, words),
        path_filter=glob_filter if is_ripgrep else BothFilters(glob_filter, _read_name_filter(program, words)),
    )


def _reads_ripgrep_settings(call: CommandCall, options: list[str]) -> bool:
    """Whether ripgrep reads a settings file, which may add options the line does not show."""
    variables = {*(name for name, _ in call.assignments), *call.line_variables}
    is_set = _RIPGREP_SETTINGS_VARIABLE in variables or bool(os.environ.get(_RIPGREP_SETTINGS_VARIABLE))

    return is_set and not any(_starts_long_option(word, (_NO_SETTINGS_OPTION,)) for word in options)


def _is_no_ignore_option(word: str) -> bool:
    """`--no-ignore` and each of its kinds, as `--no-ignore-vcs` and `--no-ignore-parent`, or a start of one."""
    name = word.partition(VALUE_SEPARATOR)[0]

    return name.startswith(_NO_IGNORE_OPTION) or _starts_long_option(name, (_NO_IGNORE_OPTION,))


def _read_named_folder_read(call: CommandCall, program: str, words: list[str]) -> FolderRead:
    """grep and diff read hidden files and no ignore file; ag skips both as ripgrep does unless `-u` or its own
    options say otherwise (ag(1)); ack reads hidden files and no ignore file, and `-n` keeps it in the folder
    given (ack(1))."""
    options = _list_option_words(program, words)
    is_ag = program == _AG_PROGRAM
    unrestricted = is_ag and (
        _has_letter(program, options, _AG_UNRESTRICTED_LETTERS)
        or any(_starts_long_option(word, (_UNRESTRICTED_OPTION,)) for word in options)
    )
    no_ignore = (
        unrestricted
        or _has_letter(program, options, _AG_NO_IGNORE_LETTERS)
        or any(_starts_long_option(word, (_AG_NO_IGNORE_OPTION,)) for word in options)
    )
    hidden = unrestricted or any(_starts_long_option(word, (_HIDDEN_OPTION,)) for word in options)
    stays = program == _ACK_PROGRAM and (
        _has_letter(program, options, _ACK_NO_RECURSE_LETTERS)
        or any(_starts_long_option(word, _ACK_NO_RECURSE_OPTIONS) for word in options)
    )

    return FolderRead(
        folders=_list_searched_folders(call, program, words),
        reads_hidden=not is_ag or hidden,
        follows_ignore_files=is_ag and not no_ignore,
        follows_links=_follows_links(program, options),
        max_depth=_ACK_NO_RECURSE_DEPTH if stays else _read_max_depth(program, words),
        path_filter=_read_name_filter(program, words),
    )


def _read_name_filter(program: str, words: list[str]) -> NameFilter:
    """The last names a program's include and exclude options keep or skip, in the order given. A pattern holding a
    "/", which this reading cannot match as the program does, skips nothing here and keeps every file, so a doubt
    reads more (review of the code, 2026-12-29); ack's other filters skip nothing here."""
    file_options = _INCLUDE_OPTIONS.get(program, frozenset()) | _SKIPPED_FILE_OPTIONS.get(program, frozenset())
    given = _list_ordered_option_values(program, words, file_options)
    patterns = [
        (_read_ack_name(value) if program == _ACK_PROGRAM else value, option in _INCLUDE_OPTIONS.get(program, ()))
        for option, value in given
    ]
    folders = _list_option_values(program, words, _SKIPPED_FOLDER_OPTIONS.get(program, frozenset()))
    file_patterns = tuple(
        (_ANY_NAME if _PATH_SEPARATOR in pattern else pattern, is_kept)
        for pattern, is_kept in patterns
        if pattern and (is_kept or _PATH_SEPARATOR not in pattern)
    )

    return NameFilter(file_patterns, tuple(pattern for pattern in folders if _PATH_SEPARATOR not in pattern))


def _read_ack_name(value: str) -> str:
    return value.removeprefix(_ACK_NAME_FILTER) if value.startswith(_ACK_NAME_FILTER) else ""


def _list_searched_folders(call: CommandCall, program: str, words: list[str]) -> tuple[str, ...]:
    """The operands a searching program reads, without the pattern it takes first, or the folder it runs in when it
    gets none; ripgrep, ag, and ack given none read their input instead when the line feeds it (their manuals)."""
    operands = _list_operand_words(program, words)
    gives_pattern = any(map(_may_give_pattern, words)) or program not in _SEARCH_PATTERN_FIRST_PROGRAMS
    folders = tuple(operands if gives_pattern else operands[1:])
    reads_input = program in _INPUT_READING_SEARCHES and bool(call.stdin_texts or call.input_files)

    if folders:
        return folders
    elif reads_input:
        return ()
    else:
        return (_CURRENT_FOLDER,)


def _list_operand_words(program: str, words: list[str]) -> list[str]:
    """The words that are neither options nor their values, read as the program's grammar reads them; an option it
    does not know may take the next word and drop a folder, and a searching program left with none reads its own
    folder, which holds the one dropped."""
    operands: list[str] = []
    takes_value = False
    is_operand = False

    for word in words:
        if takes_value:
            takes_value = False
        elif is_operand or word == OPTION_PREFIX or not word.startswith(OPTION_PREFIX):
            operands.append(word)
        elif word == OPTION_END:
            is_operand = True
        else:
            takes_value = _may_take_value(program, word)
    return operands


def _list_option_words(program: str, words: list[str]) -> list[str]:
    """The options before "--", without the words they take as values."""
    end = _find_option_end(words)

    return [
        word
        for index, word in enumerate(words[:end])
        if word.startswith(OPTION_PREFIX) and word != OPTION_PREFIX and not _takes_word_before(program, words, index)
    ]


def _has_letter(program: str, options: list[str], letters: frozenset[str]) -> bool:
    """Whether a group of short options gives one of the letters, up to the first letter that takes a value."""
    return any(not letters.isdisjoint(_read_option_letters(program, word)) for word in options if is_short_option(word))


def _read_option_letters(program: str, word: str) -> str:
    letters = word[1:]
    position = _find_value_letter(program, letters)

    return letters if position is None else letters[: position + 1]


def _list_option_values(program: str, words: list[str], options: frozenset[str]) -> list[str]:
    return [value for _, value in _list_ordered_option_values(program, words, options)]


def _list_ordered_option_values(program: str, words: list[str], options: frozenset[str]) -> list[tuple[str, str]]:
    """Each option given with its value, in order: the next word, the text after "=", or the text after the
    option's letter."""
    return [
        _read_option_value(program, words[index], words[index + 1 : index + 2], takes_next)
        for index, takes_next in _read_listed_option_places(program, words, options)
        if takes_next is not None
    ]


def _read_option_value(program: str, word: str, rest: list[str], takes_next: bool) -> tuple[str, str]:
    letters = word[1:] if is_short_option(word) else ""
    position = _find_value_letter(program, letters)
    name = word.partition(VALUE_SEPARATOR)[0]

    if word.startswith(LONG_OPTION_PREFIX) or position is None:
        return name, "".join(rest) if takes_next else word.partition(VALUE_SEPARATOR)[2]
    else:
        option = f"{OPTION_PREFIX}{letters[position]}"

        return option, "".join(rest) if takes_next else letters[position + 1 :]


def _list_globs(program: str, words: list[str]) -> list[tuple[str, bool]]:
    """Every glob the glob options give, in order, with whether it keeps files; `!`, or ugrep's `^`, before one
    skips them."""
    values = [
        _read_glob_value(words[index], words[index + 1 : index + 2], takes_next)
        for index, takes_next in _read_listed_option_places(program, words, _GLOB_OPTIONS)
        if takes_next is not None
    ]
    globs = [glob for value in values for glob in _split_glob_value(program, value)]
    negations = _GLOB_NEGATIONS[program]

    return [(glob[1:], False) if glob.startswith(negations) else (glob, True) for glob in globs if glob]


def _split_glob_value(program: str, value: str) -> list[str]:
    return value.split(_GLOB_LIST_SEPARATOR) if program in _GLOB_LIST_PROGRAMS else [value]


def _follows_links(program: str, options: list[str]) -> bool:
    """diff follows links unless told not to; the others only when told to."""
    links = _LINK_OPTIONS.get(program, ())

    if program == _DIFF_PROGRAM:
        return not any(_starts_long_option(word, (_NO_DEREFERENCE_OPTION,)) for word in options)
    else:
        return _has_letter(program, options, _LINK_LETTERS.get(program, frozenset())) or any(
            _starts_long_option(word, links) for word in options
        )


def _read_max_depth(program: str, words: list[str]) -> int | None:
    """The deepest a program goes, the largest of the limits given, or None for none or one it cannot read."""
    values = _list_option_values(program, words, _DEPTH_OPTIONS.get(program, frozenset()))
    depths = [int(value) + _DEPTH_OFFSETS.get(program, 0) for value in values if value.isdigit()]

    return max(depths) if depths and len(depths) == len(values) else None


def _read_find_folder_read(call: CommandCall, words: list[str]) -> FolderRead | None:
    """A find that runs a program showing what it gets on the files it finds reads every file its expression keeps
    under its starting folders; the program's own words are judged as its call (`found_under`)."""
    options_end = next((index for index, word in enumerate(words) if word not in FIND_LEADING_OPTIONS), len(words))
    expression_start = _find_expression_start(words)
    starts = tuple(words[options_end:expression_start]) or (_CURRENT_FOLDER,)
    expression = words[expression_start:]
    find_filter = _FindFilter.read(words)

    if any(_shows_found_files(call, program_words) for program_words in _list_find_programs(words)):
        return FolderRead(
            folders=starts,
            reads_hidden=True,
            follows_ignore_files=False,
            follows_links=_FIND_LINK_OPTION in words[:options_end] or _FIND_FOLLOW_WORD in expression,
            max_depth=_read_find_max_depth(expression),
            path_filter=find_filter,
            reads_linked_files=True,
        )
    else:
        return None


def _list_find_programs(words: list[str]) -> list[list[str]]:
    """The words of each program a find's `-exec` and its kin run, without the `;` or `+` that ends them."""
    return [
        words[index + 1 : index + _count_exec_words(words, index) - 1]
        for index, word in enumerate(words)
        if word in FIND_EXEC_ACTIONS
    ]


def _shows_found_files(call: CommandCall, program_words: list[str]) -> bool:
    """Whether a program find runs shows the files it gets, as `_list_shown_secrets` judges a call: by what it does
    with them, or by sending them to the terminal, as `cp {} /dev/stdout` does."""
    program_call = replace(call, argv=program_words)
    use = _read_program_use(program_call) if program_words else _ProgramUse.LISTS
    is_shown = use == _ProgramUse.SHOWS or (use != _ProgramUse.LISTS and _names_output_device(program_call))

    return is_shown and not _lists_names_only(read_program(program_call), program_words[1:])


def _read_find_max_depth(expression: list[str]) -> int | None:
    values = [expression[index + 1] for index, word in enumerate(expression[:-1]) if word == _FIND_MAX_DEPTH_WORD]
    depths = [int(value) for value in values if value.isdigit()]

    return max(depths) if depths and len(depths) == len(values) else None


@dataclass(frozen=True)
class _FindFilter:
    """The pattern tests of a find expression that decide which files reach the program it runs, by the place of each
    test's value: those `-prune -o` cuts off, which also stop the walk at a folder they match, those an odd number
    of negations turns around, and those every file must pass, in an expression joined only by "and"
    (`_list_find_exclusions`). A regular expression test keeps every file, since find's dialects differ from
    Python's."""

    words: tuple[str, ...]
    pruned: frozenset[int]
    negated: frozenset[int]
    required: frozenset[int]

    @classmethod
    def read(cls, words: list[str]) -> _FindFilter:
        pruned, negated, required = _read_find_filters(words)

        return cls(tuple(words), frozenset(pruned), frozenset(negated), frozenset(required))

    def keeps_file(self, folder: str, path: str) -> bool:
        skipped = any(self._matches(index, folder, path, False) for index in self.pruned | self.negated)

        return not skipped and all(self._matches(index, folder, path, True) for index in self.required)

    def keeps_folder(self, folder: str, path: str) -> bool:
        return not any(self._matches(index, folder, path, False) for index in self.pruned)

    def overrides(self, path: str, is_folder: bool) -> bool:
        return False

    def _matches(self, index: int, folder: str, path: str, is_kept: bool) -> bool:
        """Whether a test matches a path as find prints it, from the starting folder as written; a test this reading
        cannot follow matches when it keeps files and not when it skips them."""
        test = self.words[index - 1]
        pattern = self.words[index] if index < len(self.words) else ""
        folds_case = test in _FIND_CASE_FOLDING_TESTS
        target = (
            os.path.basename(path)
            if test in _FIND_NAME_TESTS
            else f"{folder.rstrip(_PATH_SEPARATOR)}{_PATH_SEPARATOR}{path}"
        )

        if test in _FIND_REGEX_TESTS:
            return is_kept
        else:
            return matches_name_glob(pattern, target, folds_case)


def _ends_as_code_store(text: str) -> bool:
    """Whether a code string ends as a store's path does, read as the system reads it, so `./` and `//` hide no end
    (second review of the code, 2026-12-22)."""
    end = os.path.normpath(text).lstrip(_PATH_SEPARATOR) if text else ""

    return bool(end) and not end.lower().endswith(PUBLIC_KEY_SUFFIX) and _may_be_credential_store(end)


def _only_holds_rule(finding: SecretFinding) -> bool:
    return finding.detail == DENIED_HERE_DETAIL and not is_within_denied_rule(finding.path)


def _list_fed_secrets(call: CommandCall) -> list[SecretFinding]:
    """The files a call's `<` feeds to the program, which reach its output unless the program only counts or names,
    as `wc -l < .env` does."""
    paths = [path for source in call.input_files for path in _expand_wildcards(call, source)]

    return (
        list_certain_secrets(paths, call.cwd, not is_remote(call))
        if _read_program_use(call) != _ProgramUse.LISTS
        else []
    )


def _shows_unknown_word(call: CommandCall) -> bool:
    """Whether a call shows a word known only when the line runs: one it is given, one its input feeds, or one code
    it cannot read picks, as `xargs cat` does with the names a loop prints (review of the code, 2026-12-17)."""
    return _read_program_use(call) == _ProgramUse.SHOWS and (
        bool(call.dynamic_words)
        or call.unknown_arguments
        or call.runs_unread_code
        or any(map(is_hidden, call.input_files))
    )


def _keeps_names_only(call: CommandCall) -> bool:
    """Whether a call shows no file whatever names reach it: a loop's own keyword, which only puts its list into its
    variable, a program that sees names only, or one that gets no word or input known only at run time and prints
    only text fed to it, as `cut` and `cd` do, or what a command on another machine prints (2026-12-17, after `du`
    over each match of `.gemini/*` was refused), or an assignment alone, whose value's own calls are judged apart
    (review of plan v1, 2026-12-17)."""
    program = read_program(call)
    is_fixed = (
        not call.dynamic_words and not call.unknown_arguments and not call.input_files and not call.runs_unread_code
    )
    is_assignment = not call.argv and not call.input_files and not call.runs_unread_code

    return (
        program in LOOP_KEYWORDS
        or is_assignment
        or _read_program_use(call) == _ProgramUse.LISTS
        or (is_fixed and (program in _INPUT_ONLY_PROGRAMS or _runs_remote_command(call)))
    )


def _runs_remote_command(call: CommandCall) -> bool:
    """ssh given a command shows only what that command prints, and the line reads that command as calls of its
    own; given none, it runs the text fed to it as code."""
    return read_program(call) == SSH_PROGRAM and bool(split_ssh_command(call.argv[1:]).command_words)


def _read_program_use(call: CommandCall) -> _ProgramUse:
    """Git shows content only through the actions that print files or changes; any other Git action moves files. A
    shell word that sets, tests, or leaves names, such as `export ENV_FILE=.env` or `case`, shows no file (2026-12-17);
    the bypass guard still counts the names they give, which set up a later use."""
    program = read_program(call)
    git_command = parse_git_command(call.argv, call.cwd)

    if _sees_names_only(call) or _is_masked_read_call(call) or program in _NON_SHOWING_SHELL_WORDS:
        return _ProgramUse.LISTS
    elif _prints_archive_members(call):
        return _ProgramUse.SHOWS
    elif program in _CONSUMING_PROGRAMS:
        return _ProgramUse.CONSUMES
    elif program in _MOVING_PROGRAMS or (
        git_command is not None and git_command.subcommand not in _SHOWING_GIT_ACTIONS
    ):
        return _ProgramUse.MOVES
    elif program in _IN_PLACE_EDITORS and _edits_in_place(call):
        return _ProgramUse.EDITS
    else:
        return _ProgramUse.SHOWS


def _prints_archive_members(call: CommandCall) -> bool:
    """unzip's `-p` and `-c` and tar's `-O` print the files they take out instead of writing them; tar also takes
    its letters without a dash as its first word."""
    program = read_program(call)
    arguments = call.argv[1:]
    letters = {letter for argument in arguments if is_short_option(argument) for letter in argument[1:]}
    bundled = set(arguments[0]) if arguments and not arguments[0].startswith(OPTION_PREFIX) else set()

    if program == _UNZIP_PROGRAM:
        return bool(letters & _UNZIP_PRINT_LETTERS)
    elif program in _TAR_PROGRAMS:
        return _TAR_PRINT_OPTION in arguments or _TAR_PRINT_LETTER in letters | bundled
    else:
        return False


def _edits_in_place(call: CommandCall) -> bool:
    """sed's `-i`, alone, with a backup suffix, or in a group of letters, and `--in-place`; perl's `-i` counts as
    showing, since its code can print each line it edits to the terminal, as `warn` does (review of the code,
    2026-12-01)."""
    return any(
        word.partition(VALUE_SEPARATOR)[0] == _IN_PLACE_OPTION or (is_short_option(word) and _IN_PLACE_LETTER in word)
        for word in call.argv[1:]
    )


def _names_output_device(call: CommandCall) -> bool:
    return any(device in word for word in call.argv[1:] for device in _OUTPUT_DEVICES)


def _list_shown_paths(call: CommandCall) -> list[str]:
    """The files a call may show: the words after its program without a search's pattern and a file an option hands
    to the program to use, read as the program reads its options, so in `rg --replace --config KEY .env` the word
    `--config` is the replacement text and `.env` the file searched (review of the code, 2026-12-17); the strings in
    the code an interpreter gets inline are judged apart (`_list_code_secrets`)."""
    program = read_program(call)
    consumed = _CONSUMING_LONG_OPTIONS | _CONSUMING_SHORT_OPTIONS.get(program, frozenset())
    words = _drop_listed_options(program, _drop_pattern(program, _list_read_words(call)), consumed)
    attached = _list_attached_values(program, words)
    paths = [path for path in _list_named_files([*words, *attached]) if _may_be_path(call, path)]

    return [expanded for path in paths for expanded in _expand_wildcards(call, path)]


def _drop_pattern(program: str, words: list[str]) -> list[str]:
    """grep, rg, jq, awk, sed, and perl take a pattern, filter, or script first unless an option gave it, and a
    pattern such as `.env` named no file in a week of replayed calls (plan v2); the text an option gives, as grep's
    `-e .env` or diff's `--label .env`, names none either (review of the code, 2026-12-01). A word that may give the
    pattern, as `-ve`, `-efoo`, and `--regex=foo` do, keeps the first operand, which after `--` may start with "-"
    (review of the code, 2026-12-17)."""
    gives_pattern = any(map(_may_give_pattern, words))
    kept = _drop_listed_options(program, words, _TEXT_VALUE_OPTIONS.get(program, frozenset()))
    first = _find_first_operand(kept)

    if program in _PATTERN_FIRST_PROGRAMS and not gives_pattern:
        return [word for index, word in enumerate(kept) if index != first]
    else:
        return kept


def _drop_exclusions(call: CommandCall, words: list[str]) -> list[str]:
    """The words without the names a call leaves out, which it neither shows nor uses: find's excluded tests, the
    values of options that skip files, as grep's `--exclude=.env` and diff's `-x .env`, the globs ripgrep and ugrep
    skip, as `-g '!.env'`, and Git's excluding pathspecs, as `':!.env'` (2026-12-17, after a search that left
    `.env` out was refused). A glob that keeps files stays as a `--glob=` word, so its name is judged and is not
    taken for the search's pattern."""
    program = read_program(call)
    excluded = _EXCLUDED_NAME_OPTIONS.get(program, frozenset())
    kept = _drop_listed_options(program, _drop_find_exclusions(program, words), excluded)

    if program in _GLOB_NEGATIONS:
        return _join_glob_values(program, kept)
    elif _reads_pathspec_magic(call):
        return [word for word in kept if not _is_excluding_pathspec(word)]
    else:
        return kept


def _join_glob_values(program: str, words: list[str]) -> list[str]:
    """The words with each glob option joined to its glob, a glob option in a group of short letters included, as
    `-ig GLOB`."""
    joined: list[str] = []

    for index, takes_next in _read_listed_option_places(program, words, _GLOB_OPTIONS):
        if takes_next is None:
            joined.append(words[index])
        else:
            value = _read_glob_value(words[index], words[index + 1 : index + 2], takes_next)

            joined.extend(_read_glob_words(program, value))
    return joined


def _read_glob_words(program: str, value: str) -> list[str]:
    """A `--glob=` word for each glob a glob option's value keeps files with; ugrep takes a comma-separated list in one
    value, and `!` or its `^` before a glob skips the files it matches."""
    globs = _split_glob_value(program, value)

    return [f"{_GLOB_OPTION}{VALUE_SEPARATOR}{glob}" for glob in globs if not glob.startswith(_GLOB_NEGATIONS[program])]


def _read_glob_value(word: str, rest: list[str], takes_next: bool) -> str:
    """The glob a glob option gives: the next word, the value after "=", or the text after its letter in a group of
    short letters, as `-gGLOB` and `-igGLOB` give it, without the "=" ripgrep's parser skips there, as in `-g=GLOB`."""
    name, separator, value = word.partition(VALUE_SEPARATOR)

    if takes_next:
        return "".join(rest)
    elif separator and name.startswith(LONG_OPTION_PREFIX):
        return value
    else:
        return word.partition(_GLOB_LETTER)[2].removeprefix(VALUE_SEPARATOR)


def _reads_pathspec_magic(call: CommandCall) -> bool:
    """Whether a Git call reads `:!`, `:^`, and `:(exclude)` as pathspec magic, which `--literal-pathspecs` and
    GIT_LITERAL_PATHSPECS on the call turn off."""
    is_literal = (
        _LITERAL_PATHSPECS_OPTION in call.argv
        or _LITERAL_PATHSPECS_VARIABLE in {*(name for name, _ in call.assignments), *call.line_variables}
        or _LITERAL_PATHSPECS_VARIABLE in os.environ
    )

    return parse_git_command(call.argv, call.cwd) is not None and not is_literal


def _is_excluding_pathspec(word: str) -> bool:
    long_magic = _PATHSPEC_LONG_MAGIC_PATTERN.match(word)

    if long_magic is not None:
        return _PATHSPEC_EXCLUDE in long_magic.group(1).split(_PATHSPEC_MAGIC_SEPARATOR)
    else:
        return _PATHSPEC_SHORT_MAGIC_PATTERN.match(word) is not None


def _drop_find_exclusions(program: str, words: list[str]) -> list[str]:
    """A find that runs a program on what it finds shows the files its tests keep, not those its expression leaves
    out for certain."""
    if program == FIND_PROGRAM:
        excluded = _list_find_exclusions(words)

        return [word for index, word in enumerate(words) if index not in excluded]
    else:
        return words


def _list_find_exclusions(words: list[str]) -> set[int]:
    """Where the patterns are that a find leaves out for certain, its expression read from the left as find reads it:
    the tests `-prune -o` cuts off at its start, alone or joined by `-o` in one group, and after them the tests an
    odd number of `!` or `-not` turns around, in an expression joined only by "and" and before any action that runs
    a program. Any other shape, or a word whose values the hook does not know, leaves out nothing, since
    `! ! -name X`, `! -name X -o -exec`, `( -name X -prune -o -true ) -exec`, and `-fprintf FILE ! -name X` each
    run their action on X, and so does GNU find's `,` list anywhere in it, which runs what follows it on every file
    (POSIX and GNU find; review of the code, 2026-12-17)."""
    pruned, negated, _ = _read_find_filters(words)

    return pruned | negated


def _read_find_filters(words: list[str]) -> tuple[set[int], set[int], set[int]]:
    """Where the patterns are that a find's expression prunes, turns around, and requires of every file that reaches
    the first program it runs, as `_list_find_exclusions` reads them; an expression of another shape requires none."""
    kinds = _read_find_kinds(words)
    shape = "".join(kind.value for kind, _ in kinds)
    prune = None if _FindWordKind.LIST.value in shape else _FIND_PRUNE_SHAPE.match(shape)
    prefix = prune.end() if prune else 0
    pruned = {value for kind, value in kinds[:prefix] if kind == _FindWordKind.PATTERN_TEST}

    if _FIND_UNSURE_KINDS.isdisjoint(shape[prefix:]):
        return pruned, _list_negated_patterns(kinds[prefix:]), _list_required_patterns(kinds[prefix:])
    else:
        return pruned, set(), set()


def _read_find_kinds(words: list[str]) -> list[tuple[_FindWordKind, int]]:
    """The kind of each word of a find expression with the place of the value after it, read from the first word
    after the starting points, and the options before them, that is an option, `!`, or `(`; a word of no known
    kind ends the reading."""
    index = _find_expression_start(words)
    kinds: list[tuple[_FindWordKind, int]] = []

    while index < len(words):
        kind, size = _read_find_word(words, index)

        kinds.append((kind, index + 1))
        index = len(words) if kind == _FindWordKind.UNKNOWN else index + size
    return kinds


def _find_expression_start(words: list[str]) -> int:
    options_end = next((index for index, word in enumerate(words) if word not in FIND_LEADING_OPTIONS), len(words))

    return next(
        (index for index in range(options_end, len(words)) if starts_find_expression(words[index])),
        len(words),
    )


def _read_find_word(words: list[str], index: int) -> tuple[_FindWordKind, int]:
    """A find word's kind and how many words it spans with its values: an action that runs a program runs up to its
    `;` or `+`, where the hook's reading of the program it runs ends too."""
    word = words[index]

    if word in FIND_EXEC_ACTIONS:
        return _FindWordKind.RUN, _count_exec_words(words, index)
    elif word in _FIND_PATTERN_TESTS:
        return _FindWordKind.PATTERN_TEST, 2
    elif word in _FIND_VALUE_WORDS:
        return _FindWordKind.OTHER, 2
    else:
        return _FIND_WORD_KINDS.get(word, _FindWordKind.UNKNOWN), 1


def _count_exec_words(words: list[str], index: int) -> int:
    end = next(
        (position for position in range(index + 1, len(words)) if words[position] in FIND_EXEC_TERMINATORS),
        len(words) - 1,
    )

    return end - index + 1


def _list_negated_patterns(kinds: list[tuple[_FindWordKind, int]]) -> set[int]:
    """The values of the pattern tests right after an odd number of negations, up to the first action that runs a
    program, as a test after it leaves out nothing that action already got."""
    runs = next((position for position, (kind, _) in enumerate(kinds) if kind == _FindWordKind.RUN), len(kinds))
    excluded: set[int] = set()
    negations = 0

    for kind, value in kinds[:runs]:
        if kind == _FindWordKind.PATTERN_TEST and negations % 2 == 1:
            excluded.add(value)
        negations = negations + 1 if kind == _FindWordKind.NEGATION else 0
    return excluded


def _list_required_patterns(kinds: list[tuple[_FindWordKind, int]]) -> set[int]:
    """The values of the pattern tests no negation turns around, up to the first action that runs a program."""
    runs = next((position for position, (kind, _) in enumerate(kinds) if kind == _FindWordKind.RUN), len(kinds))
    required: set[int] = set()
    negations = 0

    for kind, value in kinds[:runs]:
        if kind == _FindWordKind.PATTERN_TEST and negations % 2 == 0:
            required.add(value)
        negations = negations + 1 if kind == _FindWordKind.NEGATION else 0
    return required


def _drop_listed_options(program: str, words: list[str], options: frozenset[str]) -> list[str]:
    """The words without the options given and their values."""
    places = _read_listed_option_places(program, words, options)

    return [words[index] for index, takes_next in places if takes_next is None]


def _read_listed_option_places(
    program: str,
    words: list[str],
    options: frozenset[str],
) -> list[tuple[int, bool | None]]:
    """The place of each word that is no listed option's value, with whether it gives a listed option that takes its
    value from the next word (True) or holds it (False), or gives none (None), read from the left as getopt reads
    them: a value is the next word even when it looks like an option, every word after "--" is an operand, and an
    option counts only where the word before it cannot take it as its own value, so `grep -e --exclude .env` and
    `grep -e --exclude=.env .env` keep the file grep searches (POSIX Utility Syntax Guidelines 6 and 10; reviews of
    plan v1 and of the code, 2026-12-17). An option the program's grammar does not know may take a value, which keeps
    more words."""
    places: list[tuple[int, bool | None]] = []
    is_value = False
    is_operand = False

    for index, word in enumerate(words):
        takes_next = None if is_value or is_operand else _read_listed_option(program, word, options)
        follows_value_option = takes_next is not None and _takes_word_before(program, words, index)

        if is_value:
            is_value = False
        elif takes_next is None or follows_value_option:
            places.append((index, None))
            is_operand = is_operand or word == OPTION_END
        else:
            places.append((index, takes_next))
            is_value = takes_next
    return places


def _read_listed_option(program: str, word: str, options: frozenset[str]) -> bool | None:
    """Whether a word that gives one of the options takes its value from the next word (True) or holds it (False),
    and None for another word: the option alone or with "=" and its value, or the option's letter after flags of the
    program in a group of short letters, as diff's `-rux .env` gives `-x .env`."""
    letters = word[1:] if is_short_option(word) else ""
    position = _find_value_letter(program, letters)

    if word in options:
        return True
    elif word.partition(VALUE_SEPARATOR)[0] in options:
        return False
    elif position is not None and f"{OPTION_PREFIX}{letters[position]}" in options:
        return position == len(letters) - 1
    else:
        return None


def _takes_word_before(program: str, words: Sequence[str], index: int) -> bool:
    """Whether the word before the one at the index may take that one as its value. Only a program whose grammar the
    guard knows is read so: the letters of another cannot be told apart, as `_list_attached_values` says, and reading
    every group of them as taking a value refused `docker run -it --env-file .env img`, where docker reads `-it` as
    flags and loads the file without showing it (third review of the code, 2026-12-17)."""
    return index > 0 and program in _OPTION_GRAMMARS and _may_take_value(program, words[index - 1])


def _may_take_value(program: str, word: str) -> bool:
    """Whether a word may take the next word as its value: a long option without "=" that the program's grammar does
    not list as a flag, or a group of short letters whose first letter that is no flag ends it or is not known to
    take its value attached; "--", "-", and words that are no option take none."""
    grammar = _OPTION_GRAMMARS.get(program, _NO_OPTION_GRAMMAR)
    letters = word[1:] if is_short_option(word) else ""
    position = _find_value_letter(program, letters)

    if word.startswith(LONG_OPTION_PREFIX):
        return word != OPTION_END and VALUE_SEPARATOR not in word and word not in grammar.long_flags
    elif position is None:
        return False
    else:
        return position == len(letters) - 1 or letters[position] not in grammar.value_letters


def _find_value_letter(program: str, letters: str) -> int | None:
    """Where the first letter of a group of short options that is not a flag of the program is, or None."""
    flags = _OPTION_GRAMMARS.get(program, _NO_OPTION_GRAMMAR).flag_letters

    return next((index for index, letter in enumerate(letters) if letter not in flags), None)


def _may_give_pattern(word: str) -> bool:
    """Whether a word may give the pattern, filter, or script itself: `-e` or `-f` alone, in a group of short
    letters, or holding its value, as `-ve` and `-efoo` do, or a long option for it or an unambiguous start of one,
    as `--regex=foo` is of `--regexp` (review of the code, 2026-12-17); reading too many words so keeps more words."""
    return _starts_long_option(word, _LONG_PATTERN_OPTIONS) or (
        is_short_option(word) and not _PATTERN_LETTERS.isdisjoint(word[1:])
    )


def _list_attached_values(program: str, words: list[str]) -> list[str]:
    """The values short options hold after their letter, as grep's `-f.env` and `-vf.env` hold `.env`, for a program
    whose grammar the guard knows, so a file an option names counts as it does given in two words; the letters of
    other programs cannot be told apart, so their reading stays (review of the code, 2026-12-17)."""
    end = _find_option_end(words)
    values = [
        _read_attached_value(program, word)
        for index, word in enumerate(words[:end])
        if program in _OPTION_GRAMMARS and is_short_option(word) and not _takes_word_before(program, words, index)
    ]

    return [value for value in values if value]


def _read_attached_value(program: str, word: str) -> str:
    letters = word[1:]
    position = _find_value_letter(program, letters)

    return letters[position + 1 :] if position is not None else ""


def _find_option_end(words: list[str]) -> int:
    return words.index(OPTION_END) if OPTION_END in words else len(words)


def _find_first_operand(words: list[str]) -> int | None:
    """Where the first operand is: the first word before "--" that is no option, a lone "-" included, which grep reads
    as the pattern "-" (POSIX Utility Syntax Guideline 13; review of the code, 2026-12-17), or the first word after
    it."""
    end = _find_option_end(words)

    return next(
        (
            index
            for index, word in enumerate(words)
            if index > end or (index < end and (word == OPTION_PREFIX or not word.startswith(OPTION_PREFIX)))
        ),
        None,
    )


def _expand_wildcards(call: CommandCall, path: str) -> list[str]:
    """A wildcard word stands for the files it matches, as the shell expands it: here those in the folder, and on
    another machine or in a folder only the run decides, the secret file names it could match (review of the code,
    2026-12-01)."""
    full_path = os.path.expanduser(join_cwd(call, path))

    if not any(mark in path for mark in _WILDCARD_MARKS):
        return [path]
    elif is_remote(call) or is_unplaced_path(full_path):
        folder, separator, pattern = path.rpartition(_PATH_SEPARATOR)
        names = [name for name in _SECRET_NAME_SAMPLES if matches_name_glob(pattern, name, False)]

        return [path, *(f"{folder}{separator}{name}" for name in names)]
    else:
        return [path, *sorted(glob.glob(full_path))[:_WILDCARD_MATCH_LIMIT]]


def _may_be_path(call: CommandCall, word: str) -> bool:
    """A word with a line break is text, and one with a space is a path only when such a file is there, since a title
    or message that ends in ".env" names no file; a path on another machine cannot be looked up."""
    if LINE_BREAK in word:
        return False
    elif any(character.isspace() for character in word):
        return is_remote(call) or os.path.lexists(join_cwd(call, word))
    else:
        return True
