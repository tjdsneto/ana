# ana

Tiago's personal agent layer for his projects, and the system that works through their backlogs while he is away.

| Path | What |
|---|---|
| `agent-layer/` | The `.ana` protocol: the `ana-project` skill, the scripts that apply it to a project, the project registry, and the issue-file tooling (`ana_items.py`, `migrate-issues`). See `agent-layer/README.md` |
| `autopilot/` | The daemon that dispatches each project's agents (`.ana/agents/<name>/agent.md`) on their schedules, records every run, and posts finished runs to the inbox. See `autopilot/README.md` |
| `server/`, `web/` | The web app at http://localhost:8796, and on the tailnet at https://tjdsneto-macbook.tail6c2cf1.ts.net:8446 (`tailscale serve --bg --https=8446 http://127.0.0.1:8796`; port 443 is a public Funnel for something else, so never there) (`docker compose up -d --build server`): what the daemon is doing and every run it dispatched. Read-only. Postgres is the host's Homebrew instance, database `ana` |
| `docs/autonomous-backlog-design.md` | The design for the backlog system: items, the project-manager, intensity and budget, the inbox, the daemon, and the web app (section 10b) |

The inbox Tiago answers from is a separate system: `agt inbox` in `~/projects/agent-tools`.

## Test

```bash
python3 autopilot/test_autopilot.py
python3 agent-layer/scripts/test_ana_items.py
python3 agent-layer/scripts/test_ana_protocol.py
python3 agent-layer/scripts/test_ana_registry.py
python3 agent-layer/scripts/test_ana_rules.py
python3 agent-layer/scripts/test_agent_guard.py
./x npm test        # server: ingest, files, API (needs the ana_test database)
```

## History

Until 2026-11-24 this repo also held a copy of an autonomous video-production engine (TypeScript MCP server, worker, web app, craft skills). It was removed because nothing here used it; it is in git history before that date. The web app, server and database here were built for the backlog system, not carried over.
