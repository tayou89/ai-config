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
from collections import Counter
from collections.abc import Callable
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
    then adds nothing.
    """

    first_before: str
    own_writes: tuple[RecordedWrite, ...]
    working_tree: str
    unexplained_steps: frozenset[int] = frozenset()
    commit_points: tuple[CommitPoint, ...] = ()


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


_Opcode = tuple[str, int, int, int, int]
_Block = tuple[int, int, int]
_Stretch = tuple[int, int, int, int]


def build_own_content(base: str, history: FileHistory) -> OwnCommitContent:
    """Return base plus this session's changes that are still in the working tree.

    Each base line is tied to the weave record it is, so a removal is taken
    from the line this session removed even where other lines have the same
    text. Own lines that replace, or sit inside, lines another session has
    not committed cannot be committed apart from them, and neither can an own
    removal whose replacement another session has since changed; they come
    back in `entangled`. An own removal of a base line that another session
    has since written again in its place comes back in `contested`, since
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
    weave, versions = _build_weave(history)
    base_versions = _find_base_versions(base_lines, versions)
    readings = [_link_base_lines(base_lines, weave, version) for version in base_versions]
    renders = [_render_lines(base_lines, weave, links) for links in readings]
    lines = renders[0]
    ambiguous = next((_list_line_changes(lines, other) for other in renders[1:] if other != lines), [])
    entangled = next(
        filter(None, (_find_entangled(weave, {id(weave[index]) for index in links.values()}) for links in readings)),
        [],
    )
    hidden = next(filter(None, (_find_hidden_removals(weave, set(links.values())) for links in readings)), [])
    base_record_ids = _find_base_record_ids(base_lines, base_versions[0])
    unproven = _find_unproven_changes(base_lines, first_lines, lines, working_lines, weave, base_record_ids)

    return OwnCommitContent("".join(lines), tuple(entangled), (*ambiguous, *hidden, *unproven))


def _find_base_versions(base: list[str], versions: list[list[_LineRecord]]) -> list[list[_LineRecord]]:
    """The recorded versions with the text of base, oldest first, or the version before the first write if none."""
    matching = [version for version in versions if [record.text for record in version] == base]

    return matching or versions[:1]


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
    the same text as the others' lines.
    """
    written_since = Counter(record.text for record in weave if record.origin != LineOrigin.EARLIER)
    added_earlier = _count_added_earlier(weave, base, base_record_ids)
    removed_earlier = Counter(base) - Counter(first_before) - written_since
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


def list_foreign_lines(base: str, staged: str, own: str) -> list[ForeignLine]:
    """List staged changes that the own content does not have, numbered as in base and staged.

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
    own_added, own_removed = _count_changes(base, own)
    base_lines = base.splitlines(keepends=True)
    staged_lines = staged.splitlines(keepends=True)
    find_opcodes = _diff_patience_opcodes if own == base else _diff_opcodes
    foreign: list[ForeignLine] = []

    for tag, i1, i2, j1, j2 in find_opcodes(base_lines, staged_lines):
        if tag != _EQUAL_TAG:
            foreign.extend(_take_foreign(ChangeKind.REMOVED, base_lines, i1, i2, own_removed))
            foreign.extend(_take_foreign(ChangeKind.ADDED, staged_lines, j1, j2, own_added))
    return foreign


def _build_weave(history: FileHistory) -> tuple[list[_LineRecord], list[list[_LineRecord]]]:
    """Every line the history shows, in file order, and the records each recorded version of the file holds."""
    first_lines = history.first_before.splitlines(keepends=True)
    weave = [_LineRecord(line, LineOrigin.EARLIER, position=index) for index, line in enumerate(first_lines)]
    versions = [list(weave)]
    current = history.first_before
    final_step = len(history.own_writes) + 1

    for step, write in enumerate(history.own_writes, start=1):
        weave, current = _apply_commit_points(weave, versions, current, history, step)
        if write.before != current:
            weave = _apply_gap(weave, write.before, -step, step in history.unexplained_steps)
            versions.append(_list_live(weave))
        weave, inserted, deleted = _apply_version(weave, write.after, LineOrigin.OWN, step)
        versions.append(_list_live(weave))
        if write.contested:
            _mark_contested(inserted, deleted)
        current = write.after
    weave, current = _apply_commit_points(weave, versions, current, history, final_step)
    if history.working_tree != current:
        weave = _apply_gap(weave, history.working_tree, final_step, final_step in history.unexplained_steps)
        versions.append(_list_live(weave))
    return weave, versions


def _apply_commit_points(
    weave: list[_LineRecord],
    versions: list[list[_LineRecord]],
    current: str,
    history: FileHistory,
    step: int,
) -> tuple[list[_LineRecord], str]:
    """Add the versions the commits before own write `step` made, each after the file as it was then.

    The file then splits the gap before that write; its lines get a group
    number of their own, below every step, so they never read as written
    together with the gap's. Returns the weave and the content it now holds.
    """
    for index, point in enumerate(history.commit_points):
        if point.after_writes == step - 1:
            if point.file_then != current:
                group = -(len(history.own_writes) + 2 + index)

                weave = _apply_gap(weave, point.file_then, group, False)
                versions.append(_list_live(weave))
                current = point.file_then
            versions.extend(_find_committed_versions(point, weave, versions))
    return weave, current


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
    applied, inserted, deleted = _apply_version(weave, text, LineOrigin.OTHER, step)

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

    for (base_start, weave_start), (base_end, weave_end) in zip(bounds, bounds[1:]):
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
    rendered: list[tuple[str, _LineRecord | None]] = []
    cursor = 0

    for index, line in enumerate(base):
        link = links.get(index)

        if link is None:
            rendered.append((line, None))
        else:
            rendered.extend((record.text, record) for record in _list_new_own_records(weave[cursor:link]))
            if weave[link].deleted_by != LineOrigin.OWN:
                rendered.append((line, weave[link]))
            cursor = link + 1
    rendered.extend((record.text, record) for record in _list_new_own_records(weave[cursor:]))
    return rendered


def _list_new_own_records(records: list[_LineRecord]) -> list[_LineRecord]:
    return [record for record in records if _is_live_own(record)]


def _find_entangled(weave: list[_LineRecord], committed: set[int]) -> list[str]:
    """New own lines that replace another session's uncommitted line or split lines it wrote in one go, and own
    removals of base lines whose replacement another session has since removed.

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
        is_orphaned_removal = record.deleted_by == LineOrigin.OWN and id(record) in committed and _is_orphaned(record)

        if is_tangled_addition or is_orphaned_removal:
            entangled.append(record.text)
    return entangled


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
    matcher = difflib.SequenceMatcher(
        None, old[prefix : len(old) - suffix], new[prefix : len(new) - suffix], autojunk=False
    )
    middle = [
        (tag, i1 + prefix, i2 + prefix, j1 + prefix, j2 + prefix) for tag, i1, i2, j1, j2 in matcher.get_opcodes()
    ]
    head: list[_Opcode] = [(_EQUAL_TAG, 0, prefix, 0, prefix)] if prefix else []
    tail: list[_Opcode] = [(_EQUAL_TAG, len(old) - suffix, len(old), len(new) - suffix, len(new))] if suffix else []

    return head + middle + tail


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
