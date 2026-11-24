# ana

Read before working anywhere in this repo. This is a **self-contained git repo** with no remote. Run git here and commit here. Do not add a remote.

## What this is

Two things, both personal to Tiago:

- **`agent-layer/`** owns the `.ana` marker other repositories carry as their personal agent layer: the `ana-project` skill, the scripts that apply and update it, the registry of ana projects (`agent-layer/registry.json`, the source of truth for which projects exist), and the issue-file tooling. Changes here reach every ana project, so test them (`agent-layer/scripts/test_*.py`).
- **`autopilot/`** is the daemon that works through the backlogs of ana projects. It contains no model: it reads each project's `.ana/agents/*.md`, launches them on their `triggerSchedule` within the current intensity, records each run in the project's `.ana/runs/`, and posts finished runs to the inbox. It runs at login as the LaunchAgent `com.tjdsneto.autopilot`; after changing its code, run `autopilot/autopilot service install` to restart it.

The design for both is `docs/autonomous-backlog-design.md`. Read it before changing how items, agents, runs or the inbox work.

## Where things live

| Path | What |
|---|---|
| `agent-layer/` | the `.ana` protocol (skill, scripts, plugins, hooks, registry) |
| `autopilot/` | the daemon, its CLI (`autopilot status`, `run`, `intensity`, …), the LaunchAgent, config and tests |
| `docs/autonomous-backlog-design.md` | the design, including open points O1–O8 |
| `.ana/` | this repo's own ana layer (todo, issues, notes); gitignored |
| `tmp/` | scratch and finished handoffs (`tmp/handone/`); gitignored |

## Conventions

- Python 3 standard library only, so the scripts run anywhere `python3` does. Tests are plain scripts that exit non-zero on failure.
- The daemon never judges; every judgment happens in an agent it launches. Keep it deterministic and testable with a fake engine.
- A project owns its state. Anything about a project lives in that project's `.ana/`; this repo keeps only the daemon's own state (`autopilot/state/`, gitignored).
- Agents an autopilot dispatches ask the inbox without `--session-id`, so the inbox never resumes them with permission checks off. See section 8 of the design.

## What is not here yet

The web app, its server and database (design section 10b). The video-production engine this repo used to carry was removed on 2026-11-24; do not bring its code back. Build what the backlog system needs instead.
