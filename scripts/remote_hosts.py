"""Where an rsync, scp, sftp, or ssh target is: the machine a word such as `host:path` names, and whether that machine
is another computer, whose files no guard on this one protects or harms.

The copy-target patterns, the names of this computer, and the ssh settings reader came here from command_calls.py and
bypass-guard-hook.py, so the shell command reader, which both import, can use them too (2026-12-16). Looking a machine up
runs `ssh -G` and a name lookup, so only the guard that protects folders asks, through `is_other_computer` (review of
the plan, 2026-12-16).
"""

from __future__ import annotations

import errno
import functools
import glob
import ipaddress
import os
import re
import socket
import subprocess
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SSH_PROGRAM = "ssh"
_SSH_SCHEME = "ssh"
SECURE_COPY_SCHEME = "scp"
SFTP_SCHEME = "sftp"
RSYNC_SCHEME = "rsync"
PORT_SEPARATOR = ":"
IPV6_BRACKETS = "[]"
USER_SEPARATOR = "@"
_COPY_REMOTE_PATTERN = re.compile(r"^(?:[^/:]*@)?(\[[^\]]+\]|[^/:\[\]@]+):")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_LOCAL_HOST_SUFFIX = ".localhost"
LOOPBACK_PREFIX = "127."
SSH_CONFIG_FILE = "~/.ssh/config"
SSH_CONFIG_FOLDER = "~/.ssh"
_URL_SCHEME_END = "://"
_URL_PARAMETER_SEPARATOR = ";"
_URL_HOST_ENDS = ":/"
_URL_SPACE_MARK = "+"
_URL_SPACE = " "
_URL_BAD_ESCAPE_PATTERN = re.compile(r"%(?![0-9A-Fa-f]{2})|%00")
_URL_PORT_PATTERN = re.compile(r"[0-9]+")
_DAEMON_PORT_PATTERN = re.compile(r":[0-9]*(?:/|$)")
_HIGHEST_PORT = 65535
_IPV6_OPEN = "["
_IPV6_CLOSE = "]"
_ADDRESS_ZONE_SEPARATOR = "%"
_SYSTEM_SSH_CONFIG_FILE = "/etc/ssh/ssh_config"
_SYSTEM_SSH_CONFIG_FOLDER = "/etc/ssh"
_SSH_INCLUDE_KEY = "include"
_SSH_MATCH_KEY = "match"
_SSH_SAME_ANSWER_CRITERIA = frozenset(
    {"all", "canonical", "final", "host", "originalhost", "user", "localuser", "localnetwork", "version", "tagged"},
)
_SSH_BARE_CRITERIA = frozenset({"all", "canonical", "final"})
_SSH_NEGATION = "!"
_SSH_CRITERION_VALUE_SEPARATOR = "="
_UNREAD_INCLUDE_MARKS = ("%", "$", "\\")
_SSH_SETTING_BLANKS = " \t\r\n"
_SSH_LINE_END_BLANKS = " \t\r\n\f"
_SSH_ARGUMENT_BLANKS = " \t"
_SSH_ESCAPED_BLANK = " "
_SSH_KEYWORD_QUOTE = '"'
_SSH_KEYWORD_EQUALS = "="
_SSH_KEYWORD_ENDS = _SSH_SETTING_BLANKS + _SSH_KEYWORD_QUOTE + _SSH_KEYWORD_EQUALS
_SSH_ARGUMENT_QUOTES = "\"'"
_SSH_ESCAPE = "\\"
_SSH_ESCAPED_CHARACTERS = "'\"\\"
_SSH_COMMENT_MARK = "#"
_SSH_PRINT_SETTINGS_OPTION = "-G"
_SSH_OPTION_END = "--"
_SSH_HOST_NAME_KEY = "hostname"
_SSH_DETOUR_KEYS = ("proxycommand", "proxyjump", "controlpath")
_SSH_UNSET_VALUE = "none"
_SSH_SETTINGS_SECONDS = 3.0
_LOOKUP_SECONDS = 1.0
_HOME_MARK = "~"
_PATH_SEPARATOR = "/"
_ENCODING = "utf-8"
_HOST_NAME_PATTERN = re.compile(r"[A-Za-z0-9_.%:][A-Za-z0-9_.%:-]*")
_Address = tuple[socket.AddressFamily, tuple[Any, ...]]


@dataclass(frozen=True)
class CopyTarget:
    """A target named by its machine: `[user@]host:path`, an rsync module (`host::module`), or an scp, sftp, rsync,
    or ssh address. `host` keeps the case the line gives, since ssh matches its `Host` patterns to the name as typed
    (`ssh -G`, 2026-12-16); `path` is None where only the other side knows the folder (a module or an ssh address),
    and `through_ssh` is False for an rsync module, which rsync reaches without ssh."""

    host: str
    user: str
    path: str | None
    through_ssh: bool


HostJudge = Callable[[CopyTarget], bool]


def read_copy_target(word: str, scheme: str) -> CopyTarget | None:
    """The machine and path an rsync or scp operand names, or None for a path on this computer: a colon before any
    slash names a machine, with the login before the last `@` ahead of it, and a second colon a module only rsync
    reads (scp(1), rsync(1); scp.c and rsync's options.c, read 2026-12-16); an address counts only in the scheme the
    program reads, so scp takes `SCP://h/x` for the machine `SCP` and rsync takes `scp://h/x` for the machine `scp`
    (OpenSSH's parse_uri() compares the scheme's case, rsync's check_for_hostspec() does not; misc.c, read
    2026-12-16)."""
    url = _read_url_target(word, scheme)
    remote = _COPY_REMOTE_PATTERN.match(word)

    if url is not None:
        return url
    elif remote:
        prefix = remote.group(0)
        rest = word[remote.end() :]
        is_module = scheme == RSYNC_SCHEME and rest.startswith(PORT_SEPARATOR)
        user = prefix.rpartition(USER_SEPARATOR)[0]

        return CopyTarget(remote.group(1).strip(IPV6_BRACKETS), user, None if is_module else rest, not is_module)
    else:
        return None


def read_copy_host(word: str, scheme: str) -> str:
    """The machine in an scp or rsync target, empty for a path on this computer."""
    target = read_copy_target(word, scheme)

    return target.host.casefold() if target else ""


def read_ssh_target(destination: str, scheme: str = _SSH_SCHEME) -> CopyTarget:
    """The machine an ssh or sftp destination names: an address in the scheme the program reads, or `[user@]host` with
    the user before the last `@`, as ssh(1) splits it."""
    url = _read_url_target(destination, scheme)
    user, _, login = destination.rpartition(USER_SEPARATOR)

    return url if url is not None else CopyTarget(read_login_host(login), user, None, True)


def read_ssh_host(destination: str, scheme: str = _SSH_SCHEME) -> str:
    """The machine in an ssh or sftp destination, in lower case: `[user@]host[:path]`, an IPv6 address with or without
    brackets, or an address in the program's scheme."""
    return read_ssh_target(destination, scheme).host.casefold()


def read_login_host(login: str) -> str:
    """The machine in `host`, `host:path`, `[address]:path`, or an IPv6 address written without brackets, whose
    colons do not end it."""
    if login.startswith(_IPV6_OPEN):
        return login[1:].partition(_IPV6_CLOSE)[0]
    elif _read_address(login) is not None:
        return login
    else:
        return login.split(PORT_SEPARATOR, 1)[0]


def place_copy_operand(word: str, scheme: str, is_elsewhere: HostJudge) -> str | None:
    """Where an rsync or scp operand lives on this computer: None for a target `is_elsewhere` puts on another
    computer, which changes nothing here; a `host:path` on this computer as its path, a relative one inside the
    login's home folder, where ssh starts; and the word itself for a local path and for a module whose folder only the
    other side knows (decision 2026-12-16)."""
    target = read_copy_target(word, scheme)

    if target is None:
        return word
    elif is_elsewhere(target):
        return None
    elif target.path is None:
        return word
    else:
        return _place_home_path(target.user, target.path)


def is_other_computer(target: CopyTarget) -> bool:
    """Whether a target's machine surely is another computer, after the user's ssh settings when ssh carries the call.
    A name this computer answers to, a word that is not plainly a machine name, settings that may run a command while
    ssh reads them or answer otherwise than for the call, a connection through a proxy or a shared connection, and a
    lookup that fails or runs out of time count as this computer, so the guards still judge a write there (decision
    2026-12-16; checklist review of the code, 2026-12-17)."""
    return _is_other_machine(target.host, target.user, target.through_ssh)


def forget_machine_answers() -> None:
    """Drop the machines looked up so far, for a process whose ssh settings or names change between questions, such as
    the tests."""
    _is_other_machine.cache_clear()


def is_local_host_name(host: str) -> bool:
    name = host.casefold()

    return name in LOCAL_HOSTS or name.endswith(_LOCAL_HOST_SUFFIX) or name.startswith(LOOPBACK_PREFIX)


def list_ssh_setting_lines(config_file: str, config_folder: str) -> list[list[str]]:
    """The words of every line of an ssh settings file and of the files its Include lines name, as ssh reads them
    (`split_ssh_setting`), leaving out blank, comment, and unreadable lines; a relative name is read from `config_folder`
    as ssh_config(5) does for that file."""
    lines = (split_ssh_setting(text) for text in _list_setting_texts(config_file, config_folder))

    return [words for words in lines if words]


def split_ssh_setting(text: str) -> list[str] | None:
    """A settings line's words as OpenSSH reads them: the keyword in lower case, ended by a blank, a quote, or one `=`
    (strdelim()), then the arguments, split at blanks outside quotes, with only the backslash escapes ssh knows, up to a
    word that starts with `#` (argv_split()); [] for a blank or comment line, and None for a line ssh refuses, such as one
    whose argument quotes do not close; a keyword whose quote does not close makes ssh skip the line (misc.c and readconf.c,
    read 2026-12-16: `"Match" exec` and `ex"ec"` reach ssh as `match` and `exec`)."""
    keyword, rest = _read_setting_keyword(text.rstrip(_SSH_LINE_END_BLANKS))

    if keyword == "" and rest is not None:
        keyword, rest = _read_setting_keyword(rest)
    if not keyword or keyword.startswith(_SSH_COMMENT_MARK):
        return []
    elif rest:
        arguments = _split_setting_arguments(rest)

        return None if arguments is None else [keyword.lower(), *arguments]
    else:
        return None


@functools.cache
def _is_other_machine(host: str, user: str, through_ssh: bool) -> bool:
    if _HOST_NAME_PATTERN.fullmatch(host) and not is_local_host_name(host):
        address_name = _read_ssh_host_name(host, user) if through_ssh else host

        return address_name is not None and not is_local_host_name(address_name) and _resolves_elsewhere(address_name)
    else:
        return False


def _read_url_target(word: str, scheme: str) -> CopyTarget | None:
    """An address in the scheme the program reads: rsync's in any case, and OpenSSH's in lower case only (options.c
    and misc.c, read 2026-12-16)."""
    prefix = scheme + _URL_SCHEME_END
    is_daemon = scheme == RSYNC_SCHEME
    written = word[: len(prefix)]
    rest = word[len(prefix) :]

    if is_daemon and written.casefold() == prefix:
        return _read_daemon_address(rest)
    elif not is_daemon and written == prefix:
        return _read_ssh_address(rest, scheme)
    else:
        return None


def _read_ssh_address(rest: str, scheme: str) -> CopyTarget:
    """An scp, sftp, or ssh address split as OpenSSH's parse_uri() splits it: the user before the first `@`, without its
    `;` parameters, then the machine, a port after `:`, and the path after the next `/`, decoded with `+` as a space, so
    `scp://host/x` names `x` in the login's home folder and `scp://host//x` names `/x` (misc.c, read 2026-12-16). An
    address OpenSSH may refuse, such as one with an empty user, a bad `%` escape, or a port that is no number, keeps the
    whole address for its machine, which is no machine name, so it counts as this computer. An ssh address names no
    path."""
    login, separator, address = rest.partition(USER_SEPARATOR)
    user_text = login.split(_URL_PARAMETER_SEPARATOR, 1)[0] if separator else ""
    user = _decode_url_text(user_text)
    host, ending, after = _split_url_host(address if separator else login)
    port, _, path_text = after.partition(_PATH_SEPARATOR) if ending == PORT_SEPARATOR else ("", "", after)
    path = _decode_url_text(path_text)
    is_clear = (
        not (separator and not user_text)
        and bool(host)
        and (ending != PORT_SEPARATOR or _is_port(port))
        and user is not None
        and path is not None
    )
    found_path = path if path is not None else urllib.parse.unquote(path_text.replace(_URL_SPACE_MARK, _URL_SPACE))
    machine = host if is_clear else f"{scheme}{_URL_SCHEME_END}{rest}"

    return CopyTarget(machine, user or "", None if scheme == _SSH_SCHEME else found_path, True)


def _read_daemon_address(rest: str) -> CopyTarget:
    """An rsync daemon address, `[user@]host[:port]/module/path`, whose module only the other side knows. rsync takes the
    user up to the last `@` before the machine's end, the first `:` or `/` outside brackets, and reads a port that is no
    number as no address at all (options.c), while openrsync, the rsync this Mac runs, takes the user up to the first `@`
    anywhere and any port (main.c; both read 2026-12-16). Where the two differ, with a second `@`, an `@` after the
    machine, or a port that is no number, the whole address stands for the machine, which is no machine name, so it
    counts as this computer (review of the code, 2026-12-16)."""
    end = _find_address_end(rest)
    user, _, machine = rest[:end].rpartition(USER_SEPARATOR)
    is_clear = rest.count(USER_SEPARATOR) == (1 if user else 0) and (
        end == len(rest) or rest[end] == _PATH_SEPARATOR or _DAEMON_PORT_PATTERN.match(rest, end) is not None
    )

    return CopyTarget(machine.strip(IPV6_BRACKETS) if is_clear else rest, user if is_clear else "", None, False)


def _find_address_end(text: str) -> int:
    """Where the machine in an address ends: at the first `:` or `/` outside an IPv6 address's brackets."""
    inside = False

    for index, character in enumerate(text):
        if character == _IPV6_OPEN:
            inside = True
        elif character == _IPV6_CLOSE:
            inside = False
        elif not inside and character in _URL_HOST_ENDS:
            return index
    return len(text)


def _decode_url_text(text: str) -> str | None:
    """Text decoded as OpenSSH's urldecode() does: `+` as a space and `%` with two hex digits as that byte, None for any
    other `%` and for a nul byte (misc.c, read 2026-12-16)."""
    if _URL_BAD_ESCAPE_PATTERN.search(text):
        return None
    else:
        return urllib.parse.unquote(text.replace(_URL_SPACE_MARK, _URL_SPACE))


def _is_port(text: str) -> bool:
    return bool(_URL_PORT_PATTERN.fullmatch(text)) and 0 < int(text) <= _HIGHEST_PORT


def _split_url_host(text: str) -> tuple[str, str, str]:
    """The machine at the start of an address, the character that ends it (`:`, `/`, or none), and the rest."""
    if text.startswith(_IPV6_OPEN):
        host, _, rest = text[1:].partition(_IPV6_CLOSE)

        return host, rest[:1], rest[1:]
    else:
        end = next((index for index, character in enumerate(text) if character in _URL_HOST_ENDS), len(text))

        return text[:end], text[end : end + 1], text[end + 1 :]


def _place_home_path(user: str, path: str) -> str:
    """A path after `host:` as the login's shell reads it: absolute as given, `~` and `~name` as home folders, and
    anything else inside the login's home folder."""
    if path.startswith(_PATH_SEPARATOR):
        return path
    elif path.startswith(_HOME_MARK):
        name, _, rest = path[1:].partition(_PATH_SEPARATOR)

        return os.path.join(_find_home(name or user), rest)
    else:
        return os.path.join(_find_home(user), path)


def _find_home(user: str) -> str:
    """A login's home folder; a login this computer does not know counts as this user's, so a write there is still
    judged."""
    home = os.path.expanduser(_HOME_MARK + user)

    return os.path.expanduser(_HOME_MARK) if home.startswith(_HOME_MARK) else home


def _read_ssh_host_name(host: str, user: str) -> str | None:
    """The machine ssh connects to for a name and login once the user's settings apply, as `ssh -G` prints without
    connecting (ssh(1)); None when a settings file may run a command while ssh reads it or answer otherwise than for
    the call, when ssh would connect through a proxy, or when ssh cannot answer in time."""
    try:
        return None if _has_unsafe_settings() else _find_direct_host_name(_print_ssh_settings(host, user))
    except (OSError, subprocess.SubprocessError):
        return None


def _has_unsafe_settings() -> bool:
    """Whether the user's or the system's ssh settings may run a command while `ssh -G` reads them, or make it answer
    otherwise than for the call (`_is_unsafe_setting`)."""
    texts = [
        *_list_setting_texts(SSH_CONFIG_FILE, SSH_CONFIG_FOLDER),
        *_list_setting_texts(_SYSTEM_SSH_CONFIG_FILE, _SYSTEM_SSH_CONFIG_FOLDER),
    ]

    return any(map(_is_unsafe_setting, texts))


def _is_unsafe_setting(text: str) -> bool:
    """Whether a settings line, read as ssh reads it, may run a command while `ssh -G` reads it or make `ssh -G` answer
    otherwise than the call: a line ssh refuses; a `Match` line with any criterion but those `ssh -G` answers as the call
    does, such as `exec`, which it runs (seen 2026-12-16), or `command` and `sessiontype`, which it answers for no command
    (readconf.c, read 2026-12-16); and an Include whose files depend on tokens or variables, which hide what it reads
    (ssh_config(5)), or that holds a backslash, which ssh's glob(3) reads as an escape and Python's glob does not
    (`Include <folder>/\\extra.conf` read extra.conf on this Mac, 2026-12-17; review of the code, 2026-12-17)."""
    words = split_ssh_setting(text)

    if words is None:
        return True
    elif words[:1] == [_SSH_MATCH_KEY]:
        return not _has_same_answer_criteria(words[1:])
    elif words[:1] == [_SSH_INCLUDE_KEY]:
        return any(mark in pattern for pattern in words[1:] for mark in _UNREAD_INCLUDE_MARKS)
    else:
        return False


def _has_same_answer_criteria(criteria: list[str]) -> bool:
    """Whether every criterion of a Match line is one `ssh -G` answers as the call would, each read with its value after
    `=` or as the next word, or none for `all`, `canonical`, and `final`, after one `!` (readconf.c)."""
    names: list[str] = []
    index = 0

    while index < len(criteria):
        written, separator, _ = criteria[index].removeprefix(_SSH_NEGATION).partition(_SSH_CRITERION_VALUE_SEPARATOR)
        name = written.lower()

        names.append(name)
        index += 1 if separator or name in _SSH_BARE_CRITERIA else 2
    return all(name in _SSH_SAME_ANSWER_CRITERIA for name in names)


def _print_ssh_settings(host: str, user: str) -> str:
    """`ssh -G` for a login and name, after `--` so a user such as `-Efile` from an address is never read as an option
    (review of the code, 2026-12-16)."""
    destination = f"{user}{USER_SEPARATOR}{host}" if user else host
    result = subprocess.run(
        [SSH_PROGRAM, _SSH_PRINT_SETTINGS_OPTION, _SSH_OPTION_END, destination],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding=_ENCODING,
        errors="replace",
        timeout=_SSH_SETTINGS_SECONDS,
        check=True,
    )

    return result.stdout


def _find_direct_host_name(settings: str) -> str | None:
    """The machine `ssh -G` names, or None when ssh would reach it through a proxy command, another machine, or a
    shared connection, which may lead back here: an ssh that finds a connection open at its `ControlPath` sends the
    call through it, wherever that connection goes (ssh_config(5); checklist review of the code, 2026-12-17)."""
    values = {
        words[0].casefold(): words[1]
        for words in (line.split(None, 1) for line in settings.splitlines())
        if len(words) == 2
    }
    is_indirect = any(
        values.get(key, _SSH_UNSET_VALUE).strip().casefold() != _SSH_UNSET_VALUE for key in _SSH_DETOUR_KEYS
    )

    return None if is_indirect else values.get(_SSH_HOST_NAME_KEY)


def _resolves_elsewhere(name: str) -> bool:
    """Whether every address a name stands for belongs to another computer. No address, from a failed or slow lookup,
    answers no."""
    addresses = _look_up_addresses(name)

    return bool(addresses) and not any(map(_is_own_address, addresses))


def _look_up_addresses(name: str) -> list[_Address]:
    """The addresses a name stands for, looked up in a thread given `_LOOKUP_SECONDS`, since a lookup no server answers
    can wait several seconds and the guards answer before each call."""
    found: list[list[_Address]] = []
    lookup = threading.Thread(target=_add_addresses, args=(name, found), daemon=True)

    lookup.start()
    lookup.join(_LOOKUP_SECONDS)
    return found[0] if found else []


def _add_addresses(name: str, found: list[list[_Address]]) -> None:
    try:
        entries = socket.getaddrinfo(name, None, type=socket.SOCK_DGRAM)

        found.append([(family, address) for family, _, _, _, address in entries])
    except (OSError, UnicodeError):
        found.append([])


def _is_own_address(entry: _Address) -> bool:
    """Whether this computer holds an address: a loopback or unspecified one always reaches it, 127.0.0.2 and
    ::ffff:127.0.0.1 included, which macOS cannot bind but Linux answers on; any other one when a socket binds to it."""
    family, address = entry
    parsed = _read_address(address[0])

    return (parsed is not None and (parsed.is_loopback or parsed.is_unspecified)) or _can_bind(family, address)


def _read_address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An IP address written out, an IPv6 one that carries an IPv4 address read as that address."""
    try:
        parsed = ipaddress.ip_address(text.partition(_ADDRESS_ZONE_SEPARATOR)[0])
        mapped = parsed.ipv4_mapped if isinstance(parsed, ipaddress.IPv6Address) else None

        return mapped or parsed
    except ValueError:
        return None


def _can_bind(family: socket.AddressFamily, address: tuple[Any, ...]) -> bool:
    """Binding a socket to an address works here and fails elsewhere with "cannot assign requested address" (bind(2));
    any other failure counts as this computer, and trying sends nothing."""
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((address[0], 0, *address[2:]))
        return True
    except OSError as error:
        return error.errno != errno.EADDRNOTAVAIL


def _list_setting_texts(config_file: str, config_folder: str) -> list[str]:
    """Every line of an ssh settings file and of the files its Include lines name, without surrounding blanks."""
    pending = [os.path.expanduser(config_file)]
    seen: set[str] = set()
    texts: list[str] = []

    while pending:
        path = pending.pop()

        if path not in seen and os.path.isfile(path):
            file_texts = _read_setting_texts(path)

            seen.add(path)
            texts.extend(file_texts)
            pending.extend(found for text in file_texts for found in _list_included_files(text, config_folder))
    return texts


def _read_setting_texts(path: str) -> list[str]:
    return [line.strip() for line in Path(path).read_text(encoding=_ENCODING, errors="replace").splitlines()]


def _list_included_files(text: str, config_folder: str) -> list[str]:
    """The files an Include line names, its words read as ssh reads them, a relative name read from `config_folder`."""
    words = split_ssh_setting(text) or []
    patterns = words[1:] if words[:1] == [_SSH_INCLUDE_KEY] else []
    folder = os.path.expanduser(config_folder)

    return [
        found for pattern in patterns for found in sorted(glob.glob(os.path.join(folder, os.path.expanduser(pattern))))
    ]


def _read_setting_keyword(text: str) -> tuple[str | None, str | None]:
    """OpenSSH's strdelim(): a line's first word, ended by a blank, a quote, or one `=`, with a quoted part's quotes
    removed, and the rest after the blanks and the one `=` that follow; None for the rest when nothing follows the word,
    and None for the word when its quote does not close (misc.c, read 2026-12-16)."""
    end = next((index for index, character in enumerate(text) if character in _SSH_KEYWORD_ENDS), None)

    if end is None:
        return text, None
    elif text[end] == _SSH_KEYWORD_QUOTE:
        closing = text.find(_SSH_KEYWORD_QUOTE, end + 1)
        word = text[:end] + text[end + 1 : closing]

        return (word, text[closing + 1 :].lstrip(_SSH_SETTING_BLANKS)) if closing >= 0 else (None, None)
    else:
        rest = text[end + 1 :].lstrip(_SSH_SETTING_BLANKS)
        skips_equals = text[end] != _SSH_KEYWORD_EQUALS and rest.startswith(_SSH_KEYWORD_EQUALS)

        return text[:end], rest[1:].lstrip(_SSH_SETTING_BLANKS) if skips_equals else rest


def _split_setting_arguments(text: str) -> list[str] | None:
    """OpenSSH's argv_split() for a settings line: words split at blanks outside quotes, up to a word that starts with
    `#`; None when a quote does not close (misc.c, read 2026-12-16)."""
    words: list[str] = []
    index = len(text) - len(text.lstrip(_SSH_ARGUMENT_BLANKS))
    quote = ""

    while index < len(text) and not text.startswith(_SSH_COMMENT_MARK, index) and not quote:
        word, index, quote = _read_setting_argument(text, index)
        index += len(text[index:]) - len(text[index:].lstrip(_SSH_ARGUMENT_BLANKS))

        words.append(word)
    return None if quote else words


def _read_setting_argument(text: str, start: int) -> tuple[str, int, str]:
    """One word of argv_split(): its text, where it ends, and the quote still open at the line's end, if any. Either
    quote groups, and a backslash keeps only a quote, a backslash, or, outside quotes, a space after it; before any
    other character it stays."""
    characters: list[str] = []
    quote = ""
    index = start

    while index < len(text) and (quote or text[index] not in _SSH_ARGUMENT_BLANKS):
        character = text[index]
        following = text[index + 1 : index + 2]
        escapes = following != "" and (
            following in _SSH_ESCAPED_CHARACTERS or (not quote and following == _SSH_ESCAPED_BLANK)
        )

        if character == _SSH_ESCAPE and escapes:
            characters.append(following)
            index += 2
        elif not quote and character in _SSH_ARGUMENT_QUOTES:
            quote = character
            index += 1
        elif quote and character == quote:
            quote = ""
            index += 1
        else:
            characters.append(character)
            index += 1
    return "".join(characters), index, quote
