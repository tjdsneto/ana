# Model fallback implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Before each dispatch, ask `agt budget` about the agent's primary model and each fallback, start the first one the tool allows, and on an account-window failure mark that model out and try the next in the same tick.

**Architecture:** New pure functions in `autopilot/autopilot_core.py` parse the list, call the budget command, and pick a candidate. `launch_command` and `dispatch` take that pair for one run without rewriting the agent file. `reap` classifies a window failure before it touches the failure count, and the same tick's walk sees the mark. Tests stay in `autopilot/test_autopilot.py` with a fake budget script and the existing fake engine.

**Tech Stack:** Python 3 standard library. Tests are `python3 autopilot/test_autopilot.py`. Spec: `docs/superpowers/specs/2026-11-27-model-fallback-design.md`.

**Do not** add `fallbacks:` to any am-videos agent until Task 8, and not before `ana service install`. An unknown frontmatter key makes the running daemon skip that agent.

---

### Task 1: Parse the fallback list

**Files:**
- Modify: `autopilot/autopilot_core.py` (`AGENT_KEYS` near line 140, `load_agents` near line 161)
- Test: `autopilot/test_autopilot.py` (add `test_fallback_list`, call it from `main` before `test_dispatch_and_reap`)

- [ ] **Step 1: Write the failing test**

```python
def test_fallback_list() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-opus-5-5, claude/claude-sonnet-5-5, codex/gpt-6-astra",
        }})
        agent = core.find_agent(registry, "proj", "worker")
        check(agent.problems == [], f"a valid list was rejected: {agent.problems}")
        check(core.agent_candidates(agent) == [
            ("claude", "claude-opus-5-5"),
            ("claude", "claude-sonnet-5-5"),
            ("codex", "gpt-6-astra"),
        ], f"candidates wrong: {core.agent_candidates(agent)}")
    with tempfile.TemporaryDirectory() as t:
        root, registry, _ = make_world(Path(t), {"worker": {"fallbacks": "claude"}})
        agent = core.find_agent(registry, "proj", "worker")
        check(any("engine/model" in p for p in agent.problems), f"a bare entry was accepted: {agent.problems}")
```

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL with `agent_candidates` missing, or the agent skipped for an unknown key before the assertion.

- [ ] **Step 3: Implement**

Add `"fallbacks"` to `AGENT_KEYS`.

In `load_agents`, after the cron parse, reject a bad entry:

```python
        for entry in _fields(meta.get("fallbacks")):
            engine, slash, model = entry.partition("/")
            if not slash or not engine or not model:
                agent.problems.append(f"fallbacks entry {entry!r} is not engine/model")
```

Add:

```python
def agent_candidates(agent: Agent) -> list[tuple[str, str | None]]:
    """Primary (engine, model), then each fallback. A repeated pair is dropped. Model may be None."""
    engine = agent.meta.get("engine") or "claude"
    primary = (engine, agent.meta.get("model") or None)
    seen = {primary}
    out = [primary]
    for entry in _fields(agent.meta.get("fallbacks")):
        eng, slash, model = entry.partition("/")
        if not slash or not eng or not model:
            continue
        pair = (eng, model)
        if pair in seen:
            continue
        seen.add(pair)
        out.append(pair)
    return out
```

- [ ] **Step 4: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): parse an agent's fallback model list

EOF
)"
```

---

### Task 2: Ask the budget command

**Files:**
- Modify: `autopilot/autopilot_core.py`
- Modify: `autopilot/config.json` (add `"budget": ["agt", "budget"]` after `engines`)
- Test: `autopilot/test_autopilot.py`

- [ ] **Step 1: Write the failing test**

```python
def test_budget_answer() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        script = tmp / "budget"
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "key = a[a.index('--engine')+1] + '/' + a[a.index('--model')+1]\n"
            "if key == 'claude/opus':\n"
            "    print('unavailable'); print('reset=1700000000')\n"
            "elif key == 'codex/gpt-6-astra':\n"
            "    print('available')\n"
            "else:\n"
            "    print('nope')\n"
        )
        script.chmod(0o755)
        config = {"budget": [str(script)]}
        check(core.budget_answer(config, "claude", "opus") == ("unavailable", "1700000000"), "unavailable reset dropped")
        check(core.budget_answer(config, "codex", "gpt-6-astra") == ("available", None), "available not read")
        check(core.budget_answer(config, "claude", "missing") == ("unknown", None), "a surprise word was not unknown")
        check(core.budget_answer({"budget": [str(tmp / "missing")]}, "claude", "opus") == ("unknown", None), "a missing command was not unknown")
```

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL because `budget_answer` does not exist.

- [ ] **Step 3: Implement**

```python
def budget_answer(config: dict, engine: str, model: str | None) -> tuple[str, str | None]:
    """(`available` | `unavailable` | `unknown`, reset epoch or None).

    Anything other than those three words, a non-zero exit, a timeout, or a missing command is `unknown`.
    The daemon does not interpret percents and does not read /usage.
    """
    import subprocess
    cmd = [*config.get("budget", ["agt", "budget"]), "available", "--engine", engine, "--model", model or ""]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown", None
    if out.returncode != 0:
        return "unknown", None
    lines = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
    if not lines or lines[0] not in ("available", "unavailable", "unknown"):
        return "unknown", None
    reset = None
    if len(lines) > 1 and lines[1].startswith("reset="):
        reset = lines[1].split("=", 1)[1] or None
    return lines[0], reset
```

Add `"budget": ["agt", "budget"]` to `autopilot/config.json`.

- [ ] **Step 4: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/config.json autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): ask agt budget whether one model can start

EOF
)"
```

---

### Task 3: Choose the first model that can start

**Files:**
- Modify: `autopilot/autopilot_core.py`
- Test: `autopilot/test_autopilot.py`

`choose_launch` returns `(pair or None, reason)`. It asks budget for every candidate it reaches, including one that is marked out, and does not launch a marked model while the mark holds. A project `engines` list and a missing `config.json` engine skip that candidate without a budget call.

- [ ] **Step 1: Write the failing test**

```python
def test_choose_launch() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-sonnet-5-5, codex/gpt-6-astra",
        }})
        asked: list[str] = []
        script = tmp / "budget"
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "key = a[a.index('--engine')+1] + '/' + a[a.index('--model')+1]\n"
            "open(" + repr(str(tmp / "asked")) + ", 'a').write(key + '\\n')\n"
            "print({'claude/claude-opus-5-5': 'unavailable', 'claude/claude-sonnet-5-5': 'available'}.get(key, 'unknown'))\n"
        )
        script.chmod(0o755)
        config["budget"] = [str(script)]
        config["engines"]["codex"] = config["engines"]["claude"]
        agent = core.find_agent(registry, "proj", "worker")
        state = core.empty_state()
        now = at(0, "21:00")
        choice, reason = core.choose_launch(config, state, agent, {}, now)
        check(choice == ("claude", "claude-sonnet-5-5"), f"did not take the first available: {choice} {reason}")
        check("claude/claude-opus-5-5" in reason and "unavailable" in reason, f"reason hides the skip: {reason}")
        asked_text = (tmp / "asked").read_text()
        check(asked_text.splitlines() == ["claude/claude-opus-5-5", "claude/claude-sonnet-5-5"],
              f"asked the wrong models: {asked_text}")

        # unknown launches the primary and does not ask further
        script.write_text("#!" + sys.executable + "\nprint('unknown')\n")
        script.chmod(0o755)
        choice, _ = core.choose_launch(config, state, agent, {}, now)
        check(choice == ("claude", "claude-opus-5-5"), f"unknown did not launch the primary: {choice}")

        # every candidate unavailable, and a missing engine, is a wait with no failure
        script.write_text("#!" + sys.executable + "\nprint('unavailable')\n")
        script.chmod(0o755)
        del config["engines"]["codex"]
        choice, reason = core.choose_launch(config, state, agent, {}, now)
        check(choice is None and "not configured" in reason and state.get("failures", {}) == {},
              f"exhausted walk wrong: {choice} {reason} {state.get('failures')}")

        # a project allow-list skips a forbidden engine without asking past it as a launch
        choice, reason = core.choose_launch(config, state, agent, {"engines": ["codex"]}, now)
        check(choice is None and "not allowed" in reason, f"project engines did not skip claude: {choice} {reason}")
```

`make_world` only puts `claude` in `engines`. The test adds `codex` and then deletes it. `choose_launch` must treat a missing engine as "not configured" and a project list as "not allowed".

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL because `choose_launch` does not exist.

- [ ] **Step 3: Implement**

```python
def _pair_key(engine: str, model: str | None) -> str:
    return f"{engine}/{model or ''}"


def choose_launch(config: dict, state: dict, agent: Agent, settings: dict, now: datetime
                  ) -> tuple[tuple[str, str | None] | None, str]:
    """The first candidate the budget tool allows, and a reason naming every skip."""
    allowed = settings.get("engines")
    notes: list[str] = []
    for engine, model in agent_candidates(agent):
        key = _pair_key(engine, model)
        if engine not in config.get("engines", {}):
            notes.append(f"{key} engine not configured")
            continue
        if allowed and engine not in allowed:
            notes.append(f"{key} engine not allowed")
            continue
        answer, _reset = budget_answer(config, engine, model)
        mark = state.get("exhausted", {}).get(agent.key, {}).get(key)
        if mark:
            if answer == "unavailable":
                mark["sawUnavailable"] = True
            until = datetime.fromisoformat(mark["until"])
            cleared = now >= until or (mark.get("sawUnavailable") and answer == "available")
            if cleared:
                state["exhausted"][agent.key].pop(key, None)
            else:
                notes.append(f"{key} out until {mark['until']}")
                continue
        if answer == "unavailable":
            notes.append(f"{key} unavailable")
            continue
        why = ", ".join(notes)
        return (engine, model), (f"{key} ({why})" if why else key)
    return None, "; ".join(notes) if notes else "no model"
```

A mark cleared because `sawUnavailable` and `available` falls through and launches. A mark cleared because `until` passed also falls through to the `unavailable` check, so a past mark plus `unavailable` skips, and a past mark plus `available` launches.

- [ ] **Step 4: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): pick the first model the budget tool allows

EOF
)"
```

---

### Task 4: Launch the chosen pair

**Files:**
- Modify: `autopilot/autopilot_core.py` (`launch_command`, `dispatch`, `item_trigger`, the schedule branch in `tick`)
- Test: `autopilot/test_autopilot.py`

`launch_command` and `dispatch` gain `choice: tuple[str, str | None] | None = None`. `None` means the primary, so `ana ask` and every current caller stay on the agent file. A choice uses that engine and model for this run only.

Remove the two whole-agent checks `if engines and agent.meta.get("engine", "claude") not in engines` (schedule branch near line 1316, `item_trigger` near line 1409). The walk skips a disallowed engine per candidate. Leaving the old check in place would skip an agent whose primary is disallowed before a fallback on an allowed engine could run.

- [ ] **Step 1: Write the failing test**

Use an item so `item_trigger` runs. Monday 21:00 is high intensity (`at(0, "21:00")` is outside 08:00–18:00 and outside 03:00–08:00).

```python
def test_dispatch_uses_fallback() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "triggerState": "ready", "engine": "claude", "model": "claude-opus-5-5",
            "fallbacks": "codex/gpt-6-astra",
        }})
        (root / ".ana" / "issues" / "0001-one.md").write_text(
            "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 — One\n")
        script = tmp / "budget"
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "key = a[a.index('--engine')+1] + '/' + a[a.index('--model')+1]\n"
            "print('unavailable' if key.startswith('claude/') else 'available')\n"
        )
        script.chmod(0o755)
        config["budget"] = [str(script)]
        config["engines"]["codex"] = [config["engines"]["claude"][0], "exec"]
        state = core.empty_state()
        got = core.tick(config, state, registry, at(0, "21:00"), dry_run=False)
        fires = [d for d in got if d.agent == "proj/worker" and d.action == "fire"]
        check(len(fires) == 1 and "codex/gpt-6-astra" in fires[0].reason, f"did not fire the fallback: {got}")
        run_dir = Path(state["running"][0]["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        meta = json.loads((run_dir / "meta.json").read_text())
        out = json.loads((run_dir / "output.json").read_text())
        check(meta["engine"] == "codex" and meta["model"] == "gpt-6-astra", f"meta kept the primary: {meta}")
        check("--model gpt-6-astra" in out["args"] and out["args"].rstrip().endswith("-"), f"argv wrong: {out['args']}")
```

Codex `launch_command` ends with `-` and does not pass `--allowedTools`. The fake engine records argv. This also checks the agent file was not rewritten:

```python
        text = (root / ".ana" / "agents" / "worker" / "agent.md").read_text()
        check("model: claude-opus-5-5" in text, "the agent file was rewritten")
```

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL. The worker either launches `claude-opus-5-5` or is not fired, because nothing calls `choose_launch`.

- [ ] **Step 3: Implement**

`launch_command`: resolve the pair first.

```python
def launch_command(config: dict, agent: Agent, session_id: str, run_dir: Path, *, resume: bool, context: str,
                   choice: tuple[str, str | None] | None = None) -> list[str]:
    if choice is None:
        engine, model = agent.meta.get("engine", "claude"), agent.meta.get("model")
    else:
        engine, model = choice
    base = config.get("engines", {}).get(engine)
    if not base:
        raise AutopilotError(f"{agent.key}: engine {engine!r} is not configured")
    if engine == "codex":
        cmd = [*base]
        if resume:
            cmd += ["resume", session_id, "--json", "--skip-git-repo-check"]
        else:
            cmd += ["--json", "--color", "never", "--skip-git-repo-check"]
        if model:
            cmd += ["--model", model]
        cmd += ["--output-last-message", str(Path(run_dir) / "last_message.md"), "-"]
        return cmd
    cmd = [*base, "--resume" if resume else "--session-id", session_id]
    if model:
        cmd += ["--model", model]
    # Claude tool flags stay as engine_options builds them, minus the model line it would add from the file.
    opts = [o for o in engine_options(agent) if o != "--model" and o != agent.meta.get("model")]
    # engine_options emits ["--model", file_model, ...]. Drop that pair, then append the rest.
    ...
```

Do not filter `engine_options` by string equality with the model id: a tool rule could theoretically contain that word. Slice it:

```python
    opts = engine_options(agent)
    if opts[:1] == ["--model"]:
        opts = opts[2:]
    if engine == "claude" and model:
        cmd += ["--model", model]
    cmd += opts
    cmd += ["--append-system-prompt", context]
    return cmd
```

`engine_options` puts `--model` first when the file has a model. Keep that order. When the file has no model, `opts` has no `--model` and the choice's model is appended only for claude above. Codex already added `--model` and must not also get `engine_options` (those are Claude allow rules). The `if engine == "codex"` branch returns before `engine_options`. Good.

`dispatch` signature adds `choice: tuple[str, str | None] | None = None`. Use it:

```python
    engine, model = choice if choice is not None else (agent.meta.get("engine", "claude"), agent.meta.get("model"))
    if engine == "claude" and not boundaries_in_instructions(agent.root):
        raise AutopilotError(...)
    cmd = launch_command(..., choice=choice)
```

The prompt file for Codex uses `engine == "codex"`, not `agent.meta["engine"]`. `meta.json` and `run.start` store `engine` and `model` from the choice.

`item_trigger`, replace the engine allow-list return and the `dispatch(...)` call:

```python
    choice, picked = choose_launch(config, state, agent, settings, now)
    if choice is None:
        return Decision(agent.key, "wait", picked)
    dispatch(config, state, agent, now, f"{reason}; {picked}", dry_run,
             items=[item_id(p) for p in sorted(waiting)], choice=choice)
    ...
    return Decision(agent.key, "fire", f"{reason}; {picked}")
```

Schedule branch in `tick`, same replacement: delete the allow-list `continue`, and

```python
            choice, picked = choose_launch(config, state, agent, settings, now)
            if choice is None:
                decisions.append(Decision(agent.key, "wait", picked))
                continue
            dispatch(config, state, agent, now, f"schedule {agent.cron.expr} due {due:%Y-%m-%d %H:%M}; {picked}",
                     dry_run, choice=choice)
```

Do not advance `lastFired` when `choice is None`, so the next tick asks again.

`cmd_run` in `autopilot/autopilot` calls `dispatch` directly. It must choose too, or a manual run ignores the list. In `cmd_run`, call `choose_launch` and pass `choice`. When the choice is `None`, print the reason and return exit 1 without dispatching.

- [ ] **Step 4: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`. Existing `test_codex_engine` and `test_dispatch_and_reap` still pass because `choice=None` keeps today's argv.

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/autopilot autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): dispatch the model the budget walk picked

EOF
)"
```

`autopilot/autopilot` is the CLI file. Stage it only if `cmd_run` changed.

---

### Task 5: A window failure marks the model out and the same tick tries the next

**Files:**
- Modify: `autopilot/autopilot_core.py` (`reap`)
- Test: `autopilot/test_autopilot.py`

- [ ] **Step 1: Write the failing test**

```python
def test_window_failure_tries_the_next_model() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "triggerState": "ready", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-sonnet-5-5",
        }})
        (root / ".ana" / "issues" / "0001-one.md").write_text(
            "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 — One\n")
        script = tmp / "budget"
        script.write_text("#!" + sys.executable + "\nprint('available')\n")
        script.chmod(0o755)
        config["budget"] = [str(script)]
        # First launch is the primary. Make that engine fail with a rate limit.
        engine = Path(config["engines"]["claude"][0])
        engine.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "sys.stdin.read()\n"
            "sys.stderr.write('rate limit reached\\n')\n"
            "raise SystemExit(1)\n"
        )
        engine.chmod(0o755)
        state = core.empty_state()
        core.tick(config, state, registry, at(0, "21:00"), dry_run=False)
        run_dir = Path(state["running"][0]["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        # The failure text is on stderr. The next tick reaps it and must launch the fallback
        # even though the budget script still says available.
        engine.write_text(FAKE_ENGINE)
        engine.chmod(0o755)
        got = core.tick(config, state, registry, at(0, "21:05"), dry_run=False)
        fires = [d for d in got if d.action == "fire"]
        check(len(fires) == 1 and "claude-sonnet-5-5" in fires[0].reason, f"next model not launched: {got}")
        check(state.get("failures", {}).get("proj/worker") is None, f"a window failure counted as a retry: {state.get('failures')}")
        mark = state["exhausted"]["proj/worker"]["claude/claude-opus-5-5"]
        check(mark["until"] > at(0, "21:05").isoformat(), f"mark missing a hold: {mark}")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("limit") == "window", f"run record did not say window: {meta}")
```

`FAKE_ENGINE` is the module-level script that exits 0. Restoring it makes the second launch succeed. The first run's stderr already contains `rate limit reached`.

Add a second assertion in the same test, with a fresh world, whose engine writes `prompt is too long` and exits 1. After the next tick the failure count is 1 and no second run has been dispatched (`len(state["running"]) == 0` after reap, and the decision is `wait` for the retry backoff, not a fire of the sonnet).

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL. The second tick waits on "unchanged" or increments `failures`, and does not launch sonnet.

- [ ] **Step 3: Implement**

```python
_WINDOW_ERRORS = frozenset({"rate_limit", "rate_limit_error"})
_TOO_LONG = ("prompt_too_long", "prompt is too long", "context_length", "maximum context", "token limit", "too many tokens")
_RESET = re.compile(r"resets ([A-Za-z]+ \d+ at \d+(?::\d+)?[ap]m)", re.IGNORECASE)


def _json_errors(text: str) -> list[str]:
    found: list[str] = []
    def take(obj: object) -> None:
        if isinstance(obj, dict) and isinstance(obj.get("error"), str):
            found.append(obj["error"])
    try:
        take(json.loads(text))
        return found
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        try:
            take(json.loads(line))
        except json.JSONDecodeError:
            continue
    return found


def reset_from(text: str, now: datetime) -> datetime | None:
    match = _RESET.search(text)
    if not match:
        return None
    raw = re.sub(r" at ", " ", match.group(1))
    raw = re.sub(r"(\d)([ap]m)", r"\1 \2", raw, flags=re.IGNORECASE)
    # "Nov 29 6 am" or "Nov 29 5:59 am"
    for fmt in ("%b %d %I:%M %p", "%b %d %I %p"):
        try:
            parsed = datetime.strptime(raw.title().replace(" Am", " AM").replace(" Pm", " PM"), fmt)
        except ValueError:
            continue
        parsed = parsed.replace(year=now.year)
        if parsed < now - timedelta(days=1):
            parsed = parsed.replace(year=now.year + 1)
        return parsed
    return None


def window_failure(run_dir: Path, now: datetime) -> tuple[bool, datetime | None]:
    """True when the run's output says the account window is used up. Too-long prompts are False."""
    chunks = []
    for name in ("output.json", "stderr.log"):
        path = run_dir / name
        if path.is_file():
            chunks.append(path.read_text(errors="replace"))
    text = "\n".join(chunks)
    low = text.lower()
    window = any(err.lower() in _WINDOW_ERRORS for err in _json_errors(text))
    window = window or ("hit your" in low and "limit" in low) or ("rate limit" in low) or ("usage limit" in low)
    if not window:
        return False, None
    if any(phrase in low for phrase in _TOO_LONG) and not window:
        return False, None
    return True, reset_from(text, now)
```

The `if any(phrase) and not window` branch is dead because it sits after `if not window: return`. Window phrases are checked first by the structure above: a line that both hits a limit and says "token limit" stays a window failure, which is what the spec requires. Delete the dead branch. A too-long phrase with no window phrase returns False at `if not window`.

In `reap`, compute the outcome, then:

```python
            limited = False
            if outcome == "failed":
                limited, reset_at = window_failure(run_dir, datetime.fromisoformat(meta["ended"]))
            if outcome == "finished":
                failures.pop(key, None)
            elif limited:
                meta["limit"] = "window"
                model_key = f"{meta.get('engine', 'claude')}/{meta.get('model') or ''}"
                until = reset_at or (datetime.fromisoformat(meta["ended"]) + timedelta(hours=5))
                state.setdefault("exhausted", {}).setdefault(key, {})[model_key] = {
                    "at": meta["ended"], "until": until.isoformat(timespec="seconds"), "sawUnavailable": False,
                }
                state.get("lastItems", {}).pop(key, None)
            elif not meta.get("failureCounted"):
                failures[key] = {"count": failures.get(key, {}).get("count", 0) + 1, "at": meta["ended"]}
                meta["failureCounted"] = True
```

Add `"limit": "window"` to the `run.end` event when `meta.get("limit")`.

`reset_at` must be defined when `limited` is False. Set `reset_at = None` before the `if outcome == "failed"` block.

- [ ] **Step 4: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): a used-up window tries the next model

EOF
)"
```

---

### Task 6: The mark expires, and an unavailable-then-available answer clears it early

**Files:**
- Test: `autopilot/test_autopilot.py` (the behavior is already in `choose_launch` from Task 3; this task only adds the tests and fixes the code if a test fails)

- [ ] **Step 1: Write the failing tests**

```python
def test_exhausted_mark() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"worker": {
            "triggerState": "ready", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-sonnet-5-5",
        }})
        script = tmp / "budget"
        script.write_text("#!" + sys.executable + "\nprint('available')\n")
        script.chmod(0o755)
        config["budget"] = [str(script)]
        agent = core.find_agent(registry, "proj", "worker")
        state = core.empty_state()
        later = at(0, "22:00")
        state["exhausted"] = {"proj/worker": {"claude/claude-opus-5-5": {
            "at": at(0, "21:00").isoformat(), "until": at(0, "23:00").isoformat(), "sawUnavailable": False,
        }}}
        choice, reason = core.choose_launch(config, state, agent, {}, later)
        check(choice == ("claude", "claude-sonnet-5-5") and "out until" in reason,
              f"a live mark did not skip the primary: {choice} {reason}")

        state["exhausted"]["proj/worker"]["claude/claude-opus-5-5"]["until"] = at(0, "21:30").isoformat()
        choice, _ = core.choose_launch(config, state, agent, {}, later)
        check(choice == ("claude", "claude-opus-5-5"), f"an expired mark still skipped: {choice}")

        state["exhausted"] = {"proj/worker": {"claude/claude-opus-5-5": {
            "at": at(0, "21:00").isoformat(), "until": at(0, "23:00").isoformat(), "sawUnavailable": False,
        }}}
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "key = a[a.index('--model')+1]\n"
            "print('unavailable' if 'opus' in key else 'available')\n"
        )
        script.chmod(0o755)
        core.choose_launch(config, state, agent, {}, later)  # records sawUnavailable
        script.write_text("#!" + sys.executable + "\nprint('available')\n")
        script.chmod(0o755)
        choice, _ = core.choose_launch(config, state, agent, {}, later)
        check(choice == ("claude", "claude-opus-5-5"), f"unavailable-then-available did not clear the mark: {choice}")
        check("claude/claude-opus-5-5" not in state.get("exhausted", {}).get("proj/worker", {}),
              f"mark left behind: {state.get('exhausted')}")
```

There is no ready item here. `choose_launch` does not look at items. That is enough.

- [ ] **Step 2: Run the test**

Run: `python3 autopilot/test_autopilot.py`
Expected: PASS if Task 3's `choose_launch` matches the spec. If the expired-mark case still skips, the clear happens after the `unavailable` continue; re-read Task 3's fall-through and fix it so a cleared mark is judged by the budget answer just received.

- [ ] **Step 3: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
test(autopilot): a used-up model comes back when the mark clears

EOF
)"
```

---

### Task 7: Document the key, and prove an ask stays on the primary

**Files:**
- Modify: `autopilot/README.md` (the agent-key table, after the `model` row)
- Test: `autopilot/test_autopilot.py`

- [ ] **Step 1: Extend `test_ask_resumes_latest_session`**

That test already asks and reads `asked_out["args"]`. Add a budget script that would print `unavailable` and fail the process if executed:

```python
        bomb = tmp / "budget-bomb"
        bomb.write_text("#!" + sys.executable + "\nraise SystemExit('ask must not call budget')\n")
        bomb.chmod(0o755)
        config["budget"] = [str(bomb)]
```

Place that before the `core.ask(...)` call. The ask must still return and the args must still contain the primary `--model`.

- [ ] **Step 2: README row**

```markdown
| `fallbacks` | comma-separated `engine/model` pairs tried, in order, when the primary cannot start. The daemon asks `agt budget available` about each pair. An entry that is not `engine/model` skips the agent |
```

One sentence in the "Rules" section: a run that fails because the account window is used up does not increment `retries`; the next model in `fallbacks` is started on that tick, and the model stays out until the reset time in the output, or five hours, or until budget says unavailable and later available.

- [ ] **Step 3: Run the tests**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 4: Commit**

```bash
git add autopilot/README.md autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
docs(autopilot): describe model fallbacks

EOF
)"
```

---

### Task 8: Point the am-videos agents at Codex

Only after Tasks 1–7 are committed and the running daemon has the new code. `autopilot/autopilot service install` restarts it. Confirm one tick does not skip the four agents for an unknown key **before** editing them, then edit.

**Files:**
- Modify: `/Users/tjdsneto/projects/am-videos/.ana/agents/worker/agent.md`
- Modify: `/Users/tjdsneto/projects/am-videos/.ana/agents/reviewer/agent.md`
- Modify: `/Users/tjdsneto/projects/am-videos/.ana/agents/shipper/agent.md`
- Modify: `/Users/tjdsneto/projects/am-videos/.ana/agents/project-manager/agent.md`

- [ ] **Step 1: Restart the daemon**

Run: `ana service install` from `/Users/tjdsneto/projects/ana` (or `autopilot/autopilot service install`).

- [ ] **Step 2: Add the line under `model:` in each of the four files**

```yaml
model: claude-opus-5-5
fallbacks: codex/gpt-6-astra
```

Leave `engine: claude` and `model: claude-opus-5-5` as they are.

- [ ] **Step 3: Confirm the daemon accepts the key**

Run: `autopilot/autopilot tick --dry-run` (or `ana` equivalent) and read the decisions. None of the four agents may be skipped with "unknown key" or "fallbacks entry". A skip for "no item" or a wait for a slot is fine.

- [ ] **Step 4: Remove the am-videos todo line and append a done line**

In `/Users/tjdsneto/projects/am-videos/.ana/todo.md`, delete the 2026-11-27 fallbacks line. In `/Users/tjdsneto/projects/am-videos/.ana/done.md`, insert at the top:

```markdown
- 2026-11-27 — Codex fallback `gpt-6-astra` on the worker, reviewer, shipper, and project-manager. Primary stays Claude Opus.
```

Use `date +%Y-%m-%d` if the day has changed. Append one bullet to that day's note.

These files are gitignored. There is no commit.

---

## Spec coverage

| Spec requirement | Task |
|---|---|
| Flat `fallbacks` list, repeated pair dropped, bad entry skips the agent | 1 |
| Primary with no model still launches | 1 (`agent_candidates` allows None) and 4 (`if model`) |
| Ask budget per candidate, no inference across models | 3 |
| `available` or `unknown` launches; `unavailable` skips only this decision | 3, 4 |
| Missing engine and project allow-list skip that candidate | 3, 4 |
| All skipped is `wait`, failure count stays 0 | 3 |
| Run records the engine and model started; agent file unchanged | 4 |
| Scheduled, item, assigned, and `ana run` use the walk | 4 (`item_trigger`, schedule branch, `cmd_run`) |
| `ana ask` stays on the primary and does not call budget | 4 (`choice=None`) and 7 |
| Window phrases, too-long stays a normal retry | 5 |
| Same tick launches the next model; failure count not incremented; `limit: window`; `lastItems` cleared | 5 |
| Mark until reset or five hours; expired mark follows budget; unavailable then available clears it | 5 (writes the mark), 6 (reads it) |
| `budget` argv in config, default `agt budget` | 2 |
| Am-videos `codex/gpt-6-astra` after the daemon accepts the key | 8 |
| Weekly cap, subagent files, web app | not in this plan (spec: out of scope) |

`run.end` gains `limit`. The spec names that field. Task 5 adds it. No web change.
