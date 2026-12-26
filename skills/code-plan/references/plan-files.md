# Plan Files

How a plan file is laid out, how plans relate to each other, and what to update as they progress, for the `code-plan` skill. The skill's section named under each heading sets when it applies.

## Version template

Section 5 "Plan Format" lays out each version this way:

```markdown
## v{N} — {YYYY-MM-DD} | PENDING REVIEW
{revision only: ### Changes from v{N-1}\n- change list}

### Goal
What and why, concisely.

### Implementation Steps
1. Step-by-step plan with before/after diff blocks:

\`\`\`diff
# path/to/file.ts (L42-45)
- old code
+ new code
\`\`\`

### Architecture (if structural changes)
Module relationships, data flow, inheritance in ASCII diagrams. Skip for simple file edits.

### Files to Modify / Create
- `path/to/file.ts` — reason

### Test Approach
- How to verify
```

## Revisions

Section 4b "Plan Revision Minimization" and section 5 "Plan Format":

Acceptable revisions: user requirement change, externally-discovered constraint. Unacceptable: design omissions that section 4a should have caught (missed duplication, missed owner, missed alternative).

When a revision happens, in the new version's "Changes from v(N-1)" section, briefly state what v(N-1) missed and why. Then check whether the miss should become a permanent rule and, if so, record it at once as `collaboration-core` "Decisions and corrections" describes; one correction is enough.

**Revision rules**: Mark previous version as `SUPERSEDED`. New version must be **independent and complete** — don't reference previous versions ("same as v2"). Keep previous versions as history.

## Parent and child plans

Section 2 "Determine Plan File":

- **Parent-child structure**: Child plans live in a subfolder named after the parent's topic (parent filename without `plan-` prefix and `.md` suffix). When a plan first gains children, the parent stays where it is and its children go into that folder beside it (`plan-foo.md` with `foo/plan-bar.md`); grandchildren recurse (`foo/bar/plan-baz.md`). Standalone plans (no children) stay flat at `claude-plans/plan-xxx.md`.
- **Split rule**: If parent file exceeds ~30k tokens OR a task is conceptually separate, create a child plan following the structure above. Include `### Parent Plan` section with the parent's relative path (such as `../plan-foo.md`), version, task reference, prerequisites. Update parent's task entry with a cross-reference to the new file.

## Completion marking

Section 2 "Determine Plan File":

- **Completion marking**: When a plan's latest version's work is fully complete (all implementation steps committed, no follow-up scope remaining, no further versions expected), change the latest version's status line to `COMPLETED (<commit-hash>)` and keep the file's name and place: a plan is never renamed or moved once written, since renaming 16 plans broke 327 links in 42 notes, besides memory, pull requests, and other plans (2026-12-17). Earlier `.done.md` names stay. Active plans: `grep -r -m1 -H --include='plan-*.md' --exclude='*.done.md' '^## v[0-9]' claude-plans | grep -v '| COMPLETED'`.

## Commit groups

Section 10 "Commit Granularity":

Belong-together signals: a definition with its first consumer ("introduce X" with X actually used); a producer change with the contract tightening it enables; small follow-up cleanup that depends on a prior structural change. If splitting them leaves one commit reading as "why is Y still stale?", fold into one. Decide by topic, not by step count or LOC.

## Verification batching

Section 11 "Verification Batching":

Verification with high setup cost (live runtime, simulator startup, external service stubs, manual operator steps) should be **batched across plans that touch the same system or pattern**. Don't run the same expensive verification twice when one round can cover both.

Batch-together signals: shared external system, shared simulator/harness setup, shared operator-driven flow, same pattern being introduced across multiple plans (validation, retry, caching, etc.). Don't batch unrelated topics — a problem in one section blocks the whole batch.

When deferring verification, record in the plan **what other plans the verification will batch with** so the deferral isn't forgotten and individual plans don't get pushed without coverage.
