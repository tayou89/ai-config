# Morning decision report: steps for the scheduled run

A scheduled Orca run on the main computer opens a fresh session each morning that follows these steps (decisions-and-collaboration "Handling decision status", decision 2026-12-07). Its goal: the user learns in one place, once a day, every decision recorded in any project's notes since the last report, sorted by project and field with enough context to judge it, and each project master gets its own section to show the user. The end-of-work reports of each task keep their decision lists; this note adds a daily view and changes no decision.

Nobody watches this session while it runs. It asks nothing and opens no question dialog, starts no session, and writes only in the report folder and the tool's state folder. It runs only the commands these steps name, since a dialog cannot be skipped once it is open; when a step would need one of the asks of collaboration-core "Tools and permissions", it does not run that step and writes in the note's appendix what was not done and why. The morning mails of steps 1 and 6 are not such an ask: the user approved them on 2026-12-11 ("나머지는 모두 추천대로 해줘" to the mail questions, relayed by 설정 관리 마스터) for a summary mailed only to their own address, at most three a day, and the tool keeps those limits, so run those mail commands whenever their step applies. It does not report to the session named on its first line, since that master gets its section in step 7 like every other. Everything the user reads, the note and the messages, is polite Korean (존댓말) in plain words, as collaboration-core "Plain replies and labels" sets. Load the report-writing skill with the Skill tool before writing the note. The run uses the strongest model at high effort, the judgment row of decisions-and-collaboration "Model and effort for runs you start", which the schedule's start options request.

Paths: the notes root is ~/Documents/session-notes, the report folder ~/Documents/session-notes/daily-decisions, the tool ~/.claude/scripts/daily-decisions.py, and its state folder ~/.claude/daily-decisions. Take the run's name from `date '+%Y-%m-%dT%H%M%S'` and the note date from `date '+%Y-%m-%d'` on this computer.

## 1. List what is new

Run `python3 ~/.claude/scripts/daily-decisions.py pending --save ~/.claude/daily-decisions/runs/<run name>.json`. It saves the list to that file and prints only a summary as JSON: the floor (items dated before it were counted as reported when the record began), the number of files read, files and decision rows it could not read, each computer's answer log with the date of its last entry, the last scheduled checks with their results (`recent_checks`, oldest first), the last mail attempts (`recent_mails`, oldest first), `item_count`, and `item_counts` per project and kind.

Then read every item with `python3 ~/.claude/scripts/daily-decisions.py show ~/.claude/daily-decisions/runs/<run name>.json --start <number>`, which prints 20 numbered items from that number, until the last `end` equals `total`: a day's list is too long to read in one output, and an item not read is never reported, since step 4 records only a list read whole. Items come grouped by project and file, in line order, with the answers last. Each item has its kind, project folder, path from the notes root, line, heading, lead, excerpt, date, owner, state, status (`new`, or `changed` with the excerpt reported before in `previous_excerpt`), and for an answer, `same_as`: the decision rows quoting the same words.

- Exit 3: another run holds the lease. Write nothing, send no mail, end with one line saying so, and leave the terminal open as step 8 says.
- No items, and nothing in the lists of what could not be read: run step 4's mark with `--judged 0`, which ends the run's lease, and write no note. Run `python3 ~/.claude/scripts/daily-decisions.py mail nothing`, which sends nothing when today's mail already went out: on exit 0, or exit 4 (the mail is not set up yet), send no message; on exit 2, send the `whole_note` master one message as step 7 sends it, saying the morning mail could not go out and the failure word. End with one line saying so, and leave the terminal open as step 8 says.
- Exit 2, or any other failure: write the note with only the failure and its message, run `python3 ~/.claude/scripts/daily-decisions.py mail failed`, send the failure line and the mail's result in step 7 to the master marked `whole_note`, and leave the terminal open as step 8 says, without marking anything.

The kinds are a decision row of a project's notes index (the user's decisions another session carries out; one whose words start "마스터 결정" is a master's decision the user has not confirmed yet), a bullet or paragraph of a "먼저 정한 것" section (what a task settled on its own recommendation), a summary bullet of a daily field report, or a whole daily report without a summary heading (lead "요약 없는 보고"), which you read whole, an answer from the user's recorded answers, whose project you find from its source text, and a mention: a line that names "먼저 정한 것" outside every section the tool read. An answer's `words` are the user's own; its excerpt joins the relation, scope, the conditions the user stated, the words, and the source; its `reading` is the recording session's own reading, never the user's words, so show it apart, labelled as that session's reading. Open each mention's file to see whether it starts a record in a shape the tool does not know, and judge what you find there like the other items.

## 2. Judge each item

Read each item's source around its line, and count the items you judged. Keep it when it records a decision: something chosen among options, an exception to an earlier decision, a rule or way of working set, or a decision's state that changed (handed on, received, done). Leave out progress notes, findings without a choice, and one-time approvals of a single dialog or command (an answer whose scope is `once` and that only lets a step run), counting what you left out per project and kind. Report a decision that appears in several places once (an answer and the rows in its `same_as`, a report's bullet and the decision row it links), linking each place.

Group the kept items by project folder, then by field, using the names the project already uses: the heading of the index section it sits under, the role in its owner session's title, or the daily report's file name. Use "공통" for items that belong to no single field.

## 3. Write the note

Write `<note date>.md` in the report folder, or `<note date>-<HHMM>.md` when that exists already (a second run the same day), so one note never holds two summaries. Shape it as report-writing sets:

- Front matter: date, kind `아침 결정 보고`, the run's name, the saved list's path, files read, the floor.
- A title stating the day's main point, then `## 요약`: the number of decisions per project; "먼저 보실 것" with at most three items, chosen in this order: exceptions to an earlier user decision or a wider reading of one, decisions that change another field's or project's work, scope, or priorities, and decisions whose confidence is low; and when the latest earlier note in the folder is not yesterday's, the dates this note covers with why, read from `recent_checks`: "어제는 새 결정이 없었습니다" when yesterday's check found nothing, "어제 점검이 실패했습니다" when it failed, and "어제 점검이 돌지 않았습니다" when no check is dated yesterday.
- `## 대신 정한 것` right after the summary: one line per decision made in the user's place (a "먼저 정한 것" item, a decision row marked "마스터 결정", or another agent's decision the source names), each with its project, its review result (who reviewed it and the outcome, or "검토 기록 없음"), its confidence, and a link to its card below.
- One section per project (`## <project's own name>`), one subsection per field, and per item a one-line title of what was decided, followed by short lines: **배경** (why it had to be decided now), **판단** (what was chosen, and the option set aside), **근거** (why, and what the reviewer said when the source names a review), **되돌리는 법**, **뒤집을 수 있는 때** (until when undoing is easy, such as before other work relies on it), **확신** (높음, 보통, or 낮음, with the reason), **뒤집으실 때 한마디** (for a decision made in the user's place, one sentence the user can send that project's master to reverse it, such as "'<결정 제목>'을 되돌려 주세요"), and **링크** (a `file:///` link to the source with its line as text after the link). Write "원문에 없음" where the source does not say, rather than guessing. Mark a changed item "바뀜" with what it said before and now.
- `## 보관함에 올릴 교훈`: the line "없음 — 교훈은 이 노트가 잇는 각 보고서에 남습니다."
- `## 부록` as folded callouts: files read; files and decision rows that could not be read; daily reports read whole for want of a summary; each computer's last answer entry date (an old date can mean that computer's notes have not arrived yet, so its decisions come in a later report); places not read yet, namely each repository's claude-plans folder and pull request descriptions; the recent scheduled checks; items judged out of the list's total; items left out per project and kind; steps skipped; the recent mails (`recent_mails`, any failure first); and the delivery lines of steps 6 and 7.

Run `python3 ~/.claude/scripts/report_check.py <note>` and fix what it reports, or say in the appendix why a finding stays.

## 4. Record what was reported

Run `python3 ~/.claude/scripts/daily-decisions.py mark ~/.claude/daily-decisions/runs/<run name>.json --judged <items judged>` only after the note is written, so a run that stops earlier lists the same items next time. It records nothing unless the count equals the list's total; then every item of the saved list is recorded, the ones left out included, so they are not judged again. When it refuses for a short count, read the items you missed with `show`, judge them, add them to the note, and mark again. When it fails, write that in the note's appendix and in step 7's message to the `whole_note` master.

## 5. Add the index row

Add one row to the table under `## 보고 목록` in the report folder's `INDEX.md`: date, a link to the note, the number of decisions per project, the "먼저 보실 것" titles, and the delivery result. Re-read the index right before adding and change nothing else.

## 6. Send the mail

Write `~/.claude/daily-decisions/runs/<run name>.mail.json` with the Write tool, holding every decision the note keeps:

```json
{"note": "<the note's file name>", "decisions": [{"project": "<project folder>", "items": [<numbers>], "title": "<the card's title>", "decided_for_you": true, "first_look": 1}]}
```

`project` is the notes folder the decision belongs to; `items` the numbers `show` printed for every place the decision came from (an item may serve several decisions); `title` the card's one-line title; `decided_for_you` true for a line of `## 대신 정한 것`; `first_look` its rank among "먼저 보실 것" (1 to 3), or null. On a day the note keeps no decision, write `"decisions": []`. Then run `python3 ~/.claude/scripts/daily-decisions.py mail report --summary ~/.claude/daily-decisions/runs/<run name>.mail.json --saved ~/.claude/daily-decisions/runs/<run name>.json`. The tool checks the numbers against the saved list and builds the mail itself, showing titles only for the projects the report folder's `mail-settings.json` allows and counts for the rest, so do not shorten or reword anything for the mail.

- Exit 0: write "메일 보냄" in the appendix and the index row.
- Exit 4: the mail is not set up on this computer yet; write "메일 설정 전이라 보내지 않음" there, and nothing else.
- Exit 5: the summary does not match the list (the message says where); fix the file and run once more. When it is refused again, treat it as exit 2.
- Exit 2: write "메일 못 보냄: <the message's last words>" there and in step 7's message to the `whole_note` master. Never retry in a loop.

## 7. Tell each master

Run `python3 ~/.claude/scripts/daily-decisions.py masters`. It reads `masters.json` in the report folder and prints one entry per master with `project` (the notes folder), `master` (the master tab's title), `environment` (the saved Orca environment of the computer its tab runs on, or null for this computer), `notes_root` (the notes root's absolute path on that computer), `whole_note` (true for the master told about the whole note), and the tab it found: `handle` and `tab_title`, or, when it found none, `miss` with `tab_count` and `error`. It finds the tab by the master's title, and while a master's title is changing also by the earlier titles its entry keeps, so do not look tabs up yourself. When it exits 2, the master list could not be read: send no message, and write "전달 못 함: 마스터 목록을 읽지 못함 (<its message's last words>)" in the appendix and the index row. For each project in the note with an entry, send nothing to a master whose `handle` is null and write "전달 못 함: <master> (탭 <tab_count>개)" for `miss` `no_tab` or `several_tabs`, or "전달 못 함: <master> (Orca 탭 목록을 읽지 못함)" for `listing_failed`, with `error` in the appendix. Otherwise send one message to that handle, giving the body on standard input so no file is left behind:

```
orca orchestration send [--on <environment>] --to <handle> --type status --subject "아침 결정 보고 <note date>" --body-file - <<'BODY'
<body>
BODY
```

The body, in Korean: two or three lines summarizing that project's section (the count, the most important decision, any "먼저 보실 것" item of the project), the note's link built from that entry's `notes_root` with the section heading, and the sentence "답을 바라지 않는 알림입니다. 받은 차례에 이 요약을 사용자께 그대로 보여 드리고, 다시 분석하지 않으셔도 됩니다." Send nothing to a master whose project has no item. For projects without an entry, and once for the whole note, send the `whole_note` master one message, after the others, with the whole note's link, the per-project counts, the steps skipped because they would need an ask, any mark or mail failure from steps 4 and 6, and each master the note did not reach. When a send fails, write "전달 못 함: <master> (<reason>)" and go on to the next master; never retry in a loop. Write each sent message's id or failure in the appendix and the index row.

## 8. End

End with two Korean lines: where the note is, and how many masters received it. Leave this terminal open: Orca records the run as completed only when this turn ends, and closes finished run terminals itself, keeping each automation's three newest and closing older ones ten minutes after they finish (Orca 1.4.283 run-terminal sweep, read 2026-12-11). Closing it from inside the run, as this step once did, ended the first run before Orca saw it finish, so Orca recorded a delivered report as failed (2026-12-11).
