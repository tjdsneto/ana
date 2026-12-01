# Agent-armed dispatch defer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let an agent soft-stop by setting `dispatchAfter` / `dispatchAttempts` on an issue so the daemon re-dispatches later; after the attempt cap, hand the item to Tiago as `blocked` with `resumeState` so his answer restores `review` (not `ready`).

**Architecture:** New locked helper `ana_items.defer` + `ana issue defer` CLI write the defer keys. `waiting_items` skips future `dispatchAfter`. `item_trigger` clears `lastItems` when a deferred item becomes due so the unchanged-items hold cannot freeze a soft stop. `hand_over` to human records `resumeState`; `route_items` answer path restores it and clears defer keys. Shipper agent instructions call defer / hand-over on soft stops only.

**Tech Stack:** Python 3 stdlib. Tests: `python3 agent-layer/scripts/test_ana_items.py`, `python3 autopilot/test_autopilot.py`. Spec: `docs/superpowers/specs/2026-11-30-dispatch-defer-design.md`. Issue: `.ana/issues/0029-dispatch-defer.md`.

**Do not** run `ana service install` until the daemon code tasks are committed and Tiago asks for install. Do not manually kick the shipper as a substitute for this feature.

---

### Task 1: `ana_items.defer` helper

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (after `hand_over`, ~line 430)
- Modify: `agent-layer/scripts/test_ana_items.py` (add `test_defer`, call from `main`)

- [ ] **Step 1: Write the failing test**

```python
def test_defer() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-x.md").write_text(ana_items.dump({
            "id": "0001", "title": "X", "state": "review",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
        }, "\nbody\n"))

        def refused(fn, *args, **kwargs) -> str:
            try:
                fn(d, *args, **kwargs)
            except ana_items.ItemError as err:
                return err.message
            fail(f"{fn.__name__} was not refused")

        check("not review" in refused(ana_items.defer, "0001", minutes=15, reason="dirty",
                                      allowed_states=("ready",)), "wrong state accepted")
        meta = ana_items.defer(d, "0001", minutes=15, reason="dirty master")
        check(meta["dispatchAttempts"] == "1", f"attempts: {meta}")
        check(meta["dispatchDeferReason"] == "dirty master", f"reason: {meta}")
        check(meta.get("dispatchAfter"), "dispatchAfter missing")
        check(meta["state"] == "review", "state changed on defer")
        check("body" in (d / "0001-x.md").read_text(), "body lost")

        meta = ana_items.defer(d, "0001", minutes=30, reason="dirty master")
        check(meta["dispatchAttempts"] == "2", f"second defer attempts: {meta}")

        meta = ana_items.defer(d, "0001", minutes=15, reason="x", attempts=5)
        check(meta["dispatchAttempts"] == "5", f"--attempts override: {meta}")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 agent-layer/scripts/test_ana_items.py`
Expected: FAIL with `defer` missing (AttributeError) or import error in the new test when wired into `main`.

Wire the test into `main()` before committing the failure observation — add `test_defer()` call next to `test_take_and_hand_over()`.

- [ ] **Step 3: Implement `defer`**

In `ana_items.py`:

```python
def defer(
    issues_dir: Path,
    item_id: str,
    *,
    reason: str,
    minutes: int | None = None,
    after: str | None = None,
    attempts: int | None = None,
    allowed_states: tuple[str, ...] = ("review",),
) -> dict[str, str]:
    """Arm a later re-dispatch: set dispatchAfter, bump dispatchAttempts, set dispatchDeferReason.

    Exactly one of `minutes` or `after` (ISO datetime string) is required. `attempts` overrides the bump
    (for tests). Only `allowed_states` (default review) may be deferred.
    """
    if (minutes is None) == (after is None):
        raise ItemError("defer needs exactly one of minutes= or after=")
    if not reason or not str(reason).strip():
        raise ItemError("defer needs a reason")

    def change(meta: dict) -> None:
        if meta.get("state") not in allowed_states:
            raise ItemError(
                f"item {meta.get('id')} is {meta.get('state')}, not {'/'.join(allowed_states)}"
            )
        if after is not None:
            when = after.strip()
        else:
            when = (datetime.now() + timedelta(minutes=int(minutes))).isoformat(timespec="seconds")
        if attempts is not None:
            n = int(attempts)
        else:
            try:
                n = int(meta.get("dispatchAttempts") or "0") + 1
            except ValueError:
                n = 1
        meta.update(
            dispatchAfter=when,
            dispatchAttempts=str(n),
            dispatchDeferReason=str(reason).strip(),
        )

    return update(issues_dir, item_id, change)
```

Add `from datetime import datetime, timedelta` at the top of `ana_items.py` if not already imported.

- [ ] **Step 4: Run tests**

Run: `python3 agent-layer/scripts/test_ana_items.py`
Expected: `ok` (or the file’s usual success line) with `test_defer` passing.

- [ ] **Step 5: Commit**

```bash
git add agent-layer/scripts/ana_items.py agent-layer/scripts/test_ana_items.py
git commit -m "$(cat <<'EOF'
feat(ana_items): defer helper arms dispatchAfter on an issue

EOF
)"
```

---

### Task 2: `ana issue defer` CLI + clear-on-close

**Files:**
- Modify: `cli/ana` (`cmd_hand_over` area ~179; issue subparsers ~489; docstring at top)
- Modify: `agent-layer/scripts/test_ana_items.py` (extend `test_defer` with a CLI subprocess, or add assertions there)
- Modify: `agent-layer/scripts/ana_items.py` (`close_item` — clear defer keys when closing)

- [ ] **Step 1: Write the failing CLI assertions** (append inside `test_defer`)

```python
        env = {**os.environ, "ANA_AGENT": "shipper", "ANA_RUN_DIR": "/x/runs/20261130-1200-shipper"}
        (d / "0002-y.md").write_text(ana_items.dump({
            "id": "0002", "title": "Y", "state": "review",
        }, "\n"))
        out = subprocess.run(
            [sys.executable, str(BIN / "ana"), "issue", "defer", "2",
             "--minutes", "15", "--reason", "dirty master", "--dir", str(d)],
            env=env, capture_output=True, text=True,
        )
        check(out.returncode == 0, f"cli defer failed: {out.stderr}")
        meta = ana_items.read(d / "0002-y.md")
        check(meta["dispatchAttempts"] == "1" and meta.get("dispatchAfter"), f"cli defer meta: {meta}")
```

- [ ] **Step 2: Run to verify fail**

Run: `python3 agent-layer/scripts/test_ana_items.py`
Expected: FAIL — unknown action `defer` or similar.

- [ ] **Step 3: Wire CLI**

In `cli/ana`:

```python
def cmd_defer(args) -> int:
    if (args.minutes is None) == (args.after is None):
        print("ana: defer needs exactly one of --minutes or --after", file=sys.stderr)
        return 1
    meta = ana_items.defer(
        issues_dir(args.dir),
        args.id,
        reason=args.reason,
        minutes=args.minutes,
        after=args.after,
        attempts=args.attempts,
    )
    print(
        f"{meta['id']} deferred until {meta['dispatchAfter']} "
        f"(attempt {meta['dispatchAttempts']}: {meta['dispatchDeferReason']})"
    )
    return 0
```

Register:

```python
    p = issue.add_parser("defer", help="arm a later re-dispatch: dispatchAfter + attempt count (soft stop)")
    p.add_argument("id")
    p.add_argument("--minutes", type=int, help="defer this many minutes from now")
    p.add_argument("--after", help="ISO datetime when the item becomes waiting again")
    p.add_argument("--reason", required=True, help="short reason stored as dispatchDeferReason")
    p.add_argument("--attempts", type=int, help="set dispatchAttempts to this value instead of bumping")
    p.add_argument("--dir", type=Path)
    p.set_defaults(handler=cmd_defer)
```

Update the top-of-file usage blurb to mention `ana issue defer`.

In `close_item`’s mutation (or the dict it writes), drop `dispatchAfter`, `dispatchAttempts`, `dispatchDeferReason`, and `resumeState` when present so a shipped item does not carry them into `closed/`.

- [ ] **Step 4: Run tests**

Run: `python3 agent-layer/scripts/test_ana_items.py`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add cli/ana agent-layer/scripts/ana_items.py agent-layer/scripts/test_ana_items.py
git commit -m "$(cat <<'EOF'
feat(cli): ana issue defer for soft re-dispatch

EOF
)"
```

---

### Task 3: Skip future `dispatchAfter` in `waiting_items`

**Files:**
- Modify: `autopilot/autopilot_core.py` (`item_matches` / `waiting_items` ~301–328)
- Modify: `autopilot/test_autopilot.py` (add `test_dispatch_after_waiting`, call from `main` after `test_item_field_checks`)

- [ ] **Step 1: Write the failing test**

```python
def test_dispatch_after_waiting() -> None:
    """A future dispatchAfter hides the item; a past one does not."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {
            "triggerState": "review",
            "requiresFields": "reviewVerdict=pass, approved, approvedBy",
            "requiresMissing": "shippedAs, shipBlocked",
        }})
        issues = root / ".ana" / "issues"
        future = (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")
        past = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
        (issues / "0001-a.md").write_text(core.ana_items.dump({
            "id": "0001", "title": "a", "state": "review",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": future, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        (issues / "0002-b.md").write_text(core.ana_items.dump({
            "id": "0002", "title": "b", "state": "review",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": past, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        waiting = core.waiting_items(
            root, "review",
            missing="shippedAs, shipBlocked",
            present="reviewVerdict=pass, approved, approvedBy",
            agent="shipper",
        )
        ids = sorted(core.item_id(p) for p in waiting)
        check(ids == ["0002"], f"future defer should be skipped: {ids}")
```

- [ ] **Step 2: Run to verify fail**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL — both ids present (`ids == ["0001", "0002"]`).

- [ ] **Step 3: Implement skip**

Add helpers near `item_matches`:

```python
def _dispatch_after_time(meta: dict) -> datetime | None:
    raw = meta.get("dispatchAfter")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).strip())
    except ValueError:
        return None


def dispatch_deferred(meta: dict, now: datetime | None = None) -> bool:
    """True when dispatchAfter is a future time — item must not wait yet."""
    when = _dispatch_after_time(meta)
    if when is None:
        return False
    return when > (now or datetime.now())
```

In `waiting_items`, pass `now` through (default `None`) and filter:

```python
def waiting_items(..., now: datetime | None = None) -> list[Path]:
    ...
        return [
            path for path, meta in ana_items.items(issues)
            if item_matches(meta, state, missing, present, agent, assigned_only)
            and not dispatch_deferred(meta, now)
        ]
```

Thread `now` from `item_trigger` / `has_waiting_item` when those already receive `now` (they do via `item_trigger(..., now)`). Update `has_waiting_item` to accept and forward `now`.

- [ ] **Step 4: Run tests**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): skip items with future dispatchAfter

EOF
)"
```

---

### Task 4: Clear `lastItems` when a defer becomes due

**Files:**
- Modify: `autopilot/autopilot_core.py` (`item_trigger` ~1600–1685)
- Modify: `autopilot/test_autopilot.py` (extend `test_dispatch_after_waiting` or add `test_dispatch_after_clears_unchanged`)

- [ ] **Step 1: Write the failing test**

```python
def test_dispatch_after_clears_unchanged() -> None:
    """After dispatchAfter passes, shipper fires even if lastItems still holds the pre-due fingerprint."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {
            "triggerState": "review",
            "requiresFields": "reviewVerdict=pass, approved, approvedBy",
            "requiresMissing": "shippedAs, shipBlocked",
            "engine": "claude", "model": "claude-sonnet-5-5",
        }})
        config["engines"]["claude"] = [str(tmp / "fake-engine")]
        issues = root / ".ana" / "issues"
        due = (datetime.now() - timedelta(seconds=5)).isoformat(timespec="seconds")
        path = issues / "0001-a.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "a", "state": "review",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": due, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        state = core.empty_state()
        # Fingerprint as if a prior run saw this same waiting set and stopped without shipping.
        state["lastItems"]["proj/shipper"] = core.items_fingerprint([path])
        got = {d.key: d for d in core.tick(config, state, registry, datetime.now())}
        check(got["proj/shipper"].action == "fire", f"due defer still held: {got['proj/shipper']}")
```

- [ ] **Step 2: Run to verify fail**

Run: `python3 autopilot/test_autopilot.py`
Expected: FAIL — `wait` with `unchanged since its last run`.

- [ ] **Step 3: Implement**

In `item_trigger`, after computing `waiting` and `fingerprint`, before the `unchanged` early returns:

```python
    # A soft-defer that just became due must not stay frozen under lastItems.
    if waiting and any(_dispatch_after_time(ana_items.read(p)) is not None for p in waiting):
        seen.pop(agent.key, None)
    unchanged = seen.get(agent.key) == fingerprint
```

(Re-read after pop so `unchanged` uses the cleared map.) Prefer reading meta once via the same `items()` loop if `read` is heavy — acceptable in v1.

Alternatively, only pop when `dispatch_deferred` would have been true for `now - epsilon` — the presence of a (past) `dispatchAfter` on a waiting item is enough per spec.

- [ ] **Step 4: Run tests**

Run: `python3 autopilot/test_autopilot.py`
Expected: `ok: autopilot`

- [ ] **Step 5: Commit**

```bash
git add autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): due dispatchAfter clears the unchanged-items hold

EOF
)"
```

---

### Task 5: `resumeState` on hand-over to human + answer restore

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`hand_over`)
- Modify: `autopilot/autopilot_core.py` (`route_items` answer branch ~518–526)
- Modify: `agent-layer/scripts/test_ana_items.py` (`test_take_and_hand_over` human case)
- Modify: `autopilot/test_autopilot.py` (`test_assignment_and_hand_over` bouncing answer, plus a review resume case)

- [ ] **Step 1: Write failing assertions**

In `test_ana_items.test_take_and_hand_over`, after the existing human hand-over assertion, add:

```python
        check(meta.get("resumeState") == "ready", f"resumeState not set from prior state: {meta}")
```

(That hand-over is from `ready` after hand-back.)

Add `test_resume_state_review_on_answer` in `test_autopilot.py`, copying the fake-inbox setup from `test_assignment_and_hand_over` (inbox script + `answer` file + `config["inbox"]`):

```python
def test_resume_state_review_on_answer() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"triggerState": "review"}})
        issues = root / ".ana" / "issues"
        inbox_log = tmp / "inbox.jsonl"
        answer = tmp / "answer.json"
        inbox = tmp / "fake-inbox"
        inbox.write_text(
            "#!/usr/bin/env python3\n"
            "import json,sys\n"
            "verb=sys.argv[1]\n"
            f"open({str(inbox_log)!r},'a').write(json.dumps({{'verb':verb,**json.loads(sys.stdin.read())}})+'\\n')\n"
            "print(json.dumps({'entry':'ib-9'}))\n"
        )
        inbox.chmod(0o755)
        config["inbox"] = [str(inbox)]
        config["engines"] = {}  # route only
        (issues / "0012-x.md").write_text(core.ana_items.dump({
            "id": "0012", "title": "x", "state": "review",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAttempts": "3", "dispatchDeferReason": "dirty master",
            "dispatchAfter": "2099-01-01T00:00:00",
        }, "\n"))
        core.ana_items.hand_over(issues, "0012", "shipper", "human", inbox="ib-9")
        meta = core.ana_items.read(issues / "0012-x.md")
        check(
            meta["state"] == "blocked" and meta.get("resumeState") == "review" and "dispatchAfter" not in meta,
            f"hand-over to human: {meta}",
        )
        answer.write_text(json.dumps({"id": "ib-9", "answer": {"value": "committed", "via": "web"}}))
        # Point get-answer at the file — match how test_assignment_and_hand_over stubs inbox_answer
        state = core.empty_state()
        state["lastItems"]["proj/shipper"] = "stale-fingerprint"
        # Stub: write answer where inbox_answer reads it (same pattern as bouncing test)
        real_answer = core.inbox_answer
        core.inbox_answer = lambda cfg, entry: (
            {"value": "committed", "via": "web"} if entry == "ib-9" else None
        )
        try:
            core.route_items(config, "proj", root, state=state)
        finally:
            core.inbox_answer = real_answer
        meta = core.ana_items.read(issues / "0012-x.md")
        check(meta["state"] == "review", f"answer restored ready instead of review: {meta}")
        check(meta.get("assignee") == "shipper", f"assignee: {meta}")
        check("dispatchAfter" not in meta and "dispatchAttempts" not in meta, f"defer not cleared: {meta}")
        check("resumeState" not in meta, f"resumeState left: {meta}")
        check("proj/shipper" not in state.get("lastItems", {}), f"lastItems not cleared: {state.get('lastItems')}")
```

**Note:** Extend `route_items(config, project, root, state=None)`. Production `tick` already has `state` — pass it through every `route_items` call site. On answer with `resumeState == "review"`, also `state["lastItems"].pop(f"{project}/shipper", None)` when `state` is provided (sufficient for v1).

- [ ] **Step 2: Run to verify fail**

Run: `python3 agent-layer/scripts/test_ana_items.py` and `python3 autopilot/test_autopilot.py`
Expected: FAIL on missing `resumeState` / wrong restored state.

- [ ] **Step 3: Implement**

In `hand_over` when `target == HUMAN`:

```python
        resume = meta.get("state")
        meta.update(
            assignee=target, handedBy=by, handoffs=str(handoffs(meta) + 1),
            state="blocked", takenBy=None, answered=None,
            inbox=inbox,
            resumeState=resume,
        )
        meta.pop("dispatchAfter", None)
```

Keep `dispatchAttempts` / `dispatchDeferReason` until answer.

In `route_items` answer `back`:

```python
            def back(m: dict) -> None:
                resume = m.get("resumeState")
                if resume not in ana_items.STATES or resume in ("done", "deferred", "blocked", "split"):
                    resume = "ready"
                m.update(
                    state=resume,
                    assignee=m.get("handedBy"),
                    handedBy=None,
                    handoffs="0",
                    answered=m["inbox"],
                    inbox=None,
                )
                for key in ("resumeState", "dispatchAfter", "dispatchDeferReason", "dispatchAttempts"):
                    m.pop(key, None)
```

After `_item_change`, if `state` dict provided and resume was `review`, pop `f"{project}/shipper"` from `lastItems` (or all agents in project with that triggerState — load agents if cheap).

Update existing bouncing test expectation only if `resumeState` appears — it should restore `ready` still when prior state was `ready`.

- [ ] **Step 4: Run both suites**

Run: `python3 agent-layer/scripts/test_ana_items.py && python3 autopilot/test_autopilot.py`
Expected: both ok.

- [ ] **Step 5: Commit**

```bash
git add agent-layer/scripts/ana_items.py agent-layer/scripts/test_ana_items.py autopilot/autopilot_core.py autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(autopilot): resumeState restores review after human unblocks

EOF
)"
```

---

### Task 6: Shipper instructions + template + backoff helper for agents

**Files:**
- Modify: `.ana/agents/shipper/agent.md` (project copy — this is what runs)
- Modify: `agent-layer/templates/agents/shipper/agent.md` (so new projects get the same)
- Modify: `autopilot/README.md` (one short paragraph on `dispatchAfter`)
- Optional tiny helper in `cli/ana` already done; document backoff minutes in the shipper prompt:

- [ ] **Step 1: Edit shipper “This project” / Steps**

Add under Shipping / Steps (wording may be tightened, but must include):

```markdown
- **Soft stop (not yet):** dirty or wrong-branch main checkout, missing worktree you will not recreate, or an unshipped `dependsOn`. Append a Log line. Read `dispatchAttempts` (default 0). Cap is this agent's `retries` or 3. If under cap: `ana issue defer <id> --minutes <n> --reason "<short>"` with minutes `15`, `30`, then `60` by attempt; if a human must act (dirty tree), also `agt inbox ask --script autopilot` but leave state `review`. If at cap: ask inbox, then `ana issue hand-over <id> --to human --inbox <entry>` (sets `blocked` + `resumeState`). Do not set `shipBlocked` on soft stops.
- **Hard stop:** a re-test failure only — undo merge, set `shipBlocked: tests failed`. A merge conflict is never a hard stop: resolve it or hand it to the worker (shipper template step 3).
```

Mirror the same rules into `agent-layer/templates/agents/shipper/agent.md`.

- [ ] **Step 2: README**

In `autopilot/README.md` near item-trigger / retries, add that agents may set `dispatchAfter` via `ana issue defer`, and that future values exclude the item from waiting until due.

- [ ] **Step 3: No new automated test** for markdown; rely on Tasks 1–5.

- [ ] **Step 4: Commit**

```bash
git add .ana/agents/shipper/agent.md agent-layer/templates/agents/shipper/agent.md autopilot/README.md
git commit -m "$(cat <<'EOF'
docs(shipper): soft-stop defer and hand-over to human at cap

EOF
)"
```

Note: `.ana/agents/shipper/agent.md` may be gitignored in some layouts; in this repo `.ana/` is gitignored — **still edit the live project agent** so the running shipper picks it up after `ana service install` / skills sync if needed. Commit the **template** for sure. If project agent is ignored, say so in the commit body and leave a Log line on 0029 that the live agent was updated on disk.

- [ ] **Step 5: Sync subagent copy if the project uses `ana skills sync`**

Run only if the install path requires it; otherwise note “waiting: ana skills sync / service install” for Tiago.

---

### Task 7: Issue 0029 ready + design cross-link

**Files:**
- Modify: `.ana/issues/0029-dispatch-defer.md` (state ready, assignee worker, link plan, Log)
- Modify: `docs/superpowers/specs/2026-11-30-dispatch-defer-design.md` (add “Plan: …” line under the title)

- [ ] **Step 1: Update the issue**

Set `state: ready`, `assignee: worker`. Append Log: plan at `docs/superpowers/plans/2026-11-30-dispatch-defer.md` implemented (or “plan written; implementation follows”). After code tasks are done in the same effort, Log “implemented; waiting on service install.”

- [ ] **Step 2: `ana issue index`**

- [ ] **Step 3: Commit spec cross-link only** (issue files are gitignored)

```bash
git add docs/superpowers/specs/2026-11-30-dispatch-defer-design.md docs/superpowers/plans/2026-11-30-dispatch-defer.md
git commit -m "$(cat <<'EOF'
docs: link dispatch-defer plan from the design spec

EOF
)"
```

---

## Spec coverage (self-review)

| Spec requirement | Task |
|---|---|
| `dispatchAfter` / `dispatchAttempts` / `dispatchDeferReason` via locked helper | 1–2 |
| Skip future `dispatchAfter` in waiting | 3 |
| Due defer clears unchanged hold | 4 |
| Soft stop Log + defer; inbox if human needed; stay review | 6 (behaviour) + 1–2 (tooling) |
| Cap → blocked + inbox + `resumeState` | 5–6 |
| Answer restores review, clears defer, frees shipper lastItems | 5 |
| Hard stops remain `shipBlocked` | 6 (instructions only; no code change) |
| Clear defer keys on successful close | 2 |
| Contract tests listed in Done when | 3, 4, 5 |

No TBD placeholders. CLI flags locked: `--minutes` / `--after` / `--reason` / `--attempts`.
