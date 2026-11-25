# autopilot

The daemon that works through the backlogs of `.ana` projects. Design: [`docs/autonomous-backlog-design.md`](../docs/autonomous-backlog-design.md).

No model runs inside it. It reads the project registry, launches each project's agents when their `triggerSchedule` comes due or an item is waiting for them (`triggerState`), and holds them back when the token intensity has no free slot. Every judgment happens in the agents it launches.

Dependency-free Python, like `agent-layer/`. Item files are read with `agent-layer/scripts/ana_items.py`.

| Path | What |
|---|---|
| `autopilot` | the command-line tool (`status`, `tick`, `daemon`, `run`, `ask`, `skills`, `agent`, `intensity`, `scan`, `index`, `service`) |
| `service.py` | the macOS LaunchAgent `com.tjdsneto.autopilot` that keeps the daemon running from login |
| `autopilot_core.py` | intensity, agent files, due checks, dispatch, run records |
| `cron.py` | five-field cron expressions |
| `preamble.md` | what every ana agent is told at dispatch, filled in per run: the project's `boundaries.md` (pasted), the recurring mistakes, where the report and documents go, and how to ask Tiago (the `agent-inbox` skill's "Unattended agents" rules). An agent's own `agent.md` says only its role in its project. Every agent may also use `date` and `agt inbox ask|get|wait|reply`, whatever its `allowedTools` say |
| `config.json` | intensity presets, the schedule, how each engine is launched, and the `inbox` command runs are posted to |
| `state/` | gitignored: manual override, when each agent last fired, running runs |
| `test_autopilot.py` | contract tests; the engine is a fake script |

## A project opts in

`.ana/settings.json`:

```json
{"version": 1, "autopilot": {"enabled": true, "maxAgents": 1, "engines": ["claude"]}}
```

Nothing runs for a project without `"enabled": true`.

## Agent files

Each agent has its own folder, `.ana/agents/<name>/`. The definition is `agent.md` in it: flat frontmatter, then the prompt. The same folder holds the agent's generated skill (`SKILL.md`) and whatever it keeps for later (the project-manager's `plans/`). A file left in an older layout (`.ana/agents/<name>.md`, or `<name>/<name>.md`) is reported as broken rather than ignored. The folder name is the agent's name; a `name` field that disagrees is reported too.

```markdown
---
name: project-manager
triggerSchedule: "0 9 * * 1"
engine: claude
model: claude-sonnet-5-5
allowedTools: "Read, Grep, Glob, Edit(.ana/**), Bash(git log:*)"
essential: false
---
The prompt the agent runs with.
```

| Key | Meaning |
|---|---|
| `triggerSchedule` | five-field cron, local time |
| `triggerState` | run as soon as an item in `.ana/issues/` has this `state` (e.g. `ready` for a worker, `review` for a reviewer), one run at a time, and again after each run while items are still waiting. It needs no schedule. A run that leaves the waiting items exactly as it found them is not repeated until one of them changes, except to retry a failed run (see `retries`); with a `triggerSchedule` as well, the schedule retries them too |
| `retries` | with `triggerState`: how many times a failed run is retried while its items are unchanged (default 3). The first retry waits `retryAfterMinutes` from `config.json` (default 15), each later one twice as long. A finished run, or a change to the items, resets the count |
| `engine` | a key of `engines` in `config.json`; must be in the project's `engines` list when one is set |
| `model`, `allowedTools` | passed to the engine (`--model`, `--allowedTools`). `allowedTools` is comma-separated, since a rule like `Bash(git log:*)` contains spaces |
| `description` | one line on what the agent does; it goes into the agent's skill |
| `essential` | `true` runs even when intensity is `off` and does not use an agent slot |
| `requiresState` | for a scheduled agent: skip the run unless an item in `.ana/issues/` has this `state` (e.g. `ready` for a worker) |
| `requiresMissing` | with `triggerState` or `requiresState`, only count items where these frontmatter fields are empty, comma-separated (e.g. `reviewVerdict` for a reviewer, `shippedAs, shipBlocked` for a shipper) |
| `requiresFields` | with `triggerState` or `requiresState`, only count items where these fields are set, comma-separated; `field=value` must equal (e.g. `reviewVerdict=pass, approved` for a shipper) |
| `enabled` | an agent is on by default; `false` turns this one off (the project's own switch is `autopilot.enabled` in `.ana/settings.json`) |
| `editClaudeFolders` | `true` lets this agent's runs edit files under any `.claude/skills/`, `.claude/commands/` or `.claude/agents/` folder inside the project (a craft skill, say). Claude Code refuses those writes in unattended runs even when `allowedTools` allows them; the ana plugin's agent-guard approves them for an agent that opts in, through the Edit and Write tools only (a Bash write there stays refused; the run's instructions say so). Settings files and agent definitions are never covered |

### No agent changes an agent

An ana agent may do what its `allowedTools` allow, except change its own or a fellow agent's definition: `.ana/agents/<name>/agent.md` and `SKILL.md`, also when reached through the `.claude/skills/<name>` and `.agents/skills/<name>` links. The rest of an agent's folder (plans, notes) stays writable. Two layers enforce it, so the rule does not depend on how the session was started:

- **Every Claude session with the ana plugin** runs its `agent-guard` hook (`agent-layer/plugins/claude/hooks/agent-guard`), from any folder. A change to a definition is refused in an autopilot run (`ANA_AGENT` set) and in a session without permission prompts (bypass, dontAsk). Anywhere else it is asked, so Tiago approves it in an interactive session, and a headless `claude -p` (another agent's spawn, say) is refused because there is no one to ask. Bash is checked by what the command names: a command that names a definition, an agent's folder or `autopilot agent` and is not plainly read-only counts as a change. A script that builds the path itself is not seen.
- **Every autopilot run and ask** also gets `--disallowedTools` deny rules on all definitions in the project. They hold in every permission mode and also stop Bash redirects, `sed -i` and `cp` into them (checked 2026-11-25), though not a write from an interpreter (`python3 -c`).

The daemon writes definitions itself (`autopilot agent install|rename`, `skills sync`); those are not tool calls and are unaffected. A worker that should touch nearly anything in the project can use `allowedTools: "Read, Glob, Grep, Edit(**), Bash"` (`Edit(**)` also covers Write, relative to the project root); unrestricted `Bash` reaches outside the project too, so give it only where that is acceptable.

## Rules

- **Intensity:** a manual override (`autopilot intensity high --for 2h`; `auto` clears it) wins over the schedule in `config.json`. The first matching schedule rule wins, and a window may wrap past midnight. Each preset sets how many non-essential agents may run at once.
- **A held run fires once later.** A due agent held back by intensity or a cap stays due, and fires once when a slot frees. Missed slots never replay one by one.
- **First sight starts the clock.** A newly seen agent does not replay its history; its schedule counts from that tick.
- **Runs** land in `<project>/.ana/runs/<stamp>-<agent>/`: `prompt.md`, `meta.json` (engine, model, session id, pid, trigger, start and end), `output.json`, `stderr.log`, `exit_code`, and the agent's `report.md`. The session id is chosen before launch (`--session-id`), so the run can be resumed later.
- **Finished runs go to the inbox.** When `inbox` in `config.json` names a command (`["agt", "inbox"]`), the daemon posts each finished run once, as script `autopilot`: the report's first paragraph as the summary, the whole report plus the run folder as the detail. A failed run (non-zero exit or no `report.md`) is posted at normal priority with the tail of `stderr.log`; a clean one at low. The entry id, or the error when posting failed, is kept as `inboxPost` in `meta.json`, which is also what stops a second post.
- **The dispatch log** (`dispatchLog` in `config.json`, `state/dispatch.jsonl`) is one JSON line per event: `intensity` when it changes; `decision` (fire, wait, skip, baseline, with the reason) when an agent's decision differs from the last one logged, so a held agent is logged once rather than every tick; `run.start`; and `run.end` with the outcome (finished, failed, or lost when the process vanished without an exit code), the usage and the inbox entry. `meta.json` gets the same `usage`: tokens, cost, turns and duration from the engine's JSON result. The web app reads this log.
- `autopilot run PROJECT AGENT` launches one agent now and ignores schedule and intensity: you asked for it. The daemon still reaps it and posts it to the inbox.
- `autopilot ask PROJECT AGENT "question"` resumes the agent's latest session (`--resume`, same session id) with the question, under the agent's own model and `allowedTools`, in the foreground, and prints the answer. It is recorded as a run with trigger `question from Tiago` and is not posted to the inbox. It refuses an agent with no run yet or one still running. Permission checks stay on.

## Agent skills

Every agent is also installed as a skill in its project, so a chat there can talk to it ("ask the project-manager why …", or `/project-manager`). `skills.py` writes one thin `SKILL.md` per agent into the agent's own folder, `.ana/agents/<name>/SKILL.md` next to `agent.md`, and links it in as `.claude/skills/<name>` (Claude) and `.agents/skills/<name>` (Codex; Cursor reads one of the two). The links are relative, so there is one copy of each skill. It relays the question through `autopilot ask`. The daemon syncs every tick, so adding, changing or deleting an agent file updates its skill within a minute; `autopilot skills sync [PROJECT]` does it by hand, and `scan` does it too. Claude, Codex and Cursor were each checked to load a skill through the link (2026-11-24, am-videos).

- A generated skill carries a marker comment, and a generated link points into `.ana/agents/`. Anything else under an agent's name is the project's own and is never overwritten or removed. A real folder that an earlier version copied the skill into is replaced by the link.
- In a git repo the links are added to `.git/info/exclude` without a trailing slash (git treats a link as a file, so a `dir/` rule would not hide it); the project's `.gitignore` is untouched. A wrapper with no git at its root needs nothing.
- The description is a plain (unquoted) YAML value, like the skills that already work in these projects. With many skills installed, a session's skill list may show some by name only (seen with both quoted and plain descriptions, so it looks like a listing budget, not parsing); asking for the agent by name still invoked the skill in a test.

## Installing and renaming agents

`autopilot agent install PROJECT FILE [--name NAME]` copies an agent file into the project as `.ana/agents/NAME/agent.md`, sets its `name`, and syncs its skill. The name defaults to the file's own; pick another when it would clash with something the project already calls by that name. `autopilot agent rename PROJECT OLD NEW` moves everything the name lives in: the `.ana/agents/<name>/` folder and the file and `name` inside it, the earlier runs (so `ask` still resumes its session), the daemon's keys, and the skill. A running agent is renamed after it finishes.

Every project with agents gets the autopilot commands its skills run (`ask`, `run`, `status`) allowed in its personal `.claude/settings.local.json`, so a chat can use them without a prompt. Existing settings are kept; in a git repo the file is kept out of git when nothing ignores it already.

## Not yet

Budget logic that reads live token usage, file watching (each tick rescans instead), inherited default agents, and boundary enforcement by hook. See the design doc's open points.

## Service

`autopilot service install` writes the LaunchAgent and starts it; `uninstall` stops and removes it; `print` shows the plist. launchd starts jobs with a minimal PATH, so install records the directories of `claude`, `git`, `docker` and `agt` found at install time. Re-run `install` after `claude` moves (for example a new nvm Node version). The log is `state/daemon.log`.

## Test

```bash
python3 autopilot/test_autopilot.py
```
