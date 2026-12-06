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
from dataclasses import replace
from enum import Enum
from pathlib import Path
from urllib.parse import unquote, urlparse

from command_reading import (
    FIND_PROGRAM,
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
    list_operands,
    names_action,
    read_inline_code,
    read_program,
)
from secret_files import (
    is_secret_variable_name,
    names_secret_variable,
)
from secret_paths import (
    DENIED_HERE_DETAIL,
    PUBLIC_KEY_SUFFIX,
    SecretFinding,
    SecretKind,
    find_file_secret,
    is_credential_store,
    is_denied_here,
    is_in_store_folder,
    judge_file_name,
    list_credential_stores,
    read_file_bytes,
    resolve_path,
)
from secret_text import (
    is_path_value,
    is_placeholder,
    list_field_spans,
    list_json_secrets,
)
from shell_command import (
    FIND_EXEC_ACTIONS,
    LOOP_KEYWORDS,
    OPTION_PREFIX,
    CommandCall,
    find_script_index,
    is_gh_help_call,
    parse_git_command,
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
    }
)
_NAME_ONLY_GIT_ACTIONS = frozenset({"check-ignore", "ls-files", "status", "rm"})
_FIND_PATTERN_TESTS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"}
)
_FIND_NEGATIONS = frozenset({"-not", "!"})
_FIND_PRUNE = "-prune"
_SECRET_PRINTING_ACTIONS = (
    ("gh", "auth", "token"),
    ("op", "read"),
    ("op", "item", "get"),
    ("aws", "configure", "get"),
    ("aws", "configure", "export-credentials"),
    ("gcloud", "auth", "print-access-token"),
    ("gcloud", "auth", "print-identity-token"),
    ("git", "credential", "fill"),
    ("npm", "token"),
)
_GH_AUTH_STATUS = ("gh", "auth", "status")
_GH_TOKEN_OPTIONS = frozenset({"--show-token", "-t"})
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
_PATTERN_FIRST_PROGRAMS = frozenset(
    {"grep", "egrep", "fgrep", "rg", "ag", "ugrep", "jq", "awk", "gawk", "sed", "gsed", "perl"}
)
_PATTERN_OPTIONS = frozenset({"-e", "-f", "--regexp", "--file", "--from-file"})
_SEARCH_TEXT_OPTIONS = frozenset({"-e", "--regexp"})
_TEXT_VALUE_OPTIONS = {
    **dict.fromkeys(("grep", "egrep", "fgrep", "rg", "ag", "ugrep"), _SEARCH_TEXT_OPTIONS),
    **dict.fromkeys(("sed", "gsed"), frozenset({"-e", "--expression"})),
    "diff": frozenset({"--label", "-L"}),
}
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
_CODE_STRING_PATTERN = re.compile(r"""(['"])([^'"\n]{1,4096})\1""")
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
    or deletes the files it lists shows none of them (seven days of replayed calls, 2026-12-01)."""
    shows_unknown = any(_shows_unknown_word(call) for call in calls)
    printed = [_describe_printing(call) for call in calls if _prints_stored_secrets(call)]
    shown = [
        finding.describe()
        for call in calls
        if shows_unknown or read_program(call) not in LOOP_KEYWORDS
        for finding in _list_shown_secrets(call)
    ]
    fed = [finding.describe() for call in calls for finding in _list_fed_secrets(call)]

    return [*printed, *shown, *fed]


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
        read_program(call) in _CONTENT_FREE_PROGRAMS
        or (git_command is not None and git_command.subcommand in _NAME_ONLY_GIT_ACTIONS)
        or _finds_names_only(call)
    )


def _finds_names_only(call: CommandCall) -> bool:
    """find prints the names it finds and shows content only through a program it runs on them (`-exec` and its kin),
    so its tests name no file it shows; an ssh search's `-not -path '*/node_modules/*'` was refused as the secret
    names that pattern could match (2026-12-01)."""
    return read_program(call) == FIND_PROGRAM and FIND_EXEC_ACTIONS.isdisjoint(call.argv[1:])


def _list_read_words(call: CommandCall) -> list[str]:
    """The words after the program, without the key file ssh and its kin sign in with, which they read themselves
    like a program reading its own settings."""
    arguments = call.argv[1:]
    key_files = (
        {index + 1 for index, argument in enumerate(arguments) if argument == _SSH_KEY_OPTION}
        if read_program(call) in SSH_FAMILY
        else set()
    )

    return [argument for index, argument in enumerate(arguments) if index not in key_files]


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
    stores = [Path(resolve_path(store).casefold()).parts for store in list_credential_stores()]
    tails = [
        os.path.join(*parts[index:])
        for parts in stores
        for index in range(1, len(parts))
        if parts[index].strip(_WILDCARD_MARK) and is_distinctive_end(parts, index)
    ]

    return any(fnmatch.fnmatchcase(end, tail) for tail in tails)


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
            any(names_action(call, action) for action in _SECRET_PRINTING_ACTIONS)
            or (names_action(call, _GH_AUTH_STATUS) and bool(_GH_TOKEN_OPTIONS.intersection(call.argv)))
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

    return list_certain_secrets(_list_shown_paths(call), call.cwd, not is_remote(call)) if is_shown else []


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
    return _read_program_use(call) == _ProgramUse.SHOWS and (
        bool(call.dynamic_words) or any(map(is_hidden, call.input_files))
    )


def _read_program_use(call: CommandCall) -> _ProgramUse:
    """Git shows content only through the actions that print files or changes; any other Git action moves files."""
    program = read_program(call)
    git_command = parse_git_command(call.argv, call.cwd)

    if _sees_names_only(call) or _is_masked_read_call(call):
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
    to the program to use, and the strings in the code an interpreter gets inline."""
    program = read_program(call)
    consumed = _CONSUMING_LONG_OPTIONS | _CONSUMING_SHORT_OPTIONS.get(program, frozenset())
    read_words = _drop_find_exclusions(program, _list_read_words(call))
    words = _drop_option_values(_drop_pattern(program, read_words), consumed)
    strings = [match.group(2) for match in _CODE_STRING_PATTERN.finditer(read_inline_code(call))]
    paths = [path for path in [*_list_named_files(words), *strings] if _may_be_path(call, path)]

    return [expanded for path in paths for expanded in _expand_wildcards(call, path)]


def _drop_pattern(program: str, words: list[str]) -> list[str]:
    """grep, rg, jq, awk, sed, and perl take a pattern, filter, or script first unless an option gave it, and a
    pattern such as `.env` named no file in a week of replayed calls (plan v2); the text an option gives, as grep's
    `-e .env` or diff's `--label .env`, names none either (review of the code, 2026-12-01)."""
    gives_pattern = any(word.partition(VALUE_SEPARATOR)[0] in _PATTERN_OPTIONS for word in words)
    kept = _drop_option_values(words, _TEXT_VALUE_OPTIONS.get(program, frozenset()))
    first = next((index for index, word in enumerate(kept) if not word.startswith(OPTION_PREFIX)), None)

    if program in _PATTERN_FIRST_PROGRAMS and not gives_pattern:
        return [word for index, word in enumerate(kept) if index != first]
    else:
        return kept


def _drop_find_exclusions(program: str, words: list[str]) -> list[str]:
    """A find that runs a program on what it finds shows the files its tests keep, not those `-not -path X`,
    `! -name X`, or `-path X -prune` leave out."""
    if program == FIND_PROGRAM:
        excluded = {index + 1 for index in range(len(words) - 1) if _is_find_exclusion(words, index)}

        return [word for index, word in enumerate(words) if index not in excluded]
    else:
        return words


def _is_find_exclusion(words: list[str], index: int) -> bool:
    """Whether the test at the index leaves out what its pattern matches: a negated test, or one `-prune` follows."""
    is_negated = index > 0 and words[index - 1] in _FIND_NEGATIONS
    is_pruned = words[index + 2 : index + 3] == [_FIND_PRUNE]

    return words[index] in _FIND_PATTERN_TESTS and (is_negated or is_pruned)


def _drop_option_values(words: list[str], options: frozenset[str]) -> list[str]:
    """The words without the options given and their values, as the next word or after "="."""
    values = {index + 1 for index, word in enumerate(words) if word in options}

    return [
        word
        for index, word in enumerate(words)
        if index not in values and word.partition(VALUE_SEPARATOR)[0] not in options
    ]


def _expand_wildcards(call: CommandCall, path: str) -> list[str]:
    """A wildcard word stands for the files it matches, as the shell expands it: here those in the folder, and on
    another machine or in a folder only the run decides, the secret file names it could match (review of the code,
    2026-12-01)."""
    full_path = os.path.expanduser(join_cwd(call, path))

    if not any(mark in path for mark in _WILDCARD_MARKS):
        return [path]
    elif is_remote(call) or is_unplaced_path(full_path):
        folder, separator, pattern = path.rpartition(_PATH_SEPARATOR)
        names = [name for name in _SECRET_NAME_SAMPLES if fnmatch.fnmatchcase(name, pattern)]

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
