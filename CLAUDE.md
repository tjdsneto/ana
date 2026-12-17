# ana

Read before working anywhere in this repo. This is a **self-contained git repo** whose remote is the public GitHub repo `tjdsneto/ana` (`origin`). Run git here, commit here, and push to `origin`. Work is not reviewed through pull requests: do not open one. Open work is an ana issue in `.ana/issues/`, not a GitHub issue.

## What this is

Three parts, all personal to Tiago:

- **`agent-layer/`** owns the `.ana` marker other repositories carry as their personal agent layer: the `ana-project` skill, the scripts that apply and update it, the registry of ana projects (`agent-layer/registry.json`, the source of truth for which projects exist), and the issue-file tooling. Changes here reach every ana project, so test them (`agent-layer/scripts/test_*.py`).
- **`autopilot/`** is the daemon that works through the backlogs of ana projects. It contains no model: it reads each project's agents (`.ana/agents/<name>/agent.md`), launches them on their `triggerSchedule` within the current intensity, records each run in the project's `.ana/runs/`, and posts finished runs to the inbox. It runs at login as the LaunchAgent `com.tjdsneto.autopilot`, which starts `autopilot/autopilot daemon`. Its verbs are on `ana` (`ana status`, `ana run`, `ana service install`). After changing its code, or the `agent-layer/scripts/` modules it imports (`ana_items.py`, `ana_registry.py`, `ana_rules.py`), run `ana service install` to restart it: until then it keeps running the old code every tick, and can undo a change made by hand.

- **`server/` and `web/`** are the web app that shows what the daemon dispatched: a TypeScript server that ingests `autopilot/state/dispatch.jsonl` and every registered project's `.ana/runs/` into Postgres and serves a read-only API plus a WebSocket, and a React app on top. It runs in Compose (`docker compose up -d --build server`, then http://localhost:8796). Postgres is the host's always-on Homebrew instance (port 5433, database `ana`; tests use `ana_test`), not a container, because the daemon runs on the host and must not depend on Docker.

The design for all of it is `docs/autonomous-backlog-design.md`. Read it before changing how items, agents, runs, the inbox or the web app work.

## Where things live

| Path | What |
|---|---|
| `agent-layer/` | the `.ana` protocol (skill, scripts, plugins, hooks, registry) |
| `cli/` | the `ana` command. `agent-layer/bin/ana` forwards here so a run already in flight keeps working |
| `autopilot/` | the daemon the login service starts (`autopilot/autopilot daemon`), its config and tests. The verbs are `ana status`, `ana run`, `ana intensity`, and the rest |
| `server/` | `@ana/server`: ingest (log and run folders into Postgres), the read API, the WebSocket; `server/migrations/*.sql` |
| `web/` | `@ana/web`: the React + Vite app (Now, Runs, Run, Agents, Projects, Log); `web/PRODUCT.md` is its product context |
| `docs/autonomous-backlog-design.md` | the design, including open points O1–O8 |
| `.ana/` | this repo's own ana layer (todo, issues, notes); gitignored |
| `tmp/` | scratch and finished handoffs (`tmp/handone/`); gitignored |

## Running commands

The daemon and the agent layer are Python 3 standard library only; run them and their tests with the host's `python3`. The server and web app are TypeScript on a pinned Node 24 + npm 12 that lives in the Docker image, not on the machine: run every Node/npm command through `./x` (the `toolbox` Compose service), the same pattern as am-videos.

| Need | Command |
|---|---|
| Install from the lockfile | `./x npm ci` |
| Add a dependency | `./x npm install <pkg> -w @ana/server` (or `-w @ana/web`) |
| Test (vitest; the db tests use `ana_test`) | `./x npm test` |
| Typecheck | `./x npm run typecheck` |
| Run the app | `docker compose up -d --build server` (from the main checkout, after the merge), then http://localhost:8796 |
| Python tests | `python3 autopilot/test_autopilot.py`, `python3 agent-layer/scripts/test_*.py` |
| The command line (`cli/ana`: `ana issue …`, `ana runs --poll`) | `./agent-layer/install` links it into `~/.local/bin` |

## Conventions

- Python 3 standard library only for the daemon and the agent layer, so the scripts run anywhere `python3` does. Tests are plain scripts that exit non-zero on failure.
- The server and web app use tabs and named exports. The files stay the source of truth; the Postgres tables are a queryable copy the server can rebuild from them.
- The daemon never judges; every judgment happens in an agent it launches. Keep it deterministic and testable with a fake engine.
- A project owns its state. Anything about a project lives in that project's `.ana/`; this repo keeps only the daemon's own state (`autopilot/state/`, gitignored).
- Agents an autopilot dispatches ask the inbox as `agt inbox ask --script autopilot` (no `--engine` or `--session-id`; add `--wait` for a question that blocks), so the inbox never resumes them with permission checks off; a later run reads the answer with `agt inbox get <id>`. When the value is `other`, the comment is the decision. See section 8 of the design.

## What is not here yet

The web app is read-only; its levers (intensity, run now, stop, on/off) come later through the autopilot CLI's code paths. The video-production engine this repo used to carry was removed on 2026-11-24; do not bring its code back. Build what the backlog system needs instead.
