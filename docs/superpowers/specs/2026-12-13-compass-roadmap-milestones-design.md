# Compass, roadmap and milestones: the direction above issues — design

*From the brainstorm on 2026-12-13 (session 6fec8cdb-80f3-4daa-9213-b0bed9b96abc, intent "intent hierarchy above issues"). Decisions marked "Tiago" were his in that session; everything else is the brainstorm's proposal, marked "proposal". Tiago approved the design, proposals included, on 2026-12-13. Nothing is built yet: the work is item 0121 and its parts 0122 to 0126, one per rollout step (section 7). The provenance half of the idea is item 0119.*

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
4. Work outside the roadmap gets an "opa": before it takes time, it stops and needs Tiago's explicit yes, which is recorded as a deviation.
5. Maintenance never waits on the roadmap: it has a reserved lane.
6. When a milestone ends or is dropped, its open issues come back for a decision as a batch.

**Non-goals**

- Planning above one project (Tiago's personal or cross-project direction). Agent-tools stays free of these terms (section 6).
- A web page for the roadmap, and showing an issue's milestone in the web app. Later.
- Linking the existing backlog by hand: the project-manager does it over its visits.
- Changing `.ana/boundaries.md`. (Tiago: "boundaries se mantém boundaries"; its purpose does not cross with this.)

**Anti-goals** (it would fail even if it technically worked)

- Ceremony: filing an issue requires filling the chain above it. Capturing an idea is never gated.
- Alert fatigue: an "opa" so frequent that Tiago confirms without reading. That is why capture is free and maintenance has its lane.
- The planner touching issues, or the project-manager writing the roadmap. Whoever writes the plan does not follow it, so the "opa" keeps its teeth.
- The daemon judging. It only holds, deterministically, as it already does for `dependsOn`.

## 3. Constraints

- Python 3 standard library for the daemon and the agent layer; tests are plain scripts.
- The daemon never judges: every check it makes is a pure reading of files and dates.
- A project owns its state: all of this lives in the project's `.ana/`.
- The files are the source of truth; the web app's Postgres tables are a copy.
- A bad value in one item must not stop `ana issues` for the whole project (a recurring lesson): a broken milestone link is a warning, not an error.
- Every always-loaded token is paid by every session on every harness, so the compass stays short.

## 4. Approaches considered

Where the roadmap lives:

1. **Its own files in `.ana/`, and the issue points at a milestone.** (Tiago picked this.) The planner writes only roadmap files, the project-manager writes only issues and the link. The "opa" and the end-of-milestone review become checks the CLI and the daemon can make on their own. Cost: a new file format, its validation, a small CLI, and later a web page.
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

A milestone file that does not parse holds the issues that point at it (when the gate is on), with a reason that names the file, rather than letting them through.

A small read CLI (proposal): `ana roadmap` lists milestones with active ones first, and `ana roadmap check` validates the files. Writing stays with the planner, editing the files.

### 5.3 The issue's link

One frontmatter key, `milestone`, naming a milestone id or `maintenance`. One milestone per issue, the most specific one (proposal). It is set by the project-manager on its visits, by `ana issue new --milestone <id>`, or by a session with Tiago. The parts of a split item inherit the parent's milestone. A missing key means unplanned: perfectly valid in the backlog. A key naming a milestone that does not exist is a validation warning.

### 5.4 Maintenance lane

Maintenance (breakage, bugs in what already works, keeping the system running) always has its own lane, which the "opa" never stops (Tiago). An issue in the lane carries `milestone: maintenance`. No share of time is reserved for it (Tiago): a bug in the lane is always on-plan, so the gate never holds it, and how soon it is done follows its `priority`, as today (the worker takes the lowest priority number first). A share would add nothing the worker acts on, ana has no unit to measure it in, and it would put a count of issue work into the planner's milestones, which do not know issues.

Who may put an issue in the lane (Tiago): anyone filing it, but only for `type: bug`. The gate counts `milestone: maintenance` as on-plan only on a bug, so the lane cannot carry new work around the "opa"; on any other type it is a validation warning and the item is treated as off-plan. The project-manager audits the lane on each visit and moves out what is not really maintenance.

### 5.5 The "opa": leaving the plan

Tiago: any work that deviates from the roadmap gets interrupted and needs explicit certainty before it goes on. The "opa" is about taking the work on now, or marking it ready for the ana worker to take on; it is not about filing the issue.

An issue is **on-plan** when it is a bug whose milestone is `maintenance`, or its milestone names an active milestone, or the issue carries a recorded deviation. Proposal for where the check fires, all deterministic:

- **Filing is never checked and never asks.** `ana issue new` files anything, linked or not, and no session or agent asks Tiago about a milestone when an issue is filed.
- **`ana issue ready` (for the worker) and `ana issue start` refuse an off-plan issue.** The message names the active milestones, says the issue is linked to none of them, and gives the two ways to go ahead, in this order (proposal). If the issue does serve one of them and was only never linked, link it on the same command (`--milestone <id>`); that is not a deviation. If it serves none, `--deviate "<reason>"`. That flag records the deviation on the issue (a key written only by the CLI) and as a line in `.ana/roadmap/deviations.md`, the roadmap's log of deviations, then proceeds.
- **The daemon holds an off-plan ready item** before starting the worker on it, the way `dependency_held` holds an item on an unshipped dependency, and logs why. That catches hand edits and items that became off-plan while ready because their milestone ended. Only the worker is held.
- **Work already under way is not stopped.** An item in progress, in review, approved to ship, or sent back to the worker by a failed review keeps going when its milestone ends; the reviewer and the shipper are never held by this.

Only Tiago can say yes to a deviation, in either of two ways (proposal):

- **In a session he is chatting in.** The session shows him the "opa" as a card that names the milestone the work leaves and what it delays, and passes `--deviate` only after his explicit yes in that conversation.
- **Through the inbox.** An unattended run never deviates on its own: it leaves the item held, and the project-manager asks him. When he answers yes, the next run that reads the answer records it with `--deviate "<reason>" --inbox <entry id>`, and the CLI checks that the entry holds his yes, as `ana error approve --inbox` already does. Inside a run (`ANA_RUN_DIR` set), `--deviate` without `--inbox` is refused.

This rule goes in the `ana-project` skill, not in the boundaries.

A deviation lasts as long as the plan it left (proposal): its record names the top-level milestones active when it was granted, and it lapses when they have all ended. The item then joins the next end-of-milestone batch (5.6) like any other, so a deviation never exempts an issue from review forever.

The planner reads `.ana/roadmap/deviations.md` at every lock: work that kept leaving the plan says something about the plan.

**When no milestone is active at all** (the plan lapsed before the next planner session), the gate steps aside (Tiago): the worker goes on taking what the project-manager ranked, as it does today, and the project-manager asks Tiago through the inbox to hold a planner session. The gate comes back as soon as a milestone is active again. A lapsed plan is the calendar running out, not a decision to deviate, so it does not freeze the backlog.

The gate is opt-in per project (proposal): a setting in `.ana/settings.json` turns it on. Without it, a project whose first milestone was just locked would see every ready item held at once. The intended order: the planner locks the first milestones, the project-manager links the backlog, then Tiago turns the gate on.

### 5.6 When a milestone ends

A date milestone ends on `ends`. A goal milestone ends when the planner marks it `done`. Any milestone can be `dropped`. From then on its open issues are off-plan (except those already under way). The project-manager's next visit brings them to Tiago as one batch question through the inbox: link each to another milestone, move it to maintenance, keep it unplanned in the backlog, or close it as discarded or deferred. That is the moment "does this still make sense?" gets asked, once per milestone instead of once per issue.

The project-manager carries out his answers (proposal; a new power, 6.2): it relinks, moves an item back to `backlog`, or closes it as discarded or deferred, only as his recorded answer says, and logs the inbox entry on each item. Without that, the same held items would be asked about every week.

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
- Its plan gains three parts: **Milestones** (progress per active milestone, and the ones ending within a week), **Off-plan** (held items and unlinked ready ones, each with a question), and **Ended** (the batch from 5.6).
- When no milestone is active or due soon, or a goal milestone passed `reviewBy`, it asks Tiago through the inbox to hold a planner session.
- It asks the "opa" questions for held items, and the end-of-milestone batch (5.6), through the inbox, and carries out his answers: it may record a deviation with `--inbox`, relink, move an item back to `backlog`, or close it as discarded or deferred, only as an answer of his says. This widens its template, which today changes no item's state except through a split.
- It never edits the compass or the roadmap.

### 6.3 Others

- **Coordinator and issue-writer:** unchanged. They file without asking about a milestone; the link is made on the project-manager's visit, or at the "opa" when the item is made ready or started.
- **Worker, reviewer, shipper:** unchanged. The worker only receives on-plan items when the gate is on.
- **Daemon:** one new deterministic hold (5.5). It reads milestone files and dates; it decides nothing else.

### 6.4 Agent-tools (unchanged)

Tiago: agent-tools does not know these terms. It knows sessions and what they were about (intent, topics, notes), and links sessions to issues; it has no direct link from a milestone or a plan to anything. Whatever direction system ana adopts belongs to the ana protocol. Here it reaches agent-tools at exactly two points, both reads of the registry: the milestone's `lockedBy` and item 0119's origin stamp.

## 7. Rollout

1. Milestone files, their validation, the `milestone` key on issues, and `ana roadmap` (read only).
2. The planner template.
3. The project-manager's template changes.
4. The gate: the CLI refusal and `--deviate`, the daemon hold, the setting, and the rule in the `ana-project` skill.
5. Delivering the compass to every harness (Tiago files it once the compass is defined).
6. Later: the web app's roadmap page and the milestone on the issue page.

Steps 1–3 are useful with the gate off: the project-manager can rank the week by the roadmap before anything is held. Each step is its own item.

## 8. Left to the builder

- The exact names of the new keys (the issue's deviation record, the gate setting), in the style of the existing ones.
- How `ana roadmap` lays out its output and what `ana roadmap check` reports.
- How the daemon's hold reason reads in `ana issue status` and the runs log.
- Whether the starter for a new project includes an empty compass, or the first planner session creates it.

## 9. Open questions

None. Tiago settled the two the builder check raised: the maintenance lane (5.4) and a lapsed plan (5.5).
