# Measured review runs

What outside reviews took, for the expected finish and share in the review package (`SKILL.md` section 2).

A review on Gemini 4 Carbon took 11 to 16 minutes and 7% to 15% of the five-hour share on 2026-12-07, the larger for a 104 KB change; twelve on 2026-12-11 averaged about 2.5% of the week each (estimated from the fall of the weekly share), as they read 25 to 64 files in 68 to 204 reads, while a plan review whose brief kept its first part narrow took 7 reads, 7 minutes, and 1% of the five-hour share. On 2026-12-14, Neon at xhigh, rerun on the files of five earlier Carbon reviews, took 7 to 12 minutes and 1% to 2% of the five-hour share each, where the two Carbon reruns whose share could be estimated through overlapping runs took about 5% and 10% to 12%.

In the week of 2026-12-21, fitted on 85 Gemini reviews, the weekly share fell with what a review newly read and wrote (input not taken from the cache, plus output), not with what it read again from the cache: about 0.3% of the week for a Neon review and about 2% for a Carbon one, whose tokens cost about 4.4 times Neon's; Carbon ran 44 of them and spent about 85% of the week, the share ran out in two days, and paging through files over 100 KB was 45% of what the reviewers read (1,040 of 3,782 reads), 324 of those reads of files the brief's first part named whole (`~/Documents/session-notes/ai-config/gemini-usage-vs-codex-2026-12-23.md`). Each review's tokens and the share before it now go to the ledger `~/.claude/gemini-review/ledger.jsonl`.

The `init` event's tool list in a Gemini review's log is Antigravity's whole catalog, not what the reviewer may use; its calls show only `read_file`.
