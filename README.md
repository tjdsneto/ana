# ana

Tiago's personal agent layer for his projects, and the system that works through their backlogs while he is away.

| Path | What |
|---|---|
| `agent-layer/` | The `.ana` protocol: the `ana-project` skill, the scripts that apply it to a project, the project registry, and the issue-file tooling (`ana_items.py`, `migrate-issues`). See `agent-layer/README.md` |
| `autopilot/` | The daemon that dispatches each project's `.ana/agents/*.md` on their schedules, records every run, and posts finished runs to the inbox. See `autopilot/README.md` |
| `docs/autonomous-backlog-design.md` | The design for the backlog system: items, the project-manager, intensity and budget, the inbox, the daemon, and the web app (section 10b, not built yet) |

The inbox Tiago answers from is a separate system: `agt inbox` in `~/projects/agent-tools`.

## Test

```bash
python3 autopilot/test_autopilot.py
python3 agent-layer/scripts/test_ana_items.py
python3 agent-layer/scripts/test_ana_protocol.py
python3 agent-layer/scripts/test_ana_registry.py
```

## History

Until 2026-11-24 this repo also held a copy of an autonomous video-production engine (TypeScript MCP server, worker, web app, craft skills). It was removed because nothing here used it; it is in git history before that date. The web app, server and database this repo needs will be built for the backlog system, not carried over.
