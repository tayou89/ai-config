# Plan Checks

Steps and records for the `code-plan` checks a plan goes through. The skill's section named under each heading sets when each applies.

## Earlier repairs

Section 4a "Pre-Plan Exhaustive Analysis", item 5:

5. **Earlier repairs**: For a plan that fixes a failure, state the failed expectation and record `Earlier repairs:` with each earlier repair of it found in the commits, plans, and notes, searched by behavior and mechanism rather than only by file name or commit type, with what each was meant to prevent and whether it was in place when the failure recurred, or `none found` with where you searched. When there are any, say what they left in place and why this plan reaches it, as the root-cause principle in the global instructions describes (user decisions, 2026-11-18 and 2026-11-20).

## Mock feasibility steps

Section 6 "Mock Feasibility Check" applies these when the plan changes generic signatures, interface contracts, callback signatures, or types used across multiple consumers/providers, and steps 2, 3, and 6 whenever a plan's code is tried in the project as evidence for the plan:

1. **Extract sample code's key signatures** — interface definitions, function signatures, generic declarations, call-site examples.
2. **Prepare a scratch copy of the project** (a temporary worktree or copy of the current commit, with its own configuration and dependencies), stubbing only consumers and providers that do not exist yet (or a TypeScript playground for `.ts` when the project has no code yet).
3. **Run the language's type checker and the project's full test suite** — `tsc --noEmit` for TypeScript, `mypy` for Python with type hints, `cargo check` for Rust, etc. — on the unchanged copy for a baseline, then apply the change and run the same commands again. Existing tests exercise signatures and behavior, also through subprocesses and fixtures that never name the changed code, so a search cannot pick the tests that matter: running only the new tests once missed three broken existing tests (2026-11-16). Focused runs may come first for quick feedback but never replace the full run; follow a narrower set only where the project's rules name one, and when the full run cannot finish, record the check as incomplete, not passed.
4. **Map variance positions** of every generic parameter in the plan (covariant / contravariant / invariant). Confirm the variance is what the plan assumes — sibling-generic assignability often fails silently when a callback puts `T` in argument position. See `typescript` skill "Generic Variance — Plan-Time Check" for details.
5. **Trace internal call chains**. If method A calls method B, and B's signature changes, A must still compile. Map A→B→C... chains explicitly.
6. **Record result in the plan body** — `Mock feasibility: passed` only when every required check finished with no new failures (with what was stubbed and the baseline and trial results: counts and the names of failures and skips), `Mock feasibility: failed (reason)`, or `Mock feasibility: incomplete (what did not run and why)`.

Failure → revise the plan before its review. Don't defer this to implementation — implementation surprises ("the plan compiled in isolation but the whole project doesn't") almost always trace back to skipping this step.

**Skip allowed only when**: the plan adds optional fields without changing existing signatures, generics, or call chains. Even then, briefly note `Mock feasibility: skipped (additive-only change)` in the plan body for traceability.

## Formatter check

Section 6a "Style Compliance Check":

**Formatter check**: When the project uses or the plan adopts an auto-formatter or a linter with automatic fixes, run them in the project's order (fixes, then formatting) over sample code that exercises every wrapping and layout rule the plan keeps: a wrapped condition, a long signature and call, multi-item collections and imports, and blank lines between definitions. Sample code without those cases passes trivially and hides conflicts. Formatter output overrides hand style; where they differ, follow the formatter and record which one wins in the language skill, not only in the plan. Record `Formatter check: passed (<tool> <version>, cases exercised)` or the differences found and how they were resolved.
