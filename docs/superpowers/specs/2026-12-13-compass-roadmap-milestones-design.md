# Compass, roadmap and milestones: the direction above issues — design

*From the brainstorm on 2026-12-13 (session 6fec8cdb-80f3-4daa-9213-b0bed9b96abc, intent "intent hierarchy above issues"). Decisions marked "Tiago" were his in that session; everything else is the brainstorm's proposal, marked "proposal". Tiago approved the design, proposals included, on 2026-12-13. The work was item 0121 and its parts 0122 to 0126, one per rollout step (section 7). On 2026-12-14 Tiago replaced the hard gate of 5.5 with a reminder in conversation (item 0142); the sections below say what changed. The provenance half of the idea is item 0119.*

## 1. Why

Issues are never created from nothing. Each one is a step toward something larger, and that larger thing serves something larger still: a direction for the quarter, and above it what the project is for. Today an ana issue keeps none of that. Its Summary is free text, `parent` only exists for the parts of a split item, and nothing points from an issue to a goal above it. Tiago often agrees mid-conversation to file an issue and, weeks later, cannot tell where it came from, what it was for, or whether it still makes sense to work on.

Two different things are missing:

- **Provenance**, looking back: the conversation and intent an issue was born in. Item 0119 covers it: `ana issue new` copies the filing session's intent from the agent registry onto the issue, and tells the session which issue it filed.
- **Direction**, looking up: what the issue serves. That is this design.

The question "does this issue still make sense?" is hard to answer a hundred times, one issue at a time, and easy to answer three times, one direction at a time. If every piece of work points at a live direction with a horizon, then when that direction ends or is dropped, all its issues come back for review together, and an issue that points at nothing is itself a signal.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Each ana project can state what it is for (mission, vision, values, beliefs) and what it is focusing on now, in a short file every agent on every harness has loaded (the compass).
2. A planner, working with Tiago, turns the compass into a roadmap: milestones over long, medium and short horizons, some ending on a date and some on a goal, locked when planned.
3. The project-manager reads the roadmap and links it to the backlog: it ties existing issues to milestones, files the issues a milestone is missing, and ranks the week from the active milestones.
4. Work outside the roadmap gets a reminder in conversation: the agent Tiago is talking to notices it and asks how it fits, and a one-time thing is recorded as a deviation. Nothing refuses or holds the work (revised in 0142).
5. Maintenance never waits on the roadmap: it has a reserved lane.
6. When a milestone ends or is dropped, its open issues come back for a decision as a batch.

**Non-goals**

- Planning above one project (Tiago's personal or cross-project direction). Agent-tools stays free of these terms (section 6).
- A web page for the roadmap, and showing an issue's milestone in the web app. Later.
- Linking the existing backlog by hand: the project-manager does it over its visits.
- Changing `.ana/boundaries.md`. (Tiago: "boundaries se mantém boundaries"; its purpose does not cross with this.)

**Anti-goals** (it would fail even if it technically worked)

- Ceremony: filing an issue requires filling the chain above it. Capturing an idea is never gated.
- Alert fatigue: a reminder so frequent that Tiago answers without reading. That is why capture is free and maintenance has its lane.
- The planner touching issues, or the project-manager writing the roadmap. Whoever writes the plan does not follow it.
- Friction: a check that blocks work Tiago has already decided to do (the reason the hard gate was removed in 0142).

## 3. Constraints

- Python 3 standard library for the daemon and the agent layer; tests are plain scripts.
- The daemon never judges: every check it makes is a pure reading of files and dates.
- A project owns its state: all of this lives in the project's `.ana/`.
- The files are the source of truth; the web app's Postgres tables are a copy.
- A bad value in one item must not stop `ana issues` for the whole project (a recurring lesson): a broken milestone link is a warning, not an error.
- Every always-loaded token is paid by every session on every harness, so the compass stays short.

## 4. Approaches considered

Where the roadmap lives:

1. **Its own files in `.ana/`, and the issue points at a milestone.** (Tiago picked this.) The planner writes only roadmap files, the project-manager writes only issues and the link. The "opa" and the end-of-milestone review become checks the CLI and the daemon can make on their own (since 0142 the off-plan check is a reminder the CLI only prints; the links still let it find off-plan work). Cost: a new file format, its validation, a small CLI, and later a web page.
2. **Milestones as issues of type `epic`.** Reuses the issue machinery (`parent`, index, web). Rejected: the planner would write issues, against the split Tiago chose; epics would sit in the backlog as if they were work; and a split parent closes when its last part closes, which is wrong for a milestone that ends on a date.
3. **Free text.** The roadmap is prose, the project-manager reads it and judges, nothing links an issue to it, and the "opa" lives only in agent instructions. Rejected: it is the case-by-case judgment that already fails, and nothing could find an orphan.

Names: Tiago chose the standard family (compass, roadmap, milestone) over a nautical one (compass, course, leg) and his own words (horizons, movements). "Plan" was avoided: the project-manager already writes weekly "plans".

## 5. The model

```
compass   .ana/compass.md            what the project is for, and what it focuses on now (always loaded)
roadmap   .ana/roadmap/<id>.md       milestones, nested by parent, over long / medium / short horizons
          .ana/roadmap/deviations.md the log of work that left the plan (the one file there that is not a milestone)
issue     milestone: <id>            the milestone the issue serves, or `maintenance`
```

### 5.1 Compass

`.ana/compass.md`, written by the planner with Tiago. Sections (Tiago): **Mission**, **Vision**, **Values**, **Beliefs**, and what the project is prioritizing now, pointing at the larger plan being followed, such as the quarter's. Proposal for that last part: a **Now** section of two or three lines and a pointer to the active top-level milestones, usually one ("This quarter: `2027-q1`, autopilot works without me reviewing everything"), which the planner rewrites at every lock.

It is loaded in every session and run, on every harness. How it reaches each harness is its own item, which Tiago will file once the compass is defined (Tiago). Two paths already exist and can carry it: `.claude/rules/ana.md` (written by `ana_rules.py`, loaded by every Claude Code session in the project) and the preamble the autopilot puts on every run. Proposal: keep it under about forty lines; an empty compass (only headings and comments) is not delivered, the way `boundaries_text` treats an empty boundaries file.

### 5.2 Roadmap and milestones

One file per milestone under `.ana/roadmap/`, the file name being its id. Milestones nest through `parent`: a quarter milestone holds the month or week milestones inside it. There are no fixed calendar levels; each milestone's span is its horizon (proposal; Tiago left the cadence open).

A milestone is either date-based or goal-based (Tiago: "both"). Proposed frontmatter:

```
---
id: 2027-q1
title: Autopilot works without me reviewing everything
kind: date               # date | goal
parent: ""               # the milestone it sits inside, if any
starts: 2027-01-04
ends: 2027-03-28         # date milestones: it ends on this day, whatever is left open
goal: ""                 # goal milestones: the outcome, stated so it can be checked
reviewBy: ""             # goal milestones: when the planner looks again if it is not reached yet
status: open             # open | done | dropped
lockedAt: 2026-12-20
lockedBy: claude:6fec8cdb-…   # the session that locked it, from the agent registry
---

## Why
Which line of the compass this serves.

## Done when
For a goal milestone, how to tell it is reached.

## Changes since the lock
- 2027-02-01 — ends moved from 2027-03-14 to 2027-03-28: <why> — planner session <id>
```

A milestone is **active** when it is locked (`lockedAt` set), its status is `open`, and today is on or after `starts` and, for a date milestone, on or before `ends`. A milestone not yet locked is a draft and is never active. That is a pure function of the file and the date, so the daemon and the CLI can both compute it. Several milestones may be active at once, top-level ones included (a goal milestone can overlap a quarter); nothing in the model needs a single active one. A goal milestone must have `reviewBy` (proposal), so a goal that is never reached still comes back; passing `reviewBy` is a reminder only (6.2) and does not end the milestone or hold its issues. A child milestone's activity depends only on its own file; `ana roadmap check` warns about an open child under a closed parent.

**Locked** means planned and committed: after `lockedAt`, changing a milestone's dates, goal or status goes through a planner session, and the change is written under its "Changes since the lock" with the session that made it. The roadmap's own history then shows how the plan moved.

A milestone file that does not parse leaves the issues that point at it off the plan, with a reason that names the file.

A small read CLI (proposal): `ana roadmap` lists milestones with active ones first, and `ana roadmap check` validates the files. Writing stays with the planner, editing the files.

### 5.3 The issue's link

One frontmatter key, `milestone`, naming a milestone id or `maintenance`. One milestone per issue, the most specific one (proposal). It is set by the project-manager on its visits, by `ana issue new --milestone <id>`, or by a session with Tiago. The parts of a split item inherit the parent's milestone. A missing key means unplanned: perfectly valid in the backlog. A key naming a milestone that does not exist is a validation warning.

### 5.4 Maintenance lane

Maintenance (breakage, bugs in what already works, keeping the system running) always has its own lane, which the reminder never questions (Tiago). An issue in the lane carries `milestone: maintenance`. No share of time is reserved for it (Tiago): a bug in the lane is always on-plan, and how soon it is done follows its `priority`, as today (the worker takes the lowest priority number first). A share would add nothing the worker acts on, ana has no unit to measure it in, and it would put a count of issue work into the planner's milestones, which do not know issues.

Who may put an issue in the lane (Tiago): anyone filing it, but only for `type: bug`. `milestone: maintenance` counts as on-plan only on a bug, so the lane cannot carry new work around the reminder; on any other type it is a validation warning and the item is treated as off-plan. The project-manager audits the lane on each visit and moves out what is not really maintenance.

### 5.5 Checking work against the plan: a reminder, not a gate

*Revised on 2026-12-14 (item 0142).* The first version of this section was a hard gate: with `roadmapGate` on, `ana issue ready` and `ana issue start` refused off-plan work, the daemon held the worker on it, and the project-manager asked Tiago about each held item through the inbox. It was built (0125, 0126) and then removed. Tiago, after reading what it did: that is stricter than he wants. The roadmap is there so he remembers it while deciding what to work on, and does not drift into unplanned work without noticing; it should never block work he has decided to do.

An issue is **on-plan** when it is a bug whose milestone is `maintenance`, or its milestone names an active milestone, or the issue carries a live one-time deviation. When no milestone is active at all, the plan lapsed and every issue is on it.

- **Filing is never checked and never asks.** `ana issue new` files anything, linked or not.
- **In a session Tiago drives, the agent checks new work against the roadmap.** Before it starts work with him, whatever its role (the planner, the project-manager, any other), it checks the work against the active milestones. When the work serves none of them, it says so in one line and asks how it fits: it serves a milestone and was never linked (`--milestone <id>`), it calls for a new milestone (planned with the planner), or it is a one-time thing. Then it goes on with his answer. The instruction lives in the generated `.claude/rules/ana.md` of every project with `.ana/roadmap/`, because every interactive session there loads it, and in the `ana-project` skill.
- **`ana issue start` and `ana issue ready` (for the worker) never refuse an off-plan issue.** They print one note naming the active milestones and the two flags, as a cue for a session that forgot to check, and go ahead. `--milestone <id>` links the issue on the same command and refuses an id that would not put it on the plan. `--deviate "<reason>"` records a one-time thing on the issue (`deviatedAt`, `deviatedFrom`, written only by the CLI), in its Log, and as a line in `.ana/roadmap/deviations.md`. Inside an autopilot run, `--deviate` is refused: a one-time thing is Tiago's call in a conversation.
- **Unattended runs do no reminding, and the daemon holds nothing over the plan.**

A deviation lasts as long as the plan it left: its record names the top-level milestones active when it was recorded, and it lapses when they have all ended. The item then joins the next end-of-milestone batch (5.6) like any other.

The planner reads `.ana/roadmap/deviations.md` at every lock: work that kept leaving the plan says something about the plan.

**When no milestone is active at all** (the plan lapsed before the next planner session), the reminder stays quiet, and the project-manager asks Tiago through the inbox to hold a planner session.

### 5.6 When a milestone ends

A date milestone ends on `ends`. A goal milestone ends when the planner marks it `done`. Any milestone can be `dropped`. From then on its open issues are off-plan (except those already under way). The project-manager's next visit brings them to Tiago as one batch question through the inbox: link each to another milestone, move it to maintenance, keep it unplanned in the backlog, or close it as discarded or deferred. That is the moment "does this still make sense?" gets asked, once per milestone instead of once per issue.

The project-manager carries out his answers (proposal; a new power, 6.2): it relinks, moves an item back to `backlog`, or closes it as discarded or deferred, only as his recorded answer says, and logs the inbox entry on each item. Without that, the same items would be asked about every week.

## 6. Roles

### 6.1 Planner (new agent template)

Tiago: the planner does the long-, medium- and short-term planning. It works from the beliefs, mission and values, and discusses with Tiago the timing and the focus of what he wants to do. It does not know about issues.

Proposal: an interactive role like the coordinator. The daemon never starts it; a session takes it with `/planner`. It reads and edits only `.ana/compass.md` and `.ana/roadmap/**`. It never reads or writes issues. What it needs to know about progress, it reads from the project-manager's weekly plans (6.2), which report per milestone. In a session it:

- writes or revises the compass with Tiago;
- proposes milestones of both kinds with their horizons, and locks the ones he agrees to (`lockedAt`, and `lockedBy` from this session's id);
- rewrites the compass's **Now**;
- reads the deviations recorded since the last lock as input: work that kept leaving the plan says something about the plan.

It ships as `agent-layer/templates/agents/planner/`, added to a project with `ana agent add planner`.

### 6.2 Project-manager (changes to its template)

Tiago: the project-manager links the planner's ideas to the backlog, organizing what exists or filing new issues, and follows the plan.

Proposed changes to its weekly visit:

- It also reads `.ana/compass.md` and the open milestones.
- **Value** (its point 2) asks first which active milestone an item serves, then which recurring problem it fixes.
- It may set `milestone` on items, in addition to the keys it may already change. It files the issues an active milestone is missing.
- Its ranked week draws from the active milestones and the maintenance lane. It audits the lane: an item there that is not maintenance goes back to unplanned, with a Log line saying why.
- Its plan gains three parts: **Milestones** (progress per active milestone, and the ones ending within a week), **Off-plan** (unlinked ready items, each with a question), and **Ended** (the batch from 5.6).
- When no milestone is active or due soon, or a goal milestone passed `reviewBy`, it asks Tiago through the inbox to hold a planner session.
- It asks the end-of-milestone batch (5.6) through the inbox, and carries out his answers: it may relink, move an item back to `backlog`, or close it as discarded or deferred, only as an answer of his says. (The first version also asked about each item the gate held; that went with the gate in 0142.) This widens its template, which today changes no item's state except through a split.
- It never edits the compass or the roadmap.

### 6.3 Others

- **Coordinator and issue-writer:** unchanged. They file without asking about a milestone; the link is made on the project-manager's visit, or in a session with Tiago when the reminder asks.
- **Worker, reviewer, shipper:** unchanged.
- **Daemon:** unchanged. The plan hold of the first version was removed in 0142.

### 6.4 Agent-tools (unchanged)

Tiago: agent-tools does not know these terms. It knows sessions and what they were about (intent, topics, notes), and links sessions to issues; it has no direct link from a milestone or a plan to anything. Whatever direction system ana adopts belongs to the ana protocol. Here it reaches agent-tools at exactly two points, both reads of the registry: the milestone's `lockedBy` and item 0119's origin stamp.

## 7. Rollout

1. Milestone files, their validation, the `milestone` key on issues, and `ana roadmap` (read only).
2. The planner template.
3. The project-manager's template changes.
4. The gate: the CLI refusal and `--deviate`, the daemon hold, the setting, and the rule in the `ana-project` skill. Built in 0125 and 0126, then replaced by the reminder in 0142.
5. Delivering the compass to every harness (Tiago files it once the compass is defined).
6. Later: the web app's roadmap page and the milestone on the issue page.

Each step is its own item.

## 8. Left to the builder

- The exact names of the new keys (the issue's deviation record), in the style of the existing ones.
- How `ana roadmap` lays out its output and what `ana roadmap check` reports.
- How the CLI's off-plan note reads.
- Whether the starter for a new project includes an empty compass, or the first planner session creates it.

## 9. Open questions

None. Tiago settled the two the builder check raised: the maintenance lane (5.4) and a lapsed plan (5.5).
