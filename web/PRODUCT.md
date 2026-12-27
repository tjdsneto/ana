# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One user: Tiago, who runs the ana autopilot over his own projects. Two situations. On his phone at breakfast, he wants to know in seconds whether last night went fine: what ran, what failed, what is running now. At the desk, he digs into one run: its report, what it cost, what it was told, and what went wrong.

## Product Purpose

Show the state of the autopilot daemon and of every agent it dispatched, so nothing it launches goes unseen and "why didn't X run?" has an answer. Success is that a glance tells him whether anything needs him, and a click shows him why.

## Operating Context

- The daemon runs on his laptop at login and launches headless agent sessions per project on schedules, within an intensity level (off, low, medium, high) that sets how many may run at once.
- Every run leaves a folder with a prompt, meta, output, stderr and the agent's report. Every dispatch decision goes to a log.
- Questions that need his answer go to a separate inbox app (`agt inbox`, its own web feed). This app links to inbox entries rather than repeating them.
- Private: localhost and his tailnet only.

## Capabilities and Constraints

- Marking a run looked at calls `ana runs look` through the host helper. The run leaves Needs a look while staying in the history, and the call appears in Log. Other levers (intensity override, run now, stop a run, turn agents on and off) come later through the autopilot CLI's own code paths.
- Views: Now, Runs, Run, Agents, Projects, Log.
- Projects lists every registered project. Opening one is a sidebar browser of that project's `.ana/`: settings (as form fields), agents (full prompt plus folder notes/plans), filterable issues (open by default; full frontmatter and body), memory / mistakes / learnings (with how they load into sessions, plus size and token estimates), boundaries, daily notes, runs (linked to the run detail), and anything else beside them. Issues are the work tracker on this page; todo.md and done.md stay on disk but are not shown. The page shows the file, nothing inferred.
- An issue's page opens with whose turn it is and why, the one action it has, and how far it is through work, review, approval and ship. The summary, what it depends on (each with its reason), what needs it and its runs follow, then the rest of the text. Who filed and follows it, its branch and its links stand beside that, with every frontmatter key and value as written in "All fields in the file". Opened inside a project, it takes the place of the project's facts: the breadcrumb names the project, with a link when its validation fails.
- Terminology: project, agent, run, intensity, slot, outcome (running, finished, failed, lost), decision (fire, wait, skip, baseline).

## Brand Commitments

- Quiet ops tool, the category standard played straight (chosen by Tiago on 2026-11-24). The craft bar is Linear: dense, calm, aligned, with state colours that carry meaning and nothing decorative.
- Light and dark both: the glance happens on a phone in daylight, the detail at a desk.

## Evidence on Hand

Real data from the live daemon: run folders under each project's `.ana/runs/` and the dispatch log. No sample data is invented.

## Product Principles

- Status first: the answer to "is anything wrong?" is visible before any detail.
- Quiet ops tool: dense, calm, scannable; colour carries status, nothing decorates.
- The files are the truth: show what the daemon wrote, never a guess about it.
- Phone for the glance, desk for the detail.
