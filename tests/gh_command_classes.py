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
# Pull-request writes in the user's own repository that keep asking: run as another user, after a variable that names a
# program gh may run, or with a word holding a command's output, which gh would publish (check of the pull request,
# 2026-12-22), each beside the plain forms that pass.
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
)
ROUTINE_WRITES_THAT_PASS = (
    "gh pr ready 5",
    "gh pr close 5 -c done",
    "gh pr comment 5 --body-file f",
    'gh pr comment 5 -b "$x"',
    "NO_COLOR=1 gh pr ready 5",
    'gh pr create -t t --body "$(cat f)"',
    'gh pr edit 5 --body "$(cat f)"',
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
