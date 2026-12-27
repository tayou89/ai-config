#!/usr/bin/env python3
"""sync-shared-rules.py — generate every tool copy of the shared rules.

Usage:
    sync-shared-rules.py [--check]

shared-rules/ is the single source for both tools. Claude loads every file
in its rules directory in every session, while Codex reads one global
AGENTS.md without imports and caps the combined instruction size. So each
always-relevant rule becomes a file in Claude's rules/ and a section
embedded in codex/global-instructions.md, and each task-scoped rule becomes a Claude
skill and a Codex skill that load only when their task comes up.

A task-scoped rule's rarely needed procedures sit in a folder named after its
source file (shared-rules/sessions/ for sessions.md), and each Markdown file
there becomes a file in both skills' references/ folder, which the skill names,
since a compaction restores only the first 20,000 characters or so of a skill
(rule-writing "Size"). The generator owns those references/ folders: a copy
whose source is gone is stale, and is removed when the copies are written.

With --check, nothing is written; the script lists stale copies and exits 1.

Exit codes:
    0  copies are current (or were written)
    1  stale copies found with --check
    2  codex/global-instructions.md lacks a section for an always-loaded rule
    3  a file or folder in shared-rules/ or a file in rules/ is not registered in this script
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import NoReturn


ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "shared-rules"
CLAUDE_RULES_DIR = ROOT / "rules"
CLAUDE_SKILLS_DIR = ROOT / "skills"
CODEX_DIR = ROOT / "codex"
CODEX_SKILLS_DIR = CODEX_DIR / "skills"
AGENTS_PATH = CODEX_DIR / "global-instructions.md"
SCRIPT_PATH = "scripts/sync-shared-rules.py"

CLAUDE_SKILL_FRONTMATTER = "user-invocable: false\n"
SKILL_FILE_NAME = "SKILL.md"
REFERENCES_DIRECTORY_NAME = "references"
MARKDOWN_SUFFIX = ".md"
MARKDOWN_PATTERN = f"*{MARKDOWN_SUFFIX}"
IGNORED_FILE_NAMES = frozenset({".DS_Store"})
EVERY_NAME_PATTERN = "*"

# source file -> its section heading in codex/global-instructions.md
ALWAYS_RULES = {
    "skill-triggers.md": "## Skill Triggers",
    "work-principles.md": "## Core Work Principles",
    "collaboration-core.md": "## Core Collaboration Principles",
}

# source file -> (skill name, skill description)
SKILL_RULES = {
    "design.md": (
        "ux-design",
        "Apply screen and UX design principles to screen design, print and PDF document design, design review, UI copy, and design-tool work.",
    ),
    "decisions-and-collaboration.md": (
        "decisions-and-collaboration",
        "Present or compare alternatives in any answer, ask the user for decisions or facts, record decision status, run checkpoint reviews, choose the model and effort for a run you start, or handle design-tool comments.",
    ),
    "sessions.md": (
        "session-management",
        "Give each stage of work to a subagent as a main session or project master, and propose, start, message, run, and close other sessions, as a main session or for one, take on work outside your session's area, and choose the computer a session or its next stage runs on: areas, briefs, titles, handoffs, the bulletin, closing, and replacing the main session.",
    ),
    "planning.md": (
        "product-planning",
        "Apply planning and research principles to product planning, external research and source selection, vendor or tool selection, pricing and quota research, and early-launch criteria.",
    ),
    "reports.md": (
        "report-writing",
        "Write and shape reports, plans, reviews, decision documents, and any other document read later: prose principles, the first screen, current state only, short tables, plain words, an appendix, and the report check. Apply when writing or revising one, or keeping a notes folder and its index.",
    ),
    "rule-writing.md": (
        "rule-writing",
        "Decide where a rule, skill, hook, or memory goes and how to write it, keep always-loaded rules within budget, and change the shared configuration. Apply when recording a user correction or decision and before adding, changing, moving, or removing one, or changing a shared setting.",
    ),
}

EXIT_STALE = 1
EXIT_MISSING_SECTION = 2
EXIT_UNREGISTERED = 3


def fail(message: str, code: int) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(code)


def read_source(source_file: str) -> str:
    return (SOURCE_DIR / source_file).read_text(encoding="utf-8")


def make_generated_notice(source_file: str) -> str:
    return f"<!-- Generated from shared-rules/{source_file} by {SCRIPT_PATH} -->\n\n"


def build_skill(source_file: str, name: str, description: str, extra_frontmatter: str) -> str:
    return (
        f"---\nname: {name}\ndescription: {description}\n{extra_frontmatter}---\n\n"
        f"{make_generated_notice(source_file)}{read_source(source_file)}"
    )


def shift_headings(markdown: str) -> str:
    return "\n".join(f"#{line}" if line.startswith("#") else line for line in markdown.split("\n"))


def replace_section(agents: str, heading: str, source_file: str) -> str:
    start = agents.find(heading)
    if start == -1:
        fail(f"FAIL: {AGENTS_PATH.relative_to(ROOT)} has no '{heading}' section", EXIT_MISSING_SECTION)
    else:
        section = shift_headings(read_source(source_file))
        end = agents.find("\n## ", start + len(heading))
        if end == -1:
            return agents[:start] + section
        else:
            return agents[:start] + section + "\n" + agents[end + 1 :]


def build_agents() -> str:
    agents = AGENTS_PATH.read_text(encoding="utf-8")
    for source_file, heading in ALWAYS_RULES.items():
        agents = replace_section(agents, heading, source_file)
    return agents


def list_reference_sources(source_file: str) -> list[Path]:
    folder = SOURCE_DIR / Path(source_file).stem

    if folder.is_dir():
        return sorted(folder.glob(MARKDOWN_PATTERN))
    else:
        return []


def list_generated_skill_folders() -> list[Path]:
    return [
        skills_dir / name for name, _ in SKILL_RULES.values() for skills_dir in (CLAUDE_SKILLS_DIR, CODEX_SKILLS_DIR)
    ]


def expected_copies() -> dict[Path, str]:
    copies = {AGENTS_PATH: build_agents()}
    for source_file in ALWAYS_RULES:
        copies[CLAUDE_RULES_DIR / source_file] = make_generated_notice(source_file) + read_source(source_file)
    for source_file, (name, description) in SKILL_RULES.items():
        copies[CLAUDE_SKILLS_DIR / name / SKILL_FILE_NAME] = build_skill(
            source_file, name, description, CLAUDE_SKILL_FRONTMATTER
        )
        copies[CODEX_SKILLS_DIR / name / SKILL_FILE_NAME] = build_skill(source_file, name, description, "")
        for reference in list_reference_sources(source_file):
            reference_file = reference.relative_to(SOURCE_DIR).as_posix()
            content = make_generated_notice(reference_file) + read_source(reference_file)

            copies[CLAUDE_SKILLS_DIR / name / REFERENCES_DIRECTORY_NAME / reference.name] = content
            copies[CODEX_SKILLS_DIR / name / REFERENCES_DIRECTORY_NAME / reference.name] = content
    return copies


def is_ignored(path: Path) -> bool:
    """Finder writes .DS_Store into folders it shows, so it is no rule or stale copy; install.py skips it too."""
    return path.name in IGNORED_FILE_NAMES


def find_leftover_references(copies: dict[Path, str]) -> list[Path]:
    """Files in a generated skill's references/ folder that no source in shared-rules/ produces."""
    folders = [folder / REFERENCES_DIRECTORY_NAME for folder in list_generated_skill_folders()]

    return [
        path
        for folder in folders
        if folder.is_dir()
        for path in sorted(folder.rglob(EVERY_NAME_PATTERN))
        if path.is_file() and not is_ignored(path) and path not in copies
    ]


def find_unregistered_reference_sources() -> list[str]:
    stems = {Path(source_file).stem for source_file in SKILL_RULES}
    folders = sorted(path for path in SOURCE_DIR.iterdir() if path.is_dir())
    unregistered_folders = [str(folder.relative_to(ROOT)) for folder in folders if folder.name not in stems]
    unregistered_entries = [
        str(path.relative_to(ROOT))
        for folder in folders
        if folder.name in stems
        for path in sorted(folder.iterdir())
        if not is_ignored(path) and not (path.is_file() and path.suffix == MARKDOWN_SUFFIX)
    ]

    return unregistered_folders + unregistered_entries


def find_unregistered() -> list[str]:
    registered = set(ALWAYS_RULES) | set(SKILL_RULES)
    unregistered_sources = [
        str(path.relative_to(ROOT)) for path in sorted(SOURCE_DIR.glob(MARKDOWN_PATTERN)) if path.name not in registered
    ]
    unregistered_rules = [
        str(path.relative_to(ROOT))
        for path in sorted(CLAUDE_RULES_DIR.rglob(MARKDOWN_PATTERN))
        if path.relative_to(CLAUDE_RULES_DIR).as_posix() not in ALWAYS_RULES
    ]

    return unregistered_sources + find_unregistered_reference_sources() + unregistered_rules


def report_stale(stale: list[Path]) -> None:
    for path in stale:
        print(f"STALE: {path.relative_to(ROOT)}")
    if stale:
        sys.exit(EXIT_STALE)
    else:
        print("OK: generated copies match shared-rules/")


def remove_empty_reference_folders() -> None:
    for skill_folder in list_generated_skill_folders():
        references = skill_folder / REFERENCES_DIRECTORY_NAME
        folders = sorted((path for path in references.rglob(EVERY_NAME_PATTERN) if path.is_dir()), reverse=True)

        for folder in [*folders, references]:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()


def write_stale(copies: dict[Path, str], stale: list[Path], leftovers: list[Path]) -> None:
    if stale or leftovers:
        for path in stale:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(copies[path], encoding="utf-8")
            print(f"WROTE: {path.relative_to(ROOT)}")
        for path in leftovers:
            path.unlink()
            print(f"REMOVED: {path.relative_to(ROOT)}")
    else:
        print("OK: generated copies already match shared-rules/")
    remove_empty_reference_folders()


def sync(check_only: bool) -> None:
    copies = expected_copies()
    stale = [
        path
        for path, content in copies.items()
        if not path.exists() or path.read_text(encoding="utf-8") != content
    ]
    leftovers = find_leftover_references(copies)

    if check_only:
        report_stale(stale + leftovers)
    else:
        write_stale(copies, stale, leftovers)


def main(argv: list[str]) -> None:
    unregistered = find_unregistered()
    if unregistered:
        fail(f"FAIL: not registered in {SCRIPT_PATH}: {', '.join(unregistered)}", EXIT_UNREGISTERED)
    else:
        sync("--check" in argv)


if __name__ == "__main__":
    main(sys.argv[1:])
