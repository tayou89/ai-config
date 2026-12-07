"""Start one Codex run the user approved for work other than a review, after its reservation passes.

The run takes only the brief, its kind, its work type, and whether it searches the web: the folder
Codex works in is the one its reservation names, the sandbox is fixed, and the model and effort
come from the work type's row in `agent-usage` section 13, so the run cannot widen its own access
or resume another session (review of plan v1, 2026-12-06). It starts
the reservation through `outside-review/run-review.py`, which leaves Codex unstarted unless the
reservation on the brief's first line is this session's unused one of the same kind. Codex's final
message, the run's report, goes to a new file beside the brief and its progress to a log there.

Usage: python3 run-codex.py --brief <folder>/codex-brief-<topic>.md --kind implementation|research
           --work exact|standard|raised [--search]
The report goes to <folder>/codex-result-<topic>.md and Codex's progress to <folder>/codex-result-<topic>.log.
"""

import argparse
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Protocol

BRIEF_PREFIX = "codex-brief-"
RESULT_PREFIX = "codex-result-"
WORKSPACE_WRITE = "workspace-write"
RUN_LABEL = "Codex run"
RUN_OUTCOME = "Codex did not start"
SMALLER_MODEL = "gpt-6.1-sol"
_REVIEW_SCRIPT = Path(__file__).resolve().parent.parent / "outside-review" / "run-review.py"
_REVIEW_MODULE = "outside_review_run"


def load_review_runner() -> ModuleType:
    """The review runner, whose model, effort, file handling, and reservation start this run shares."""
    specification = importlib.util.spec_from_file_location(_REVIEW_MODULE, _REVIEW_SCRIPT)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[_REVIEW_MODULE] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {_REVIEW_SCRIPT}")


review = load_review_runner()
# The runner is loaded from its file, so its names reach this script untyped; these record the types they keep.
REFUSED_EXIT: int = review.REFUSED_EXIT
STRONGEST_MODEL: str = review.MODEL
MARKDOWN_SUFFIX: str = review.MARKDOWN_SUFFIX
LOG_SUFFIX: str = review.LOG_SUFFIX
SEARCH_OPTION: str = review.SEARCH_OPTION
IMPLEMENTATION_KIND: str = review.budget.KIND_IMPLEMENTATION
RESEARCH_KIND: str = review.budget.KIND_RESEARCH
WORK_KINDS = (IMPLEMENTATION_KIND, RESEARCH_KIND)
# Codex's model and effort per work type (agent-usage section 13): an exact edit already decided or a record count,
# other code changes, research, and code with many hidden edge cases, and a `standard` run started again after a verified failure.
WORK_SETTINGS = {
    "exact": (SMALLER_MODEL, "medium"),
    "standard": (STRONGEST_MODEL, "high"),
    "raised": (STRONGEST_MODEL, "xhigh"),
}


def build_command(brief_text: str, folder: Path, is_repository: bool, work: str, searches: bool) -> list[str]:
    model, effort = WORK_SETTINGS[work]
    settings = review.CodexSettings(model, effort, WORKSPACE_WRITE, searches)
    command: list[str] = review.build_command(brief_text, folder, is_repository, settings)

    return command


class FolderReservation(Protocol):
    """The part of the started reservation this run reads: the folder it was made for."""

    worktree: str


def make_reserved_command(brief_text: str, work: str, searches: bool, reservation: FolderReservation) -> list[str]:
    """The command for the folder the reservation names, the only one this run may work in."""
    folder = Path(reservation.worktree)

    check_run_folder(folder)
    return build_command(brief_text, folder, review.is_inside_repository(folder), work, searches)


def check_search(kind: str, searches: bool) -> None:
    if searches and kind != RESEARCH_KIND:
        raise ValueError(f"{SEARCH_OPTION} is for research runs only.")


def check_run_folder(folder: Path) -> None:
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"The folder the reservation names does not exist: {folder}")


def check_arguments(brief: Path, kind: str, searches: bool) -> None:
    review.check_brief_name(brief, BRIEF_PREFIX)
    review.check_brief_is_plain_file(brief)
    check_search(kind, searches)


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start one approved Codex run on its reservation.", allow_abbrev=False)

    parser.add_argument("--brief", required=True, type=Path, help="the brief, codex-brief-<topic>.md")
    parser.add_argument("--kind", required=True, choices=WORK_KINDS, help="the kind its reservation was made for")
    parser.add_argument("--work", required=True, choices=tuple(WORK_SETTINGS), help="its row in the work-type table, or raised for a standard run started again after a verified failure")
    parser.add_argument(SEARCH_OPTION, action="store_true", help="let a research run search the web")
    return parser.parse_args(argv)


def run_work(brief: Path, kind: str, work: str, searches: bool) -> int:
    brief_text = brief.read_text(encoding=review.ENCODING)

    topic = review.topic_of(brief, BRIEF_PREFIX)
    answer = f"{RESULT_PREFIX}{topic}{MARKDOWN_SUFFIX}"
    log = f"{RESULT_PREFIX}{topic}{LOG_SUFFIX}"

    review.check_brief_text(brief_text)
    exit_code: int = review.run_on_reservation(
        brief_text,
        kind,
        review.RunFiles(brief.parent, answer, log, RUN_LABEL),
        lambda reservation: make_reserved_command(brief_text, work, searches, reservation),
    )

    return exit_code


def main(argv: list[str]) -> int:
    arguments = parse_arguments(argv)

    try:
        check_arguments(arguments.brief, arguments.kind, arguments.search)
        return run_work(arguments.brief, arguments.kind, arguments.work, arguments.search)
    except (review.budget.RunRefusal, OSError, ValueError) as error:
        print(f"run-codex: {review.describe_failure(error, RUN_OUTCOME)}", file=sys.stderr)
        return REFUSED_EXIT


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
