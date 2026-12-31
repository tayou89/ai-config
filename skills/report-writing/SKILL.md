---
name: report-writing
description: Write and shape reports, plans, reviews, decision documents, and any other document read later: prose principles, the first screen, current state only, short tables, plain words, an appendix, and the report check. Apply when writing or revising one, or keeping a notes folder and its index.
user-invocable: false
---

<!-- Generated from shared-rules/reports.md by scripts/sync-shared-rules.py -->

# Report Writing Principles

Apply when writing or revising a report, plan, review, decision document, or any other document that the user or another session will read later, in a notes folder or a project, and when keeping a notes folder. Before starting a report or review about a possible future risk, apply `product-planning` "Demand first". The prose principles come first and apply to any document others will read; the rest sets the shape of reports and plans. Follow project rules first.

## Prose

Apply these principles when writing or revising documents, plans, reports, and explanations. Adapt to the requested format and the reader's purpose; do not impose one template on every task.

### Structure and headings

- Give each heading one central topic, and keep its content within that scope.
- Use subheadings to develop the parent topic; place independent topics at the same level.
- Use a consistent classification basis for headings at the same level.
- Do not broaden headings merely to combine unrelated content or fragment short passages unnecessarily.

### Explanation and presentation

- Lead with the main point, then connect reasons, evidence, and conditions in a logical order.
- Use paragraphs for connected explanations, lists for independent items, numbered lists for sequences, and tables for comparisons.
- Do not turn every sentence into a list item or split content mechanically at punctuation.
- Use clear subjects, concrete actions, familiar wording, and consistent terms for the same concepts.
- Use emphasis and nested lists only when they clarify importance or genuine relationships.

### Revision and preservation

- Wording and organization may change, but preserve meaning, premises, conditions, exceptions, quantities, and sources.
- Distinguish facts, assumptions, proposals, agreements, unresolved matters, and completion status; do not change their status during editing.
- Merge repetition only after confirming that meaning and scope match, and keep qualifications near the statements they constrain.

### Final review

- Check that the headings alone communicate a coherent structure.
- Read the body in order to confirm that the explanation flows naturally.
- Compare revisions with the source to catch omitted content or altered meaning.
- Judge readability by whether readers can understand the content and find what they need, not merely by how neatly it is divided.

## What done means

- A report is done when the user can tell from its first screen alone what was found, what is asked of them, and what is recommended, and can reach any supporting detail from a heading: the plain-language principles of ISO 24495-1:2023 (relevant, findable, understandable, usable) are the acceptance criteria for documents (user decision, 2026-11-16). Passing the check below does not show this, so read the first screen as the user would before handing it over.

## First screen

- Fit what the reader needs to act into about the first 1,500 characters, one screen in the note app: a title that states the finding in everyday words, then a section headed `요약` (user decision, 2026-11-16; corrected 2026-11-30, when the user could not find a callout summary).
- In that section, give the findings as short lines with one key number each, the changes as a numbered list saying what each changes, the cost, main risk, and how to undo it in a line or two, the status, and what the user must decide or do with your recommendation and its reason, describing each option in its own words; for a decision, put the five-axis table right after it; the reply opens with the same summary, as `collaboration-core` "Plain replies and labels" sets (user decision, 2026-11-16; corrected 2026-11-30).
- Put record details (author session, requester, date, commits, source file) in the note's properties at the top (YAML front matter), and session ids, commands, file names, and check output in the body or appendix, not in the opening (user decision, 2026-11-16).

## Current state only

- Keep the document at its current state: when a review, a decision, or a follow-up request changes it, rewrite the opening and the affected sections, mark answered questions as decided with the date, and move superseded text into a dated history entry in the appendix, so the front never shows two summaries or a question already answered (user decision, 2026-11-16).
- Fold a follow-up request on the same topic into the existing sections, and give a separate topic its own report linked from this one rather than an appended chapter (user decision, 2026-11-16).

## Body and appendix

- Order sections by the reader's questions (what is wrong, why, which options, what is recommended, what changes), give each a heading that states its finding, and refer to another section by a heading link (`[[#heading]]`), not by its number (user decision, 2026-11-16).
- Keep tables to six columns and cells to a few words (about 40 characters in the opening, 100 in the body), and explain each option's reasons in a paragraph below the table: the note app's reading column is about 700 pixels wide, so a long cell turns one row into dozens of lines (user decision, 2026-11-16; measured 2026-11-13).
- Prefer plain words in the user's language to English terms and acronyms; write a needed term in the user's language with the original once in parentheses, and quote commands, file names, and rule text only where the reader uses them (user decision, 2026-11-16).
- Move what the reader only checks (logs, timelines, measurements, long source lists, request transcripts, history) into an appendix at the end, as folded callouts (`> [!note]- title`) (user decision, 2026-11-16).
- When writing or revising a document in a notes folder (a report, plan, review packet, decision document, handover, or any other note the knowledge vault reads), or any Markdown file in a repository folder the knowledge vault registers for lessons (subfolders included), read `knowledge-vault` and put a `## 보관함에 올릴 교훈` section just before the appendix, or at the end when there is none: lessons in the form that skill gives, or `없음` with the reason, never an empty section (user decisions, 2026-11-23 and 2026-12-05).
- Head the appendix "부록" or "Appendix" and the summary section, if any, with "요약", "결론", or "Summary", since the check finds them by those words.

## Checks

- Before handing a report over, run `python3 ~/.claude/scripts/report_check.py <file>`, which measures the opening (not in a `lessons.md`, which only gathers lessons), table cells and columns, repeated summaries, section-number references, bare paths, the rows of shortening tables `rule-writing` asks for, and a missing or empty lessons section in a notes document the knowledge vault reads, and fix what it reports or say in the report why a finding stays (user decision, 2026-11-16).
- In Claude Code, writing a report in a notes folder is refused until this skill is loaded, and a hook runs the same check after each write there.

## Notes folders

- Keep every note a group of sessions leaves for later (reports, plans other than the code plans `code-plan` keeps in `claude-plans/`, decision documents, handovers, review briefs and results, captures) in its project's notes folder, `~/Documents/session-notes/<project>/`, from the moment you write it, naming the folder after the project's repository in English lowercase with hyphens, or after the topic for work outside a repository (user decision, 2026-11-23). Do not keep them in the session folder the Claude desktop app names in a brief as the group's shared notes folder: the app deletes that folder, skipping the Trash, once the session that owns it and every session it started are closed (app code, read 2026-11-20), and 26 of the 54 such folders that transcripts name were gone by then.
- A hook refuses new files in the app's session folders and copies those folders, adding and updating files but never deleting any, into `~/Documents/session-notes-backup/app-notes/` at the end of every turn and before a session tool closes, deletes, or moves a session to the cloud, a safety net that a close from the sidebar after an interrupted turn can still miss; find in that copy what a closed group left in the app's folder.
- Keep an `INDEX.md` in each project's notes folder with one row per report or plan, in the user's language: date, file, topic, conclusion, user decisions with dates, and open items, marking what could not be verified (user decision, 2026-11-08).
- Keep each index cell to a sentence or two and the conclusion to one sentence, leaving details to the report (user decision, 2026-11-16).
- The session that writes a report adds its row in the same task, a session that later records a user decision on it updates that row, and the session that started it checks the row before closing it. Re-read the index right before editing and change only that row or append one; this exempts the index from the one-editor rule (user decision, 2026-11-08).
- Keep a lesson from work that leaves no report, plan, review packet, decision document, or handover in `lessons.md` in the project's notes folder, under its `## 보관함에 올릴 교훈` section in the form `knowledge-vault` gives, with any longer evidence under a `##` heading of its own after that section, since a deeper heading stays inside the lessons section. Re-read the file right before adding to it and change only your own lines, which exempts it from the one-editor rule as the index is (decision 2026-12-05).
- Keep each user decision that another session or a later task carries out as one row of a table of its own under a "Decisions" heading in the index of the project that carries it out, with the columns 정한 날, 사용자 말과 날짜, 맡은 세션, 상태, 하는 곳, and 다음 확인일 (Date decided, User's words with their date, Owner session, State, Where, Next check date), named exactly so the daily reminder can read them (user decision, 2026-11-29; the next check date column from 2026-12-27). Write the state as the index language's word for decided, handed on, received, or done (in Korean 정함, 맡김, 받음, 끝남) followed by the date of that change, so a session can find the rows still handed on; the session that receives a row marks it received when it reads it and done when the work is done, and a report's row names such a decision by linking its decision row rather than repeating it (user decision, 2026-11-29). Write a received row's next check date as YYYY-MM-DD, which rows in other states need not have; as for follow-ups, the daily reminder names received rows on or after that date and names a received row without a readable date as a row it cannot read, and once a day it names an index's decision tables that lack that column while they hold received rows, since a decision received on 2026-11-18 dropped out of every check until 2026-12-07.
- Each morning a scheduled run on the main computer collects the decisions recorded in every project's notes and not yet reported into one note in `~/Documents/session-notes/daily-decisions/`, as `~/.claude/scripts/daily-decisions-brief.md` describes, and sends each project master its section's summary and link as a notice that expects no reply; end-of-work reports keep their decision lists (decision 2026-12-07).
- Keep each follow-up step that a report or plan hands to another owner, or leaves for the user to start, as one row of a table under a heading named exactly "후속 일" (or "Follow-ups") in the index of the project that carries it out, apart from the decisions table so a proposal awaiting the user never reads as a decision, with exactly the columns 날짜, 할 일, 요청한 문서, 승인 근거, 맡은 세션, 상태, and 다음 확인일 (Date, Step, Requesting document, Approval, Owner session, State, Next check date): the approval is a user decision with its date, inside an approved scope, or a proposal awaiting the user; the state is 맡김, 받음, or 끝남 (handed on, received, done) with the date of that change, never 정함, which belongs to decisions; and the next check date is written as YYYY-MM-DD. The owner marks a row received with a next check date when it reads it and done when the step is done, and the main session's daily reminder names rows handed on more than a day earlier, received rows on or after their check date, and rows it cannot read (decision 2026-12-05).
- When a session closes a finished task or role session, it adds one row for it to a table under a heading named exactly "닫은 탭" (or "Closed tabs") in the index of the project that session worked for, with exactly the columns 닫은 날, 탭, 마친 일, 결과, and 보고서 (Date closed, Tab, What it finished, Result, Report): the tab's title, what it finished in a sentence, its pull request or other outcome, and its report's link or none (decision 2026-12-18).
- Keep each task's notes in this folder to one plan or report and its index row, apart from the review files its reviews write and the child plans and separate-topic reports `code-plan` and "Current state only" allow, and write a later state or handover of the task into that plan or report rather than a new note (decision 2026-12-20).
- Before researching or recommending in a project, read its notes folder's `INDEX.md` first, and do not re-recommend what it records as decided, rejected, or on hold unless there is new evidence.
- In a report or plan in a notes folder, which the user reads in Obsidian (user decision, 2026-11-13), write every file link, images included, as a `file:///` URL with spaces as `%20` and any line number as text after the link, such as `[hook](file:///path/to/hook.py) line 33`: a plain absolute path makes Obsidian create an empty note, `name.md:3` reads as a URL scheme, and `file:///` opens in Obsidian and the chat client alike (tested 2026-11-13).
- A link to a file in a task's worktree may stay as written while the task runs, since the original checkout shows the old file until the merge: once the work is integrated, `worktree-cleanup.py` points such links in every notes folder at the same file in the original checkout right before it removes the worktree, leaving every file in a `reviews` folder or named `review-`, apart from the `review-packet-` packet, as it was (keep what a reviewer is given or writes there, under any name), as well as transcripts and backups, and lists the links it leaves; for one under `.claude/worktrees/` removed another way, run `python3 ~/.claude/scripts/worktree_links.py --apply` (2026-12-30: 593 links in this repository's notes had broken).
- When you hand over such a report or plan in a reply, give its link and also `open "<absolute path>"` in a shell code block of its own, since the chat client opens every file link in its own pane, and that block's run button opens the file in Obsidian (tested 2026-11-13).
