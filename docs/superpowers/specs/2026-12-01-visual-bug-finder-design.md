# visual-bug-finder — design

Approved by Tiago on 2026-12-01. Standing ana agent that crawls a project's visual app via Playwright, screenshots surfaces from a drift-resistant app map, files ana issues for visual problems, and reports new finds through the inbox. Companion: friendly `triggerSchedule` aliases in the autopilot.

Plan: `docs/superpowers/plans/2026-12-01-visual-bug-finder.md`.

## Problem

Visual regressions in product UIs (am-videos dashboard, obra-manager, later others) are caught late or by hand. We want an unattended, scheduled pass that navigates the real app, records evidence, and opens backlog items — without inventing routes, thrashing a hand-maintained page inventory, or fixing code itself.

## Decisions (locked)

| Topic | Choice |
|---|---|
| Browser | Playwright (project-isolated), not chrome-as-me or Cursor browser MCP |
| App map ownership | Static project file; one-shot subagents write v1 for enabled projects; finder never authors the map |
| Map anti-drift | Point at source-of-truth files (menus, routes); CLAUDE.md tells workers to update the map when they add a *surface* |
| Filing | `state: backlog`, tag `visual`, one issue per distinct problem, dedupe open visual issues |
| Promotion | Default `inbox-all` (digest every new find); configurable per project to `inbox-critical` or `auto-ready` |
| Schedule | Agent `triggerSchedule` (not settings); template default `daily`; aliases + `@` forms; raw cron still valid |
| Rollout | Install on all registered projects off; enable only am-videos and obra-manager |
| Approach | Template + daemon aliases + settings + thin enablement; map subagents produce first maps; finder only reads |

## Architecture

Four pieces:

1. **App map** — `.ana/app-map.md` per project. Drift-resistant entry points and Discover pointers into code that owns churny lists.
2. **Standing agent** `visual-bug-finder` — schedule-triggered; Playwright crawl; screenshots; backlog issues; inbox per promotion mode. Never edits the map or product code.
3. **Daemon + settings** — `triggerSchedule` aliases; `.ana/settings.json` → `visualBugFinder.promotion`.
4. **One-shot map producers** — implementation-time subagents for enabled projects only. Not a standing role. A standing map-keeper is deferred until maps prove stale in practice.

```
.ana/app-map.md  ──read──►  visual-bug-finder  ──►  .ana/issues/* (backlog, tag visual)
       ▲                         │
       │                         └──►  inbox (digest / critical ask)
  workers (new surfaces)
  one-shot map subagent (v1 only)
```

## App-map format

**Path:** `.ana/app-map.md`.

**CLAUDE.md note** (project or wrapper): the map exists; workers update it when they add a surface (new page type or new nav source), not every leaf menu item; prefer Discover pointers over copied lists.

**Headings:**

1. **App** — what UI; base URL(s); how to ensure it is up (compose, port, claim rules).
2. **Auth** — how Playwright signs in / whether local is open. No secrets in the map; point at how credentials are obtained.
3. **Surfaces** — one subsection per crawlable area:
   - **Entry** — URL path or “open via …”
   - **Discover** — path(s) to source-of-truth listing current children (menu component, routes file, nav JSON)
   - **Layout notes** — optional landmarks / fragile regions
   - **Skip** — optional destructive, paid, or out-of-scope routes
4. **Viewport** — default screenshot width(s) (e.g. 1280 and 390)

**Anti-drift:** if a list churns, the map points at the owning code; it does not copy the list.

**Missing map:** finder posts an inbox report and exits; no speculative crawl.

## Agent run loop

1. Read `.ana/app-map.md`, project guidance/boundaries, and `visualBugFinder.promotion` (default `inbox-all`). Missing map → inbox report, exit.
2. Ensure the app is up as the map says (claim/start only as named). Failure → inbox report, exit.
3. Expand each surface via Discover sources; crawl with Playwright at map viewports; honor Skip; stay inside map + discovered children.
4. Judge from screenshots + DOM: overlap, cutoff, broken layout, wrong empty/error states, obvious contrast/alignment failures. Skip taste-only nitpicks unless clearly broken. Cap findings per run (e.g. 10).
5. File with `ana issue new`: `state: backlog`, tag `visual`, severity when clear. Body: Summary, Area, Repro (URL + steps), Evidence (screenshot under the run dir and/or attached), Suggested fix if obvious. Dedupe against open `visual` issues (same surface + same problem): do **not** open a second issue; name the existing id in the digest instead.
6. Promotion:
   - `inbox-all` — one inbox digest of every new issue (screenshots); human promotes to ready
   - `inbox-critical` — inbox ask only for critical finds
   - `auto-ready` — critical → `ready` + `assignee: worker`; others backlog; short run report
7. **Never:** edit the app map; change product code; take items; merge/push.

**Template defaults:** `enabled: false`, `triggerSchedule: daily`, Playwright-oriented `allowedTools`, a **This project** section for how that repo runs Playwright / claims the stack / where screenshots go under the run folder.

## Settings

In `.ana/settings.json`:

```json
"visualBugFinder": { "promotion": "inbox-all" }
```

Allowed values: `inbox-all` | `inbox-critical` | `auto-ready`. Missing key → `inbox-all`. Only visual-bug-finder reads this key.

Schedule is **not** in settings; it stays on the agent’s `triggerSchedule`.

## triggerSchedule aliases

Expanded in the autopilot when loading an agent, before five-field cron parse. Raw cron unchanged. Unknown bare word fails with a clear error (same as today’s bad cron).

| Alias | Expands to |
|---|---|
| `daily` | `0 9 * * *` |
| `weekdays` | `0 9 * * 1-5` |
| `weekly` | `0 9 * * 1` (Monday 09:00) |
| `daily@HH:MM` | `M H * * *` |
| `weekly@day` | `0 9 * * D` (`day` = sun…sat or 0–6) |
| `weekly@day@HH:MM` | `M H * * D` |

Existing agents need no migration. Optionally later, project-manager may move to `weekly@sun` / `weekly@sun@20:00`; not required in this change.

After alias code lands, **`ana service install` waits** so the running daemon picks it up — do not run until Tiago says to.

## Rollout

1. Add template `agent-layer/templates/agents/visual-bug-finder/agent.md`; update templates README / ana-project mentions as needed.
2. Implement alias expansion + unit tests in autopilot (`cron.py` or adjacent); document settings key.
3. Install agent on every registered project (`ana agent add visual-bug-finder` or equivalent): `enabled: false`, `triggerSchedule: daily`.
4. On **am-videos** and **obra-manager** only: enable the agent; fill This project; optionally set `visualBugFinder.promotion`.
5. Dispatch one-shot map subagents for those two projects; review into `.ana/app-map.md`; add the CLAUDE.md app-map note.
6. `ana skills sync` for subagent installs.

obra-manager currently has no other standing agents — backlog finds wait until a worker exists or a human promotes. That is acceptable.

## Error handling

| Case | Behaviour |
|---|---|
| No `.ana/app-map.md` | Inbox report; exit; no crawl |
| App won’t start / claim busy | Inbox report; exit (no invented stack) |
| Playwright failure mid-crawl | Record what was covered; file what was found; note the failure in the run report / digest |
| Duplicate of open visual issue | Do not file; cite the existing issue id in the digest |
| Cap reached | Stop filing new issues; list skipped candidates in the digest |

## Testing

- Unit tests for every alias form and rejection of unknown bare words; raw cron still parses.
- `ana agent templates` lists `visual-bug-finder`.
- Template prompt contains: read map only, missing-map exit, backlog + `visual` tag, promotion modes, never edit map.

No requirement in this change for an end-to-end Playwright run inside the ana repo; project harnesses live in each project’s This project section.

## Out of scope

- Standing map-keeper agent
- Finder fixing UI bugs or taking ready items
- Deep product archaeology in the main implementation session (maps via subagents)
- Migrating existing agents off cron onto aliases
- Shipping Playwright infrastructure inside the ana repo

## Implementation note

Plan will follow in `docs/superpowers/plans/` after this spec is reviewed. Map subagents are part of implementation for the two enabled projects, not a separate product.
