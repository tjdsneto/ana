# visual-bug-finder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `visual-bug-finder` ana agent template, friendly `triggerSchedule` aliases in the autopilot, a per-project app-map convention, install the agent on every registered project (enabled only on am-videos and obra-manager), and produce v1 app maps for those two via one-shot subagents.

**Architecture:** Alias expansion lives in `autopilot/cron.py` and is applied when agents load. The finder is a schedule-only template that reads `.ana/app-map.md` and `visualBugFinder.promotion` in settings; it never writes the map. Maps are authored once by focused subagents during rollout.

**Tech Stack:** Python 3 stdlib (autopilot/cron). Ana CLI (`ana agent add`). Playwright is used by the agent at runtime in each project, not shipped inside ana. Spec: `docs/superpowers/specs/2026-12-01-visual-bug-finder-design.md`.

**Do not** run `ana service install` until alias code is committed and Tiago asks for install. Do not enable the finder on projects other than am-videos and obra-manager.

---

## File map

| File | Role |
|---|---|
| `autopilot/cron.py` | Add `expand_schedule()`; `Cron` keeps parsing five-field cron only |
| `autopilot/autopilot_core.py` | Pass `expand_schedule(meta["triggerSchedule"])` into `Cron(...)` |
| `autopilot/test_autopilot.py` | Alias tests; update `test_agent_templates` expected names + finder checks |
| `autopilot/README.md` | Document aliases + `visualBugFinder.promotion` |
| `agent-layer/templates/agents/visual-bug-finder/agent.md` | New template |
| `agent-layer/templates/agents/README.md` | List the new template |
| `agent-layer/skills/ana-project/SKILL.md` | Mention template + app-map + settings key (brief) |
| Each project `.ana/agents/visual-bug-finder/` | Installed copy |
| `am-videos` / `obra-manager` `.ana/app-map.md`, CLAUDE.md note, settings, enable | Rollout |

---

### Task 1: `expand_schedule` + failing tests

**Files:**
- Modify: `autopilot/cron.py`
- Modify: `autopilot/test_autopilot.py` (`test_cron`, and call site in `main` if any)

- [ ] **Step 1: Extend `test_cron` with alias cases (they fail until Step 3)**

Add to `test_cron()` in `autopilot/test_autopilot.py`:

```python
    from cron import expand_schedule

    check(expand_schedule("daily") == "0 9 * * *", "daily alias")
    check(expand_schedule("weekdays") == "0 9 * * 1-5", "weekdays alias")
    check(expand_schedule("weekly") == "0 9 * * 1", "weekly alias")
    check(expand_schedule("daily@14:30") == "30 14 * * *", "daily@HH:MM")
    check(expand_schedule("weekly@sun") == "0 9 * * 0", "weekly@day")
    check(expand_schedule("weekly@fri@18:00") == "0 18 * * 5", "weekly@day@HH:MM")
    check(expand_schedule("0 20 * * 0") == "0 20 * * 0", "raw cron unchanged")
    check(Cron(expand_schedule("daily")).matches(at(0, "09:00")), "expanded daily matches")
    for bad in ("yearly", "daily@25:00", "weekly@fun", "daily@", "weekly@mon@"):
        try:
            expand_schedule(bad)
        except CronError:
            continue
        fail(f"bad alias accepted: {bad!r}")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 autopilot/test_autopilot.py`

Expected: FAIL — `expand_schedule` missing (ImportError / AttributeError). If the full suite is slow, temporarily run only by invoking a tiny snippet; prefer the full file once wired.

- [ ] **Step 3: Implement `expand_schedule` in `autopilot/cron.py`**

Add after `DOW_NAMES` / before `CronError` (or immediately after `CronError`):

```python
_BARE = {
    "daily": "0 9 * * *",
    "weekdays": "0 9 * * 1-5",
    "weekly": "0 9 * * 1",
}


def expand_schedule(expr: str) -> str:
    """Turn daily / weekly[@day][@HH:MM] into five-field cron; leave five-field cron unchanged."""
    text = (expr or "").strip()
    if not text:
        raise CronError("empty triggerSchedule")
    if text in _BARE:
        return _BARE[text]
    if " " in text:
        return text  # five-field (or invalid) cron — Cron validates
    # alias forms: daily@HH:MM | weekly@day | weekly@day@HH:MM
    head, _, rest = text.partition("@")
    if not rest:
        raise CronError(f"{expr!r} is not a cron expression or known alias (daily, weekdays, weekly)")
    if head == "daily":
        minute, hour = _parse_hhmm(rest)
        return f"{minute} {hour} * * *"
    if head == "weekly":
        day_part, _, time_part = rest.partition("@")
        dow = _parse_dow(day_part)
        if time_part:
            minute, hour = _parse_hhmm(time_part)
        else:
            minute, hour = 0, 9
        return f"{minute} {hour} * * {dow}"
    raise CronError(f"{expr!r} is not a cron expression or known alias (daily, weekdays, weekly)")


def _parse_hhmm(token: str) -> tuple[int, int]:
    if len(token) != 5 or token[2] != ":" or not token[:2].isdigit() or not token[3:].isdigit():
        raise CronError(f"{token!r} is not HH:MM")
    hour, minute = int(token[:2]), int(token[3:])
    if hour > 23 or minute > 59:
        raise CronError(f"{token!r} is out of range")
    return minute, hour


def _parse_dow(token: str) -> int:
    key = token.lower()
    if key in DOW_NAMES:
        return DOW_NAMES[key]
    if token.isdigit():
        value = int(token)
        if value == 7:
            return 0
        if 0 <= value <= 6:
            return value
    raise CronError(f"{token!r} is not a weekday (sun…sat or 0–6)")
```

- [ ] **Step 4: Re-run tests**

Run: `python3 autopilot/test_autopilot.py`

Expected: `test_cron` alias cases PASS (suite may still fail later tasks — only this task’s assertions must pass).

- [ ] **Step 5: Commit**

```bash
git add autopilot/cron.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
Add daily/weekly triggerSchedule aliases for autopilot cron.

Agents can use bare words and @time/@day forms; raw five-field cron stays valid.
EOF
)"
```

---

### Task 2: Wire aliases into agent load

**Files:**
- Modify: `autopilot/autopilot_core.py` (~194–198)
- Modify: `autopilot/README.md` (agent frontmatter / triggerSchedule row)

- [ ] **Step 1: Write a failing load test**

In `autopilot/test_autopilot.py`, add:

```python
def test_trigger_schedule_aliases_load() -> None:
    with tempfile.TemporaryDirectory() as t:
        root, _, _ = make_world(Path(t), {"finder": {"triggerSchedule": "daily"}})
        agents = {a.name: a for a in core.load_agents("proj", root)}
        check(not agents["finder"].problems, f"daily alias failed: {agents['finder'].problems}")
        check(agents["finder"].cron is not None and agents["finder"].cron.matches(at(0, "09:00")),
              "loaded daily cron does not match 09:00")
        root2, _, _ = make_world(Path(t) / "b", {"bad": {"triggerSchedule": "yearly"}})
        bad = {a.name: a for a in core.load_agents("proj", root2)}["bad"]
        check(bad.problems and "triggerSchedule" in bad.problems[0], f"yearly not rejected: {bad.problems}")
```

Call `test_trigger_schedule_aliases_load()` from `main()` near `test_cron()`.

- [ ] **Step 2: Run to verify fail**

Run: `python3 autopilot/test_autopilot.py`

Expected: FAIL — `daily` still passed to `Cron` as five-field → problem on finder.

- [ ] **Step 3: Wire expand in `load_agents`**

In `autopilot/autopilot_core.py`, change the import and the schedule block:

```python
from cron import Cron, CronError, expand_schedule  # noqa: E402
```

```python
        if meta.get("triggerSchedule"):
            try:
                agent.cron = Cron(expand_schedule(meta["triggerSchedule"]))
            except CronError as err:
                agent.problems.append(f"triggerSchedule: {err.message}")
```

- [ ] **Step 4: Document in `autopilot/README.md`**

Where `triggerSchedule` is described (five-field cron), add: also accepts `daily`, `weekdays`, `weekly`, `daily@HH:MM`, `weekly@day`, `weekly@day@HH:MM` (local time; `day` is sun…sat or 0–6). Raw cron unchanged.

Under `.ana/settings.json` docs, add:

```markdown
`visualBugFinder.promotion` (optional): `inbox-all` (default if missing), `inbox-critical`, or `auto-ready`. Read only by the visual-bug-finder agent.
```

- [ ] **Step 5: Re-run tests; commit**

Run: `python3 autopilot/test_autopilot.py`

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py autopilot/README.md
git commit -m "$(cat <<'EOF'
Expand triggerSchedule aliases when loading agents.

Documents visualBugFinder.promotion for the finder agent.
EOF
)"
```

**Note:** `ana service install` waits after this lands — say so at handoff; do not run it.

---

### Task 3: `visual-bug-finder` template

**Files:**
- Create: `agent-layer/templates/agents/visual-bug-finder/agent.md`
- Modify: `agent-layer/templates/agents/README.md`
- Modify: `autopilot/test_autopilot.py` (`test_agent_templates` name list + finder checks)

- [ ] **Step 1: Update the expected template list (will fail until file exists)**

In `test_agent_templates`:

```python
        check(names == ["project-manager", "reviewer", "shipper", "visual-bug-finder", "worker"], f"templates: {names}")
```

And after the existing per-agent checks, add:

```python
            if agent.name == "visual-bug-finder":
                check(agent.meta.get("triggerSchedule") in ("daily", "daily@09:00") or
                      expand_schedule(agent.meta.get("triggerSchedule", "")) == "0 9 * * *",
                      f"finder schedule: {agent.meta.get('triggerSchedule')}")
                for needle in (".ana/app-map.md", "visualBugFinder.promotion", "inbox-all",
                               "tag `visual`", "state: backlog", "Playwright", "Never", "app map"):
                    check(needle in agent.prompt or needle.lower() in agent.prompt.lower(),
                          f"template visual-bug-finder missing {needle!r}")
```

Import `expand_schedule` at top of that test function if not already imported in the module from Task 1.

- [ ] **Step 2: Run to verify fail**

Run: `python3 autopilot/test_autopilot.py`

Expected: FAIL — names list missing `visual-bug-finder`.

- [ ] **Step 3: Create the template**

Create `agent-layer/templates/agents/visual-bug-finder/agent.md`:

```markdown
---
name: visual-bug-finder
description: Crawls the project's visual app from its app map, screenshots surfaces, and files visual issues
enabled: false
triggerSchedule: daily
engine: claude
model: claude-opus-5-5
allowedTools: "Read, Grep, Glob, Edit(.ana/issues/**), Bash(ana issue:*), Bash(agt inbox:*), Bash(date:*), Bash(ls:*), Bash(mkdir:*), Bash(npx playwright:*), Bash(playwright:*), Bash(node:*), Bash(python3:*), Bash(curl:*)"
---
You are the visual-bug-finder for $project. You crawl the visual app using Playwright, take screenshots, and file ana issues for visual problems. You never edit product code, never edit `.ana/app-map.md`, never take items, and never merge or push.

## This project

Replace each line with how $project does it, then delete this sentence.

- **Playwright:** how to launch or drive the browser for this app (command, cwd, config path).
- **Stack:** how to ensure the app is up (compose, port, `dev-env claim` if required) and how to release a claim.
- **Screenshots:** keep captures under this run's documents folder (the preamble names it), in a `screenshots/` subfolder.

## App map

Read `.ana/app-map.md`. If it is missing, post an inbox report that the map is missing and exit — do not invent routes.

Follow only the map's surfaces. For each surface, read its **Discover** sources to expand current children (menus, routes). Honour **Skip**. Use the map's **Viewport** widths (default 1280 and 390 if absent).

## Promotion setting

Read `visualBugFinder.promotion` from `.ana/settings.json`. Allowed: `inbox-all`, `inbox-critical`, `auto-ready`. Missing or unknown → treat as `inbox-all`.

## Steps

1. Read the app map, this project's guidance (`CLAUDE.md` / boundaries), and the promotion setting.
2. Bring the app up only as the map's **App** section says. If it will not come up, inbox-report and exit.
3. Crawl with Playwright. Judge from screenshots and the DOM: overlap, cutoff text, broken layout, wrong empty/error states, obvious contrast or alignment failures. Skip taste-only nitpicks unless clearly broken. Cap new filings at 10 per run.
4. Before filing, list open issues tagged `visual` (`ana issues --tag visual`). If the same surface and same problem is already open, do not file again; cite that id in your digest.
5. For each new finding: `ana issue new <short-kebab> "<title>" --state backlog --severity <low|medium|high|critical as fits>` (there is no `--tag` on `new`), then edit the new file's frontmatter to add `tags: visual`, fill Summary, Area (surface name), Repro (URL + steps), Evidence (screenshot paths), Suggested fix if obvious, and run `ana issue index`. Leave state `backlog` unless promotion is `auto-ready` and you judged the find critical — then set `state: ready` and `assignee: worker`.
6. Inbox:
   - `inbox-all`: one digest listing every new issue (attach or link screenshots).
   - `inbox-critical`: ask only for critical finds (keep backlog / promote to ready).
   - `auto-ready`: no promote ask; short run report still lists what you filed.
7. Run report: five lines — surfaces covered, new issue ids, duplicates skipped, anything that blocked the crawl.

Ask Tiago only through `agt inbox ask --script autopilot` (add `--wait` only when a critical ask must block). Nobody is watching this session.
```

Exact tag-setting mechanism: if `ana issue new` has no `--tag`, the template should say to add `tags: visual` in frontmatter when editing the new file, then `ana issue index`. Verify against `ana issue new --help` / `ana_items` during implementation and adjust the template line to match reality (do not invent a flag).

- [ ] **Step 4: Update `agent-layer/templates/agents/README.md`**

First paragraph: include `visual-bug-finder` in the list of starting points (schedule-triggered visual crawl; reads `.ana/app-map.md`).

- [ ] **Step 5: Re-run tests; commit**

Run: `python3 autopilot/test_autopilot.py`

```bash
git add agent-layer/templates/agents/visual-bug-finder/agent.md agent-layer/templates/agents/README.md autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
Add visual-bug-finder agent template.

Schedule-triggered Playwright crawler that files tagged visual backlog issues from an app map.
EOF
)"
```

---

### Task 4: ana-project skill mention

**Files:**
- Modify: `agent-layer/skills/ana-project/SKILL.md` (Agents are standing roles / templates list)

- [ ] **Step 1: Add visual-bug-finder and app-map to the skill**

Where templates are listed (`worker, reviewer, shipper, project-manager`), add `visual-bug-finder`.

Add a short paragraph under agents or settings:

```markdown
`.ana/app-map.md` is the drift-resistant map of a visual app (entry URLs and Discover pointers into route/menu sources). The `visual-bug-finder` agent reads it; workers update it when they add a surface. `visualBugFinder.promotion` in `.ana/settings.json` is `inbox-all` (default), `inbox-critical`, or `auto-ready`.
```

- [ ] **Step 2: Commit**

```bash
git add agent-layer/skills/ana-project/SKILL.md
git commit -m "$(cat <<'EOF'
Document visual-bug-finder and app-map in the ana-project skill.
EOF
)"
```

Also sync the installed plugin copy only if this repo’s install path expects it in the same commit; otherwise the next `agent-layer/install` / plugin publish is a separate handoff — prefer editing the source under `agent-layer/skills/` that `install` copies.

---

### Task 5: Install on all registered projects

**Files:**
- Create under each registered project: `.ana/agents/visual-bug-finder/agent.md` + `template.json`

- [ ] **Step 1: Add the agent everywhere (off)**

```bash
python3 - <<'PY'
import json, subprocess, sys
from pathlib import Path
reg = json.loads(Path("agent-layer/registry.json").read_text())
projects = reg if isinstance(reg, list) else reg.get("projects", reg.get("entries", []))
ana = Path("cli/ana")
for p in projects:
    root = p["path"]
    name = p.get("name", Path(root).name)
    target = Path(root) / ".ana" / "agents" / "visual-bug-finder" / "agent.md"
    if target.exists():
        print(f"skip exists: {name}")
        continue
    out = subprocess.run([sys.executable, str(ana), "agent", "add", "visual-bug-finder", "--dir", root, "--project", name],
                         capture_output=True, text=True)
    print(name, out.returncode, out.stdout.strip() or out.stderr.strip())
    if out.returncode != 0:
        sys.exit(out.returncode)
PY
```

Expected: every project prints a new path with `enabled: false`, or `skip exists`.

- [ ] **Step 2: Spot-check**

```bash
ana agent templates | grep visual-bug-finder
test -f /Users/tjdsneto/projects/am-videos/.ana/agents/visual-bug-finder/agent.md
test -f /Users/tjdsneto/projects/obra-manager/.ana/agents/visual-bug-finder/agent.md
```

Project agent files live outside this git repo (except ana’s own). No ana commit required for foreign projects unless ana’s `.ana` is tracked — ana’s `.ana` is gitignored; other projects’ `.ana` are local. **Do not** commit foreign project trees from this repo.

---

### Task 6: Enable am-videos and obra-manager

**Files (outside ana git, except notes):**
- Modify: `am-videos` and `obra-manager` agent frontmatter (`enabled` removed or true)
- Modify: their `.ana/settings.json` — set `visualBugFinder.promotion` to `inbox-all` explicitly (optional but clear)
- Modify: each agent’s **This project** section with best-known Playwright/stack stubs (map subagents will refine the map; This project can stay stubby if unknown)

- [ ] **Step 1: Enable + settings**

For each of `am-videos`, `obra-manager`:

```bash
# Prefer ana agent set if it rewrites one frontmatter key:
ana agent set <project> visual-bug-finder enabled true
# or remove the enabled: false line / set enabled: true by carefully editing agent.md

ana project set visualBugFinder.promotion inbox-all --dir <project-root>
```

Verify with `ana status` (or read frontmatter) that only those two have the finder on.

- [ ] **Step 2: Fill This project stubs**

**am-videos:** point at dashboard `:5199`, Playwright via existing craft/tools or `npx playwright`, Watts claim rules if crawling production stack — keep short; defer deep detail to app-map.

**obra-manager:** point at its local URL / compose from its CLAUDE.md; same brevity.

- [ ] **Step 3: CLAUDE.md app-map note**

Append a short **App map** subsection to each project’s agent-facing CLAUDE (am-videos wrapper `CLAUDE.md`, obra-manager’s): map path `.ana/app-map.md`; update when adding a surface; prefer Discover pointers.

---

### Task 7: One-shot map subagents

**Files:**
- Create: `am-videos/.ana/app-map.md`
- Create: `obra-manager/.ana/app-map.md`

- [ ] **Step 1: Dispatch two explore/write subagents** (only after Tiago already approved this in the design — he did)

Brief each (parallel):

- Read the project’s CLAUDE.md, routes, nav/menu sources.
- Write `.ana/app-map.md` matching the spec headings (App, Auth, Surfaces with Entry/Discover/Skip, Viewport).
- Drift-resistant: point at source files; do not dump every menu leaf.
- Return the map path + a five-line summary of surfaces.

- [ ] **Step 2: Main session reviews both maps**, edits if needed, confirms Discover paths exist on disk.

- [ ] **Step 3: `ana skills sync`** for am-videos and obra-manager (or all projects).

---

### Task 8: Spec cross-link + plan commit leftovers

**Files:**
- Modify: `docs/superpowers/specs/2026-12-01-visual-bug-finder-design.md` — set Plan: `docs/superpowers/plans/2026-12-01-visual-bug-finder.md`

- [ ] **Step 1: Add plan link under the spec header** (like dispatch-defer).

- [ ] **Step 2: Commit ana-tracked doc changes**

```bash
git add docs/superpowers/specs/2026-12-01-visual-bug-finder-design.md docs/superpowers/plans/2026-12-01-visual-bug-finder.md
git commit -m "$(cat <<'EOF'
Add visual-bug-finder implementation plan and link it from the spec.
EOF
)"
```

---

## Spec coverage checklist

| Spec requirement | Task |
|---|---|
| Playwright browser | Task 3 template |
| Static app map + Discover pointers | Tasks 3, 6, 7 |
| Finder never authors map | Task 3 |
| Backlog + tag visual + dedupe | Task 3 |
| Promotion modes + settings key | Tasks 2–3, 6 |
| Schedule aliases + @ forms | Tasks 1–2 |
| Install all / enable two | Tasks 5–6 |
| One-shot map subagents | Task 7 |
| Missing map → inbox exit | Task 3 |
| `ana service install` waits | Task 2 note + handoff |
| Template listed / tests | Tasks 1–3 |

## Handoff

After Task 8: remind Tiago that **`ana service install` is waiting** so the daemon loads alias expansion; until then scheduled `daily` on disk may still look invalid to the old daemon process.
