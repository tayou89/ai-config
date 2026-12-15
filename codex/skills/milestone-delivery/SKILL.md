---
name: milestone-delivery
description: Milestone workflow for a project whose rules explicitly adopt milestone delivery: a planning report at each planning-scope approval, reviewed designs and milestone plan with a versioned feature list, automatic checks between demos, an always-ask list, and a milestone-end report. Do not apply it in other projects.
---

<!-- Adapted from skills/milestone-delivery/SKILL.md at f232ae20f762841d8a35223b3df71a0de49f2a7e -->
<!-- Left out or changed on purpose (audited 2026-11-24):
- "Milestone report" keeps the report in the project's report folder and points at knowledge-vault "Read only": Codex only reads the vault (user decision, 2026-11-13).
-->

# Milestone Delivery

Apply only after a project's rules explicitly adopt milestone delivery (user decision, 2026-11-11); other projects keep the plain `code-plan` flow. The adoption record in the project rules holds where it applies and from when, a link to this skill, the project's document locations and decision record, its learning goal if it keeps one, and the deviations the user approved, without copying this skill or the vault templates: this skill owns the workflow and approvals, and the vault owns template formats and what its report collection requires (user decision, 2026-11-12). Templates come from the knowledge vault, which Codex only reads (`knowledge-vault`).

## Approvals

- A milestone is one flow the user can use from start to end.
- First settle the designs the milestone depends on, as `code-plan` 3a requires. Then show the milestone plan (its scope, the feature list version, and each feature's acceptance check) and go on after its independent review, as Core Work Principles item 2 sets; only a plan that expands the planning scope the user approved, replaces an approved feature, or makes a cut `decisions-and-collaboration` "Plans and recommendations" leaves to the user waits for them, while reordering approved features across milestones goes ahead on your reviewed recommendation and other cuts are decided and reported as that section sets (decisions 2026-12-05, 12-11, 12-15).
- A reviewed milestone plan authorizes the implementation inside that version. Record substantial implementation units as child plans under `code-plan`, and revise a child plan without a new approval while it stays inside the milestone scope and its designs.
- The milestone plan does not waive the prerequisite-design check, required reviews, or the `code-plan` stop after three unanticipated changes. Ask when work reaches an action on the list below; do not ask again for a concrete action already authorized.
- The other user confirmations are the planning scope, each production deploy, each change to a running service, and the demo at the milestone end; screen drafts go on a comparison board and proceed with the recommended option, as `decisions-and-collaboration` "Plans and recommendations" sets (decision 2026-12-05).

## Always ask, even mid-milestone

- Stop and ask before anything that adds cost; anything touching personal data or law, except reversible screen, copy, or flow design without real data, which is decided on your recommendation and recorded (decision 2026-12-05); a hard-to-undo production database or data change; a change to sign-in or permission rules; adding a feature outside the approved planning scope or replacing a user-visible feature the user approved; removing an approved user-visible feature or lowering an approved acceptance check when `decisions-and-collaboration` "Plans and recommendations" leaves that cut to the user (decision 2026-12-15); or a dependency whose license restricts commercial use or requires publishing code.
- Decide everything else yourself (permissively licensed libraries, code structure inside approved designs, test approach, performance methods, development setup, bug fixes within approved behavior), except other cuts to approved features or acceptance checks, which go where `decisions-and-collaboration` "Plans and recommendations" sends them, record each decision with its reason in the project's decision record at once, and report them together at the milestone end.

## Feature list, checks, and progress

- Keep the feature list as JSON from the vault template: the current version with its review and date (and the user's words where they approved it), then one entry per user-visible behavior with its parent item in the project's task list, steps, an executable acceptance check, and `passes`.
- During implementation change only `passes`. Any other change needs a new version that records why and its review, and the user's approval when it adds a feature outside the approved planning scope, replaces a feature they approved, or makes a cut the list above still asks about; refining steps, UI flow, or tightening a check within the approved behavior needs only the reviewed new version, and so does another cut once decided as `decisions-and-collaboration` "Plans and recommendations" sets, recording where the deferred work and its undo live; the project's automatic checks reject a changed definition without a new version.
- `passes` tracks progress only. The milestone is complete when every acceptance check passes on the current commit, and the report cites that run. When a passed feature fails again, set it back to false and log the failing check.
- Verify each feature end to end in the running product as a user would (a browser for a web app), not only with unit tests.
- Work on one feature at a time, commit after each, and append to the progress log what was done, what is next, and which checks fail.
- Start each session by reading the progress log, the git log, and the feature list.

## Planning report

Each time the user approves the project's planning scope (the first scope or a changed one), write a planning report from the vault template in the project's report folder: the approved scope with its evidence cited as `knowledge-vault` describes, the user's approval words and date, the decisions made without asking, the open decisions, and lessons for the vault in the same form as the milestone report's.

## Milestone report

At the milestone end, write the report from the vault template in the project's report folder, never in the vault: how to try the demo, the acceptance check run, the feature table, the decisions made without asking, the always-ask items and how they were settled, "what to learn this time" when the project keeps a learning goal, lessons for the vault (written as `knowledge-vault` "Read only" describes), and the next milestone. Then ask for the demo check.

## Quality bar

Apply the vault's quality criteria for the project's kind, including the reviews they require before the first public launch and before adding payments. Before a milestone's first production deploy, show on the test deploy that the operations plan works as written: logs and errors arrive where it shows them, a test alert reaches its receiver, and its rollback or restore steps have run once.
