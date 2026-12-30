# autopilot

The daemon that works through the backlogs of `.ana` projects. Design: [`docs/autonomous-backlog-design.md`](../docs/autonomous-backlog-design.md).

No model runs inside it. It reads the project registry, launches each project's agents when their `triggerSchedule` comes due or a `ready` item is assigned to them (`triggerAssigned`), and holds them back when the token intensity has no free slot. Every judgment happens in the agents it launches.

Dependency-free Python, like `agent-layer/`. Item files are read with `agent-layer/scripts/ana_items.py`. The commands below are typed as `ana <verb>`. `autopilot <verb>` still runs: the login service starts `autopilot daemon`, and a run already in flight may call this file.

| Path | What |
|---|---|
| `autopilot` | the daemon process the login service starts (`autopilot daemon`), its config and tests. The verbs live on `ana`: `ana status`, `ana run`, `ana ask`, `ana intensity`, `ana service`, and the rest below |
| `service.py` | the macOS LaunchAgent `com.tjdsneto.autopilot` that keeps the daemon running from login |
| `autopilot_core.py` | intensity, agent files, due checks, dispatch, run records |
| `cron.py` | five-field cron expressions |
| `subagents.py`, `preamble-chat.md` | each agent as a subagent a chat session can dispatch, in every enabled harness whose engine any agent names (Claude, Cursor, Codex, Antigravity, DSH), and as a Claude Code or Cursor slash entry (`/.claude/skills/<name>/SKILL.md`, `/.cursor/skills/<name>/SKILL.md`) that makes the session take the role |
| `preamble.md` | what every ana agent is told at dispatch, filled in per run: its boundaries and the project's compass (`.ana/compass.md`), which a Claude run already has from `.claude/rules/ana.md` and other engines get pasted in (see Boundaries), where mistakes and learnings are (read when they bear on a step, not loaded), where the report and documents go, and how to ask Tiago (the `agent-inbox` skill's "Unattended agents" rules). An agent's own `agent.md` says only its role in its project. Claude-family runs get no positive tool allow-list; `ana` and `agt inbox` are on PATH |
| `config.json` | intensity presets, the schedule, how each engine is launched, and the `inbox` command runs are posted to |
| `state/` | gitignored: manual override, when each agent and each project last fired, running runs |
| `test_autopilot.py` | contract tests; the engine is a fake script |

## A project opts in

`.ana/settings.json`:

```json
{"version": 1, "autopilot": {"enabled": true, "maxAgents": 1, "engines": ["claude"]}}
```

Nothing runs for a project without `"enabled": true`.

`maxAgents` (default 1) is how many of the project's non-essential agents may run at once. `maxAgentsWhenContended` (optional, default `maxAgents`, never above it) is a lower cap the project keeps while another project waits for a slot, so a project with a long queue can burst when it is alone without starving the others: `{"maxAgents": 3, "maxAgentsWhenContended": 2}` runs up to 2 while another project waits for a slot and up to 3 when none does. "Rules" below says the order slots are given out in.

A project may also set `shipMode` to `ship`. Absent, or any other value, the mode is `human`: the reviewer records a pass and Tiago sets `approved` and `approvedBy: human` before the shipper runs. `ship` lets the reviewer set that date and `approvedBy: agent` on a pass, and only when the project's boundaries say the reviewer may. An item with `shipMode: human` still waits for Tiago. An item cannot set `ship` to skip him while the project is `human`. The shipper does not run unless `approvedBy` is `agent` or `human`. Either approval goes through a command (`ana issue verdict <id> pass --approve` for the reviewer, `ana issue approve <id>` for Tiago) that makes the item `ready` with `assignee: shipper`, which is what the shipper waits on.

`reviewMode` says how work reaches the reviewer: `issue` (the `## Work` report in the item) or `pull-request` (a pull request the worker opens and names in the item). Absent means `issue`. Any other value is also `issue`, and the run is told the setting is wrong. The daemon writes the project's mode into every agent's preamble, so agents never infer it from a GitHub remote or from who owns the project. It is separate from `shipMode`, which is about who approves the ship.

Rolling it out: an existing project needs no change to stay on `issue` (missing `reviewMode`), and `update-ana-projects` never adds `shipMode` or `reviewMode`. Write `"reviewMode": "issue"` to make a no-pull-request project explicit (personal projects, and am-videos, which is a work project with no pull requests). Only a project that really reviews through pull requests gets `"reviewMode": "pull-request"`, set by hand; check that its own worker, reviewer and shipper files agree with it. A GitHub remote does not imply pull requests.

`visualBugFinder.promotion` (optional): `inbox-all` (default if missing), `inbox-critical`, or `auto-ready`. Read only by the visual-bug-finder agent.

## Agent files

Each agent has its own folder, `.ana/agents/<name>/`. The definition is `agent.md` in it: flat frontmatter, then the prompt. The same folder holds the agent's generated skill (`SKILL.md`) and whatever it keeps for later (the project-manager's `plans/`). A file left in an older layout (`.ana/agents/<name>.md`, or `<name>/<name>.md`) is reported as broken rather than ignored. The folder name is the agent's name; a `name` field that disagrees is reported too.

```markdown
---
name: project-manager
triggerSchedule: "0 9 * * 1"
engine: claude
model: claude-sonnet-5-5
essential: false
---
The prompt the agent runs with.
```

| Key | Meaning |
|---|---|
| `triggerSchedule` | five-field cron, local time; also accepts `daily`, `weekdays`, `weekly`, `daily@HH:MM`, `weekly@day`, `weekly@day@HH:MM` (`day` is sun…sat or 0–6). Raw cron strings are unchanged |
| `triggerAssigned` | `true`: the item trigger. Run as soon as a `ready` item is assigned to this agent (`assignee: <name>`), one run at a time, and again after each run while items are still waiting. It needs no schedule. The daemon holds a ready item whose `dependsOn` is not complete: for the shipper (`shipper` or `mayMerge: true`), every dependency must be closed as completed (`0071 waits on 0070`); for every other agent, every dependency must have passed review (`reviewVerdict: pass`) or closed as completed (`0071 waits on 0070 (not yet past review)`). A dependency that will never complete (no such item, or closed as discarded or deferred) is named in the skip reason and by `ana validate`. A run that leaves the waiting items exactly as it found them is not repeated until one of them changes, except to retry a failed run (see `retries`). A `triggerSchedule` beside it keeps running on its own (the project manager's weekly visit), not as a retry. No agent is started for an item assigned to `human` (Tiago's turn) or `interactive-session` (a session he drives). See "Assignment and hand-over" in the design, section 4 |
| `takesUnassigned` | with `triggerAssigned`: `true` also counts the `ready` items with no assignee. The worker has it: an unassigned ready item is the worker's. The routing keys from before the ready + assignee model (`triggerState`, `requiresState`, `requiresFields`, `requiresMissing`) are no longer read: an agent file with one is held, with a problem that names `triggerAssigned` |
| `waitsForDependencies` | **retired and ignored** (kept only so older agent files still parse). The daemon now holds incomplete `dependsOn` items on every `triggerAssigned` agent with no agent key needed |
| `retries` | with `triggerAssigned`: how many times a failed run is retried while its items are unchanged (default 3). The first retry waits `retryAfterMinutes` from `config.json` (default 15), each later one twice as long. A finished run, or a change to the items, resets the count |
| `engine` | an enabled engine from agent-tools/manifest.toml `[harness.*.engines]`; it must also have a launch recipe in `config.json`, and be in the project's `engines` list when one is set. Besides `claude`, `deepseek`, `codex` and `cursor`, it accepts `agy` (Antigravity; `antigravity` is an alias) and `dsh` (DeepSeek Harness; `deepseek-harness` is an alias). A disabled harness's engines are rejected before launch |
| `model` | passed to Claude and Codex as `--model`; an Antigravity model is one of its Gemini ids (`gemini-4-hydrogen-*` from `agt models list agy`); a DeepSeek Harness model is pinned per run by a profile patch on the profile's default provider (`agt models list dsh`). Claude-family launches do **not** take `--allowedTools`; an older `allowedTools` frontmatter key is ignored for dispatch (chat subagents may still read bare tool names from it). Codex and Cursor never get an allow-list from ana |
| `allowedTools` | **ignored for Claude/DeepSeek dispatch** (kept so older agent files still parse). Do not maintain Bash path lists for Claude — the self-edit wall is `--disallowedTools` + agent-guard, not a positive allow-list |
| `fallbacks` | comma-separated `engine/model` pairs tried, in order, when the primary cannot start. The daemon asks `agt budget available` about each pair; engines not enabled in the harness registry are skipped. An entry that is not `engine/model` skips the agent |
| `description` | one line on what the agent does; it goes into the generated subagent and slash entry |
| `essential` | `true` runs even when intensity is `off` and does not use an agent slot |
| `enabled` | an agent is on by default; `false` turns this one off (the project's own switch is `autopilot.enabled` in `.ana/settings.json`) |
| `editClaudeFolders` | `true` lets this agent's runs edit a nested `.claude/skills/`, `.claude/commands/` or `.claude/agents/` folder inside the repo (a craft skill). Claude Code refuses those writes in unattended runs; the ana plugin's agent-guard approves them for an agent that opts in, through the Edit and Write tools only. The project's own Claude, Codex and Cursor agents and skills are never opened by this |
| `devEnv` | `true` lets this agent claim a runnable dir (a main checkout registered with Watts's `dev-env`) with `autopilot claim <dir> --task "…" [--branch …]` and free it with `autopilot release <dir>`; its preamble says how. `claim` runs `dev-env claim` as the run's session with the pid of the run's own process (`ANA_RUN_PID`), so no shell variable has to pass a permission check, a run that dies is freed by dev-env's reaper, and whatever a run leaves claimed (`claims.json` in its run folder) is released when it is reaped. It never queues or forces; a busy dir is the agent's to report, and the daemon starts the agent again later even though its items did not change (after 10, 20, 40 minutes, then hourly; `busyRetryMinutes` in `config.json`), without counting the run as failed. Only inside a run: outside one, both refuse. A claim records where the checkout was (its branch, or its commit when detached) as the restore ref: `release` refuses until the checkout is back there, and a run that ends with it elsewhere is not released, because dev-env would grant it to the queue head on a branch. The daemon claims it again for the run's session with its own pid, so the reaper keeps it, records it in `checkoutsLeft` (`meta.json`), a `checkout.left` log event and `checkoutHolds` in its state, and asks Tiago urgently, naming who holds it. Each tick it releases the hold to the queue once the checkout is back on its ref and he has answered, re-claims with its new pid after a restart, and drops the hold when someone releases the dir by hand. A dir another live session already holds is never forced: the urgent entry names that session instead. The preamble of a `devEnv` agent carries the live-check protocol (preflight, detached checkout of the branch tip, rebuild what it touched, check, restore, release) |
| `mayMerge` | marks the agent that ships. It does not add a tool deny: merging is not prohibited. Add a deny when a run shows it is needed |

**Engines.** The enabled set is agent-tools/manifest.toml `[enabled] + [harness.*.engines]`; `agt harnesses` prints it. `claude` and `deepseek` are Claude Code, the second through `claude-deepseek`; `codex` is `codex exec`; `cursor` is `agent -p`; `agy` is the Antigravity CLI (`agy --print`, the prompt as its argument, `--conversation` to resume); `dsh` is `dsh --profile headless`, the task on stdin, the session id its own, and the model pinned by a generated `model.yml` profile patch (`agent-default-model`) on the profile's default provider. Both run unattended like Cursor's `--force` (Antigravity `--dangerously-skip-permissions`, DSH `--permission-mode danger-full-access --approval-policy never`). Their engine-assigned session ids land in `engineSessionId`, so `autopilot ask` / `ana ask` resumes the right conversation. `agt budget` reads no window for either provider yet, so a candidate on them is `unknown` and is not held.

Agents may arm a later re-dispatch on an issue with `ana issue defer` (sets `dispatchAfter` and related frontmatter). While that time is still in the future, the item does not count toward the waiting set for item-triggered agents. When it elapses, the daemon fires the agent once even if the items fingerprint is unchanged. A run that leaves the past-due `dispatchAfter` behind is held like any other unchanged run: retried only after a failure, with the `retries` backoff.

A temporary blocker (a refused claim, a dirty checkout) is what `ana issue defer` is for. An incomplete `dependsOn` is not one: it clears only when that item passes review (or ships, for the shipper), so the daemon holds it. On a temporary blocker the agent defers the item with a backoff and stops, rather than handing it over. `defer` works on a `ready` or an `in-progress` item, so an agent that took the item before hitting the blocker can still defer it. When a run ends, an item it deferred (it carries a `dispatchAfter`) is released back to `ready` without counting a hand-over and without a "left in progress" notice to Tiago; a deferred item is deliberately parked, not abandoned. Only an in-progress item left behind with no `dispatchAfter` is counted as a hand-over.

### Subagents

Each agent is also rendered into the project in every enabled harness whose engine any agent names in `engine` or `fallbacks`, so a chat session in that harness can dispatch it. The harness's folder, filename, layout and renderer come from agent-tools/manifest.toml `[harness.*.agents]`: `.claude/agents/<name>.md`, `.cursor/agents/<name>.md`, `.codex/agents/<name>.toml`, `.agents/agents/<name>/agent.md`, `.dsh/skills/<name>/SKILL.md`. Claude Code and Cursor also get a slash entry, `.claude/skills/<name>/SKILL.md` and `.cursor/skills/<name>/SKILL.md`, beside the subagent: typing `/<name>` makes the session work as that role rather than dispatching a subagent. A harness dir is created only when an engine it owns is used; the agent's chosen engine therefore always gets its copy, and a project with no agent on Antigravity gets no `.agents/agents`. A generated file carries the autopilot marker; a file without it is the project's own and is never touched. A child repo gets a symlink to each generated file.

### No agent changes an agent

An ana Claude-family run may use the engine's tools freely, except it may not change ana agents, ana skills, its project's Claude, Codex and Cursor agents and skills, or the guard's own list of read-only commands (below). An autopilot run on Antigravity (`agy`), DeepSeek Harness (`dsh`) or Cursor is guarded the same way. Ana agents are `.ana/agents/<name>/agent.md` and the subagents generated from them. Ana skills are `.ana/agents/<name>/SKILL.md`, links that resolve there, and the ana skill sources. The project's engine agents and skills are the `.claude`, `.codex` and `.cursor` `agents/` and `skills/` folders, and `.agents/skills/`, on the project root or on a git checkout inside it. A nested package's own `.claude` is not those. Plans and notes inside an agent folder stay writable. Layers enforce the wall for every guarded engine:

- **Every Claude session with the ana plugin** runs its `agent-guard` hook (`agent-layer/plugins/claude/hooks/agent-guard`). A protected change is refused in an autopilot run (`ANA_AGENT` set). The prohibition binds only those runs. Any other session without permission prompts (bypass, dontAsk) is Tiago's own, so it is let through. Anywhere else it is asked, and the prompt says that the session is not an autopilot run and names what matched: agents and skills, the guard's list, or `~/.gemini`. Bash is checked by what the command names, so a command that only reads is still asked when the guard cannot tell (a loop, a `$(…)`). A script that builds the path itself is not seen.
- **Every Claude-family autopilot run and ask** also gets `--disallowedTools` deny rules for those paths (Edit, Write and MultiEdit). They hold in every permission mode. Nothing else is denied. Add a deny when a run shows it is needed. Codex stays without an ana allow-list or deny-list and is skipped until it has a guard.
- **Every Antigravity (`agy`) run and ask** is covered by the installed Antigravity plugin `agent-guard` (`~/.gemini/config/plugins/agent-guard`, installed by `agent-layer/scripts/install-plugins` from `agent-layer/plugins/agy/`). Its `PreToolUse` hook runs `agent-layer/plugins/agy/agent-guard-agy`, which turns each Antigravity edit tool call (`write_file`, `edit_file`, `write_to_file`, `replace_file_content`, `multi_replace_file_content`, `notebook_edit`) and `run_command` call into an event `agent-guard`'s `decide` reads, and prints `{"decision": "deny", "reason": ...}` on a deny. The daemon confirms the installed plugin and adapter before a launch and skips the candidate (or refuses a resume) when they are missing; a run may not edit anything under `~/.gemini` (the plugin wiring in `~/.gemini/config/plugins/agent-guard` or `~/.gemini/config/config.json` included) through a tool call or shell.
- **Every DeepSeek Harness (`dsh`) run and ask** gets a per-run `--patch <run-dir>/agent-guard.yml`, rendered at launch from `agent-layer/plugins/dsh/agent-guard.yml` and pointing at `agent-layer/plugins/dsh/index.js`. That Cordis plugin's `tools/pre-execute` handler turns its `write`, `edit`, `apply_patch` and `bash` calls into `agent-guard`'s decision and maps a deny to `{ kind: 'deny', reason }`. The daemon confirms the adapter and template before a launch and skips the candidate (or refuses a resume) when they are missing.
- **Every Cursor run and ask** gets `--plugin-dir <ana>/agent-layer/plugins/grok-guard` on `agent --print`. Since 2026-12-24 `agent` is Grok's agent host (same Cursor Pro+ account), which reads a `--plugin-dir` `hooks.json` in Grok's own format, so the Cursor-format `cursor-guard` loads with no hooks there (ana 0234). The guard plugin lives under `agent-layer/plugins/` and is passed at launch rather than installed into `~/.grok/` or `~/.cursor/`. Its one `PreToolUse` group has no matcher, so every tool call reaches the adapter, and its handler runs `agent-layer/plugins/grok-guard/hooks/agent-guard-grok` with `failClosed: true`. The adapter checks a shell tool (`run_terminal_command`, or `Shell` under Grok's Cursor preset) as Bash, and any other tool that names a file and is not a known read-only tool (`write`, `search_replace`, `hashline_edit`, `Delete`, …) as an edit of that file, reading `resolvedPath` first. `agent-guard`'s `decide` makes the call; a deny is printed as Grok reads it, both the flat `permission: deny` with `user_message`/`agent_message` and `hookSpecificOutput.permissionDecision: deny`, and `{}` otherwise. Inside a run, a call the adapter cannot check (an unreadable payload, or `agent-guard` failing to load) is refused. The daemon confirms the plugin, its manifest, its `hooks.json` and the adapter it names before a launch and skips the candidate (or refuses a resume) when they are missing, when the handler is not `failClosed`, or when the group has a matcher; a run cannot turn its guard off by editing a config file. The old `cursor-guard` stays in the tree, unused, until the Cursor CLI is clearly gone.
- **A `codex` candidate is skipped** until Codex has a guard: `choose_launch` skips it and `ana ask` refuses a Codex run, with a reason naming the missing guard.
- **Outside an autopilot run** (`ANA_AGENT` unset) the Antigravity, DeepSeek Harness and Cursor adapters never deny and never ask, so Tiago's own sessions behave as they do without them.

#### The guard's list of read-only commands

A Bash line that names something protected goes through only when every command in it is known to only read. The guard's code knows the common ones (`cat`, `grep`, `git log`, …). Two files add more (ana 0257):

- `agent-layer/guard-read-only.json`, versioned in this repo, holds in every project. It starts with `dev-env status` and `ana error list`.
- `.ana/guard-read-only.json` holds in that project only. It is not created up front. An entry there replaces the global one with the same `command`.

Both have the same shape:

```json
{
  "version": 1,
  "scope": "project",
  "commands": [
    {
      "command": "ana error list",
      "options": ["--json", "--dir <value>"],
      "source": "cli/ana, cmd_error_list: loads the registries and prints them"
    }
  ]
}
```

`scope` is `global` in the global file. `command` is the exact words, without a folder. `options` are the only ones it may be given; one that takes a value is written `--dir <value>`. With no `options`, only the bare command passes. `source` says where the code that shows it only reads is. Anything else on the line refuses it as before: an option or argument that is not listed, a further subcommand, a variable set in front (`PATH=… ana error list`), or an option's value with a variable, a glob or braces in it, since the shell may turn that into more options.

**To add an entry,** read the command's code first, and add it only when that code, with the options you list, only reads. Write in `source` what you read. Then run `ana validate`, which reports a file that does not load, an unsound entry, and a command listed twice, with the same check the guard uses. The guard skips an unsound entry and ignores a file that does not load, so a mistake refuses more and never less. The next tool call reads the new list; nothing needs a restart.

**Who may:** Tiago, or a session he asks. An autopilot run may not change either file, in any folder: the hook refuses it, and so do the deny rules. A command that writes records (`ana issue take`, `ana error add`, `agt registry intent`, `dev-env claim`) stays off the list unless Tiago decides otherwise.

**What can never be listed:** a command whose first word is a shell, an interpreter, an editor, a wrapper that runs another command (`env`, `xargs`, `sudo`, `npm`, `make`), a file writer (`cp`, `rm`, `tee`), or a command whose options the guard's code already checks (`git`, `find`, `sed`, `sort`, `tree`, `yq`, `uniq`). The check looks at the first word only. Whether `docker exec …` or `ana agent set …` reads or writes is for whoever adds the entry to see.

The daemon writes definitions itself (`autopilot agent install|rename`, `subagents sync`); those are not tool calls and are unaffected.

## Rules

- **Intensity:** a manual override (`autopilot intensity high --for 2h`, or `--until-change` to end it when the scheduled level next changes; `auto` clears it) wins over the schedule in `config.json`. The web app's Now page sets the same override through the `intensity.set` lever. The first matching schedule rule wins, and a window may wrap past midnight. Each preset sets how many non-essential agents may run at once.
- **Slots are shared across projects.** The intensity preset sets the slots for the whole system. Each tick first collects every agent that is due, then gives out the free slots one at a time: the next slot goes to the waiting project that holds the fewest slots (running ones count), then to the one whose last start by the daemon is oldest (`projectFiredAt` in `state/`; a project with no start yet goes first), then in registry order. Within a project, agents go in the order they are listed. Slots go first to projects under their `maxAgentsWhenContended`; a slot still free after that goes to a project under its `maxAgents`, which happens only when no other project can use it. A held agent's wait names what held it: `intensity <name> has no free agent slot`, `project at its cap of N`, or `project at its cap of N while other projects wait for a slot`. A run already going is never stopped to free a slot. Essential agents start outside the count, as soon as they are due.
- **A held run fires once later.** A due agent held back by intensity or a cap stays due, and fires once when a slot frees. Missed slots never replay one by one.
- **First sight starts the clock.** A newly seen agent does not replay its history; its schedule counts from that tick.
- **Runs** land in `<project>/.ana/runs/<stamp>-<agent>/`: `prompt.md`, `meta.json` (engine, model, session id, pid, trigger, start and end), `output.json`, `stderr.log`, `exit_code`, and the agent's `report.md`. The session id is chosen before launch (`--session-id` for Claude; Cursor and Codex assign their own and ana records that as `engineSessionId` when it differs). When a run ends, **only that run's own session** is archived — Claude in Cursor's Agents window, Cursor via the Agents composer list (or chat meta when headless), Codex via `codex archive`. Other chats in the same project are left alone. The transcript stays, and `autopilot ask` still resumes it.
- **A used-up account window is not a retry.** A run that fails because the model's account window is used up does not increment `retries`. The next model in `fallbacks` is started on that tick. That model stays out until the reset time in the output, or five hours, or until budget says unavailable and later available.
- **Finished runs go to the inbox.** When `inbox` in `config.json` names a command (`["agt", "inbox"]`), the daemon posts each finished run once, as script `autopilot`: the title names the project, agent, and outcome; the summary is the report's two-line gist (outcome + what Tiago must do, capped at 300 characters, falling back to the first line when the report has no gist); and `detail` holds the full report, trigger, engine/model, and run folder. A failed run (non-zero exit or no `report.md`) is posted at normal priority with the tail of `stderr.log`; a clean one at low. The entry id, or the error when posting failed, is kept as `inboxPost` in `meta.json`, which is also what stops a second post.
- **The watchdog flags a live run; it stops nothing.** Every tick, after reaping, the daemon checks each running run for three fixed signals. `quiet`: its activity source has not been written for `quietMinutes` (20), counted from the run's start while the source does not exist yet. The source is Claude Code's live transcript for `claude` and `deepseek` (`~/.claude/projects/<the project root with every character but letters and digits as "-">/<sessionId>.jsonl`, found by `activity_source` in `autopilot_core.py`) and the streamed `output.json` for `codex`, `dsh`, `cursor` and `agy`. `long`: running at least `longFactor` (3) times the median of the agent's last 10 finished runs in the project (exit 0 and a report), and at least 30 minutes, or `longFallbackMinutes` (120) with fewer than 5 such runs. `repeat`: the same tool call (name and exact input) `repeatCount` (5) times among the last `repeatWindow` (20), from Claude `tool_use` blocks, Codex `command_execution` items, and Cursor and Antigravity tool-call events with inputs in the source's last 256 KB. Each signal is recorded once per run, also across a daemon restart: a `{signal, at, detail}` entry in the run's `meta.json` `watchdog` list (with `inboxPost`), a `run.watchdog` line in the dispatch log, and one normal-priority inbox info post naming the project, agent, run folder, items, pid and elapsed time. The run keeps its slot, its process and its items, and is reaped like any other. Thresholds come from an optional `watchdog` object in `config.json` with the keys above.
- **Needs-a-look digest.** When `digest` in `config.json` sets a `schedule` (currently `"0 8,20 * * *"` scoped to `projects: ["ana"]`; omit or empty `projects` to cover all registered projects), the daemon tick runs the deterministic digester on that cron (and `ana runs digest [--project P] [--dry-run] [--json]` runs it on demand across all registered projects by default). It gathers current `needsLook` runs (`failed` or `lost` within the last 24 hours that have not been marked `looked`), skips any run that already has a `digested` receipt matching its outcome and exit code, and posts one readable inbox summary (project, agent, issue ids, when, one-line cause). On success it writes the entry id to `<run>/digested`; on a failed post it leaves `<run>/digested` unwritten (and retries after 15 minutes in the daemon) so the post is retryable. It never marks runs `looked`: runs stay in `needs a look` until Tiago or a session marks them with `ana runs look` or the Now page.
- **Worker completed-work reports** are a separate info post. The worker writes the report into `## Work` (or the PR description when `reviewMode` is `pull-request`) and runs `ana issue report-post <id> --commit <sha>` (optional `--attach` / `--embed` / `--pr-url`). That posts summary + detail with `source` on the issue or PR, records `reportInbox` / `reportCommit` on the item, and skips a second post for the same commit. The command builds the post: a title with the item's id and title, a short first panel that recalls the item and lists what changed and what is Tiago's to do, and a page that opens with the Evidence images (each its first screen) beside their captions and folds the branch, commits and changed files. In `issue` mode it refuses a report with a missing part and names it. A missed-intent follow-up is a new linked ana issue citing that inbox id, the original issue/PR, and the tested commit (`agent-layer/templates/corrective-issue.md`); the original report stays history. v1 filing is chat/`ana issue new`; an inbox “file correction” action is deferred.
- **The dispatch log** (`dispatchLog` in `config.json`, `state/dispatch.jsonl`) is one JSON line per event: `intensity` when it changes; `decision` (fire, wait, skip, baseline, with the reason) when an agent's decision differs from the last one logged, so a held agent is logged once rather than every tick; `run.start`; and `run.end` with the outcome (finished, failed, or lost when the process vanished without an exit code), the usage and the inbox entry. `meta.json` gets the same `usage`: tokens, cost, turns and duration from the engine's JSON result. The web app reads this log.
- `autopilot run PROJECT AGENT [--issue ID | --goal TEXT]` launches one agent now and ignores schedule and intensity: you asked for it. `--issue` pins the run to that one item (preamble and `meta.json` `items`); the id must already be waiting for the agent (ready and assigned to it, or unassigned for one with `takesUnassigned`), otherwise the command refuses. `--goal` focuses the run on a free-text goal (preamble and `meta.json` `goal`) when the work is not an issue; it is mutually exclusive with `--issue` and leaves ready items untouched. Neither takes or parks sibling ready items. Examples: `ana run agent-tools worker --issue 0048`, `ana run agent-tools worker --goal "audit the login flow"`. The daemon still reaps the run and posts it to the inbox.
- `autopilot ask PROJECT AGENT "question"` resumes the agent's latest session (`--resume`, same session id) with the question, under the agent's own model and the same Claude deny rules as a normal run, in the foreground, and prints the answer. It is recorded as a run with trigger `question from Tiago` and is not posted to the inbox. It refuses an agent with no run yet or one still running. Permission checks stay on.

## Boundaries

The general boundaries, `agent-layer/boundaries.md`, hold in every ana project (ana 0242). A project's own `.ana/boundaries.md` comes on top: it adds rules, or allows there what the general ones keep for an approval. Both have three sections. `Every session` binds attended and unattended sessions alike, and holds the only absolute "never": reading or showing a secret. `Attended sessions` lists what a session Tiago is chatting in asks him about first; nothing there is forbidden. `Unattended runs` forbids that same list to autopilot runs, save the exceptions it names.

The boundaries bind every session and agent working in the project, so they live where every session loads it, not in each agent: the ana protocol's rules file, `.claude/rules/ana.md` at the project root (the folder holding `.ana/`; written by `apply-ana-project`, see `agent-layer/scripts/ana_rules.py`), carries a copy of both files, and the daemon keeps it in step with them every tick and again before each dispatch. Claude Code loads every `.claude/rules/*.md` in sessions started in the project or in any folder below it, child repos included (a work wrapper over several repos needs one copy for all of them), in headless runs, and in subagents; each was checked on 2026-11-25 in am-videos. The text is copied rather than imported: from a child repo (`am-videos/repo`) a session skipped an `@.ana/boundaries.md` import. A file named anything else (`CLAUDE.ana.md`) is not loaded.

- **Enforced at dispatch.** No Claude run starts, by schedule, trigger or `autopilot run`, while the rules file does not carry the current boundaries and cannot be made to.
- **Not a tool deny.** An agent is told the boundaries and can edit `.ana/boundaries.md` and `.claude/rules/ana.md`. The daemon rewrites the rules file from the boundaries before a run. Add a deny if a run rewrites them.
- **Ours only.** A `.claude/rules/ana.md` without ana's marker line is the project's own: it is never touched, and no Claude run starts until it is renamed. A project with no `boundaries.md` still gets the file, with the general boundaries. In a git repo the file is added to `.git/info/exclude`. The block an earlier version kept in `CLAUDE.local.md` is removed by the sync.
- **Codex** reads `AGENTS.md` instead, and stops at a child repo's git root, so Codex subagents get the boundaries pasted into their own file.
- **Mistakes and learnings are not loaded**, to keep sessions' context for the work: the preambles point at `.ana/mistakes.json` and `.ana/learnings.md`, to be read when they bear on a step. The ana plugin's session-start hook still shows interactive sessions the top recurring mistakes.

## Subagents

Every agent is also installed wherever a chat session in its project can dispatch it ("have the reviewer look at 0131", or the tool's own way of picking a subagent). The agent file stays plain; `subagents.py` generates, per agent:

- `.claude/agents/<name>.md` — Claude Code.
- `.claude/skills/<name>/SKILL.md` — Claude Code slash entry: typing `/<name>` makes the current session work as that role (the subagent still exists, for dispatching). Its body is the same preamble plus the agent's prompt, with one line that maps the typed text (`$ARGUMENTS`) onto the task. No `tools` or `model`: a skill inherits the session's.
- `.cursor/agents/<name>.md` — Cursor's native subagent format (`model`, `readonly`, no tool list). Cursor also reads `.claude/agents` through its Claude compatibility layer, so the two may both appear; the native one should win.
- `.cursor/skills/<name>/SKILL.md` — Cursor slash entry: typing `/<name>` makes the current session work as that role (the subagent still exists, for dispatching). Same body as the Claude slash entry, with the boundaries pasted in because Cursor does not load `.claude/rules/ana.md`. No `model`: a skill inherits the session's.
- `.codex/agents/<name>.toml` — Codex (`name`, `description`, `developer_instructions`).
- `.agents/agents/<name>/agent.md` — Antigravity, which lists it as a custom subagent (`subagent: true`) and lets it start a session as itself (`mainAgent: true`).
- `.dsh/skills/<name>/SKILL.md` — DeepSeek Harness, which has no project-level agent files: a session takes the role by loading the skill, or hands that text to a subagent it starts.

Each holds the chat preamble (`preamble-chat.md`: boundaries, the compass, where mistakes and learnings are, where kept documents go, and that its final message is its report) followed by the agent's prompt under "Your role". Cursor, Codex, Antigravity and DeepSeek Harness have the boundaries and the compass pasted in; the Claude subagent and slash entry rely on `.claude/rules/ana.md` (see Boundaries). Claude and Codex were each checked to list all four am-videos agents (2026-11-25); Cursor's native files were added 2026-12-08 and have not been checked in its agent picker yet.

- **Antigravity workspaces.** Checked 2026-12-08: in `am-videos`, a project Antigravity has opened, `agy agents` lists all five from the folder itself. A repository the CLI has not opened listed none until its folder was passed with `agy --add-dir <repo> agents`.
- **Child repos.** Every tool looks for project subagents only where a session starts, so a session started in a wrapper's child repo would not see them. The sync links each generated file into every git repo below the project (up to three folders down; worktrees and `node_modules` are skipped): `repo/.claude/agents/worker.md -> ../../../.claude/agents/worker.md`, and likewise under `.claude/skills/`, `.cursor/skills/`, `.agents/agents/` and `.dsh/skills/`. The links are relative, kept out of the child's git through its `.git/info/exclude`, and removed when the agent goes; a file the child repo has under an agent's name is its own and is kept. Checked 2026-11-25: from `am-videos/repo`, Claude dispatched the linked shipper and it had the boundaries. Codex, from the same folder, did not list or spawn them, linked or copied; not resolved.

- **Tools.** A subagent's tool list takes bare names, so `Bash(git -C repo log:*)` becomes `Bash`: the finer limits an agent has in an autopilot run come from the dispatching session's own permissions here. Antigravity has its own registry (`read_file`, `edit_file`, `write_file`, `run_command`, `manage_task`, `invoke_subagent`, `search_web`), so the grants are mapped onto it; an unmapped name makes its subagent hang, and an empty list would leave it read-only. The model is written onto the subagent of the engine the agent runs on: a Claude model on the Claude file, an OpenAI model on the Codex file. Antigravity takes only `inherit`/`flash`/`pro`, so its file names no model.
- **Kept in step.** The daemon syncs every tick, so a new, changed or deleted agent file, or a change to `boundaries.md` or `compass.md`, reaches the subagents within a minute; `autopilot subagents sync [PROJECT]` does it by hand, and `scan` does it too. A broken agent file keeps its existing subagents until it is fixed.
- **Ours only.** A generated file carries a marker line, and anything else under an agent's name (the project's own `video-critic.md`, say) is never overwritten or removed. In a git repo the generated files are added to `.git/info/exclude`; the project's `.gitignore` is untouched.
- **The relay skills are gone.** Earlier versions installed a skill per agent that relayed questions through `autopilot ask` (`.ana/agents/<name>/SKILL.md`, linked from `.claude/skills/` and `.agents/skills/`); sync removes those. The Claude Code slash entry above is a different, newer skill — it is written in `.claude/skills/` and is not a relay, so the cleanup tells the two apart. `autopilot ask` itself still works from a shell.

## Installing and renaming agents

`autopilot agent install PROJECT FILE [--name NAME]` copies an agent file into the project as `.ana/agents/NAME/agent.md`, sets its `name`, and syncs its skill. The name defaults to the file's own; pick another when it would clash with something the project already calls by that name. `autopilot agent rename PROJECT OLD NEW` moves everything the name lives in: the `.ana/agents/<name>/` folder and the file and `name` inside it, the earlier runs (so `ask` still resumes its session), the daemon's keys, and the skill. A running agent is renamed after it finishes.

Every project with agents gets the autopilot commands its skills run (`ask`, `run`, `status`) allowed in its personal `.claude/settings.local.json`, so a chat can use them without a prompt. Existing settings are kept; in a git repo the file is kept out of git when nothing ignores it already.

## Not yet

Budget logic that reads live token usage, file watching (each tick rescans instead), inherited default agents, and boundary enforcement by hook. See the design doc's open points.

## Service

`autopilot service install` writes the LaunchAgent and starts it; `uninstall` stops and removes it; `print` shows the plist. launchd starts jobs with a minimal PATH, so install records the directories of `claude`, `git`, `docker` and `agt` found at install time. Re-run `install` after `claude` moves (for example a new nvm Node version). The log is `state/daemon.log`.

Stopping the daemon (a reinstall, `launchctl bootout`, a logout, Ctrl-C) never cuts a tick short. On SIGTERM or SIGINT it finishes the tick it is in, saves the state, logs `daemon.stop` and exits 0; a signal during the sleep between ticks exits at once. The plist's `ExitTimeOut` of 120s gives launchd room to wait for that. Agent runs are not waited for: each runs in its own process session and keeps going, and the next daemon reaps it from the state. A run is saved to the state as soon as it is launched. A run the state lost anyway (its `meta.json` has a pid and no `ended`, and nothing in `running` names it) is adopted on the next tick (`run.adopted` in the log): tracked while its process lives, then reaped and settled like any other, so its item is put back to `ready` rather than left in progress.

The daemon and `ana` need Python 3.11 or later (`tomllib`). Install writes the first Python that passes that check, preferring `/opt/homebrew/bin/python3`, and puts its folder first on the plist PATH, so a run's `python3` is the same interpreter. It refuses when it finds none, and it starts the daemon's program once on that interpreter before touching the running service, so a broken install fails at install time. On an older Python, `ana` and `autopilot` exit with one line naming the version found.

Every run's environment also carries the `KEY=VALUE` lines of the repo's `.env` (gitignored; a variable already set in the daemon's environment wins). It holds `DEEPSEEK_API_KEY`, which `claude-deepseek` uses before falling back to 1Password, whose authorization can time out on an unattended run. Edits apply at the next launch, with no restart.

## Test

```bash
python3 autopilot/test_autopilot.py
```

## Host lever helper

Run `ana helper` in the foreground, or install its separate macOS login job with
`ana service install --helper`. Use `ana service print --helper` to inspect its
LaunchAgent and `ana service uninstall --helper` to remove it. It listens on
`127.0.0.1:8802`. Set `helperPort` in `autopilot/config.json` or pass `--port`
when running it in the foreground. There is no browser-facing endpoint here.

Every request needs the helper's per-install secret as `Authorization: Bearer <token>`.
The token lives in `autopilot/state/helper-secret`, which the helper creates with mode
0600 at start when the file is missing (a random `secrets.token_hex(32)`). The helper
refuses a request with no secret or a wrong one with 401 and a null `exitCode`, before it
builds any CLI command, whatever the peer and headers. The secret is never put in an
environment variable, so an autopilot run, which inherits the daemon's environment and
`.env`, does not get it. To rotate it, delete the file and restart the helper
(`ana service install --helper`); the server reads the file on every call, so it needs no
restart.

Send `POST /levers/<action>` with `Content-Type: application/json`, the secret, a
registered project name in `project`, and these string fields:

| Action | Additional fields |
| --- | --- |
| `issue.ready`, `issue.backlog`, `issue.approve` | `id` |
| `runs.look` | `run` (run folder name) |
| `agent.set` | `agent`, `key`, `value` |

The response contains `stdout`, `stderr`, and `exitCode` when the CLI runs. HTTP
200 means it exited successfully, and 422 carries a nonzero exit. Refusals and
helper errors return an `error` string and a null `exitCode`. Each POST handled
by the helper appends a `lever` event to the dispatch log, including the target
and CLI exit code if available.

The Compose server sends web writes to this helper using `ANA_HELPER_URL`
(default `http://host.docker.internal:8802` in Compose). It reads the secret from
the file named by `ANA_HELPER_SECRET_FILE` (in Compose,
`${PWD}/autopilot/state/helper-secret`, reached through the read-only projects
mount; only the path is in the environment) and sends it on every helper call. When
the file is missing or empty it answers 503 and does not call the helper.

The server's lever routes (`POST /api/levers/<action>` and `POST /api/runs/look`)
accept only a request whose `Origin` is the configured `ANA_WEB_ORIGIN` (the ana
tailnet URL by default in Compose) or a localhost origin (`http://localhost`,
`http://127.0.0.1` or `http://[::1]`, any port). A request with no `Origin`, such as
a plain `curl`, gets 403: browsers send `Origin` on the web app's POSTs, other local
processes usually do not. These checks stop a confused or well-meaning agent that
reaches for the HTTP API. A same-user process that forges `Origin` or reads the
secret file can still pull a lever, as it can already edit item files. The Log
page's `lever` filter shows the command target and result.
