---
name: ana-project
description: Use when a project has a .ana directory, when using the ana command, or when the human says "make this an ana project", "introduce ana here", or "add the ana protocol". The .ana directory marks an ana project. Its settings, learnings, and mistakes tell every agent how to treat that project. The ana command is documented here.
---

# ana-project

Owned by `~/projects/ana/agent-layer/`.

A project is an ana project when it has a `.ana/` directory. That directory is the marker. Codex, Cursor, and Claude Code treat the project the same way whether the session is driven or unattended.

Do not edit a versioned company `CLAUDE.md` to record this. Personal notes stay in `.ana/`.

## On every session in an ana project

Read, when the file exists:

- `.ana/settings.json` — properties for this ana project. Obey them.
- `.ana/learnings.md` — the story of each lesson.
- `.ana/mistakes.json` — the same lessons, counted. The highest counts are binding.
- `.ana/memory/MEMORY.md` — Claude auto-memory index. Open a topic file only when the index says it is relevant.

Claude Code also injects the top mistakes through `inject-mistakes` at session start. Cursor and Codex do not, so the read above is what reaches them.

### What "issue" means here

`issueTracker` in `.ana/settings.json` says which tracker a bare "issue" names. `ana`: an ana issue in `.ana/issues/`, so "work on issue 52" means `.ana/issues/0052-…`, and the human does not have to say "ana issue". `github`: an issue on the `origin` GitHub repo. When the key is missing, a bare "issue" is an ana issue when `origin` is not a GitHub remote; when it is one, ask once which they mean, and suggest setting the key. Set it in a project when the human says which tracker it uses; the rules file (`.claude/rules/ana.md`) then says it to every Claude session there.

### Working on an issue in a session the human drives

When the human, in a session they drive, asks to work on an ana issue, the session takes it and does the work itself:

1. `ana issue start <id>`. The issue becomes `in-progress`, `assignee: interactive-session`, `takenBy` the session id (from `$CLAUDE_CODE_SESSION_ID`; pass `--session <id>` elsewhere), whatever open state it was in, so no autopilot run picks it up meanwhile. Do not mark it `ready`: that hands it to the worker. Add a Log line saying it was taken in an interactive session: `ana issue log <id> "taken in an interactive session" --as "interactive session"`.
2. Do the work in the session.
3. When it is finished, close it (`ana issue close <id>`; when a run had stopped on an error, dissect the case first, as "The error registry" below says), or send it to the reviewer with `ana issue review <id> --as interactive-session` when it should be reviewed. When the session stops before it is finished, either leave it `in-progress` with a Log line saying where it stands, or hand it on with `ana issue hand-over <id> --to worker --as interactive-session` when the autopilot should finish it.
4. After handing it on, while the session is still open, it oversees the item until it ships. An autopilot run cannot know a session is watching, so it still asks in the inbox when it is stuck; noticing is the session's job. Check the item's state, `ana runs`, and the open inbox asks about it (`agt inbox list --state open --project <root>`). When an agent is stuck (a hand-over-limit question, a repeated deferral, a blocked gate), read its question and find the cause. Then it is one of two kinds:
   - **A pebble: clear it and go on.** A pebble meets all of these: it has one obvious right fix, with no choice about scope, design or what the item delivers; it does no damage (nothing anyone else made is lost, nothing leaves the repo and the item's own branch, no money, nothing that cannot be undone); it takes a handful of tool calls; and a test or a command shows it worked. Examples: the session's own leftover worktrees blocking the clean-checkout gate, or a merge conflict where both sides only add things. Clear it, log it on the item, answer the entry with what was done (`agt inbox answer <id> --value "<what was done>" --via chat`), and tell the human in one line in the next reply.
   - **Anything else goes to the human first.** Never answer an agent's question for them. Show it to them as a card in chat: the question, its options, what you found, and, when you have a good enough answer, an offer to close it ("I can do X; go ahead?"). Answer the entry only after their yes, with their words in `--comment`. When in doubt whether it is a pebble, it is not.
   Repeated review fails on the same item usually share one cause: read every past review together and fix the class of defect, not just the latest input. Leave no subagent worktrees behind; untracked files in the main checkout stop the shipper's clean-checkout gate.

When the human asks for work that no issue covers, and it is more than a few minutes, suggest filing one. On a yes, `ana issue new <slug> "<title>"`, fill in the body, and start it the same way. An autopilot run never uses `start`; it uses `take` on a `ready` item.

### The error registry

What an agent may resolve on its own, and what stops its run, is recorded per error class: `.ana/errors.json` for this project (created on the first `ana error add`), and `agent-layer/errors.json` in the ana repo, versioned, for errors that hold in every project, such as the temporary blockers. A project entry beats a global one with the same slug. An entry has a `signature` (how to recognize the error), a `cause`, a `class` and `steps`. `resolve` means an agent may fix it by following the steps, at most `attempts` times per item. `stop` means the agent fails the run with its diagnosis and hands the item to the human. Strictness only goes down: a stop entry is active the moment it is written, and a resolve entry stays pending, granting nothing, until the human approves it. An error no entry names is unknown: two reversible attempts per item, inside the item, then stop. The autopilot's preamble ("Unexpected errors") tells every run this. A session the human drives reads the same entries when it hits an error; the human decides the rest. `ana validate` checks both files: each must parse, and each entry must be sound and listed once.

| Command | What it does |
|---|---|
| `ana error list` | Prints the active entries, the project's first, then the global ones, with how to recognize each and what to do. `--all` adds pending entries; `--json` prints them as JSON, each with its `scope`. |
| `ana error add --slug <slug> --class resolve\|stop --signature "…" --steps "…"` | Records an entry, or updates the one with that slug (its `count` and `last_seen` move on). `--attempts` (resolve; default 2), `--cause`, `--source` (the case: item id, inbox entry), `--kind` (a grouping, such as `temporary-blocker`). A stop is active at once. A resolve is pending, and an approved one whose policy changes goes back to pending. `--global` writes the ana repo's file; it is refused inside an autopilot run, and the change is committed in the ana repo. |
| `ana error approve <slug>` | Makes a pending resolve entry active with `approvedBy: human`. Run it only on the human's yes. Inside an autopilot run it needs `--inbox <entry>`, a question they answered `approve`, and checks that answer. |
| `ana issue attempt <id> --error <slug\|unknown> "<what>"` | Counts one attempt at that error on the item, before it is made, in `errorSlug` and `errorAttempts`, and logs it. It exits 3, saying what to do, when the agent must stop: a stop entry, or the attempts are used. `--stop` records that the agent stops on that error before its attempts are used (`stopped on …` in the Log) and exits 3. `--resolved` clears the count once an attempt works. A hand-over to `human`, `ana issue start`, a close, and a move to ready or backlog clear it too. Never edit those keys by hand. |

**Dissect a case before closing it.** When a session the human drives resolves an item that reached them because a run stopped on an error (its Log has `stopped on …` or `limit of … reached on …`), dissect the case before closing the item. Say in chat how to recognize the error, its cause, what fixed it, and the entry you propose, with `--source` naming the item. When the fix is something an agent must not do alone, write a stop entry at once (`ana error add --class stop`). When an agent could have done it by following steps, write a resolve entry (`ana error add --class resolve`) and approve it only on the human's yes in that chat (`ana error approve <slug>`); without a yes it stays pending. An error that holds in every project goes in the global registry (`--global`), committed in the ana repo. When the human resolved it outside a session, the project manager proposes the entry through the inbox on its weekly visit.

### The roadmap

The roadmap says where the project is going, in milestones; an issue says which milestone it serves. Each milestone is a file `.ana/roadmap/<id>.md`, the file name being its id, written by the `planner` role (a session takes it with `/planner`) with the human and read by everyone else. Its frontmatter: `id`, `title`, `kind` (`date` or `goal`), `parent` (the milestone it sits inside, so a quarter holds its months or weeks), `starts`, `ends` (date milestones: it ends that day, whatever is left open), `goal` (goal milestones: the outcome, stated so it can be checked), `reviewBy` (goal milestones: when the planner looks again if it is not reached), `status` (`open`, `done` or `dropped`), `lockedAt` and `lockedBy` (when and by which session it was locked). The body has `## Why` (which line of the compass it serves), `## Done when`, and `## Changes since the lock`, where a planner session records every change to a locked milestone's dates, goal or status. A milestone is active when it is locked, `open`, on or after `starts`, and, for a date one, on or before `ends`; a goal milestone past `reviewBy` stays active, because that date is a reminder. One not locked yet is a draft and never active. Several can be active at once, and each one's answer depends only on its own file. `.ana/roadmap/deviations.md` is the log of work that left the plan, not a milestone. The folder is not created up front.

An issue names the milestone it serves with the optional frontmatter key `milestone`: a milestone id, the most specific one, or `maintenance` for the maintenance lane, which is for bugs only (`type: bug`). Set it with `ana issue new … --milestone <id>`; the parts of a split inherit the parent's unless they name their own. No key means unplanned, which is valid. A `milestone` naming no milestone file, one whose file does not parse, or `maintenance` on an issue that is not a bug is a validation warning, never an error, so the backlog keeps working: `ana issue new` prints it, and so does `ana validate`.

**Checking work against the plan: a reminder, not a gate.** Nothing refuses or holds work for being off the plan (ana 0142). An issue is on the plan when it is a bug with `milestone: maintenance`, when its `milestone` is active, or when it carries a live one-time deviation; when no milestone is active at all, the plan lapsed and every issue is on it. In a session the human drives, before you start work with them, check it against the active milestones (`ana roadmap`); the generated `.claude/rules/ana.md` of a project with `.ana/roadmap/` says the same. When the work serves none of them, say so in one line and ask how it fits: it serves a milestone and was never linked (`--milestone <id>` on `ana issue new`, `ana issue start` or `ana issue ready`, which links it and refuses an id that does not put it on the plan), it calls for a new milestone (plan it with the planner), or it is a one-time thing. Then go on with their answer, whatever it is. For a one-time thing, `ana issue start <id> --deviate "<their reason>"` (or `ana issue ready`) writes `deviatedAt` and `deviatedFrom` on the issue (the date, and the outermost milestones active then; only the CLI writes them, never by hand), logs it, and appends a line to `.ana/roadmap/deviations.md`, which the planner reads when it revisits the plan. Inside an autopilot run (`ANA_RUN_DIR` set) `--deviate` is refused: a one-time thing is the human's call in a conversation. A deviation lasts as long as the plan it left: when every milestone it names has ended, the issue is off the plan again. As a cue for a session that forgot to check, `ana issue start <id>` and `ana issue ready <id>` for the worker print one note when the issue is off the plan, naming the active milestones and both flags, and go ahead. Filing (`ana issue new`), readying an item for another agent, and starting work already under way print nothing. The daemon never holds an item over the plan, and unattended runs do no reminding.

| Command | What it does |
|---|---|
| `ana roadmap` | Lists the milestones, active ones first, then upcoming, draft, inactive (locked and open but missing a date the check reports), ended, done and dropped: `id  where it stands  kind  span  title`, and `in <parent>` for a nested one. Names a file that does not parse. `--today YYYY-MM-DD` answers for another day. With no `.ana/roadmap/`, says there is none and exits 0. |
| `ana roadmap check` | Reports a file that does not parse, a goal milestone without `reviewBy`, a date milestone without `ends` or ending before it starts, a milestone without `starts`, a `parent` with no file, and an open milestone under a done or dropped parent. Exits 1 when it reports anything, 0 on a clean roadmap. |

## Learnings and mistakes

A learning and a mistake are one event. An approach failed, another was tried, and the right approach is now known. Record it when the lesson is non-obvious: a tool quirk, a flag, an environment behavior, or a convention of this codebase. Skip typos and anything a developer would already know.

Record that event before you continue, in both files, under the same slug.

`.ana/learnings.md` is the story, in markdown, so a person can read what was tried and why the right approach works. Append:

```markdown
## YYYY-MM-DD — short description
**Project:** `<cwd>`
**Task:** one sentence

**[slug]**: What was tried first and why it failed. What the correct approach is and why it works.
```

A lesson about this codebase goes in `.ana/learnings.md`. A lesson that applies to any project goes in `~/.claude/learnings.md`.

`.ana/mistakes.json` is the counter. It is JSON so a hook can match a slug, add the project count to the global count, and rank the results. Each entry has `slug`, `text`, `count`, `first_seen`, and `last_seen`. `text` is one sentence: the wrong approach and why it failed, then the correct approach. The same slug increments `count` and refreshes `text` and `last_seen`. A new slug starts at 1. Project mistakes go in `.ana/mistakes.json`. Mistakes that apply to any project go in `~/.claude/mistakes.json`.

The ranked counts constrain the work. Do the task the way the highest entry's `text` says. Open the learning with the same slug when you need the story of what was tried.

## Done and daily notes

These files are separate from the session-start read. Open one when an occasion below applies. Each file is created on the first write.

Open work lives in `.ana/issues/`, and nowhere else. `.ana/todo.md` is retired: do not add lines to it, and do not read it as open work. An older project may still hold one; leave it on disk as it is.

`.ana/done.md` is the personal finish log. Each line is the day it finished, from `date +%Y-%m-%d`, what finished, and the issue it closed when there was one. Put the newest line directly under the heading, above older lines. Leave older lines as they are. Work that finishes with no issue does not get a line.

`.ana/notes/YYYY-MM-DD.md` is the day's record. The file name and the heading are that date, from `date +%Y-%m-%d`. New bullets go at the end. Worth a line: a decision, an outcome, a blocker, a pick, or a finish.

Suggest a GitHub issue when `origin` is a GitHub remote and someone else might need the ticket. File it only after a yes. Personal work, whatever its size, is an issue: write `.ana/issues/NNNN-short-kebab.md`. Create it with `ana issue new <short-kebab> "<title>"` (add `--state` or `--severity` as needed), then fill in the body. It takes the next four-digit number (counting `deferred-` files and the closed ones in `.ana/issues/closed/`) and creates the file under a lock. Never pick the number yourself: sessions that each took "the highest plus one" and wrote the file later ended up sharing it. `ana issue index` fails, naming the files, when two of them share an id.

An issue file starts with flat YAML frontmatter, one `key: value` per line, then the body:

```markdown
---
id: "0007"
title: One sentence naming the problem
state: backlog
severity: medium
---

# 0007 — One sentence naming the problem

**Summary:** why it matters.
```

The frontmatter is the record the autopilot reads; the body is for people. `id` (quoted, four digits) and `title` match the file and its heading. `state` is one of `backlog` (waiting for prioritization), `ready` (its assignee's turn), `in-progress` (its assignee is on it), `split` (a parent whose parts carry the work) and `done` (closed). `proposed`, `review`, `blocked` and `deferred` are states from before the ready + assignee model: an item in one is invalid, and the error says to run `update-ana-projects --apply`, which migrates it. `severity` is optional: `low`, `medium`, `high`, or `critical`. It is impact: how bad the problem is. Three more keys are optional and describe the work. `type` is `bug`, `enhancement`, `feature`, `task`, or `epic`. `priority` is urgency, `0` to `4`, `0` most urgent: how soon it should be done, which is not how bad it is, so judge it apart from `severity`. Unset sorts after every number. `size` is effort in story points: `1`, `2`, `3`, `5`, `8`, or `13`; `13` means too big for one run, so split it. Set them when filing: `ana issue new <slug> "<title>" --type <type> --severity <impact> --priority <0-4> --size <points>`. An omitted key is valid; a blank, misspelled or out-of-range one is an error. An older file may carry a `priority` outside `0` to `4`: `update-ana-projects --apply` clamps a number above `4` to `4`, and moves any other value (`high`, `P2`) to `legacyPriority`, kept as written, so the item reads and nothing is lost. Other keys (`branch`, `baseBranch`, `reviewVerdict`, `shipMode`, `shippedAs`, `shipBlocked`) are written by the agents that own them; keep any key you did not set. `filedBy` and `filedIntent` say where the item was born, and only `ana issue new` writes them, never by hand: inside a session it stamps that session (`claude:<session id>`, or the engine of the session variable it found; `--session <id>` names one when no variable does) and the session's intent id from the agent registry, adds a `**Found via:**` line under the Summary with the intent's title and the session's latest decisions, and leaves a `done` note on the session naming the item; inside an autopilot run it stamps `run:<run>` instead. They never change afterwards: `coordinatedBy` is the session following the item now. When the registry cannot answer, only the intent is left out. `assignee` says whose turn a `ready` item is: an agent name (`worker`, and an unassigned ready item is the worker's; `reviewer` for an item in review; `shipper` for an approved one), or `human` when it waits on the human (a question, with its `inbox` entry; a task of theirs, with its `blockedBy` reason and no question; an approval, after a pass; or an item an agent proposed, to accept into the backlog or close). On an `in-progress` item it is who is on it, `interactive-session` for a session the human drives. When you mark an item `ready`, set `assignee: worker` unless it is for another agent. After that, `assignee`, `handedBy`, `handoffs`, `takenBy`, `inbox` and `answered` change only through `ana issue take <id>` and `ana issue hand-over <id> --to <agent|back|human>`, never by hand. A run that is reviewing or shipping an item records it with `ana issue working <id>`; that writes the issue onto the run and does not take it. `approved: YYYY-MM-DD` is the approval to ship a reviewed item, and `approvedBy` says who gave it: `agent` when the reviewer sets the date, `human` when the human does. The same edit sets both. The human sets them, and a session sets them only when the human says so for that item. The reviewer may set both on a pass only when the effective ship mode is `ship` and `.ana/boundaries.md` says the reviewer may. On a fail, both keys are removed. The shipper never sets either, and does not ship unless `approvedBy` is `agent` or `human`. The project's default is `shipMode` in `.ana/settings.json`: exactly `ship`, or `human` when the key is missing or any other value. An item's own `shipMode: human` requires the human even when the project says `ship`. An item that says `ship` does not skip the human when the project is human. `reviewMode` in the same settings file is how work reaches the reviewer: exactly `pull-request`, or `issue` when missing or any other value; `update-ana-projects` does not add either key. `dependsOn: "NNNN"` (comma-separated for several) says the item builds on another item's unshipped work; it is never shipped before them. `dependsWhy` gives the reasons, as `id: reason; id: reason` (`dependsWhy: "0012: needs its parser; 0015: edits the same table"`). A dependency with no pair there has no reason, and a piece not in that form is ignored. `dependsOn` stays the only list that holds an item: `dependsWhy` only explains, and an id named there but not in `dependsOn` holds nothing. `blockedBy` is optional: one line saying what an open item waits on. When there is a reference, the line starts with it (an inbox entry as `inbox <entry id>`, another issue as `<project> <id>` or `<id>`, a pull request as `<owner/repo>#<n>`), then ` — ` and a few words. Without a reference it is a few words (`Cursor usage limit — resets 2026-12-19`). The daemon never reads it for routing. Handing an item to the human is assigning it to `human` with a reason: `ana issue hand-over <id> --to human --blocked-by "<line>"`, adding `--inbox <entry>` only when there is a question, or `ana issue ready <id> --assignee human --blocked-by "<line>"` for a backlog item. With `--inbox` and no `--blocked-by`, the line is `inbox <entry> — <the entry's title>`; with neither, the command refuses. An item assigned to `human` with no `inbox` stays there until someone moves it: the daemon has no answer to watch. `ana issue blocked-by <id> "<line>"` sets it on an open item; `ana issue blocked-by <id> --clear` removes it. `blockedBy` is removed when the work moves again: when the daemon routes the human's answer back, on `ana issue take` and `ana issue start`, on a hand-over that is not to `human`, when the item goes to review, and when the item closes. A session resumed by the human's answer, or one they are chatting in, sets `blockedBy` while it waits on them, mid-work waits included (approving a take, picking between options), and clears it with `ana issue blocked-by <id> --clear` as its first step once they answer. The herdr Issues panel and the web Issues page count a `ready` or `in-progress` item with a `blockedBy` line under Waiting, not Ready or In progress, so a held item with no line reads as being worked; an item assigned to `human` counts under Human, line or not. The one wait that gets no line is a passed review waiting on the ship approval. When an item assigned to `human` with a `blockedBy` line is moved to an agent, the line is kept as `humanReason` and the move logs `kept humanReason: <line>`. An agent handed an item carrying `humanReason` asks the human to confirm before any work: "this requires you because <line>; are you sure you want me to work on it?", with the choices `work` and `keep`, then hands the item back to `human` with that question and stops. On `work` it runs `ana issue human-reason <id> --clear` and works; on `keep` it hands the item back with `--blocked-by "<the humanReason line>"`. `milestone` names the roadmap milestone the issue serves, or `maintenance` for a bug ("The roadmap"). `tags` is an optional comma-separated list of slugs on the issue (`visual`, `needs-a-look`); `ana issue new` has no flag for it, so add `tags:` to the new file's frontmatter. The text is kept as written. Empty pieces are dropped, and the same tag twice is kept once. A project can list its labels as `labels` in `.ana/settings.json`, a map from tag to description; then pick tags from that list. A tag outside it is a validation warning, not an error, so existing tags keep working. A project with no `labels` takes any tag. Body fields, omitting any that do not apply: Summary, Severity, Area, Repro, Root cause, Impact, Suggested fix, Found via. Summary is the why. Found via is the source. Do not write a `**Status:**` line; `state` replaces it. `## Log` in the body is the history, one line per change, newest last. Write each line with `ana issue log <id> "<what happened>" --as <who>` (inside an autopilot run, `--as` defaults to the run's agent), which appends `- YYYY-MM-DD HH:MM — <who> — <what happened>` in local time and creates the section when it is missing. Do not write Log lines by hand. Older date-only lines stay valid. Frontmatter keeps the current state only. An older file may carry `**Status history:**`, which is history only.

Close with `ana issue close <id>`: it sets `state: done`, `closedAs: completed`, and moves the file to `.ana/issues/closed/NNNN-….md`, under the same name. `--as discarded` closes work that will not be done, and `--as deferred` work that is not for now. Closed work is read there; the index links it. An older project may still hold `closed-NNNN-….md` files in `.ana/issues/`: they are read as closed too, and `update-ana-projects --apply` moves them into `closed/`. Defer with `ana issue close <id> --as deferred`, writing in the body the reason and what would un-defer it. An older project may still hold `deferred-NNNN-….md` files or `state: deferred` items; `update-ana-projects --apply` closes them as deferred. Reopen the same work by moving or renaming the file back into `.ana/issues/` under its open name, and setting the state. After any change to an issue file, regenerate the index: `ana issue index` (or `python3 ~/projects/ana/agent-layer/scripts/ana_items.py index .ana/issues` where `ana` is not installed). It rewrites only the tables between the `ana:index` markers in `index.md`; hand-written text around them stays. The Open table's `Runs` column says whether an item can be worked now: `alongside` when nothing in its `dependsOn` still holds it (every dependency has shipped or passed review), or `waits for NNNN: <reason>` for each dependency that has not passed review yet, the reason taken from `dependsWhy` (just `waits for NNNN` when it gives none). A dependency with no file reads `NNNN has no file`, and one closed other than as completed reads `NNNN will not ship (closed as <how>)`; several are joined with `; `. When the item carries `blockedBy`, that cell also reads `waits on: <line>`, after any dependency waits, joined with `; `. Never edit those tables by hand. Personal notes stay in `.ana/`.

When a completed-work report missed intent, file a linked corrective issue using the citation shape in `agent-layer/templates/corrective-issue.md` (inbox entry id / `reportInbox`, original issue or PR, tested commit / `reportCommit`, what missed the intent); leave the original report and inbox post unchanged. V1 is chat or `ana issue new`; an inbox “file correction” action is deferred to agent-tools.

### What makes a good issue

Whoever files an issue applies these rules while writing it; the project manager checks open items against them when it assesses.

1. **One issue is one change.** One agent can do it in one run, one review can check it, and it can ship on its own. If two parts could ship without each other, they are two issues.
2. **It says when it is done.** An issue that can be `ready` has a `**Done criteria:**` list. Each criterion can be checked by someone other than its author, and says how: a test, a command, a page to look at. If the project defines testing levels, it names the lowest one that proves the criterion.
3. **It has no open question.** A question that blocks the work goes under `**Open questions:**`, naming who answers it (the human, or research). An issue with an open question is not `ready`.

**New-shape items.** An item with a `## Eval` heading is in the new shape (`## Requirements` as `R-n`, `## Out of scope`, `## Affected areas`, `## Decisions`, `## Eval`; the shape is in `~/projects/ana/docs/superpowers/specs/2026-12-13-session-coordinator-and-issue-writer-design.md`, section 6). It follows rules 1 and 3, and these in place of rule 2. Every requirement is covered by at least one check, and every check names the requirements it covers (`E-n (covers R-…)`). A check gives a pass or fail without the person running it having to judge: exact steps, exact expected result. If the project defines testing levels, each check names the lowest one that proves it. A check that needs a human's taste is typed `manual` and says what to look at. The eval scales with `size`: a size-1 item may have one requirement and one check, and a page of eval on a one-line fix is wrong. An item with an open question, or with anything under "Decided by the writer — please confirm", is not `ready` until the human confirms or overrules it; confirming moves the line under "Agreed with Tiago". A `type: bug` item is not `ready` until its E-1 is a `command` or `test` check, or a `page` check for a bug only a page shows, recorded as failing on the base branch (`Fails on <branch> at <short sha>: <what was seen>`), or the human has said it may go ahead without one; the issue writer runs that reproduction before it writes E-1. The eval is frozen when work starts on written checks: the worker's `ana issue take`, or a session's `ana issue start`, records `evalHash` once the `## Eval` has a check line (the empty skeleton records nothing); a deliberate change after that is re-frozen with `ana issue eval-freeze <id>` by anyone but the worker, and a `changed` eval fails review until someone re-freezes it. When the reviewer could not run a `manual` check itself, it may not approve the item with `--approve`: the item waits for the human's approval. Old items keep their `**Done criteria:**`, every agent reads either shape, and nothing rewrites existing items.

Signs an issue should be split: its done criteria (or, for a `## Eval` item, its requirements and checks) fall in different parts of the project or are different kinds of work (documentation, a new tool, a UI change); it has more than about four done criteria (or, for a `## Eval` item, more than about four requirements); its suggested fix is a numbered list whose steps do not need each other; it says "optionally" or "also"; or one part needs a heavier proof than another (a live environment against unit tests), so the light part would wait on the heavy one.

**Splitting.** File each part with `ana issue new <slug> "<title>" --parent <id>` (plus `--state ready --assignee worker` when it is ready). The first part turns the original into `split`: it stays as the parent and keeps the why, and nobody works on it. Each part has its own done criteria (or, for a `## Eval` item, its own requirements and eval), and `dependsOn` on a sibling when order matters. An item that depended on the parent is pointed at the part it actually needs. A worker that finds an item too big for one run does not start it: it writes the parts it would split it into, and hands it to the project manager. When the last part closes, the parent closes too (`ana issue close` does it, and so does the autopilot); `ana issue index` flags a finished split left open, a split with no parts, and a part whose parent is missing.

| Occasion | What to do |
|---|---|
| Work is named and is not being done now | File an issue with `ana issue new` (`backlog` unless the human says it is ready), with why in its Summary. Suggest a GitHub issue only under the rules above |
| An issue is picked | Start it with `ana issue start <id>`. Append `- Picked: item` to today's note. If that Picked line is already there today, do not add another |
| An issue is finished | Close it with `ana issue close <id>`, or `gh issue close` for a GitHub issue. Insert the dated line at the top of `done.md`. Append `- Done: item` to today's note |
| Work finishes that had no issue | Append one factual line to today's note. Leave `done.md` unchanged |
| A decision, outcome, or blocker is worth keeping | Append one factual line to today's note |
| An issue is consciously not-now | Defer it with `ana issue close <id> --as deferred`, the reason in its body. Append `- Deferred: item — why` to today's note |

Read the open issues (`ana issues`, or `issues/index.md`) when choosing work, or when asked what is open. Read today's note when continuing today's work, or when asked what happened today. Read another day only when that day is the subject. Read `done.md` before inserting a finish, or when asked what we finished. Read a linked issue when the line has one, or the edit needs the body. Read `issues/index.md` when filing, closing, or deferring a local ticket.

## Model routing and stalled-run diagnosis

### Personal-project routing policy

For **tjdsneto-setup, ana, agent-tools, goflow, tray, obra-manager and cockpit**, the human's required order for every existing agent is **Cursor Auto → DeepSeek Flash → Codex → Antigravity → Claude Code Opus**, i.e. `engine: cursor, model: auto` with `fallbacks: deepseek/deepseek-flash, codex/gpt-6.2-sol, agy/gemini-4-hydrogen-high, claude/claude-opus-5-5`. DeepSeek is Flash, not Pro, since 2026-12-15 (the human's choice, for cost). **DeepSeek is off for every ana project since 2026-12-17** (the human's choice: unattended runs used up the credits they buy for the Hermes bots). The `deepseek` and `dsh` engines sit under `disabledEngines` in `autopilot/config.json` instead of `engines`, so dispatch skips them as "engine not configured" and the next candidate runs. Leave them in the chains. Move them back into `engines` only when the human says DeepSeek is on again. Include disabled agents when updating routing, but preserve their `enabled` value. This policy belongs to each agent in each named project, not to a central Agent Tools configuration; do not extend it to company projects or change interactive-session models.

### Changing a chain

1. Inventory `.ana/agents/*/agent.md` in every requested project and read its `.ana/settings.json`. Show the exact destination paths and scope before a bulk edit so per-agent routing cannot be mistaken for global harness configuration.
2. Discover the real ids, don't guess: `agt harnesses` is the canonical enabled registry (which harnesses and engines exist, their providers and project-agent targets); `agt models list [engine…]` shows what each enabled harness accepts (live or cached, alias-vs-canonical), and `agt models probe ENGINE/MODEL` proves one id generates. An engine absent from `agt harnesses` cannot be set on an agent. Use the bare DeepSeek API id — `deepseek-v4-pro`, not `deepseek-v4-pro[1m]` (`[1m]` is a Claude Code context hint, not an API id). Distinguish the provider from its CLI: Ana's `deepseek` engine invokes `claude-deepseek` (Claude Code using DeepSeek's API), which is not the Anthropic Claude fallback, and the native `dsh` CLI is not a drop-in for it.
3. Set each agent's `engine` and `model` to the first candidate and `fallbacks` to the remaining ordered `engine/model` pairs. Preserve role instructions, boundaries, permissions and enabled state. Correct any prose in the definition that still describes a conflicting order.
4. Check `.ana/settings.json` → `autopilot.engines`: it is an eligibility filter, not the chain. Where explicitly enumerated, permit the engines required by the agent chains; an omitted provider can otherwise be skipped despite appearing in `fallbacks`. Do not create a project restriction merely to express ordering.
5. Parse and count the resulting definitions with Ana's loader, then `ana dispatch test <project> <agent>` — it shows the candidates in order, the skip reason for each, and cross-checks each against the `agt models` catalog. While DeepSeek is on, confirm `deepseek` is pickable (not "engine not allowed"); while it is off, its skip reason is "engine not configured". Confirm the order is Cursor → DeepSeek → Codex → Claude. Distinguish saved routing from runtime selection and successful execution. Do not launch real work solely to validate a configuration change.
6. Separate definition/settings edits from daemon-code changes when deciding whether an install or restart is needed. Report any remaining activation or validation step explicitly; a partial frontmatter edit is not a completed rollout. If interrupted, report which files changed and which steps remain without silently resuming a wider rollout.

### Auditing model selection and API spending

1. Separate Ana unattended runs from Hermes bots, interactive CLIs and editor sessions before attributing a shared provider balance; they can use the same key with different model policies. A cheap bot default does not establish which model Ana uses.
2. Inventory projects from the registry and parse `.ana/agents/*/agent.md` with Ana's loader. Record primary engine/model, ordered fallbacks, enabled state and the project's engine eligibility filter; include disabled definitions in the inventory but distinguish them from consumers. Do not change routing during a read-only audit.
3. For a bounded time window, aggregate `.ana/runs/*/meta.json` by project, role and actual engine/model, preserving the trigger/selection reason. Save the collected records before counting; report the window, collected count and unreadable/missing records. Configured fallback models and models actually selected are separate findings.
4. Inspect matching `output.json` records for `modelUsage`, `usage`, `num_turns`, `is_error`, API status and final result, with `stderr.log` for corroboration. Treat `subtype: success` as insufficient when `is_error` or the final result reports a provider error. A run can name several candidate issues without completing any of them.
5. Treat launcher-reported dollar totals as estimates until reconciled with the provider. In particular, `modelUsage.*.costBasis: unknown` and an unrecognized-model warning do not establish actual DeepSeek charges. Use uncached input, cache reads/writes and output separately when estimating; model token shares are not input/output shares.
6. Compare spend against accepted deliveries, retries and repeated reviews, not just calls or a night's runtime. Do not project a lightly used balance across an unattended workload or recommend Flash as an equivalent replacement for Pro without a comparable task test. Present the measured selection first, the cost-attribution gaps second, and any routing/budget change as a separate proposal.

### Diagnosing apparent lack of progress

1. Read the issue's current state, then inspect `ana runs` and the latest relevant `.ana/runs/<run>/meta.json`, `output.json` and `stderr.log`. An issue still in `ready` does not establish that no worker tried it; failures can happen before `ana issue take`.
2. Read each run's actual engine/model and selection reason before explaining fallback behavior. Trace skipped candidates to configuration, eligibility, budget answers or cooldown state. Treat budget `unknown` as unknown, not proof of exhausted quota. Distinguish a provider's reported reset from Ana's retry/cooldown deadline.
3. Inspect tool denials and the final result even when the process exited zero. A run can finish normally without taking the issue, writing its report or doing useful work. Treat a worker's proposed root cause as a hypothesis until checked against the launch command and code.
4. Distinguish a running daemon from a productive worker. Report the demonstrated failure and its scope; do not restart the daemon, broaden permissions, enable paid overage or rewrite cooldown state merely to make a retry happen.

## Dispatching a project's agents

Each agent (`.ana/agents/<name>/agent.md`) is also installed in the project (by the autopilot) under the name `<name>`, in every **enabled** harness whose engine any agent names in `engine` or `fallbacks`: `.claude/agents/<name>.md` for Claude Code, `.cursor/agents/<name>.md` for Cursor, `.codex/agents/<name>.toml` for Codex, `.agents/agents/<name>/agent.md` for Antigravity (a custom subagent), and `.dsh/skills/<name>/SKILL.md` for DeepSeek Harness (a skill: load it to take the role, or hand its text to a subagent). Claude Code and Cursor also get a slash entry, `.claude/skills/<name>/SKILL.md` and `.cursor/skills/<name>/SKILL.md`: typing `/<name>` makes the current session take that role. A harness dir exists only when one of its engines is used, so the agent's chosen engine always has its copy. When the human wants work done in one of those roles (for example "have the reviewer look at 0131"), dispatch that subagent, or load or hand over that skill, with the task rather than doing the role yourself. It reports back in its final message; relay what it says, and any question it raises for the human. To take the role in this session instead, type `/<name>` in Claude Code or Cursor.

What an agent keeps for others is in `.ana/agents/<name>/` (for example the project-manager's weekly plans in `.ana/agents/project-manager/plans/`); read those first when the answer may already be written down. To ask an agent about one of its unattended runs in that run's own session, `ana ask <project> <agent> "<question>"`.

## Agents are standing roles

An agent in `.ana/agents/` is a role the autopilot runs for the life of the project (project-manager, worker, reviewer), not a way to schedule one session's task. Do not create an agent, and do not turn one on or off (`enabled`), unless the human asks for that agent by name. When they do, start from a template: `ana agent templates` lists them (worker, reviewer, shipper, project-manager, issue-writer, visual-bug-finder, and two roles a session the human drives takes, which the daemon never starts: `coordinator`, with `/coordinator`, to decide with them and hand work to the other agents, and `planner`, with `/planner`, to write the compass and the roadmap with them), and `ana agent add <name>` copies one into `.ana/agents/<name>/`, turned off, with its origin in `template.json`. The copy is then the project's own: fill in its "This project" section, fit its tools, and turn it on when they say so.

The shipper runs the tests on the default branch before it merges (the baseline), then merges and runs them again. A baseline failure stops it before any merge. A re-test that fails after the merge is not a stop by itself (Tiago, 2026-12-21). The shipper undoes the merge, works out the cause, and tries to fix it, at most three times on the same ship: in the environment (for example, running the suite again once the machine's load drops), or on the item's branch, never on the default branch. It records each attempt under `## Ship fix (YYYY-MM-DD)` in the item. A fix that keeps the approved behaviour ships without a new review. A fix that would change it goes to the worker with the diagnosis. The shipper asks Tiago, and sets `shipBlocked`, only when the fix would conflict with the approved change or the item's intent, when the cause needs information only he has, or when the failure is still there after three attempts. A merge conflict never sets `shipBlocked`: the shipper resolves compatible sides or hands the item to the worker.

`.ana/app-map.md` is the drift-resistant map of a visual app (entry URLs and Discover pointers into route/menu sources). The `visual-bug-finder` agent reads it; workers update it when they add a surface. `visualBugFinder.promotion` in `.ana/settings.json` is `inbox-all` (default), `inbox-critical`, or `auto-ready`.

When the human asks a session to keep working on something overnight or while they are away, the session does that work itself. To survive rate limits and sleep, register it with the `session-waker` skill (`agt waker`). If the work will outlive the session, leave it as items (`.ana/issues/`) or a handoff, not as a new agent. Backlog work runs unattended through the existing roles: an item in `ready` is picked up by the worker.

## What introducing `.ana/` creates

- `.ana/settings.json` — `{"version": 1}` until real properties exist. Do not invent keys.
- `.ana/learnings.md`
- `.ana/boundaries.md` — what no session or agent here may do, or may do only with the human. It has two sections, and each rule goes under the one that says whom it binds. `## Every session` binds every session and agent, a session the human is chatting in included. `## Unattended runs` binds only runs nobody is chatting in, and those runs follow both sections. A session is unattended when `ANA_RUN_DIR` is set (an autopilot run), when `CLAUDE_CODE_SESSION_ATTENDED` is `0`, or when it was started headless (`claude -p`, `codex exec`) or resumed by the inbox or a waker and the human has not written in it since. A session the human is chatting in is attended (Claude Code sets `CLAUDE_CODE_SESSION_ATTENDED=1`). A session that cannot tell follows both sections. A new project starts with both headings and no rules. A file from before the split (neither heading) bound every session. `update-ana-projects --apply` puts it under `## Every session` and moves its headings down a level, and says so. A file it cannot sort safely (one with comments, code fences, HTML, unusual headings or only one of the two headings) it leaves as written and prints a `WARNING:` naming the line; sort that one by hand. Moving the rules that bind only unattended runs is the human's call.
- `.ana/mistakes.json` — creating it opts the project in. The Claude stop hook then writes project-scoped mistakes here.
- `.ana/errors.json` — not created up front: the first `ana error add` writes it ("The error registry").
- `.ana/roadmap/` — not created up front: the planner writes its milestone files ("The roadmap").
- `.ana/memory/` — Claude's auto-memory, via `autoMemoryDirectory` in `.claude/settings.json` or `.claude/settings.local.json`. Claude does not discover `.ana/` by itself.
- A SessionStart hook that runs `inject-mistakes`.
- `tmp/` where the project is a git repo, gitignored.
- `.claude/rules/ana.md` (`ana_rules.py`), which Claude Code loads in every session started in the project or any folder below it (child repos included), in headless runs and in subagents. It says the folder is an ana project and where its mistakes and learnings are, carries the project's compass (`.ana/compass.md`, whole) when there is one, and carries a copy of `.ana/boundaries.md` when there is one, saying whom each section binds and how a session tells it is unattended. Ana and the autopilot keep it in step; edit `.ana/compass.md` and `.ana/boundaries.md`, never the copy. Kept out of git through `.git/info/exclude`. A `CLAUDE.md` is never written to.
- Nothing per project for Codex: it reads instruction files only from the git root down, so it would miss that file. `install-plugins` appends a SessionStart hook to `~/.codex/hooks.json` that runs `agent-layer/scripts/session-rules codex`, which finds the registered project above the session's start folder and gives the session the same text. Codex asks once to trust the new hook. Autopilot runs on every engine get the compass in their preamble, pasted for engines other than Claude, as the boundaries are.
- On a personal wrapper with no `CLAUDE.md` yet, a personal stub. An existing `CLAUDE.md` is never overwritten.

## Layouts

| Layout | When | Claude hook config | `.ana/` itself |
|---|---|---|---|
| **wrapper** | cwd is not a git repo | `.claude/settings.json` | unversioned |
| **local** | cwd is a git repo | `.claude/settings.local.json` | `.ana/` and `tmp/` added to the repo `.gitignore` |
| **wrapper-git** | personal wrapper under your own git | `.claude/settings.json` | tracked. Pass `--layout wrapper-git`. Child repo dirs, `tmp/`, the issues lock (`.ana/issues/.lock`) and the run records (`.ana/runs/`) are ignored. |

`auto` picks wrapper or local. `wrapper-git` does not add a remote. Pushing company-derived notes to a personal GitHub account needs an AM SOP decision first.

## Run it

```bash
python3 "$HOME/projects/ana/agent-layer/scripts/apply-ana-project" --dry-run
python3 "$HOME/projects/ana/agent-layer/scripts/apply-ana-project"
```

Idempotent. Re-running reports "already applied" and changes nothing.

## Registry

`agent-layer/registry.json` lists every ana project this protocol has been applied to. Each entry has the project path, the layout, and the protocol version last applied.

```bash
python3 "$HOME/projects/ana/agent-layer/scripts/update-ana-projects"
python3 "$HOME/projects/ana/agent-layer/scripts/update-ana-projects" --apply
```

The first command prints what an update would change. `--apply` performs those changes. They are the same additions `apply-ana-project` makes. Learnings, mistakes, memory, and an existing `CLAUDE.md` stay as they are. `settings.json` gains no keys.

## The ana command

`ana` is the command for an ana project and for the daemon that runs them. `./agent-layer/install` links `~/.local/bin/ana` to `cli/ana`. Run it inside a project and it uses the nearest `.ana` above the current folder. On `ana issue`, `--dir` is the issues folder. On `ana issues` and `ana agent add`, `--dir` is the project root. Flags for the daemon (`--config`, `--state`, `--registry`) come after the verb.

A run the daemon started already has `ANA_AGENT` and `ANA_RUN_DIR`. `take`, `hand-over`, and `working` read those, so a run passes no `--as` and no `--run`.

### Issues

`ana issues` lists the open issues, leaving out closed ones. The order is ready, in-progress, split, backlog, and within a state the lowest `priority` number, then the lowest id. A line is `id  state  assignee  title`. The assignee is who a ready item waits for, and the agent handling an in-progress one. `--state` keeps only the named states: repeat the flag, or comma-separate them (`--state ready,in-progress`). Any state is valid, including `done` and `deferred`. `--tag` keeps issues that have any of the named tags: repeat the flag, or comma-separate them (`--tag bug,cli`). An empty piece is an error. `--group tag` prints a heading per tag, A to Z, and the same issue lines under it. An issue with two tags is listed under both. Issues with no tags go under a last heading, `untagged`.

| Command | What it does |
|---|---|
| `ana issue new <slug> "<title>"` | Creates the next id under the lock. `--state` defaults to backlog, `--severity` is optional, `--parent <id>` files a part and turns the parent into `split`, `--assignee` names who a ready item waits for, `--milestone <id\|maintenance>` links it to the milestone it serves (a part inherits its parent's). Fill the body after. |
| `ana issue index` | Rewrites the generated tables in `index.md`; the Open table's `Runs` column reads `alongside` or `waits for NNNN: <reason>`. Fails, naming the files, when two files share an id. |
| `ana issue close <id>` | Sets `done` and `closedAs` (`--as completed`, the default, `discarded` or `deferred`) and moves the file into `.ana/issues/closed/`. The last open part closes its parent too. Inside a run, records the id on that run. |
| `ana issue take <id>` | A ready item becomes `in-progress`, assigned to this agent, `takenBy` this run. Refuses an item that is not ready, or one assigned to someone else. Records the id on the run. |
| `ana issue start <id>` | In a session the human drives: any open item becomes `in-progress`, `assignee: interactive-session`, `takenBy` the session (`--session`, default `$CLAUDE_CODE_SESSION_ID`), and resets the hand-over count (`handoffs`) to 0. Refuses inside an autopilot run, and on a done or split item or one another session holds. An issue off the plan goes ahead with a one-line note; `--milestone <id>` links it and `--deviate "<reason>"` records a one-time thing ("The roadmap"); `ana issue ready` for the worker does the same. |
| `ana issue working <id>` | Records the id on this run and leaves the item as it is. A review or a ship calls it once the item is chosen. |
| `ana issue log <id> "<what happened>"` | Appends `- YYYY-MM-DD HH:MM — <who> — <what happened>` at the end of the item's `## Log`, creating the section when missing. `--as <who>` names the actor; inside an autopilot run it defaults to `$ANA_AGENT`. Refuses an unknown item. |
| `ana issue hand-over <id> --to <agent\|back\|human>` | Hands the item on. `back` returns it to `handedBy`. `--to human` needs a `blockedBy` line: `--blocked-by "<line>"`, or `--inbox <entry>`, the question that asks the human, whose title becomes the line when `--blocked-by` is omitted. `--inbox` is optional: a task of theirs needs no question. A move from `human` to an agent keeps the line as `humanReason`. |
| `ana issue blocked-by <id> "<line>"` | Sets `blockedBy` on an open item in any state, and logs `blocked by: <line>`. `--clear` removes it and logs `blockedBy cleared`. For a session that keeps the item `in-progress` while it waits on the human. |
| `ana issue human-reason <id> --clear` | Removes the kept `humanReason` line, once the human has confirmed that the agent may work on the item. |
| `ana issue review <id>` | Hands an item the caller holds to the reviewer. It first checks the item's `## Changelog` entry and leaves the item as it was when the entry is missing or empty, names a commit id or a test command, has a path in backticks or a folder path ending in a file name, or runs to three or more sentences. Other words that look like a file name or a folder are printed as warnings, and the hand-over goes ahead. |
| `ana issue changelog-check <id>` | Runs the same Changelog check on its own: prints every refusal and warning, exits 1 when there is a refusal, exits 0 with only warnings, and prints nothing and exits 0 when the entry is clean. Run it before `ana issue review`. |

### Runs

`ana runs` prints three sections: needs a look (failed or lost, started in the last day, and not yet marked looked), what is running, and the newest finished runs (`--limit`, default 8). A line names the issue the run took, after `take`, `working`, or `close` recorded it. `ana runs look <project/name>` (or a run folder, or `--all`) records that the run has been looked at: it leaves needs a look and stays in the history. The Now page has the same button. The needs-a-look skill reviews that pile and marks the runs its summary covered. `--poll` prints again only when the list changes, every `--interval` seconds (default 2). `--json` prints one object, or one object per line while polling. Ctrl-C stops a poll.

`ana status` prints the intensity, the running runs, and which projects and agents are on. `ana run <project> <agent>` starts that agent now, ignoring the schedule and the intensity; `--dry-run` decides without starting. `ana ask <project> <agent> "<question>"` resumes that agent's latest session; with no question it reads stdin. `ana tick` is one dispatch pass, and `--dry-run` only decides. The login service starts `autopilot/autopilot daemon`. `ana daemon` is that same loop. `ana service install` restarts the service after a change to the daemon or the item, registry, or rules code; `uninstall` and `print` are the other actions.

`ana intensity <off|low|medium|high|auto>` sets the manual lever. `--for 30m`, `--for 2h`, or `--for 1d` returns to the schedule when it ends; `--until-change` returns to it when the scheduled level next changes. `auto` returns now.

### Agents, claim, and the registry

`ana agent templates` lists the templates. `ana agent add <name>` copies one into this project, turned off, and records the origin in `template.json`. `ana agent install <project> <file>` copies an agent file into a registered project (`--name` overrides the name). `ana agent rename <project> <old> <new>` renames an agent, its runs, and the daemon's record of it. A run the daemon started cannot install or rename an agent.

`ana skills sync [project]` installs each of that project's agents as a subagent. With no project, it syncs every registered project. `ana index <project>` regenerates one project's issue index, by its registry name. `ana scan` finds `.ana` projects under `~/projects` and records them; `--base` names another directory.

Inside a run whose agent has `devEnv`, `ana claim <dir> --task "<what>"` claims a runnable directory (`--branch` optional) and `ana release <dir>` gives it back.

## Scripts

| Script | Role |
|---|---|
| `agent-layer/scripts/apply-ana-project` | create `.ana/` and point Claude at it |
| `agent-layer/scripts/update-ana-projects` | preview protocol updates on registered projects; `--apply` performs the additions |
| `agent-layer/scripts/inject-mistakes` | print the top mistakes at session start |
| `agent-layer/scripts/extract-learnings` | Stop hook. Project entries go to `.ana/`. Cross-project entries stay in `~/.claude/`. |
| `agent-layer/scripts/session-rules` | SessionStart hook for Codex (and Cursor, once its probe settles it): prints the registered project's rules and compass; prints the engine's empty output (nothing for Codex, `{}` for Cursor) in an autopilot run, outside a project, or on an error |
| `agent-layer/plugins/` | Claude, Codex, and Cursor plugins. `install` enables them. Each Stop hook runs `extract-learnings` |
