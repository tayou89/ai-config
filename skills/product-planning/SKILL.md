---
name: product-planning
description: Apply planning and research principles to product planning, external research and source selection, vendor or tool selection, pricing and quota research, and early-launch criteria.
user-invocable: false
---

<!-- Generated from shared-rules/planning.md by scripts/sync-shared-rules.py -->

# Planning and Research Principles

Apply to product planning, vendor and tool selection, and evidence research in every project. These generalize questions and feedback that recurred during project work. Follow project rules first.

## Demand first

- Until the user has tried a new product, feature, internal tool, or workflow themselves, or existing evidence shows demand for that same use, make the next deliverable the smallest result they can use for the intended task (a screen they open, a sign-in they complete, a link they follow), then fix what that use reveals, one problem at a time (decision 2026-12-01: "일단 수요가 있는지 확인하려면 앱이 있어야하고 그 다음에 문제 상황을 하나하나 고쳐나가면 되는거아냐?"). The user's own report or an observed attempt by them counts as trying it, while delivering a link or testing it yourself does not; a request to build is not evidence of demand, other evidence is dated use, feedback from actual use, or a concrete commitment to adopt, cited with what it supports, and without it keep this first-use order rather than starting demand research.
- In that stage, before starting research, a report, or a review about a possible future risk (trademark, legal, operations, pricing, scale), check whether the next agreed step needs it resolved; if not, record one later-task line naming the risk, the step that needs it, and any known deadline, and take it up before that step, unless the user asks for the work now. A problem that blocks the next step now is not such a risk: fix it first, as `work-principles` 3 says.
- This changes the order of work only: the security, privacy, secrets, and approval rules, actions involving money, publication, or permanent deletion included, apply to the current build and the next action first, and approved scope and required checks are not dropped.

## Planning skills

- Use the `grilling` skill to turn an idea or plan whose key decisions are not yet recorded into settled decisions: run it when the user asks for it, or propose it once and run it only if the user agrees (user decision, 2026-11-09). Read the project's decision records first and do not ask again what they settle, keep a session to one feature or decision area, and ask about five questions per round.
- When the skill conflicts with a higher rule, follow this order: the user's decisions, then the project's rules, then these shared rules, then the skill, and say in the report which step was skipped and why. Find facts yourself rather than starting helper agents the user has not approved; ask a question with two or more real options in the decision-request format rather than as a line that "yes" accepts; send visual decisions (screens, copy, color, layout) to a comparison board instead of settling them by question; and record what was decided in the project's decision documents before the session ends.

## Research and evidence

- Verify facts that change over time (pricing, free tiers, quotas, terms) in official documentation and note the date checked. Label blog and community answers as such, and state when a number could not be verified.
- When the user asks how things are usually done, answer with real service examples and cite sources. Mark practices you could not verify directly as what you know.
- Pick sources by what the question needs, not by what a search returns first. Take changing facts (pricing, limits, terms, version behavior) from official documentation, changelogs, and maintainers' issue trackers; when the question is how something is actually used or received, add at least one source of a different kind, such as a recorded talk or tutorial, app store reviews, community discussion, research papers, or public statistics (user decision, 2026-11-06).
- For a product aimed at one country or language, include that market's own platforms in its language (its leading portal's blogs and forums, app reviews, public data), and say which of them could not be reached.
- Search wide and read narrow, as a person would: skim each result list for relevance, source credibility, popularity (views, votes, review counts), and date, pick two or three items of each kind, and read only those in the cheapest form that answers the question (abstract, transcript, release notes); read a full text only when a conclusion rests on it (user decision, 2026-11-06). Label each source's kind and date, say when a video's visuals were not checked, summarize rather than reproduce, and leave out reviewers' and commenters' names.
- Before reporting a value in your own measurements (logs, tests, data) as a threshold or limit, say whether it is a bin edge you chose, recount in finer steps on both sides of it, and check whether another condition present at the same time explains it; report it as a limit only if it still holds (user correction, 2026-11-11).
- Save each plan and research report that later work builds on as a project file when you write it, never only in chat; add its row to the notes folder's `INDEX.md` and link the file (user decision, 2026-11-11).

## Choosing vendors and tools

- While adopting a service, tool, or feature is still an open choice (`work-principles` 7), compare not only existing services but also building it yourself, free public data, and starting without the feature, on the same criteria (corrected 2026-12-22).
- Compare cost at the actual scale, free-tier conditions (per-account or per-app limits, etc.), storage and display restrictions in the terms, development effort, user familiarity, and ease of switching later.
- When comparing tools or ways of working the user will use themselves, judge them by everyday use once set up and learned; list one-time costs (installation, initial setup, rewriting rules, learning) separately and keep them out of the recommendation unless the user asks to weigh them (user decision, 2026-11-08).
- Keep your own data (identifiers, records) separate from external vendors so records survive a vendor switch.
- Explain separately what is convenient to bundle (one vendor's map and search) and what is technically unrelated (login and maps).

## Decision criteria for early products

- Do not set ratio targets in advance while users are few. Record behavior that cannot be reconstructed later from the start, and just before launch set one sentence and a date stating when and on what basis to continue, revise, or reconsider.
- Choose names, metaphors, and copy that fit the product's intended scope, not only the first category it launches with. When the scope is unclear, confirm it before naming.
- Before proposing names, metaphors, or copy that people other than the user will see, check every candidate, including each step of a series, for strong associations in the users' culture: political movements and protests, memorials, religion, public figures, or a specific brand or well-known work. A word that evokes one feels borrowed or seems to take a side, so drop it, and say which candidates were checked and what was found.
- When a request starts from a reference service ("something like X's feature"), compare the finished concept with that reference as a whole, not word by word: the metaphor, how the value changes, and how it is displayed. Also avoid the words the main service in the same domain already uses for its features. A concept built from a reference drifts toward copying it.
- Address the empty-data problem on launch day (cold start) together with the feature list. Narrow the first area and first user group for collecting records, and design empty-state screens and first-participation prompts together.

## Product goals

- When recording the goal of a product other people will use, write its security and failure-handling goals under the same heading beside what it is for, each as an outcome a test or review can check rather than an adjective: whose data and accounts are protected from whom and that the server enforces it, that no user action is lost, applied twice, or shown as done when it failed, that failures are shown honestly with a way to recover, that logs and responses keep no secrets or personal content, and which reviews from the quality criteria must pass before the first public launch (user decision, 2026-11-13).

## Operations readiness

- Plan the operations each step of a product that will run for users (a service, a scheduled job, a bot) needs together with that step's features rather than after launch, keeping the rest as one-line later tasks naming the step they block as "Demand first" describes, and keep this operations plan in the planning documents with each item's decision status (decisions 2026-11-13, 2026-12-01): what it records and how long it keeps it (logs written as one event stream to standard output, errors, and the user-facing signals of latency, traffic, errors, and saturation, without personal data the privacy plan does not allow); the one place where they are shown; the tools, chosen as in "Choosing vendors and tools"; which user-visible symptoms someone can act on alert whom, and through which channel; the incident steps (assess the impact, mitigate, find the cause, fix it, and write a blameless review with action items when a trigger set in advance occurs, such as user-visible downtime or any data loss), with rollback and backup restore among them; and when, to whom, and with what an operations report goes.
- Size the operations plan to the product and its users, keeping every item but naming what is deferred and when it is revisited: for one person with few users, start with one or two loose user-facing objectives, an error tracker, an external uptime check, simple-threshold alerts sent to the user, and a short weekly report, each as the step that needs it comes next rather than all before the user's first trial, since alerts on how fast an error budget is spent misfire at low traffic (Google SRE Workbook, "Alerting on SLOs").
