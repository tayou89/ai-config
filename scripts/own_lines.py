"""Keep only the line changes a session made itself, judged from its write record.

For each write the session made to a file, the record holds the content just
before and just after it. Whatever changed between two of those writes, or
after the last one, came from elsewhere: another session, another tool, or a
person. Lines are followed through that chain the way blame does, instead of
being replayed with a three-way merge, because a three-way merge conflicts
whenever another session appends right next to this session's append, the
usual case in a shared log.

A write whose snapshots may also hold another session's change is
contested: none of its changes is counted as this session's, and those the
commit would leave out are returned so the caller asks instead of guessing.
So is a change between writes that no other session's record explains,
since it may be this session's line rewritten outside the record.
A commit of this session's lines leaves base matching none of the recorded
contents when another session's lines stayed out of it, so the commits
found in the history are replayed onto the weave: a base one of them made
is then known line by line instead of matched by text, where blank lines
and common headings tie to the wrong session's lines.
The record types are named apart from the earlier format's (OwnWrite,
OwnContent), so a process that loads an older copy of a sibling module
fails on import instead of reading the new records with the old meaning.
"""

from __future__ import annotations

import bisect
import difflib
import itertools
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from enum import Enum

_EQUAL_TAG = "equal"
_REPLACE_TAG = "replace"
_DELETE_TAG = "delete"
_INSERT_TAG = "insert"
_DELETE_TAGS = frozenset({_DELETE_TAG, _REPLACE_TAG})
_INSERT_TAGS = frozenset({_INSERT_TAG, _REPLACE_TAG})
# Bazaar's patiencediff stops splitting at the same depth; it keeps the counting of lines linear in the stretch
# even when each split leaves one more line unique.
_MAX_ANCHOR_DEPTH = 10
_NO_PAIR = -1
# A Mersenne prime keeps window hashes of long files apart; a clash is caught by comparing the lines themselves.
_HASH_MODULUS = (1 << 61) - 1
_HASH_BASE = 1_000_003
# Below this much work SequenceMatcher matches a stretch sooner than window hashes do; above it, a stretch of unique
# lines every other one of which changed took it 29 seconds at 400 KB (code review, 2026-12-23).
_DIFFLIB_WORK_LIMIT = 1_000_000


class LineOrigin(str, Enum):
    EARLIER = "earlier"
    OWN = "own"
    OTHER = "other"


class ChangeKind(str, Enum):
    ADDED = "+"
    REMOVED = "-"


@dataclass(frozen=True)
class RecordedWrite:
    before: str
    after: str
    contested: bool


@dataclass(frozen=True)
class CommitPoint:
    """A commit of the file made between the session's writes, with the file as it was when it was made.

    `after_writes` counts the session's writes that ended before it, and
    other sessions' recorded writes lead from the last of them through
    `file_then` to the next, so what changed around it is others' work.
    """

    after_writes: int
    file_then: str
    base: str
    committed: str


@dataclass(frozen=True)
class FileHistory:
    """A session's writes to one file, and the file now.

    `unexplained_steps` holds the gaps in the chain of writes that no other
    session's record leads through: the step of the own write a gap comes
    before, or one past the last write for what changed since it. Their
    changes may be this session's own lines rewritten outside the record, by
    a project hook say, so they are asked about instead of left out.
    `commit_points` holds the commits of the file within the history, in
    order; one whose content is not its parent plus this session's lines of
    then adds nothing. `is_earlier_known` says whether what changed the
    file before the first write is surely other sessions' work, which is
    then left out of the commit; when the record cannot show that, those
    changes are asked about.
    """

    first_before: str
    own_writes: tuple[RecordedWrite, ...]
    working_tree: str
    unexplained_steps: frozenset[int] = frozenset()
    commit_points: tuple[CommitPoint, ...] = ()
    is_earlier_known: bool = True


@dataclass(frozen=True)
class ContestedLine:
    """A change that may be this session's, left out of the commit: an added line, or a removal kept undone."""

    kind: ChangeKind
    text: str


@dataclass(frozen=True)
class OwnCommitContent:
    text: str
    entangled: tuple[str, ...]
    contested: tuple[ContestedLine, ...]
    unsure: tuple[ContestedLine, ...] = ()


@dataclass(frozen=True)
class ForeignLine:
    kind: ChangeKind
    line_number: int
    text: str


@dataclass
class _LineRecord:
    text: str
    origin: LineOrigin
    deleted_by: LineOrigin | None = None
    replaced: tuple[_LineRecord, ...] = ()
    replaced_by: tuple[_LineRecord, ...] = ()
    step: int = 0
    position: int = 0
    contested: bool = False
    kept_equals: tuple[_LineRecord, ...] = ()


_Opcode = tuple[str, int, int, int, int]
_Block = tuple[int, int, int]
_Stretch = tuple[int, int, int, int]
_BoundedStretch = tuple[_Stretch, int]


@dataclass(frozen=True)
class _KeptRun:
    """Lines of one text a step kept with no other kept line between them: where the run starts and ends among the
    step's lines, and its own lines."""

    start: int
    end: int
    text: str
    own_records: tuple[_LineRecord, ...]


def build_own_content(base: str, history: FileHistory) -> OwnCommitContent:
    """Return base plus this session's changes that are still in the working tree.

    Each base line is tied to the weave record it is, so a removal is taken
    from the line this session removed even where other lines have the same
    text. Own lines that replace, or sit inside, lines another session has
    not committed cannot be committed apart from them, and neither can an own
    removal whose replacement another session has since changed; they come
    back in `entangled`, and so do own lines that may be another session's
    line a write moved or the diff paired the wrong way, and own removals
    of base lines that may be another session's removal; those changes also
    come back in `unsure` for the commit dialog to list. An own removal of a
    base line that another session has since written again in its place
    comes back in `contested`, since
    that line may be the removed one put back. When base has the text of
    several recorded versions, which of them base is cannot be told: if
    their records give different results, the lines they disagree on come
    back in `contested`, and if not, tangled lines and hidden removals are
    looked for in each of them. The result is then checked against base and
    the working tree: a change
    between base and it that no own write made, or a change it leaves out
    that a contested write made or no write explains, comes back in
    `contested` too. Either way the caller stops and asks.
    """
    base_lines = base.splitlines(keepends=True)
    first_lines = history.first_before.splitlines(keepends=True)
    working_lines = history.working_tree.splitlines(keepends=True)
    weave, versions, settled = _build_weave(history)
    base_versions = _find_base_versions(base_lines, versions)
    readings = [_link_base_lines(base_lines, weave, version) for version in base_versions]
    renders = [_render_lines(base_lines, weave, links) for links in readings]
    lines = renders[0]
    ambiguous = next((_list_line_changes(lines, other) for other in renders[1:] if other != lines), [])
    committed = [{id(weave[index]) for index in links.values()} for links in readings]
    unsure = [_find_unsure_changes(weave, ids, ids | settled) for ids in committed]
    entangled = next(filter(None, (_find_entangled(weave, *found) for found in zip(committed, unsure))), [])
    hidden = next(filter(None, (_find_hidden_removals(weave, set(links.values())) for links in readings)), [])
    base_record_ids = _find_base_record_ids(base_lines, base_versions[0])
    unproven = _find_unproven_changes(
        base_lines,
        first_lines,
        lines,
        working_lines,
        weave,
        base_record_ids,
        history.is_earlier_known,
    )
    unsure_ids = set().union(*unsure)

    return OwnCommitContent(
        "".join(lines),
        tuple(entangled),
        (*ambiguous, *hidden, *unproven),
        tuple(_list_unsure_changes(weave, unsure_ids)),
    )


def _find_base_versions(base: list[str], versions: list[list[_LineRecord]]) -> list[list[_LineRecord]]:
    """The recorded versions with the text of base, oldest first, or the version before the first write if none.

    A version that holds the same records as an earlier one reads the same
    way, so it is left out: each commit point adds what it committed by
    every reading of its parent, and without this a history committing
    every few writes read the same versions again and again (2026-12-23:
    11 readings of one version after 10 commits).
    """
    distinct: dict[tuple[int, ...], list[_LineRecord]] = {}

    for version in versions:
        if _is_version_text(version, base):
            distinct.setdefault(tuple(map(id, version)), version)
    return list(distinct.values()) or versions[:1]


def _find_hidden_removals(weave: list[_LineRecord], linked: set[int]) -> list[ContestedLine]:
    """Own removals of base lines with a live line of others of the same text between the same kept base lines."""
    kept = [index for index in sorted(linked) if weave[index].deleted_by != LineOrigin.OWN]
    bounds = [-1, *kept, len(weave)]
    hidden: list[ContestedLine] = []

    for start, end in zip(bounds, bounds[1:]):
        stretch = weave[start + 1 : end]
        written_again = Counter(record.text for record in stretch if _is_live_other(record))

        hidden.extend(
            ContestedLine(ChangeKind.REMOVED, record.text)
            for index, record in enumerate(stretch, start=start + 1)
            if index in linked and record.deleted_by == LineOrigin.OWN and _take_count(written_again, record.text)
        )
    return hidden


def _find_unproven_changes(
    base: list[str],
    first_before: list[str],
    candidate: list[str],
    working_tree: list[str],
    weave: list[_LineRecord],
    base_record_ids: set[int] | None,
    is_earlier_known: bool,
) -> list[ContestedLine]:
    """Changes the candidate makes that no own write made, and changes it leaves out that are not surely others'.

    Line attribution can go wrong where lines share text, so its result is
    checked by what it contains rather than trusted. Base → candidate must be
    own changes, counted by text, because a diff may tell this session's
    move of a line as a move of another line with the same text. Candidate →
    working tree must be others' changes that are not contested, in order,
    so a line put in the wrong place is caught. What differs between base
    and the content before this session's first write is others' work from
    before it: lines from then that are still there but not in base are
    others' additions, and base lines gone by then are others' removals.
    Both are counted by text, never by a diff that could pair the wrong
    lines, and a removal does not count for the text of a line anyone wrote
    since, which may have been committed since and removed by anyone. When
    base is a recorded version, `base_record_ids` holds its records, and the
    additions are told by record instead, since base may hold own lines of
    the same text as the others' lines. When the record cannot show that
    the changes from then are others' (`is_earlier_known`), none of them
    counts as others', so each one left out is asked about.
    """
    written_since = Counter(record.text for record in weave if record.origin != LineOrigin.EARLIER)
    added_earlier = _count_added_earlier(weave, base, base_record_ids) if is_earlier_known else Counter[str]()
    removed_earlier = (Counter(base) - Counter(first_before) - written_since) if is_earlier_known else Counter[str]()
    own_added = Counter(
        record.text for record in weave if record.origin == LineOrigin.OWN and record.deleted_by is None
    )
    own_removed = Counter(record.text for record in weave if record.deleted_by == LineOrigin.OWN)
    contested_added = Counter(record.text for record in weave if record.contested and record.deleted_by is None)
    contested_removed = Counter(
        record.text for record in weave if record.contested and record.deleted_by == LineOrigin.OTHER
    )
    foreign_added = (
        Counter(
            record.text
            for record in weave
            if record.origin == LineOrigin.OTHER and record.deleted_by is None and not record.contested
        )
        + added_earlier
    )
    foreign_removed = (
        Counter(record.text for record in weave if record.deleted_by == LineOrigin.OTHER and not record.contested)
        + removed_earlier
    )
    unexplained_removed = Counter(base) - Counter(candidate) - own_removed
    unexplained_added = Counter(candidate) - Counter(base) - own_added
    left_out = _list_line_changes(candidate, working_tree)

    return [
        *(ContestedLine(ChangeKind.REMOVED, line) for line in base if _take_count(unexplained_removed, line)),
        *(ContestedLine(ChangeKind.ADDED, line) for line in candidate if _take_count(unexplained_added, line)),
        *(
            line
            for line in left_out
            if _take_count(contested_removed if line.kind == ChangeKind.REMOVED else contested_added, line.text)
            or not _take_count(foreign_removed if line.kind == ChangeKind.REMOVED else foreign_added, line.text)
        ),
    ]


def _find_base_record_ids(base: list[str], version: list[_LineRecord]) -> set[int] | None:
    """None when base is only matched by text, since then which record a line is may be wrong."""
    if [record.text for record in version] == base:
        return {id(record) for record in version}
    else:
        return None


def _count_added_earlier(
    weave: list[_LineRecord],
    base: list[str],
    base_record_ids: set[int] | None,
) -> Counter[str]:
    """Lines from before the first write that are still there but not in base: others' additions from then."""
    still_there = [record for record in weave if record.origin == LineOrigin.EARLIER and record.deleted_by is None]

    if base_record_ids is not None:
        return Counter(record.text for record in still_there if id(record) not in base_record_ids)
    else:
        return Counter(record.text for record in still_there) - Counter(base)


def _list_line_changes(old: list[str], new: list[str]) -> list[ContestedLine]:
    """The lines a diff from old to new removes and adds, in order, removals first within each change."""
    changes: list[ContestedLine] = []

    for tag, i1, i2, j1, j2 in _diff_opcodes(old, new):
        if tag != _EQUAL_TAG:
            changes.extend(ContestedLine(ChangeKind.REMOVED, line) for line in old[i1:i2])
            changes.extend(ContestedLine(ChangeKind.ADDED, line) for line in new[j1:j2])
    return changes


def _take_count(counts: Counter[str], text: str) -> bool:
    """Use up one occurrence of text from counts, saying whether there was one."""
    if counts[text] > 0:
        counts[text] -= 1
        return True
    else:
        return False


def make_base_content(base: str) -> OwnCommitContent:
    """The own content of a file this session has no stored write of: base, with nothing of its own."""
    return OwnCommitContent(base, (), ())


def list_foreign_lines(base: str, staged: str, own: OwnCommitContent) -> list[ForeignLine]:
    """List staged changes that the own content does not have, numbered as in base and staged.

    A change in own.unsure may be another session's, so it is listed as not
    the session's own and the commit dialog shows it (review of the plan,
    2026-12-23).

    When own is base, as for a file this session has no stored write of, no
    change is paired with an own one, so every line outside the diff's equal
    blocks is listed whichever copies it pairs, and the quick
    _diff_patience_opcodes keeps the commit dialog for a large file a tool
    rewrote inside the shell guard's limit (2026-12-23: two feedback files
    with 8,326 changed lines took difflib 35 seconds). Otherwise changes are
    paired with own changes of the same text, and which copy of a moved line
    a diff pairs decides what is listed, so the diff stays _diff_opcodes
    (reviews of the plan, 2026-12-23).
    """
    counted_added, counted_removed = _count_changes(base, own.text)
    own_added = counted_added - Counter(line.text for line in own.unsure if line.kind == ChangeKind.ADDED)
    own_removed = counted_removed - Counter(line.text for line in own.unsure if line.kind == ChangeKind.REMOVED)
    base_lines = base.splitlines(keepends=True)
    staged_lines = staged.splitlines(keepends=True)
    find_opcodes = _diff_patience_opcodes if own.text == base else _diff_opcodes
    foreign: list[ForeignLine] = []

    for tag, i1, i2, j1, j2 in find_opcodes(base_lines, staged_lines):
        if tag != _EQUAL_TAG:
            foreign.extend(_take_foreign(ChangeKind.REMOVED, base_lines, i1, i2, own_removed))
            foreign.extend(_take_foreign(ChangeKind.ADDED, staged_lines, j1, j2, own_added))
    return foreign


def _build_weave(history: FileHistory) -> tuple[list[_LineRecord], list[list[_LineRecord]], set[int]]:
    """Every line the history shows, in file order, the records each recorded version of the file holds, and the ids
    of the records a commit held (_apply_commit_points)."""
    first_lines = history.first_before.splitlines(keepends=True)
    weave = [_LineRecord(line, LineOrigin.EARLIER, position=index) for index, line in enumerate(first_lines)]
    versions = [list(weave)]
    current = history.first_before
    final_step = len(history.own_writes) + 1
    own_deleted: list[_LineRecord] = []
    settled: set[int] = set()

    for step, write in enumerate(history.own_writes, start=1):
        weave, current = _apply_commit_points(weave, versions, settled, current, history, step)
        if write.before != current:
            weave = _apply_gap(weave, write.before, -step, step in history.unexplained_steps)
            versions.append(_list_live(weave))
        weave, inserted, deleted = _apply_version(weave, write.after, LineOrigin.OWN, step)
        versions.append(_list_live(weave))
        own_deleted.extend(deleted)
        if write.contested:
            _mark_contested(inserted, deleted)
        current = write.after
    weave, current = _apply_commit_points(weave, versions, settled, current, history, final_step)
    if history.working_tree != current:
        weave = _apply_gap(weave, history.working_tree, final_step, final_step in history.unexplained_steps)
        versions.append(_list_live(weave))
    _link_own_deletions(weave, own_deleted)
    return weave, versions, settled


def _apply_commit_points(
    weave: list[_LineRecord],
    versions: list[list[_LineRecord]],
    settled: set[int],
    current: str,
    history: FileHistory,
    step: int,
) -> tuple[list[_LineRecord], str]:
    """Add the versions the commits before own write `step` made, each after the file as it was then.

    The file then splits the gap before that write; its lines get a group
    number of their own, below every step, so they never read as written
    together with the gap's. The records of the versions so far that hold
    the commit's parent, and of the versions it made, go into `settled`:
    they were committed then, so removing one and writing its text again
    later is the session's own work, never another session's uncommitted
    line moved. Only versions up to the commit count, since a later version
    of the same text may hold another session's line written back after it
    (code review, 2026-12-23). Returns the weave and the content it now holds.
    """
    for index, point in enumerate(history.commit_points):
        if point.after_writes == step - 1:
            if point.file_then != current:
                group = -(len(history.own_writes) + 2 + index)

                weave = _apply_gap(weave, point.file_then, group, False)
                versions.append(_list_live(weave))
                current = point.file_then
            parent_lines = point.base.splitlines(keepends=True)
            parents = [version for version in versions if _is_version_text(version, parent_lines)]
            committed = _find_committed_versions(point, weave, versions)

            settled.update(id(record) for version in (*parents, *committed) for record in version)
            versions.extend(committed)
    return weave, current


def _is_version_text(version: list[_LineRecord], lines: list[str]) -> bool:
    return len(version) == len(lines) and all(record.text == line for record, line in zip(version, lines))


def _find_committed_versions(
    point: CommitPoint,
    weave: list[_LineRecord],
    versions: list[list[_LineRecord]],
) -> list[list[_LineRecord]]:
    """The records the commit holds by each reading of its parent's content, for the readings whose every line is a
    record and whose text is what it committed; none when it committed anything else."""
    base_lines = point.base.splitlines(keepends=True)
    committed_lines = point.committed.splitlines(keepends=True)
    readings = [_link_base_lines(base_lines, weave, version) for version in _find_base_versions(base_lines, versions)]
    renders = [_render_records(base_lines, weave, links) for links in readings]

    return [
        [record for _, record in render if record is not None]
        for render in renders
        if all(record is not None for _, record in render) and [text for text, _ in render] == committed_lines
    ]


def _apply_gap(weave: list[_LineRecord], text: str, step: int, is_unexplained: bool) -> list[_LineRecord]:
    """Apply what changed between own writes as others' lines, marked contested when no record explains it."""
    live = _list_live(weave)
    applied, inserted, deleted = _apply_version(weave, text, LineOrigin.OTHER, step)

    _link_gap_deletions(live)
    if is_unexplained:
        _mark_contested(inserted, deleted)
    return applied


def _list_live(weave: list[_LineRecord]) -> list[_LineRecord]:
    return [record for record in weave if record.deleted_by is None]


def _apply_version(
    weave: list[_LineRecord],
    text: str,
    owner: LineOrigin,
    step: int,
) -> tuple[list[_LineRecord], list[_LineRecord], list[_LineRecord]]:
    """Diff the live lines against text; return the new weave and the records this step inserted and deleted.

    An own replacement links each removed record to the records that replace
    it, so a removal can be held back when its replacement is later changed.
    """
    live = _list_live(weave)
    new_lines = text.splitlines(keepends=True)
    inserts: dict[int, list[_LineRecord]] = {}
    deleted: list[_LineRecord] = []

    for tag, i1, i2, j1, j2 in _diff_opcodes([record.text for record in live], new_lines):
        replaced = tuple(live[i1:i2]) if owner == LineOrigin.OWN and tag in _DELETE_TAGS else ()
        new_records = (
            tuple(_LineRecord(new_lines[j], owner, None, replaced, (), step, j) for j in range(j1, j2))
            if tag in _INSERT_TAGS
            else ()
        )

        if tag in _DELETE_TAGS:
            for record in live[i1:i2]:
                record.deleted_by = owner
                record.replaced_by = new_records if owner == LineOrigin.OWN else ()
            deleted.extend(live[i1:i2])
        if tag in _INSERT_TAGS:
            inserts.setdefault(i2, []).extend(new_records)
    inserted = [record for group in inserts.values() for record in group]

    return _weave_inserts(weave, live, inserts), inserted, deleted


def _link_own_deletions(weave: list[_LineRecord], deleted: list[_LineRecord]) -> None:
    """Tie each line an own write deleted to every own line of the same text, which a diff could have deleted in its
    place: a write that moves a line, and two that cut and paste it, leave the same records as deleting one line and
    writing another (review of the plan, 2026-12-23)."""
    own_by_text = _group_by_text(record for record in weave if record.origin == LineOrigin.OWN)

    for record in deleted:
        record.kept_equals = own_by_text.get(record.text, ())


def _link_gap_deletions(live: list[_LineRecord]) -> None:
    """Tie each line another session's step deleted to the own lines of the same text it kept with no kept line of
    other text between them, which the diff could have deleted in its place.

    live is the step's lines before it, now marked with what it deleted.
    Deleting any line of such a run instead keeps the order of every line
    kept, so the records cannot tell which one went (review of the plan,
    2026-12-23: a function's last line took the place of another's when the
    lines between them went). A kept line of other text between them fixes
    the order, so other sessions' edits away from this session's lines ask
    nothing.
    """
    runs = _list_kept_runs(live)

    for index, run in enumerate(runs):
        if run.own_records:
            start = runs[index - 1].end + 1 if index > 0 else 0
            end = runs[index + 1].start if index + 1 < len(runs) else len(live)

            for record in live[start:end]:
                if record.deleted_by is not None and record.text == run.text:
                    record.kept_equals = run.own_records


def _list_kept_runs(live: list[_LineRecord]) -> list[_KeptRun]:
    """The runs of lines of one text that a step kept with no other kept line between them, in order."""
    kept = [(index, record) for index, record in enumerate(live) if record.deleted_by is None]
    runs: list[_KeptRun] = []

    for text, group in itertools.groupby(kept, key=lambda item: item[1].text):
        members = list(group)
        own = tuple(record for _, record in members if record.origin == LineOrigin.OWN)

        runs.append(_KeptRun(members[0][0], members[-1][0], text, own))
    return runs


def _group_by_text(records: Iterable[_LineRecord]) -> dict[str, tuple[_LineRecord, ...]]:
    groups: defaultdict[str, list[_LineRecord]] = defaultdict(list)

    for record in records:
        groups[record.text].append(record)
    return {text: tuple(group) for text, group in groups.items()}


def _weave_inserts(
    weave: list[_LineRecord],
    live: list[_LineRecord],
    inserts: dict[int, list[_LineRecord]],
) -> list[_LineRecord]:
    live_positions = {id(record): index for index, record in enumerate(live)}
    woven: list[_LineRecord] = []

    for record in weave:
        position = live_positions.get(id(record))

        if position is not None:
            woven.extend(inserts.get(position, []))
        woven.append(record)
    woven.extend(inserts.get(len(live), []))
    return woven


def _mark_contested(inserted: list[_LineRecord], deleted: list[_LineRecord]) -> None:
    """Take every change of a contested write away from this session, marked so it can be asked about."""
    for record in inserted:
        record.origin = LineOrigin.OTHER
        record.contested = True
    for record in deleted:
        record.deleted_by = LineOrigin.OTHER
        record.contested = True


def _link_base_lines(base: list[str], weave: list[_LineRecord], version: list[_LineRecord]) -> dict[int, int]:
    """Map base line indexes to the indexes of the weave records they are; a base line no record is stays out.

    `version` is a recorded version with the text of base, as it is before
    this session commits or after it commits part of its work, and base is
    its records one by one, never other lines with the same text. Otherwise
    it is the version before the first write: base is matched to it, and
    the lines committed since then by text, between the records their
    neighbours map to: first to lines of others that are still there, then
    to this session's lines, then to removed lines.
    """
    positions = {id(record): index for index, record in enumerate(weave)}
    links = {i: positions[id(version[j])] for i, j in _match_texts(base, [record.text for record in version])}

    for is_candidate in (_is_live_other, _is_live_own, _is_removed):
        _link_by_text(base, weave, links, is_candidate)
    return links


def _link_by_text(
    base: list[str],
    weave: list[_LineRecord],
    links: dict[int, int],
    is_candidate: Callable[[_LineRecord], bool],
) -> None:
    """Link base lines not yet linked to candidate records of the same text between their neighbours' records."""
    bounds = [(-1, -1), *sorted(links.items()), (len(base), len(weave))]
    gaps = [(start, end) for start, end in zip(bounds, bounds[1:]) if end[0] - start[0] > 1]

    for (base_start, weave_start), (base_end, weave_end) in gaps:
        candidates = [index for index in range(weave_start + 1, weave_end) if is_candidate(weave[index])]
        pairs = _match_texts(base[base_start + 1 : base_end], [weave[index].text for index in candidates])

        links.update((base_start + 1 + i, candidates[j]) for i, j in pairs)


def _render_lines(base: list[str], weave: list[_LineRecord], links: dict[int, int]) -> list[str]:
    return [text for text, _ in _render_records(base, weave, links)]


def _render_records(
    base: list[str],
    weave: list[_LineRecord],
    links: dict[int, int],
) -> list[tuple[str, _LineRecord | None]]:
    """Base with this session's live changes applied in weave order, each line with the record it is.

    Every line base kept keeps base text; a base line that is no record
    stays, with None, ahead of the new own lines next to it.
    """
    own_positions = [index for index, record in enumerate(weave) if _is_live_own(record)]
    rendered: list[tuple[str, _LineRecord | None]] = []
    cursor = 0

    for index, line in enumerate(base):
        link = links.get(index)

        if link is None:
            rendered.append((line, None))
        else:
            rendered.extend(_list_new_own_records(weave, own_positions, cursor, link))
            if weave[link].deleted_by != LineOrigin.OWN:
                rendered.append((line, weave[link]))
            cursor = link + 1
    rendered.extend(_list_new_own_records(weave, own_positions, cursor, len(weave)))
    return rendered


def _list_new_own_records(
    weave: list[_LineRecord],
    own_positions: list[int],
    start: int,
    end: int,
) -> list[tuple[str, _LineRecord | None]]:
    """The live own records from start up to end, found among own_positions rather than by reading every record
    between them, since a render asks once per base line (2026-12-23: 2.9 million reads for 40 writes)."""
    first = bisect.bisect_left(own_positions, start)
    last = bisect.bisect_left(own_positions, end)

    return [(weave[index].text, weave[index]) for index in own_positions[first:last]]


def _find_entangled(weave: list[_LineRecord], committed: set[int], unsure: set[int]) -> list[str]:
    """New own lines that replace another session's uncommitted line or split lines it wrote in one go, own
    removals of base lines whose replacement another session has since removed, and the changes in `unsure`.

    `committed` holds the ids of the records that are base lines. An own line
    already in the base adds nothing to the commit, so what it replaced no
    longer matters, even a line that has since left the base.
    """
    others = [index for index, record in enumerate(weave) if _is_live_other(record)]
    entangled: list[str] = []

    for index, record in enumerate(weave):
        is_new_own = _is_live_own(record) and id(record) not in committed
        replaces_uncommitted = any(
            replaced.origin != LineOrigin.OWN and id(replaced) not in committed for replaced in record.replaced
        )
        is_tangled_addition = is_new_own and (replaces_uncommitted or _is_splitting(weave, others, index, committed))
        is_own_removal = record.deleted_by == LineOrigin.OWN and id(record) in committed
        is_orphaned_removal = is_own_removal and _is_orphaned(record)
        is_unsure_change = (is_new_own or is_own_removal) and id(record) in unsure

        if is_tangled_addition or is_orphaned_removal or is_unsure_change:
            entangled.append(record.text)
    return entangled


def _find_unsure_changes(weave: list[_LineRecord], committed: set[int], settled: set[int]) -> set[int]:
    """The ids of the own changes that may be another session's not in the base, which no commit may take unasked:
    own lines that may be its line, and own removals of base lines that may be its removal.

    Which of several equal lines a diff deletes is a guess (2026-12-23: own
    writes that moved one of them past a longer block committed another
    session's line). When a step deleted a line of others that no commit
    held, the own lines tied to it (_link_own_deletions and
    _link_gap_deletions) may be that line instead, so taking them for
    theirs asks rather than commits. An own line that may be theirs makes
    the lines tied to it so too, and the search goes on until nothing more
    is found. In the other direction, when another session deleted an own
    line tied to a base line an own write deleted, that deletion may have
    been of the base line, so the removal may be theirs (code review,
    2026-12-23: swapping two imports, then another session removing one,
    committed the removal unasked).
    """
    unsure: set[int] = set()
    seen: set[int] = set()
    pending = [
        record.kept_equals
        for record in weave
        if record.kept_equals and record.origin != LineOrigin.OWN and id(record) not in settled
    ]

    while pending:
        group = pending.pop()

        if id(group) not in seen:
            seen.add(id(group))
            for kept in group:
                if kept.origin == LineOrigin.OWN and id(kept) not in committed and id(kept) not in unsure:
                    unsure.add(id(kept))
                    pending.append(kept.kept_equals)
    for record in weave:
        is_own_removal = record.deleted_by == LineOrigin.OWN and id(record) in committed

        if is_own_removal and any(kept.deleted_by == LineOrigin.OTHER for kept in record.kept_equals):
            unsure.add(id(record))
    return unsure


def _list_unsure_changes(weave: list[_LineRecord], unsure: set[int]) -> list[ContestedLine]:
    """The changes in unsure, in file order: own lines still in the file, and own removals."""
    changes: list[ContestedLine] = []

    for record in filter(lambda record: id(record) in unsure, weave):
        if _is_live_own(record):
            changes.append(ContestedLine(ChangeKind.ADDED, record.text))
        elif record.deleted_by == LineOrigin.OWN:
            changes.append(ContestedLine(ChangeKind.REMOVED, record.text))
    return changes


def _is_live_other(record: _LineRecord) -> bool:
    return record.deleted_by is None and record.origin != LineOrigin.OWN


def _is_live_own(record: _LineRecord) -> bool:
    return record.deleted_by is None and record.origin == LineOrigin.OWN


def _is_removed(record: _LineRecord) -> bool:
    return record.deleted_by is not None


def _is_orphaned(removed: _LineRecord) -> bool:
    """Whether an own removal lost its replacement to another session, so committing it alone would halve an edit."""
    replacements = removed.replaced_by

    return any(replacement.deleted_by == LineOrigin.OTHER for replacement in replacements) and all(
        replacement.deleted_by is not None for replacement in replacements
    )


def _is_splitting(weave: list[_LineRecord], others: list[int], index: int, committed: set[int]) -> bool:
    """Whether the record at index sits between the nearest live lines of others, uncommitted and written together.

    `others` holds the indexes of the live records not written by this session, in weave order.
    """
    following = bisect.bisect_right(others, index)
    before = weave[others[following - 1]] if following > 0 else None
    after = weave[others[following]] if following < len(others) else None

    return (
        before is not None
        and after is not None
        and id(before) not in committed
        and id(after) not in committed
        and before.step == after.step
        and after.position == before.position + 1
    )


def _match_texts(left: list[str], right: list[str]) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []

    for tag, i1, i2, j1, _ in _diff_opcodes(left, right):
        if tag == _EQUAL_TAG:
            pairs.extend((i1 + offset, j1 + offset) for offset in range(i2 - i1))
    return pairs


def _count_changes(old: str, new: str) -> tuple[Counter[str], Counter[str]]:
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    added: Counter[str] = Counter()
    removed: Counter[str] = Counter()

    for tag, i1, i2, j1, j2 in _diff_opcodes(old_lines, new_lines):
        if tag != _EQUAL_TAG:
            removed.update(old_lines[i1:i2])
            added.update(new_lines[j1:j2])
    return added, removed


def _take_foreign(kind: ChangeKind, lines: list[str], start: int, end: int, own: Counter[str]) -> list[ForeignLine]:
    foreign: list[ForeignLine] = []

    for index in range(start, end):
        if own[lines[index]] > 0:
            own[lines[index]] -= 1
        else:
            foreign.append(ForeignLine(kind, index + 1, lines[index].rstrip("\n")))
    return foreign


def _diff_opcodes(old: list[str], new: list[str]) -> list[_Opcode]:
    """SequenceMatcher opcodes, matching only what lies between the common prefix and suffix."""
    limit = min(len(old), len(new))
    prefix = next((index for index in range(limit) if old[index] != new[index]), limit)
    suffix = next((index for index in range(limit - prefix) if old[-1 - index] != new[-1 - index]), limit - prefix)
    old_middle = old[prefix : len(old) - suffix]
    new_middle = new[prefix : len(new) - suffix]
    blocks = _find_difflib_blocks(old_middle, new_middle) if old_middle and new_middle else []
    middle = [
        (tag, i1 + prefix, i2 + prefix, j1 + prefix, j2 + prefix)
        for tag, i1, i2, j1, j2 in _make_opcodes(blocks, len(old_middle), len(new_middle))
    ]
    head: list[_Opcode] = [(_EQUAL_TAG, 0, prefix, 0, prefix)] if prefix else []
    tail: list[_Opcode] = [(_EQUAL_TAG, len(old) - suffix, len(old), len(new) - suffix, len(new))] if suffix else []

    return head + middle + tail


def _find_difflib_blocks(old: list[str], new: list[str]) -> list[_Block]:
    """The equal blocks SequenceMatcher(autojunk=False) finds, in order, without its closing empty block.

    SequenceMatcher takes the longest block of a stretch, the leftmost of
    equally long ones, then does the same on each side of it. To find that
    block it pairs every line with every copy of it on the other side, again
    for each smaller stretch, so a large file of repeated lines takes longer
    than a hook may run (2026-12-23: 400 records rewritten each, 15 seconds).
    Here a stretch of many such pairs finds the length of its longest block
    by comparing hashes of equally long windows of lines, then takes in one
    pass every block of that length that SequenceMatcher would take one by
    one, each the leftmost that fits after the last: none of them can lie
    between the stretch's start and the first, which is the leftmost. The
    stretches between and around them hold only shorter blocks and go
    through the same steps. Every block taken is compared line by line, so
    a hash clash only sends its stretch back to SequenceMatcher. Which lines
    pair is SequenceMatcher's own result, so whose line a line is does not
    depend on which way it was found.
    """
    numbers: dict[str, int] = {}
    old_numbers = [numbers.setdefault(line, len(numbers) + 1) for line in old]
    new_numbers = [numbers.setdefault(line, len(numbers) + 1) for line in new]
    hashes = _WindowHashes(old_numbers, new_numbers)
    blocks: list[_Block] = []
    pending: list[_BoundedStretch] = [((0, len(old), 0, len(new)), min(len(old), len(new)))]

    while pending:
        stretch, longest = pending.pop()
        found, parts = _match_stretch(hashes, stretch, longest)

        blocks.extend(found)
        pending.extend(parts)
    return _join_touching_blocks(sorted(blocks))


class _WindowHashes:
    """Two line sequences as numbers, with the hash of every prefix of each, so a window's hash takes two steps."""

    def __init__(self, old: list[int], new: list[int]) -> None:
        self.old = old
        self.new = new
        self._old_prefixes = _hash_prefixes(old)
        self._new_prefixes = _hash_prefixes(new)
        self._powers = list(_list_base_powers(max(len(old), len(new)) + 1))

    def list_old_windows(self, start: int, end: int, length: int) -> list[int]:
        return _hash_windows(self._old_prefixes, self._powers[length], start, end - length + 1, length)

    def list_new_windows(self, start: int, end: int, length: int) -> list[int]:
        return _hash_windows(self._new_prefixes, self._powers[length], start, end - length + 1, length)

    def is_matching(self, old_start: int, new_start: int, length: int) -> bool:
        return self.old[old_start : old_start + length] == self.new[new_start : new_start + length]


class _HashClashError(Exception):
    """Two different windows of lines had the same hash."""


def _hash_prefixes(numbers: list[int]) -> list[int]:
    prefixes = [0]

    for number in numbers:
        prefixes.append((prefixes[-1] * _HASH_BASE + number) % _HASH_MODULUS)
    return prefixes


def _list_base_powers(count: int) -> Iterator[int]:
    power = 1

    for _ in range(count):
        yield power
        power = power * _HASH_BASE % _HASH_MODULUS


def _hash_windows(prefixes: list[int], power: int, start: int, stop: int, length: int) -> list[int]:
    """The hashes of the windows of length lines that start from start up to stop."""
    return [(prefixes[index + length] - prefixes[index] * power) % _HASH_MODULUS for index in range(start, stop)]


def _match_stretch(
    hashes: _WindowHashes,
    stretch: _Stretch,
    longest: int,
) -> tuple[list[_Block], list[_BoundedStretch]]:
    """SequenceMatcher's blocks in the stretch, or its longest ones and the stretches left between and around them,
    each with a bound on its longest block; longest bounds the stretch's own."""
    if _estimate_difflib_work(hashes, stretch) <= _DIFFLIB_WORK_LIMIT:
        return _match_with_difflib(hashes, stretch), []
    else:
        try:
            return _match_longest_blocks(hashes, stretch, longest)
        except _HashClashError:
            return _match_with_difflib(hashes, stretch), []


def _estimate_difflib_work(hashes: _WindowHashes, stretch: _Stretch) -> int:
    """A bound on SequenceMatcher's work for the stretch: each search for a longest block reads every old line and
    every pair of equal lines, and it searches once for each block it finds, at most once per line of the shorter
    side."""
    old_start, old_end, new_start, new_end = stretch
    old_length = old_end - old_start
    new_length = new_end - new_start
    new_counts = Counter(hashes.new[new_start:new_end])
    pairs = sum(new_counts[number] for number in hashes.old[old_start:old_end])

    return (old_length + new_length + pairs) * (min(old_length, new_length) + 1)


def _match_with_difflib(hashes: _WindowHashes, stretch: _Stretch) -> list[_Block]:
    old_start, old_end, new_start, new_end = stretch
    matcher = difflib.SequenceMatcher(
        None,
        hashes.old[old_start:old_end],
        hashes.new[new_start:new_end],
        autojunk=False,
    )

    return [
        (old_start + old_index, new_start + new_index, size)
        for old_index, new_index, size in matcher.get_matching_blocks()
        if size
    ]


def _match_longest_blocks(
    hashes: _WindowHashes,
    stretch: _Stretch,
    longest: int,
) -> tuple[list[_Block], list[_BoundedStretch]]:
    """Every block of the stretch's longest length that SequenceMatcher takes, and the stretches it leaves."""
    old_start, old_end, new_start, new_end = stretch
    length = _find_longest_length(hashes, stretch, longest)
    places: defaultdict[int, list[int]] = defaultdict(list)
    blocks: list[_Block] = []
    gaps: list[_Stretch] = []
    old_from, new_from = old_start, new_start
    old_windows = hashes.list_old_windows(old_start, old_end, length) if length else []
    old_index = old_start

    for offset, value in enumerate(hashes.list_new_windows(new_start, new_end, length) if length else []):
        places[value].append(new_start + offset)
    while old_index < old_start + len(old_windows):
        window_places = places.get(old_windows[old_index - old_start], [])
        new_index = _find_first_place(hashes, window_places, old_index, new_from, length)

        if new_index is None:
            old_index += 1
        else:
            blocks.append((old_index, new_index, length))
            gaps.append((old_from, old_index, new_from, new_index))
            old_from, new_from = old_index + length, new_index + length
            old_index += length
    gaps.append((old_from, old_end, new_from, new_end))
    return blocks, [(gap, length - 1) for gap in gaps if _is_matchable_gap(gap) and length > 1]


def _find_first_place(
    hashes: _WindowHashes,
    places: list[int],
    old_index: int,
    new_from: int,
    length: int,
) -> int | None:
    """The first new place from new_from whose window has the old window's lines, checked line by line."""
    position = bisect.bisect_left(places, new_from)

    if position == len(places):
        return None
    elif hashes.is_matching(old_index, places[position], length):
        return places[position]
    else:
        raise _HashClashError


def _is_matchable_gap(stretch: _Stretch) -> bool:
    """Whether a stretch has lines on both sides, the only kind SequenceMatcher goes on to match."""
    old_start, old_end, new_start, new_end = stretch

    return old_start < old_end and new_start < new_end


def _find_longest_length(hashes: _WindowHashes, stretch: _Stretch, longest: int) -> int:
    """The length of the stretch's longest block: searched down from the bound longest in doubling steps, since a
    stretch left beside the blocks of a longer length mostly holds one nearly as long, then by halves."""
    old_start, old_end, new_start, new_end = stretch
    high = min(longest, old_end - old_start, new_end - new_start)
    low = high
    step = 1

    while low > 0 and not _has_common_window(hashes, stretch, low):
        high = low - 1
        low = max(high - step + 1, 0)
        step *= 2
    while low < high:
        middle = (low + high + 1) // 2

        if _has_common_window(hashes, stretch, middle):
            low = middle
        else:
            high = middle - 1
    return low


def _has_common_window(hashes: _WindowHashes, stretch: _Stretch, length: int) -> bool:
    old_start, old_end, new_start, new_end = stretch
    first_places: dict[int, int] = {}

    for offset, value in enumerate(hashes.list_new_windows(new_start, new_end, length)):
        first_places.setdefault(value, new_start + offset)
    for offset, value in enumerate(hashes.list_old_windows(old_start, old_end, length)):
        new_index = first_places.get(value)

        if new_index is not None:
            if hashes.is_matching(old_start + offset, new_index, length):
                return True
            else:
                raise _HashClashError
    return False


def _join_touching_blocks(blocks: list[_Block]) -> list[_Block]:
    """The blocks with each run of touching ones joined into one, as SequenceMatcher reports them."""
    joined: list[_Block] = []

    for old_index, new_index, size in blocks:
        last = joined[-1] if joined else None

        if last is not None and (last[0] + last[2], last[1] + last[2]) == (old_index, new_index):
            joined[-1] = (last[0], last[1], last[2] + size)
        else:
            joined.append((old_index, new_index, size))
    return joined


def _diff_patience_opcodes(old: list[str], new: list[str]) -> list[_Opcode]:
    """Opcodes from old to new in difflib's form, found quickly in large files of repeated lines.

    Each stretch, the whole files first, drops the lines it starts and ends
    with on both sides, then is split at lines that occur once on each side
    of it, keeping the longest run of them in the same order on both sides
    (patience diff, as `git diff --patience` and Bazaar's patiencediff do),
    up to _MAX_ANCHOR_DEPTH splits deep. SequenceMatcher matches only a
    stretch left with no such line, much as git falls back to its usual
    diff there. SequenceMatcher alone compares every copy of a repeated line
    with every other, so a file of thousands of records with a change in
    each took longer than a hook may run (2026-12-23: two feedback files
    with 8,326 changed lines, 35 seconds). Only list_foreign_lines uses it,
    and only where pairing decides nothing.
    """
    return _make_opcodes(_list_matching_blocks(old, new), len(old), len(new))


def _list_matching_blocks(old: list[str], new: list[str]) -> list[_Block]:
    """Equal blocks of old and new, in order, found with a stack rather than recursion, so a stretch split many
    times over never reaches Python's recursion limit."""
    blocks: list[_Block] = []
    pending: list[tuple[_Stretch, int]] = [((0, len(old), 0, len(new)), _MAX_ANCHOR_DEPTH)]

    while pending:
        stretch, depth = pending.pop()
        middle, edges = _trim_stretch(old, new, stretch)
        found, parts = _split_stretch(old, new, middle, depth) if _is_matchable(middle) else ([], [])

        blocks.extend([*edges, *found])
        pending.extend((part, depth - 1) for part in parts)
    return sorted(blocks)


def _trim_stretch(old: list[str], new: list[str], stretch: _Stretch) -> tuple[_Stretch, list[_Block]]:
    """The stretch without the lines it starts and ends with on both sides, and those lines as equal blocks."""
    old_start, old_end, new_start, new_end = stretch
    limit = min(old_end - old_start, new_end - new_start)
    prefix = next((offset for offset in range(limit) if old[old_start + offset] != new[new_start + offset]), limit)
    rest = limit - prefix
    suffix = next((offset for offset in range(rest) if old[old_end - 1 - offset] != new[new_end - 1 - offset]), rest)
    head = [(old_start, new_start, prefix)] if prefix else []
    tail = [(old_end - suffix, new_end - suffix, suffix)] if suffix else []

    return (old_start + prefix, old_end - suffix, new_start + prefix, new_end - suffix), [*head, *tail]


def _split_stretch(
    old: list[str],
    new: list[str],
    stretch: _Stretch,
    depth: int,
) -> tuple[list[_Block], list[_Stretch]]:
    """The anchors that split the stretch and the parts between them, or SequenceMatcher's blocks when it has none
    or the splits went _MAX_ANCHOR_DEPTH deep."""
    old_start, old_end, new_start, new_end = stretch
    anchors = _find_unique_anchors(old, new, stretch) if depth > 0 else []

    if anchors:
        starts = [(old_start, new_start), *((old_index + 1, new_index + 1) for old_index, new_index in anchors)]
        ends = [*anchors, (old_end, new_end)]
        parts = [(old_from, old_to, new_from, new_to) for (old_from, new_from), (old_to, new_to) in zip(starts, ends)]

        return [(old_index, new_index, 1) for old_index, new_index in anchors], parts
    else:
        matcher = difflib.SequenceMatcher(None, old[old_start:old_end], new[new_start:new_end], autojunk=False)
        blocks = [
            (old_start + old_index, new_start + new_index, size)
            for old_index, new_index, size in matcher.get_matching_blocks()
            if size
        ]

        return blocks, []


def _find_unique_anchors(old: list[str], new: list[str], stretch: _Stretch) -> list[tuple[int, int]]:
    """Pairs of lines that occur once on each side of the stretch, the longest chain of them in order on both."""
    old_start, old_end, new_start, new_end = stretch
    old_counts = Counter(old[old_start:old_end])
    new_counts = Counter(new[new_start:new_end])
    new_places = {
        new[index]: index
        for index in range(new_start, new_end)
        if new_counts[new[index]] == 1 and old_counts[new[index]] == 1
    }
    pairs = [(index, new_places[old[index]]) for index in range(old_start, old_end) if old[index] in new_places]

    return _find_longest_chain(pairs)


def _find_longest_chain(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The longest run of pairs, already in old order, whose new places also rise (patience sorting)."""
    tails: list[int] = []
    tail_positions: list[int] = []
    earlier = [_NO_PAIR] * len(pairs)

    for position, (_, new_index) in enumerate(pairs):
        slot = bisect.bisect_left(tails, new_index)

        tails[slot : slot + 1] = [new_index]
        tail_positions[slot : slot + 1] = [position]
        earlier[position] = tail_positions[slot - 1] if slot > 0 else _NO_PAIR
    return _trace_chain(pairs, earlier, tail_positions[-1] if tail_positions else _NO_PAIR)


def _trace_chain(pairs: list[tuple[int, int]], earlier: list[int], last: int) -> list[tuple[int, int]]:
    """The chain that ends at pair `last`, followed back through each pair's earlier one."""
    chain: list[tuple[int, int]] = []
    position = last

    while position != _NO_PAIR:
        chain.append(pairs[position])
        position = earlier[position]
    return chain[::-1]


def _make_opcodes(blocks: list[_Block], old_length: int, new_length: int) -> list[_Opcode]:
    """difflib's opcodes for these equal blocks, joining blocks that touch into one equal run."""
    opcodes: list[_Opcode] = []
    old_position = new_position = 0

    for old_index, new_index, size in [*blocks, (old_length, new_length, 0)]:
        tag = _find_change_tag(old_position < old_index, new_position < new_index)
        last = opcodes[-1] if opcodes else None
        is_touching = last is not None and last[0] == _EQUAL_TAG and (last[2], last[4]) == (old_index, new_index)

        if tag:
            opcodes.append((tag, old_position, old_index, new_position, new_index))
        if size:
            _add_equal_run(opcodes, (old_index, new_index, size), is_touching)
        old_position, new_position = old_index + size, new_index + size
    return opcodes


def _add_equal_run(opcodes: list[_Opcode], block: _Block, is_touching: bool) -> None:
    """Add the block as an equal run, or lengthen the equal run it touches."""
    old_index, new_index, size = block

    if is_touching:
        opcodes[-1] = (_EQUAL_TAG, opcodes[-1][1], old_index + size, opcodes[-1][3], new_index + size)
    else:
        opcodes.append((_EQUAL_TAG, old_index, old_index + size, new_index, new_index + size))


def _find_change_tag(is_removing: bool, is_adding: bool) -> str:
    if is_removing and is_adding:
        return _REPLACE_TAG
    elif is_removing:
        return _DELETE_TAG
    elif is_adding:
        return _INSERT_TAG
    else:
        return ""


def _is_matchable(stretch: _Stretch) -> bool:
    """Whether a trimmed stretch can still hold an equal line: lines on both sides, and more than one on a side,
    since one line against one line that differs never matches."""
    old_start, old_end, new_start, new_end = stretch
    old_span = old_end - old_start
    new_span = new_end - new_start

    return old_span > 0 and new_span > 0 and old_span + new_span > 2
