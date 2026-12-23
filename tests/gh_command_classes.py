"""What the shell guard and the bypass guard may do with each command of gh 2.107.0, shared by their tests.

Each command is judged with one operand in a folder whose remotes all belong to the signed-in github.com account. The
pull-request writes pass in both guards (decisions 2026-12-06 and 2026-12-22); the commands that only read, or change
only this computer, may pass or ask, since each guard keeps its own list of them; the merge check and the workflow judge
decide `pr merge` and `run rerun`; every other command asks in both guards, and so does each line that prints a
stored credential.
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
_JUDGED_ELSEWHERE = frozenset({("pr", "merge"), ("run", "rerun")})
_READS_OR_LOCAL = frozenset(
    {
        ("accessibility",),
        ("actions",),
        ("agent-task", "list"),
        ("agent-task", "view"),
        ("alias", "delete"),
        ("alias", "list"),
        ("alias", "ls"),
        ("alias", "set"),
        ("api",),
        ("attestation", "download"),
        ("attestation", "trusted-root"),
        ("attestation", "verify"),
        ("auth", "status"),
        ("browse",),
        ("cache", "list"),
        ("cache", "ls"),
        ("codespace", "list"),
        ("codespace", "logs"),
        ("codespace", "ls"),
        ("codespace", "view"),
        ("completion",),
        ("credits",),
        ("config", "get"),
        ("config", "list"),
        ("config", "ls"),
        ("discussion", "list"),
        ("discussion", "ls"),
        ("discussion", "view"),
        ("event", "subscription", "list"),
        ("event", "subscription", "ls"),
        ("event", "subscription", "view"),
        ("extension", "browse"),
        ("extension", "list"),
        ("extension", "ls"),
        ("extension", "search"),
        ("gist", "clone"),
        ("gist", "list"),
        ("gist", "ls"),
        ("gist", "view"),
        ("gpg-key", "list"),
        ("gpg-key", "ls"),
        ("help",),
        ("issue", "artifact", "download"),
        ("issue", "artifact", "list"),
        ("issue", "artifact", "ls"),
        ("issue", "artifact", "view"),
        ("issue", "list"),
        ("issue", "ls"),
        ("issue", "status"),
        ("issue", "view"),
        ("label", "list"),
        ("label", "ls"),
        ("licenses",),
        ("org", "list"),
        ("org", "ls"),
        ("pr", "checkout"),
        ("pr", "checks"),
        ("pr", "co"),
        ("pr", "diff"),
        ("pr", "list"),
        ("pr", "ls"),
        ("pr", "status"),
        ("pr", "view"),
        ("project", "field-list"),
        ("project", "item-list"),
        ("project", "list"),
        ("project", "ls"),
        ("project", "view"),
        ("release", "download"),
        ("release", "list"),
        ("release", "ls"),
        ("release", "verify"),
        ("release", "verify-asset"),
        ("release", "view"),
        ("repo", "autolink", "list"),
        ("repo", "autolink", "ls"),
        ("repo", "autolink", "view"),
        ("repo", "clone"),
        ("repo", "deploy-key", "list"),
        ("repo", "deploy-key", "ls"),
        ("repo", "gitignore", "list"),
        ("repo", "gitignore", "ls"),
        ("repo", "gitignore", "view"),
        ("repo", "license", "list"),
        ("repo", "license", "ls"),
        ("repo", "license", "view"),
        ("repo", "list"),
        ("repo", "ls"),
        ("repo", "read-dir"),
        ("repo", "read-file"),
        ("repo", "set-default"),
        ("repo", "view"),
        ("ruleset", "check"),
        ("ruleset", "list"),
        ("ruleset", "ls"),
        ("ruleset", "view"),
        ("run", "download"),
        ("run", "list"),
        ("run", "ls"),
        ("run", "view"),
        ("run", "watch"),
        ("search", "code"),
        ("search", "commits"),
        ("search", "issues"),
        ("search", "prs"),
        ("search", "repos"),
        ("secret", "list"),
        ("secret", "ls"),
        ("skill", "list"),
        ("skill", "ls"),
        ("skill", "preview"),
        ("skill", "search"),
        ("skill", "show"),
        ("ssh-key", "list"),
        ("ssh-key", "ls"),
        ("status",),
        ("variable", "get"),
        ("variable", "list"),
        ("variable", "ls"),
        ("version",),
        ("workflow", "list"),
        ("workflow", "ls"),
        ("workflow", "view"),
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
    *LITERAL_TEXT_LINES_THAT_ASK,
    *READING_GAP_LINES_THAT_ASK,
)
ROUTINE_WRITES_THAT_PASS = (
    "gh pr ready 5",
    "gh pr close 5 -c done",
    "gh pr comment 5 --body-file f",
    'gh pr comment 5 -b "$x"',
    "NO_COLOR=1 gh pr ready 5",
    'gh pr create -t t --body "$(cat f)"',
    'gh pr edit 5 --body "$(cat f)"',
    "cd -P . && gh pr ready 5",
    "cd -- . && gh pr ready 5",
    "cd ~+ && gh pr ready 5",
    "..; gh pr ready 5",
    *LITERAL_TEXT_LINES_THAT_PASS,
)
# Commands that change only this computer, which the shell guard passes and the bypass guard asks about.
_LOCAL_CHANGES = frozenset(
    {
        ("alias", "delete"),
        ("alias", "set"),
        ("gist", "clone"),
        ("pr", "checkout"),
        ("pr", "co"),
        ("repo", "clone"),
        ("repo", "set-default"),
    }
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
    """ "pass" or "ask" for a command whose answer the guards share, None for one each guard may answer its own way."""
    if command in OWN_PULL_REQUEST_WRITES:
        return PASS_ANSWER
    elif command in _READS_OR_LOCAL or command in _JUDGED_ELSEWHERE:
        return None
    else:
        return ASK_ANSWER


def expect_bypass_answer(command: tuple[str, ...]) -> str | None:
    """The bypass guard's answer: as `expect_answer`, and it asks about changes to this computer as well."""
    return ASK_ANSWER if command in _LOCAL_CHANGES else expect_answer(command)


def write_line(command: tuple[str, ...]) -> str:
    return " ".join(["gh", *command, _OPERAND])
