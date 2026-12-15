# Rules and compass on every harness (0148) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude Code, Codex and (after its probe) Cursor sessions in an ana project start with the project's rules and compass loaded, and every autopilot run on every engine has the compass.

**Architecture:** `ana_rules.render` stays the one source of the text and gains a compass section, so Claude gets it through `.claude/rules/ana.md` as today. A new hook script, `agent-layer/scripts/session-rules`, finds the registered project above the session's start folder and prints the same text as session-start context for Codex (and later Cursor); `install-plugins` registers it in `~/.codex/hooks.json`. The run and chat preambles get a `compass_section` built like `boundaries_section`.

**Tech Stack:** Python 3 standard library only; tests are plain scripts that exit non-zero on failure.

**Spec:** `docs/superpowers/specs/2026-12-14-rules-every-harness-design.md` (approved by Tiago 2026-12-14). Issue: `.ana/issues/0148-rules-every-harness.md`; the probe is 0150.

## Global Constraints

- Python 3 standard library only, in `agent-layer/` and `autopilot/`. Indent Python with 4 spaces, as the existing files do.
- Tests are plain scripts (`check(cond, msg)`, `fail`, exit 1). Every new test function is called from its file's `main()`.
- The hook never breaks a session: it reads local files only, exits 0 on every path, and prints nothing it could not render (Codex: empty stdout; Cursor: `{}`).
- Nothing is written into a team repo, and nothing tracked is added to a local project's git.
- An empty compass (missing, or only headings and comments) adds no section anywhere. A long compass is delivered whole.
- Commit each task on `master` with a `feat(0148): …`, `test(0148): …` or `docs(0148): …` message ending in `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, and push to `origin`. No pull request.
- `ana service install` and `install-plugins` change the running daemon and Tiago's `~/.codex/hooks.json`: run them only after Tiago says to (Task 6).
- Markdown prose is not hard-wrapped.

## Review Focus

1. **A start folder reached through a symlink** (for example `/tmp/…` vs `/private/tmp/…`): registry paths are stored resolved (`ana_registry.record_apply`), so the hook must resolve the start folder before comparing, and a session started through a link still finds its project. Test in Task 3.
2. **A sibling whose name extends a registered path** (`…/ana-wt` next to a registered `…/ana`): matching is by whole path components, never by string prefix, so the sibling gets nothing. Test in Task 3.
3. **Empty or broken stdin** (a harness that sends no payload, or not JSON): exit 0 with the engine's empty output. Test in Task 3.
4. **A registered project inside another registered project's folder:** the nearest one above the start folder wins. Test in Task 3.
5. **A compass in Portuguese** (accents, `ç`, `ã`): it reaches the rules file, both preambles and the hook's JSON unchanged after decoding. Tests in Tasks 1 and 3.

---

### Task 1: The compass in the rules file

**Files:**
- Modify: `agent-layer/scripts/ana_rules.py` (module docstring, new constants and functions, `render`)
- Test: `agent-layer/scripts/test_ana_rules.py` (new `test_compass_section`, called from `main`)

**Interfaces:**
- Produces:
  - `ana_rules.COMPASS: str = ".ana/compass.md"`
  - `ana_rules.COMPASS_INTRO: str`, exactly: ``What this project is for and what it focuses on now, from `.ana/compass.md`, kept by the planner with Tiago (`/planner`).``
  - `ana_rules.compass_text(root: Path) -> str`: the file's text stripped, or `""` when the file is missing or unreadable, or holds only headings, blank lines and `<!-- -->` comments (the rule `boundaries_text` applies; share a helper if it keeps both short).
  - `ana_rules.session_text(root: Path) -> str`: `render(root)` without its first line (`MARKER`) and the blank line after it.
  - `render(root)` puts, when `compass_text(root)` is not empty, right after the opening paragraph and before `## Issues`: `## Compass`, a blank line, `COMPASS_INTRO`, a blank line, `<compass>`, the text, `</compass>`.

- [ ] **Step 1: Write the failing test**

```python
def test_compass_section() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / "proj"
        (root / ".ana").mkdir(parents=True)
        compass = root / ana_rules.COMPASS
        check("## Compass" not in ana_rules.render(root), "a compass section with no compass file")
        compass.write_text("# Compass\n\n<!-- write it with the planner -->\n\n## Mission\n\n## Now\n")
        check(ana_rules.compass_text(root) == "" and "## Compass" not in ana_rules.render(root), "an empty compass was delivered")
        compass.write_text("# Compass\n\n## Mission\n\nOrganizar a obra sem retrabalho; ação já.\n")
        text = ana_rules.render(root)
        check(text.index("## Compass") < text.index("## Issues"), f"compass not before Issues: {text}")
        check(ana_rules.COMPASS_INTRO in text and "<compass>\n# Compass" in text and "ação já." in text, f"compass section wrong: {text}")
        long = "# Compass\n\n" + "".join(f"- line {i}\n" for i in range(60))
        compass.write_text(long)
        check("- line 59" in ana_rules.render(root), "a long compass was cut")
        body = ana_rules.session_text(root)
        check(not body.startswith(ana_rules.MARKER) and body.startswith("# ana project"), f"session text kept the marker: {body[:120]}")
        check(ana_rules.MARKER + "\n\n" + body == ana_rules.render(root), "session text is not the rules file minus its marker")
```

- [ ] **Step 2: Run it to see it fail**

Run: `python3 agent-layer/scripts/test_ana_rules.py`
Expected: FAIL with `AttributeError: module 'ana_rules' has no attribute 'COMPASS'`.

- [ ] **Step 3: Implement** `COMPASS`, `COMPASS_INTRO`, `compass_text`, `session_text` and the `render` section in `agent-layer/scripts/ana_rules.py`, and add one sentence to the module docstring saying the file also carries the compass.

- [ ] **Step 4: Run the test and the rest of the agent layer's tests**

Run: `python3 agent-layer/scripts/test_ana_rules.py` then each `python3 agent-layer/scripts/test_*.py`.
Expected: `ok: ana rules`, and every file exits 0.

- [ ] **Step 5: Commit and push**

```bash
git add agent-layer/scripts/ana_rules.py agent-layer/scripts/test_ana_rules.py
git commit -m "feat(0148): the rules file carries the compass"
git push origin master
```

### Task 2: The compass in the run and chat preambles

**Files:**
- Modify: `autopilot/autopilot_core.py` (new `compass_section` next to `boundaries_section`; `run_context` passes `compass=`)
- Modify: `autopilot/preamble.md` (line `$boundaries` becomes `$boundaries$compass`)
- Modify: `autopilot/preamble-chat.md` (same change)
- Modify: `autopilot/subagents.py` (`instructions` passes `compass=core.compass_section(agent.root, paste_boundaries)`)
- Test: `autopilot/test_autopilot.py` (new `test_compass_in_preambles`, called from `main` after `test_boundaries_sections_in_preambles`)

**Interfaces:**
- Consumes: `ana_rules.compass_text(root)` from Task 1.
- Produces: `autopilot_core.compass_section(root: Path, paste: bool) -> str`. Returns `""` when `compass_text(root)` is empty. Otherwise a string starting with `"\n\n## Compass\n\n"`: with `paste=True`, `ana_rules.COMPASS_INTRO` and the text between `<compass>` and `</compass>`; with `paste=False`, one sentence saying the compass is already in the session's instructions, from the project's `.claude/rules/ana.md` (use `RULES`), and no `<compass>` tag.

- [ ] **Step 1: Write the failing test**

```python
def test_compass_in_preambles() -> None:
    """Non-Claude runs and subagents get the compass pasted; Claude ones are told it is in the rules file."""
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        (root / ".ana").mkdir()
        check(core.compass_section(root, paste=True) == "", "a compass section with no compass")
        (root / ".ana" / "compass.md").write_text("# Compass\n\n## Mission\n\nObra sem retrabalho, ação já.\n")
        pasted = core.compass_section(root, paste=True)
        check(pasted.startswith("\n\n## Compass\n\n") and "<compass>" in pasted and "ação já." in pasted, f"pasted compass: {pasted}")
        referred = core.compass_section(root, paste=False)
        check(".claude/rules/ana.md" in referred and "<compass>" not in referred, f"referred compass: {referred}")
```

Extend it, in the same function, with one Codex and one Claude agent built the way `test_preamble` builds its agents in this file: `core.run_context(codex_agent, run_dir, engine="codex")` contains `<compass>` and `ação já.`, `core.run_context(claude_agent, run_dir)` contains `.claude/rules/ana.md` in its Compass section and no `<compass>`; `subagents.instructions(agent, paste_boundaries=True)` contains `<compass>`, `subagents.instructions(agent, paste_boundaries=False)` does not; with the compass file deleted, neither preamble contains `## Compass` and neither has three newlines in a row where the section was.

- [ ] **Step 2: Run it to see it fail**

Run: `python3 autopilot/test_autopilot.py` (if it fails on `tomllib`, use `/opt/homebrew/bin/python3`)
Expected: FAIL with `AttributeError: module 'autopilot_core' has no attribute 'compass_section'`.

- [ ] **Step 3: Implement** `compass_section` in `autopilot/autopilot_core.py`, the `$compass` placeholder in both preamble files, and the `compass=` substitution in `run_context` (with the same `paste` it computes for boundaries) and in `subagents.instructions`. Update `run_context`'s docstring line about how the boundaries reach a run to name the compass too.

- [ ] **Step 4: Run the suite**

Run: `python3 autopilot/test_autopilot.py`
Expected: exits 0; the existing preamble tests (`test_preamble`, `test_boundaries_sections_in_preambles`, the Codex, Cursor and agy launch tests) still pass.

- [ ] **Step 5: Commit and push**

```bash
git add autopilot/autopilot_core.py autopilot/preamble.md autopilot/preamble-chat.md autopilot/subagents.py autopilot/test_autopilot.py
git commit -m "feat(0148): runs and chat subagents get the compass"
git push origin master
```

### Task 3: The session-start hook script

**Files:**
- Create: `agent-layer/scripts/session-rules` (executable, `#!/usr/bin/env python3`)
- Test: `agent-layer/scripts/test_session_rules.py` (black box: runs the script as a subprocess)

**Interfaces:**
- Consumes: `ana_rules.session_text(root)` from Task 1; `ana_registry.load(path)` and `ana_registry.default_registry_path()`.
- Produces: the command `session-rules <engine>`, `<engine>` one of `codex`, `cursor`. It reads the hook payload (JSON) from stdin and:
  - takes the start folder from `cwd`, or for Cursor from `workspace_roots[0]` when `cwd` is absent;
  - reads the registry at `$ANA_REGISTRY` when set, else `ana_registry.default_registry_path()`;
  - resolves the start folder and every registered `path`, then walks up from the start folder and takes the first folder equal to a registered path (whole-path equality, so the nearest registered project wins and a sibling such as `…/ana-wt` never matches `…/ana`);
  - prints, for a found project, `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": <session_text>}}` (codex) or `{"additional_context": <session_text>}` (cursor), as one line of JSON;
  - prints nothing (codex) or `{}` (cursor) when `ANA_RUN_DIR` is set, when no registered project is found, and on any error (bad stdin, missing or invalid registry, unreadable files, unknown engine);
  - exits 0 on every path.

- [ ] **Step 1: Write the failing tests**

A helper `run(engine, payload, env_extra) -> (returncode, stdout)` that runs `[sys.executable, SCRIPTS / "session-rules", engine]` with `input=` the payload (a dict dumped to JSON, or a raw string), `env` = `os.environ` minus `ANA_RUN_DIR`, plus `ANA_REGISTRY` and `env_extra`. A helper `scratch(t)` that builds, under a temporary folder: a wrapper `w/` with `.ana/compass.md` (`# Compass\n\nObra sem retrabalho, ação já.\n`) and a git repo `w/team/sub/`, a registered project `n/` with a registered project `n/inner/` inside it (each with a compass naming itself), an unregistered `w/team/stray/.ana/`, a sibling `w-wt/`, and `registry.json` listing `w` (layout `wrapper`), `n` and `n/inner` (layout `local`) with every field `ana_registry.invalid_reason` requires.

Tests, each named for what it pins:

- `test_codex_from_team_repo`: payload `{"cwd": "<w>/team/sub"}` → exit 0, one JSON line whose `hookSpecificOutput.hookEventName == "SessionStart"` and whose `additionalContext` contains `ação já.` and `# ana project` and does not start with the marker.
- `test_cursor_workspace_roots`: payload `{"workspace_roots": ["<w>/team"]}` with engine `cursor` → `additional_context` contains `ação já.`.
- `test_stray_ana_folder_skipped`: `cwd` `<w>/team/stray` → the wrapper's text, not an empty rules text (contains `ação já.`).
- `test_nearest_registered_wins`: `cwd` `<n>/inner` → contains `inner`'s compass line and not `n`'s.
- `test_sibling_does_not_match`: `cwd` `<w-wt>` → codex stdout `""`, cursor stdout `{}`.
- `test_symlinked_start`: a symlink `link → <w>/team`; `cwd` the link → the wrapper's text.
- `test_run_skips`: `ANA_RUN_DIR=/x` in the env → codex `""`, cursor `{}`.
- `test_bad_input`: stdin `""` and stdin `"not json"` → exit 0, codex `""`, cursor `{}`; `ANA_REGISTRY` pointing at a missing file → same; engine `gemini` → exit 0, stdout `""`.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 agent-layer/scripts/test_session_rules.py`
Expected: FAIL, because `session-rules` does not exist (the subprocess exits non-zero with `No such file or directory`).

- [ ] **Step 3: Implement** `agent-layer/scripts/session-rules`: it puts its own folder on `sys.path` to import `ana_rules` and `ana_registry`, wraps all of `main` in one `try/except Exception` that falls back to the engine's empty output, and `chmod +x`. Its docstring says what it is for (0148), which events call it, and that it must never break a session.

- [ ] **Step 4: Run the tests**

Run: `python3 agent-layer/scripts/test_session_rules.py`
Expected: `ok: session-rules`, exit 0.

- [ ] **Step 5: Commit and push**

```bash
git add agent-layer/scripts/session-rules agent-layer/scripts/test_session_rules.py
git commit -m "feat(0148): session-start hook that prints the project's rules"
git push origin master
```

### Task 4: install-plugins registers the Codex hook

**Files:**
- Modify: `agent-layer/scripts/install-plugins` (new constant and function; `main` calls it after `ensure_codex_hooks`)
- Modify: `agent-layer/skills/ana-project/SKILL.md` (where it lists what applying and installing set up: the rules file now carries the compass; Codex sessions get the rules and compass from a session-start hook in `~/.codex/hooks.json`; runs get the compass in the preamble)
- Test: `agent-layer/scripts/test_install_plugins.py` (a second check block in `main`, or a `test_codex_session_hook` it calls)

**Interfaces:**
- Consumes: the script path from Task 3.
- Produces:
  - `SESSION_RULES: Path = ROOT / "scripts" / "session-rules"` (ROOT as the file already defines it).
  - `ensure_codex_session_hook(home: Path, dry: bool) -> None`. Reads `home/.codex/hooks.json` (starts `{"hooks": {}}` when the file is missing, creating it), and when no `SessionStart` hook command already names `session-rules`, appends one group `{"matcher": "*", "hooks": [{"type": "command", "command": f"{SESSION_RULES} codex"}]}` at the end of `hooks.SessionStart`. It never reorders or removes an existing group, so the indexes Codex keys its trust on (`<file>:session_start:<group>:<hook>`) stay. A second call is a no-op. With `dry`, it logs and writes nothing. `main` calls it as `ensure_codex_session_hook(Path.home(), args.dry_run)`.

- [ ] **Step 1: Write the failing test**

In a temporary home: plant `.codex/hooks.json` with one `SessionStart` group (the registry's, command `/x/registry-hook codex ensure`) and one `Stop` group. Check: a dry run leaves the file byte-identical; a real run leaves group 0 of `SessionStart` unchanged and adds group 1 whose command ends with `session-rules codex` and whose path is `SESSION_RULES`; `Stop` is unchanged; a second run leaves the file byte-identical to after the first; with no `.codex/hooks.json` at all, a run creates it with only the new group.

- [ ] **Step 2: Run it to see it fail**

Run: `python3 agent-layer/scripts/test_install_plugins.py`
Expected: FAIL with `AttributeError` on `ensure_codex_session_hook`.

- [ ] **Step 3: Implement** `SESSION_RULES` and `ensure_codex_session_hook` with the file's existing `load_json`, `write_json` and `log` helpers, call it from `main`, add a line to the module docstring, and update the skill text listed under Files.

- [ ] **Step 4: Run the tests and the dry run**

Run: `python3 agent-layer/scripts/test_install_plugins.py`, then `agent-layer/scripts/install-plugins --dry-run`.
Expected: `ok`; the dry run prints a line naming `~/.codex/hooks.json` and the `SessionStart` entry; `shasum ~/.codex/hooks.json`, taken before and after the dry run, is the same.

- [ ] **Step 5: Commit and push**

```bash
git add agent-layer/scripts/install-plugins agent-layer/scripts/test_install_plugins.py agent-layer/skills/ana-project/SKILL.md
git commit -m "feat(0148): install-plugins registers the Codex session-start hook"
git push origin master
```

### Task 5: The probe measures the compass

**Files:**
- Modify: `agent-layer/scripts/probe-instructions` (`build_fixture`, the Codex command, `run_one`'s environment, the docstring)
- Test: `agent-layer/scripts/test_probe_instructions.py` (`test_fixture`, `test_commands`)

**Interfaces:**
- Consumes: `ana_rules.ensure(root)` and `ana_rules.COMPASS` (Task 1).
- Produces:
  - `build_fixture(root)` also writes `wrapper/.ana/compass.md` and `local/.ana/compass.md`, each `body(token, …)` with tokens `ZQ-WRAP-COMPASS` and `ZQ-LOCAL-COMPASS` (returned in its file list), then runs `ana_rules.ensure` on `wrapper` and on `local` so each has a real `.claude/rules/ana.md`, and writes `root/registry.json` listing `wrapper` (layout `wrapper`) and `local` (layout `local`), valid for `ana_registry.load`.
  - `run_one` runs every harness with `env` = `os.environ` plus `ANA_REGISTRY=<root>/registry.json`, minus `ANA_RUN_DIR`.
  - The Codex argv gains `--dangerously-bypass-hook-trust`, because hook trust is not what the probe measures.

- [ ] **Step 1: Extend the tests**

`test_fixture`: the two compass tokens are in the returned list; `wrapper/.claude/rules/ana.md` and `local/.claude/rules/ana.md` exist and contain `ZQ-WRAP-COMPASS` and `ZQ-LOCAL-COMPASS` respectively; `ana_registry.load(root / "registry.json")` succeeds and its two `path`s are the resolved `wrapper` and `local`; `/.claude/rules/ana.md` is in `local/.git/info/exclude`; nothing new is under `wrapper/team` (its file list is the same as before this task). `test_commands`: the Codex argv contains `--dangerously-bypass-hook-trust`.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 agent-layer/scripts/test_probe_instructions.py`
Expected: FAIL on the missing compass token.

- [ ] **Step 3: Implement** the fixture, environment and Codex flag changes, and update the docstring: the probe now also reports how the compass reaches each harness.

- [ ] **Step 4: Run the tests and a dry run**

Run: `python3 agent-layer/scripts/test_probe_instructions.py`, then `agent-layer/scripts/probe-instructions --dry-run --harness codex`.
Expected: `ok: probe-instructions`; the dry run shows the Codex command with `--dangerously-bypass-hook-trust`.

- [ ] **Step 5: Commit and push**

```bash
git add agent-layer/scripts/probe-instructions agent-layer/scripts/test_probe_instructions.py
git commit -m "test(0148): the probe reports how the compass reaches each harness"
git push origin master
```

### Task 6: Install, trust, and measure (with Tiago)

No code. This task needs Tiago's go-ahead, because it restarts the daemon and edits `~/.codex/hooks.json`.

- [ ] **Step 1: Run every test.** `python3 autopilot/test_autopilot.py` and each `python3 agent-layer/scripts/test_*.py`; all exit 0. `ana validate` prints `ana: ok`.
- [ ] **Step 2: Ask Tiago** whether to install now. On his yes: `ana service install`, then `agent-layer/scripts/install-plugins`. Check the next daemon tick in its log has no error, and that `~/.codex/hooks.json` has the new group last under `SessionStart`.
- [ ] **Step 3: Tiago trusts the hook** in his next Codex session (Codex asks once).
- [ ] **Step 4: Probe Claude and Codex.** `agent-layer/scripts/probe-instructions --harness claude --harness codex --timeout 240`. Expected: Claude reports `ZQ-WRAP-COMPASS` from `wrapper` and `wrapper/team`, and `ZQ-LOCAL-COMPASS` from `local`; Codex reports the same compass tokens from all three folders, and its file tokens are unchanged from the 0150 run (`WRAP-AGENTS-OVERRIDE-MD`, `TEAM-AGENTS-MD`, `LOCAL-AGENTS-OVERRIDE-MD`). If Codex reports no compass token, first check whether its hook process got `ANA_REGISTRY` (the design's open builder question): run `session-rules codex` by hand with the fixture's payload and registry, and add a temporary `env > <file>` hook command if needed; report what was found rather than working around it.
- [ ] **Step 5: Check Codex subagents.** In a real Codex session in an ana project, start a subagent and see whether `SessionStart` fires for it (the hook's payload, logged to a scratch file for this check). If it fires and the payload tells a subagent apart, file the skip as a follow-up on 0148; if it cannot tell, record the duplicate on 0148 (design 5.3).
- [ ] **Step 6: Record.** Update `.ana/issues/0148-rules-every-harness.md`: in Requirements, drop requirement 2's marked-block wording and the writer's decision behind it, as design 5.6 says; add the probe results; `ana issue log 0148 --as interactive-session "<what was built and measured>"`.

### Task 7 (later, when Cursor's usage limit resets): Cursor

- [ ] **Step 1:** `agent-layer/scripts/probe-instructions --harness cursor --keep --timeout 240`.
- [ ] **Step 2:** Decide per design 5.3. If Cursor reports `ZQ-WRAP-CLAUDE-RULES` (or the compass token through the rules file) from every folder, Cursor's path is the rules file and no Cursor hook is added. Otherwise add `ensure_cursor_session_hook(home, dry)` to `install-plugins`, built and tested like Task 4 against `~/.cursor/hooks.json` (Cursor's format: `{"version": 1, "hooks": {"sessionStart": [{"command": "…"}]}}`, appended last), commit, and install with Tiago's go-ahead.
- [ ] **Step 3:** Tiago's manual check in the Cursor app (design section 6), with the fixture kept in Step 1.
- [ ] **Step 4:** Record on 0148 and 0150.
