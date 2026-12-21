# Agent-armed dispatch defer — design

Approved by Tiago on 2026-11-30. Source for behaviour that lets an agent schedule a later re-dispatch when it cannot progress, without a manual `ana run`, and without the daemon inferring retry from an unchanged item fingerprint.

Plan: `docs/superpowers/plans/2026-11-30-dispatch-defer.md`. Issue: `0029`.

## Problem

Item-triggered agents (shipper first) finish a run that does not move their waiting set — for example the shipper stops because the main checkout is dirty. The run exits cleanly. The daemon records the items fingerprint and then waits with “unchanged since its last run,” so it never starts that agent again until an item file changes or someone kicks it. Failed-run retries and busy-claim retries do not apply.

What we need: the **agent** decides it must be tried again, leaves a durable signal on the **issue**, and the daemon waits until a time, then dispatches again. Humans get a Log line (and an inbox ask when they must act). After too many soft tries, the item becomes `blocked` for Tiago.

## Principles

1. **The agent arms the retry.** The daemon does not treat “items unchanged” as a reason to retry. Unchanged-items hold stays for true no-ops.
2. **The item stays in its trigger state while deferring.** A shipper item stays `review` with pass/approval; a property delays the next fire.
3. **Log is for people.** A Log line does not schedule the retry. Scheduling is frontmatter the daemon reads.
4. **Hard ship failures stay `shipBlocked`.** A re-test failure after the merge is no longer a hard stop by itself (ana 0213, 2026-12-21): the shipper diagnoses and tries to fix it, and sets `shipBlocked: tests failed` only when it asks Tiago under the three conditions in the shipper template. A merge conflict does not: the shipper resolves compatible sides or hands the item to the worker with origin notes (see the shipper template and `docs/autonomous-backlog-design.md`). Soft “not yet” uses defer; they are different paths.
5. **The project owns the signal** on the issue file. Daemon state is not the source of truth for the clock.

## Frontmatter

Flat keys, agent-written through a locked helper (same spirit as `take` / `hand-over`), never free-hand by a run that is guessing:

| Key | Meaning |
|---|---|
| `dispatchAfter` | ISO datetime (local wall, same style as other ana timestamps). While `now < dispatchAfter`, this item does not count as waiting for the agent that would otherwise take it. |
| `dispatchAttempts` | Non-negative integer. Bumped each time the agent soft-defers. Missing means `0`. |
| `dispatchDeferReason` | Short reason string (e.g. `dirty master`). Optional but set whenever `dispatchAfter` is set. |

Clearing a successful progress path (ship closes the item; or a run that actually ships / completes its job) removes all three keys.

Cap: reuse the agent’s `retries` frontmatter when set, otherwise `3` (same default as failed-run retries).

Backoff for `dispatchAfter`: from config `retryAfterMinutes` (default 15), doubled per attempt, capped at 60 minutes — same growth as today’s busy/failure waits (`15 → 30 → 60`).

## Daemon behaviour

When collecting `waiting_items` for an item-triggered agent, skip any item whose `dispatchAfter` parses and is still in the future. The skip reason in a dry-run / decision log names the time and reason when present.

When at least one waiting item becomes eligible because `dispatchAfter` has passed (or was cleared), the next tick must be allowed to fire even if the items fingerprint matches `lastItems`. Concretely: if the agent would have been held only for “unchanged,” but any previously deferred item for that agent is now past `dispatchAfter`, clear that agent’s `lastItems` entry (or treat expiry as a fingerprint change) and proceed with the normal fire path.

`dispatchAfter` in the past or unparsable is ignored (item is eligible; a later run may clear or rewrite it).

## Agent soft-stop (shipper is the first caller)

When the shipper cannot ship and the cause is soft (dirty or wrong-branch checkout, missing worktree it will not recreate, dependency not shipped yet, and similar “not yet” stops — **not** a re-test failure, and not a merge conflict, which uses the resolve-or-hand-to-worker path instead of defer):

1. Append a Log line: who, why, and whether it deferred or handed to human.
2. Read `dispatchAttempts` (default 0).
3. If `attempts + 1 < cap`: call the helper to set `dispatchAfter`, `dispatchAttempts: attempts + 1`, `dispatchDeferReason`. If a human action is required for the cause to clear (dirty tree is the archetype), also `agt inbox ask --script autopilot` with a self-contained question; do **not** change state to `blocked` on this path — the item stays `review` and deferred.
4. If `attempts + 1 >= cap`: ask through the inbox, then `ana issue hand-over <id> --to human --inbox <entry>`, which sets `state: blocked`, `assignee: human`. Also set `resumeState` to the state before the hand-over (`review` for the shipper). Clear `dispatchAfter` (no timer while blocked). Keep `dispatchAttempts` and `dispatchDeferReason` for the record until answer or explicit clear.
5. Report in five lines or fewer what stopped it and what it armed.

A hard stop still sets `shipBlocked` and undoes the merge. A plain re-test failure is not one until the shipper has diagnosed it and the three ask-Tiago conditions hold (ana 0213). Hard stops do not set `dispatchAfter`.

### Helper

`ana issue defer <id> --after <ISO>|--minutes <n> --reason <text>` (name exact in implementation) under the issues lock:

- Refuses if the item is not in a triggerable open state the caller is allowed to defer (v1: `review` for shipper runs; exact allow-list in the plan).
- Writes the three defer keys and appends nothing by itself (the agent owns the Log line), or appends a one-line Log if that keeps agents from drifting — prefer agent-written Log for wording, helper only for frontmatter.
- Bumps `dispatchAttempts` by one unless `--attempts` is passed for tests.

Exhaustion hand-over uses existing `hand-over --to human`; the helper or hand-over gains `resumeState` support (below).

## Answer path: restore `resumeState`

Today, when a `blocked` + `human` + `inbox` item is answered, the daemon sets `state: ready` and `assignee: handedBy`. That is wrong for a shipping item: it would become worker work.

Change: when handing to human, record `resumeState` (the state to restore). On answer:

- `state: <resumeState>` if set and valid, else `ready` (today’s behaviour).
- `assignee: handedBy` (then clear `handedBy`), as today.
- Clear `inbox` / set `answered`, as today.
- Clear `resumeState`, `dispatchAfter`, `dispatchDeferReason`; set `dispatchAttempts` to `0` or remove it.
- Clear `lastItems` for agents that use that item’s trigger state in this project so the next tick can fire (at least the shipper key when `resumeState` is `review`).

`hand-over --to human` sets `resumeState` from the item’s current state before flipping to `blocked`, unless the caller passes an explicit `--resume-state`.

## Out of scope (v1)

- Daemon-inferred retry from unchanged fingerprints alone.
- Replacing or redefining `shipBlocked`.
- Rewriting worker/reviewer prompts beyond “you may call `ana issue defer` when documented.”
- UI beyond whatever already shows frontmatter.
- Migrating historical soft stops; only new runs arm defer.

## Done when

- A contract test: item in `review` with future `dispatchAfter` is omitted from shipper waiting; after the time passes, a tick fires even when `lastItems` still holds the old fingerprint.
- A contract test: soft defer helper bumps attempts and sets `dispatchAfter`; at cap, hand-over to human sets `blocked` + `resumeState: review`; simulated answer restores `review` and clears defer keys.
- Shipper agent instructions tell it to Log, defer or hand over on soft stops, and leave hard stops on `shipBlocked`.
- Design doc committed; implementation is a separate issue/plan.

## Open only at implementation

Exact CLI flag names and whether Log append is helper or agent-only. Default cap already fixed (`retries` or 3). Backoff formula already fixed.
