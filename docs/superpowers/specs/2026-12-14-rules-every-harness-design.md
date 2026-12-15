# Delivering ana's project rules, compass included, to every harness — design

Issue: ana 0148 (its part 0150 is the probe). Written 2026-12-14. Approach chosen by Tiago the same day: C, the hybrid.

## 1. Intent

The compass only works if every agent on every harness has it loaded: goal 1 of `docs/superpowers/specs/2026-12-13-compass-roadmap-milestones-design.md`. The same holds for what ana's rules file already carries: that the folder is an ana project, the issue rule, the roadmap reminder (0142) and the boundaries. Today all of it reaches only Claude Code, through `.claude/rules/ana.md`. A Codex or Cursor session in the same project gets none of it unless it happens to load the generic `ana-project` skill, and that skill cannot carry a project's own compass or boundaries. An autopilot run gets the boundaries through its preamble, but not the compass.

This design delivers the rules, with the compass added, to Claude Code, Codex and Cursor sessions, and the compass to every autopilot run on every engine. It does not change what the rules say.

## 2. What the probe found

`agent-layer/scripts/probe-instructions` (0150) builds a scratch fixture with the two levels of 0148, a personal wrapper with a team repo below it and a local project, puts a token in every candidate instruction file, starts a headless session of each harness in each folder, and asks it to list the tokens it has without reading any file.

| Harness | What it loads | Started in the team repo, does it see the wrapper? | A personal file that adds to the repo's own |
|---|---|---|---|
| Claude Code | `CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules/*.md` | yes, it walks up | yes: `.claude/rules/ana.md`, kept out of git |
| Codex | one file per folder, from the git root down to the start folder; `AGENTS.override.md` replaces `AGENTS.md` | no | no: the override hides the repo's `AGENTS.md` |
| Antigravity (agy) | `AGENTS.md` and `GEMINI.md` of the start folder only | no | no |
| Cursor, DeepSeek (dsh), Gemini CLI | not probed yet: usage limit, no credits, no auth | | |

So a file written at the ana level reaches Codex and agy only when the session starts in that exact folder, and in a local project Codex has no file ana could add without hiding the project's own.

Prior art that changes the picture: agent-tools' agent-registry already injects text at session start. Its `registry-hook` prints the conversation core as `hookSpecificOutput.additionalContext` on Claude Code's and Codex's `SessionStart`, and as `additional_context` on Cursor's `sessionStart` (`agent-tools/modules/registry/plugin/`, spec `docs/specs/plugin.md`). A hook works out the project from the folder the session started in, at any depth, and writes nothing into any repo. agent-tools has a test asserting that Codex uses that context (`modules/inbox/tests/blackbox/test_conversation_agent.py`, `test_codex_session_start_injects_the_core`); it was not run for this design.

## 3. Goals, non-goals, anti-goals

**Goals**

1. Every Claude Code, Codex and Cursor session Tiago starts in an ana project, from the ana level or any folder below it (a wrapper's team repo included), has the project's rules and compass before its first turn. For Cursor, once its probe has settled how (5.3).
2. Every autopilot run, on every engine, has the compass, as it already has the boundaries.
3. Nothing is written into a team repo, and nothing tracked is added to a local project's git (Tiago's two levels, 0148).

**Non-goals**

- Antigravity, DeepSeek and Gemini CLI. They get their own part of 0148 once the probe has measured them (section 5.7).
- Changing what the rules say, and writing any project's compass (the planner's work with Tiago).

**Anti-goals**

- The same text loaded twice in one session: it costs every session, and two copies that drift apart confuse the agent.
- A hook that blocks, slows or breaks a session start. It reads local files only, exits 0 whatever happens, and prints nothing it cannot render.
- A stale rule after Tiago edits the boundaries or the compass.

## 4. Approaches

- **A. Files per harness.** A marked block in each harness's own file at the ana level (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`), and untracked files in local projects. Simple, no plugin. Fails where the probe says it fails: Codex and agy started in a team repo, and Codex in a local project.
- **B. A session-start hook on every harness.** One mechanism; `.claude/rules/ana.md` goes away. Depends on the hook working on each harness, and agy, dsh and Gemini need new plugins first. For Claude it either duplicates the rules file or replaces a path already measured to work.
- **C. Hybrid (chosen by Tiago).** Claude Code keeps `.claude/rules/ana.md`, which now also carries the compass. Codex and Cursor get a session-start hook that ana's installer sets up (ana's plugins today have only a Stop hook). Autopilot runs get the compass through the preamble on every engine. agy, dsh and Gemini wait for their own part.

## 5. Design

### 5.1 One renderer

`ana_rules.render(root)` stays the single source of the text, for the rules file and for the hook. It gains a `## Compass` section, placed right after the opening paragraph and before `## Issues`:

- `compass_text(root)` returns `.ana/compass.md` as written, or "" when the file is missing or holds only headings and comments: the same rule `boundaries_text` applies to an empty boundaries file.
- The section introduces the text in one line (what the compass is and that it is the planner's, edited with Tiago in `/planner`), then the file between `<compass>` tags, the way the boundaries are wrapped.
- An empty compass adds no section.

The compass is inlined, not referenced (writer's call): the compass design caps it at about forty lines, and a reference costs a read the agent may skip. `render` does not cut a longer compass; keeping it short is the planner's job.

### 5.2 Claude Code: the rules file, unchanged path

Nothing changes in how `.claude/rules/ana.md` reaches Claude: `ana_rules.ensure` writes it at the ana level, keeps it out of a local project's git (`.git/info/exclude`), and the daemon refreshes it on every tick. Claude walks up from a team repo to the wrapper's copy (probe, 0150). The only change is the compass section from 5.1, so a compass edit reaches Claude on the next tick.

The roadmap reminder and the issue rule stay where they are in the file.

### 5.3 Codex and Cursor: a session-start hook

One script, `agent-layer/scripts/session-rules <engine>`, is the hook on both engines, called by its absolute path in the agent-layer checkout, so no plugin cache holds a copy of the logic:

- **Codex:** a `SessionStart` entry (`"matcher": "*"`) in the user's `~/.codex/hooks.json`, written by `install-plugins` and appended after the entries already there. It prints `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": <text>}}`. Not ana's Codex plugin `hooks/hooks.json`: Codex records the hooks Tiago trusted in `~/.codex/config.toml` (`[hooks.state."<file>:<event>:<group>:<hook>"]`), and on 2026-12-14 every trusted entry there was in `~/.codex/hooks.json`, none in a plugin's hook file; agent-registry's Codex `SessionStart` runs from that file. Appending keeps the indexes of the entries already trusted.
- **Cursor** (wired only after the Cursor probe, below): a `sessionStart` entry in the user's `~/.cursor/hooks.json`, where agent-registry's Cursor hooks are, printing `{"additional_context": <text>}`. Not on `subagentStart`: ana's Cursor subagents already carry what they need in their files (5.5).

The script:

1. Reads the hook payload from stdin. The start folder is `cwd`; for Cursor, the first of `workspace_roots` when `cwd` is absent (the registry hook reads Cursor the same way).
2. Finds the project in the registry (`agent-layer/registry.json`, through `ana_registry.load`): walking up from the start folder, the first folder that is a registered project's `path`. A session started in a wrapper's team repo finds the wrapper. Not the nearest `.ana/` folder, the rule `project_root` in `cli/ana` uses (writer's call): this machine has unregistered `.ana/` folders that would win, such as `agent-tools/modules/registry/.ana/` (ignored by git, only `issues/` and `notes/`), and the hook would hand those sessions bare rules while Claude, walking up, loads the project's full file. A worktree outside the project folder (a sibling `<project>-wt/` checkout) is under no registered path and gets nothing; Claude gets nothing there today either, and an autopilot run there has its preamble. Worktrees inside the project folder (such as Claude desktop's `.claude/worktrees/`) are covered.
3. Prints nothing (Codex) or `{}` (Cursor) and exits 0 when: `ANA_RUN_DIR` is set, because an autopilot run gets its text from the preamble (5.4) and must not get it twice; no project is found; or anything fails while reading or rendering. An unreadable compass is not a failure: the rules print without their Compass section, so the boundaries still arrive (0173).
4. Otherwise renders `ana_rules.render(root)` without its first line (the marker that says the file is generated, which means nothing outside the file) and prints it in the engine's shape.

The hook renders from `.ana/` at session start, so it is always current; nothing is cached and nothing is written.

The Codex hook prints on every `SessionStart`, a resume or a compaction included, as the registry's Codex hook does (`"matcher": "*"`) (writer's call). A resumed session then holds the text twice, the old copy and the current one; that is accepted, because the inbox and wakers resume Codex sessions routinely and a resumed session that keeps an old compass or old boundaries is the worse failure, and after a compaction the old copy may be gone. Whether Codex also fires `SessionStart` for a subagent thread is checked during the build: if it does and the payload tells a subagent apart, the hook skips it, because `.codex/agents` files already carry the text (5.5); if the payload does not tell, the paste in 5.5 stays and the duplicate is recorded on 0148.

**The Cursor hook is built and tested but not turned on in this build (writer's call).** Its script and tests ship; `install-plugins` writes the `sessionStart` entry into `~/.cursor/hooks.json` only after the Cursor probe (section 10) shows whether Cursor already loads `.claude/rules/ana.md`. If Cursor loads that file from every folder of the fixture, the Cursor hook is dropped and the file is Cursor's path; if it loads it only from the start folder, the hook goes on and the overlap at the ana level is recorded. Cursor autopilot runs and `.cursor/agents` files paste the boundaries today; if Cursor also loads the rules file, they already hold the boundaries twice. That is not made worse here beyond the compass, and is settled with the Cursor result.

Codex runs a hook only once it is trusted. Tiago trusts the new hook once, in his first Codex session after the install (rollout, section 7).

### 5.4 Autopilot runs: the compass in the preamble

`autopilot_core.run_context` gets a `compass_section(root, paste)` built like `boundaries_section`:

- A Claude-family engine is told the compass is already in its instructions, from `.claude/rules/ana.md`.
- Any other engine (Codex, Cursor, Antigravity, DeepSeek) gets the compass pasted, between `<compass>` tags.
- An empty compass adds no section.

`preamble.md` gets a `$compass` placeholder next to `$boundaries`. This is how agy and dsh runs get the compass before their interactive sessions do. A run does not get the issue rule or the roadmap reminder: both are for sessions Tiago drives, and a run already follows its own hand-over protocol.

### 5.5 Chat subagents

The subagent files the daemon renders (`autopilot/subagents.py`: `.claude/agents`, `.cursor/agents`, `.codex/agents`, `.agents/agents`) already paste the boundaries into the non-Claude copies. They get the compass the same way, through the same `compass_section` (writer's call): whether a Codex or Cursor subagent inherits its parent session's hook context is not checked, and pasting is how the boundaries already reach them. The Claude copies say it is in the rules file. In `wrapper-git` projects (tjdsneto-setup) these files are tracked, so a compass edit shows up there as a diff to commit, as a boundaries edit already does.

### 5.6 What this changes in 0148

- Requirement 2 (a marked block in the wrapper-level `CLAUDE.md`, `AGENTS.md` and `GEMINI.md`) and the writer's decision behind it are dropped: the probe showed those files do not reach Codex or agy from the team repo. The rule it served still holds: ana never touches the team repo.
- Requirement 3 (local projects keep ana's text out of git) is met with no new files: Claude's rules file is already excluded, and the hooks write nothing.
- Requirements 4 to 6 are met by 5.1, 5.4 and the existing tick (Claude) or live rendering (hooks).

### 5.7 Antigravity, DeepSeek, Gemini CLI: a later part

Filed as a part of 0148 once 0150 has measured them. What is known now: agy's plugin hooks have a `SessionStart` event (the registry uses it), but whether its output reaches the model is unchecked; dsh has no hook file, only a Cordis plugin (the registry's `plugin/dsh/index.js`); Gemini CLI is not authenticated on this machine. Until then, their autopilot runs have the compass (5.4), and their interactive sessions have only what they load today.

## 6. Verification

**Unit tests (stdlib, in `agent-layer/scripts/test_ana_rules.py`, `autopilot/test_autopilot.py` and a new `test_session_rules.py`):**

- `render` with a compass, an empty compass (headings and comments only) and no compass file: section present, absent, absent; placed before `## Issues`.
- The hook script, for each engine, against a scratch registry: a payload whose `cwd` is a wrapper's team repo finds the wrapper and prints the engine's JSON with the compass in it; `ANA_RUN_DIR` set prints nothing; a folder under no registered path prints nothing, an unregistered `.ana/` folder on the way up included; an unreadable registry prints nothing and exits 0, and an unreadable compass prints the rules without it; a Cursor payload with only `workspace_roots` works.
- `run_context` pastes the compass for Codex and refers to the rules file for Claude; omits it when empty. The same for the non-Claude subagent files.

**Real sessions (after the install):**

- `probe-instructions` gets a compass token in the fixture's `.ana/compass.md` (the fixture gains a `.ana/` folder at the wrapper and in the local project). Claude, from every folder, must report it through the rules file; Codex, from every folder (the team repo included), through the hook. Run Codex with hook trust bypassed (`--dangerously-bypass-hook-trust`), since trust is not what is being measured.
- Cursor the same, once its usage limit resets. Tiago uses Cursor both in the app and through the `agent` command line, and the probe covers only the command line, so the Cursor app gets a manual check too: with the probe's fixture kept (`--keep`), Tiago opens the wrapper's team repo in the Cursor app, starts a chat, and asks it to list the `ZQ-` tokens it has without reading any file. The compass token must be there. Whether the app also loads the rules file is read from the probe's `CLAUDE-RULES` token, not from how often the compass token is named.
- The existing probe columns must not change: a hook token must not also appear through a file.

## 7. Rollout

1. Build, with the tests in section 6.
2. `ana service install`, because the daemon imports `ana_rules.py` and renders the preamble; and `install-plugins`, which appends the Codex entry to `~/.codex/hooks.json`.
3. Tiago trusts the Codex hook once, in his next Codex session.
4. Re-run the probe for Codex now. For Cursor, when its limit resets: probe, decide the Cursor hook per 5.3, wire it if it stays, and have Tiago run the manual app check (section 6). Record the results on 0148.

## 8. Decisions

**Tiago (2026-12-14)**

- Approach C, the hybrid.
- Cover the whole rules file, not only the compass.
- Two levels: the ana level is personal and ana may write there; the team repo below it is never touched.
- Cursor's probe waits for its usage limit to reset; no other model.
- Tiago uses Cursor both in the app and through the `agent` command line, so both are checked (section 6).

**Writer's calls, open to correction**

- The compass is inlined, not referenced, and not cut when long (5.1).
- The compass goes first, before the issue rule (5.1).
- The hook skips autopilot runs (`ANA_RUN_DIR`), which get the text from the preamble (5.3).
- The hook finds the project in the registry, not by the nearest `.ana/` folder; worktrees outside the project folder are not covered (5.3).
- The Codex hook prints on every `SessionStart`, resumes included (5.3).
- The hooks are user-level entries (`~/.codex/hooks.json`, later `~/.cursor/hooks.json`) calling the script in the checkout, not entries in ana's plugin hook files (5.3).
- The Cursor hook ships off and is turned on only after the Cursor probe (5.3).
- Non-Claude subagent files get the compass pasted, like the boundaries (5.5).

## 9. Left to the builder

- The JSON building, the launcher, the test layout, and where the real hook script lives in `agent-layer/scripts/`.
- Whether Codex passes the session's environment (`ANA_RUN_DIR`, and the probe's `ANA_REGISTRY`) to a hook process. Check it before relying on it.

## 10. Open

- Whether Cursor also loads `.claude/rules/*.md` or `AGENTS.md` from the project. If it loads `.claude/rules/ana.md`, a Cursor session would have the rules twice, from the file and from the hook. Settled by the Cursor probe, which decides the Cursor hook (5.3).
