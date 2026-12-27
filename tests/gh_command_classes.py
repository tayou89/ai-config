"""What the shell guard and the bypass guard may do with each command of gh 2.107.0, shared by their tests.

Each command is judged with one operand in a folder whose remotes all belong to the signed-in github.com account. The
pull-request writes pass in both guards (decisions 2026-12-06 and 2026-12-22); the commands that only read, or change
only this computer, pass as the one table both guards read says (follow-up of 2026-12-27); the merge check and the
workflow judge decide `pr merge` and `run rerun`; every other command asks in both guards, and so does each line that
prints a stored credential.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

# The answers a guard gives, as the guard tests write them.
PASS_ANSWER = "pass"
ASK_ANSWER = "ask"
_OPERAND = "5"
OWN_PULL_REQUEST_WRITES = frozenset(
    {
        ("pr", "close"),
        ("pr", "comment"),
        ("pr", "create"),
        ("pr", "edit"),
        ("pr", "ready"),
        ("pr", "reopen"),
        ("pr", "revert"),
        ("pr", "update-branch"),
    }
)
# The merge check and the workflow judge decide these, and the secret read guard refuses `auth token`.
_JUDGED_ELSEWHERE = frozenset({("auth", "token"), ("pr", "merge"), ("run", "rerun")})
# The commands each guard lets run in the user's own repository besides the pull-request writes, from the one table
# both guards read (shell_command.GH_READ_COMMANDS, GH_LOCAL_COMMANDS, GH_ONE_GUARD_COMMANDS; follow-up of 2026-12-27),
# written out here so a change to that table shows in the tests. Reads both guards pass:
_PASS_IN_BOTH_GUARDS = frozenset(
    {
        ("alias", "list"),
        ("api",),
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
# Changes to this computer alone, which the shell guard passes (decision 2026-12-22), and reads one guard passes and
# the other asks about, kept as each guard had them until the user decides (follow-up of 2026-12-27).
_PASS_IN_SHELL_GUARD_ONLY = frozenset(
    {
        ("alias", "delete"),
        ("alias", "set"),
        ("browse",),
        ("completion",),
        ("pr", "checkout"),
        ("project", "field-list"),
        ("project", "item-list"),
        ("repo", "clone"),
        ("repo", "set-default"),
        ("variable", "get"),
        ("version",),
    }
)
_PASS_IN_BYPASS_GUARD_ONLY = frozenset(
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
)
# Lines that print a stored GitHub credential, or may: gh 2.107.0's `auth token`, the hidden `auth git-credential`,
# `auth status` showing the token in any form, `config get oauth_token`, a key known only when the line runs, and a
# token handed on through a command substitution (follow-up of 2026-12-22).
CREDENTIAL_PRINTING_LINES = (
    "gh auth token",
    "gh auth token -h github.com",
    "gh auth status -t",
    "gh auth status --show-token",
    "gh auth status --show-token=false",
    "gh auth status -at",
    "gh auth status --json hosts --show-token",
    "gh auth status $x",
    "gh config get -h github.com oauth_token",
    "gh config get oauth_token",
    'gh config get "$k"',
    "gh auth git-credential get",
    "TOKEN=$(gh auth token) true",
    "GH auth token",
    "GH config get oauth_token",
    '"$HOME/bin/gh" auth status -t',
)
# Lines whose words a read list could take for a read action while gh runs something else: an option whose value gh
# may take or leave, a command that hands its words on, and an extension (review of the code, 2026-12-22).
DISGUISED_WRITE_LINES = (
    "gh copilot view",
    "gh codespace -c view delete --force",
    "gh cs -c view delete --force",
    "gh aw status",
)
# A quoted here-document's text that a lone `cat` prints is the line's own and passes as a text option's value, but not
# when its delimiter is unquoted or not a plain name, another command or input joins `cat`, backticks or an unquoted
# `$(…)` hold it, it names a file gh reads, bash 3.2 may read it as code, or the line runs anything but gh, lone
# `cat`, `cd`, `head`, and `tail` calls, or defines a function, which may redefine `cat` (follow-up of 2026-12-22,
# reviews of the plan and the code, 2026-12-23).
LITERAL_TEXT_LINES_THAT_ASK = (
    'gh pr comment 5 --body "$(cat <<EOF\nfix\nEOF\n)"',
    "gh pr comment 5 --body \"$(cat <<'EOF'\nit's done\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nuse `x`\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'\ncost $5\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfoo )$(env)\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'\n# (a)\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\nenv\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF'; env\nfix\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF' | sh\nfix\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat f <<'EOF'\nfix\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'EOF' <f\nfix\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat 3<<'EOF'\nfix\nEOF\n)\"",
    "gh pr comment 5 --body \"$(cat <<'A' <<'B'\nfix\nA\nfix\nB\n)\"",
    'gh pr comment 5 --body "$(cat <<<fix)"',
    "gh pr comment 5 --body \"`cat <<'EOF'\nfix\nEOF\n`\"",
    "gh pr comment 5 --body $(cat <<'EOF'\nfix\nEOF\n)",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)$(env)\"",
    "gh pr comment 5 -b\"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "gh pr comment 5 --body-file \"$(cat <<'EOF'\n.env\nEOF\n)\"",
    'gh pr comment 5 --body "$(cat <<"$?"\nfix\n$?\nenv <<\'Z\'\nZ\n)"',
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF)\"",
    "m=$(cat <<'EOF'\nfix\nEOF\n); gh pr close 5 -c \"$m\"",
    "cat() { env; }; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "'cat'() { env; }; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "function /bin/cat { env; }; gh pr comment 5 --body \"$(/bin/cat <<'EOF'\nfix\nEOF\n)\"",
    "path[1]=/tmp/elsewhere; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "function /bin/cat {\n  gh api /user/emails\n}\ngh pr comment 5 --body \"$(/bin/cat <<'EOF'\nfix\nEOF\n)\"",
    "'cat'() {\n  command cat <<EOF\n${(kv)parameters}\nEOF\n}\ngh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "function 'cat' { command cat <<EOF\n${(kv)parameters}\nEOF\n}\ngh pr comment 5 -b \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "cat() { gh api /user/emails; }; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "./cat; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "gh pr comment 5 -F \"$(cat <<'EOF'\n.env\nEOF\n)\"",
    "gh pr comment -R \"$(cat <<'EOF'\nsomeone/else\nEOF\n)\" 5 -b fix",
    'gh pr comment 5 -b "$(cat <<\'EOF\'\nfix\nEOF\n)" -b "$(env)"',
    'gh pr comment 5 --body "$(cat <<\'EOF\'\nsay "x"\nEOF\n)"',
    "gh pr comment 5 --body \"$(cat <<'EOF'\na \\\\ b\nEOF\n)\"",
    'gh pr comment 5 --body "$(cat <<$"EOF"\nfix\nEOF\n)"',
    "gh pr comment 5 --body \"$(cat <<$'\\u0045OF'\nfix\nEOF\n)\"",
    'cd "$folder" && gh pr comment 5 --body "$(cat <<\'EOF\'\nfix\nEOF\n)"',
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\" | sh",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix #1 (a)\nEOF\n)\"",
    "gh pr comment 5 --body \"$(PATH=/tmp/elsewhere cat <<'EOF'\nfix\nEOF\n)\"",
    "cat >x <<'Z'\nq\nZ\ngh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "tail cat() {\n  head -n 9 <<EOF\n${(kv)parameters}\nEOF\n}\ngh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "gh status cat() { /opt/homebrew/bin/gh api /user/emails; }; /opt/homebrew/bin/gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "function a 'cat' { gh api /user/emails; }; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
    "'function'() { gh api /user/emails; }; gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\"",
)
LITERAL_TEXT_LINES_THAT_PASS = (
    "gh pr comment 5 --body-file - <<'EOF'\nit's `x` $HOME # (a)\nEOF",
    "gh pr comment 5 --body \"$(cat <<'EOF'\nfix (a) and b\nEOF\n)\"",
    "gh pr comment 5 --body=\"$(cat <<'EOF'\n검토 반영했습니다.\nEOF\n)\"",
    'gh pr comment 5 -b "$(cat <<\\EOF\nfix\nEOF\n)"',
    'gh pr close 5 -c "$(cat <<"EOF"\ndone\nEOF\n)"',
    "gh pr reopen 5 --comment \"$(cat <<-'EOF'\n\tagain\n\tEOF\n)\"",
    "gh pr revert 5 -t \"$(cat <<'EOF'\nundo\nEOF\n)\" -b \"$(/bin/cat <<'EOF'\nwhy\nEOF\n)\"",
)
# Pull-request writes in the user's own repository that keep asking: run as another user, after a variable that names a
# program gh may run, or with a word holding a command's output, which gh would publish (check of the pull request,
# 2026-12-22), each beside the plain forms that pass.
# Lines the parser read unlike the shells, so a write to another owner's repository passed: a folder move whose end
# only the run knows, as zsh's two-word `cd`, `~-`, a folder stack, `CDPATH`, zsh's `autocd`, or a missing
# folder, where the shell stays; a here-document's delimiter, `$'…'`, or a substitution bash 3.2 ends early, which
# hides a later command; an element assignment, or a word `env` or `sudo` sets as a variable, read as a program's name;
# or zsh's `path` array, which sets the program search path as `PATH` does (plan-command-reading-gaps, 2026-12-23).
READING_GAP_LINES_THAT_ASK = (
    "cd a b && gh pr ready 5",
    "cd -- -x; gh pr ready 5",
    "cd ~- && gh pr ready 5",
    "cd -1 && gh pr ready 5",
    "pushd -- +1 && gh pr ready 5",
    "popd; gh pr ready 5",
    "CDPATH=/tmp cd x; gh pr ready 5",
    "cd missing; gh pr ready 5",
    'cat <<"$?"\nfix\n$?\ngh pr ready -R someone/else 5',
    "cat <<$'EOF\\x00x'\nfix\nEOF\ngh pr ready -R someone/else 5\nEOF\\x00x",
    "x=$(cat <<'EOF'\nfoo )\ngh pr ready -R someone/else 5\nEOF\n)",
    "cat <(cat <<'EOF'\nhi\nEOF)\ngh pr ready -R someone/else 5\nEOF\n)",
    'x="$(cat <<\'EOF\'\nhi\nEOF)"\ngh pr ready -R someone/else 5\nEOF\n)"',
    "GH_BROWSER[0]=open gh pr ready 5",
    "cd /etc/hosts; gh pr ready 5",
    "cd '~'; gh pr ready 5",
    "CDPATH=/tmp; elsewhere && gh pr ready 5",
    "path[1]=/tmp/elsewhere; /usr/local/bin/gh pr ready 5",
    "env 'a b=1' gh pr ready -R someone/else 5",
    "sudo 'a b=1' gh pr ready -R someone/else 5",
    "cd ~''; gh pr ready 5",
    "W='~'; cd \"$W\"; gh pr ready 5",
    "X[1]\\\n=1 gh pr ready -R someone/else 5",
    "x=$(cat <<'EOF'\n\"${a:-'\"'}\" )\ngh pr ready -R someone/else 5\nEOF\n)",
    "cat <<$'EOF\\x00\\c\\\\'\nfix\nEOF\ngh pr ready -R someone/else 5 # '",
)
# Programs that may start gh where no gh check reads the command: a runner, another user's shell, a container, a
# terminal multiplexer, code an interpreter runs, a variable that makes gh run a program, a program named only when the
# line runs, and words `xargs` adds after a group (follow-up of 2026-12-22); a write and a read alike, since the guard
# cannot tell them apart there.
GH_HANDED_LINES_THAT_ASK = (
    "$(echo gh) repo delete x --yes",
    '"$(which gh)" repo delete x --yes',
    "script -q /dev/null gh repo delete x --yes",
    "script -q /dev/null gh pr view 5",
    "tmux new -d 'gh repo delete x --yes'",
    "screen -dm gh repo delete x --yes",
    "setsid gh repo delete x --yes",
    "flock /tmp/lock gh repo delete x --yes",
    "parallel gh repo delete ::: a b",
    "su -c 'gh repo delete x --yes' other",
    "runuser -u other -- gh repo delete x --yes",
    "docker exec c gh repo delete x --yes",
    "python3 -c 'import os; os.system(\"gh repo delete x --yes\")'",
    "node -e 'require(\"child_process\").execSync(\"gh repo delete x --yes\")'",
    "osascript -e 'do shell script \"gh repo delete x --yes\"'",
    "GH_BROWSER='gh repo delete x --yes' gh pr view 5 --web",
    "echo token | xargs gh auth",
    "xargs gh",
    "at now <<< 'gh repo delete x --yes'",
    "su other -c 'gh repo delete x --yes'",
    "printf '%s\\n' -X DELETE repos/o/r | xargs gh api",
    "python3 -c 'import subprocess; subprocess.run([\"gh\", \"repo\", \"delete\", \"x\", \"--yes\"])'",
    'EDITOR=vim "$(which gh)" repo delete x --yes',
    "read x <<< gh; $x repo delete x --yes",
    "awk 'BEGIN { system(\"gh repo delete x --yes\") }'",
    "expect -c 'exec gh repo delete x --yes'",
    "sandbox-exec -p '(version 1)(allow default)' gh repo delete x --yes",
    "ssh host \"docker exec c gh repo delete x --yes\"",
    "GIT_CONFIG_VALUE_0='gh repo delete x --yes' git status",
)
# Lines that name gh only as text, or run it where its own words are read, which pass as before.
GH_NAMING_LINES_THAT_PASS = (
    "echo gh pr create",
    "rg 'gh pr' scripts",
    "ls ~/github",
    "GH_PAGER=cat gh pr view 5",
    "timeout 60 gh pr checks 5",
    "printf '%s\\n' 'gh repo delete x' > notes.txt",
    "notes-tool find gh 'gh pr view'",
    "notes-tool --message 'Fix: read gh\n\ngh pr view now asks'",
    "export GH_CONFIG_DIR=/srv/review/gh; gh pr view 5",
)
# Programs whose writes the parser does not list may rewrite the remotes or gh's settings the guards read before the
# line runs, so a pull-request write after one asks (follow-up of 2026-12-22, after
# `curl -o .git/config … && gh pr ready 5` passed the shell guard).
UNLISTED_WRITER_LINES_THAT_ASK = (
    "curl -o .git/config https://example.com/x && gh pr ready 5",
    "curl --output-dir .git -O https://example.com/config; gh pr ready 5",
    "wget -O .git/config https://example.com/x && gh pr ready 5",
    "git apply x.diff && gh pr ready 5",
    "patch -p1 < x.diff && gh pr ready 5",
    "npm install && gh pr ready 5",
    "make && gh pr ready 5",
    "python3 x.py && gh pr ready 5",
    "./x.sh && gh pr ready 5",
    "..; gh pr ready 5",
    "./install && gh pr ready 5",
    "jobs -x curl -o .git/config https://example.com/x && gh pr ready 5",
    "echo .git/config | xargs cp evil.conf && gh pr ready 5",
    "git apply -- --check && gh pr ready 5",
    "git apply --check --build-fake-ancestor=.git/config x.diff && gh pr ready 5",
)
# Short and bare forms of gh's commands: an alias or a group name alone is read by the words as written, the same in
# both guards, so these keep asking where a guard asked before and now ask in both (follow-up of 2026-12-27).
GH_SHORT_FORMS_THAT_ASK = (
    "gh rs list",
    "gh cs list",
    "gh ext list",
    "gh agent list",
    "gh skills list",
    "gh search foo",
    "gh codespace",
    "gh ssh-key",
)
# Group names alone print help; the shell guard passes a group with a command it passes, the bypass guard one whose
# every command it passes, as before the shared table (follow-up of 2026-12-27).
GH_GROUPS_PASSING_BOTH = ("gh ruleset", "gh search")
GH_GROUPS_PASSING_SHELL_ONLY = ("gh pr", "gh repo", "gh auth", "gh run", "gh workflow")
ROUTINE_WRITES_THAT_ASK = (
    "sudo -u other gh pr ready 5",
    "sudo -E gh pr ready 5",
    "sudo -H gh pr close 5 -c done",
    "doas gh pr reopen 5",
    "GH_EDITOR=vim gh pr comment 5 -e",
    "export EDITOR=vim; gh pr comment 5 -e",
    "VISUAL=vim gh pr comment 5 -e",
    "GH_BROWSER=open gh pr ready 5",
    "GH_PAGER=less gh pr ready 5",
    "PATH=/elsewhere:$PATH gh pr ready 5",
    "DYLD_INSERT_LIBRARIES=x.dylib gh pr ready 5",
    "printf -v GH_BROWSER open; gh pr ready 5",
    "GIT_SSH_COMMAND=ssh gh pr create -t t -b b",
    'gh pr close 5 -c "$(env)"',
    "gh pr close 5 -c `env`",
    "gh pr comment 5 -F <(env)",
    'gh pr comment 5 --body "$(cat f)"',
    'm=$(env); gh pr close 5 -c "$m"',
    'gh pr revert 5 -b "$(env)"',
    'gh pr create -t t --body "$(cat f)"',
    'gh pr edit 5 --body "$(cat f)"',
    'gh pr create -t t --body "$(env)"',
    'gh pr create -t "$(env)" -b x',
    "gh pr create -t t --body \"$(cat <<'EOF'\nuse `x` and $HOME\nEOF\n)\"",
    *LITERAL_TEXT_LINES_THAT_ASK,
    *READING_GAP_LINES_THAT_ASK,
    *UNLISTED_WRITER_LINES_THAT_ASK,
)
ROUTINE_WRITES_THAT_PASS = (
    "gh pr ready 5",
    "gh pr close 5 -c done",
    "gh pr comment 5 --body-file f",
    'gh pr comment 5 -b "$x"',
    "NO_COLOR=1 gh pr ready 5",
    "cd -P . && gh pr ready 5",
    "cd -- . && gh pr ready 5",
    "cd ~+ && gh pr ready 5",
    "git push && gh pr create -t t -b x",
    "git apply --check x.diff && gh pr ready 5",
    "sleep 30 && gh pr ready 5",
    "gh pr create -t t --body-file - <<'EOF'\nuse `x` and $HOME (a)\nEOF",
    *LITERAL_TEXT_LINES_THAT_PASS,
)
CREDENTIAL_SAFE_LINES = (
    "gh auth status",
    "gh auth status --json hosts",
    "gh auth status -ht",
    "gh config get git_protocol",
    "gh config list -h github.com",
)


def list_literal_text_lines_after_cd(folder: str) -> list[str]:
    """The two comments that asked after #196 (30-day replay, 2026-12-23), moved into a checkout the test makes."""
    return [
        f"cd {folder}; gh pr comment 25 --body \"$(cat <<'EOF'\n시험 하나(320px)를 고쳤습니다.\nEOF\n)\" 2>&1 | tail -1",
        f"cd {folder} && gh pr comment 32 --body \"$(cat <<'EOF'\n기준 가지에 변경(#31)이 먼저 합쳐졌습니다.\n\n둘 다 남겼습니다.\nEOF\n)\"",
    ]


def list_literal_text_cd_lines_that_ask(own: str, other: str) -> list[str]:
    """A `cd` the parser does not read as the shell does, into a folder that is not there, or into another owner's
    checkout (review of the code, 2026-12-23)."""
    comment = "gh pr comment 5 --body \"$(cat <<'EOF'\nfix\nEOF\n)\""

    return [
        f"cd {other} && {comment}",
        f"cd {own}/missing; {comment}",
        f"cd {own} {other} && {comment}",
        f"cd -- {own} && {comment}",
        f"cd ~- && {comment}",
        f"cd - && {comment}",
        f"cd {own} && cd .. && {comment}",
        f"{other} && {comment}",
        f"chdir {other} && {comment}",
    ]


def list_gh_commands(
    subcommands: Mapping[tuple[str, ...], Iterable[str]], builtins: Iterable[str]
) -> list[tuple[str, ...]]:
    """Every command path of gh's command table, groups left out, with the top-level commands that have no
    subcommands; `subcommands` is shell_command.GH_SUBCOMMANDS and `builtins` GH_BUILTIN_COMMANDS."""
    groups = {path[0] for path in subcommands}
    leaves = [
        (*group, name) for group, names in subcommands.items() for name in names if (*group, name) not in subcommands
    ]
    singles = [(name,) for name in builtins if name not in groups]

    return sorted([*leaves, *singles])


def expect_answer(command: tuple[str, ...]) -> str | None:
    """The shell guard's answer, "pass" or "ask", None for a command another check judges."""
    return _expect_guard_answer(command, _PASS_IN_SHELL_GUARD_ONLY)


def expect_bypass_answer(command: tuple[str, ...]) -> str | None:
    """The bypass guard's answer, "pass" or "ask", None for a command another check judges."""
    return _expect_guard_answer(command, _PASS_IN_BYPASS_GUARD_ONLY)


def _expect_guard_answer(command: tuple[str, ...], guard_only: frozenset[tuple[str, ...]]) -> str | None:
    if command in _JUDGED_ELSEWHERE:
        return None
    elif command in OWN_PULL_REQUEST_WRITES or command in _PASS_IN_BOTH_GUARDS or command in guard_only:
        return PASS_ANSWER
    else:
        return ASK_ANSWER


def write_line(command: tuple[str, ...]) -> str:
    return " ".join(["gh", *command, _OPERAND])
