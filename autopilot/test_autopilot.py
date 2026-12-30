#!/usr/bin/env python3
"""Contract tests for the autopilot daemon. No model, no network: the engine is a fake script."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# Reaping a run must not archive anything in the real Agents window.
os.environ.setdefault("ANA_AGENTS_WINDOW_DB", "off")
import autopilot_core as core
from cron import Cron, CronError, expand_schedule
import subagents
import agents
import harnesses

# `ana issue new` stamps the session it runs in and leaves a note on it in the agent registry (ana 0119).
# These tests run inside real sessions: no test inherits one, and an `agt` that always fails comes first on
# PATH, so no test reads or writes Tiago's registry.
for _name in ("CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
              *(e["session_env"] for e in harnesses.engines().values() if e.get("session_env"))):
    os.environ.pop(_name, None)
_NO_AGT = Path(tempfile.mkdtemp(prefix="ana-test-no-agt-"))
(_NO_AGT / "agt").write_text("#!/bin/sh\nexit 1\n")
(_NO_AGT / "agt").chmod(0o755)
os.environ["PATH"] = f"{_NO_AGT}{os.pathsep}{os.environ.get('PATH', '')}"

CLI = HERE / "autopilot"
MONDAY = datetime(2026, 11, 23)  # a Monday


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


def at(day_offset: int, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return MONDAY + timedelta(days=day_offset, hours=h, minutes=m)


def test_cron() -> None:
    weekly = Cron("0 9 * * 1")
    check(weekly.matches(at(0, "09:00")), "Monday 09:00 not matched")
    check(not weekly.matches(at(1, "09:00")), "Tuesday matched a Monday rule")
    every = Cron("*/20 * * * *")
    check(every.matches(at(0, "10:40")) and not every.matches(at(0, "10:41")), "step not honoured")
    check(Cron("0 9 * * sun").matches(at(6, "09:00")), "named day not honoured")
    check(Cron("0 0 * * 7").matches(at(6, "00:00")), "7 is not Sunday")
    last = weekly.last_at_or_before(at(2, "12:00"), at(-1, "00:00"))
    check(last == at(0, "09:00"), f"last match wrong: {last}")
    check(weekly.last_at_or_before(at(2, "12:00"), at(0, "09:00")) is None, "floor is not exclusive")
    descriptions = {
        "0 12 15 * mon": "At 12:00 on day 15 of the month or Monday",
        "0 9 29 2 *": "At 09:00 on day 29 of the month in February",
        "*/20 9-11 * 12 mon,wed": "At :00, :20, :40 past the hour during the hours starting at 09:00–11:00 on Monday, Wednesday in December",
        "* * * * *": "Every minute",
    }
    for expr, expected in descriptions.items():
        label = Cron(expr).description()
        check(label == expected, f"wrong description for {expr}: {label}")
    for bad in ("* * * *", "61 * * * *", "*/0 * * * *", "*/no * * * *", "x * * * *"):
        try:
            Cron(bad)
        except CronError:
            continue
        fail(f"bad cron accepted: {bad!r}")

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


CONFIG = {
    "presets": {"off": {"maxAgents": 0}, "low": {"maxAgents": 0}, "medium": {"maxAgents": 1}, "high": {"maxAgents": 2}},
    "schedule": [
        {"days": "mon-fri", "from": "08:00", "to": "18:00", "intensity": "low"},
        {"days": "*", "from": "03:00", "to": "08:00", "intensity": "off"},
    ],
    "defaultIntensity": "high",
    # Every engine has budget, so a test never reads the host's real `agt budget`: when Tiago's Claude
    # window is spent, that answered `unavailable` and due agents waited instead of firing.
    "budget": [sys.executable, "-c", "print('available')"],
}


def test_intensity() -> None:
    check(core.scheduled_intensity(CONFIG, at(0, "10:00"))[0] == "low", "weekday work hours not low")
    check(core.scheduled_intensity(CONFIG, at(5, "10:00"))[0] == "high", "Saturday not high")
    check(core.scheduled_intensity(CONFIG, at(0, "04:00"))[0] == "off", "early morning not off")
    check(core.scheduled_intensity(CONFIG, at(0, "18:00"))[0] == "high", "window end not exclusive")
    wrap = {"schedule": [{"days": "fri", "from": "22:00", "to": "02:00", "intensity": "medium"}], "defaultIntensity": "off"}
    check(core.scheduled_intensity(wrap, at(5, "01:00"))[0] == "medium", "wrap window not counted to the start day")
    check(core.scheduled_intensity(wrap, at(4, "01:00"))[0] == "off", "wrap window leaked to the wrong day")
    state = {"override": {"intensity": "high", "until": at(0, "12:00").isoformat()}}
    check(core.current_intensity(CONFIG, state, at(0, "11:00"))[0] == "high", "override ignored")
    check(core.current_intensity(CONFIG, state, at(0, "12:30"))[0] == "low", "expired override still applied")

    # `ana runs` carries the level now, why, and its agent slots, for the herdr Ana Runs panel.
    until = at(0, "12:00").isoformat()
    # It also carries every level's slots, so the panel's level menu can say what each one allows.
    levels = {"off": 0, "low": 0, "medium": 1, "high": 2}
    now_manual = core.intensity_now(CONFIG, state, at(0, "11:00"))
    check(now_manual == {"level": "high", "reason": f"manual until {until}", "slots": 2, "levels": levels},
          f"manual level: {now_manual}")
    now_night = core.intensity_now(CONFIG, {}, at(0, "04:00"))
    check(now_night == {"level": "off", "reason": "schedule * 03:00-08:00", "slots": 0, "levels": levels},
          f"scheduled level: {now_night}")
    broken = {"schedule": [{"days": "someday", "from": "08:00", "to": "18:00", "intensity": "low"}]}
    check(core.intensity_now(broken, {}, at(0, "10:00")) is None, "a bad schedule raised instead of leaving the level unknown")

    # 0199: when the scheduled level next changes, for `ana intensity --until-change`.
    nxt = core.next_schedule_change
    for when, expected, label in (
        (at(0, "10:00"), (at(0, "18:00"), "high"), "weekday work hours"),
        (at(0, "02:00"), (at(0, "03:00"), "off"), "before the night window"),
        (at(0, "07:59") + timedelta(seconds=30), (at(0, "08:00"), "low"), "inside the night window, seconds in"),
        (at(0, "18:00"), (at(1, "03:00"), "off"), "on the minute a window ends"),
        (at(0, "08:00"), (at(0, "18:00"), "high"), "on the minute a window starts"),
        (at(4, "18:00"), (at(5, "03:00"), "off"), "Friday evening"),
        (at(5, "12:00"), (at(6, "03:00"), "off"), "Saturday noon"),
        (at(6, "08:00"), (at(7, "03:00"), "off"), "Sunday after the night window"),
    ):
        check(nxt(CONFIG, when) == expected, f"next change from {label}: {nxt(CONFIG, when)} != {expected}")
    check(nxt({"defaultIntensity": "high"}, at(0, "10:00")) is None, "a schedule with no rules changed")
    same = {"schedule": [{"days": "*", "from": "00:00", "to": "12:00", "intensity": "low"},
                         {"days": "*", "from": "12:00", "to": "23:00", "intensity": "low"}], "defaultIntensity": "high"}
    check(nxt(same, at(0, "01:00")) == (at(0, "23:00"), "high"), f"a boundary with the same level counted: {nxt(same, at(0, '01:00'))}")
    check(nxt(same, at(0, "23:30")) == (at(1, "00:00"), "low"), f"a window starting at midnight missed: {nxt(same, at(0, '23:30'))}")
    check(nxt(wrap, at(4, "21:00")) == (at(4, "22:00"), "medium") and nxt(wrap, at(5, "01:00")) == (at(5, "02:00"), "off"),
          f"a window wrapping past midnight: {nxt(wrap, at(4, '21:00'))}, {nxt(wrap, at(5, '01:00'))}")
    saturday = {"schedule": [{"days": "sat", "from": "10:00", "to": "11:00", "intensity": "high"}], "defaultIntensity": "off"}
    check(nxt(saturday, at(5, "11:00")) == (at(12, "10:00"), "high"), f"a change a week out missed: {nxt(saturday, at(5, '11:00'))}")
    check(nxt(CONFIG, at(0, "10:00"), timedelta(hours=1)) is None, "a change past the horizon returned")


FAKE_ENGINE = f"""#!{sys.executable}
import json, os, sys
env = {{k: v for k, v in os.environ.items() if k.startswith("ANA_") or k.startswith("AGENT_REGISTRY_")}}
print(json.dumps({{"args": " ".join(sys.argv[1:]), "prompt": sys.stdin.read().strip(), "cwd": os.getcwd(), "env": env}}))
"""


def make_world(tmp: Path, agents: dict[str, dict], settings: dict | None = None) -> tuple[Path, Path, dict]:
    root = tmp / "proj"
    (root / ".ana" / "agents").mkdir(parents=True)
    (root / ".ana" / "issues").mkdir()
    (root / ".ana" / "settings.json").write_text(json.dumps(
        {"version": 1, "autopilot": settings if settings is not None else {"enabled": True, "maxAgents": 1}}))
    for name, meta in agents.items():
        prompt = meta.pop("_prompt", f"do the {name} job")
        core.agent_file(root, name).parent.mkdir(parents=True, exist_ok=True)
        core.agent_file(root, name).write_text(core.ana_items.dump(meta, f"\n{prompt}\n"))
    registry = tmp / "registry.json"
    registry.write_text(json.dumps({"protocolVersion": 1, "projects": [
        {"path": str(root), "name": "proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-11-23"}]}))
    engine = tmp / "fake-engine"
    engine.write_text(FAKE_ENGINE)
    engine.chmod(0o755)
    config = {**CONFIG, "engines": {"claude": [str(engine)]}}
    return root, registry, config


def actions(decisions) -> dict[str, str]:
    return {d.agent: d.action for d in decisions}


def test_tick_schedule_and_capacity() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {
            "project-manager": {"triggerSchedule": "0 * * * *"},
            "digest": {"triggerSchedule": "30 7 * * *", "essential": "true"},
            "nightly": {"triggerSchedule": "0 4 * * *"},
        }, settings={"enabled": True, "maxAgents": 2})  # room for both held agents; a dry run counts the cap too
        state = core.empty_state()
        first = core.tick(config, state, registry, at(-1, "20:00"), dry_run=True)
        check(set(actions(first).values()) == {"baseline"}, f"first sight did not baseline: {first}")

        # Sunday night is high intensity: due project-manager fires.
        got = actions(core.tick(config, state, registry, at(-1, "21:05"), dry_run=True))
        check(got.get("proj/project-manager") == "fire", f"due agent did not fire: {got}")
        state["lastFired"]["proj/project-manager"] = at(-1, "21:05").isoformat()

        # Monday 05:00 is off: project-manager waits, nothing replays per missed slot.
        got = actions(core.tick(config, state, registry, at(0, "05:00"), dry_run=True))
        check(got.get("proj/project-manager") == "wait", f"off intensity did not hold the agent: {got}")
        check(got.get("proj/nightly") == "wait", f"off intensity did not hold the 04:00 agent: {got}")
        # Essential digest fires even when off... once its time comes.
        got = actions(core.tick(config, state, registry, at(0, "07:31"), dry_run=True))
        check(got.get("proj/digest") == "fire", f"essential agent held by intensity: {got}")
        # Monday 18:30 is high again: missed slots collapse into one fire.
        decisions = core.tick(config, state, registry, at(0, "18:30"), dry_run=True)
        fires = [d for d in decisions if d.agent == "proj/project-manager" and d.action == "fire"]
        check(len(fires) == 1, f"missed runs did not fire exactly once: {decisions}")
        # The 04:00 run held at 05:00 has no later slot today; it must still fire once.
        check(actions(decisions).get("proj/nightly") == "fire", f"a held run was dropped instead of deferred: {decisions}")


def test_agent_schedule_display() -> None:
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {
            "daily": {"triggerSchedule": "daily"},
            "weekly": {"triggerSchedule": "0 20 * * sun"},
            "paused": {"triggerSchedule": "daily", "enabled": "false"},
        })
        state = core.empty_state()
        config["dispatchLog"] = str(tmp / "dispatch.jsonl")
        with patch.object(core, "drift_projects"):
            core.tick(config, state, registry, at(0, "08:30"))
            schedules = state["agentSchedules"]
            check(schedules["proj/daily"] == {
                "raw": "daily", "label": "Daily at 09:00", "nextDue": "2026-11-23T09:00",
            }, f"wrong next daily schedule: {schedules}")
            check(schedules["proj/weekly"] == {
                "raw": "0 20 * * sun", "label": "Sundays at 20:00", "nextDue": "2026-11-29T20:00",
            }, f"wrong next cron schedule: {schedules}")
            check(schedules["proj/paused"]["nextDue"] is None, "disabled agent has a next due time")
            decisions = actions(core.tick(config, state, registry, at(0, "09:05")))
            check(decisions.get("proj/daily") == "wait" and
                  state["agentSchedules"]["proj/daily"]["nextDue"] == "2026-11-23T09:00",
                  f"pending schedule diverged from dispatch decision: {decisions}")

    leap = Cron("0 9 29 2 *")
    check(leap.next_after(datetime(2096, 2, 29, 9)) == datetime(2104, 2, 29, 9),
          "next schedule lost a leap-day match across a century")
    combined = Cron("0 12 15 * mon")
    check(combined.next_after(datetime(2026, 12, 14, 12)) == datetime(2026, 12, 15, 12),
          "next schedule did not use cron's day-of-month or weekday rule")


def test_project_cap_and_disabled() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {
            "a": {"triggerSchedule": "0 * * * *"}, "b": {"triggerSchedule": "0 * * * *"},
        })
        state = core.empty_state()
        state["lastFired"] = {"proj/a": at(-1, "20:00").isoformat(), "proj/b": at(-1, "20:00").isoformat()}
        state["running"] = [{"project": "proj", "agent": "x", "pid": 1, "runDir": str(tmp), "essential": False}]
        got = actions(core.tick(config, state, registry, at(-1, "21:00"), dry_run=True))
        check(got == {"proj/a": "wait", "proj/b": "wait"}, f"project cap not applied: {got}")
    with tempfile.TemporaryDirectory() as t:
        _, registry, config = make_world(Path(t), {"a": {"triggerSchedule": "0 * * * *"}}, settings={"enabled": False})
        check(core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True) == [], "disabled project ticked")


def test_routes_by_assignee() -> None:
    """0052: every item-triggered agent is started for the ready items assigned to it; the worker also for
    unassigned ones; nobody for Tiago's or an interactive session's. Old routing keys still work, and warn."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "shipper": {"triggerAssigned": "true"},
            "old-reviewer": {"triggerState": "ready", "requiresMissing": "reviewVerdict"},
        })
        issues = root / ".ana" / "issues"

        def item(number: str, **meta) -> Path:
            path = issues / f"{number}-x.md"
            path.write_text(core.ana_items.dump({"id": number, "title": "x", "state": "ready", **meta}, "\n"))
            return path

        def waiting(name: str) -> list[str]:
            return [core.item_id(p) for p in core.agent_waiting(core.find_agent(registry, "proj", name))]

        item("0001")
        item("0002", assignee="worker")
        item("0003", assignee="reviewer")
        item("0004", assignee="shipper", reviewVerdict="pass", approved="2026-12-08", approvedBy="human")
        item("0005", assignee="human", inbox="ib-1")
        item("0006", state="in-progress", assignee="interactive-session", takenBy="sess")
        item("0007", assignee="interactive-session")
        item("0009", state="backlog")
        item("0010", assignee="old-reviewer")
        check(waiting("worker") == ["0001", "0002"], f"worker: {waiting('worker')}")
        check(waiting("reviewer") == ["0003"], f"reviewer: {waiting('reviewer')}")
        check(waiting("shipper") == ["0004"], f"shipper: {waiting('shipper')}")

        got = core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True)
        check(all(actions(got).get(f"proj/{n}") in ("fire", "wait") for n in ("worker", "reviewer", "shipper")),
              f"an agent with an item was skipped: {got}")
        # An agent file with the old keys is held, with a problem that names what replaces them.
        old = [d for d in got if d.agent == "proj/old-reviewer"]
        check(old and old[0].action == "skip" and "triggerState, requiresMissing" in old[0].reason
              and "triggerAssigned" in old[0].reason and "unknown" not in old[0].reason, f"old keys not refused: {old}")
        for number in ("0001", "0002", "0003", "0004", "0010"):
            (issues / f"{number}-x.md").unlink()
        got = core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True)
        check(all(d.action == "skip" for d in got), f"an agent fired for Tiago's or a session's item: {got}")
        check(core.find_agent(registry, "proj", "worker").problems == [], "a problem for the new routing")
        check(any("or unassigned" in d.reason for d in got if d.agent == "proj/worker"), f"worker skip reason: {got}")

        worker = core.find_agent(registry, "proj", "worker")
        try:
            core.pinned_items(worker, "0005")
            fail("a pin on Tiago's item was accepted")
        except core.AutopilotError as err:
            check("for human" in err.message and "assigned to worker or unassigned" in err.message, err.message)


def test_broken_agent() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "broken": {"triggerSchedule": "nope"},
            "gated": {"triggerSchedule": "*/20 * * * *", "requiresState": "ready"},
            "newer": {"triggerAssigned": "true", "requiresApproval": "yes"},
        })
        state = core.empty_state()
        got = {d.agent: d for d in core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)}
        check(got["proj/broken"].action == "skip", f"broken schedule not reported: {got}")
        check(got["proj/gated"].action == "skip" and "requiresState" in got["proj/gated"].reason
              and "triggerAssigned" in got["proj/gated"].reason, f"requiresState not refused: {got}")
        check(got["proj/newer"].action == "skip" and "unknown key requiresApproval" in got["proj/newer"].reason,
              f"an agent with an unknown key was not held: {got}")


def test_item_trigger() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "off": {"triggerAssigned": "true", "takesUnassigned": "true", "enabled": "false"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"

        def item(slug: str, **meta) -> Path:
            path = issues / f"{meta['id']}-{slug}.md"
            path.write_text(core.ana_items.dump({"title": slug, **meta}, "\n"))
            return path

        state = core.empty_state()
        got = actions(core.tick(config, state, registry, at(-1, "21:00"), dry_run=True))
        check(got.get("proj/worker") == "skip" and "proj/off" not in got, f"fired with nothing ready, or a disabled agent decided: {got}")

        # An item becomes ready: the worker fires on the next tick, no schedule needed.
        ready = item("x", id="0001", state="ready")
        got = actions(core.tick(config, state, registry, at(-1, "21:01")))
        check(got.get("proj/worker") == "fire", f"worker did not fire on a ready item: {got}")
        check("proj/off" not in got, "a disabled agent was dispatched")
        got = actions(core.tick(config, state, registry, at(-1, "21:02"), dry_run=True))
        if any(r["agent"] == "worker" for r in state["running"]):
            check(got.get("proj/worker") == "wait", f"fired again while its run was going: {got}")
        for _ in range(50):
            core.reap(state)
            if not state["running"]:
                break
            time.sleep(0.1)
        # The fake engine writes no report, so its run counts as failed; retries are test_item_retries.
        state["failures"].pop("proj/worker", None)

        # The run left the item as it was: no refire until it changes.
        got = core.tick(config, state, registry, at(-1, "21:03"), dry_run=True)
        check(actions(got).get("proj/worker") == "wait" and "unchanged" in got[[d.agent for d in got].index("proj/worker")].reason,
              f"refired on unchanged items: {got}")
        ready.write_text(ready.read_text().replace("\n\n", "\nclarified\n"))
        got = actions(core.tick(config, state, registry, at(-1, "21:04"), dry_run=True))
        check(got.get("proj/worker") == "fire", f"an edited ready item did not refire the worker: {got}")

        # The reviewer fires on an item handed to it only, not on one that went on to Tiago.
        item("y", id="0002", state="ready", assignee="human", reviewVerdict="pass")
        got = actions(core.tick(config, state, registry, at(-1, "21:05"), dry_run=True))
        check(got.get("proj/reviewer") == "skip", f"reviewer fired on a reviewed item: {got}")
        item("z", id="0003", state="ready", assignee="reviewer")
        got = actions(core.tick(config, state, registry, at(-1, "21:06"), dry_run=True))
        check(got.get("proj/reviewer") == "fire", f"reviewer did not fire on an item in review: {got}")

        # No free slot: it waits, and fires once one frees.
        low = core.tick(config, state, registry, at(0, "10:00"), dry_run=True)
        check(actions(low).get("proj/reviewer") == "wait", f"fired with no free slot: {low}")


def test_dispatch_after_waiting() -> None:
    """A future dispatchAfter hides the item; a past one does not."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {
            "triggerAssigned": "true",
        }})
        issues = root / ".ana" / "issues"
        future = (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")
        past = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
        (issues / "0001-a.md").write_text(core.ana_items.dump({
            "id": "0001", "title": "a", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": future, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        (issues / "0002-b.md").write_text(core.ana_items.dump({
            "id": "0002", "title": "b", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": past, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        waiting = core.waiting_items(root, "shipper")
        ids = sorted(core.item_id(p) for p in waiting)
        check(ids == ["0002"], f"future defer should be skipped: {ids}")


def test_dispatch_after_with_offset() -> None:
    """A dispatchAfter with a UTC offset holds the item until that instant and does not raise (0163)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {"triggerAssigned": "true"}})
        issues = root / ".ana" / "issues"
        for iid, when in (("0001", "2099-01-09T09:00:00-03:00"), ("0002", "2020-01-09T09:00:00-03:00"),
                          ("0003", "2020-01-09T12:00:00Z")):
            (issues / f"{iid}-x.md").write_text(core.ana_items.dump({
                "id": iid, "title": "x", "state": "ready", "assignee": "worker", "dispatchAfter": when,
            }, "\n"))
        now = datetime.now()
        try:
            ids = sorted(core.item_id(p) for p in core.waiting_items(root, "worker", now=now))
        except TypeError as err:
            fail(f"waiting_items raised on an offset dispatchAfter: {err}")
        check(ids == ["0002", "0003"], f"offset defers not honoured: {ids}")
        worker = core.find_agent(registry, "proj", "worker")
        try:
            core.pinned_items(worker, "0001", now)
            fail("pinned_items accepted an item deferred to 2099")
        except core.AutopilotError as err:
            check("still in the future" in str(err), f"pinned 0001 refused for the wrong reason: {err}")
        check(core.pinned_items(worker, "0002", now) == ["0002"], "pinned_items refused a past offset defer")
        # The instant is converted, not read as wall-clock: an hour ago at +14:00 is past, an hour ahead at
        # -12:00 is future, whatever this machine's offset.
        local = now.astimezone()
        ago = (local - timedelta(hours=1)).astimezone(timezone(timedelta(hours=14))).isoformat()
        ahead = (local + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-12))).isoformat()
        check(not core.dispatch_deferred({"dispatchAfter": ago}, now), f"{ago} read as future")
        check(core.dispatch_deferred({"dispatchAfter": ahead}, now), f"{ahead} read as past")
        check(core.dispatch_deferred({"dispatchAfter": ahead}, local), "an aware now broke the comparison")
        # Naive values behave as before; an unreadable or out-of-range one is no defer, not an error.
        check(core.dispatch_deferred({"dispatchAfter": (now + timedelta(minutes=5)).isoformat()}, now), "naive future")
        check(not core.dispatch_deferred({"dispatchAfter": "soon"}, now), "garbage read as a defer")
        try:
            core.dispatch_deferred({"dispatchAfter": "9999-12-31T23:59:59-12:00"}, now)
            core.dispatch_deferred({"dispatchAfter": "0001-01-01T00:00:00+14:00"}, now)
        except (OverflowError, ValueError) as err:
            fail(f"an out-of-range offset dispatchAfter raised: {err}")


def test_tick_survives_one_bad_item() -> None:
    """An item that makes its agent's check raise skips that agent; other projects still dispatch (0163)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        registry, config = make_projects(tmp, {"a": ({"maxAgents": 1}, 1, False), "b": ({"maxAgents": 1}, 1, False)}, 2)
        for name in ("a", "b"):
            (tmp / name / "proj" / ".ana" / "issues" / "0001-x.md").write_text(core.ana_items.dump(
                {"id": "0001", "title": name, "state": "ready", "assignee": "w0"}, "\n"))
        real = core.dispatch_deferred

        def flaky(meta, now=None):
            if meta.get("title") == "a":
                raise TypeError("can't compare offset-naive and offset-aware datetimes")
            return real(meta, now)

        state = core.empty_state()
        with patch.object(core, "dispatch_deferred", flaky):
            try:
                got = core.tick(config, state, registry, at(-1, "21:00"))
            except TypeError as err:
                fail(f"one bad item aborted the tick: {err}")
        decided = {d.agent: d for d in got}
        check(decided["b/w0"].action == "fire", f"project B was not dispatched: {got}")
        check(decided["a/w0"].action == "skip" and "TypeError" in decided["a/w0"].reason,
              f"project A's failure was not reported: {got}")


def test_ship_queue_is_ready_for_shipper() -> None:
    """With the templates' routing, the shipper waits on the ready items assigned to it; the worker on its own and
    unassigned ones; a ship-blocked item handed to Tiago waits for nobody."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        templates = HERE.parent / "agent-layer" / "templates" / "agents"

        def routing(name: str) -> dict:
            meta = core.ana_items.parse((templates / name / "agent.md").read_text())[0]
            check(not any(key in meta for key in core.REMOVED_KEYS), f"{name} template keeps old routing: {meta}")
            return {key: meta[key] for key in ("triggerAssigned", "takesUnassigned") if key in meta}
        root, registry, config = make_world(tmp, {"shipper": routing("shipper"), "worker": routing("worker"),
                                                  "reviewer": routing("reviewer")})
        issues = root / ".ana" / "issues"
        approved = {"state": "ready", "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "agent"}
        for number, meta in (
            ("0001", {**approved, "assignee": "shipper"}),
            ("0002", {"state": "ready", "assignee": "worker"}),
            ("0003", {"state": "ready"}),
            ("0004", {**approved, "assignee": "human", "shipBlocked": "tests failed", "inbox": "ib-1"}),
            ("0005", {"state": "ready", "reviewVerdict": "pass", "assignee": "human"}),
            ("0006", {"state": "ready", "assignee": "reviewer"}),
        ):
            (issues / f"{number}-x.md").write_text(core.ana_items.dump({"id": number, "title": "x", **meta}, "\n"))

        def waiting(name: str) -> list[str]:
            return sorted(core.item_id(p) for p in core.agent_waiting(core.find_agent(registry, "proj", name)))

        check(waiting("shipper") == ["0001"], f"shipper waits on: {waiting('shipper')}")
        check(waiting("reviewer") == ["0006"], f"reviewer waits on: {waiting('reviewer')}")
        check(waiting("worker") == ["0002", "0003"], f"worker waits on: {waiting('worker')}")


def test_answer_restores_ship_queue() -> None:
    """A shipper soft stop handed to Tiago comes back ready for the shipper, and its held fingerprint is dropped."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"triggerAssigned": "true"}})
        issues = root / ".ana" / "issues"
        answer = tmp / "answer.json"
        answer.write_text(json.dumps({"id": "ib-7", "answer": {"value": "committed", "via": "web"}}))
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"#!{sys.executable}\nprint(open({str(answer)!r}).read())\n")
        inbox.chmod(0o755)
        config["inbox"] = [str(inbox)]
        (issues / "0012-x.md").write_text(core.ana_items.dump({
            "id": "0012", "title": "x", "state": "ready", "assignee": "shipper", "handedBy": "reviewer",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "agent",
        }, "\n"))
        core.ana_items.hand_over(issues, "0012", "shipper", "human", inbox="ib-7",
                                 blocked_by="inbox ib-7 — which source")
        state = core.empty_state()
        state["lastItems"] = {"proj/shipper": "stale-fingerprint"}
        core.route_items(config, "proj", root, state=state)
        meta = core.ana_items.read(issues / "0012-x.md")
        check((meta["state"], meta.get("assignee")) == ("ready", "shipper"), f"answer did not restore the ship queue: {meta}")
        check("proj/shipper" not in state.get("lastItems", {}), f"lastItems not cleared: {state.get('lastItems')}")


def test_dispatch_after_clears_unchanged() -> None:
    """After dispatchAfter passes, shipper fires even if lastItems still holds the pre-due fingerprint."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {
            "triggerAssigned": "true",
            "engine": "claude", "model": "claude-sonnet-5-5",
        }})
        config["engines"]["claude"] = [str(tmp / "fake-engine")]
        issues = root / ".ana" / "issues"
        when = at(6, "10:00")  # Saturday → high intensity (capacity available)
        due = (when - timedelta(seconds=5)).isoformat(timespec="seconds")
        path = issues / "0001-a.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "a", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": due, "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        state = core.empty_state()
        # Fingerprint as if a prior run saw this same waiting set and stopped without shipping.
        state["lastItems"] = {"proj/shipper": core.items_fingerprint([path])}
        got = {d.agent: d for d in core.tick(config, state, registry, when)}
        check(got["proj/shipper"].action == "fire", f"due defer still held: {got['proj/shipper']}")


def test_dispatch_after_fires_once_when_due() -> None:
    """A due defer the run leaves behind does not refire every tick; only the failed-run retry does."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {
            "triggerAssigned": "true",
            "retries": "2",
        }})
        when = at(6, "10:00")  # Saturday → high intensity
        (root / ".ana" / "issues" / "0001-a.md").write_text(core.ana_items.dump({
            "id": "0001", "title": "a", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAfter": (when - timedelta(seconds=5)).isoformat(timespec="seconds"),
            "dispatchAttempts": "1", "dispatchDeferReason": "dirty",
        }, "\n"))
        state = core.empty_state()
        decide = lambda now: {d.agent: d for d in core.tick(config, state, registry, now, dry_run=True)}["proj/shipper"]
        check(core.tick(config, state, registry, when) and state["running"], "due defer did not fire")
        for _ in range(50):
            core.reap(state)
            if not state["running"]:
                break
            time.sleep(0.1)
        check(not state["running"], f"fake run did not finish: {state['running']}")

        # The run finished and left the item, past-due defer and all, as it found it: no refire.
        failures = state["failures"].pop("proj/shipper", None)
        d = decide(when + timedelta(minutes=1))
        check(d.action == "wait" and "unchanged" in d.reason, f"due defer refired after a finished run: {d}")

        # A failed run gets the normal backoff, not a refire every tick.
        check(failures is not None, "the fake run (no report) was not counted as failed")
        state["failures"]["proj/shipper"] = {"count": 1, "at": when.isoformat(timespec="seconds")}
        d = decide(when + timedelta(minutes=1))
        check(d.action == "wait" and "retry 1 of 2" in d.reason, f"failed run skipped its backoff: {d}")
        d = decide(when + timedelta(minutes=15))
        check(d.action == "fire" and d.reason.startswith("retry 1 of 2"), f"failed run was not retried: {d}")


def test_deferred_taken_item_released_without_handoff() -> None:
    """A taken item deferred and released by the run end: `handoffs` unchanged, no dispatch before the
    time, one dispatch after."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true", "takesUnassigned": "true"}})
        issues = root / ".ana" / "issues"
        (issues / "0001-x.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "x", "state": "ready", "assignee": "worker"}, "\n"))
        # The worker takes the item, then hits a busy claim and defers while it is in progress.
        core.ana_items.take(issues, "0001", "worker", "20261122-2100-worker")
        due = at(-1, "21:15").isoformat(timespec="seconds")
        core.ana_items.defer(issues, "0001", after=due, reason="main checkout busy")
        check(core.ana_items.read(issues / "0001-x.md")["state"] == "in-progress", "defer changed the taken state")

        run_dir = root / ".ana" / "runs" / "20261122-2100-worker"
        run_dir.mkdir(parents=True)
        (run_dir / "exit_code").write_text("0\n")
        (run_dir / "report.md").write_text("main checkout busy; deferred\n")
        core.save_json(run_dir / "meta.json", {})
        state = core.empty_state()
        state["running"] = [{"project": "proj", "agent": "worker", "runDir": str(run_dir), "pid": 1}]
        core.reap(state, config)

        meta = core.ana_items.read(issues / "0001-x.md")
        check((meta["state"], meta["assignee"], meta.get("handoffs"), meta.get("takenBy"))
              == ("ready", "worker", None, None), f"a deferred item was not released without a hand-over: {meta}")
        check(json.loads((run_dir / "meta.json").read_text()).get("itemsReset") == ["0001"],
              "the deferred release is not in the run record")
        # Before dispatchAfter it is not waiting (no dispatch); after, it is (one dispatch). Sunday night is
        # high intensity, so the only thing that can hold the worker is the deferral itself.
        check(core.waiting_items(root, "worker", now=at(-1, "21:00")) == [], "deferred item waited before its time")
        check([core.item_id(p) for p in core.waiting_items(root, "worker", now=at(-1, "21:16"))] == ["0001"],
              "deferred item did not return once due")
        got = actions(core.tick(config, state, registry, at(-1, "21:16"), dry_run=True))
        check(got.get("proj/worker") == "fire", f"the worker did not fire once the defer elapsed: {got}")


def test_item_project_cap() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "a": {"triggerAssigned": "true", "takesUnassigned": "true"}, "b": {"triggerAssigned": "true", "takesUnassigned": "true"}, "c": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "digest": {"triggerAssigned": "true", "takesUnassigned": "true", "essential": "true"},
        }, settings={"enabled": True, "maxAgents": 2})
        config["presets"] = {**config["presets"], "high": {"maxAgents": 5}}  # the project cap is the limit here
        (root / ".ana" / "issues" / "0001-x.md").write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready"}, "\n"))
        state = core.empty_state()
        got = actions(core.tick(config, state, registry, at(-1, "21:00")))
        fired = sorted(k for k, v in got.items() if v == "fire")
        check(fired == ["proj/a", "proj/b", "proj/digest"], f"project cap of 2 not respected: {got}")
        check(got.get("proj/c") == "wait", f"the third agent was not held: {got}")
        running = [r for r in state["running"] if not r.get("essential")]
        check(len(running) == 2, f"more than 2 non-essential runs in state: {state['running']}")
        # Still held on the next tick while both run.
        if all(core.pid_alive(r["pid"]) and not (Path(r["runDir"]) / "exit_code").exists() for r in running):
            check(actions(core.tick(config, state, registry, at(-1, "21:01"), dry_run=True)).get("proj/c") == "wait", "cap leaked")
        for _ in range(50):
            core.reap(state)
            if not state["running"]:
                break
            time.sleep(0.1)
        got = actions(core.tick(config, state, registry, at(-1, "21:02")))
        check(got.get("proj/c") == "fire", f"held agent did not fire once a slot freed: {got}")


def make_projects(tmp: Path, projects: dict[str, tuple[dict, int, bool]], slots: int) -> tuple[Path, dict]:
    """Projects in registry order, each `name: (autopilot settings, worker-like agents, has a ready item)`."""
    entries = []
    for name, (settings, agents, ready) in projects.items():
        root, _, config = make_world(tmp / name, {
            f"w{i}": {"triggerAssigned": "true", "takesUnassigned": "true"} for i in range(agents)
        }, settings={"enabled": True, **settings})
        if ready:
            (root / ".ana" / "issues" / "0001-x.md").write_text(
                core.ana_items.dump({"id": "0001", "title": "x", "state": "ready"}, "\n"))
        entries.append({"path": str(root), "name": name, "layout": "local", "appliedVersion": 1, "appliedAt": "2026-11-23"})
    registry = tmp / "registry.json"
    registry.write_text(json.dumps({"protocolVersion": 1, "projects": entries}))
    config["presets"] = {**config["presets"], "high": {"maxAgents": slots}}
    return registry, config


def fired_per_project(decisions) -> dict[str, int]:
    counts: dict[str, int] = {}
    for d in decisions:
        if d.action == "fire":
            project = d.agent.partition("/")[0]
            counts[project] = counts.get(project, 0) + 1
    return counts


def test_fair_slots() -> None:
    """Slots are shared across projects, not handed out in registry order (0085)."""
    contended = {"maxAgents": 3, "maxAgentsWhenContended": 2}
    one = {"maxAgents": 1}
    with tempfile.TemporaryDirectory() as t:
        # Four slots, three projects with work: A keeps to its contended cap of 2, B and C get one each.
        registry, config = make_projects(Path(t), {"a": (contended, 3, True), "b": (one, 2, True), "c": (one, 2, True)}, 4)
        got = core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"a": 2, "b": 1, "c": 1}, f"slots not shared 2/1/1: {got}")
        held = {d.agent: d.reason for d in got if d.action == "wait"}
        # B and C are at their own caps, so nobody else waits: the slot count is what holds A's third.
        check(held.get("a/w2") == "intensity high has no free agent slot", f"A's third agent: {held}")
        check(held.get("b/w1") == "project at its cap of 1", f"B's second agent: {held}")
    with tempfile.TemporaryDirectory() as t:
        # The same with only A waiting: A may use its full cap of 3.
        registry, config = make_projects(Path(t), {"a": (contended, 3, True), "b": (one, 2, False), "c": (one, 2, False)}, 4)
        got = core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"a": 3}, f"an uncontended A did not get 3: {got}")
    with tempfile.TemporaryDirectory() as t:
        # A waiting project that holds no slot goes before one that holds two, whatever the registry order.
        registry, config = make_projects(Path(t), {"a": (contended, 3, True), "b": (one, 2, True), "c": (one, 2, True)}, 4)
        state = core.empty_state()
        state["running"] = [{"project": "a", "agent": f"x{i}", "pid": 1, "runDir": t, "essential": False} for i in range(2)]
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"b": 1, "c": 1}, f"A took a slot while B or C waited: {got}")
        held = {d.agent: d.reason for d in got if d.action == "wait"}
        check(held.get("a/w0") == "intensity high has no free agent slot", f"A: {held}")
    with tempfile.TemporaryDirectory() as t:
        # Slots run out while B still waits: A's wait names its contended cap, B's the slot count.
        registry, config = make_projects(Path(t), {"a": (contended, 3, True), "b": ({"maxAgents": 3}, 3, True)}, 3)
        state = core.empty_state()
        state["running"] = [{"project": "a", "agent": f"x{i}", "pid": 1, "runDir": t, "essential": False} for i in range(2)]
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"b": 1}, f"B did not get the free slot: {got}")
        held = {d.agent: d.reason for d in got if d.action == "wait"}
        check(held.get("a/w0") == "project at its cap of 2 while other projects wait for a slot", f"A: {held}")
        check(held.get("b/w1") == "intensity high has no free agent slot", f"B: {held}")
    with tempfile.TemporaryDirectory() as t:
        # Two projects both at their contended cap and one slot left: it is not left idle.
        registry, config = make_projects(Path(t), {"a": (contended, 2, True), "b": (contended, 2, True)}, 5)
        state = core.empty_state()
        state["running"] = [{"project": p, "agent": f"x{i}", "pid": 1, "runDir": t, "essential": False}
                            for p in ("a", "b") for i in range(2)]
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        check(sum(fired_per_project(got).values()) == 1, f"the last slot was left idle or overused: {got}")
    with tempfile.TemporaryDirectory() as t:
        # One slot: the last project in registry order, which waited longest, goes before one that just ran.
        registry, config = make_projects(Path(t), {"a": (one, 1, True), "b": (one, 1, True), "c": (one, 1, True)}, 1)
        state = core.empty_state()
        state["projectFiredAt"] = {"a": at(-1, "20:59").isoformat(), "b": at(-1, "20:30").isoformat(),
                                   "c": at(-1, "09:00").isoformat()}
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"c": 1}, f"the longest-waiting project was not first: {got}")
        check({d.agent: d.reason for d in got}.get("a/w0") == "intensity high has no free agent slot", f"A: {got}")
        # No record yet: the time an item agent last fired stands in, so a project that never fired goes first.
        state["projectFiredAt"] = {}
        state["lastItemsAt"] = {"a/w0": at(-1, "20:59").isoformat(), "c/w0": at(-1, "20:00").isoformat()}
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        check(fired_per_project(got) == {"b": 1}, f"a project that never fired did not go first: {got}")
        # A real tick records when the project got its slot.
        got = core.tick(config, state, registry, at(-1, "21:01"))
        check(state.get("projectFiredAt", {}).get("b") == at(-1, "21:01").isoformat(),
              f"projectFiredAt not recorded: {state.get('projectFiredAt')}")
        for _ in range(50):
            core.reap(state)
            if not state["running"]:
                break
            time.sleep(0.1)


def test_busy_claim_retries() -> None:
    """A run whose claim found the checkout busy (dev-env 2 or 3) is retried with a growing wait even though
    its items did not change, without counting as a failure; a run that got its claim clears it."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"triggerAssigned": "true", "devEnv": "true"}})
        config["busyRetryMinutes"] = 10
        item = root / ".ana" / "issues" / "0001-x.md"
        item.write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready", "assignee": "shipper"}, "\n"))
        state = core.empty_state()
        state["lastItems"] = {"proj/shipper": core.items_fingerprint([item])}

        def end_run(claims: list, ended: datetime) -> None:
            run_dir = tmp / f"run-{len(list(tmp.glob('run-*')))}"
            run_dir.mkdir()
            (run_dir / "exit_code").write_text("0\n")
            (run_dir / "report.md").write_text("main was busy\n")
            core.save_json(run_dir / "claims.json", claims)
            core.save_json(run_dir / "meta.json", {"ended": ended.isoformat(timespec="seconds")})
            state["running"] = [{"project": "proj", "agent": "shipper", "runDir": str(run_dir), "pid": 1, "sessionId": "s"}]
            core.reap(state, {})

        def decide(when: datetime) -> core.Decision:
            real, core.dispatch = core.dispatch, lambda *a, **k: {}
            try:
                return core.tick(config, state, registry, when)[0]
            finally:
                core.dispatch = real

        busy = [{"dir": "/x/main", "busy": 2}]
        end_run(busy, at(-1, "21:00"))
        check("proj/shipper" not in state.get("failures", {}), "a busy checkout counted as a failure")
        d = decide(at(-1, "21:05"))
        check(d.action == "wait" and "busy" in d.reason and "21:10" in d.reason, f"busy retry not scheduled: {d}")
        d = decide(at(-1, "21:10"))
        check(d.action == "fire" and "busy" in d.reason, f"busy retry did not fire: {d}")
        end_run(busy, at(-1, "21:11"))
        d = decide(at(-1, "21:25"))
        check(d.action == "wait" and "21:31" in d.reason, f"second busy retry did not wait twice as long: {d}")
        # It got the checkout this time: no more busy retries.
        end_run([{"dir": "/x/main", "busy": 2}, {"dir": "/x/main", "ref": "refs/heads/master", "released": True}], at(-1, "21:40"))
        check("proj/shipper" not in state.get("busy", {}), "a run that got its claim is still marked busy")
        d = decide(at(-1, "23:00"))
        check(d.action == "wait" and "unchanged" in d.reason, f"retried after a run that got its claim: {d}")


def test_item_retries() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true", "takesUnassigned": "true", "retries": "2"}})
        config["retryAfterMinutes"] = 10
        item = root / ".ana" / "issues" / "0001-x.md"
        item.write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready"}, "\n"))
        state = core.empty_state()
        state["lastItems"] = {"proj/worker": core.items_fingerprint([item])}

        def end_run(code: str, ended: datetime) -> None:
            run_dir = tmp / f"run-{len(list(tmp.glob('run-*')))}"
            run_dir.mkdir()
            (run_dir / "exit_code").write_text(code + "\n")
            if code == "0":
                (run_dir / "report.md").write_text("done\n")
            core.save_json(run_dir / "meta.json", {"ended": ended.isoformat(timespec="seconds")})
            state["running"] = [{"project": "proj", "agent": "worker", "runDir": str(run_dir), "pid": 1}]
            core.reap(state)

        def decide(when: datetime) -> core.Decision:
            # A real tick, so what it saw is recorded, with dispatch stubbed so nothing launches.
            real, core.dispatch = core.dispatch, lambda *a, **k: {}
            try:
                return core.tick(config, state, registry, when)[0]
            finally:
                core.dispatch = real

        end_run("1", at(-1, "21:00"))
        check(state["failures"]["proj/worker"]["count"] == 1, f"failure not counted: {state.get('failures')}")
        d = decide(at(-1, "21:05"))
        check(d.action == "wait" and "retry 1 of 2 at 21:10" in d.reason, f"retried before its delay: {d}")
        d = decide(at(-1, "21:10"))
        check(d.action == "fire" and d.reason.startswith("retry 1 of 2"), f"did not retry a failed run: {d}")
        end_run("1", at(-1, "21:15"))
        d = decide(at(-1, "21:30"))
        check(d.action == "wait" and "at 21:35" in d.reason, f"second retry did not wait twice as long: {d}")
        end_run("1", at(-1, "21:40"))
        d = decide(at(-1, "23:59"))
        check(d.action == "wait" and d.reason.startswith("gave up after 3"), f"kept retrying past its limit: {d}")

        # The item changes: new work, a fresh count.
        item.write_text(item.read_text().replace("\n\n", "\nclarified\n"))
        check(decide(at(-1, "23:59")).action == "fire", "an edited item did not fire after giving up")
        check("proj/worker" not in state["failures"], "new work did not start a fresh count")
        # A retry that finishes clears the count.
        end_run("1", at(0, "00:00"))
        check(decide(at(0, "00:10")).reason.startswith("retry 1 of 2"), "did not retry after a fresh count")
        end_run("0", at(0, "00:20"))
        check("proj/worker" not in state["failures"], "a finished run did not clear the failures")
        check(decide(at(0, "00:30")).reason.endswith("unchanged since its last run"), "retried after a finished run")


def test_preamble() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"allowedTools": "Read, Bash(agt inbox get:*)", "triggerSchedule": "0 * * * *"},
                                                   "bare": {}, "other": {"engine": "codex"}})
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        (root / ".ana" / "mistakes.json").write_text(json.dumps({"mistakes": [
            {"slug": "x", "count": 4, "text": "Forgot to regenerate the index.", "scope": "project"}]}))
        worker = core.find_agent(registry, "proj", "worker")
        text = core.run_context(worker, tmp / "run")
        check("Never push" not in text and ".claude/rules/ana.md" in text, "a Claude run was not pointed at its boundaries in the rules file")
        check("regenerate the index" not in text and ".ana/mistakes.json" in text, "mistakes pasted instead of pointed to")
        check("$" not in text.replace("$(", ""), f"an unfilled placeholder: {text}")
        check(str(tmp / "run" / "report.md") in text and "--script autopilot" in text, "report path or ask rule missing")
        check("two-line gist" in text and "the outcome" in text and "what Tiago needs to do" in text and "Nothing for you." in text,
              "preamble does not ask for the outcome and needs-you lines")
        check("--agent worker" in text and "--item <id>" in text and "agt inbox post" in text,
              "unattended preamble lacks inbox attribution")
        check("never with `--engine` or `--session-id`" in text, "unattended inbox routing guard missing")
        check("the decision is the comment" in text and "write the comment" in text, "an Other answer is not read as the comment")
        check("- Never push." in core.run_context(core.find_agent(registry, "proj", "other"), tmp / "run"), "boundaries not pasted for an engine that cannot import")
        check("hands work in through the item" in text and "No pull request is opened" in text and "wrong" not in text,
              "a project without reviewMode was not handed in through the item")
        check("hands work in through the item" in subagents.instructions(worker, False), "the chat preamble lacks the handoff")
        check("`reviewMode`" in text and "handoffMode" not in text, "preamble still named handoffMode")
        settings = root / ".ana" / "settings.json"
        base = json.loads(settings.read_text())
        settings.write_text(json.dumps({**base, "reviewMode": "pull-request"}))
        pr = core.run_context(worker, tmp / "run")
        check("hands work in as a pull request" in pr and "through the item" not in pr, "reviewMode pull-request was not read")
        check("hands work in as a pull request" in subagents.instructions(worker, False), "the chat preamble ignored reviewMode")
        settings.write_text(json.dumps({**base, "reviewMode": "PR"}))
        odd = core.run_context(worker, tmp / "run")
        check("through the item" in odd and "'PR' is not one of issue, pull-request" in odd, "an unknown reviewMode was not issue and reported")
        settings.write_text(json.dumps(base))
        cmd = core.build_command(config, worker, "sid", tmp / "run")
        check("--allowedTools" not in cmd, f"Claude still got a positive allow-list: {cmd}")
        check("--disallowedTools" in cmd, f"Claude lost the definition deny list: {cmd}")
        # An unattended `claude -p` approves nothing by default: without this every Bash call was refused.
        check("--permission-mode" in cmd and cmd[cmd.index("--permission-mode") + 1] == "bypassPermissions",
              f"dispatched Claude run would have its tools refused: {cmd}")
        bare = core.build_command(config, core.find_agent(registry, "proj", "bare"), "sid", tmp / "run")
        check("--allowedTools" not in bare and "--disallowedTools" in bare, f"bare Claude argv wrong: {bare}")

        # No Claude run starts while CLAUDE.local.md does not import the boundaries.
        state = core.empty_state()
        state["lastFired"] = {"proj/worker": at(-1, "20:00").isoformat()}
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        held = [d for d in got if d.agent == "proj/worker"]
        check(held and held[0].action == "fire", f"the boundaries were not written in before dispatch: {got}")
        check("- Never push." in (root / core.RULES).read_text(), "the rules file does not carry the boundaries")
        # If the rules file cannot be written, no Claude run starts.
        (root / core.RULES).unlink()
        (root / core.RULES).mkdir()
        got = core.tick(config, state, registry, at(-1, "21:00"), dry_run=True)
        held = [d for d in got if d.agent == "proj/worker"]
        check(held and held[0].action == "skip" and core.RULES in held[0].reason, f"dispatched without the boundaries: {got}")
        try:
            core.dispatch(config, state, worker, datetime.now(), "manual", dry_run=False)
        except core.AutopilotError as err:
            check(core.RULES in err.message, f"wrong refusal: {err.message}")
        else:
            fail("a manual run started without the boundaries")
        (root / core.RULES).rmdir()
        (root / ".ana" / "boundaries.md").unlink()
        check("written no boundaries yet" in core.run_context(core.find_agent(registry, "proj", "bare"), tmp / "run"), "missing boundaries not said")


def test_child_repo_links() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {
            "worker": {
                "description": "Does ready items",
                "fallbacks": "cursor/auto, codex/gpt-6.2-sol, agy/gemini-4-hydrogen-high, dsh/deepseek-v4-pro",
            },
            "shipper": {},
        })
        backend = root / "local-backend" / "backend"
        for repo in (root / "repo", backend):
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
        worktree = root / "repo-wt" / "0001-x"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: /elsewhere\n")  # a worktree, not a repo
        deps = root / "node_modules" / "pkg"
        deps.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(deps)], check=True)
        own = backend / ".claude" / "agents" / "shipper.md"
        own.parent.mkdir(parents=True)
        own.write_text("---\nname: shipper\n---\nthe repo's own\n")

        check(sorted(p.relative_to(root).as_posix() for p in subagents.child_repos(root)) == ["local-backend/backend", "repo"],
              f"child repos wrong: {subagents.child_repos(root)}")
        changes = subagents.sync("proj", root)
        link = root / "repo" / ".claude" / "agents" / "worker.md"
        check(link.is_symlink() and os.readlink(link) == "../../../.claude/agents/worker.md" and link.read_text() == (root / ".claude" / "agents" / "worker.md").read_text(),
              f"child link wrong: {changes}")
        check((backend / ".codex" / "agents" / "worker.toml").is_symlink(), "codex subagent not linked into a nested child repo")
        check((backend / ".agents" / "agents" / "worker" / "agent.md").is_symlink(), "antigravity agent not linked into a nested child repo")
        check((root / "repo" / ".dsh" / "skills" / "worker" / "SKILL.md").is_symlink(), "dsh skill not linked into a child repo")
        check((root / "repo" / ".cursor" / "agents" / "worker.md").is_symlink(), "cursor agent not linked into a child repo")
        check((root / "repo" / ".claude" / "skills" / "worker" / "SKILL.md").is_symlink(), "slash skill not linked into a child repo")
        check((root / "repo" / ".cursor" / "skills" / "worker" / "SKILL.md").is_symlink(), "cursor slash skill not linked into a child repo")
        check(own.read_text().endswith("the repo's own\n") and not own.is_symlink(), "the child repo's own subagent was replaced")
        check(not (worktree / ".claude").exists() and not (deps / ".claude").exists(), "linked into a worktree or a dependency")
        exclude = (root / "repo" / ".git" / "info" / "exclude").read_text().splitlines()
        check("/.claude/agents/worker.md" in exclude and "/.cursor/agents/worker.md" in exclude
              and "/.agents/agents/worker/agent.md" in exclude
              and "/.claude/skills/worker/SKILL.md" in exclude
              and "/.cursor/skills/worker/SKILL.md" in exclude
              and "/.dsh/skills/worker/SKILL.md" in exclude, f"child link not kept out of git: {exclude}")
        check(subagents.sync("proj", root) == [f"kept {own} (the repo's own; rename the agent or that subagent)"], "second sync was not a no-op")
        # A deleted agent's links go with it.
        core.agent_file(root, "worker").unlink()
        subagents.sync("proj", root)
        check(not link.is_symlink() and not (backend / ".codex" / "agents" / "worker.toml").is_symlink()
              and not (backend / ".cursor" / "agents" / "worker.md").exists()
              and not (backend / ".agents" / "agents" / "worker" / "agent.md").exists()
              and not (root / "repo" / ".dsh" / "skills" / "worker" / "SKILL.md").exists()
              and not (root / "repo" / ".claude" / "skills" / "worker" / "SKILL.md").exists(),
              "a deleted agent's links were left")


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
        agent = next(a for a in core.load_agents("proj", root) if a.name == "worker")
        check(any("engine/model" in p for p in agent.problems), f"a bare entry was accepted: {agent.problems}")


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


def test_dispatch_uses_fallback() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "triggerAssigned": "true", "takesUnassigned": "true", "engine": "claude", "model": "claude-opus-5-5",
            "fallbacks": "deepseek/deepseek-flash",
        }})
        (root / ".ana" / "issues" / "0001-one.md").write_text(
            "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 \u2014 One\n")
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
        config["engines"]["deepseek"] = [config["engines"]["claude"][0], "-p", "--output-format", "json"]
        state = core.empty_state()
        got = core.tick(config, state, registry, at(0, "21:00"), dry_run=False)
        fires = [d for d in got if d.agent == "proj/worker" and d.action == "fire"]
        check(len(fires) == 1 and "deepseek/deepseek-flash" in fires[0].reason, f"did not fire the fallback: {got}")
        run_dir = Path(state["running"][0]["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        meta = json.loads((run_dir / "meta.json").read_text())
        out = json.loads((run_dir / "output.json").read_text())
        check(meta["engine"] == "deepseek" and meta["model"] == "deepseek-flash", f"meta kept the primary: {meta}")
        check("--model deepseek-flash" in out["args"] and "--session-id" in out["args"], f"argv wrong: {out['args']}")
        text = (root / ".ana" / "agents" / "worker" / "agent.md").read_text()
        check("model: claude-opus-5-5" in text, "the agent file was rewritten")


def test_codex_fallback_pastes_boundaries() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5",
            "fallbacks": "cursor/auto",
        }})
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        config["engines"]["cursor"] = [config["engines"]["claude"][0]]
        agent = core.find_agent(registry, "proj", "worker")
        state = core.empty_state()
        core.dispatch(config, state, agent, at(0, "21:00"), "manual", dry_run=False, choice=("cursor", "auto"))
        prompt = (Path(state["running"][0]["runDir"]) / "prompt.md").read_text()
        check("- Never push." in prompt, "a non-Claude fallback was not given the boundaries")
        check("already in your instructions" not in prompt, "a non-Claude fallback was told Claude had loaded the boundaries")

        earlier = root / ".ana" / "runs" / "20261123-200000-worker"
        earlier.mkdir()
        (earlier / "meta.json").write_text(json.dumps({
            "agent": "worker", "sessionId": "claude-session", "engine": "claude", "model": "claude-opus-5-5",
        }))
        (earlier / "exit_code").write_text("0\n")
        code, answer, _ = core.ask(config, agent, "why this order?", datetime.now())
        out = json.loads(answer)
        check(code == 0 and "--resume claude-session" in out["args"] and "--append-system-prompt" in out["args"],
              f"ask resumed the Codex thread: {out.get('args')}")


def test_boundaries_sections_in_preambles() -> None:
    """A boundaries file with sections: a dispatched run is told it is unattended and gets the general ones too; a chat subagent is
    told whom each binds and how to tell."""
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        (root / ".ana").mkdir()
        (root / ".ana" / "boundaries.md").write_text(
            "# Boundaries\n\n## Every session\n\n- Never read secrets.\n\n## Unattended runs\n\n- Never push.\n")
        run = core.boundaries_section(root, paste=True)
        check("You are an unattended run" in run and "- Never push." in run, f"run preamble: {run}")
        check(core.ana_rules.general_text() in run and run.index("Force-push") < run.index("- Never push."),
              f"a run on a pasted engine lacks the general boundaries, or has them after the project's: {run}")
        chat = core.boundaries_section(root, paste=False, unattended=False)
        check("You are an unattended run" not in chat and "ANA_RUN_DIR" in chat, f"chat preamble: {chat}")
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        old = core.boundaries_section(root, paste=True)
        check(core.ana_rules.NO_SECTIONS in old and "- Never push." in old, f"pre-split file not said to bind every session: {old}")
        (root / ".ana" / "boundaries.md").unlink()
        none = core.boundaries_section(root, paste=True)
        check(core.ana_rules.general_text() in none and "<boundaries>" not in none, f"a project without boundaries lacks the general ones: {none}")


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
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {}, "other": {"engine": "codex"}})
        compass = root / ".ana" / "compass.md"
        compass.write_text("# Compass\n\n## Mission\n\nObra sem retrabalho, ação já.\n")
        claude_agent = core.find_agent(registry, "proj", "worker")
        codex_agent = core.find_agent(registry, "proj", "other")
        codex_run = core.run_context(codex_agent, tmp / "run", engine="codex")
        check("<compass>" in codex_run and "ação já." in codex_run, f"a Codex run lacks the pasted compass: {codex_run}")
        claude_run = core.run_context(claude_agent, tmp / "run")
        section = claude_run[claude_run.index("## Compass"):]
        section = section[:section.index("\n## ", 1)]
        check(".claude/rules/ana.md" in section and "<compass>" not in claude_run, f"a Claude run's compass section: {section}")
        check("<compass>" in subagents.instructions(claude_agent, paste_boundaries=True), "a pasted chat preamble lacks the compass")
        check("<compass>" not in subagents.instructions(claude_agent, paste_boundaries=False), "a Claude chat preamble pasted the compass")
        compass.unlink()
        for text in (core.run_context(codex_agent, tmp / "run", engine="codex"), subagents.instructions(claude_agent, paste_boundaries=True)):
            check("## Compass" not in text and "\n\n\n" not in text, f"a preamble without a compass kept a gap or section: {text}")


def test_compass_refreshed_before_a_claude_run() -> None:
    """A Claude run is told the compass and the general boundaries are in its rules file, so the file is
    brought up to date first, whether or not the project wrote boundaries of its own (0173, 0242)."""
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        (root / ".ana").mkdir()
        check(core.boundaries_in_instructions(root) and core.ana_rules.general_text() in (root / core.RULES).read_text(),
              "a project with neither compass nor boundaries starts a run without the general boundaries")
        compass = root / ".ana" / "compass.md"
        compass.write_text("# Compass\n\nOld focus.\n")
        core.ana_rules.ensure(root)
        compass.write_text("# Compass\n\nNew focus, ação já.\n")
        check(core.boundaries_in_instructions(root), "a compass held a run")
        rules = (root / core.RULES).read_text()
        check("New focus, ação já." in rules and "Old focus." not in rules, f"the rules file kept the old compass: {rules}")


def _auth_world(tmp: Path, output: str) -> tuple[dict, dict, Path, Path]:
    """A worker on deepseek/deepseek-flash with a claude fallback, whose deepseek run prints `output` and exits 1."""
    root, registry, config = make_world(tmp, {"worker": {
        "triggerAssigned": "true", "takesUnassigned": "true", "engine": "deepseek", "model": "deepseek-flash",
        "fallbacks": "claude/claude-opus-5-5",
    }})
    (root / ".ana" / "issues" / "0001-one.md").write_text(
        "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 \u2014 One\n")
    script = tmp / "budget"
    script.write_text("#!" + sys.executable + "\nprint('available')\n")
    script.chmod(0o755)
    config["budget"] = [str(script)]
    deepseek = tmp / "fake-deepseek"
    deepseek.write_text(
        "#!" + sys.executable + "\n"
        "import sys\n"
        "sys.stdin.read()\n"
        f"sys.stdout.write({output!r})\n"
        "raise SystemExit(1)\n"
    )
    deepseek.chmod(0o755)
    config["engines"]["deepseek"] = [str(deepseek), "-p", "--output-format", "json"]
    state = core.empty_state()
    core.tick(config, state, registry, at(0, "21:00"), dry_run=False)
    check(len(state["running"]) == 1, f"the deepseek run did not launch: {state}")
    run_dir = Path(state["running"][0]["runDir"])
    check(json.loads((run_dir / "meta.json").read_text()).get("engine") == "deepseek", "first launch was not deepseek")
    for _ in range(50):
        if (run_dir / "exit_code").is_file():
            break
        time.sleep(0.1)
    core.reap(state, config)
    return config, state, registry, run_dir


def test_auth_failure_holds_the_pair() -> None:
    """A run whose engine refused its credentials holds that pair for the agent for an hour (ana 0178)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        output = json.dumps({"type": "result", "is_error": True, "api_error_status": 401,
                             "api_error_type": "authentication_error", "terminal_reason": "api_error",
                             "result": "Failed to authenticate. API Error: 401"})
        config, state, registry, run_dir = _auth_world(tmp, output)
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("limit") == "auth", f"run record did not say auth: {meta}")
        mark = state.get("exhausted", {}).get("proj/worker", {}).get("deepseek/deepseek-flash")
        check(mark is not None, f"no hold on the pair: {state.get('exhausted')}")
        ended = datetime.fromisoformat(meta["ended"])
        check(datetime.fromisoformat(mark["until"]) == ended + timedelta(hours=1), f"hold not one hour: {mark} ended {ended}")
        check(state.get("failures", {}).get("proj/worker") is None, f"an auth failure counted as a retry: {state.get('failures')}")
        worker = core.find_agent(registry, "proj", "worker")
        choice, reason = core.choose_launch(config, state, worker, {}, ended + timedelta(minutes=5))
        check(choice == ("claude", "claude-opus-5-5"), f"the next fallback was not chosen: {choice} {reason}")
        check("deepseek/deepseek-flash out until" in reason, f"reason does not name the hold: {reason}")

        # The hold length comes from authHoldMinutes.
        state["exhausted"] = {}
        meta.pop("ended", None)
        state["running"] = [{"project": "proj", "agent": "worker", "runDir": str(run_dir), "pid": 999999}]
        (run_dir / "meta.json").write_text(json.dumps(meta))
        core.reap(state, {**config, "authHoldMinutes": 15})
        meta = json.loads((run_dir / "meta.json").read_text())
        mark = state["exhausted"]["proj/worker"]["deepseek/deepseek-flash"]
        check(datetime.fromisoformat(mark["until"]) == datetime.fromisoformat(meta["ended"]) + timedelta(minutes=15),
              f"authHoldMinutes ignored: {mark}")

    # api_error_type alone is enough, and stream-json's result line counts too.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        lines = "\n".join([json.dumps({"type": "system", "subtype": "init"}),
                           json.dumps({"type": "result", "is_error": True, "api_error_type": "authentication_error"})])
        _config, state, _registry, run_dir = _auth_world(tmp, lines + "\n")
        check(json.loads((run_dir / "meta.json").read_text()).get("limit") == "auth", "stream-json auth error missed")
        check("deepseek/deepseek-flash" in state.get("exhausted", {}).get("proj/worker", {}), "stream-json auth error not held")


def test_non_auth_failure_is_an_ordinary_retry() -> None:
    """A failed run without Claude Code's own auth error counts as one failure and sets no hold (ana 0178)."""
    cases = {
        "plain error": json.dumps({"type": "result", "is_error": True, "result": "something broke"}),
        "not json": "Failed to authenticate. API Error: 401 Authentication Fails\n",
        "no output": "",
        # A 401 a tool got is nested in a message, not Claude Code's own result.
        "tool 401": "\n".join([
            json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "api_error_status": 401,
                                                                 "content": "WebFetch: 401 Unauthorized"}]}}),
            json.dumps({"type": "result", "is_error": True, "result": "gave up"}),
        ]) + "\n",
    }
    for name, output in cases.items():
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            _config, state, _registry, run_dir = _auth_world(tmp, output)
            meta = json.loads((run_dir / "meta.json").read_text())
            check(state.get("failures", {}).get("proj/worker", {}).get("count") == 1,
                  f"{name}: not one ordinary failure: {state.get('failures')}")
            check(not state.get("exhausted", {}).get("proj/worker"), f"{name}: a hold was set: {state.get('exhausted')}")
            check("limit" not in meta, f"{name}: meta has a limit: {meta}")


def test_window_failure_tries_the_next_model() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "triggerAssigned": "true", "takesUnassigned": "true", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-sonnet-5-5",
        }})
        (root / ".ana" / "issues" / "0001-one.md").write_text(
            "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 \u2014 One\n")
        script = tmp / "budget"
        script.write_text("#!" + sys.executable + "\nprint('available')\n")
        script.chmod(0o755)
        config["budget"] = [str(script)]
        engine = Path(config["engines"]["claude"][0])
        engine.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "sys.stdin.read()\n"
            "sys.stderr.write('rate limit reached\n')\n"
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

    # A prompt that is too long is an ordinary retry of the same model, not a switch.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "triggerAssigned": "true", "takesUnassigned": "true", "model": "claude-opus-5-5",
            "fallbacks": "claude/claude-sonnet-5-5",
        }})
        (root / ".ana" / "issues" / "0001-one.md").write_text(
            "---\nid: \"0001\"\ntitle: One\nstate: ready\npriority: \"1\"\n---\n\n# 0001 \u2014 One\n")
        script = tmp / "budget"
        script.write_text("#!" + sys.executable + "\nprint('available')\n")
        script.chmod(0o755)
        config["budget"] = [str(script)]
        engine = Path(config["engines"]["claude"][0])
        engine.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "sys.stdin.read()\n"
            "sys.stderr.write('prompt is too long\n')\n"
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
        got = core.tick(config, state, registry, at(0, "21:05"), dry_run=False)
        check(state.get("failures", {}).get("proj/worker", {}).get("count") == 1, f"too-long was not one failure: {state.get('failures')}")
        check(not any(d.action == "fire" for d in got), f"too-long switched models: {got}")
        check(len(state.get("running", [])) == 0, f"a second run was dispatched: {state.get('running')}")


def test_exhausted_mark() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"worker": {
            "triggerAssigned": "true", "takesUnassigned": "true", "model": "claude-opus-5-5",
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

        # A clock that has passed is not a budget read. unknown keeps the mark and does not relaunch.
        state["exhausted"] = {"proj/worker": {"claude/claude-opus-5-5": {
            "at": at(0, "21:00").isoformat(), "until": at(0, "21:30").isoformat(), "sawUnavailable": False,
        }}}
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "key = a[a.index('--model')+1]\n"
            "print('unknown' if 'opus' in key else 'available')\n"
        )
        script.chmod(0o755)
        choice, reason = core.choose_launch(config, state, agent, {}, later)
        check(choice == ("claude", "claude-sonnet-5-5"), f"unknown after the hold relaunched the spent model: {choice} {reason}")
        check("claude/claude-opus-5-5" in state.get("exhausted", {}).get("proj/worker", {}),
              f"an unread model was cleared: {state.get('exhausted')}")
        check("waiting on availability" in reason, f"reason hid the missing read: {reason}")


def test_try_again_reset() -> None:
    now = datetime(2026, 11, 27, 16, 17, 15)
    text = "You've hit your usage limit. try again at Nov 28th, 2026 10:57 AM."
    got = core.reset_from(text, now)
    check(got == datetime(2026, 11, 28, 10, 57), f"codex retry time not read: {got}")
    check(core.reset_from("resets Nov 28 at 10:57am", now) == datetime(2026, 11, 28, 10, 57),
          "the older resets phrase broke")


def test_antigravity_and_dsh_engines() -> None:
    """Antigravity takes the prompt as an argument of --print; DeepSeek Harness reads it on stdin and
    takes its model from a profile patch. Both record the session id their engine assigned."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        home = tmp / "home"
        hooks = home / ".gemini" / "config" / "plugins" / "agent-guard" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text(json.dumps({"agent-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": [
            {"type": "command", "command": str(core.PLUGINS_DIR / "agy" / "agent-guard-agy"), "timeout": 10}]}]}}))
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        agy = tmp / "fake-agy"
        agy.write_text("#!" + sys.executable + "\n"
                       "import json\n"
                       "print(json.dumps({'conversation_id': 'conv-1', 'status': 'SUCCESS', 'response': 'OK-AGY',\n"
                       "                  'num_turns': 1, 'duration_seconds': 1.5,\n"
                       "                  'usage': {'input_tokens': 10, 'output_tokens': 2}}))\n")
        agy.chmod(0o755)
        dsh = tmp / "fake-dsh"
        dsh.write_text("#!" + sys.executable + "\n"
                       "import json, sys\n"
                       "if '--dump-config' in sys.argv:\n"
                       "    print(\"- id: agent-default-model\")\n"
                       "    print(\"  name: '@deepseek-ai/dsh-agent-default-model'\")\n"
                       "    print(\"  config:\")\n"
                       "    print(\"    provider: deepseek-official\")\n"
                       "    print(\"    model: deepseek-flash\")\n"
                       "    sys.exit(0)\n"
                       "sys.stdin.read()\n"
                       "print(json.dumps({'type': 'session', 'sessionId': 'session-1', 'cwd': '/tmp'}))\n"
                       "print(json.dumps({'type': 'status', 'phase': 'step_end', 'usage': {'inputTokens': 100, 'outputTokens': 5}}))\n"
                       "print(json.dumps({'type': 'status', 'phase': 'turn_end', 'reason': {'kind': 'completed'}}))\n"
                       "print(json.dumps({'type': 'final', 'sessionId': 'session-1', 'text': 'OK-DSH'}))\n")
        dsh.chmod(0o755)
        root, registry, config = make_world(tmp, {"worker": {"engine": "agy", "model": "gemini-4-hydrogen-low",
                                                             "fallbacks": "antigravity/gemini-4-hydrogen-high",
                                                             "_prompt": "do the work"}},
                                             settings={"enabled": True, "maxAgents": 1, "engines": ["agy", "dsh"]})
        config["engines"]["agy"] = [str(agy)]
        config["engines"]["dsh"] = [str(dsh)]
        core._DSH_ROUTE.clear()
        agent = core.find_agent(registry, "proj", "worker")
        check(core.agent_candidates(agent) == [("agy", "gemini-4-hydrogen-low"), ("agy", "gemini-4-hydrogen-high")],
              f"engine alias not normalized: {core.agent_candidates(agent)}")

        cmd = core.build_command(config, agent, "sid", tmp / "run", choice=("agy", "gemini-4-hydrogen-low"))
        check(cmd[0] == str(agy) and cmd[-1] == "--print" and "--output-format" in cmd,
              f"antigravity is not a scripted run: {cmd}")
        check("--model" in cmd and cmd[cmd.index("--model") + 1] == "gemini-4-hydrogen-low", f"agy model wrong: {cmd}")
        check("--dangerously-skip-permissions" in cmd and "--append-system-prompt" not in cmd,
              f"antigravity flags wrong: {cmd}")

        state = core.empty_state()
        run = core.dispatch(config, state, agent, datetime.now(), "manual test", dry_run=False,
                            choice=("agy", "gemini-4-hydrogen-low"))
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        check((run_dir / "prompt.md").read_text().startswith("# You are an ana agent"), "agy prompt lost the preamble")
        check(core.engine_result(run_dir) == "OK-AGY", f"agy result not read: {core.engine_result(run_dir)}")
        usage = core.run_usage(run_dir)
        check(usage and usage["inputTokens"] == 10 and usage["durationMs"] == 1500, f"agy usage wrong: {usage}")
        check(core.engine_session_id(run_dir, "agy") == "conv-1", "agy conversation id not read")

        # DeepSeek Harness: the model is pinned with a profile patch on the profile's own provider.
        cmd = core.build_command(config, agent, "sid", tmp / "dsh-run", choice=("dsh", "deepseek-v4-pro"))
        check(cmd[:3] == [str(dsh), "--profile", "headless"] and cmd[-1] == "-", f"dsh command wrong: {cmd}")
        patches = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--patch"]
        check(any(p.endswith("model.yml") for p in patches), f"dsh model not pinned: {cmd}")
        check(any(p.endswith("agent-guard.yml") for p in patches), f"dsh guard wiring not passed: {cmd}")
        check("--json" in cmd and cmd[cmd.index("--permission-mode") + 1] == "danger-full-access"
              and cmd[cmd.index("--approval-policy") + 1] == "never", f"dsh permissions wrong: {cmd}")

        run = core.dispatch(config, state, agent, datetime.now() + timedelta(seconds=2), "manual test", dry_run=False,
                            choice=("dsh", "deepseek-v4-pro"))
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        patch = (run_dir / "model.yml").read_text()
        check("provider: deepseek-official" in patch and "model: deepseek-v4-pro" in patch, f"dsh patch wrong: {patch}")
        check(core.engine_result(run_dir) == "OK-DSH", f"dsh result not read: {core.engine_result(run_dir)}")
        usage = core.run_usage(run_dir)
        check(usage and usage["inputTokens"] == 100 and usage["turns"] == 1, f"dsh usage wrong: {usage}")
        check(core.engine_session_id(run_dir, "dsh") == "session-1", "dsh session id not read")
        meta = core.load_json(run_dir / "meta.json", {})
        core.note_agents_window(meta, {"runDir": str(run_dir), "sessionId": meta.get("sessionId")})
        check(meta.get("engineSessionId") == "session-1", f"dsh session id not recorded: {meta}")
        check((run_dir / "agent-guard.yml").is_file(), "dsh guard patch was not written before launch")
        core._DSH_ROUTE.clear()
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home

def test_cursor_codex_guard_wiring() -> None:
    """Cursor launches carry the guard plugin; missing wiring and an unguarded codex are skipped or refused."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "cursor-worker": {"engine": "cursor", "model": "auto", "fallbacks": "claude/claude-opus-5-5"},
            "codex-worker": {"engine": "codex", "model": "gpt-6.2-sol", "fallbacks": "claude/claude-opus-5-5"},
            "claude-worker": {"engine": "claude", "model": "claude-opus-5-5"},
            "deepseek-worker": {"engine": "deepseek", "model": "deepseek-flash"},
        }, settings={"enabled": True, "maxAgents": 1, "engines": ["cursor", "codex", "claude"]})
        marker = tmp / "invoked"
        fake = tmp / "fake-guard-engine"
        fake.write_text("#!" + sys.executable + "\n"
                        "import json, os, sys\n"
                        "open(" + repr(str(marker)) + ", 'w').write(json.dumps(sys.argv[1:]))\n"
                        "print(json.dumps({'type': 'result', 'result': 'OK', 'is_error': False}))\n")
        fake.chmod(0o755)
        config["engines"]["cursor"] = [str(fake)]
        config["engines"]["codex"] = [str(fake), "exec"]
        config["engines"]["deepseek"] = [str(fake), "-p", "--output-format", "json"]
        cursor_agent = core.find_agent(registry, "proj", "cursor-worker")
        codex_agent = core.find_agent(registry, "proj", "codex-worker")
        claude_agent = core.find_agent(registry, "proj", "claude-worker")
        deepseek_agent = core.find_agent(registry, "proj", "deepseek-worker")
        for name, engine in (("cursor-worker", "cursor"), ("codex-worker", "codex")):
            earlier = root / ".ana" / "runs" / f"20260101-000000-{name}"
            earlier.mkdir(parents=True)
            (earlier / "exit_code").write_text("0\n")
            (earlier / "meta.json").write_text(json.dumps(
                {"agent": name, "sessionId": f"old-{name}", "engine": engine, "exitCode": "0"}))
        plugin = core.PLUGINS_DIR / "grok-guard"

        check(core.guard_wiring_problem("cursor") is None, "cursor guard wiring not confirmed")
        check("guard" in (core.guard_wiring_problem("codex") or ""), "codex was confirmed as guarded")

        # build_command for cursor: own engine, a fallback choice, and resume as ask calls it.
        for label, ag, choice in (("own", cursor_agent, None),
                                  ("fallback", claude_agent, ("cursor", "auto"))):
            cmd = core.build_command(config, ag, "sid", tmp / f"run-cursor-{label}", choice=choice)
            check("--plugin-dir" in cmd, f"cursor {label} command lost --plugin-dir: {cmd}")
            plugin_arg = Path(cmd[cmd.index("--plugin-dir") + 1])
            check(plugin_arg == plugin.resolve() or plugin_arg == plugin,
                  f"cursor {label} plugin-dir is not ana's guard plugin: {plugin_arg}")
            check("agent-layer" in plugin_arg.parts and "plugins" in plugin_arg.parts,
                  f"cursor {label} plugin-dir is not under agent-layer/plugins: {plugin_arg}")
            check(plugin_arg.is_dir() and (plugin_arg / "hooks" / "hooks.json").is_file(),
                  f"cursor {label} plugin-dir has no hooks.json: {plugin_arg}")
            hooks = json.loads((plugin_arg / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
            guard_entries = [h for g in hooks for h in g.get("hooks", []) if "agent-guard" in str(h.get("command", ""))]
            check(any(h.get("failClosed") is True for h in guard_entries),
                  f"cursor {label} guard plugin PreToolUse is not failClosed: {hooks}")
            check(all(not g.get("matcher") for g in hooks),
                  f"cursor {label} guard plugin PreToolUse has a matcher: {hooks}")
        # A broken copy of the Grok guard is reported: no failClosed, no inner hooks list, a matcher, no adapter.
        import shutil
        shipped = json.loads((plugin / "hooks" / "hooks.json").read_text())
        broken_cases = {
            "not failClosed": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].pop("failClosed"),
            "agent-guard handler": lambda d: d["hooks"]["PreToolUse"][0].pop("hooks"),
            "matcher": lambda d: d["hooks"]["PreToolUse"][0].update({"matcher": "Bash"}),
            "Cursor format": lambda d: d.update({"hooks": {"preToolUse": [{"command": "x", "failClosed": True}]}}),
        }
        for want, mutate in broken_cases.items():
            copy_root = tmp / f"plugins-{want.replace(' ', '-')}"
            shutil.copytree(core.PLUGINS_DIR / "grok-guard", copy_root / "grok-guard")
            data = json.loads(json.dumps(shipped))
            mutate(data)
            (copy_root / "grok-guard" / "hooks" / "hooks.json").write_text(json.dumps(data))
            with patch.object(core, "PLUGINS_DIR", copy_root):
                problem = core.guard_wiring_problem("cursor") or ""
            check(problem != "", f"broken grok-guard ({want}) was confirmed as wired")
        copy_root = tmp / "plugins-no-adapter"
        shutil.copytree(core.PLUGINS_DIR / "grok-guard", copy_root / "grok-guard")
        (copy_root / "grok-guard" / "hooks" / "agent-guard-grok").unlink()
        with patch.object(core, "PLUGINS_DIR", copy_root):
            check("adapter" in (core.guard_wiring_problem("cursor") or ""), "grok-guard without its adapter was confirmed")
        resumed = core.launch_command(config, cursor_agent, "sess-1", tmp / "resume-cursor", resume=True,
                                       context=core.ASK_CONTEXT)
        check("--plugin-dir" in resumed and "--resume" in resumed, f"cursor resume lost the guard plugin: {resumed}")

        now = at(0, "12:00")
        choice, reason = core.choose_launch(config, core.empty_state(), cursor_agent, {}, now)
        check(choice == ("cursor", "auto"), f"cursor with wiring was not picked: {choice} {reason}")

        # With the plugin folder removed: cursor is skipped, diagnose shows the reason, ask refuses.
        with patch.object(core, "PLUGINS_DIR", tmp / "missing-plugins"):
            choice, reason = core.choose_launch(config, core.empty_state(), cursor_agent, {}, now)
            check(choice == ("claude", "claude-opus-5-5") and "cursor" in reason and "guard" in reason,
                  f"cursor without wiring did not fall back: {choice} {reason}")
            rows = core.diagnose_launch(config, core.empty_state(), cursor_agent, {}, now)
            check(rows[0]["pickable"] is False
                  and rows[0]["reason"].startswith("cursor/auto guard wiring missing:")
                  and "guard" in rows[0]["reason"],
                  f"diagnose_launch hid the missing cursor wiring: {rows[0]}")
            marker.unlink(missing_ok=True)
            runs = root / ".ana" / "runs"
            before = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
            try:
                core.ask(config, cursor_agent, "why?", now)
            except core.AutopilotError as err:
                check("cursor" in err.message and "guard" in err.message,
                      f"cursor ask refusal message wrong: {err.message}")
            else:
                fail("cursor ask did not refuse an unconfirmable guard")
            after = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
            check(after == before, f"cursor ask created a run folder while refusing: {after - before}")
            check(not marker.exists(), "cursor ask invoked the fake engine despite missing wiring")

        # codex counts as unguarded: skipped, diagnosed, and refused by ask.
        choice, reason = core.choose_launch(config, core.empty_state(), codex_agent,
                                            {"engines": ["cursor", "codex", "claude"]}, now)
        check(choice == ("claude", "claude-opus-5-5") and "codex" in reason and "guard" in reason,
              f"codex was not skipped for its missing guard: {choice} {reason}")
        rows = core.diagnose_launch(config, core.empty_state(), codex_agent,
                                    {"engines": ["cursor", "codex", "claude"]}, now)
        check(rows[0]["pickable"] is False and rows[0]["reason"].startswith("codex/gpt-6.2-sol")
              and "guard" in rows[0]["reason"],
              f"diagnose_launch hid the missing codex guard: {rows[0]}")
        marker.unlink(missing_ok=True)
        runs = root / ".ana" / "runs"
        before = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
        try:
            core.ask(config, codex_agent, "why?", now + timedelta(seconds=5))
        except core.AutopilotError as err:
            check("codex" in err.message and "guard" in err.message,
                  f"codex ask refusal message wrong: {err.message}")
        else:
            fail("codex ask did not refuse an unguarded engine")
        after = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
        check(after == before, f"codex ask created a run folder while refusing: {after - before}")
        check(not marker.exists(), "codex ask invoked the fake engine despite missing guard")

        # Claude-family argv still carries exactly guard_rules(agent) as --disallowedTools.
        rules = core.guard_rules(claude_agent)
        for name, ag, choice in (("claude", claude_agent, ("claude", "claude-opus-5-5")),
                                  ("deepseek", deepseek_agent, ("deepseek", "deepseek-flash"))):
            cmd = core.build_command(config, ag, "sid", tmp / f"run-{name}", choice=choice)
            check("--disallowedTools" in cmd, f"{name} lost --disallowedTools: {cmd}")
            i = cmd.index("--disallowedTools")
            check(cmd[i + 1:i + 1 + len(rules)] == rules, f"{name} disallowedTools changed: {cmd[i:i + len(rules) + 2]}")
            if i + 1 + len(rules) < len(cmd):
                check(cmd[i + 1 + len(rules)].startswith("--"), f"{name} rules not exact: {cmd[i:i + len(rules) + 3]}")


def test_cursor_engine() -> None:
    """Cursor is `agent -p`: the model, no approval prompt, and the preamble on stdin with the role."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "engine": "codex", "model": "gpt-6.2-sol",
            "fallbacks": "cursor/auto",
            "_prompt": "ship the item",
        }}, settings={"enabled": True, "maxAgents": 1, "engines": ["codex", "cursor"]})
        config["engines"]["cursor"] = [str(tmp / "fake-engine")]
        config["engines"]["codex"] = [str(tmp / "fake-engine"), "exec"]
        agent = core.find_agent(registry, "proj", "worker")
        cmd = core.build_command(config, agent, "sid", tmp / "run", choice=("cursor", "auto"))
        check(cmd[0] == str(tmp / "fake-engine"), f"cursor binary wrong: {cmd}")
        check("--print" in cmd and "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "stream-json",
              f"cursor is not a scripted run: {cmd}")
        check("--force" in cmd and "--trust" in cmd, f"cursor would stop for approval: {cmd}")
        check(cmd[cmd.index("--model") + 1] == "auto", f"cursor model wrong: {cmd}")
        check("--allowedTools" not in cmd and "--append-system-prompt" not in cmd, f"claude flags passed to cursor: {cmd}")

        state = core.empty_state()
        run = core.dispatch(config, state, agent, datetime.now(), "manual", dry_run=False,
                            choice=("cursor", "auto"))
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        prompt = (run_dir / "prompt.md").read_text()
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta["engine"] == "cursor" and meta["model"] == "auto", f"cursor run not recorded: {meta}")
        check("ship the item" in prompt and "Boundaries" in prompt, f"preamble missing from the cursor prompt: {prompt[:300]}")


def test_deepseek_engine() -> None:
    """DeepSeek is Claude Code on another API: the Claude argv, deny rules and boundaries (no allow-list)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"engine": "deepseek", "model": "deepseek-v4-pro[1m]", "allowedTools": "Read",
                       "fallbacks": "codex/gpt-6.2-sol, claude/claude-opus-5-5", "_prompt": "do the item"},
            "plain": {"engine": "claude", "model": "claude-opus-5-5",
                      "fallbacks": "codex/gpt-6.2-sol, deepseek/deepseek-v4-pro[1m]"},
            "after": {"engine": "codex", "model": "gpt-6.2-sol", "fallbacks": "deepseek/deepseek-v4-pro[1m]"},
        })
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        deepseek = tmp / "fake-deepseek"
        deepseek.write_text(FAKE_ENGINE)
        deepseek.chmod(0o755)
        config["engines"]["deepseek"] = [str(deepseek), "-p", "--output-format", "json"]
        config["engines"]["codex"] = [str(tmp / "fake-engine"), "exec"]
        asked = tmp / "asked"
        budget = tmp / "budget"
        budget.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "a = sys.argv\n"
            "open(" + repr(str(asked)) + ", 'a').write(a[a.index('--engine')+1] + '\\n')\n"
            "print('unknown')\n"
        )
        budget.chmod(0o755)
        config["budget"] = [str(budget)]
        worker = core.find_agent(registry, "proj", "worker")
        plain = core.find_agent(registry, "proj", "plain")
        state = core.empty_state()
        now = at(0, "21:00")

        # A configured DeepSeek whose budget is unknown is launched, and asked about as `deepseek`.
        choice, reason = core.choose_launch(config, state, worker, {}, now)
        check(choice == ("deepseek", "deepseek-v4-pro[1m]"), f"unknown budget skipped deepseek: {choice} {reason}")
        check(asked.read_text().splitlines() == ["deepseek"], f"budget not asked for deepseek: {asked.read_text()}")

        # Not configured, or not allowed by the project: the walk goes on and never picks it.
        unconfigured = {**config, "engines": {k: v for k, v in config["engines"].items() if k != "deepseek"}}
        choice, reason = core.choose_launch(unconfigured, state, worker, {}, now)
        check(choice == ("claude", "claude-opus-5-5")
              and "deepseek/deepseek-v4-pro[1m] engine not configured" in reason
              and "codex/gpt-6.2-sol guard wiring missing" in reason,
              f"an unconfigured deepseek was not skipped: {choice} {reason}")
        allowed = {"engines": ["codex", "cursor", "claude"]}
        choice, reason = core.choose_launch(config, state, worker, allowed, now)
        check(choice == ("claude", "claude-opus-5-5") and "not allowed" in reason and "guard wiring" in reason,
              f"a disallowed deepseek was chosen: {choice} {reason}")
        # An agent that does not name it keeps Claude, and a fallback deepseek is only reached past the others.
        check(core.choose_launch(config, state, plain, allowed, now)[0] == ("claude", "claude-opus-5-5"),
              "an agent without deepseek left claude")
        check(core.choose_launch(config, state, plain, {}, now)[0] == ("claude", "claude-opus-5-5"),
              "a fallback deepseek jumped ahead of the primary")
        claude_cmd = core.build_command(config, plain, "sid", tmp / "run")
        check(claude_cmd[0] == str(tmp / "fake-engine") and str(deepseek) not in claude_cmd,
              f"the claude agent launched the deepseek binary: {claude_cmd}")

        # The launch is the Claude argv on the deepseek binary, with the rules file's boundaries.
        run = core.dispatch(config, state, worker, datetime.now(), "manual", dry_run=False)
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        meta = json.loads((run_dir / "meta.json").read_text())
        out = json.loads((run_dir / "output.json").read_text())
        args = out["args"]
        check(meta["command"][0] == str(deepseek) and meta["command"][1:4] == ["-p", "--output-format", "json"],
              f"deepseek binary or its base flags wrong: {meta['command']}")
        check(meta["engine"] == "deepseek" and meta["model"] == "deepseek-v4-pro[1m]", f"deepseek run not recorded: {meta}")
        check(f"--session-id {run['sessionId']}" in args, f"session id not passed: {args}")
        cmd = meta["command"]
        check(cmd.count("--model") == 1 and cmd[cmd.index("--model") + 1] == "deepseek-v4-pro[1m]", f"model wrong: {cmd}")
        check("--allowedTools" not in cmd and "--disallowedTools" in cmd, f"deepseek allow/deny wrong: {cmd}")
        rooted = f"//{str(root.resolve()).lstrip('/')}"
        check(f"Edit({rooted}/.ana/agents/**/agent.md)" in cmd, f"definition deny rules missing for deepseek: {cmd}")
        context = cmd[cmd.index("--append-system-prompt") + 1]
        check(str(run_dir) in context and "already in your instructions" in context and "- Never push." not in context,
              f"deepseek was not pointed at the rules file's boundaries: {context[:400]}")
        check("- Never push." in (root / core.RULES).read_text(), "the rules file does not carry the boundaries")
        check(out["prompt"] == "do the item", f"the role did not reach deepseek on stdin: {out['prompt'][:200]}")

        # A deepseek fallback from a Codex primary still gets the Claude permissions.
        after = core.find_agent(registry, "proj", "after")
        fallback = core.build_command(config, after, "sid", tmp / "run", choice=("deepseek", "deepseek-v4-pro[1m]"))
        check("--disallowedTools" in fallback and "--append-system-prompt" in fallback and "--session-id" in fallback,
              f"a deepseek fallback lost the claude flags: {fallback}")
        check("--model" in fallback and fallback[fallback.index("--model") + 1] == "deepseek-v4-pro[1m]",
              f"a deepseek fallback took the primary's model: {fallback}")

        # No DeepSeek run starts while the rules file cannot carry the boundaries.
        (root / core.RULES).unlink()
        (root / core.RULES).mkdir()
        try:
            core.dispatch(config, state, worker, datetime.now(), "manual", dry_run=False, choice=("deepseek", "deepseek-v4-pro[1m]"))
        except core.AutopilotError as err:
            check(core.RULES in err.message, f"wrong refusal: {err.message}")
        else:
            fail("a deepseek run started without the boundaries")
        worker.meta["triggerSchedule"] = "0 * * * *"
        core.agent_file(root, "worker").write_text(core.ana_items.dump(worker.meta, "\ndo the item\n"))
        state["lastFired"] = {"proj/worker": at(-1, "20:00").isoformat()}
        got = [d for d in core.tick(config, state, registry, at(-1, "21:00"), dry_run=True) if d.agent == "proj/worker"]
        check(got and got[0].action == "skip" and core.RULES in got[0].reason, f"tick dispatched deepseek without the boundaries: {got}")
        (root / core.RULES).rmdir()


def test_dispatch_and_reap() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {
            "model": "sonnet", "allowedTools": "Read, Bash(git -C repo log:*)", "_prompt": "assess the backlog"}})
        agent = core.find_agent(registry, "proj", "project-manager")
        cmd = core.build_command(config, agent, "sid", tmp)
        check("--allowedTools" not in cmd, f"Claude still got a positive allow-list: {cmd}")
        check("--disallowedTools" in cmd and "--model" in cmd and cmd[cmd.index("--model") + 1] == "sonnet",
              f"Claude model/deny wrong: {cmd}")
        agent = core.find_agent(registry, "proj", "project-manager")
        state = core.empty_state()
        run = core.dispatch(config, state, agent, datetime.now(), "manual", dry_run=False)
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        check((run_dir / "exit_code").read_text().strip() == "0", "engine did not exit 0")
        out = json.loads((run_dir / "output.json").read_text())
        check(out["prompt"] == "assess the backlog", f"prompt did not reach the engine on stdin: {out}")
        check(f"--session-id {run['sessionId']}" in out["args"], "session id not passed")
        check("--model sonnet" in out["args"] and "--allowedTools" not in out["args"] and "--disallowedTools" in out["args"],
              f"agent options wrong: {out['args']}")
        check(str(run_dir) in out["args"], "run context does not name the run directory")
        # The engine starts in the project root, so relative permission rules (Edit(.ana/**)) resolve there.
        check(Path(out["cwd"]).resolve() == root.resolve(), f"engine did not start in the project root: {out['cwd']}")
        # No agent may change an agent's definition: deny rules on every definition, and the guard's env.
        rooted = f"//{str(root.resolve()).lstrip('/')}"
        for rule in (f"Edit({rooted}/.ana/agents/**/agent.md)", f"Edit({rooted}/.ana/agents/**/SKILL.md)",
                     f"Edit({rooted}/.claude/agents/**)", f"Edit({rooted}/.claude/skills/**)",
                     f"Edit({rooted}/.codex/agents/**)", f"Edit({rooted}/.cursor/agents/**)",
                     f"Edit({rooted}/.cursor/skills/**)", f"Edit({rooted}/repo/.claude/agents/**)"):
            check(rule in out["args"], f"protected-path deny rule missing: {rule}")
        check(f"Write({rooted}/.ana/agents/**/agent.md)" in out["args"] and f"MultiEdit({rooted}/.claude/skills/**)" in out["args"],
              f"write deny rules missing: {out['args']}")
        denied = out["args"].split("--append-system-prompt")[0]  # the preamble after it names the boundaries file
        check("boundaries.md" not in denied and ".engine_env" not in denied and "git merge" not in denied,
              f"a dropped prohibition is still denied: {out['args']}")
        check(out["env"].get("ANA_AGENT") == "project-manager" and out["env"].get("ANA_PROJECT") == "proj", f"guard env missing: {out['env']}")
        check("ANA_EDIT_CLAUDE_FOLDERS" not in out["env"], f"claude folders opened without the agent opting in: {out['env']}")
        finished = core.reap(state)
        check(len(finished) == 1 and state["running"] == [], "finished run not reaped")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta["exitCode"] == "0" and meta["ended"] and meta["sessionId"] == run["sessionId"], f"meta not stamped: {meta}")
        check("inboxPost" not in meta, "posted to the inbox without an inbox command configured")


def test_reap_ended_from_exit_mtime() -> None:
    """reap() uses exit_code's mtime for ended and holds, falling back to now when missing or skewed (ana 0204)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, _registry, config = make_world(tmp, {"worker": {"model": "claude-opus-5-5"}})
        runs = root / ".ana" / "runs"

        def make_run(name: str, meta_extra: dict | None = None) -> Path:
            run_dir = runs / name
            run_dir.mkdir(parents=True)
            meta = {"project": "proj", "agent": "worker", "engine": "claude", "model": "claude-opus-5-5",
                    "started": (datetime.now() - timedelta(minutes=95)).isoformat(timespec="seconds"), "pid": 999999}
            if meta_extra:
                meta.update(meta_extra)
            (run_dir / "meta.json").write_text(json.dumps(meta))
            return run_dir

        past = (datetime.now() - timedelta(minutes=80)).replace(microsecond=0)
        past_iso = past.isoformat(timespec="seconds")

        # (a1) exit_code mtime 80 min ago: ended and auth hold count from exit_code mtime.
        auth_dir = make_run("20261218-140001-worker")
        (auth_dir / "output.json").write_text(json.dumps({
            "type": "result", "is_error": True, "api_error_status": 401,
            "api_error_type": "authentication_error", "result": "API Error: 401",
        }))
        auth_exit = auth_dir / "exit_code"
        auth_exit.write_text("1\n")
        os.utime(auth_exit, (past.timestamp(), past.timestamp()))
        state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(auth_dir), "pid": 999999},
        ]}
        core.reap(state, config)
        auth_meta = json.loads((auth_dir / "meta.json").read_text())
        check(auth_meta["ended"] == past_iso, f"auth ended did not match exit_code mtime: {auth_meta}")
        auth_mark = state["exhausted"]["proj/worker"]["claude/claude-opus-5-5"]
        check(auth_mark["at"] == past_iso
              and auth_mark["until"] == (past + timedelta(minutes=core.AUTH_HOLD_MINUTES)).isoformat(timespec="seconds"),
              f"auth hold did not count from exit_code mtime: {auth_mark} vs {past_iso}")

        # (a2) exit_code mtime 80 min ago: rate-limit window hold also counts from exit_code mtime.
        win_dir = make_run("20261218-140002-worker")
        (win_dir / "stderr.log").write_text("rate limit reached\n")
        win_exit = win_dir / "exit_code"
        win_exit.write_text("1\n")
        os.utime(win_exit, (past.timestamp(), past.timestamp()))
        state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(win_dir), "pid": 999999},
        ]}
        core.reap(state, config)
        win_meta = json.loads((win_dir / "meta.json").read_text())
        check(win_meta["ended"] == past_iso, f"window ended did not match exit_code mtime: {win_meta}")
        win_mark = state["exhausted"]["proj/worker"]["claude/claude-opus-5-5"]
        check(win_mark["at"] == past_iso
              and win_mark["until"] == (past + timedelta(hours=5)).isoformat(timespec="seconds"),
              f"window hold did not count from exit_code mtime: {win_mark} vs {past_iso}")

        # (b) No exit_code and a dead pid: ended stays the reap time.
        lost_dir = make_run("20261218-140003-worker")
        state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(lost_dir), "pid": 999999},
        ]}
        before = datetime.now().replace(microsecond=0)
        core.reap(state, config)
        after = datetime.now().replace(microsecond=0)
        lost_meta = json.loads((lost_dir / "meta.json").read_text())
        lost_ended = datetime.fromisoformat(lost_meta["ended"])
        check(lost_meta["exitCode"] is None and before <= lost_ended <= after,
              f"lost run did not use reap time: {lost_meta} not in [{before}, {after}]")

        # (c) meta.json already has ended: existing ended is kept.
        preset = "2026-12-18T11:22:33"
        kept_dir = make_run("20261218-140004-worker", {"ended": preset})
        kept_exit = kept_dir / "exit_code"
        kept_exit.write_text("0\n")
        os.utime(kept_exit, (past.timestamp(), past.timestamp()))
        state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(kept_dir), "pid": 999999},
        ]}
        core.reap(state, config)
        kept_meta = json.loads((kept_dir / "meta.json").read_text())
        check(kept_meta["ended"] == preset, f"preset ended was overwritten: {kept_meta}")

        # Edge case: exit_code mtime in the future (clock skew) falls back to reap time.
        skew_dir = make_run("20261218-140005-worker")
        skew_exit = skew_dir / "exit_code"
        skew_exit.write_text("0\n")
        future = (datetime.now() + timedelta(minutes=30)).replace(microsecond=0)
        os.utime(skew_exit, (future.timestamp(), future.timestamp()))
        state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(skew_dir), "pid": 999999},
        ]}
        before = datetime.now().replace(microsecond=0)
        core.reap(state, config)
        after = datetime.now().replace(microsecond=0)
        skew_meta = json.loads((skew_dir / "meta.json").read_text())
        skew_ended = datetime.fromisoformat(skew_meta["ended"])
        check(before <= skew_ended <= after,
              f"future exit_code mtime did not fall back to now: {skew_meta} not in [{before}, {after}]")


def check_worker_main_checkout_dirt(layout: str) -> None:
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {}, "shipper": {}})
        config["inbox"] = ["fake-inbox"]
        checkout = root
        if layout != "local":
            checkout = root / "app"
            checkout.mkdir()
        prefix = "" if checkout == root else "app/"
        if layout == "wrapper-git":
            subprocess.run(["git", "init", "-q", str(root)], check=True)
        git = ["git", "-C", str(checkout), "-c", "core.hooksPath=/dev/null",
               "-c", "user.email=ana@example.invalid", "-c", "user.name=Ana Test"]
        subprocess.run([*git, "init", "-q"], check=True)
        edited = checkout / "edited file.txt"
        existing = checkout / "existing.txt"
        held = checkout / "already-dirty.txt"
        for file in (edited, existing, held):
            file.write_text("original\n")
        subprocess.run([*git, "add", "--", edited.name, existing.name, held.name], check=True)
        subprocess.run([*git, "commit", "-qm", "fixture", "--no-gpg-sign"], check=True)
        existing.write_text("pre-existing edit\n")
        held.write_text("leave this alone\n")

        agent = core.find_agent(registry, "proj", "worker")
        engine = Path(config["engines"]["claude"][0])
        start = datetime.now() - timedelta(minutes=1)

        def run_worker(body: str, offset: int, expected_code: str = "0", writes: list[Path] | None = None):
            engine.write_text(
                f"#!{sys.executable}\nimport os\nfrom pathlib import Path\n"
                + f"os.chdir({str(checkout)!r})\n"
                + body + "\n"
                + "(Path(os.environ['ANA_RUN_DIR']) / 'report.md').write_text('Worker report.')\n"
            )
            state = core.empty_state()
            run = core.dispatch(config, state, agent, start + timedelta(seconds=offset),
                                "manual", dry_run=False, items=["0042"])
            run_dir = Path(run["runDir"])
            if writes is not None:
                transcript = core.claude_transcript(root, run["sessionId"])
                transcript.parent.mkdir(parents=True, exist_ok=True)
                transcript.write_text("\n".join(
                    _tool_use("Write", {"file_path": str(path)}) for path in writes) + "\n")
            for _ in range(100):
                exit_file = run_dir / "exit_code"
                if exit_file.is_file() and exit_file.read_text().strip():
                    break
                time.sleep(0.05)
            check(exit_file.is_file() and exit_file.read_text().strip() == expected_code,
                  f"fake worker failed: {(run_dir / 'stderr.log').read_text()}")
            with patch.object(core, "post_entry", return_value="ib-test") as inbox:
                core.reap(state, config)
                core.reap({**state, "running": [run]}, config)
            check(inbox.call_count == 1, f"expected one inbox report, got {inbox.call_args_list}")
            return run_dir, core.load_json(run_dir / "meta.json", {}), inbox.call_args.args[2]

        unchanged, meta, report = run_worker("Path('untracked.txt').touch()", 0)
        check("dirtiedMainCheckout" not in meta, f"pre-existing dirt was reported: {meta}")
        check("finished" in report["title"], f"no-op run flagged: {report}")
        check(not core.list_runs(registry, core.empty_state())["needsLook"], "no-op run needs a look")

        dirty, meta, report = run_worker(
            "Path('edited file.txt').write_text('new edit')\n"
            "Path('existing.txt').write_text('changed an existing edit')", 1,
            writes=[edited, existing],
        )
        files = [prefix + edited.name, prefix + existing.name]
        check(meta.get("dirtiedMainCheckout") == files, f"wrong dirt record: {meta}")
        check(meta.get("mainCheckoutWrites") == files, f"wrong write record: {meta}")
        check(core.run_outcome(meta, "0", True) == "failed", f"attributed run not failed: {meta}")
        check(all(text in report["detail"] for text in [dirty.name, "0042", *files, "Its engine record shows it wrote:"]),
              f"inbox report lacks run, issue, paths or engine record: {report}")
        check(report["title"].endswith(": wrote to the main checkout"), f"wrong checkout report title: {report}")
        needs = core.list_runs(registry, core.empty_state())["needsLook"]
        check([row["name"] for row in needs] == [dirty.name]
              and needs[0]["cause"] == core.checkout_write_reason(files),
              f"missing checkout write reason: {needs}")
        check(not core.needs_a_look_undigested(registry, core.empty_state()),
              "the digest would post the same checkout alert again")
        check(core.run_cause(dirty) == core.checkout_write_reason(files), "wrong failure cause")

        ana = HERE.parent / "cli" / "ana"
        command = [sys.executable, str(ana), "runs", "checkout-dirt", "--dir", str(root)]
        matches = subprocess.check_output(command, text=True)
        check(matches.count(dirty.name) == 2 and all(path in matches for path in files)
              and held.name not in matches and unchanged.name not in matches, f"wrong shipper matches: {matches}")
        edited.write_text("a newer edit")
        matches = subprocess.check_output(command, text=True)
        check(dirty.name in matches and edited.name not in matches, f"stale shipper match: {matches}")
        # A failed worker can leave both a staged change and a taken item behind.
        failed_name = f"{start + timedelta(seconds=2):%Y%m%d-%H%M%S}-worker"
        issue = root / ".ana" / "issues" / "0042-fixture.md"
        issue.write_text(core.ana_items.dump({
            "id": "0042", "title": "Fixture", "state": "in-progress",
            "assignee": "worker", "takenBy": failed_name,
        }, "\n# Fixture\n"))
        _, meta, report = run_worker(
            "import subprocess\nsubprocess.run(['git', 'add', '--', 'already-dirty.txt'], check=True)\n"
            "import sys\nprint('engine failure fixture', file=sys.stderr)\nraise SystemExit(1)", 2, "1",
        )
        check(meta.get("dirtiedMainCheckout") == [prefix + held.name], f"staged edit missed: {meta}")
        check("mainCheckoutWrites" not in meta, f"a failed run without a transcript had writes: {meta}")
        check("Issues returned to ready: 0042" in report["detail"] and "state: ready" in issue.read_text(),
              f"item reset missing from checkout report: {report}")

        check("Exit 1, no report.md written." in report["detail"]
              and "engine failure fixture" in report["detail"]
              and "Its engine keeps no record of file writes." in report["detail"],
              f"engine failure missing from checkout report: {report}")

        if layout == "local":
            # A write outside the project root (an item worktree, say) is never attributed to the main checkout.
            outside, meta, report = run_worker(
                "Path('edited file.txt').write_text('outside-root case edit')", 3,
                writes=[tmp / "outside.txt"],
            )
            check(meta.get("dirtiedMainCheckout") == [edited.name], f"outside-root case dirt wrong: {meta}")
            check("mainCheckoutWrites" not in meta, f"a write outside the project root was attributed: {meta}")
            check(core.run_outcome(meta, "0", True) == "finished", f"outside-root run not finished: {meta}")
            check(outside.name not in [row["name"] for row in core.list_runs(registry, core.empty_state())["needsLook"]],
                  "outside-root run needs a look")
            check(report["title"].endswith(": main checkout changed")
                  and "Its engine record shows no write to these paths." in report["detail"],
                  f"outside-root report wrong: {report}")

            # A Codex run's output.json file_change items attribute its writes the same way.
            target = edited
            codex_dir = root / ".ana" / "runs" / "20260101-000000-codex"
            codex_dir.mkdir(parents=True)
            (codex_dir / "output.json").write_text("\n".join([
                json.dumps({"type": "thread.started", "thread_id": "thread-codex-fixture"}),
                json.dumps({"type": "item.completed", "item": {"id": "item_1", "type": "file_change",
                                                               "changes": [{"path": str(target)}]}}),
            ]) + "\n")
            meta = {"engine": "codex"}
            writes, recorded = core.engine_write_record(codex_dir, meta)
            check(recorded and writes == [str(target)], f"codex write record wrong: {writes} {recorded}")
            check(core.main_checkout_writes(codex_dir, meta, [target.name, "other.txt"]) == [target.name],
                  "codex file_change item did not attribute the main-checkout write")

        shipper = core.find_agent(registry, "proj", "shipper")
        context = core.run_context(shipper, tmp / "shipper-run")
        check("ana runs checkout-dirt" in context and "Name each matching worker run" in context,
              "shipper prompt does not ask for the recorded run")


def test_worker_main_checkout_dirt() -> None:
    for layout in ("local", "wrapper", "wrapper-git"):
        check_worker_main_checkout_dirt(layout)


def test_checkout_dirt_skips_ana_layer() -> None:
    """E-1 (0225): a versioned `.ana/` (tracked at the root, or a repo of its own) is not main-checkout dirt;
    changes outside it, at the root and in a child checkout, still are."""
    def git(path: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(path), "-c", "core.hooksPath=/dev/null",
                        "-c", "user.email=ana@example.invalid", "-c", "user.name=Ana Test", *args],
                       check=True, capture_output=True)

    def commit_files(path: Path, files: dict[str, str]) -> None:
        path.mkdir(parents=True, exist_ok=True)
        git(path, "init", "-q")
        for name, text in files.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_text(text)
        git(path, "add", "--", *files)
        git(path, "commit", "-q", "-m", "init")

    def change(path: Path, *names: str) -> None:
        for name in names:
            (path / name).write_text("changed\n")

    with tempfile.TemporaryDirectory() as t:
        tracked = Path(t) / "tracked"  # wrapper-git: the root repo tracks .ana/
        tracked.mkdir()
        commit_files(tracked, {".ana/issues/0001-x.md": "item\n", "app.txt": "app\n"})
        (tracked / "repo").mkdir()
        commit_files(tracked / "repo", {"code.txt": "code\n"})
        change(tracked, ".ana/issues/0001-x.md", "app.txt", "repo/code.txt")
        dirty = core.checkout_dirt(tracked) or {}
        check(sorted(dirty) == ["app.txt", "repo/code.txt"], f"tracked .ana/ counted as dirt: {sorted(dirty)}")

        nested = Path(t) / "nested"  # local layout: .ana/ is ignored by the root and is a repo of its own
        nested.mkdir()
        commit_files(nested, {".gitignore": ".ana/\n", "app.txt": "app\n"})
        commit_files(nested / ".ana", {"issues/0001-x.md": "item\n"})
        change(nested, ".ana/issues/0001-x.md", "app.txt")
        dirty = core.checkout_dirt(nested) or {}
        check(sorted(dirty) == ["app.txt"], f".ana/ repo counted as a child checkout: {sorted(dirty)}")

        plain = Path(t) / "plain"  # plain wrapper: no root repo, .ana/ is a repo of its own
        plain.mkdir()
        commit_files(plain / ".ana", {"issues/0001-x.md": "item\n"})
        change(plain, ".ana/issues/0001-x.md")
        check(not core.checkout_dirt(plain), f".ana/ repo in a plain wrapper counted: {core.checkout_dirt(plain)}")


def test_main_checkout_dirt_without_a_write_is_a_note() -> None:
    """E-2 (0170): another session's edit leaves an exit-0 run finished with a note and one inbox report;
    the report says whether the engine record shows a write or keeps no record."""
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {}})
        config["inbox"] = ["fake-inbox"]
        git = ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null",
               "-c", "user.email=ana@example.invalid", "-c", "user.name=Ana Test"]
        subprocess.run([*git, "init", "-q"], check=True)
        tracked = root / "tracked.txt"
        tracked.write_text("original\n")
        subprocess.run([*git, "add", "--", tracked.name], check=True)
        subprocess.run([*git, "commit", "-qm", "fixture", "--no-gpg-sign"], check=True)
        agent = core.find_agent(registry, "proj", "worker")
        engine = Path(config["engines"]["claude"][0])
        start = datetime.now() - timedelta(minutes=2)

        def run_case(offset: int, with_transcript: bool):
            transcript_line = _tool_use("Read", {"file_path": str(tracked)})
            engine.write_text(
                f"#!{sys.executable}\nimport os, time\nfrom pathlib import Path\n"
                "run = Path(os.environ['ANA_RUN_DIR'])\n"
                "for _ in range(200):\n"
                "    if (run / 'go').exists():\n"
                "        break\n"
                "    time.sleep(0.05)\n"
                + ("import re\n"
                   "transcript = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / "
                   f"re.sub(r'[^A-Za-z0-9]', '-', {str(root)!r}) / (os.environ['ANA_SESSION_ID'] + '.jsonl')\n"
                   "transcript.parent.mkdir(parents=True, exist_ok=True)\n"
                   f"transcript.write_text({repr(transcript_line + chr(10))})\n"
                   if with_transcript else "")
                + "(run / 'report.md').write_text('Worker report.')\n"
            )
            state = core.empty_state()
            run = core.dispatch(config, state, agent, start + timedelta(seconds=offset),
                                "manual", dry_run=False, items=["0042"])
            run_dir = Path(run["runDir"])
            tracked.write_text(f"edited by another session {offset}\n")
            (run_dir / "go").touch()
            for _ in range(200):
                exit_file = run_dir / "exit_code"
                if exit_file.is_file() and exit_file.read_text().strip():
                    break
                time.sleep(0.05)
            check(exit_file.is_file() and exit_file.read_text().strip() == "0",
                  f"fake worker failed: {(run_dir / 'stderr.log').read_text()}")
            with patch.object(core, "post_entry", return_value="ib-test") as inbox:
                core.reap(state, config)
                core.reap({**state, "running": [run]}, config)
            check(inbox.call_count == 1, f"expected one inbox report, got {inbox.call_args_list}")
            return run_dir, core.load_json(run_dir / "meta.json", {}), inbox.call_args.args[2]

        run_dir, meta, report = run_case(0, True)
        check(meta.get("dirtiedMainCheckout") == [tracked.name], f"wrong dirt record: {meta}")
        check("mainCheckoutWrites" not in meta, f"a read-only run was attributed writes: {meta}")
        check(core.run_outcome(meta, "0", True) == "finished", f"dirt-only run is not finished: {meta}")
        check(not core.list_runs(registry, core.empty_state())["needsLook"], "dirt-only run needs a look")
        check(not core.needs_a_look_undigested(registry, core.empty_state()), "dirt-only run left undigested")
        check(core.run_cause(run_dir) == core.checkout_dirt_reason([tracked.name]), "wrong dirt cause")
        check(report["title"].endswith(": main checkout changed"), f"wrong report title: {report}")
        check(tracked.name in report["detail"]
              and "Its engine record shows no write to these paths." in report["detail"],
              f"report missing path or engine-record note: {report}")

        _, meta, report = run_case(1, False)
        check(meta.get("dirtiedMainCheckout") == [tracked.name], f"wrong second dirt record: {meta}")
        check("mainCheckoutWrites" not in meta, f"a run without a record was attributed writes: {meta}")
        check(report["title"].endswith(": main checkout changed")
              and "Its engine keeps no record of file writes." in report["detail"],
              f"report missing no-record note: {report}")


def test_codex_engine() -> None:
    """Codex has no agent guard yet, so it is never launched; its run-record helpers still work."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {
            "engine": "codex", "model": "gpt-6-astra", "allowedTools": "Read",
            "fallbacks": "claude/claude-opus-5-5", "_prompt": "assess the backlog"}})
        config["engines"]["codex"] = [str(tmp / "fake-engine"), "exec"]
        agent = core.find_agent(registry, "proj", "project-manager")
        try:
            core.build_command(config, agent, "sid-we-chose", tmp / "run")
        except core.AutopilotError as err:
            check("codex" in err.message and "guard" in err.message, f"codex build refusal wrong: {err.message}")
        else:
            fail("codex build_command did not refuse an unguarded engine")
        # The argv itself stays as it was, for the day Codex gets a guard: launch_command does not check the guard.
        cmd = core.launch_command(config, agent, "sid-we-chose", tmp / "run", resume=False, context="ctx")
        check(cmd[0] == str(tmp / "fake-engine") and cmd[1] == "-c" and cmd[3] == "exec",
              f"codex base wrong: {cmd}")
        check("--allowedTools" not in cmd and "--session-id" not in cmd and "--disallowedTools" not in cmd
              and "sid-we-chose" not in cmd, f"claude flags passed to codex: {cmd}")
        check(cmd[cmd.index("-c") + 1] == 'shell_environment_policy.inherit="all"',
              f"codex run does not override shell env inherit: {cmd}")
        check(cmd[cmd.index("--model") + 1] == "gpt-6-astra", f"model not passed: {cmd}")
        check(cmd[-1] == "-" and cmd[cmd.index("--output-last-message") + 1] == str(tmp / "run" / "last_message.md"),
              f"stdin or last-message path wrong: {cmd}")
        state = core.empty_state()
        try:
            core.dispatch(config, state, agent, datetime.now(), "manual", dry_run=True)
        except core.AutopilotError as err:
            check("codex" in err.message and "guard" in err.message, f"codex dispatch refusal wrong: {err.message}")
        else:
            fail("codex dispatch did not refuse an unguarded engine")

        run_dir = root / ".ana" / "runs" / "20260101-000000-project-manager"
        run_dir.mkdir(parents=True)
        (run_dir / "output.json").write_text("\n".join([
            json.dumps({"type": "thread.started", "thread_id": "thread-1"}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3, "cached_input_tokens": 1, "cache_write_input_tokens": 4, "output_tokens": 2}}),
        ]) + "\n")
        (run_dir / "last_message.md").write_text("the plan\n")
        (run_dir / "exit_code").write_text("0\n")
        (run_dir / "meta.json").write_text(json.dumps({
            "agent": "project-manager", "sessionId": "thread-1", "engine": "codex", "exitCode": "0"}))
        check(core.engine_result(run_dir) == "the plan", "last message not preferred")
        check(core.run_usage(run_dir) == {
            "inputTokens": 3, "cacheCreationTokens": 4, "cacheReadTokens": 1, "outputTokens": 2,
            "costUsd": None, "turns": 1, "durationMs": None,
        }, f"codex usage wrong: {core.run_usage(run_dir)}")
        check(core.codex_thread_id(run_dir) == "thread-1", "codex thread id not read")
        try:
            core.ask(config, agent, "why this order?", datetime.now() + timedelta(seconds=1))
        except core.AutopilotError as err:
            check("codex" in err.message and "guard" in err.message, f"codex ask refusal wrong: {err.message}")
        else:
            fail("codex ask did not refuse an unguarded engine")

        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subagents.sync("proj", root)
        claude = (root / ".claude" / "agents" / "project-manager.md").read_text().split("---", 2)[1]
        check("model:" not in claude, f"an OpenAI model was written onto the Claude subagent: {claude}")
        codex = (root / ".codex" / "agents" / "project-manager.toml").read_text()
        check('model = "gpt-6-astra"' in codex and codex.index("model = ") < codex.index("developer_instructions"),
              f"codex subagent model missing or after the instructions: {codex[:240]}")


def test_guard_rules_cover_linked_worktrees() -> None:
    for wrapped in (False, True):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t).resolve()
            root, registry, _ = make_world(tmp, {"worker": {}})
            checkout = root / "repo" if wrapped else root
            sibling = root.with_name(root.name + "-wt") / "linked"
            nested = root / "checkouts" / "nested"
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "-c", "user.name=Fixture", "-c",
                            "user.email=fixture@example.com", "commit", "-qm", "initial",
                            "--allow-empty", "--no-gpg-sign", "--no-verify"], check=True)
            for worktree in (sibling, nested):
                subprocess.run(["git", "-C", str(checkout), "worktree", "add", "-q", "--detach",
                                str(worktree)], check=True)
            rules = core.guard_rules(core.find_agent(registry, "proj", "worker"))
            for base in (sibling, nested, root, root / "repo", root / "repo-wt" / "*"):
                for tool in ("Edit", "Write", "MultiEdit"):
                    for tail in (".claude/skills/**", ".claude/agents/**", "agent-layer/skills/**",
                                 ".ana/guard-read-only.json", "agent-layer/guard-read-only.json"):
                        expected = f"{tool}(/{base}/{tail})"
                        check(expected in rules, f"missing worktree guard: {expected}")
            # The global list is outside this project, and still closed to its runs.
            shipped = core.HERE.parent / "agent-layer" / "guard-read-only.json"
            check(shipped.is_file(), f"no global guard list at {shipped}")
            for tool in ("Edit", "Write", "MultiEdit"):
                check(f"{tool}(/{shipped})" in rules, f"{tool} of the global guard list is not denied")
            check(not any("/craft/" in rule for rule in rules), "the nested craft package was protected")


def test_claude_ignores_allowed_tools_frontmatter() -> None:
    """An older agent file may still list allowedTools; Claude-family argv must not pass --allowedTools."""
    with tempfile.TemporaryDirectory() as t:
        root, registry, config = make_world(Path(t), {"worker": {
            "allowedTools": "Read, Edit(.ana/**), Bash(git -C repo log:*), Bash(mv .ana/issues/:*)"}})
        opts = core.engine_options(core.find_agent(registry, "proj", "worker"))
        check("--allowedTools" not in opts, f"allowedTools still on argv: {opts}")
        check("--disallowedTools" in opts, f"deny wall missing: {opts}")
        check("Bash(git -C repo log:*)" not in opts and "Edit(.ana/**)" not in opts,
              f"frontmatter allow rules leaked into opts: {opts}")


def test_edit_claude_folders_opt_in() -> None:
    with tempfile.TemporaryDirectory() as t:
        root, registry, config = make_world(Path(t), {"worker": {"editClaudeFolders": "true"}, "reviewer": {}})
        worker = core.find_agent(registry, "proj", "worker")
        reviewer = core.find_agent(registry, "proj", "reviewer")
        check(core.guard_env(worker).get("ANA_EDIT_CLAUDE_FOLDERS") == "1", "editClaudeFolders did not reach the guard")
        check("with the Edit or Write tool only" in core.run_context(worker, Path(t)), "opted-in agent not told how to edit .claude folders")
        check(".claude/commands" not in core.run_context(reviewer, Path(t)), "agent that did not opt in told it may edit .claude folders")
        os.environ["ANA_EDIT_CLAUDE_FOLDERS"] = "1"  # inherited from whoever started the daemon
        try:
            check("ANA_EDIT_CLAUDE_FOLDERS" not in core.guard_env(reviewer), "an agent that did not opt in inherited the opening")
        finally:
            del os.environ["ANA_EDIT_CLAUDE_FOLDERS"]
        # A non-Claude engine has no use for Claude deny rules.
        config["engines"]["cursor"] = config["engines"]["claude"]
        reviewer.meta["engine"] = "cursor"
        cmd = core.build_command(config, reviewer, "sid", Path(t))
        check("--disallowedTools" not in cmd, "Claude deny rules passed to another engine")
        check("--plugin-dir" in cmd, "cursor command lost the guard plugin")


def held(run_dir: Path) -> list[str]:
    """The dirs a run still holds, from its claims.json."""
    return [c["dir"] for c in json.loads((run_dir / "claims.json").read_text()) if not c.get("released") and "busy" not in c]


def test_dev_env_claims() -> None:
    """An agent with `devEnv: true` claims a runnable dir through `autopilot claim`, which names the run's
    session and a pid that lives exactly as long as the run, so no variable has to pass the permission check."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"devEnv": "true"}, "worker": {}})
        log = tmp / "dev-env.log"
        fake = tmp / "fake-dev-env"
        fake.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                        "print('dev-env says hi'); sys.exit(int(os.environ.get('FAKE_DEV_ENV_EXIT', '0')))\n")
        fake.chmod(0o755)
        config["devEnv"] = [str(fake)]
        shipper = core.find_agent(registry, "proj", "shipper")
        worker = core.find_agent(registry, "proj", "worker")
        # No allow-list fence: claim/release stay available because Claude has no --allowedTools, and PATH puts ana first.
        check("--allowedTools" not in core.engine_options(shipper), "devEnv still got a positive allow-list")
        check(core.guard_env(shipper)["PATH"].split(os.pathsep)[0] == str(core.HERE), "autopilot dir not first on the run's PATH")
        check(str(core.ANA_BIN) in core.guard_env(shipper)["PATH"].split(os.pathsep), "cli/ana not on the run's PATH")
        check("ana claim" in core.run_context(shipper, tmp), "devEnv agent not told how to claim")
        check(f"{core.CLI} claim" not in core.run_context(worker, tmp), "agent without devEnv told how to claim")

        # The run's env names its session, folder and pid; the pid is the run's own process.
        state = core.empty_state()
        run = core.dispatch(config, state, shipper, datetime.now(), "manual", dry_run=False)
        run_dir = Path(run["runDir"])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        env = json.loads((run_dir / "output.json").read_text())["env"]
        check(env.get("ANA_SESSION_ID") == run["sessionId"] and env.get("ANA_RUN_DIR") == str(run_dir), f"run env incomplete: {env}")
        check(env.get("ANA_AGENT") == "shipper" and env.get("ANA_PROJECT") == "proj",
              "run environment lacks the agent or project name")
        check(env.get("AGENT_REGISTRY_TITLE") == "shipper", f"run has no board title: {env.get('AGENT_REGISTRY_TITLE')}")
        check(core.guard_env(worker, "sid", items=["0210"]).get("AGENT_REGISTRY_TITLE") == "worker · 0210", "item not in the board title")
        check(env.get("ANA_RUN_PID") == str(run["pid"]), f"run pid is not the run's process: {env} vs {run['pid']}")

        try:
            core.claim(config, {}, "/x/main", "ship 0139")
        except core.AutopilotError:
            pass
        else:
            fail("claim outside an autopilot run did not refuse")
        try:
            core.claim(config, {**env, "ANA_AGENT": "worker"}, "/x/main", "ship 0139")
        except core.AutopilotError:
            pass
        else:
            fail("an agent without devEnv claimed")
        code, out = core.claim(config, env, "/x/main", "ship 0139", branch="tn/feat/0139")
        check(code == 0 and "dev-env says hi" in out, f"claim did not pass dev-env through: {code} {out}")
        args = json.loads(log.read_text().splitlines()[-1])
        check(args == ["claim", "/x/main", "--who", run["sessionId"], "--pid", str(run["pid"]),
                       "--task", "proj/shipper: ship 0139", "--branch", "tn/feat/0139"], f"dev-env claim args wrong: {args}")
        check(held(run_dir) == ["/x/main"], "claim not recorded in the run folder")
        os.environ["FAKE_DEV_ENV_EXIT"] = "4"
        try:
            code, _ = core.claim(config, env, "/x/other", "busy")
        finally:
            del os.environ["FAKE_DEV_ENV_EXIT"]
        check(code == 4 and held(run_dir) == ["/x/main"], "a refused claim was recorded or its code lost")
        code, _ = core.claim(config, env, "/x/second", "also")

        code, _ = core.release(config, env, "/x/main")
        check(code == 0 and json.loads(log.read_text().splitlines()[-1]) == ["release", "/x/main", "--who", run["sessionId"]], "release args wrong")
        check(held(run_dir) == ["/x/second"], "release not recorded")

        # A claim the run left behind is released when the run is reaped.
        core.reap(state, config)
        check(json.loads(log.read_text().splitlines()[-1]) == ["release", "/x/second", "--who", run["sessionId"]], "leftover claim not released on reap")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("claimsReleased") == [{"dir": "/x/second", "exitCode": 0}], f"leftover release not recorded: {meta.get('claimsReleased')}")
        check(held(run_dir) == [], "a claim is still held after reap")


FAKE_DEV_ENV = r'''
import json, os, sys
store = os.environ["FAKE_DEV_ENV_STORE"]
data = json.load(open(store))
args = sys.argv[1:]
open(store + ".log", "a").write(json.dumps(args) + "\n")
def opt(name):
    return args[args.index(name) + 1] if name in args else None
def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False
def free(x):
    x.update(status="free", holder=None, task=None, pid=None)
    # dev-env reserves a freed dir for its queue head and dials it; the head claims at once.
    if x["queue"]:
        head = x["queue"].pop(0)
        x.update(status="claimed", holder=head["who"], task=head["task"], pid=head["pid"])
cmd = args[0]
x = next((d for d in data if d["dir"] == (args[1] if len(args) > 1 else None)), None)
code = 0
if cmd == "status":
    print(json.dumps(data))
elif cmd == "claim":
    if x["status"] == "claimed" and "--force" not in args:
        code = 2
    else:
        x.update(status="claimed", holder=opt("--who"), task=opt("--task"), pid=int(opt("--pid")) if opt("--pid") else None)
elif cmd == "release":
    free(x)
elif cmd == "reap":
    for d in data:
        if d["status"] == "claimed" and not alive(d["pid"]):
            free(d)
json.dump(data, open(store, "w"))
sys.exit(code)
'''


def test_left_checkout_held_not_handed_on() -> None:
    """A run that ends with its claimed checkout off the ref it was claimed on does not hand the claim to the
    queue head: the autopilot keeps it claimed with its own pid (so dev-env's reaper does not free it), asks
    Tiago naming who holds it, and releases it to the queue only once it is back on that ref and he answered."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"reviewer": {"devEnv": "true"}})
        main = tmp / "main"
        git = lambda *a: subprocess.run(["git", "-C", str(main), *a], capture_output=True, text=True, check=True).stdout.strip()
        main.mkdir()
        git("init", "-q", "-b", "master")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base")
        git("branch", "feat")

        store = tmp / "registry.json"
        queued = {"who": "sid-next", "task": "next session's live check", "pid": os.getpid()}
        core.save_json(store, [{"dir": str(main), "status": "free", "holder": None, "task": None, "pid": None, "queue": []}])
        fake = tmp / "fake-dev-env"
        fake.write_text(f"#!{sys.executable}\n{FAKE_DEV_ENV}")
        fake.chmod(0o755)
        inbox_log = tmp / "inbox.log"
        answer = tmp / "answer.json"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                         f"verb = sys.argv[1]\n"
                         f"if verb == 'get':\n"
                         f"    print(open({str(answer)!r}).read() if os.path.exists({str(answer)!r}) else json.dumps({{}}))\n"
                         f"    sys.exit(0)\n"
                         f"open({str(inbox_log)!r}, 'a').write(json.dumps({{'verb': verb, **json.loads(sys.stdin.read())}}) + '\\n')\n"
                         f"print(json.dumps({{'entry': 'ib-hold'}}))\n")
        inbox.chmod(0o755)
        config.update({"devEnv": [str(fake)], "inbox": [str(inbox)]})
        os.environ["FAKE_DEV_ENV_STORE"] = str(store)
        try:
            registry_now = lambda: json.loads(store.read_text())[0]
            run_dir = root / ".ana" / "runs" / "20261211-144415-reviewer"
            run_dir.mkdir(parents=True)
            env = {"ANA_PROJECT": "proj", "ANA_AGENT": "reviewer", "ANA_ROOT": str(root), "ANA_SESSION_ID": "sid-r",
                   "ANA_RUN_DIR": str(run_dir), "ANA_RUN_PID": "999999"}
            code, _ = core.claim(config, env, str(main), "live check 0457", branch="feat")
            check(code == 0 and registry_now()["holder"] == "sid-r", f"claim not granted: {registry_now()}")
            # A session queues behind the run, which detaches the checkout and then dies (its pid 999999 is gone).
            data = json.loads(store.read_text())
            data[0]["queue"].append(queued)
            core.save_json(store, data)
            git("checkout", "-q", "--detach", "feat")
            (run_dir / "exit_code").write_text("1\n")
            core.save_json(run_dir / "meta.json", {"agent": "reviewer"})
            state = {"running": [{"project": "proj", "agent": "reviewer", "runDir": str(run_dir), "pid": 999999, "sessionId": "sid-r"}]}
            core.reap(state, config)

            now = registry_now()
            check(now["holder"] == "sid-r" and now["pid"] == os.getpid(), f"left checkout not held by the autopilot: {now}")
            check(now["queue"] == [queued], f"queue head lost its place or was granted: {now}")
            check("HELD by the autopilot" in now["task"] and "detached" in now["task"], f"hold task does not say why: {now['task']}")
            meta = json.loads((run_dir / "meta.json").read_text())
            left = meta.get("checkoutsLeft") or [{}]
            check(left[0].get("held") is True and "sid-r" in left[0].get("holder", ""), f"hold not recorded: {meta}")
            check(not meta.get("claimsReleased"), f"a left checkout was released: {meta.get('claimsReleased')}")
            asks = [json.loads(line) for line in inbox_log.read_text().splitlines() if line.strip()]
            urgent = [a for a in asks if a.get("priority") == "urgent"]
            check(len(urgent) == 1 and urgent[0]["verb"] == "ask", f"Tiago not asked once: {asks}")
            check("sid-r" in urgent[0]["summary"] and "master" in urgent[0]["summary"] and "not been released" in urgent[0]["summary"],
                  f"ask does not name the holder and the ref: {urgent[0]['summary']}")
            holds = state.get("checkoutHolds") or []
            check(len(holds) == 1 and holds[0]["inbox"] == "ib-hold" and holds[0]["ref"] == "refs/heads/master", f"hold not in state: {holds}")

            # Anyone's `dev-env reap` leaves the hold alone: its pid is the daemon's, alive.
            subprocess.run([str(fake), "reap"], check=True)
            check(registry_now()["holder"] == "sid-r", f"reaper freed the hold to the queue: {registry_now()}")

            # Ticks while it is still detached, answered or not: held, and an answer with it still off says so once.
            core.tend_holds(state, config)
            check(registry_now()["holder"] == "sid-r" and len(state["checkoutHolds"]) == 1, "hold dropped while still detached")
            answer.write_text(json.dumps({"answer": {"value": "restored"}}))
            core.tend_holds(state, config)
            core.tend_holds(state, config)
            check(registry_now()["holder"] == "sid-r", f"released while still detached: {registry_now()}")
            stills = [a for a in (json.loads(line) for line in inbox_log.read_text().splitlines()) if "still off" in a.get("title", "")]
            check(len(stills) == 1, f"still-off note not posted exactly once: {stills}")

            # A daemon restart (a new pid) does not leave the hold on a dead pid.
            data = json.loads(store.read_text())
            data[0]["pid"] = 999999
            core.save_json(store, data)
            core.tend_holds(state, config)
            check(registry_now()["pid"] == os.getpid() and registry_now()["holder"] == "sid-r", f"hold not re-asserted: {registry_now()}")

            # Back on master and answered: released, and only now the queue head gets it.
            git("checkout", "-q", "master")
            core.tend_holds(state, config)
            check(registry_now()["holder"] == "sid-next", f"restored checkout not handed to the queue head: {registry_now()}")
            check(state["checkoutHolds"] == [], f"hold kept after release: {state['checkoutHolds']}")

            # Released by hand instead: the hold is dropped and never taken back from whoever has it now.
            core.save_json(store, [{"dir": str(main), "status": "claimed", "holder": "sid-other", "task": "manual", "pid": os.getpid(), "queue": []}])
            state["checkoutHolds"] = [{"dir": str(main), "ref": "refs/heads/master", "sha": None, "who": "sid-r", "project": "proj",
                                       "agent": "reviewer", "runDir": str(run_dir), "inbox": "ib-hold"}]
            core.tend_holds(state, config)
            check(state["checkoutHolds"] == [] and registry_now()["holder"] == "sid-other", f"hand release not respected: {registry_now()}")

            # A run that ends detached after another live session already took the dir: not forced, not released,
            # and the urgent entry names that session.
            run2 = root / ".ana" / "runs" / "20261212-090000-reviewer"
            run2.mkdir(parents=True)
            git("checkout", "-q", "--detach", "feat")
            core.save_json(run2 / "claims.json", [{"dir": str(main), "ref": "refs/heads/master", "sha": None, "released": False}])
            (run2 / "exit_code").write_text("1\n")
            core.save_json(run2 / "meta.json", {"agent": "reviewer"})
            state = {"running": [{"project": "proj", "agent": "reviewer", "runDir": str(run2), "pid": 999999, "sessionId": "sid-r2"}]}
            core.reap(state, config)
            check(registry_now()["holder"] == "sid-other", f"another session's claim was taken or released: {registry_now()}")
            last = [a for a in (json.loads(line) for line in inbox_log.read_text().splitlines()) if a.get("priority") == "urgent"][-1]
            check(last["verb"] == "post" and "20261212-090000" in last["detail"] and "sid-other" in last["summary"],
                  f"urgent post does not name the holder: {last}")
            check(not state.get("checkoutHolds"), "a hold was recorded for a dir it does not hold")
        finally:
            del os.environ["FAKE_DEV_ENV_STORE"]


def test_live_check_guards() -> None:
    """A claimed checkout must be back where it was claimed: release refuses otherwise, and a run that ends with
    it elsewhere is released anyway and reported urgently. Merge is not a tool deny."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"devEnv": "true", "mayMerge": "true"}, "reviewer": {"devEnv": "true"}})
        fake = tmp / "fake-dev-env"
        log = tmp / "dev-env.log"
        fake.write_text(f"#!{sys.executable}\nimport json, sys\nopen({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        fake.chmod(0o755)
        inbox_log = tmp / "inbox.log"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"#!{sys.executable}\nimport json, sys\nopen({str(inbox_log)!r}, 'a').write(sys.stdin.read() + '\\n')\nprint(json.dumps({{'entry': 'ib-1'}}))\n")
        inbox.chmod(0o755)
        config.update({"devEnv": [str(fake)], "inbox": [str(inbox)]})

        main = tmp / "main"
        git = lambda *a: subprocess.run(["git", "-C", str(main), *a], capture_output=True, text=True, check=True).stdout.strip()
        main.mkdir()
        git("init", "-q", "-b", "master")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base")
        git("branch", "feat")

        run_dir = root / ".ana" / "runs" / "20261125-190000-reviewer"
        run_dir.mkdir(parents=True)
        env = {"ANA_PROJECT": "proj", "ANA_AGENT": "reviewer", "ANA_ROOT": str(root), "ANA_SESSION_ID": "sid-r",
               "ANA_RUN_DIR": str(run_dir), "ANA_RUN_PID": "999999"}
        code, _ = core.claim(config, env, str(main), "live check 0139", branch="feat")
        entry = json.loads((run_dir / "claims.json").read_text())[0]
        check(code == 0 and entry["ref"] == "refs/heads/master", f"restore ref not recorded: {entry}")

        git("checkout", "-q", "--detach", "feat")
        code, out = core.release(config, env, str(main))
        check(code != 0 and "master" in out and held(run_dir) == [str(main)], f"release allowed while detached: {code} {out}")
        check(not any(json.loads(line)[0] == "release" for line in log.read_text().splitlines()), "dev-env released a detached checkout")
        git("checkout", "-q", "master")
        code, out = core.release(config, env, str(main))
        check(code == 0 and held(run_dir) == [], f"release refused after restore: {code} {out}")

        # A run that ends with the checkout detached while dev-env's registry cannot be read (this fake prints
        # nothing for `status --json`): it cannot be held safely, so it is released as before, and reported
        # urgently with its holder unknown. test_left_checkout_held_not_handed_on covers the hold.
        core.claim(config, env, str(main), "live check again", branch="feat")
        git("checkout", "-q", "--detach", "feat")
        (run_dir / "exit_code").write_text("0\n")
        core.save_json(run_dir / "meta.json", {"agent": "reviewer"})
        state = {"running": [{"project": "proj", "agent": "reviewer", "runDir": str(run_dir), "pid": 999999, "sessionId": "sid-r"}]}
        logged = len(log.read_text().splitlines())
        core.reap(state, config)
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("checkoutsLeft") and meta["checkoutsLeft"][0]["dir"] == str(main), f"left checkout not recorded: {meta}")
        posts = [json.loads(line) for line in inbox_log.read_text().splitlines() if line.strip()]
        alert = [p for p in posts if p.get("priority") == "urgent"]
        check(alert and str(main) in alert[0]["summary"] and "master" in alert[0]["summary"], f"no urgent alert for the left checkout: {posts}")
        check(["release", str(main), "--who", "sid-r"] in [json.loads(line) for line in log.read_text().splitlines()[logged:]],
              "left checkout not released on reap")
        check("unknown" in alert[0]["summary"], f"alert does not say who holds it: {alert[0]['summary']}")

        # Merge and push: denied to every agent but one with mayMerge.
        shipper = core.find_agent(registry, "proj", "shipper")
        reviewer = core.find_agent(registry, "proj", "reviewer")
        check("ANA_NO_MERGE" not in core.guard_env(reviewer) and "ANA_NO_MERGE" not in core.guard_env(shipper),
              "ANA_NO_MERGE is still set")
        os.environ["ANA_NO_MERGE"] = "1"
        try:
            check("ANA_NO_MERGE" not in core.guard_env(shipper), "a run inherited ANA_NO_MERGE")
        finally:
            del os.environ["ANA_NO_MERGE"]
        check("--allowedTools" not in core.engine_options(reviewer) and "--allowedTools" not in core.engine_options(shipper),
              "Claude still got a positive allow-list")
        check("Testing a branch on a claimed dir" in core.run_context(reviewer, tmp), "devEnv agent not told the live-check protocol")


def test_ask_resumes_latest_session() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {
            "model": "opus", "allowedTools": "Read, Edit(.ana/**)"}})
        agent = core.find_agent(registry, "proj", "project-manager")
        try:
            core.ask(config, agent, "why?", datetime.now())
        except core.AutopilotError:
            pass
        else:
            fail("ask with no earlier run did not refuse")
        state = core.empty_state()
        run = core.dispatch(config, state, agent, datetime.now() - timedelta(minutes=5), "manual", dry_run=False)
        for _ in range(50):
            if (Path(run["runDir"]) / "exit_code").is_file():
                break
            time.sleep(0.1)
        bomb = tmp / "budget-bomb"
        called = tmp / "budget-called"
        bomb.write_text(
            "#!" + sys.executable + "\n"
            "open(" + repr(str(called)) + ", 'w').write('called\n')\n"
            "raise SystemExit('ask must not call budget')\n"
        )
        bomb.chmod(0o755)
        config["budget"] = [str(bomb)]
        code, answer, run_dir = core.ask(config, agent, "Why is 0062 above 0071?", datetime.now())
        out = json.loads(answer)
        check(code == 0 and out["prompt"] == "Why is 0062 above 0071?", f"question did not reach the engine: {out}")
        check(f"--resume {run['sessionId']}" in out["args"], f"latest session not resumed: {out['args']}")
        check("--model opus" in out["args"] and "--allowedTools" not in out["args"], f"ask still passed allow-list: {out['args']}")
        check(not called.is_file(), "ask called the budget tool")
        check("--dangerously-skip-permissions" not in out["args"] and "bypassPermissions" not in out["args"],
              "ask turned permission checks off")
        check("--disallowedTools" in out["args"] and out["env"].get("ANA_AGENT") == "project-manager", f"ask lost the definition guard: {out}")
        check(out["env"].get("ANA_SESSION_ID") == run["sessionId"] and out["env"].get("ANA_RUN_PID") == str(os.getpid()), f"ask run env incomplete: {out['env']}")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta["trigger"] == "question from Tiago" and meta["sessionId"] == run["sessionId"] and meta["exitCode"] == "0", f"ask not recorded: {meta}")
        # A resumed session reports its running total; the ask run records only its own share.
        (run_dir / "output.json").write_text(json.dumps({"result": "plan", "total_cost_usd": 4.52, "usage": {}}))
        priced = config["engines"]["claude"][0] + "-priced"
        Path(priced).write_text("#!" + sys.executable + "\nimport json, sys\nsys.stdin.read()\nprint(json.dumps({'result': 'ok', 'total_cost_usd': 4.63, 'num_turns': 1, 'usage': {'output_tokens': 5}}))\n")
        Path(priced).chmod(0o755)
        code2, _, priced_dir = core.ask({**config, "engines": {"claude": [priced]}}, agent, "cost?", datetime.now() + timedelta(seconds=1))
        usage = json.loads((priced_dir / "meta.json").read_text())["usage"]
        check(abs(usage["costUsd"] - 0.11) < 1e-9 and usage["sessionCostUsd"] == 4.63, f"ask cost is the session total, not its share: {usage}")
        run_dir = priced_dir
        # The next question finds the ask run (same session) as the latest one.
        check(core.latest_run(agent)[0] == run_dir, "the ask run is not the latest run")
        cli = subprocess.run([sys.executable, str(CLI), "--config", str(tmp / "c.json"), "--state", str(tmp / "s.json"),
                              "--registry", str(registry), "ask", "proj", "project-manager", "and", "0113?"],
                             capture_output=True, text=True)
        check(cli.returncode == 1 and "not configured" in cli.stderr, f"CLI ask without an engine did not fail cleanly: {cli}")


def test_dispatch_log() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {"triggerSchedule": "0 * * * *"}})
        log = tmp / "dispatch.jsonl"
        config = {**config, "dispatchLog": str(log)}
        events = lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
        state = core.empty_state()
        core.tick(config, state, registry, at(-1, "20:00"))
        check([e["event"] for e in events()] == ["intensity", "decision"] and events()[1]["action"] == "baseline", f"first tick not logged: {events()}")

        # Held by an off override for three ticks: the wait is logged once, not per tick.
        state["override"] = {"intensity": "off", "until": None}
        for minute in ("21:05", "21:06", "21:07"):
            core.tick(config, state, registry, at(-1, minute))
        waits = [e for e in events() if e.get("action") == "wait"]
        check(len(waits) == 1 and "no free agent slot" in waits[0]["reason"], f"wait not logged exactly once: {events()}")
        check(events()[-2]["event"] == "intensity" and events()[-2]["intensity"] == "off", f"intensity change not logged: {events()}")

        # Released: it fires, the run starts, and the next tick logs its end once.
        state["override"] = None
        core.tick(config, state, registry, at(-1, "21:08"))
        start = [e for e in events() if e["event"] == "run.start"]
        check(len(start) == 1 and start[0]["agent"] == "project-manager" and start[0]["runDir"], f"run.start not logged: {events()}")
        run_dir = Path(start[0]["runDir"])
        run = dict(state["running"][0])
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.1)
        core.tick(config, state, registry, at(-1, "21:09"))
        # Reaped again (status reaps without saving state): the end is not logged twice.
        core.reap({**core.empty_state(), "running": [run]}, config)
        ends = [e for e in events() if e["event"] == "run.end"]
        check(len(ends) == 1 and ends[0]["outcome"] == "failed" and ends[0]["exitCode"] == "0", f"run.end wrong (fake engine writes no report): {ends}")

        # A run whose engine reported usage carries it into meta.json and the log.
        (run_dir / "output.json").write_text(json.dumps({"result": "ok", "total_cost_usd": 1.5, "num_turns": 3, "duration_ms": 900,
                                                          "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 30}}))
        usage = core.run_usage(run_dir)
        check(usage == {"inputTokens": 10, "cacheCreationTokens": 0, "cacheReadTokens": 30, "outputTokens": 20,
                        "costUsd": 1.5, "turns": 3, "durationMs": 900}, f"usage not read: {usage}")

        # Cursor camelCase tokens, agy cache_read_tokens, modelUsage cost fallback, and dsh NDJSON.
        (run_dir / "output.json").write_text(json.dumps({
            "type": "result", "duration_ms": 1200,
            "usage": {"inputTokens": 500, "outputTokens": 40, "cacheReadTokens": 1000, "cacheWriteTokens": 25},
        }))
        check(core.run_usage(run_dir) == {
            "inputTokens": 500, "cacheCreationTokens": 25, "cacheReadTokens": 1000, "outputTokens": 40,
            "costUsd": None, "turns": None, "durationMs": 1200,
        }, f"cursor camelCase usage wrong: {core.run_usage(run_dir)}")

        (run_dir / "output.json").write_text(json.dumps({
            "duration_seconds": 2.5, "num_turns": 1,
            "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 80},
        }))
        check(core.run_usage(run_dir) == {
            "inputTokens": 100, "cacheCreationTokens": 0, "cacheReadTokens": 80, "outputTokens": 10,
            "costUsd": None, "turns": 1, "durationMs": 2500,
        }, f"agy cache_read_tokens usage wrong: {core.run_usage(run_dir)}")

        (run_dir / "output.json").write_text(json.dumps({
            "total_cost_usd": None,
            "modelUsage": {"a": {"costUSD": 0.25}, "b": {"costUSD": 0.5}},
            "usage": {"output_tokens": 5},
        }))
        check(core.run_usage(run_dir)["costUsd"] == 0.75, f"modelUsage cost fallback failed: {core.run_usage(run_dir)}")

        (run_dir / "output.json").write_text("\n".join([
            json.dumps({"type": "session", "sessionId": "s-1"}),
            json.dumps({"type": "status", "phase": "step_end", "usage": {"inputTokens": 60, "outputTokens": 7, "cacheReadTokens": 40, "cacheWriteTokens": 3}}),
            json.dumps({"type": "status", "phase": "turn_end"}),
            json.dumps({"type": "final", "costUsd": 0.02}),
        ]) + "\n")
        check(core.run_usage(run_dir) == {
            "inputTokens": 60, "cacheCreationTokens": 3, "cacheReadTokens": 40, "outputTokens": 7,
            "costUsd": 0.02, "turns": 1, "durationMs": None,
        }, f"dsh usage wrong: {core.run_usage(run_dir)}")


def finished_run(tmp: Path, name: str, code: str, report: str | None) -> dict:
    run_dir = tmp / "proj" / ".ana" / "runs" / name
    run_dir.mkdir(parents=True)
    (run_dir / "exit_code").write_text(code + "\n")
    (run_dir / "stderr.log").write_text("boom: the engine fell over\n")
    if report is not None:
        (run_dir / "report.md").write_text(report)
    return {"project": "proj", "agent": "project-manager", "runDir": str(run_dir), "pid": 999999, "trigger": "manual"}


def test_reap_posts_to_inbox() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        log = tmp / "posts.jsonl"
        inbox = tmp / "fake-inbox"
        inbox.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            f"open({str(log)!r}, 'a').write(json.dumps({{'args': sys.argv[1:], 'request': json.loads(sys.stdin.read())}}) + '\\n')\n"
            "print(json.dumps({'entry': 'ib-test', 'state': 'open'}))\n"
        )
        inbox.chmod(0o755)
        config = {**CONFIG, "inbox": [str(inbox)]}
        ok = finished_run(tmp, "a-ok", "0", "# Report\n\nAssessed 42 items; plan in .ana/plans.\n\nMore detail.\n")
        bad = finished_run(tmp, "b-bad", "1", None)
        (Path(bad["runDir"]) / "output.json").write_text(json.dumps({"result": "I could not finish."}))
        state = {**core.empty_state(), "running": [ok, bad]}
        core.reap(state, config)
        posts = [json.loads(line) for line in log.read_text().splitlines()]
        check(len(posts) == 2, f"expected one post per finished run: {posts}")
        first, second = posts
        check(first["args"][:3] == ["post", "--script", "autopilot"] and first["args"][-1] == str(tmp / "proj"), f"post args wrong: {first['args']}")
        check(first["request"]["title"] == "proj/project-manager finished: Assessed 42 items; plan in .ana/plans.", f"ok title wrong: {first['request']}")
        check("manual" not in first["request"]["title"] and "Trigger: manual" in first["request"]["detail"],
              f"trigger leaked into title or missing from detail: {first['request']}")
        check(first["request"]["summary"] == "Assessed 42 items; plan in .ana/plans.", f"summary is not the first line: {first['request']}")
        check("More detail." in first["request"]["detail"] and ok["runDir"] in first["request"]["detail"], "detail lacks the report or run folder")
        check(first["request"]["priority"] == "low", "a clean run is not low priority")
        check("failed" in second["request"]["title"] and second["request"]["priority"] == "normal", f"failed run not flagged: {second['request']}")
        check("boom: the engine fell over" in second["request"]["summary"], "failed run summary lacks the stderr tail")
        check(json.loads((Path(ok["runDir"]) / "meta.json").read_text())["inboxPost"] == "ib-test", "entry id not recorded")

        # Already posted: a second reap of the same run (e.g. status, then the daemon) does not post again.
        core.reap({**core.empty_state(), "running": [ok]}, config)
        check(len(log.read_text().splitlines()) == 2, "a run was posted twice")

        # A report with no gist falls back to its first line, never the engine's last message or 1500 chars.
        result = finished_run(tmp, "d-result", "0", "- Read the index\n- Read 40 issues\n")
        (Path(result["runDir"]) / "output.json").write_text(json.dumps({"result": "Plan written; top five are 0062, 0113."}))
        core.reap({**core.empty_state(), "running": [result]}, config)
        last = json.loads(log.read_text().splitlines()[-1])["request"]
        check(last["summary"] == "Read the index", f"fallback used engine result instead of report first line: {last}")
        check("- Read 40 issues" in last["detail"], "detail lost the report")

        # Unstructured multi-line and overlong reports without a gist fall back to the first line, capped at 300 chars.
        plain = finished_run(tmp, "e-plain", "0", "First plain line.\nSecond plain line.\nThird plain line.\n")
        core.reap({**core.empty_state(), "running": [plain]}, config)
        plain_req = json.loads(log.read_text().splitlines()[-1])["request"]
        check(plain_req["summary"] == "First plain line.", f"multi-line fallback did not pick first line: {plain_req}")

        overlong_line = "Long outcome line " + ("x" * 600)
        long_run = finished_run(tmp, "f-long", "0", overlong_line + "\n\nMore detail.\n")
        core.reap({**core.empty_state(), "running": [long_run]}, config)
        long_req = json.loads(log.read_text().splitlines()[-1])["request"]
        check(len(long_req["summary"]) <= 300 and long_req["summary"].startswith("Long outcome line "),
              f"fallback summary exceeded 300 chars: {len(long_req['summary'])}")

        # Explicit two-line gist: outcome in title, gist in summary, trigger and engine/model only in detail.
        gist_run = finished_run(
            tmp,
            "g-gist",
            "0",
            "Shipped 0458 and restarted the server.\nNothing for you.\n\nMerged tn/feat/0458 and ran tests.\n",
        )
        gist_meta = {"exitCode": "0", "trigger": "1 ready item assigned to it; claude/claude-opus-5-5",
                     "engine": "claude", "model": "claude-opus-5-5"}
        gist_post = core.run_post(gist_run, gist_meta)
        check("proj" in gist_post["title"] and "project-manager" in gist_post["title"]
              and "Shipped 0458" in gist_post["title"], f"gist title missing project, agent or outcome: {gist_post}")
        check("claude/claude-opus-5-5" not in gist_post["title"] and "assigned to it" not in gist_post["title"],
              f"trigger/model leaked into title: {gist_post}")
        check("claude/claude-opus-5-5" not in gist_post["summary"] and "assigned to it" not in gist_post["summary"],
              f"trigger/model leaked into summary: {gist_post}")
        check("Trigger: 1 ready item assigned to it; claude/claude-opus-5-5" in gist_post["detail"]
              and "Model: claude/claude-opus-5-5" in gist_post["detail"]
              and "Merged tn/feat/0458" in gist_post["detail"],
              f"detail missing trigger, model, or full report: {gist_post}")
        check(gist_post["summary"] == "Shipped 0458 and restarted the server.\nNothing for you."
              and len(gist_post["summary"]) <= 300, f"gist summary wrong: {gist_post}")

        # Overlong explicit gist keeps total summary <= 300 chars and retains the needs-you line.
        long_gist_run = finished_run(
            tmp,
            "h-long-gist",
            "0",
            ("Merged 0458 and verified " + ("every single detail " * 18)).strip()
            + "\nAnswer ib-wup5 for 0433.\n\nDetails.\n",
        )
        long_gist_post = core.run_post(long_gist_run, {"exitCode": "0", "trigger": "manual"})
        check(len(long_gist_post["summary"]) <= 300 and "ib-wup5" in long_gist_post["summary"],
              f"long gist dropped needs-you or exceeded 300 chars: {long_gist_post}")

        # Fixture from am-videos run 20261212-102654-shipper: summary names outcome + ib-wup5, <= 300 chars.
        shipper_report = (
            "# Shipper run 2026-12-12 10:27\n\n"
            "- **Nothing shipped.** No merge, no reload, no worktree removed. I never got the claim on `repo/`, so nothing there was touched.\n"
            "- **0462 deferred 15 min (until 10:43).** At 10:24 a reviewer live check of 0458 (session 15d9a976) claimed the main checkout. `dispatchAttempts` was already 3, which by the letter of my role means asking you. I deferred instead: you answered \"retry\" at 10:25, and this is a new, short claim held by someone else, not the old 7-hour hold. If the next run finds it busy again, it will ask you (attempt counter is now 4).\n"
            "- **0433 is with you again, inbox ib-wup5** (http://localhost:8797/e/ib-wup5). Your answer to ib-8vn9 was \"why cant you? the shipper should be able to, right?\" `.ana/boundaries.md` (*Never without a human*) says the shipper does not merge a branch that adds a migration, and an inbox comment doesn't change the boundaries. The new question asks you to add an exception that names the order (merge, migrate, reload), or to merge it yourself, or to hold it. I read the migration: one new table, nullable `config_id` on `nodes` and `interactions`, one index. It drops nothing.\n"
            "- **Unsure:** whether skipping the \"at 3 attempts, ask\" step on 0462 was what you wanted. I judged that your \"retry\" reset the count.\n"
        )
        shipper_dir = tmp / "am-videos" / ".ana" / "runs" / "20261212-102654-shipper"
        shipper_dir.mkdir(parents=True)
        (shipper_dir / "report.md").write_text(shipper_report)
        shipper_run = {
            "project": "am-videos", "agent": "shipper", "runDir": str(shipper_dir),
            "pid": 999999, "trigger": "2 ready items assigned to it; claude/claude-opus-5-5",
        }
        shipper_meta = {"exitCode": "0", "engine": "claude", "model": "claude-opus-5-5",
                        "trigger": "2 ready items assigned to it; claude/claude-opus-5-5"}
        shipper_post = core.run_post(shipper_run, shipper_meta)
        check("am-videos" in shipper_post["title"] and "shipper" in shipper_post["title"]
              and "nothing shipped" in shipper_post["title"].lower(),
              f"shipper fixture title wrong: {shipper_post}")
        check("claude/claude-opus-5-5" not in shipper_post["title"] and "2 ready items" not in shipper_post["title"],
              f"shipper fixture title kept trigger/model: {shipper_post}")
        check("nothing shipped" in shipper_post["summary"].lower() and "ib-wup5" in shipper_post["summary"]
              and len(shipper_post["summary"]) <= 300,
              f"shipper fixture summary wrong ({len(shipper_post['summary'])} chars): {shipper_post['summary']}")
        check(shipper_report.strip() in shipper_post["detail"]
              and "Trigger: 2 ready items assigned to it; claude/claude-opus-5-5" in shipper_post["detail"]
              and "Model: claude/claude-opus-5-5" in shipper_post["detail"],
              f"shipper fixture detail missing report, trigger, or model: {shipper_post}")

        # An unreachable inbox is recorded, not raised: the daemon keeps going.
        broken = {**CONFIG, "inbox": [str(tmp / "missing-inbox")]}
        third = finished_run(tmp, "c-third", "0", "done\n")
        core.reap({**core.empty_state(), "running": [third]}, broken)
        check(json.loads((Path(third["runDir"]) / "meta.json").read_text())["inboxPost"].startswith("error:"), "inbox failure not recorded")


def test_assignment_and_hand_over() -> None:
    """A ready item waits for its assignee: the worker leaves one handed to the manager, the manager fires on
    it at once and keeps its own schedule, a run that leaves its item in progress has it put back, an item
    past the hand-over limit goes to Tiago, and his answer sends it back to whoever asked."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "project-manager": {"triggerAssigned": "true", "triggerSchedule": "0 20 * * 0"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"

        def item(slug: str, **meta) -> Path:
            path = issues / f"{meta['id']}-{slug}.md"
            path.write_text(core.ana_items.dump({"title": slug, **meta}, "\nnotes\n"))
            return path

        def decide(when: datetime) -> dict:
            return {d.agent: d for d in core.tick(config, state, registry, when, dry_run=True)}

        state = core.empty_state()
        handed = item("handed", id="0001", state="ready", assignee="project-manager", handedBy="worker", handoffs="1")
        got = decide(at(-1, "19:00"))
        check(got["proj/worker"].action == "skip", f"the worker took an item handed to the manager: {got}")
        check(got["proj/project-manager"].action == "fire" and "assigned to it" in got["proj/project-manager"].reason,
              f"the manager did not fire on its item: {got}")
        run = core.dispatch(config, state, core.find_agent(registry, "proj", "project-manager"), at(-1, "19:00"), "x", True, items=["0001"])
        check(run["items"] == ["0001"], f"the run was not told its items: {run}")
        text = core.run_context(core.find_agent(registry, "proj", "project-manager"), tmp / "run", ["0001"])
        check("started for item 0001" in text, "the preamble does not name the run's item")
        check("Taking and handing over items" in text, "the preamble does not carry the hand-over protocol")
        check("## The item log" in text and "leaves the date for Tiago" in text, "the preamble does not carry the item log")

        # Its item unchanged since its last run, the manager still runs on its schedule.
        state["lastItems"]["proj/project-manager"] = core.items_fingerprint([handed])
        state["lastFired"]["proj/project-manager"] = at(-2, "21:00").isoformat()
        got = decide(at(-1, "19:30"))
        check(got["proj/project-manager"].action == "wait", f"refired on an unchanged item: {got}")
        got = decide(at(-1, "20:01"))
        check(got["proj/project-manager"].action == "fire" and "due" in got["proj/project-manager"].reason,
              f"the Sunday schedule was lost to the assigned trigger: {got}")

        # An unassigned ready item is the worker's; the manager has none assigned.
        handed.unlink()
        item("free", id="0002", state="ready")
        state["lastFired"]["proj/project-manager"] = at(-1, "20:00").isoformat()
        got = decide(at(-1, "20:30"))
        check(got["proj/worker"].action == "fire" and got["proj/project-manager"].action == "skip", f"unassigned item misrouted: {got}")
        check(core.waiting_items(root, "worker", assigned_only=False), "the worker does not see its unassigned item")

        # A run that ends with its item still in progress has it put back, counted, and Tiago told.
        inbox_log = tmp / "inbox.log"
        answer = tmp / "answer.json"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
verb = sys.argv[1]
if verb == "get":
    print(open({str(answer)!r}).read() if __import__("os").path.exists({str(answer)!r}) else json.dumps({{"id": sys.argv[2], "answer": None}}))
else:
    open({str(inbox_log)!r}, "a").write(json.dumps({{"verb": verb, **json.loads(sys.stdin.read())}}) + "\\n")
    print(json.dumps({{"entry": "ib-7"}}))
""")
        inbox.chmod(0o755)
        config["inbox"] = [str(inbox)]
        core.ana_items.take(issues, "0002", "worker", "20261122-2030-worker")
        run_dir = root / ".ana" / "runs" / "20261122-2030-worker"
        run_dir.mkdir(parents=True)
        (run_dir / "exit_code").write_text("0\n")
        (run_dir / "report.md").write_text("ran out of turns\n")
        core.save_json(run_dir / "meta.json", {})
        state["running"] = [{"project": "proj", "agent": "worker", "runDir": str(run_dir), "pid": 1, "sessionId": "s"}]
        core.reap(state, config)
        meta = core.ana_items.read(issues / "0002-free.md")
        check((meta["state"], meta["assignee"], meta.get("handoffs"), meta.get("takenBy")) == ("ready", "worker", "1", None),
              f"a stalled item was not put back: {meta}")
        posts = [json.loads(line) for line in inbox_log.read_text().splitlines()]
        check(any("left 0002 in progress" in p["title"] for p in posts), f"Tiago was not told of the stalled item: {posts}")
        check(json.loads((run_dir / "meta.json").read_text()).get("itemsReset") == ["0002"], "the reset is not in the run record")

        # Past the hand-over limit it goes to Tiago, with a question; his answer sends it back.
        config.pop("engines")  # route only: no agent may start in these ticks
        (issues / "0002-free.md").unlink()
        item("odd", id="0004", state="ready", assignee="worker", handoffs="two")
        core.route_items(config, "proj", root)  # a hand-edited count that is not a number must not crash the tick
        check(core.ana_items.read(issues / "0004-odd.md")["state"] == "ready", "a non-numeric count was routed")
        (issues / "0004-odd.md").unlink()
        item("bouncing", id="0003", state="ready", assignee="project-manager", handedBy="worker", handoffs="3",
             errorSlug="unknown", errorAttempts="2")
        core.route_items(config, "proj", root)
        meta = core.ana_items.read(issues / "0003-bouncing.md")
        check((meta["state"], meta["assignee"], meta["handedBy"], meta.get("inbox")) == ("ready", "human", "project-manager", "ib-7"),
              f"an item past the limit was not sent to Tiago: {meta}")
        check("errorAttempts" not in meta and "errorSlug" not in meta,
              f"sending it to Tiago kept the error-registry attempt count, so his answer would not start fresh: {meta}")
        asks = [json.loads(line) for line in inbox_log.read_text().splitlines() if json.loads(line)["verb"] == "ask"]
        check(asks and asks[-1]["control"]["type"] == "choice" and asks[-1]["title"].endswith("?")
              and len(asks[-1]["title"]) <= 80 and not asks[-1]["title"].startswith(("0003", "proj"))
              and "bouncing" in asks[-1]["detail"] and "notes" in asks[-1]["detail"]
              and not asks[-1]["detail"].startswith("Item: /"),
              f"unexpected handoff limit question: {asks}")
        core.route_items(config, "proj", root)
        check(core.ana_items.read(issues / "0003-bouncing.md")["assignee"] == "human", "routed back before he answered")
        answer.write_text(json.dumps({"id": "ib-7", "answer": {"value": "split it in two", "via": "web"}}))
        core.route_items(config, "proj", root)
        meta = core.ana_items.read(issues / "0003-bouncing.md")
        check((meta["state"], meta["assignee"], meta["handoffs"], meta.get("answered"), meta.get("inbox"), meta.get("handedBy"))
              == ("ready", "project-manager", "0", "ib-7", None, None), f"the answer did not send it back: {meta}")
        check("| ready | alongside | project-manager |" in (issues / "index.md").read_text(), "the index was not refreshed with the assignee")

        # A split whose parts are all done is closed, and a closed split can finish its own parent.
        item("epic", id="0020", state="split")
        item("sub", id="0021", state="split", parent="0020")
        (issues / "closed").mkdir(exist_ok=True)
        (issues / "closed" / "0022-leaf.md").write_text(core.ana_items.dump({"id": "0022", "title": "leaf", "state": "done", "parent": "0021"}, "\n"))
        core.route_items(config, "proj", root)
        check((issues / "closed" / "0021-sub.md").is_file() and (issues / "closed" / "0020-epic.md").is_file(),
              f"finished splits not closed: {sorted(p.name for p in issues.rglob('*.md'))}")


def test_inbox_followup_dispatch() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
        })
        path = root / ".ana" / "issues" / "0001-question.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "Question", "state": "ready", "assignee": "human",
            "handedBy": "worker", "inbox": "ib-7",
        }, "\n"))
        response = tmp / "entry.json"
        config["inbox"] = [sys.executable, "-c", f"print(open({str(response)!r}).read())"]
        entry = {"id": "ib-7", "state": "open", "asker": {"agent": "reviewer"}, "answer": None,
                 "thread": [{"type": "followup", "seq": 42, "text": "Please explain the second option."}]}
        response.write_text(json.dumps(entry))
        state = core.empty_state()

        def tick(*, dry_run=False):
            return core.tick(config, state, registry, at(-1, "20:00"), dry_run=dry_run)

        with patch.object(core, "dispatch") as dispatch:
            check(actions(tick(dry_run=True)).get("proj/reviewer") == "fire", "dry run did not see the follow-up")
            with patch.object(core, "max_agents", return_value=0):
                check(actions(tick()).get("proj/reviewer") == "wait", "follow-up bypassed the slot limit")
            check(not dispatch.called and "inboxFollowup" not in core.ana_items.read(path),
                  "dry run or a full scheduler consumed the follow-up")
            tick()
            check(dispatch.call_count == 1, f"expected one follow-up launch: {dispatch.call_args_list}")
            agent = dispatch.call_args.args[2]
            goal = dispatch.call_args.kwargs["goal"]
            check(agent.name == "reviewer" and "Please explain the second option." in goal, f"wrong launch: {agent.name}, {goal}")
            prompt = core.run_context(agent, tmp / "run", goal=goal)
            for expected in ("0001", "agt inbox update ib-7", "agt inbox reply ib-7", "keep the item waiting"):
                check(expected in prompt, f"follow-up preamble missing {expected!r}: {prompt}")
            meta = core.ana_items.read(path)
            check((meta["assignee"], meta["inbox"], meta["inboxFollowup"]) == ("human", "ib-7", "42"),
                  f"follow-up changed the hand-over or missed its sequence: {meta}")
            state = core.empty_state()
            tick()
            check(dispatch.call_count == 1, f"follow-up ran twice: {dispatch.call_args_list}")

            entry["asker"] = {}
            entry["thread"] += [{"type": "reply", "seq": 43, "text": "Agent reply"},
                                {"type": "followup", "seq": 44, "text": "Second request"}]
            response.write_text(json.dumps(entry))
            tick()
            check(dispatch.call_count == 2 and dispatch.call_args.args[2].name == "worker",
                  f"did not fall back to handedBy: {dispatch.call_args_list}")

            entry["thread"].append({"type": "followup", "seq": 45, "text": "Superseded by answer"})
            entry["answer"] = {"value": "continue"}
            entry["state"] = "answered"
            response.write_text(json.dumps(entry))
            tick()
            check(dispatch.call_count == 3 and dispatch.call_args.kwargs.get("items") == ["0001"],
                  f"answer should start a normal item run: {dispatch.call_args_list}")
            meta = core.ana_items.read(path)
            check(meta.get("answered") == "ib-7" and "inboxFollowup" not in meta, f"answer route failed: {meta}")


def test_inbox_followup_launch_failure() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"reviewer": {"triggerAssigned": "true"}})
        path = root / ".ana" / "issues" / "0001-question.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "Question", "state": "ready", "assignee": "human",
            "handedBy": "reviewer", "inbox": "ib-7", "inboxFollowup": "41",
        }, "\n"))
        entry = {"id": "ib-7", "state": "open", "answer": None,
                 "thread": [{"type": "followup", "seq": 42, "text": "Please explain."}]}
        config["inbox"] = [sys.executable, "-c", f"print({json.dumps(entry)!r})"]
        now = at(-1, "20:00")
        real_popen = subprocess.Popen
        attempts = []

        def popen(cmd, *args, **kwargs):
            if cmd[0] != "/bin/sh":
                return real_popen(cmd, *args, **kwargs)
            attempts.append(cmd)
            if len(attempts) == 1:
                raise OSError("simulated process creation failure")
            (Path(cmd[3]) / "exit_code").write_text("0\n")
            return SimpleNamespace(pid=12345)

        with patch.object(subprocess, "Popen", side_effect=popen):
            first = core.tick(config, core.empty_state(), registry, now)
            check(actions(first).get("proj/reviewer") == "skip" and len(attempts) == 1,
                  f"expected the simulated launch failure: {first}")
            check(core.ana_items.read(path)["inboxFollowup"] == "41",
                  "failed process creation consumed the follow-up")

            state = core.empty_state()
            second = core.tick(config, state, registry, now + timedelta(minutes=1))
            check(actions(second).get("proj/reviewer") == "fire" and len(state["running"]) == 1,
                  f"the next tick did not start the run: {second}")
            check(core.ana_items.read(path)["inboxFollowup"] == "42", "retry did not record the sequence")
            core.tick(config, core.empty_state(), registry, now + timedelta(minutes=2))
            check(len(attempts) == 2, f"expected one failure and one successful launch, got {len(attempts)} attempts")

            entry["thread"].append({"type": "followup", "seq": 43, "text": "One more question."})
            config["inbox"] = [sys.executable, "-c", f"print({json.dumps(entry)!r})"]
            state = core.empty_state()
            with patch.object(core, "persist_state", side_effect=OSError("simulated state write failure")):
                third = core.tick(config, state, registry, now + timedelta(minutes=3))
            check(actions(third).get("proj/reviewer") == "fire" and len(state["running"]) == 1
                  and any("bookkeeping failed: simulated state write failure" in decision.reason for decision in third),
                  f"expected a bookkeeping failure after process creation: {third}")
            check(core.ana_items.read(path)["inboxFollowup"] == "43",
                  "bookkeeping failure released the reservation after process creation")
            core.tick(config, core.empty_state(), registry, now + timedelta(minutes=4))
            check(len(attempts) == 3, "the follow-up launched again after a bookkeeping failure")


def test_answer_returns_item_to_asker() -> None:
    """A shipper that asked Tiago gets the item back ready when he answers; no state to resume."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"shipper": {"triggerAssigned": "true"}})
        issues = root / ".ana" / "issues"
        answer = tmp / "answer.json"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
verb = sys.argv[1]
if verb == "get":
    print(open({str(answer)!r}).read() if __import__("os").path.exists({str(answer)!r}) else json.dumps({{"id": sys.argv[2], "answer": None}}))
else:
    print(json.dumps({{"entry": "ib-9"}}))
""")
        inbox.chmod(0o755)
        config["inbox"] = [str(inbox)]
        config["engines"] = {}
        (issues / "0012-x.md").write_text(core.ana_items.dump({
            "id": "0012", "title": "x", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
            "dispatchAttempts": "3", "dispatchDeferReason": "dirty master",
            "dispatchAfter": "2099-01-01T00:00:00",
        }, "\n"))
        core.ana_items.hand_over(issues, "0012", "shipper", "human", inbox="ib-9",
                                 blocked_by="inbox ib-9 — which source")
        meta = core.ana_items.read(issues / "0012-x.md")
        check(
            (meta["state"], meta["assignee"]) == ("ready", "human") and "resumeState" not in meta and "dispatchAfter" not in meta,
            f"hand-over to human: {meta}",
        )
        check(meta.get("dispatchAttempts") == "3" and meta.get("dispatchDeferReason") == "dirty master",
              f"defer record not kept on hand-over: {meta}")
        answer.write_text(json.dumps({"id": "ib-9", "answer": {"value": "committed", "via": "web"}}))
        state = core.empty_state()
        state["lastItems"] = {"proj/shipper": "stale-fingerprint"}
        core.route_items(config, "proj", root, state=state)
        meta = core.ana_items.read(issues / "0012-x.md")
        check(meta["state"] == "ready", f"answer did not make it ready: {meta}")
        check(meta.get("assignee") == "shipper", f"assignee: {meta}")
        check("dispatchAfter" not in meta and "dispatchAttempts" not in meta, f"defer not cleared: {meta}")
        check("resumeState" not in meta, f"resumeState left: {meta}")
        check("proj/shipper" not in state.get("lastItems", {}), f"lastItems not cleared: {state.get('lastItems')}")
        check("blockedBy" not in meta, f"the answered route left blockedBy: {meta}")


def test_human_assignee_without_inbox_is_not_routed() -> None:
    """A ready item for human with a blockedBy line and no inbox stays put; no assigned agent is launched."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "shipper": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"
        path = issues / "0001-task.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "Task", "state": "ready", "assignee": "human",
            "blockedBy": "grade the cuts in Evaluate", "handedBy": "worker",
        }, "\nnotes\n"))
        before = path.read_bytes()
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
print(json.dumps({{"id": sys.argv[2] if len(sys.argv) > 2 else "ib-0", "answer": None}}))
""")
        inbox.chmod(0o755)
        config = {**config, "inbox": [str(inbox)]}
        core.route_items(config, "proj", root)
        check(path.read_bytes() == before, f"route_items changed a human task with no inbox: {path.read_text()}")
        decisions = core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True)
        launched = [d for d in decisions if d.action == "fire"]
        check(not launched, f"a human task with no inbox launched an agent: {[(d.agent, d.reason) for d in launched]}")
        check(path.read_bytes() == before, f"the dispatch decision changed the item: {path.read_text()}")


def test_answered_route_writes_no_human_reason() -> None:
    """An answered question going back to the asker clears blockedBy and does not write humanReason."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true"}})
        issues = root / ".ana" / "issues"
        answer = tmp / "answer.json"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
verb = sys.argv[1]
if verb == "get":
    print(open({str(answer)!r}).read() if __import__("os").path.exists({str(answer)!r}) else json.dumps({{"id": sys.argv[2], "answer": None}}))
else:
    print(json.dumps({{"entry": "ib-9"}}))
""")
        inbox.chmod(0o755)
        config["inbox"] = [str(inbox)]
        config["engines"] = {}
        path = issues / "0001-ask.md"
        path.write_text(core.ana_items.dump({
            "id": "0001", "title": "Ask", "state": "ready", "assignee": "human",
            "handedBy": "worker", "inbox": "ib-9",
            "blockedBy": "inbox ib-9 — which source",
        }, "\nnotes\n"))
        answer.write_text(json.dumps({"id": "ib-9", "answer": {"value": "work", "via": "web"}}))
        core.route_items(config, "proj", root)
        meta = core.ana_items.read(path)
        check(meta.get("assignee") == "worker" and meta.get("answered") == "ib-9",
              f"answered route did not return the item: {meta}")
        check("blockedBy" not in meta, f"answered route left blockedBy: {meta}")
        check("humanReason" not in meta, f"answered route wrote humanReason: {meta}")


def test_handoff_limit_writes_blocked_by() -> None:
    """Past the hand-over limit, blockedBy names the posted question, or the limit when the post fails."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true"}})
        issues = root / ".ana" / "issues"
        inbox_log = tmp / "inbox.log"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
verb = sys.argv[1]
if verb == "get":
    print(json.dumps({{"id": sys.argv[2], "answer": None}}))
else:
    open({str(inbox_log)!r}, "a").write(json.dumps({{"verb": verb, **json.loads(sys.stdin.read())}}) + "\\n")
    print(json.dumps({{"entry": "ib-x1"}}))
""")
        inbox.chmod(0o755)
        config = {**config, "inbox": [str(inbox)], "engines": {}}
        (issues / "0003-bouncing.md").write_text(core.ana_items.dump({
            "id": "0003", "title": "Bouncing item", "state": "ready", "assignee": "worker", "handoffs": "3",
        }, "\n# 0003 — Bouncing item\n"))
        core.route_items(config, "proj", root)
        meta = core.ana_items.read(issues / "0003-bouncing.md")
        asks = [json.loads(line) for line in inbox_log.read_text().splitlines()]
        title = " ".join(asks[-1]["title"].split())
        check(meta.get("inbox") == "ib-x1" and meta.get("blockedBy") == f"inbox ib-x1 — {title}",
              f"limit route blockedBy wrong: {meta} title={title!r}")

        fail_inbox = tmp / "fail-inbox"
        fail_inbox.write_text(f"""#!{sys.executable}
import sys
sys.exit(1)
""")
        fail_inbox.chmod(0o755)
        (issues / "0004-stuck.md").write_text(core.ana_items.dump({
            "id": "0004", "title": "Stuck item", "state": "ready", "assignee": "worker", "handoffs": "3",
        }, "\n"))
        core.route_items({**config, "inbox": [str(fail_inbox)]}, "proj", root)
        meta = core.ana_items.read(issues / "0004-stuck.md")
        check(meta.get("assignee") == "human" and meta.get("blockedBy") == "hand-over limit reached",
              f"failed post did not write the limit line: {meta}")


def test_agent_templates() -> None:
    """Every template loads as a valid agent once copied, starts off, and is never overwritten."""
    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {})
        names = sorted(p.parent.name for p in (HERE.parent / "agent-layer" / "templates" / "agents").glob("*/agent.md"))
        check(names == ["coordinator", "designer", "finder", "issue-writer", "planner", "project-manager", "reviewer", "shipper", "visual-bug-finder", "worker"], f"templates: {names}")
        for name in names:
            out = subprocess.run([sys.executable, str(ana), "agent", "add", name, "--dir", str(root), "--project", "demo"], capture_output=True, text=True)
            check(out.returncode == 0, f"add {name} failed: {out.stderr}")
        again = subprocess.run([sys.executable, str(ana), "agent", "add", "worker", "--dir", str(root)], capture_output=True, text=True)
        check(again.returncode == 1 and "never overwritten" in again.stderr, f"an existing agent was overwritten: {again}")
        loaded = core.load_agents("proj", root)
        check(sorted(a.name for a in loaded) == names, f"not all loaded: {[a.name for a in loaded]}")
        for agent in loaded:
            check(not agent.problems, f"template {agent.name} is broken: {agent.problems}")
            check(agent.meta.get("enabled") == "false", f"template {agent.name} does not start off")
            check("$project" not in agent.prompt and "for demo" in agent.prompt, f"{agent.name}: project name not filled in")
            origin = json.loads((agent.path.parent / "template.json").read_text())
            check(origin["template"] == agent.name and len(origin["sha256"]) == 64, f"origin not recorded: {origin}")
            if agent.name in ("worker", "reviewer"):
                check("`reviewMode`" in agent.prompt and "`issue`, or missing" in agent.prompt and "`pull-request`" in agent.prompt,
                      f"template {agent.name} does not read reviewMode")
                check("handoffMode" not in agent.prompt, f"template {agent.name} still names handoffMode")
            if agent.name == "worker":
                for needle in ("Completed-work report", "Intended outcome", "Before / after", "ana issue report-post",
                               "--attach", "worker finished", "not shipped", "corrective-issue.md", "deferred"):
                    check(needle in agent.prompt, f"template worker missing completed-work {needle!r}")
            if agent.name == "reviewer":
                check("`shipMode`" in agent.prompt and "reviewMode: human" not in agent.prompt,
                      f"template reviewer still uses reviewMode for approval")
                check("completed-work" in agent.prompt and "inbox artifacts" in agent.prompt,
                      "template reviewer does not consume completed-work evidence")
                for needle in ("ana issue verdict <id> fail", "ana issue verdict <id> pass --approve",
                               "ana issue verdict <id> pass`", "ana issue approve <id>", "assignee: human"):
                    check(needle in agent.prompt, f"template reviewer missing {needle!r}")
                check("allowedTools" not in agent.meta, "template reviewer still lists allowedTools")
                check("Leave `state: review` so the shipper ships" not in agent.prompt, "template reviewer still leaves approved items in review")
            if agent.name == "worker":
                check("ana issue review <id>" in agent.prompt and "allowedTools" not in agent.meta,
                      "template worker missing review handoff or still lists allowedTools")
                check("and set `state: review`" not in agent.prompt, "template worker still sets state review by hand")
            check(agent.problems == [], f"template {agent.name} has problems: {agent.problems}")
            if agent.name == "worker":
                check(agent.flag("triggerAssigned") and agent.flag("takesUnassigned"), f"template worker routing: {agent.meta}")
            if agent.name == "shipper":
                check(agent.flag("triggerAssigned") and "assignee: shipper" in agent.prompt,
                      f"template shipper does not wait on ready items assigned to it: {agent.meta}")
                check("--to human --inbox" in agent.prompt, "template shipper leaves a ship-blocked item ready for itself")
                check("leave state `review`" not in agent.prompt, "template shipper still parks soft stops in review")
            if agent.name == "visual-bug-finder":
                check(agent.meta.get("triggerSchedule") in ("daily", "daily@09:00") or
                      expand_schedule(agent.meta.get("triggerSchedule", "")) == "0 9 * * *",
                      f"finder schedule: {agent.meta.get('triggerSchedule')}")
                for needle in (".ana/app-map.md", "visualBugFinder.promotion", "inbox-all",
                               "tags: visual", "state: backlog", "Playwright", "Never", "app map"):
                    check(needle in agent.prompt or needle.lower() in agent.prompt.lower(),
                          f"template visual-bug-finder missing {needle!r}")
        check(core.tick(config, core.empty_state(), registry, at(-1, "21:00"), dry_run=True) == [], "a template agent decided while off")


def test_coordinator_template() -> None:
    """The coordinator is a role a session takes: its copy loads clean, the daemon never starts it even when it
    is on and an item names it, and sync still gives it its Claude slash entry."""
    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {})
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        out = subprocess.run([sys.executable, str(ana), "agent", "add", "coordinator", "--dir", str(root), "--project", "proj"],
                             capture_output=True, text=True)
        check(out.returncode == 0, f"add coordinator failed: {out.stderr}")
        path = core.agent_file(root, "coordinator")
        # Turned on, so a tick has every chance to start it.
        path.write_text(path.read_text().replace("enabled: false", "enabled: true", 1))
        agent = next(a for a in core.load_agents("proj", root) if a.name == "coordinator")
        check(agent.problems == [], f"coordinator copy has problems: {agent.problems}")
        check(agent.meta.get("enabled") == "true" and agent.cron is None and not agent.flag("triggerAssigned")
              and "engine" not in agent.meta, f"coordinator routing: {agent.meta}")
        check(core.agent_candidates(agent)[0][0] == "claude", f"a missing engine is not read as claude: {core.agent_candidates(agent)}")
        issues = root / ".ana" / "issues"
        (issues / "0001-x.md").write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready", "assignee": "coordinator"}, "\n"))
        (issues / "0002-y.md").write_text(core.ana_items.dump({"id": "0002", "title": "y", "state": "ready"}, "\n"))
        state = core.empty_state()
        for when in (at(-1, "20:00"), at(-1, "21:05"), at(5, "10:00"), at(6, "09:00")):
            got = [d for d in core.tick(config, state, registry, when, dry_run=True) if d.agent == "proj/coordinator"]
            check(got == [], f"the daemon decided on the coordinator at {when}: {got}")

        subagents.sync("proj", root)
        skill = root / ".claude" / "skills" / "coordinator" / "SKILL.md"
        check(skill.is_file(), "sync wrote no slash entry for the coordinator")
        meta, body = core.ana_items.parse(skill.read_text())
        check(meta["name"] == "coordinator" and "Run /coordinator" in meta["description"], f"slash frontmatter wrong: {meta}")
        check("You are the coordinator for proj" in body and "`/coordinator`" in body, "slash entry lacks the role or the $ARGUMENTS line")
        # Coordinator has no engine of its own; a cursor fallback is how a cursor-only chat still gets the role.
        meta, body = core.ana_items.parse(path.read_text())
        meta["fallbacks"] = "cursor/auto"
        path.write_text(core.ana_items.dump(meta, body))
        subagents.sync("proj", root)
        cursor_skill = root / ".cursor" / "skills" / "coordinator" / "SKILL.md"
        check(cursor_skill.is_file(), "sync wrote no cursor slash entry for the coordinator")
        meta, body = core.ana_items.parse(cursor_skill.read_text())
        check(meta["name"] == "coordinator" and "Run /coordinator" in meta["description"], f"cursor slash frontmatter wrong: {meta}")
        check("You are the coordinator for proj" in body and "`/coordinator`" in body,
              "cursor slash entry lacks the role or the $ARGUMENTS line")


def test_agent_drift() -> None:
    """`ana agent drift` finds the original by its hash in git history, separates template changes from
    project edits, guesses no baseline, and writes nothing."""
    import hashlib

    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        templates = tmp / "templates"
        (templates / "worker").mkdir(parents=True)
        git = ["git", "-C", str(templates), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        original = "---\nenabled: false\n---\n\nYou are the worker for $project.\n\nTake one item.\nTest it.\n"
        (templates / "worker" / "agent.md").write_text(original)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
        current = original.replace("Test it.\n", "Test it.\nHand it to review.\n")
        (templates / "worker" / "agent.md").write_text(current)
        subprocess.run([*git, "commit", "-q", "-am", "v2"], check=True)

        root = tmp / "demo-project"
        agents_dir = root / ".ana" / "agents"
        for name in ("worker", "bare", "lost"):
            (agents_dir / name).mkdir(parents=True)
        local = original.replace("$project", "demo").replace("enabled: false", "enabled: true").replace(
            "Take one item.", "Take one item from the ana-wt worktree.")
        (agents_dir / "worker" / "agent.md").write_text(local)
        (agents_dir / "worker" / "template.json").write_text(json.dumps(
            {"template": "worker", "sha256": hashlib.sha256(original.encode()).hexdigest(), "copied": "2026-11-27"}))
        (agents_dir / "bare" / "agent.md").write_text(local)
        (agents_dir / "lost" / "agent.md").write_text(local)
        (agents_dir / "lost" / "template.json").write_text(json.dumps({"template": "worker", "sha256": "0" * 64}))

        def snapshot() -> dict:
            return {str(p): p.read_bytes() for p in tmp.rglob("*") if p.is_file()}

        before = snapshot()

        def drift(name: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(ana), "agent", "drift", name, "--dir", str(root),
                                   "--project", "demo", "--templates", str(templates)],
                                  capture_output=True, text=True, timeout=20)

        out = drift("worker")
        check(out.returncode == 0, f"drift failed: {out.stderr}")
        head, _, rest = out.stdout.partition("== Template changes")
        theirs, _, ours = rest.partition("== Project edits")
        check("commit " in head and "rendered for demo" in head, f"original not found in history: {head}")
        changed = lambda text: [l for l in text.splitlines() if l and l[0] in "+-" and l[:3] not in ("+++", "---")]
        check(changed(theirs) == ["+Hand it to review."], f"template changes wrong: {changed(theirs)}")
        check(sorted(changed(ours)) == sorted(["-enabled: false", "+enabled: true", "-Take one item.",
                                               "+Take one item from the ana-wt worktree."]),
              f"project edits wrong (the rendered name must not count): {changed(ours)}")
        out = drift("bare")
        check(out.returncode == 1 and "no template.json" in out.stderr and "no baseline is guessed" in out.stderr
              and not out.stdout, f"missing provenance not explained: {out}")
        out = drift("lost")
        check(out.returncode == 1 and "0" * 64 in out.stderr and "no baseline is guessed" in out.stderr
              and not out.stdout, f"unmatched hash not explained: {out}")
        check(snapshot() == before, "drift wrote a project or template file")

        # The registered project wins over the current directory when --dir is omitted.
        cwd = tmp / "ana"
        (cwd / ".ana").mkdir(parents=True)
        registry = tmp / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": [{
            "name": "agent-tools", "path": str(root), "layout": "local",
            "appliedVersion": 1, "appliedAt": "2026-11-27",
        }]}))
        command = [sys.executable, str(ana), "agent", "drift", "worker",
                   "--registry", str(registry), "--templates", str(templates)]
        out = subprocess.run([*command, "--project", "agent-tools"], cwd=cwd,
                             capture_output=True, text=True, timeout=20)
        check(out.returncode == 0 and "rendered for agent-tools" in out.stdout
              and "+Take one item from the ana-wt worktree." in out.stdout,
              f"drift did not read the registered copy: {out}")
        out = subprocess.run([*command, "--project", "unknown"], cwd=cwd,
                             capture_output=True, text=True, timeout=20)
        check(out.returncode == 1 and "unknown project: unknown" in out.stderr
              and not out.stdout, f"unknown project was not rejected: {out}")

        # --all --json covers every state without guessing baselines.
        (templates / "reviewer").mkdir(parents=True)
        rev_text = "---\nenabled: false\n---\n\nReview for $project.\n"
        (templates / "reviewer" / "agent.md").write_text(rev_text)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "add reviewer"], check=True)
        (agents_dir / "clean").mkdir()
        (agents_dir / "clean" / "agent.md").write_text(rev_text.replace("$project", "demo"))
        (agents_dir / "clean" / "template.json").write_text(json.dumps(
            {"template": "reviewer", "sha256": hashlib.sha256(rev_text.encode()).hexdigest(), "copied": "2026-12-01"}))
        (agents_dir / "behind").mkdir()
        (agents_dir / "behind" / "agent.md").write_text(original.replace("$project", "demo"))
        (agents_dir / "behind" / "template.json").write_text(json.dumps(
            {"template": "worker", "sha256": hashlib.sha256(original.encode()).hexdigest(), "copied": "2026-11-27"}))
        (agents_dir / "edited").mkdir()
        (agents_dir / "edited" / "agent.md").write_text(rev_text.replace("$project", "demo").replace("Review", "Audit"))
        (agents_dir / "edited" / "template.json").write_text(json.dumps(
            {"template": "reviewer", "sha256": hashlib.sha256(rev_text.encode()).hexdigest(), "copied": "2026-12-01"}))
        before_all = snapshot()
        all_out = subprocess.run([sys.executable, str(ana), "agent", "drift", "--all", "--json", "--dir", str(root),
                                  "--project", "demo", "--templates", str(templates)],
                                 capture_output=True, text=True, timeout=20)
        check(all_out.returncode == 0, f"drift --all --json failed: {all_out.stderr}")
        check(snapshot() == before_all, "drift --all --json wrote a project or template file")
        by_agent = {row["agent"]: row for row in json.loads(all_out.stdout)["agents"]}
        check(by_agent["clean"]["state"] == "current" and by_agent["clean"]["templateDiff"] is None, f"clean wrong: {by_agent['clean']}")
        check(by_agent["behind"]["state"] == "behind" and "+Hand it to review." in (by_agent["behind"]["templateDiff"] or ""),
              f"behind wrong: {by_agent['behind']}")
        check(by_agent["edited"]["state"] == "local" and "+Audit for demo." in (by_agent["edited"]["localDiff"] or ""),
              f"local wrong: {by_agent['edited']}")
        check(by_agent["worker"]["state"] == "both" and by_agent["worker"]["templateChanged"] and by_agent["worker"]["localChanged"],
              f"both wrong: {by_agent['worker']}")
        check(by_agent["bare"]["state"] == "unknown" and by_agent["bare"]["template"] is None and "no template.json" in by_agent["bare"]["error"],
              f"bare wrong: {by_agent['bare']}")
        check(by_agent["lost"]["state"] == "unknown" and by_agent["lost"]["template"] == "worker" and "0" * 64 in by_agent["lost"]["error"],
              f"lost wrong: {by_agent['lost']}")


def test_agent_template_from_a_merge() -> None:
    """A template whose text exists only in a merge commit (both branches edited it) is still committed:
    `caught-up` accepts it, and once the template moves on, `drift` finds that merge as the baseline."""
    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        templates = tmp / "templates"
        (templates / "worker").mkdir(parents=True)
        git = ["git", "-C", str(templates), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        source = templates / "worker" / "agent.md"
        source.write_text("---\nenabled: false\n---\n\nYou are the worker for $project.\n\nOne.\n\nTwo.\n")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
        subprocess.run([*git, "checkout", "-q", "-b", "side"], check=True)
        source.write_text(source.read_text().replace("One.", "One, on the side."))
        subprocess.run([*git, "commit", "-q", "-am", "side"], check=True)
        subprocess.run([*git, "checkout", "-q", "main"], check=True)
        source.write_text(source.read_text().replace("Two.", "Two, on main."))
        subprocess.run([*git, "commit", "-q", "-am", "main"], check=True)
        subprocess.run([*git, "merge", "-q", "--no-edit", "side"], check=True)
        merged = source.read_text()
        check("One, on the side." in merged and "Two, on main." in merged, f"merge did not combine both edits: {merged!r}")

        root = tmp / "demo"
        folder = root / ".ana" / "agents" / "worker"
        folder.mkdir(parents=True)
        (folder / "agent.md").write_text(merged.replace("$project", "demo"))
        (folder / "template.json").write_text(json.dumps({"template": "worker", "sha256": "0" * 64}))

        out = subprocess.run([sys.executable, str(ana), "agent", "caught-up", "worker", "--dir", str(root),
                              "--templates", str(templates)], capture_output=True, text=True, timeout=20)
        check(out.returncode == 0, f"caught-up refused a template committed only by a merge: {out.stderr}")

        source.write_text(merged + "\nThree.\n")
        subprocess.run([*git, "commit", "-q", "-am", "v3"], check=True)
        drift = subprocess.run([sys.executable, str(ana), "agent", "drift", "worker", "--dir", str(root),
                                "--templates", str(templates), "--json"], capture_output=True, text=True, timeout=20)
        entry = json.loads(drift.stdout)
        check(entry["error"] is None and entry["state"] == "behind",
              f"drift did not find the merge as the baseline: {entry['state']} {entry['error']}")
        check(entry["original"].startswith("commit "), f"baseline label wrong: {entry['original']}")


def test_agent_caught_up() -> None:
    """`ana agent caught-up` updates template.json to the current committed template's sha256,
    leaves drift showing only project edits, and refuses uncommitted templates or missing template.json."""
    import hashlib

    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        templates = tmp / "templates"
        (templates / "worker").mkdir(parents=True)
        git = ["git", "-C", str(templates), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        v1 = "---\nenabled: false\n---\n\nYou are the worker for $project.\n\nTake one item.\nTest it.\n"
        (templates / "worker" / "agent.md").write_text(v1)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
        v2 = v1.replace("Test it.\n", "Test it.\nHand it to review.\n")
        (templates / "worker" / "agent.md").write_text(v2)
        subprocess.run([*git, "commit", "-q", "-am", "v2"], check=True)

        root = tmp / "demo-project"
        agents_dir = root / ".ana" / "agents"
        for name in ("worker", "bare"):
            (agents_dir / name).mkdir(parents=True)
        local = (v2.replace("$project", "demo").replace("enabled: false", "enabled: true")
                 .replace("Take one item.", "Take one item from the ana-wt worktree."))
        (agents_dir / "worker" / "agent.md").write_text(local)
        origin_file = agents_dir / "worker" / "template.json"
        origin_file.write_text(json.dumps(
            {"template": "worker", "sha256": hashlib.sha256(v1.encode()).hexdigest(), "copied": "2026-11-27"}))
        (agents_dir / "bare" / "agent.md").write_text(local)

        def snapshot() -> dict:
            return {str(p): p.read_bytes() for p in tmp.rglob("*") if p.is_file()}

        def caught_up(name: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(ana), "agent", "caught-up", name, "--dir", str(root),
                                   "--templates", str(templates)], capture_output=True, text=True, timeout=20)

        before = snapshot()
        out = caught_up("bare")
        check(out.returncode == 1 and not out.stdout and "no template.json" in out.stderr
              and "ana agent add" in out.stderr and "by hand" in out.stderr,
              f"missing template.json not refused cleanly: {out}")
        check(snapshot() == before, "refused caught-up (no template.json) modified a file")

        (templates / "worker" / "agent.md").write_text(v2 + "Uncommitted line.\n")
        before = snapshot()
        out = caught_up("worker")
        check(out.returncode == 1 and not out.stdout and "not committed" in out.stderr,
              f"uncommitted template not refused cleanly: {out}")
        check(snapshot() == before, "refused caught-up (uncommitted template) modified a file")
        subprocess.run([*git, "checkout", "--", "worker/agent.md"], check=True)

        out = caught_up("worker")
        check(out.returncode == 0, f"caught-up failed: {out.stderr}")
        today = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True, check=True).stdout.strip()
        origin = json.loads(origin_file.read_text())
        check(origin == {"template": "worker", "sha256": hashlib.sha256(v2.encode()).hexdigest(), "copied": today},
              f"template.json wrong after caught-up: {origin}")

        drift = subprocess.run([sys.executable, str(ana), "agent", "drift", "worker", "--dir", str(root),
                                "--project", "demo", "--templates", str(templates)],
                               capture_output=True, text=True, timeout=20)
        check(drift.returncode == 0, f"drift after caught-up failed: {drift.stderr}")
        _, _, rest = drift.stdout.partition("== Template changes")
        theirs, _, ours = rest.partition("== Project edits")
        changed = lambda text: [l for l in text.splitlines() if l and l[0] in "+-" and l[:3] not in ("+++", "---")]
        check(changed(theirs) == [], f"template changes remained after caught-up: {changed(theirs)}")
        check(sorted(changed(ours)) == sorted(["-enabled: false", "+enabled: true", "-Take one item.",
                                               "+Take one item from the ana-wt worktree."]),
              f"project edits wrong after caught-up: {changed(ours)}")

        help_out = subprocess.run([sys.executable, str(ana), "agent", "--help"], capture_output=True, text=True, timeout=20)
        check(help_out.returncode == 0 and any(line.strip().startswith("caught-up ") for line in help_out.stdout.splitlines()),
              f"ana agent --help missing caught-up: {help_out.stdout}")


def test_agent_export() -> None:
    """`ana agent export` lists a pre-template copy's changes against a supplied baseline, prints only the chosen
    one as a template patch with the project name turned back into $project, refuses unusable baselines, and
    writes nothing."""
    ana = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        template = tmp / "templates" / "worker" / "agent.md"
        template.parent.mkdir(parents=True)
        baseline = "---\nenabled: false\n---\n\nYou are the worker for $project.\n\nTake one item.\nTest it.\nHand it to review.\n"
        template.write_text(baseline)
        unrelated = tmp / "unrelated.md"
        unrelated.write_text("# Something else\n\nNothing in common.\n")

        root = tmp / "demo"
        (root / ".ana" / "agents" / "worker").mkdir(parents=True)
        local = (baseline.replace("$project", "demo").replace("enabled: false", "enabled: true")
                 .replace("Take one item.", "Take one item from the ana-wt worktree.")
                 .replace("Test it.\n", "Test it.\nSay in the demo report which tests you ran.\n"))
        copy = root / ".ana" / "agents" / "worker" / "agent.md"
        copy.write_text(local)

        def snapshot() -> dict:
            return {str(p): p.read_bytes() for p in tmp.rglob("*") if p.is_file()}

        before = snapshot()

        def export(*extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(ana), "agent", "export", "worker", "--dir", str(root), *extra],
                                  capture_output=True, text=True, timeout=20)

        out = export("--baseline", str(template))
        check(out.returncode == 0, f"listing failed: {out.stderr}")
        check("3 changes" in out.stdout and "== 3 " in out.stdout and "+Say in the demo report" in out.stdout,
              f"changes not listed: {out.stdout}")

        out = export("--baseline", str(template), "--select", "3")
        check(out.returncode == 0, f"export failed: {out.stderr}")
        patch = out.stdout
        changed = [l for l in patch.splitlines() if l and l[0] in "+-" and l[:3] not in ("+++", "---")]
        check(changed == ["+Say in the $project report which tests you ran."], f"patch has more than the chosen change: {changed}")
        check("a/agent-layer/templates/agents/worker/agent.md" in patch, f"patch is not for the template: {patch}")
        check("demo" not in patch and "ana-wt" not in patch and "enabled: true" not in patch,
              f"project content leaked into the patch: {patch}")
        with tempfile.TemporaryDirectory() as s:
            target = Path(s) / "agent-layer" / "templates" / "agents" / "worker" / "agent.md"
            target.parent.mkdir(parents=True)
            target.write_text(baseline)
            applied = subprocess.run(["git", "apply", "-"], cwd=s, input=patch, capture_output=True, text=True)
            check(applied.returncode == 0, f"patch does not apply to the baseline: {applied.stderr}")
            check(target.read_text() == baseline.replace("Test it.\n", "Test it.\nSay in the $project report which tests you ran.\n"),
                  f"applied patch is wrong: {target.read_text()}")

        for extra, words in (
            (("--baseline", str(tmp / "missing.md")), ("does not exist", "--baseline")),
            (("--baseline", str(unrelated)), ("is not where worker started", "--baseline the template version")),
            (("--baseline", str(template), "--select", "4"), ("changes 1 to 3",)),
        ):
            out = export(*extra)
            check(out.returncode == 1 and not out.stdout and all(w in out.stderr for w in words),
                  f"{extra} not refused with an actionable error: {out}")
        check(snapshot() == before, "export wrote a project or template file")


def test_subagents() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {
            "project-manager": {"description": "Argues a ranked weekly plan. Never writes code", "triggerSchedule": "0 9 * * 1",
                                "model": "claude-opus-5-5",
                                "fallbacks": "cursor/auto, codex/gpt-6.2-sol, agy/gemini-4-hydrogen-high, dsh/deepseek-v4-pro",
                                "allowedTools": "Read, Edit(.ana/**), Bash(git -C repo log:*), Bash(date:*)"},
            "worker": {"_prompt": "You take the next ready item. Then you test it."},
            "reviewer": {"_prompt": "You review the work.", "allowedTools": "Read, Grep"},
        })
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        # The project's own Claude agent with an agent's name is never overwritten.
        own = root / ".claude" / "agents" / "worker.md"
        own.parent.mkdir(parents=True)
        own.write_text("---\nname: worker\n---\nmine\n")
        # A relay skill an earlier version made is removed: its SKILL.md and both links.
        old_skill = root / ".ana" / "agents" / "project-manager" / "SKILL.md"
        old_skill.write_text("---\nname: project-manager\n---\n\n<!-- generated by the ana autopilot from .ana/agents/project-manager/agent.md -->\n")
        for d in (".claude/skills", ".agents/skills"):
            (root / d).mkdir(parents=True, exist_ok=True)
            (root / d / "project-manager").symlink_to("../../.ana/agents/project-manager", target_is_directory=True)
        hand_skill = root / ".claude" / "skills" / "craft" / "SKILL.md"
        hand_skill.parent.mkdir()
        hand_skill.write_text("---\nname: craft\n---\nmine\n")

        changes = subagents.sync("proj", root)
        pm = (root / ".claude" / "agents" / "project-manager.md").read_text()
        meta, body = core.ana_items.parse(pm)
        check(meta["name"] == "project-manager" and "Argues a ranked weekly plan. Never writes code." in meta["description"], f"subagent frontmatter wrong: {meta}")
        check(meta["tools"] == "Read, Edit, Bash" and meta["model"] == "claude-opus-5-5", f"tools or model wrong: {meta}")
        check("Never push" not in body and ".claude/rules/ana.md" in body and "do the project-manager job" in body, "claude subagent pasted the boundaries, or lost its prompt")
        check("--agent project-manager" in body and "--item <id>" in body
              and "agt inbox ask" in body and "agt inbox post" in body,
              "synced subagent lacks inbox attribution")
        check("Route inbox work through the session that dispatched you" in body
              and "Only when that session explicitly authorizes a direct command" in body,
              "synced subagent allows direct inbox use without dispatching-session authorization")
        check(core.boundaries_in_instructions(root), "sync did not write the boundaries into the rules file")
        check("$" not in body and "inbox" not in body.split("# Your role")[1], "unfilled placeholder, or the chat preamble leaked into the role")
        codex = (root / ".codex" / "agents" / "project-manager.toml").read_text()
        check(codex.startswith("# generated by the ana autopilot") and 'name = "project-manager"' in codex and "developer_instructions = \"" in codex,
              f"codex subagent wrong: {codex[:300]}")
        codex_text = json.loads(codex.split("developer_instructions = ", 1)[1])
        check("- Never push." in codex_text and codex_text.index("Never push") < codex_text.index("do the project-manager job"), "codex subagent lacks pasted boundaries, preamble first")
        check((root / ".codex" / "agents" / "worker.toml").is_file(), "worker missing from codex")
        agy = (root / ".agents" / "agents" / "project-manager" / "agent.md").read_text()
        meta, body = core.ana_items.parse(agy)
        check(meta["name"] == "project-manager" and meta["subagent"] == "true" and meta["mainAgent"] == "true",
              f"antigravity agent frontmatter wrong: {meta}")
        check(meta["tools"] == "[read_file, edit_file, run_command, manage_task]", f"antigravity tools wrong: {meta.get('tools')}")
        check("- Never push." in body and ".claude/rules/ana.md" not in body and "do the project-manager job" in body,
              "antigravity agent lacks pasted boundaries or its prompt")
        cursor_agent = (root / ".cursor" / "agents" / "project-manager.md").read_text()
        meta, body = core.ana_items.parse(cursor_agent)
        check(meta["name"] == "project-manager" and meta["model"] == "inherit" and meta["readonly"] == "false",
              f"cursor agent frontmatter wrong: {meta}")
        check("- Never push." in body and "do the project-manager job" in body, "cursor agent lost its boundaries or role")
        meta, _ = core.ana_items.parse((root / ".cursor" / "agents" / "reviewer.md").read_text())
        check(meta["readonly"] == "true", f"a read-only cursor agent was made writable: {meta}")
        dsh = (root / ".dsh" / "skills" / "worker" / "SKILL.md").read_text()
        meta, body = core.ana_items.parse(dsh)
        check(meta["name"] == "worker" and "This project's ana worker." in meta["description"], f"dsh skill frontmatter wrong: {meta}")
        check("- Never push." in body and "Then you test it" in body, "dsh skill lacks its boundaries or role")
        check(own.read_text().endswith("mine\n") and any("kept" in c for c in changes), f"hand-written subagent touched: {changes}")
        check(not old_skill.exists() and not (root / ".claude" / "skills" / "project-manager").is_symlink()
              and not (root / ".agents" / "skills" / "project-manager").is_symlink(), f"old relay skill not removed: {changes}")
        check(hand_skill.is_file(), "a hand-written skill was removed")
        exclude = (root / ".git" / "info" / "exclude").read_text().splitlines()
        check("/.claude/agents/project-manager.md" in exclude and "/.codex/agents/worker.toml" in exclude
              and "/.cursor/agents/project-manager.md" in exclude
              and "/.cursor/skills/project-manager/SKILL.md" in exclude
              and "/.agents/agents/project-manager/agent.md" in exclude and "/.dsh/skills/worker/SKILL.md" in exclude
              and "/.claude/agents/worker.md" not in exclude,
              f"generated subagents not kept out of git, or the project's own excluded: {exclude}")
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True).stdout
        check(".claude/agents/project-manager" not in status and ".cursor/" not in status and ".codex/" not in status
              and ".agents/" not in status and ".dsh/" not in status, f"generated subagent shows in git status: {status}")

        check(subagents.sync("proj", root) == [f"kept {own} (not generated; rename the agent or that subagent)"], "second sync was not a no-op")
        # boundaries.md changes reach the subagents on the next sync.
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never deploy.\n")
        subagents.sync("proj", root)
        check("Never deploy" in (root / ".codex" / "agents" / "project-manager.toml").read_text(), "a boundaries change did not reach the codex subagent")

        # A broken agent file keeps its subagents; a deleted one loses them.
        pm_file = core.agent_file(root, "project-manager")
        pm_file.write_text("---\nnot a pair\n---\nx\n")
        subagents.sync("proj", root)
        check((root / ".claude" / "agents" / "project-manager.md").is_file(), "broken agent lost its subagent")
        pm_file.unlink()
        changes = subagents.sync("proj", root)
        check(not (root / ".claude" / "agents" / "project-manager.md").exists() and not (root / ".codex" / "agents" / "project-manager.toml").exists()
              and not (root / ".agents" / "agents" / "project-manager").exists() and not (root / ".dsh" / "skills" / "project-manager").exists()
              and not (root / ".cursor" / "agents" / "project-manager.md").exists()
              and not (root / ".cursor" / "skills" / "project-manager").exists(),
              f"subagents of a deleted agent kept: {changes}")
        check(own.is_file(), "hand-written subagent removed")

        # The old flat layout and a mismatched name are reported, never silently skipped.
        (root / ".ana" / "agents" / "legacy.md").write_text("---\nname: legacy\n---\nold\n")
        core.agent_file(root, "odd").parent.mkdir()
        core.agent_file(root, "odd").write_text("---\nname: other\n---\nx\n")
        problems = {a.name: a.problems for a in core.load_agents("proj", root)}
        check(problems.get("legacy") == ["move it to .ana/agents/legacy/agent.md"], f"flat agent file not reported: {problems}")
        (root / ".ana" / "agents" / "mid").mkdir()
        (root / ".ana" / "agents" / "mid" / "mid.md").write_text("---\nname: mid\n---\nx\n")
        check({a.name: a.problems for a in core.load_agents("proj", root)}.get("mid") == ["rename it to agent.md"], "the <name>/<name>.md layout not reported")
        check(any("does not match its folder" in p for p in problems.get("odd", [])), f"name mismatch not reported: {problems}")

        # A wrapper (no git) gets subagents and no exclude.
        wrapper, _, _ = make_world(tmp / "w", {"project-manager": {"triggerSchedule": "0 9 * * 1"}})
        subagents.sync("w", wrapper)
        check((wrapper / ".claude" / "agents" / "project-manager.md").is_file() and not (wrapper / ".git").exists(), "wrapper subagent missing")


def test_claude_slash_skills() -> None:
    """0067: sync writes a `.claude/skills/<name>/SKILL.md` slash entry per agent, keeps a project's own skill
    and its subagent, drops the entry when the agent is gone, and the old-relay cleanup leaves it in place."""
    with tempfile.TemporaryDirectory() as t:
        root, registry, _ = make_world(Path(t), {
            "project-manager": {"description": "Argues a ranked weekly plan", "triggerSchedule": "0 9 * * 1"},
            "worker": {"_prompt": "You take the next ready item."},
        })
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        # A hand-written skill with an agent's name, without the marker, is never overwritten.
        own = root / ".claude" / "skills" / "worker" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text("---\nname: worker\n---\nmine\n")

        subagents.sync("proj", root)

        pm = root / ".claude" / "skills" / "project-manager" / "SKILL.md"
        meta, body = core.ana_items.parse(pm.read_text())
        check(meta["name"] == "project-manager" and "Argues a ranked weekly plan" in meta["description"], f"slash frontmatter wrong: {meta}")
        check("tools:" not in meta and "model:" not in meta, f"slash entry carried a subagent frontmatter field: {meta}")
        check(subagents.SKILL_MARKER.format(name="project-manager") in pm.read_text(), "slash entry lacks the marker line")
        check("do the project-manager job" in body and "$ARGUMENTS" in body, "slash entry lacks the agent prompt or the $ARGUMENTS line")
        check("Never push" not in body and ".claude/rules/ana.md" in body, "slash entry pasted the boundaries")
        check(own.read_text().endswith("mine\n"), "a hand-written slash skill was touched")
        check((root / ".claude" / "agents" / "project-manager.md").is_file(), "the subagent disappeared alongside its slash entry")
        check(not (root / ".cursor" / "skills" / "project-manager").exists(),
              "a claude-only agent got a cursor slash entry")

        # The old-relay cleanup runs on every sync; a later sync must not remove or rewrite the new slash entry,
        # while a non-symlink old relay directory (without the slash marker) is removed on migration.
        check(subagents._remove_old_skills(root) == [], "old-relay cleanup removed a generated slash entry")
        changes = subagents.sync("proj", root)
        check(changes == [f"kept {own} (not generated; rename the agent or that subagent)"],
              f"later sync rewrote or removed the slash entry: {changes}")
        old_dir = root / ".claude" / "skills" / "old-relay"
        old_dir.mkdir(parents=True)
        (old_dir / "SKILL.md").write_text(f"---\nname: old-relay\n---\n\n<!-- {subagents.MARKER.format(name='old-relay')} -->\n")
        removed = subagents._remove_old_skills(root)
        check(removed == [f"removed {old_dir} (relay skill replaced by a subagent)"],
              f"non-symlink old relay directory not removed: {removed}")
        check(not old_dir.exists() and pm.is_file() and own.is_file(),
              "old-relay cleanup removed the wrong skill directory")

        # Removing an agent removes its slash entry on the next sync.
        core.agent_file(root, "project-manager").unlink()
        subagents.sync("proj", root)
        check(not (root / ".claude" / "skills" / "project-manager").exists(), "slash entry of a deleted agent kept")
        check(own.is_file(), "hand-written slash skill removed with an agent")


def test_cursor_slash_skills() -> None:
    """Sync writes a `.cursor/skills/<name>/SKILL.md` slash entry when an agent uses Cursor, pastes the
    boundaries, keeps a project's own skill, and drops the entry when Cursor is no longer used."""
    with tempfile.TemporaryDirectory() as t:
        root, registry, _ = make_world(Path(t), {
            "project-manager": {"description": "Argues a ranked weekly plan", "triggerSchedule": "0 9 * * 1",
                                "engine": "cursor", "model": "auto"},
            "worker": {"_prompt": "You take the next ready item.", "engine": "cursor", "model": "auto"},
        })
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n- Never push.\n")
        own = root / ".cursor" / "skills" / "worker" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text("---\nname: worker\n---\nmine\n")

        subagents.sync("proj", root)

        pm = root / ".cursor" / "skills" / "project-manager" / "SKILL.md"
        meta, body = core.ana_items.parse(pm.read_text())
        check(meta["name"] == "project-manager" and "Argues a ranked weekly plan" in meta["description"],
              f"cursor slash frontmatter wrong: {meta}")
        check("tools:" not in meta and "model:" not in meta, f"cursor slash entry carried a subagent frontmatter field: {meta}")
        check(subagents.SKILL_MARKER.format(name="project-manager") in pm.read_text(), "cursor slash entry lacks the marker line")
        check("do the project-manager job" in body and "$ARGUMENTS" in body, "cursor slash entry lacks the agent prompt or the $ARGUMENTS line")
        check("- Never push." in body, "cursor slash entry did not paste the boundaries")
        check(own.read_text().endswith("mine\n"), "a hand-written cursor slash skill was touched")
        check((root / ".cursor" / "agents" / "project-manager.md").is_file(), "the cursor subagent disappeared alongside its slash entry")

        core.agent_file(root, "project-manager").unlink()
        subagents.sync("proj", root)
        check(not (root / ".cursor" / "skills" / "project-manager").exists(), "cursor slash entry of a deleted agent kept")
        check(own.is_file(), "hand-written cursor slash skill removed with an agent")


def test_subagent_targets_follow_engines() -> None:
    """Only the harnesses an agent names get a project dir; changing fallbacks adds and removes copies."""
    with tempfile.TemporaryDirectory() as t:
        root, registry, _ = make_world(Path(t), {"worker": {"engine": "codex", "model": "gpt-6.2-sol"}})
        subagents.sync("proj", root)
        check((root / ".codex" / "agents" / "worker.toml").is_file(), "codex target missing for a codex-only agent")
        for unwanted in (root / ".claude" / "agents" / "worker.md", root / ".claude" / "skills" / "worker",
                         root / ".cursor" / "agents" / "worker.md", root / ".cursor" / "skills" / "worker",
                         root / ".agents" / "agents" / "worker", root / ".dsh" / "skills" / "worker"):
            check(not unwanted.exists(), f"unused harness target written: {unwanted}")

        path = core.agent_file(root, "worker")
        meta, body = core.ana_items.parse(path.read_text())
        meta["fallbacks"] = "claude/claude-opus-5-5"
        path.write_text(core.ana_items.dump(meta, body))
        subagents.sync("proj", root)
        check((root / ".claude" / "agents" / "worker.md").is_file(), "claude target missing after adding a claude fallback")
        check((root / ".claude" / "skills" / "worker" / "SKILL.md").is_file(), "claude slash entry missing after adding a claude fallback")
        check((root / ".codex" / "agents" / "worker.toml").is_file(), "codex target disappeared after adding a claude fallback")

        meta["fallbacks"] = "cursor/auto"
        path.write_text(core.ana_items.dump(meta, body))
        subagents.sync("proj", root)
        check((root / ".cursor" / "agents" / "worker.md").is_file(), "cursor target missing after adding a cursor fallback")
        check((root / ".cursor" / "skills" / "worker" / "SKILL.md").is_file(), "cursor slash entry missing after adding a cursor fallback")
        check(not (root / ".claude" / "skills" / "worker").exists(), "claude slash entry stayed after the claude fallback was replaced")

        meta.pop("fallbacks", None)
        path.write_text(core.ana_items.dump(meta, body))
        subagents.sync("proj", root)
        check(not (root / ".claude" / "agents" / "worker.md").exists(), "claude target stayed after its fallback was removed")
        check(not (root / ".claude" / "skills" / "worker").exists(), "claude slash entry stayed after its fallback was removed")
        check(not (root / ".cursor" / "agents" / "worker.md").exists(), "cursor target stayed after its fallback was removed")
        check(not (root / ".cursor" / "skills" / "worker").exists(), "cursor slash entry stayed after its fallback was removed")
        check((root / ".codex" / "agents" / "worker.toml").is_file(), "codex target was removed with the claude fallback")


def test_install_rename() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {"description": "Plans the week", "triggerSchedule": "0 9 * * 1"}})
        subprocess.run(["git", "init", "-q", str(root)], check=True)

        # Install under a chosen name: file, name field and subagents all use it.
        source = tmp / "library-worker.md"
        source.write_text(core.ana_items.dump({"name": "worker", "description": "Does ready items"}, "\nDo the next ready item.\n"))
        agents.install("proj", root, source, "builder")
        meta, _ = core.ana_items.parse(core.agent_file(root, "builder").read_text())
        check(meta["name"] == "builder" and (root / ".claude" / "agents" / "builder.md").is_file(), f"install did not use the chosen name: {meta}")
        check(not (root / ".claude" / "agents" / "worker.md").exists(), "subagent made under the source name")
        for bad in ("builder", "Bad Name"):
            try:
                agents.install("proj", root, source, bad)
            except core.AutopilotError:
                pass
            else:
                fail(f"install accepted {bad!r}")

        # Rename: file, name, folder, runs, daemon keys and subagents move together; ask still finds the session.
        state = core.empty_state()
        run = core.dispatch(config, state, core.find_agent(registry, "proj", "project-manager"), datetime.now(), "manual", dry_run=False)
        for _ in range(50):
            if (Path(run["runDir"]) / "exit_code").is_file():
                break
            time.sleep(0.1)
        state["running"] = []
        state["lastFired"]["proj/project-manager"] = "2026-11-24T10:00:00"
        (root / ".ana" / "agents" / "project-manager" / "plans").mkdir(parents=True)
        agents.rename("proj", root, "project-manager", "pm", state)
        check(core.agent_file(root, "pm").is_file() and not (root / ".ana" / "agents" / "project-manager").exists(), "agent folder not renamed")
        check(core.agent_file(root, "pm").name == "agent.md", "agent file is not agent.md")
        check((root / ".ana" / "agents" / "pm" / "plans").is_dir(), "agent folder not moved")
        check(state["lastFired"] == {"proj/pm": "2026-11-24T10:00:00"}, f"daemon key not moved: {state['lastFired']}")
        check((root / ".claude" / "agents" / "pm.md").read_text().startswith("---\nname: pm\n"), "subagent not renamed")
        check(not (root / ".claude" / "agents" / "project-manager.md").exists() and not (root / ".codex" / "agents" / "project-manager.toml").exists(), "old subagent left behind")
        check(core.latest_run(core.find_agent(registry, "proj", "pm"))[1]["sessionId"] == run["sessionId"], "renamed agent lost its session")


def write_run(root: Path, name: str, meta: dict, exit_code: str | None = None, report: str | None = None) -> Path:
    run = root / ".ana" / "runs" / name
    run.mkdir(parents=True)
    meta = {**meta, "runDir": str(run)}
    (run / "meta.json").write_text(json.dumps(meta))
    if exit_code is not None:
        (run / "exit_code").write_text(exit_code + "\n")
    if report is not None:
        (run / "report.md").write_text(report)
    return run


def test_run_list() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}})
        write_run(root, "20261126-150000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T15:00:00",
            "ended": "2026-11-26T15:05:00", "trigger": "2 ready items", "items": ["0001"], "taken": ["0001"],
        }, exit_code="0", report="done\n")
        write_run(root, "20261126-140000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T14:00:00",
            "ended": "2026-11-26T14:02:00", "trigger": "1 ready item",
        }, exit_code="0")
        write_run(root, "20261126-130000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T13:00:00",
            "ended": "2026-11-26T13:01:00", "trigger": "question from Tiago",
        }, exit_code="0")
        write_run(root, "20261126-120000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T12:00:00",
            "ended": "2026-11-26T12:01:00", "trigger": "1 ready item",
        })
        write_run(root, "20261126-110000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T11:00:00",
            "trigger": "still going",
        })
        running_dir = write_run(root, "20261126-160000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:00:00",
            "trigger": "1 ready item",
        })
        (running_dir / "meta.json").write_text(json.dumps({
            "project": "proj", "agent": "worker", "taken": ["0009"],
        }))
        state = {"running": [{
            "project": "proj", "agent": "worker", "runDir": str(running_dir),
            "started": "2026-11-26T16:00:00", "trigger": "1 ready item", "items": ["0009"],
        }]}
        when = datetime(2026, 11, 26, 18, 0, 0)
        got = core.list_runs(registry, state, limit=2, now=when)
        check([r["name"] for r in got["running"]] == ["20261126-160000-worker"], f"running list wrong: {got['running']}")
        check(got["running"][0]["outcome"] == "running" and got["running"][0]["trigger"] == "1 ready item", f"running row wrong: {got['running']}")
        check(got["running"][0]["items"] == ["0009"], f"a running run omitted its items: {got['running']}")
        check([r["name"] for r in got["needsLook"]] == ["20261126-140000-worker", "20261126-120000-worker"], f"needs a look wrong: {got['needsLook']}")
        core.mark_looked(root / ".ana" / "runs" / "20261126-140000-worker", when)
        looked = [r["name"] for r in core.list_runs(registry, state, limit=8, now=when)["needsLook"]]
        check(looked == ["20261126-120000-worker"], f"a looked run stayed in needs a look: {looked}")
        check("20261126-140000-worker" in [r["name"] for r in core.list_runs(registry, state, limit=8, now=when)["latest"]], "looking at a run removed it from the history")
        check(got["latest"][0]["items"] == ["0001"], f"a finished run omitted its items: {got['latest']}")
        (root / ".ana" / "issues" / "0004-kept.md").write_text(
            core.ana_items.dump({"id": "0004", "title": "kept", "state": "in-progress", "takenBy": "20261126-140000-worker"}, "\n"))
        seen = core.list_runs(registry, state, limit=8, now=when)
        check(seen["latest"][0]["taken"] == ["0001"], f"a run that recorded its take omitted it: {seen['latest'][0]}")
        by_taken = {r["name"]: r["taken"] for r in seen["latest"]}
        check(by_taken["20261126-140000-worker"] == ["0004"], f"a take still on the item was not shown: {by_taken}")
        scans = []
        real_items = core.ana_items.items
        core.ana_items.items = lambda path: scans.append(path) or real_items(path)
        try:
            core.list_runs(registry, state, limit=8, now=when)
        finally:
            core.ana_items.items = real_items
        check(len(scans) == 1, f"listing runs read the issues once per run, not once per project: {len(scans)} reads")
        check(seen["running"][0]["taken"] == ["0009"], f"a running run omitted the issue it took: {seen['running'][0]}")
        names = [r["name"] for r in got["latest"]]
        check(names == ["20261126-150000-worker", "20261126-140000-worker"], f"latest not newest-first or over the limit: {names}")
        by_name = {r["name"]: r["outcome"] for r in core.list_runs(registry, state, limit=8, now=when)["latest"]}
        check(by_name["20261126-150000-worker"] == "finished", f"a report did not finish the run: {by_name}")
        check(by_name["20261126-140000-worker"] == "failed", f"exit 0 without a report counted as finished: {by_name}")
        check(by_name["20261126-130000-worker"] == "finished", f"a question with no report counted as failed: {by_name}")
        check(by_name["20261126-120000-worker"] == "lost", f"an ended run with no exit code was not lost: {by_name}")
        check("20261126-160000-worker" not in by_name, "a running run was also listed as latest")
        check("20261126-110000-worker" not in by_name, "a run the daemon is not running was listed")

        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({"running": []}))
        emitted: list[dict] = []

        def change_after_sleep(_seconds: float) -> None:
            state_path.write_text(json.dumps(state))

        core.poll_runs(registry, state_path, limit=8, interval=2, sleep=change_after_sleep, emit=emitted.append, rounds=2)
        check(len(emitted) == 2 and emitted[0]["running"] == [] and len(emitted[1]["running"]) == 1, f"poll did not stream the change: {emitted}")

        emitted.clear()
        slept: list[float] = []
        core.poll_runs(registry, state_path, limit=8, interval=2, sleep=slept.append, emit=emitted.append, rounds=2)
        check(len(emitted) == 1 and slept == [2], f"an unchanged list was streamed again: {len(emitted)} sleeps {slept}")
        check("intensity" not in emitted[0], f"a poll with no config reported an intensity: {emitted[0]}")

        emitted.clear()

        def override_after_sleep(_seconds: float) -> None:
            state_path.write_text(json.dumps({**state, "override": {"intensity": "medium", "until": None}}))

        # CONFIG's schedule never says medium, so only the override can change the level here.
        core.poll_runs(registry, state_path, limit=8, interval=2, sleep=override_after_sleep, emit=emitted.append, rounds=2, config=CONFIG)
        levels = [e.get("intensity", {}).get("level") for e in emitted]
        check(len(emitted) == 2 and levels[0] in ("off", "low", "high") and levels[1] == "medium",
              f"a change of intensity alone was not streamed: {levels}")
        check(emitted[1]["intensity"] == {"level": "medium", "reason": "manual", "slots": 1,
                                          "levels": {"off": 0, "low": 0, "medium": 1, "high": 2}},
              f"polled intensity: {emitted[1]['intensity']}")


def test_run_list_engine_and_model() -> None:
    """E-2: running, needsLook, and latest rows carry engine and model from meta.json / running state."""
    expected_keys = {
        "project", "agent", "name", "runDir", "started", "ended",
        "trigger", "outcome", "items", "taken", "engine", "model",
    }
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"engine": "claude", "model": "claude-opus-5-5"}})
        # Finished manual run with engine and model in meta.json.
        write_run(root, "20261126-150000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T15:00:00",
            "ended": "2026-11-26T15:05:00", "trigger": "manual",
            "engine": "claude", "model": "claude-opus-5-5",
        }, exit_code="0", report="done\n")
        # Failed run in needsLook with engine and no model.
        write_run(root, "20261126-140000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T14:00:00",
            "ended": "2026-11-26T14:01:00", "trigger": "1 ready item",
            "engine": "cursor", "model": None,
        }, exit_code="1")
        # Legacy run without engine or model keys.
        write_run(root, "20261126-130000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T13:00:00",
            "ended": "2026-11-26T13:01:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        # Running run whose state entry lacks engine/model (looks them up in meta.json)
        # plus a dispatched-like running entry carrying engine/model directly.
        running_meta = write_run(root, "20261126-160000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:00:00",
            "trigger": "manual", "engine": "claude", "model": "claude-opus-5-5",
        })
        agent = core.find_agent(registry, "proj", "worker")
        dry = core.dispatch(config, core.empty_state(), agent, datetime(2026, 11, 26, 16, 5, 0),
                            "1 ready item", dry_run=True)
        check(dry["engine"] == "claude" and dry["model"] == "claude-opus-5-5",
              f"dispatch dry_run record omitted engine/model: {dry}")
        state = {"running": [
            {
                "project": "proj", "agent": "worker", "runDir": str(running_meta),
                "started": "2026-11-26T16:00:00", "trigger": "manual",
            },
            dry,
        ]}
        got = core.list_runs(registry, state, limit=8, now=datetime(2026, 11, 26, 18, 0, 0))
        check(len(got["running"]) == 2, f"running count wrong: {got['running']}")
        for row in got["running"]:
            check(set(row.keys()) == expected_keys, f"running row keys changed: {row}")
            check(row["engine"] == "claude" and row["model"] == "claude-opus-5-5",
                  f"running row engine/model wrong: {row}")
        by_name = {r["name"]: r for r in got["latest"]}
        check(set(by_name["20261126-150000-worker"].keys()) == expected_keys,
              f"finished row keys changed: {by_name['20261126-150000-worker']}")
        check(by_name["20261126-150000-worker"]["engine"] == "claude"
              and by_name["20261126-150000-worker"]["model"] == "claude-opus-5-5",
              f"finished manual row engine/model wrong: {by_name['20261126-150000-worker']}")
        check(by_name["20261126-130000-worker"]["engine"] is None
              and by_name["20261126-130000-worker"]["model"] is None,
              f"legacy row engine/model not None: {by_name['20261126-130000-worker']}")
        check(len(got["needsLook"]) == 1
              and got["needsLook"][0]["engine"] == "cursor"
              and got["needsLook"][0]["model"] is None,
              f"needsLook row engine/model wrong: {got['needsLook']}")


def test_run_list_orders_by_end() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}, "reviewer": {}})
        write_run(root, "20261126-100000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T10:00:00",
            "ended": "2026-11-26T12:00:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        write_run(root, "20261126-110000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T11:00:00",
            "ended": "2026-11-26T11:05:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        write_run(root, "20261126-113000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T11:30:00",
            "ended": "2026-11-26T11:35:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        state = {"running": []}
        when = datetime(2026, 11, 26, 18, 0, 0)
        got = core.list_runs(registry, state, limit=2, now=when)
        check([r["name"] for r in got["latest"]] == ["20261126-100000-worker", "20261126-113000-worker"],
              f"latest did not order by end time: {got['latest']}")

        # Same end second ties on name (reverse), and a run with no `ended` falls back to `started`
        # across both `latest` and `needsLook`.
        write_run(root, "20261126-090000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T09:00:00",
            "ended": "2026-11-26T11:50:00", "trigger": "1 ready item",
        }, exit_code="1")
        write_run(root, "20261126-103000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T10:30:00",
            "ended": "2026-11-26T10:32:00", "trigger": "1 ready item",
        }, exit_code="1")
        write_run(root, "20261126-111000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T11:10:00",
            "trigger": "1 ready item",
        }, exit_code="1")
        write_run(root, "20261126-112000-reviewer", {
            "project": "proj", "agent": "reviewer", "started": "2026-11-26T11:20:00",
            "ended": "2026-11-26T11:45:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        write_run(root, "20261126-112000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T11:20:00",
            "ended": "2026-11-26T11:45:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        full = core.list_runs(registry, state, limit=10, now=when)
        check([r["name"] for r in full["latest"]] == [
            "20261126-100000-worker",
            "20261126-090000-worker",
            "20261126-112000-worker",
            "20261126-112000-reviewer",
            "20261126-113000-worker",
            "20261126-111000-worker",
            "20261126-110000-worker",
            "20261126-103000-worker",
        ], f"latest edge-case order wrong: {[r['name'] for r in full['latest']]}")
        check([r["name"] for r in full["needsLook"]] == [
            "20261126-090000-worker",
            "20261126-111000-worker",
            "20261126-103000-worker",
        ], f"needsLook order wrong: {[r['name'] for r in full['needsLook']]}")


def test_run_list_pre_reap_exit_code() -> None:
    """E-2: list_runs treats a still-listed running entry with exit_code as finished until reap runs."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"engine": "claude", "model": "claude-opus-5-5"}})
        when = datetime(2026, 11, 26, 18, 0, 0)
        exit_at = datetime(2026, 11, 26, 16, 5, 0)
        exit_iso = exit_at.isoformat(timespec="seconds")

        exited_ok = write_run(root, "20261126-160000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:00:00",
            "trigger": "1 ready item", "items": ["0001"], "taken": ["0001"],
            "engine": "claude", "model": "claude-opus-5-5", "pid": 999999,
        }, exit_code="0", report="done\n")
        os.utime(exited_ok / "exit_code", (exit_at.timestamp(), exit_at.timestamp()))

        still_running = write_run(root, "20261126-161000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:10:00",
            "trigger": "1 ready item", "items": ["0002"],
            "engine": "claude", "model": "claude-opus-5-5", "pid": 999999,
        })

        state = {**core.empty_state(), "running": [
            {
                "project": "proj", "agent": "worker", "runDir": str(exited_ok),
                "started": "2026-11-26T16:00:00", "trigger": "1 ready item", "items": ["0001"],
                "engine": "claude", "model": "claude-opus-5-5", "pid": 999999,
            },
            {
                "project": "proj", "agent": "worker", "runDir": str(still_running),
                "started": "2026-11-26T16:10:00", "trigger": "1 ready item", "items": ["0002"],
                "engine": "claude", "model": "claude-opus-5-5", "pid": 999999,
            },
        ]}

        got = core.list_runs(registry, state, limit=8, now=when)
        check([r["name"] for r in got["running"]] == ["20261126-161000-worker"],
              f"exited run stayed in running or dead-pid run without exit_code dropped: {got['running']}")
        check([r["name"] for r in got["latest"]] == ["20261126-160000-worker"],
              f"exited pre-reap run missing from latest: {got['latest']}")
        check(got["latest"][0]["outcome"] == "finished" and got["latest"][0]["ended"] == exit_iso,
              f"exited pre-reap run outcome or ended wrong: {got['latest'][0]} vs {exit_iso}")
        check(got["needsLook"] == [], f"clean exited run placed in needsLook: {got['needsLook']}")

        # Non-zero exit_code, missing report, question trigger, essential run, preset ended, and clock skew.
        fail_at = datetime(2026, 11, 26, 16, 15, 0)
        exited_fail = write_run(root, "20261126-161200-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:12:00",
            "trigger": "1 ready item", "items": ["0003"],
        }, exit_code="1")
        os.utime(exited_fail / "exit_code", (fail_at.timestamp(), fail_at.timestamp()))

        exited_no_report = write_run(root, "20261126-161300-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:13:00",
            "trigger": "1 ready item",
        }, exit_code="0")
        os.utime(exited_no_report / "exit_code", (fail_at.timestamp(), fail_at.timestamp()))

        exited_question = write_run(root, "20261126-161400-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:14:00",
            "trigger": "question from Tiago",
        }, exit_code="0")
        os.utime(exited_question / "exit_code", (fail_at.timestamp(), fail_at.timestamp()))

        exited_essential = write_run(root, "20261126-161600-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:16:00",
            "trigger": "essential", "essential": True,
        }, exit_code="0", report="done\n")
        os.utime(exited_essential / "exit_code", (fail_at.timestamp(), fail_at.timestamp()))

        exited_preset = write_run(root, "20261126-161700-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:17:00",
            "ended": "2026-11-26T16:18:00", "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        os.utime(exited_preset / "exit_code", (fail_at.timestamp(), fail_at.timestamp()))

        exited_skewed = write_run(root, "20261126-161900-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T16:19:00",
            "trigger": "1 ready item",
        }, exit_code="0", report="done\n")
        future = datetime(2026, 11, 26, 19, 0, 0)
        os.utime(exited_skewed / "exit_code", (future.timestamp(), future.timestamp()))

        extra_state = {**core.empty_state(), "running": [
            {"project": "proj", "agent": "worker", "runDir": str(still_running), "started": "2026-11-26T16:10:00"},
            {"project": "proj", "agent": "worker", "runDir": str(exited_fail), "started": "2026-11-26T16:12:00"},
            {"project": "proj", "agent": "worker", "runDir": str(exited_no_report), "started": "2026-11-26T16:13:00"},
            {"project": "proj", "agent": "worker", "runDir": str(exited_question), "started": "2026-11-26T16:14:00"},
            {"project": "proj", "agent": "worker", "runDir": str(exited_essential), "started": "2026-11-26T16:16:00", "essential": True},
            {"project": "proj", "agent": "worker", "runDir": str(exited_preset), "started": "2026-11-26T16:17:00"},
            {"project": "proj", "agent": "worker", "runDir": str(exited_skewed), "started": "2026-11-26T16:19:00"},
        ]}
        extra = core.list_runs(registry, extra_state, limit=10, now=when)
        check([r["name"] for r in extra["running"]] == ["20261126-161000-worker"],
              f"extra running list wrong: {extra['running']}")
        by_name = {r["name"]: r for r in extra["latest"]}
        check(by_name["20261126-161200-worker"]["outcome"] == "failed"
              and by_name["20261126-161200-worker"]["ended"] == fail_at.isoformat(timespec="seconds"),
              f"non-zero exit row wrong: {by_name.get('20261126-161200-worker')}")
        check(by_name["20261126-161300-worker"]["outcome"] == "failed",
              f"exit 0 without report not failed: {by_name.get('20261126-161300-worker')}")
        check(by_name["20261126-161400-worker"]["outcome"] == "finished",
              f"question exit 0 without report not finished: {by_name.get('20261126-161400-worker')}")
        check(by_name["20261126-161600-worker"]["outcome"] == "finished",
              f"essential exited run wrong: {by_name.get('20261126-161600-worker')}")
        check(by_name["20261126-161700-worker"]["ended"] == "2026-11-26T16:18:00",
              f"preset ended overwritten: {by_name.get('20261126-161700-worker')}")
        check(by_name["20261126-161900-worker"]["ended"] == when.isoformat(timespec="seconds"),
              f"skewed exit_code mtime did not clamp to now: {by_name.get('20261126-161900-worker')}")
        check([r["name"] for r in extra["needsLook"]] == ["20261126-161300-worker", "20261126-161200-worker"],
              f"needsLook missed pre-reap failed runs: {extra['needsLook']}")

        # Reap settles the exited run; the row in list_runs matches pre-reap exactly.
        pre_row = got["latest"][0]
        core.reap(state, {**config, "inbox": None})
        post = core.list_runs(registry, state, limit=8, now=when)
        post_by_name = {r["name"]: r for r in post["latest"]}
        check(post["running"] == [] and post_by_name.get("20261126-160000-worker") == pre_row,
              f"post-reap row differed from pre-reap: pre={pre_row} post={post['latest']}")

        # End-to-end via `cli/ana runs --json` while state still holds an exited run.
        cli = HERE.parent / "cli" / "ana"
        with tempfile.TemporaryDirectory() as t2:
            tmp2 = Path(t2)
            root2, registry2, _ = make_world(tmp2, {"worker": {}})
            cli_exited = write_run(root2, "20261126-160000-worker", {
                "project": "proj", "agent": "worker", "started": "2026-11-26T16:00:00",
                "trigger": "1 ready item", "items": ["0001"],
            }, exit_code="0", report="done\n")
            os.utime(cli_exited / "exit_code", (exit_at.timestamp(), exit_at.timestamp()))
            cli_running = write_run(root2, "20261126-161000-worker", {
                "project": "proj", "agent": "worker", "started": "2026-11-26T16:10:00",
                "trigger": "1 ready item", "items": ["0002"],
            })
            state_path = tmp2 / "state.json"
            state_path.write_text(json.dumps({**core.empty_state(), "running": [
                {"project": "proj", "agent": "worker", "runDir": str(cli_exited),
                 "started": "2026-11-26T16:00:00", "trigger": "1 ready item", "items": ["0001"]},
                {"project": "proj", "agent": "worker", "runDir": str(cli_running),
                 "started": "2026-11-26T16:10:00", "trigger": "1 ready item", "items": ["0002"]},
            ]}))
            out = subprocess.run(
                [sys.executable, str(cli), "runs", "--json", "--registry", str(registry2), "--state", str(state_path), "--limit", "8"],
                capture_output=True, text=True, timeout=20,
            )
            check(out.returncode == 0, f"ana runs failed: {out.stdout}{out.stderr}")
            snap = json.loads(out.stdout)
            check([r["name"] for r in snap["running"]] == ["20261126-161000-worker"],
                  f"cli ana runs still listed exited run as running: {snap['running']}")
            check(len(snap["latest"]) == 1
                  and snap["latest"][0]["name"] == "20261126-160000-worker"
                  and snap["latest"][0]["outcome"] == "finished"
                  and snap["latest"][0]["ended"] == exit_iso,
                  f"cli ana runs omitted exited run from latest: {snap['latest']}")


def test_dispatch_log_names_items() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true", "takesUnassigned": "true"}})
        log = tmp / "dispatch.jsonl"
        config = {**config, "dispatchLog": str(log)}
        (root / ".ana" / "issues" / "0007-thing.md").write_text(
            core.ana_items.dump({"id": "0007", "title": "thing", "state": "ready"}, "\n"))
        state = core.empty_state()
        core.tick(config, state, registry, at(5, "10:00"))
        events = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
        start = [e for e in events if e.get("event") == "run.start"]
        check(len(start) == 1 and start[0].get("items") == ["0007"], f"run.start omitted the issue: {start}")
        run_dir = Path(start[0]["runDir"])
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("items") == ["0007"], f"the run record omitted the issue: {meta}")
        for _ in range(50):
            if (run_dir / "exit_code").is_file():
                break
            time.sleep(0.05)
        core.reap(state, config)
        ends = [e for e in (json.loads(line) for line in log.read_text().splitlines()) if e.get("event") == "run.end"]
        check(len(ends) == 1 and ends[0].get("items") == ["0007"], f"run.end omitted the issue: {ends}")


def test_projects_counts_open_issues() -> None:
    """`ana project list --json`: each registered project's open issues by state, for the herdr Issues panel."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}}, {"enabled": True, "maxAgents": 3, "maxAgentsWhenContended": 5})
        issues = root / ".ana" / "issues"
        for item_id, state in (("0001", "ready"), ("0002", "ready"), ("0003", "in-progress"), ("0004", "backlog"),
                               ("0005", "split"), ("0006", "done")):
            (issues / f"{item_id}-x.md").write_text(core.ana_items.dump({"id": item_id, "title": "x", "state": state}, "\n"))
        for item_id, state, assignee in (("0009", "ready", "worker"), ("0010", "ready", "human"),
                                         ("0011", "ready", "reviewer"), ("0012", "in-progress", "reviewer"),
                                         ("0013", "ready", "shipper"), ("0014", "ready", "project-manager"),
                                         ("0015", "backlog", "human")):
            (issues / f"{item_id}-x.md").write_text(
                core.ana_items.dump({"id": item_id, "title": "x", "state": state, "assignee": assignee}, "\n"))
        for item_id, state, assignee, line in (("0016", "in-progress", "interactive-session", "Tiago picks a take"),
                                               ("0017", "in-progress", "reviewer", "Cursor usage limit — resets"),
                                               ("0018", "ready", "human", "Tiago grades the cuts"),
                                               ("0019", "in-progress", "worker", "   ")):
            (issues / f"{item_id}-x.md").write_text(core.ana_items.dump(
                {"id": item_id, "title": "x", "state": state, "assignee": assignee, "blockedBy": line}, "\n"))
        (issues / "closed").mkdir()
        (issues / "closed" / "0007-y.md").write_text(core.ana_items.dump({"id": "0007", "title": "y", "state": "done"}, "\n"))
        (issues / "0008-broken.md").write_text("no front matter\n")
        bare = tmp / "bare"
        bare.mkdir()
        data = json.loads(registry.read_text())
        data["projects"].append({**data["projects"][0], "path": str(bare), "name": "bare"})
        odd = tmp / "odd"
        (odd / ".ana").mkdir(parents=True)
        (odd / ".ana" / "settings.json").write_text(json.dumps({"version": 1, "autopilot": {"enabled": True, "maxAgents": "lots"}}))
        data["projects"].append({**data["projects"][0], "path": str(odd), "name": "odd"})
        registry.write_text(json.dumps(data))

        out = subprocess.run([sys.executable, str(cli), "project", "list", "--json", "--registry", str(registry)],
                             capture_output=True, text=True, timeout=20)
        check(out.returncode == 0, f"ana project list --json failed: {out.stdout}{out.stderr}")
        rows = {row["name"]: row for row in json.loads(out.stdout)["projects"]}
        check(set(rows) == {"proj", "bare", "odd"}, f"projects listed: {sorted(rows)}")
        proj = rows["proj"]
        check(proj["root"] == str(root), f"root: {proj}")
        check(proj["counts"] == {"backlog": 2, "ready": 8, "in-progress": 5, "split": 1}, f"counts: {proj['counts']}")
        check(proj["open"] == 16 and proj["unreadable"] == 1, f"open/unreadable: {proj}")
        # The herdr Issues panel's lanes moved to the Ana server (/api/issues/lanes); the list no longer counts them.
        check("lanes" not in proj, f"lanes still listed: {proj.get('lanes')}")
        check(rows["bare"]["counts"] == {"backlog": 0, "ready": 0, "in-progress": 0, "split": 0} and rows["bare"]["open"] == 0,
              f"a project with no issues folder: {rows['bare']}")
        # Each project's own agent cap, as the daemon reads it, for the herdr project caps panel: the contended
        # cap never above maxAgents, and a project with no settings has autopilot off at the default cap of 1.
        check(proj["autopilot"] == {"enabled": True, "maxAgents": 3, "maxAgentsWhenContended": 3},
              f"caps: {proj.get('autopilot')}")
        check(rows["bare"]["autopilot"] == {"enabled": False, "maxAgents": 1, "maxAgentsWhenContended": 1},
              f"caps with no settings: {rows['bare'].get('autopilot')}")
        check(rows["odd"]["autopilot"] == {"enabled": True, "maxAgents": None, "maxAgentsWhenContended": None},
              f"a cap that is not a number: {rows['odd'].get('autopilot')}")

        text = subprocess.run([sys.executable, str(cli), "project", "list", "--registry", str(registry)],
                              capture_output=True, text=True, timeout=20)
        check(text.returncode == 0 and "proj  8 ready, 5 in-progress, 2 backlog, 1 split" in text.stdout,
              f"ana project list text: {text.stdout}{text.stderr}")


def test_take_records_the_issue() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}})
        issues = root / ".ana" / "issues"
        (issues / "0008-do.md").write_text(core.ana_items.dump({"id": "0008", "title": "do", "state": "ready"}, "\n"))
        (issues / "0003-see.md").write_text(core.ana_items.dump(
            {"id": "0003", "title": "see", "state": "ready", "assignee": "reviewer"}, "\n"))
        run_dir = root / ".ana" / "runs" / "20261127-004000-worker"
        run_dir.mkdir(parents=True)
        (run_dir / "meta.json").write_text(json.dumps({"project": "proj", "agent": "worker"}))
        env = {**os.environ, "ANA_RUN_DIR": str(run_dir), "ANA_AGENT": "worker"}

        def ana(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], capture_output=True, text=True, env=env, timeout=20)

        took = ana("issue", "take", "0008", "--dir", str(issues))
        check(took.returncode == 0, f"take failed: {took.stdout}{took.stderr}")
        noted = ana("issue", "working", "0003", "--dir", str(issues))
        check(noted.returncode == 0, f"working failed: {noted.stdout}{noted.stderr}")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("taken") == ["0008", "0003"], f"the run did not record the issues: {meta}")
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({"running": [{
            "project": "proj", "agent": "worker", "runDir": str(run_dir),
            "started": "2026-11-27T00:40:00", "trigger": "2 ready items",
        }]}))
        listed = ana("runs", "--json", "--registry", str(registry), "--state", str(state_path), "--limit", "8")
        check(listed.returncode == 0, f"ana runs failed: {listed.stdout}{listed.stderr}")
        data = json.loads(listed.stdout)
        check(data["running"][0]["taken"] == ["0008", "0003"], f"the running line omitted the issues: {data['running']}")
        config_path = tmp / "config.json"
        config_path.write_text(json.dumps({"presets": {"high": {"maxAgents": 3}}, "defaultIntensity": "high"}))
        shown = ana("runs", "--json", "--registry", str(registry), "--state", str(state_path), "--config", str(config_path))
        check(shown.returncode == 0, f"ana runs --config failed: {shown.stdout}{shown.stderr}")
        check(json.loads(shown.stdout).get("intensity") == {"level": "high", "reason": "schedule default", "slots": 3,
                                                            "levels": {"high": 3}},
              f"ana runs --json omitted the intensity: {shown.stdout}")
        text = ana("runs", "--registry", str(registry), "--state", str(state_path), "--config", str(config_path))
        check(text.stdout.splitlines()[:1] == ["intensity: high (schedule default); agent slots 3"],
              f"ana runs did not lead with the intensity: {text.stdout}")
        text = ana("runs", "--registry", str(registry), "--state", str(state_path), "--limit", "8")
        check("issue 0008, 0003" in text.stdout or "issues 0008, 0003" in text.stdout, f"the list did not name the issues: {text.stdout}")


def test_nearest_ana_dir() -> None:
    """An issue command finds the nearest .ana above the current folder; --dir names a project from elsewhere."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        outer = tmp / "outer"
        (outer / ".ana" / "issues").mkdir(parents=True)
        (outer / ".ana" / "issues" / "0001-outer.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "the outer issue", "state": "ready"}, "\n"))
        inner = outer / "inner"
        (inner / ".ana" / "issues").mkdir(parents=True)
        (inner / ".ana" / "issues" / "0001-inner.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "the inner issue", "state": "ready"}, "\n"))
        nested = inner / "src" / "deep"
        nested.mkdir(parents=True)
        index = inner / ".ana" / "issues" / "index.md"

        def ana(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=cwd, capture_output=True, text=True, timeout=20)

        out = ana(nested, "issue", "index")
        check(out.returncode == 0, f"issue index from a nested folder failed: {out.stdout}{out.stderr}")
        check(index.is_file() and "the inner issue" in index.read_text(), f"the nearest project's index was not written: {out.stdout}")
        check(not (outer / ".ana" / "issues" / "index.md").exists(), "the higher .ana was chosen over the nearest one")

        elsewhere = tmp / "elsewhere"
        elsewhere.mkdir()
        out = ana(elsewhere, "issue", "index")
        check(out.returncode != 0 and str(elsewhere) in out.stderr, f"outside a project did not fail naming its folder: {out.returncode} {out.stderr}")

        index.unlink()
        out = ana(elsewhere, "issue", "index", "--dir", str(inner))
        check(out.returncode == 0 and index.is_file() and "the inner issue" in index.read_text(),
              f"--dir <project> from elsewhere did not select it: {out.stdout}{out.stderr}")
        check(not (inner / "index.md").exists(), "--dir <project> was taken as the issues folder")


def test_project_set() -> None:
    """ana project set writes one value at a dotted path of .ana/settings.json and keeps the rest."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        root = Path(t).resolve() / "proj"
        (root / ".ana").mkdir(parents=True)
        settings = root / ".ana" / "settings.json"
        settings.write_text(json.dumps({"version": 1, "autopilot": {"enabled": True, "maxAgents": 1}}, indent=2) + "\n")
        nested = root / "src" / "deep"
        nested.mkdir(parents=True)

        def ana(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=cwd, capture_output=True, text=True, timeout=20)

        out = ana(root, "project", "set", "autopilot.maxAgents", "2")
        check(out.returncode == 0, f"project set failed: {out.stdout}{out.stderr}")
        data = json.loads(settings.read_text())
        check(data["autopilot"]["maxAgents"] == 2, f"maxAgents was not set to the number 2: {data}")
        check(data["version"] == 1 and data["autopilot"]["enabled"] is True, f"project set lost other keys: {data}")

        out = ana(nested, "project", "set", "autopilot.engines", '["codex"]')
        check(out.returncode == 0, f"project set from a nested folder failed: {out.stdout}{out.stderr}")
        check(json.loads(settings.read_text())["autopilot"]["engines"] == ["codex"], "a nested folder did not edit its project")
        check(not (nested / ".ana").exists(), "project set from a nested folder made a new .ana there")

        out = ana(root, "project", "set", "autopilot.maxAgents.deeper", "1")
        check(out.returncode != 0 and "maxAgents" in out.stderr, f"setting under a number did not refuse: {out.returncode} {out.stderr}")
        check(json.loads(settings.read_text())["autopilot"]["maxAgents"] == 2, "a refused set changed the file")

        settings.unlink()
        out = ana(nested, "project", "set", "autopilot.maxAgents", "3")
        check(out.returncode == 0, f"project set with no settings.json failed: {out.stdout}{out.stderr}")
        check(json.loads(settings.read_text()) == {"version": 1, "autopilot": {"maxAgents": 3}},
              f"a missing settings.json was not created with version 1 and the key: {settings.read_text()}")


def test_agent_set() -> None:
    """`ana agent set` rewrites one frontmatter line of an agent file and leaves the rest byte for byte."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        root = Path(t).resolve() / "proj"
        agent = root / ".ana" / "agents" / "worker" / "agent.md"
        agent.parent.mkdir(parents=True)
        head = "---\nname: worker\nengine: codex\n"
        tail = ("fallbacks: cursor/auto, claude/claude-opus-5-5\n"
                'allowedTools: "Read, Grep"\n---\n')
        body = "You are the worker.\n\n## Steps\n\n1. model: not frontmatter\n"
        agent.write_text(head + "model: gpt-5.5\n" + tail + body)
        nested = root / "src" / "deep"
        nested.mkdir(parents=True)

        def ana(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), "agent", "set", *args], cwd=cwd, capture_output=True, text=True, timeout=20)

        out = ana(root, "worker", "model", "gpt-6.2-sol")
        check(out.returncode == 0, f"agent set failed: {out.stdout}{out.stderr}")
        after = agent.read_text()
        check(after == head + "model: gpt-6.2-sol\n" + tail + body, f"agent set changed more than the model line:\n{after}")
        meta, rest = core.ana_items.parse(after)
        check(meta["model"] == "gpt-6.2-sol" and rest == body, f"agent set did not read back: {meta} {rest!r}")

        out = ana(nested, "worker", "model", "claude-opus-5-5")
        check(out.returncode == 0 and core.ana_items.parse(agent.read_text())[0]["model"] == "claude-opus-5-5",
              f"agent set from a nested folder did not edit the project: {out.stdout}{out.stderr}")

        out = ana(nested, "worker", "triggerSchedule", "0 9 * * *")
        meta, rest = core.ana_items.parse(agent.read_text())
        check(out.returncode == 0 and meta["triggerSchedule"] == "0 9 * * *" and rest == body,
              f"agent set did not add a new key before the closing ---: {out.stdout}{out.stderr}")

        out = ana(root, "ghost", "model", "gpt-6.2-sol")
        check(out.returncode != 0 and "ghost" in out.stderr, f"agent set on a missing agent did not fail: {out.returncode} {out.stderr}")
        check(not (root / ".ana" / "agents" / "ghost").exists(), "agent set created a missing agent's folder")


def test_runs_look() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}})
        write_run(root, "20261126-140000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T14:00:00",
            "ended": "2026-11-26T14:02:00", "trigger": "1 ready item",
        }, exit_code="0")
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({"running": []}))
        out = subprocess.run(
            [sys.executable, str(cli), "runs", "look", "proj/20261126-140000-worker", "--registry", str(registry), "--state", str(state_path)],
            capture_output=True, text=True, timeout=20,
        )
        check(out.returncode == 0 and "looked" in out.stdout, f"ana runs look failed: {out.stdout}{out.stderr}")
        check((root / ".ana" / "runs" / "20261126-140000-worker" / "looked").is_file(), "the looked mark was not written")
        listed = subprocess.run(
            [sys.executable, str(cli), "runs", "--json", "--registry", str(registry), "--state", str(state_path)],
            capture_output=True, text=True, timeout=20,
        )
        data = json.loads(listed.stdout)
        check(data["needsLook"] == [], f"a looked run still needs a look: {data['needsLook']}")
        check(any(r["name"] == "20261126-140000-worker" for r in data["latest"]), "a looked run left the history")


def test_engine_found_off_path() -> None:
    """A bare `claude` in the engine config becomes an absolute path, including when the daemon PATH lacks it."""
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        newest = home / ".nvm" / "versions" / "node" / "v24.2.1" / "bin" / "claude"
        older = home / ".nvm" / "versions" / "node" / "v20.0.0" / "bin" / "claude"
        for tool in (newest, older):
            tool.parent.mkdir(parents=True)
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)
        saved = os.environ.get("PATH")
        os.environ["PATH"] = "/usr/bin:/bin"
        try:
            found = core.resolve_tool("claude", home)
        finally:
            if saved is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved
        check(found == str(newest), f"claude stayed unresolved or picked an older nvm: {found}")
        check(core.resolve_tool(str(newest), home) == str(newest), "an absolute engine path was rewritten")

        on_path = Path(t) / "bin" / "claude"
        on_path.parent.mkdir()
        on_path.write_text("#!/bin/sh\n")
        on_path.chmod(0o755)
        os.environ["PATH"] = str(on_path.parent) + os.pathsep + "/usr/bin:/bin"
        try:
            root = home / "proj"
            agent = core.Agent("proj", root, "worker", root / "agent.md", {}, "work\n")
            cmd = core.launch_command(
                {"engines": {"claude": ["claude", "-p"]}}, agent, "sid", home / "run", resume=False, context="ctx",
            )
        finally:
            if saved is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved
        check(cmd[0] == str(on_path) and cmd[1] == "-p", f"a run still launches the bare name: {cmd[:3]}")


def test_memory_notes_mistakes() -> None:
    """ana note add, ana memory and ana mistake add read and append a project's personal files, dated by `date`."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        root = tmp / "proj"
        (root / ".ana").mkdir(parents=True)
        nested = root / "src"
        nested.mkdir()
        clock = tmp / "clock"
        clock.mkdir()
        fake_date = clock / "date"

        def set_day(value: str) -> None:
            fake_date.write_text(f"#!/bin/sh\necho {value}\n")
            fake_date.chmod(0o755)

        set_day("2031-04-05")
        env = {**os.environ, "PATH": f"{clock}{os.pathsep}{os.environ.get('PATH', '')}"}

        def ana(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=nested, env=env, capture_output=True, text=True, timeout=20)

        note = root / ".ana" / "notes" / "2031-04-05.md"
        out = ana("note", "add", "first line")
        check(out.returncode == 0, f"note add failed: {out.stdout}{out.stderr}")
        check(note.is_file() and note.read_text() == "# 2031-04-05\n\n- first line\n", f"note not created with its heading: {note.read_text() if note.is_file() else 'missing'!r}")
        out = ana("note", "add", "second line")
        check(note.read_text() == "# 2031-04-05\n\n- first line\n- second line\n", f"note bullet not appended at the end: {note.read_text()!r}")

        memory = root / ".ana" / "memory" / "MEMORY.md"
        out = ana("memory")
        check(out.returncode != 0 and str(memory) in out.stderr, f"missing memory did not fail naming its path: {out.returncode} {out.stderr}")
        check(not memory.parent.exists(), "ana memory created the memory folder")
        memory.parent.mkdir()
        memory.write_text("# Memory\n\n- a topic\n")
        out = ana("memory")
        check(out.returncode == 0 and out.stdout == "# Memory\n\n- a topic\n", f"memory not printed: {out.stdout}{out.stderr}")

        store = root / ".ana" / "mistakes.json"
        learnings = root / ".ana" / "learnings.md"
        out = ana("mistake", "add", "--slug", "wrong-flag", "--text", "Used --foo, which is ignored; use --bar.")
        check(out.returncode == 0, f"mistake add failed: {out.stdout}{out.stderr}")
        entry = json.loads(store.read_text())["mistakes"][0]
        check((entry["count"], entry["first_seen"], entry["last_seen"]) == (1, "2031-04-05", "2031-04-05"), f"new mistake entry wrong: {entry}")
        check(learnings.read_text().count("**[wrong-flag]**") == 1, f"learning not appended: {learnings.read_text()}")
        set_day("2031-04-06")
        out = ana("mistake", "add", "--slug", "wrong-flag", "--text", "Used --foo again; use --bar.")
        mistakes = json.loads(store.read_text())["mistakes"]
        check(out.returncode == 0 and len(mistakes) == 1, f"the same slug did not stay one entry: {mistakes} {out.stderr}")
        check((mistakes[0]["count"], mistakes[0]["first_seen"], mistakes[0]["last_seen"], mistakes[0]["text"])
              == (2, "2031-04-05", "2031-04-06", "Used --foo again; use --bar."), f"repeat did not increment: {mistakes[0]}")
        story = learnings.read_text()
        check(story.count("**[wrong-flag]**") == 2 and "## 2031-04-06 — wrong-flag" in story, f"repeat did not add one learning section: {story}")


def test_issues_command() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, _, _ = make_world(tmp, {"worker": {}})
        issues = root / ".ana" / "issues"

        def item(item_id: str, slug: str, **meta: str) -> None:
            (issues / f"{item_id}-{slug}.md").write_text(core.ana_items.dump({"id": item_id, "title": slug, **meta}, "\n"))

        item("0001", "later", state="backlog")
        item("0002", "go", state="ready", assignee="worker", priority="1")
        item("0003", "doing", state="in-progress", assignee="worker")
        item("0004", "old", state="done")

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=root, capture_output=True, text=True, timeout=20)

        out = run("issues")
        check(out.returncode == 0, f"ana issues failed: {out.stdout}{out.stderr}")
        lines = [line for line in out.stdout.splitlines() if line.strip()]
        check([line.split()[0] for line in lines] == ["0002", "0003", "0001"], f"open issues in the wrong order: {lines}")
        check("0004" not in out.stdout, f"a done item was listed: {out.stdout}")
        check(any(line.startswith("0003  in-progress  worker  ") for line in lines), f"in-progress omitted the agent: {lines}")
        ready = run("issues", "--state", "ready")
        check(ready.returncode == 0 and [line.split()[0] for line in ready.stdout.splitlines() if line.strip()] == ["0002"],
              f"ready filter wrong: {ready.stdout}{ready.stderr}")
        several = run("issues", "--state", "backlog,in-progress")
        check([line.split()[0] for line in several.stdout.splitlines() if line.strip()] == ["0003", "0001"],
              f"several states wrong: {several.stdout}")
        bad = run("issues", "--state", "nope")
        check(bad.returncode != 0 and "nope" in bad.stderr, f"a bad state was accepted: {bad.stdout}{bad.stderr}")


def test_issue_tags() -> None:
    cli = HERE.parent / "cli" / "ana"

    def world(tmp: Path):
        root, _, _ = make_world(tmp, {"worker": {}})
        issues = root / ".ana" / "issues"

        def item(item_id: str, title: str, **meta: str) -> None:
            (issues / f"{item_id}-{title.split()[0].lower()}.md").write_text(
                core.ana_items.dump({"id": item_id, "title": title, **meta}, "\n"))

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=root, capture_output=True, text=True, timeout=20)

        return item, run

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0002", "Fix the filter", state="ready", assignee="worker", tags="bug, cli")
        item("0004", "Index column", state="backlog", tags="bug")
        item("0003", "Other work", state="in-progress", assignee="worker")
        item("0007", "shipped", state="done", tags="bug")

        listed = run("issues", "--tag", "bug,cli")
        check(listed.returncode == 0 and listed.stdout == (
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
        ), f"comma filter wrong: {listed.stdout}{listed.stderr}")
        repeated = run("issues", "--tag", "bug", "--tag", "cli")
        check(repeated.stdout == listed.stdout, f"repeated flag differed: {repeated.stdout}")
        check("0007" not in listed.stdout, f"a done item matched a tag: {listed.stdout}")
        done = run("issues", "--state", "done", "--tag", "bug")
        check(done.returncode == 0 and done.stdout == "0007  done  shipped\n", f"state plus tag wrong: {done.stdout}{done.stderr}")

        grouped = run("issues", "--group", "tag")
        check(grouped.returncode == 0 and grouped.stdout == (
            "bug\n"
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
            "\n"
            "cli\n"
            "0002  ready  worker  Fix the filter\n"
            "\n"
            "untagged\n"
            "0003  in-progress  worker  Other work\n"
        ), f"grouping wrong: {grouped.stdout!r} {grouped.stderr}")
        filtered = run("issues", "--tag", "bug", "--group", "tag")
        check(filtered.returncode == 0 and filtered.stdout == (
            "bug\n"
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
            "\n"
            "cli\n"
            "0002  ready  worker  Fix the filter\n"
        ), f"filter then group dropped a tag or kept untagged: {filtered.stdout!r}")

        empty = run("issues", "--group", "tag", "--tag", "missing")
        check(empty.returncode == 0 and empty.stdout == "none\n", f"empty group was not none: {empty.stdout!r}{empty.stderr}")
        blank = run("issues", "--tag", "bug,")
        check(blank.returncode != 0 and "tag is empty" in blank.stderr, f"empty tag accepted: {blank.stdout}{blank.stderr}")
        bad = run("issues", "--group", "nope")
        check(bad.returncode != 0 and "group 'nope' is not one of tag" in bad.stderr, f"bad group accepted: {bad.stdout}{bad.stderr}")
        missing_cmd = run("issue", "tag")
        check(missing_cmd.returncode != 0, f"a tag-writing command exists: {missing_cmd.stdout}{missing_cmd.stderr}")
        help_out = run("--help")
        check("[--tag bug,cli]" in help_out.stdout and "[--group tag]" in help_out.stdout, f"help line missing flags: {help_out.stdout}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0010", "upper", state="backlog", tags="Bug")
        item("0011", "lower", state="backlog", tags="bug")
        out = run("issues", "--group", "tag")
        check(out.stdout == "Bug\n0010  backlog  upper\n\nbug\n0011  backlog  lower\n", f"uppercase did not sort first: {out.stdout!r}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0005", "named", state="backlog", tags="untagged")
        item("0008", "late", state="backlog", tags="zzz")
        item("0006", "bare", state="ready")
        out = run("issues", "--group", "tag")
        check(out.stdout == (
            "untagged\n"
            "0005  backlog  named\n"
            "\n"
            "zzz\n"
            "0008  backlog  late\n"
            "\n"
            "untagged\n"
            "0006  ready  bare\n"
        ), f"catch-all merged with the tag or did not stay last: {out.stdout!r}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0012", "odd", state="backlog", tags="Not A Slug")
        plain = run("issues")
        check(plain.returncode == 0 and "0012  backlog  odd" in plain.stdout, f"an odd tag hid the issue: {plain.stdout}{plain.stderr}")
        matched = run("issues", "--tag", "Not A Slug")
        check(matched.returncode == 0 and matched.stdout == "0012  backlog  odd\n", f"a non-slug tag did not match: {matched.stdout}{matched.stderr}")


def test_ana_command_path() -> None:
    check(core.ANA_BIN == HERE.parent / "cli", f"ana command is not cli/: {core.ANA_BIN}")
    check(not hasattr(core, "ANA_TOOLS"), "ANA_TOOLS allow-list still exists after dropping --allowedTools")


def test_ana_runs_command() -> None:
    cli = HERE.parent / "cli" / "ana"
    shim = HERE.parent / "agent-layer" / "bin" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {}})
        write_run(root, "20261126-150000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-11-26T15:00:00",
            "ended": "2026-11-26T15:05:00", "trigger": "manual",
            "engine": "claude", "model": "claude-opus-5-5",
        }, exit_code="0", report="done\n")
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({"running": []}))
        out = subprocess.run(
            [sys.executable, str(cli), "runs", "--json", "--registry", str(registry), "--state", str(state_path), "--limit", "8"],
            capture_output=True, text=True, timeout=20,
        )
        check(out.returncode == 0, f"ana runs failed: {out.stdout}{out.stderr}")
        data = json.loads(out.stdout)
        check(data["latest"][0]["outcome"] == "finished" and data["latest"][0]["name"] == "20261126-150000-worker", f"ana runs json wrong: {data}")
        check(data["latest"][0]["engine"] == "claude" and data["latest"][0]["model"] == "claude-opus-5-5",
              f"ana runs json omitted engine/model: {data['latest'][0]}")
        check(data["needsLook"] == [] and data["running"] == [], f"a finished run was filed under needs a look or running: {data}")
        created = subprocess.run(
            [sys.executable, str(cli), "issue", "new", "thing", "A title", "--dir", str(root / ".ana" / "issues")],
            capture_output=True, text=True, timeout=20,
        )
        check(created.returncode == 0 and "0001-thing.md" in created.stdout, f"issue new via cli/ana failed: {created.stdout}{created.stderr}")
        help_out = subprocess.run([sys.executable, str(shim), "--help"], capture_output=True, text=True, timeout=20)
        check(help_out.returncode == 0 and "runs" in help_out.stdout, f"old ana path did not forward: {help_out.stdout}{help_out.stderr}")


def test_ana_daemon_verbs() -> None:
    """The daemon's verbs answer on ana. The autopilot file stays what the login service starts."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"project-manager": {"triggerSchedule": "0 9 * * 1"}})
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        flags = ["--config", str(cfg), "--state", str(state), "--registry", str(registry)]

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args, *flags], capture_output=True, text=True, timeout=20)

        out = run("status")
        check(out.returncode == 0 and "project proj: enabled" in out.stdout, f"ana status failed: {out.stdout}{out.stderr}")
        out = run("run", "proj", "project-manager", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout, f"ana run --dry-run failed: {out.stdout}{out.stderr}")
        out = run("intensity", "off", "--for", "2h")
        check(out.returncode == 0 and "intensity: off (manual" in out.stdout, f"ana intensity failed: {out.stdout}{out.stderr}")
        before = core.next_schedule_change(config, datetime.now())
        out = run("intensity", "high", "--until-change")
        after = core.next_schedule_change(config, datetime.now())
        override = json.loads(state.read_text())["override"]
        ends = {change[0].isoformat(timespec="minutes") if change else None for change in (before, after)}
        check(out.returncode == 0 and override["intensity"] == "high" and override["until"] in ends,
              f"ana intensity --until-change: {override} not in {ends}: {out.stdout}{out.stderr}")
        saved = state.read_bytes()
        for bad in (("high", "--until-change", "--for", "2h"), ("auto", "--until-change")):
            out = run("intensity", *bad)
            check(out.returncode != 0 and state.read_bytes() == saved, f"ana intensity {bad} accepted: {out.stdout}{out.stderr}")
        out = subprocess.run([sys.executable, str(cli), "agent"], capture_output=True, text=True, timeout=20)
        check(out.returncode != 0 and "install" in out.stdout + out.stderr and "rename" in out.stdout + out.stderr, f"ana agent lost install/rename: {out.stdout}{out.stderr}")
        _, shipper_registry, _ = make_world(tmp / "ship", {"shipper": {"devEnv": "true"}})
        shipper = core.find_agent(shipper_registry, "proj", "shipper")
        check("ana claim" in core.run_context(shipper, tmp), "a devEnv agent is not told to claim with ana")
        check("--allowedTools" not in core.engine_options(shipper), "devEnv Claude still got a positive allow-list")


def test_unreadable_item_is_skipped_and_reported() -> None:
    """One item file that cannot be read no longer stops its project: the other items still fire their
    agent, the skipped file is named in the log, and the inbox hears about it once per file and error."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"
        (issues / "0001-good.md").write_text(core.ana_items.dump({"id": "0001", "title": "good", "state": "ready", "assignee": "worker"}, "\nnotes\n"))
        (issues / "0002-unassigned.md").write_text(core.ana_items.dump({"id": "0002", "title": "free", "state": "ready"}, "\nnotes\n"))
        bad = issues / "0003-broken.md"
        bad.write_text(core.ana_items.dump({"id": "0003", "title": "broken", "state": "nonsense", "assignee": "worker"}, "\nnotes\n"))
        posts = tmp / "posts.jsonl"
        inbox = tmp / "fake-inbox"
        inbox.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            f"open({str(posts)!r}, 'a').write(json.dumps({{'args': sys.argv[1:], 'request': json.loads(sys.stdin.read())}}) + '\\n')\n"
            "print(json.dumps({'entry': 'ib-bad', 'state': 'open'}))\n"
        )
        inbox.chmod(0o755)
        config = {**config, "inbox": [str(inbox)], "dispatchLog": str(tmp / "dispatch.jsonl")}

        got = {d.agent: d for d in core.tick(config, core.empty_state(), registry, at(-1, "21:05"), dry_run=True)}
        worker = got["proj/worker"]
        check(worker.action == "fire", f"one unreadable file stopped the worker: {worker}")
        check("2 ready items (assigned to it or unassigned)" in worker.reason, f"an unassigned-taking worker's reason is wrong: {worker.reason}")
        reviewer = got["proj/reviewer"]
        check(reviewer.action == "skip" and "skipped unreadable 0003-broken.md" in reviewer.reason,
              f"the skip reason does not name the unreadable file: {reviewer.reason}")

        state = core.empty_state()
        for _ in range(3):
            core.report_unreadable_items(config, "proj", root, state)
        sent = [json.loads(line)["request"] for line in posts.read_text().splitlines()]
        check(len(sent) == 1, f"the same bad file was posted more than once: {len(sent)}")
        check("0003-broken.md" in sent[0]["title"] and "nonsense" in sent[0]["summary"] and "ana validate" in sent[0]["detail"],
              f"the inbox post does not name the file, the error and the fix: {sent[0]}")
        logged = [json.loads(line) for line in Path(config["dispatchLog"]).read_text().splitlines()]
        events = [e for e in logged if e.get("event") == "item.unreadable"]
        check(len(events) == 1 and events[0]["file"] == "0003-broken.md" and "nonsense" in events[0]["error"]
              and events[0]["inbox"] == "ib-bad", f"the dispatch log does not name the skipped file once: {events}")

        bad.write_text(core.ana_items.dump({"id": "0003", "title": "broken", "state": "other", "assignee": "worker"}, "\nnotes\n"))
        core.report_unreadable_items(config, "proj", root, state)
        check(len(posts.read_text().splitlines()) == 2, "a changed error was not posted again")

        bad.write_text(core.ana_items.dump({"id": "0003", "title": "fixed", "state": "ready", "assignee": "worker"}, "\nnotes\n"))
        core.report_unreadable_items(config, "proj", root, state)
        check("proj" not in state["unreadableItems"], "a fixed file is still remembered as unreadable")
        bad.write_text(core.ana_items.dump({"id": "0003", "title": "broken", "state": "other", "assignee": "worker"}, "\nnotes\n"))
        core.report_unreadable_items(config, "proj", root, state)
        check(len(posts.read_text().splitlines()) == 3, "a file that broke again after a fix was not posted again")

        # The daemon's own tick does the reporting (not a dry run).
        live = core.empty_state()
        core.tick({**config, "defaultIntensity": "off", "schedule": []}, live, registry, at(0, "10:00"))
        check(live.get("unreadableItems", {}).get("proj", {}).get("0003-broken.md"), "a live tick did not report the unreadable file")


def test_plan_no_hold() -> None:
    """The roadmap never holds the daemon (ana 0142): with an active milestone, a ready item for the worker that
    is off the plan is waited for like any other, a `roadmapGate` left in the settings changes nothing, and
    `ana issue status` has no plan-held count."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        budget = tmp / "budget"
        budget.write_text("#!/bin/sh\necho available\n")
        budget.chmod(0o755)
        config["budget"] = [str(budget)]
        settings = root / ".ana" / "settings.json"
        data = json.loads(settings.read_text())
        settings.write_text(json.dumps({**data, "roadmapGate": True}))  # left over from 0125: ignored
        roadmap = root / ".ana" / "roadmap"
        roadmap.mkdir()
        when = at(-1, "21:05")
        today = when.date()
        (roadmap / "q-now.md").write_text(core.ana_items.dump(
            {"id": "q-now", "title": "Milestone q-now", "kind": "date", "starts": (today - timedelta(days=5)).isoformat(),
             "ends": (today + timedelta(days=5)).isoformat(), "status": "open",
             "lockedAt": (today - timedelta(days=30)).isoformat(), "lockedBy": "claude:s"}, "\n## Why\n"))
        (roadmap / "torn.md").write_text("---\nid: torn\n")
        issues = root / ".ana" / "issues"
        for slug, meta in (("unlinked", {"id": "0002"}), ("torn", {"id": "0003", "milestone": "torn"})):
            (issues / f"{meta['id']}-{slug}.md").write_text(core.ana_items.dump(
                {"title": slug, "type": "feature", "state": "ready", "assignee": "worker", **meta}, "\nnotes\n"))
        worker = core.find_agent(registry, "proj", "worker")
        held: dict = {}
        waiting = sorted(core.item_id(p) for p in core.agent_waiting(worker, when, held))
        check(waiting == ["0002", "0003"] and not held, f"off-plan items are waited for, nothing held: {waiting} {held}")
        check(not hasattr(core, "plan_held"), "the plan hold is gone")
        got = {d.agent: d for d in core.tick(config, core.empty_state(), registry, when, dry_run=True)}
        check(got["proj/worker"].action != "skip" or "off the plan" not in got["proj/worker"].reason,
              f"the tick does not skip the worker over the plan: {got['proj/worker']}")
        out = subprocess.run([sys.executable, str(HERE.parent / "cli" / "ana"), "issue", "status", "--json", "--today", today.isoformat(), "--dir", str(root)],
                             capture_output=True, text=True, timeout=30)
        report = json.loads(out.stdout)
        statuses = {i["id"]: i["status"] for i in report["buckets"]["forWorker"]["items"]}
        check("planHeld" not in statuses.values() and "planHeld" not in report["buckets"]["forWorker"],
              f"ana issue status has no plan-held status or count: {report['buckets']['forWorker']}")
        out = subprocess.run([sys.executable, str(HERE.parent / "cli" / "ana"), "issue", "status", "--today", today.isoformat(), "--dir", str(root)],
                             capture_output=True, text=True, timeout=30)
        check("plan-held" not in out.stdout and "off the plan" not in out.stdout, f"the text status says nothing of a plan hold: {out.stdout}")


def test_item_candidate_routes_waiting_held_and_unreadable() -> None:
    """item_candidate routes the same with one read of the item folder: a ready item waiting for an
    agent is fired for, a dependsOn hold is skipped with its reason, and an unreadable file is named."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "shipper": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"

        def item(slug: str, **meta) -> Path:
            path = issues / f"{meta['id']}-{slug}.md"
            path.write_text(core.ana_items.dump({"title": slug, **meta}, "\nnotes\n"))
            return path

        waiting_path = item("waiting", id="0001", state="ready", assignee="worker")
        held_path = item("held", id="0002", state="ready", assignee="reviewer", dependsOn="0099")
        item("base", id="0099", state="in-progress", assignee="worker")
        bad_path = issues / "0004-broken.md"
        bad_path.write_text(core.ana_items.dump({"id": "0004", "title": "broken", "state": "nonsense"}, "\nnotes\n"))
        settings = core.project_settings(root)
        now = at(-1, "21:05")
        agents = {name: core.find_agent(registry, "proj", name) for name in ("worker", "reviewer", "shipper")}

        found = core.item_candidate({}, {}, agents["worker"], settings, 0, now, True)
        check(isinstance(found, core.Candidate), f"worker with a waiting item did not get a candidate: {found}")
        check([core.item_id(p) for p in found.waiting] == ["0001"],
              f"worker's waiting items are wrong: {found.waiting}")

        reviewer_held: dict = {}
        check(core.agent_waiting(agents["reviewer"], now, reviewer_held) == [], "reviewer should wait on 0099")
        check(reviewer_held.get(held_path) == "0002 waits on 0099 (not yet past review)",
              f"reviewer's dependsOn hold reason is wrong: {reviewer_held}")
        found = core.item_candidate({}, {}, agents["reviewer"], settings, 1, now, True)
        check(isinstance(found, core.Decision) and found.action == "skip", f"reviewer did not skip: {found}")
        check("0002 waits on 0099 (not yet past review)" in found.reason,
              f"reviewer's skip reason lost the dependsOn hold: {found.reason}")
        check("skipped unreadable 0004-broken.md" in found.reason,
              f"reviewer's skip reason did not report the unreadable file: {found.reason}")

        found = core.item_candidate({}, {}, agents["shipper"], settings, 2, now, True)
        check(isinstance(found, core.Decision) and found.action == "skip", f"shipper did not skip: {found}")
        check("skipped unreadable 0004-broken.md" in found.reason,
              f"shipper's skip reason did not report the unreadable file: {found.reason}")


def test_item_candidate_reads_items_once_per_agent() -> None:
    """One item_candidate call reads the item folder once, however many checks it makes (0164):
    three agents without waitsForDependencies and nothing waiting read each of 10 item files once per
    agent (30 reads), at most the two passes per agent 9648a456 made (60); master made three (90)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {
            "a": {"triggerAssigned": "true"},
            "b": {"triggerAssigned": "true"},
            "c": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        issues = root / ".ana" / "issues"
        for i in range(1, 11):
            (issues / f"{i:04d}-item.md").write_text(core.ana_items.dump(
                {"id": f"{i:04d}", "title": "item", "state": "backlog", "assignee": "human"}, "\nnotes\n"))
        settings = core.project_settings(root)
        agents = [core.find_agent(registry, "proj", name) for name in ("a", "b", "c")]
        issues_dir = issues.resolve()
        reads = 0
        orig_read_text = Path.read_text

        def counting_read_text(self, *a, **k):
            nonlocal reads
            try:
                if self.resolve().is_relative_to(issues_dir):
                    reads += 1
            except OSError:
                pass
            return orig_read_text(self, *a, **k)

        with patch.object(Path, "read_text", counting_read_text):
            for seq, agent in enumerate(agents):
                core.item_candidate({}, {}, agent, settings, seq, at(-1, "21:05"), True)
        check(reads <= 2 * 10 * len(agents),
              f"item_candidate read item files {reads} times for 3 agents over 10 item files; expected at most 60")


def test_dependency_gate() -> None:
    """Every item-triggered agent is held on incomplete `dependsOn` items with no agent key needed:
    non-shippers wait until each dependency has passed review or closed as completed, the shipper waits
    until each dependency ships, and a discarded/deferred/missing dependency holds for good. Legacy
    `waitsForDependencies` still parses with no error and is ignored."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "shipper": {"triggerAssigned": "true"},
            "worker": {"triggerAssigned": "true", "waitsForDependencies": "true"},
            "reviewer": {"triggerAssigned": "true"},
        }, settings={"enabled": True, "maxAgents": 3})
        budget = tmp / "budget"
        budget.write_text("#!/bin/sh\necho available\n")
        budget.chmod(0o755)
        config["budget"] = [str(budget)]
        issues = root / ".ana" / "issues"

        def item(slug: str, **meta) -> Path:
            path = issues / f"{meta['id']}-{slug}.md"
            path.write_text(core.ana_items.dump({"title": slug, **meta}, "\nnotes\n"))
            return path

        def decide() -> dict:
            return {d.agent: d for d in core.tick(config, core.empty_state(), registry, at(-1, "21:05"), dry_run=True)}

        check(not core.find_agent(registry, "proj", "worker").problems, "retired waitsForDependencies produced a loader problem")
        check(not core.find_agent(registry, "proj", "shipper").problems, "shipper without waitsForDependencies has a problem")

        # Shipper waits until the dependency ships, even after it passes review (with no key needed).
        item("base", id="0070", state="ready", assignee="human", reviewVerdict="pass")
        item("top", id="0071", state="ready", assignee="shipper", dependsOn="0070")
        got = decide()
        check(got["proj/shipper"].action == "skip" and "0071 waits on 0070" in got["proj/shipper"].reason
              and "not yet past review" not in got["proj/shipper"].reason,
              f"the shipper was not held on an unshipped dependency: {got['proj/shipper']}")
        try:
            core.pinned_items(core.find_agent(registry, "proj", "shipper"), "0071")
            fail("ana run --issue pinned an item held on its dependency")
        except core.AutopilotError as error:
            check("0071 waits on 0070" in str(error), f"--issue refusal does not name the dependency: {error}")

        core.ana_items.close_item(issues, "0070")
        got = decide()
        check(got["proj/shipper"].action == "fire", f"the shipper did not fire once the dependency shipped: {got['proj/shipper']}")
        (issues / "0071-top.md").unlink()

        # Worker and reviewer wait while the dependency is in progress (or failed review), and fire once it passes review.
        item("other-base", id="0080", state="in-progress", assignee="worker")
        item("other-top", id="0081", state="ready", assignee="worker", dependsOn="0080")
        item("other-rev", id="0082", state="ready", assignee="reviewer", dependsOn="0080")
        got = decide()
        check(got["proj/worker"].action == "skip" and "0081 waits on 0080 (not yet past review)" in got["proj/worker"].reason,
              f"worker was not held on in-progress dependency: {got['proj/worker']}")
        check(got["proj/reviewer"].action == "skip" and "0082 waits on 0080 (not yet past review)" in got["proj/reviewer"].reason,
              f"reviewer was not held on in-progress dependency: {got['proj/reviewer']}")
        try:
            core.pinned_items(core.find_agent(registry, "proj", "worker"), "0081")
            fail("ana run --issue pinned worker item held on unreviewed dependency")
        except core.AutopilotError as error:
            check("0081 waits on 0080 (not yet past review)" in str(error), f"worker --issue refusal wrong: {error}")

        # Once 0080 passes review, worker (even if it still has waitsForDependencies) and reviewer are released.
        item("other-base", id="0080", state="ready", assignee="human", reviewVerdict="pass")
        got = decide()
        check(got["proj/worker"].action == "fire", f"worker was still held after dependency passed review: {got['proj/worker']}")
        check(got["proj/reviewer"].action == "fire", f"reviewer was still held after dependency passed review: {got['proj/reviewer']}")
        (issues / "0080-other-base.md").unlink()
        (issues / "0081-other-top.md").unlink()
        (issues / "0082-other-rev.md").unlink()

        # A dependency that will never complete (discarded, even if once reviewed, or missing) holds for good.
        item("dead", id="0090", state="ready", assignee="worker", reviewVerdict="pass")
        core.ana_items.close_item(issues, "0090", closed_as="discarded")
        item("on-dead", id="0091", state="ready", assignee="shipper", dependsOn="0090")
        item("on-missing", id="0092", state="ready", assignee="shipper", dependsOn="0099")
        item("worker-dead", id="0093", state="ready", assignee="worker", dependsOn="0090")
        held = {}
        core.agent_waiting(core.find_agent(registry, "proj", "shipper"), held=held)
        reasons = sorted(held.values())
        check(any("0090 (closed as discarded), which will not ship" in r for r in reasons), f"a discarded dependency is not named: {reasons}")
        check(any("0099 (has no file), which will not ship" in r for r in reasons), f"a missing dependency is not named: {reasons}")
        worker_held = {}
        core.agent_waiting(core.find_agent(registry, "proj", "worker"), held=worker_held)
        check(any("0090 (closed as discarded), which will not ship" in r for r in worker_held.values()),
              f"worker did not hold on a discarded dependency: {worker_held}")
        out = subprocess.run([sys.executable, str(HERE.parent / "cli" / "ana"), "validate", "--json", "--dir", str(root)],
                             capture_output=True, text=True, timeout=30)
        problems = [p["message"] for p in json.loads(out.stdout)["problems"]]
        check(any("0091 depends on 0090 (closed as discarded), which will not ship" in m for m in problems),
              f"ana validate does not report the discarded dependency: {problems}")
        check(any("dependsOn 0099 has no file" in m for m in problems), f"ana validate does not report the missing dependency: {problems}")


def test_dependency_reasons_do_not_change_dispatch() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true"}})
        budget = tmp / "budget"
        budget.write_text("#!/bin/sh\necho available\n")
        budget.chmod(0o755)
        config["budget"] = [str(budget)]
        issues = root / ".ana" / "issues"
        dependency = issues / "0001-base.md"
        dependent = issues / "0002-dependent.md"
        for verdict, expected in (("fail", "skip"), ("pass", "fire")):
            dependency.write_text(core.ana_items.dump(
                {"id": "0001", "title": "Base", "state": "ready", "assignee": "human", "reviewVerdict": verdict},
                "\n",
            ))
            fields = {"id": "0002", "title": "Dependent", "state": "ready", "assignee": "worker", "dependsOn": "0001"}
            for reasons in ({}, {"dependsWhy": "0001: needs the base"}):
                dependent.write_text(core.ana_items.dump({**fields, **reasons}, "\n"))
                decision = next(d for d in core.tick(
                    config, core.empty_state(), registry, at(-1, "21:05"), dry_run=True,
                ) if d.agent == "proj/worker")
                check(decision.action == expected, f"dependency verdict {verdict} with {reasons}: {decision}")


def test_daemon_stops_cleanly() -> None:
    """SIGTERM during a tick lets the tick finish and save before the daemon exits 0; SIGTERM during the
    sleep between ticks exits at once."""
    import signal

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"project-manager": {}})
        posts = tmp / "posts.jsonl"
        inbox = tmp / "slow-inbox"
        inbox.write_text(  # slow enough that the signal lands while the tick is posting
            f"#!{sys.executable}\nimport json, sys, time\ntime.sleep(3)\n"
            f"open({str(posts)!r}, 'a').write(json.dumps(json.loads(sys.stdin.read())) + '\\n')\n"
            "print(json.dumps({'entry': 'ib-slow', 'state': 'open'}))\n"
        )
        inbox.chmod(0o755)
        log = tmp / "dispatch.jsonl"
        quiet = {**config, "presets": {"off": {"maxAgents": 0}}, "schedule": [], "defaultIntensity": "off",
                 "inbox": [str(inbox)], "dispatchLog": str(log)}
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(quiet))
        run = finished_run(tmp, "a-done", "0", "# Report\n\nDone.\n")
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({**core.empty_state(), "running": [run]}))
        cmd = [sys.executable, str(CLI), "--config", str(cfg), "--state", str(state_path), "--registry", str(registry),
               "daemon", "--interval", "60"]

        daemon = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.5)  # inside the tick: reaping the finished run, its inbox post still sleeping
        daemon.send_signal(signal.SIGTERM)
        out, _ = daemon.communicate(timeout=30)
        check(daemon.returncode == 0, f"the daemon did not exit 0 on SIGTERM: {daemon.returncode} {out}")
        check(posts.is_file() and len(posts.read_text().splitlines()) == 1, f"the tick was cut short: no inbox post. {out}")
        saved = json.loads(state_path.read_text())
        check(saved["running"] == [], f"the finished tick's state was not saved: {saved['running']}")
        check(json.loads((Path(run["runDir"]) / "meta.json").read_text()).get("inboxPost") == "ib-slow", "the reaped run's post was not recorded")
        check(any(json.loads(line).get("event") == "daemon.stop" for line in log.read_text().splitlines()), "no daemon.stop in the log")

        daemon = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(3)  # nothing to post now: the tick is over and it sleeps out its 60s interval
        started = time.monotonic()
        daemon.send_signal(signal.SIGTERM)
        out, _ = daemon.communicate(timeout=30)
        check(daemon.returncode == 0 and time.monotonic() - started < 10,
              f"a signal during the sleep did not exit at once: {daemon.returncode} after {time.monotonic() - started:.1f}s {out}")


def test_run_saved_at_launch_and_orphans_adopted() -> None:
    """A run is saved the moment it is launched. A run the state lost is adopted: a dead one is reaped and
    its in-progress item put back to ready; a live one is tracked, not reaped."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true"}})
        saves = []
        core.persist_state = lambda current: saves.append([r["runDir"] for r in current.get("running", [])])
        try:
            run = core.dispatch(config, core.empty_state(), core.find_agent(registry, "proj", "worker"), at(-1, "21:05"), "x", False)
        finally:
            core.persist_state = None
        check(saves and run["runDir"] in saves[-1], f"the run was not saved at launch: {saves}")
        for _ in range(50):
            if (Path(run["runDir"]) / "exit_code").is_file():
                break
            time.sleep(0.1)

        issues = root / ".ana" / "issues"
        runs = root / ".ana" / "runs"
        dead_dir = runs / "20261123-090000-worker"
        dead_dir.mkdir(parents=True)
        gone = subprocess.Popen(["true"])
        gone.wait()
        (dead_dir / "meta.json").write_text(json.dumps({"project": "proj", "agent": "worker", "runDir": str(dead_dir),
                                                         "pid": gone.pid, "started": "2026-11-23T09:00:00", "trigger": "x"}))
        (dead_dir / "exit_code").write_text("0\n")
        (issues / "0001-stuck.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "stuck", "state": "in-progress", "assignee": "worker", "takenBy": dead_dir.name}, "\nnotes\n"))
        live_dir = runs / "20261123-091000-worker"
        live_dir.mkdir()
        alive = subprocess.Popen(["sleep", "30"])
        try:
            (live_dir / "meta.json").write_text(json.dumps({"project": "proj", "agent": "worker", "runDir": str(live_dir),
                                                             "pid": alive.pid, "started": "2026-11-23T09:10:00", "trigger": "x"}))
            state = {**core.empty_state(), "running": []}
            quiet = {**config, "presets": {"off": {"maxAgents": 0}}, "schedule": [], "defaultIntensity": "off"}
            core.tick(quiet, state, registry, at(-1, "21:05"))
            meta = core.ana_items.read(issues / "0001-stuck.md")
            check(meta["state"] == "ready" and not meta.get("takenBy"), f"a lost run's in-progress item was not put back: {meta}")
            check("ended" in json.loads((dead_dir / "meta.json").read_text()), "the adopted dead run was not reaped")
            tracked = [r["runDir"] for r in state["running"]]
            check(tracked == [str(live_dir)], f"the live lost run is not tracked (and only it): {tracked}")
            core.tick(quiet, state, registry, at(-1, "21:06"))
            check([r["runDir"] for r in state["running"]] == [str(live_dir)], "a run was adopted twice")
        finally:
            alive.kill()
            alive.wait()


def _state_writer(tmp: Path) -> Path:
    """A script that writes a state file as a separate autopilot process would: `append NAME N` appends N
    running entries through update_state, `save N` saves N times with no lock, `hold SECONDS` holds the lock."""
    script = tmp / "state-writer.py"
    script.write_text(
        f"import sys, time\nsys.path.insert(0, {str(HERE)!r})\nimport autopilot_core as core\n"
        "from pathlib import Path\n"
        "path, mode = Path(sys.argv[1]), sys.argv[2]\n"
        "if mode == 'append':\n"
        "    for i in range(int(sys.argv[4])):\n"
        "        with core.update_state(path) as state:\n"
        "            state['running'].append({'runDir': f'{sys.argv[3]}-{i}'})\n"
        "elif mode == 'save':\n"
        "    for i in range(int(sys.argv[3])):\n"
        "        core.save_json(path, {**core.empty_state(), 'n': i, 'pad': 'x' * 2000})\n"
        "elif mode == 'hold':\n"
        "    with core.update_state(path) as state:\n"
        "        print('held', flush=True)\n"
        "        time.sleep(float(sys.argv[3]))\n"
        "        state['held'] = True\n"
    )
    return script


def test_state_writers_lose_nothing() -> None:
    """update_state serializes writers across processes (none loses an entry); save_json survives two
    processes saving one path at once; a block that raises saves nothing and releases the lock (0175)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        script = _state_writer(tmp)
        path = tmp / "state" / "state.json"  # the folder does not exist yet: the first writer creates it

        writers = [subprocess.Popen([sys.executable, str(script), str(path), "append", name, "200"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for name in ("a", "b")]
        results = [(w.wait(timeout=120), w.stderr.read()) for w in writers]
        for w in writers:
            w.stdout.close()
            w.stderr.close()
        check(all(code == 0 for code, _ in results), f"a locked writer failed: {results}")
        running = json.loads(path.read_text())["running"]
        check(len(running) == 400 and len({r["runDir"] for r in running}) == 400,
              f"locked writers lost entries: {len(running)} entries, {len({r['runDir'] for r in running})} distinct")
        check(core.state_lock_path(path) == tmp / "state" / "state.json.lock" and core.state_lock_path(path).is_file(),
              "update_state did not create <path>.lock")

        plain = tmp / "plain" / "state.json"
        savers = [subprocess.Popen([sys.executable, str(script), str(plain), "save", "200"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        results = [(w.wait(timeout=120), w.stderr.read()) for w in savers]
        for w in savers:
            w.stdout.close()
            w.stderr.close()
        check(all(code == 0 for code, _ in results), f"two processes saving one path collided: {results}")
        check(isinstance(json.loads(plain.read_text()), dict), "the saved file is not one whole JSON document")
        check(sorted(p.name for p in plain.parent.iterdir()) == ["state.json"],
              f"save_json left a temporary file behind: {sorted(p.name for p in plain.parent.iterdir())}")

        before = path.read_bytes()
        raised = None
        try:
            with core.update_state(path) as state:
                state["running"].clear()
                state["override"] = {"intensity": "high", "until": None}
                raise ValueError("boom")
        except ValueError as err:
            raised = err
        check(str(raised) == "boom", f"the block's exception did not reach the caller: {raised!r}")
        check(path.read_bytes() == before, "a block that raised still saved the state")
        started = time.monotonic()
        after = subprocess.run([sys.executable, str(script), str(path), "hold", "0"], capture_output=True, text=True, timeout=30)
        check(after.returncode == 0 and time.monotonic() - started < 5 and after.stderr == "",
              f"the lock was not released after a raise: {after.returncode} {time.monotonic() - started:.1f}s {after.stderr!r}")
        with core.update_state(path) as state:
            nested = None
            try:
                with core.update_state(path):
                    pass
            except core.AutopilotError as err:
                nested = err
            check(nested is not None, "a nested update_state on the same path did not refuse (it would deadlock)")


def test_state_lock_wait_notice() -> None:
    """A writer that waits more than a second for the state lock says so once on stderr and keeps waiting;
    one that gets it at once says nothing (0175)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        script = _state_writer(tmp)
        path = tmp / "state.json"
        holder = subprocess.Popen([sys.executable, str(script), str(path), "hold", "2"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            check(holder.stdout.readline().strip() == "held", "the holder did not get the lock")
            waiter = subprocess.run([sys.executable, str(script), str(path), "append", "w", "1"],
                                    capture_output=True, text=True, timeout=30)
        finally:
            holder.wait(timeout=30)
            holder.stdout.close()
            holder.stderr.close()
        check(waiter.returncode == 0, f"the waiting writer failed: {waiter.returncode} {waiter.stderr}")
        check(waiter.stderr.splitlines() == [f"waiting for {path}.lock: another autopilot process holds it"],
              f"the waiting writer's stderr is not the one notice line: {waiter.stderr!r}")
        saved = json.loads(path.read_text())
        check(saved.get("held") is True and [r["runDir"] for r in saved["running"]] == ["w-0"],
              f"the waiter did not apply its change to the holder's saved state: {saved}")
        quick = subprocess.run([sys.executable, str(script), str(path), "append", "q", "1"],
                               capture_output=True, text=True, timeout=30)
        check(quick.returncode == 0 and quick.stderr == "", f"a writer that got the lock at once printed: {quick.stderr!r}")


def test_cli_write_during_tick_survives() -> None:
    """`autopilot intensity` started during a daemon tick waits for the tick's save, then applies its change
    to the state the tick saved: the override and the tick's reap both survive (0175)."""
    import signal

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"project-manager": {}})
        posts = tmp / "posts.jsonl"
        inbox = tmp / "slow-inbox"
        inbox.write_text(  # slow enough that the intensity command starts while the tick is posting
            f"#!{sys.executable}\nimport json, sys, time\ntime.sleep(3)\n"
            f"open({str(posts)!r}, 'a').write(json.dumps(json.loads(sys.stdin.read())) + '\\n')\n"
            "print(json.dumps({'entry': 'ib-slow', 'state': 'open'}))\n"
        )
        inbox.chmod(0o755)
        quiet = {**config, "presets": {"off": {"maxAgents": 0}, "low": {"maxAgents": 0}}, "schedule": [],
                 "defaultIntensity": "off", "inbox": [str(inbox)], "dispatchLog": str(tmp / "dispatch.jsonl")}
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(quiet))
        run = finished_run(tmp, "a-done", "0", "# Report\n\nDone.\n")
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({**core.empty_state(), "running": [run]}))
        base = [sys.executable, str(CLI), "--config", str(cfg), "--state", str(state_path), "--registry", str(registry)]

        daemon = subprocess.Popen([*base, "daemon", "--interval", "60"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            time.sleep(1)  # inside the tick: its inbox post is still sleeping
            cli = subprocess.Popen([*base, "intensity", "low", "--for", "1h"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.5)
            check(cli.poll() is None, "the intensity command did not wait for the tick holding the lock")
            out, err = cli.communicate(timeout=30)
            check(cli.returncode == 0, f"the intensity command failed: {cli.returncode} {out} {err}")
            check(posts.is_file(), "the intensity command finished before the tick's save")
        finally:
            daemon.send_signal(signal.SIGTERM)
            daemon_out, _ = daemon.communicate(timeout=30)
        check(daemon.returncode == 0, f"the daemon did not exit 0: {daemon.returncode} {daemon_out}")
        saved = json.loads(state_path.read_text())
        check((saved.get("override") or {}).get("intensity") == "low", f"the CLI's override was lost: {saved.get('override')}")
        check(saved["running"] == [], f"the tick's reap was lost: {saved['running']}")


def test_tick_launch_under_lock() -> None:
    """`autopilot tick` that launches a run saves it at launch under the lock it holds, without deadlocking,
    and the agent it launched does not keep the lock (0175)."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true", "takesUnassigned": "true"}})
        (root / ".ana" / "issues" / "0001-x.md").write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready"}, "\n"))
        busy = {**config, "schedule": [], "defaultIntensity": "high", "dispatchLog": str(tmp / "dispatch.jsonl")}
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(busy))
        state_path = tmp / "state.json"
        base = [sys.executable, str(CLI), "--config", str(cfg), "--state", str(state_path), "--registry", str(registry)]
        tick = subprocess.run([*base, "tick"], capture_output=True, text=True, timeout=30)
        check(tick.returncode == 0 and "FIRE" in tick.stdout, f"the tick did not launch and exit 0: {tick.returncode} {tick.stdout} {tick.stderr}")
        saved = json.loads(state_path.read_text())
        run_dirs = [r["runDir"] for r in saved["running"]]
        launched = sorted((root / ".ana" / "runs").glob("*-worker"))
        check(len(launched) == 1, f"expected one launched run folder: {launched}")
        meta = json.loads((launched[0] / "meta.json").read_text())
        check(str(launched[0]) in run_dirs or "ended" in meta, f"the launched run is neither in the state nor reaped: {run_dirs} {meta}")

        # An agent still running after the tick must not hold the lock: its descriptor is not inherited.
        (tmp / "fake-engine").write_text(f"#!{sys.executable}\nimport sys, time\nsys.stdin.read()\ntime.sleep(5)\n")
        (root / ".ana" / "issues" / "0002-y.md").write_text(core.ana_items.dump({"id": "0002", "title": "y", "state": "ready"}, "\n"))
        for _ in range(50):  # the first run's shell exits at once; wait for it so the worker is free again
            if (launched[0] / "exit_code").is_file():
                break
            time.sleep(0.1)
        time.sleep(1.1)  # run folders are named to the second: a second launch in the same second collides
        tick = subprocess.run([*base, "tick"], capture_output=True, text=True, timeout=30)
        check(tick.returncode == 0 and "FIRE" in tick.stdout, f"the second tick did not launch: {tick.stdout} {tick.stderr}")
        live = [r for r in json.loads(state_path.read_text())["running"] if core.pid_alive(int(r["pid"]))]
        check(live, "the sleeping agent is not running after the tick")
        script = _state_writer(tmp)
        started = time.monotonic()
        after = subprocess.run([sys.executable, str(script), str(state_path), "hold", "0"], capture_output=True, text=True, timeout=30)
        check(after.returncode == 0 and time.monotonic() - started < 5 and after.stderr == "",
              f"a running agent kept the state lock: {time.monotonic() - started:.1f}s {after.stderr!r}")


def test_lever_helper() -> None:
    import http.client
    import threading
    from unittest.mock import patch

    import helper

    config = json.loads((HERE / "config.json").read_text())
    check(config["helperPort"] == helper.DEFAULT_PORT,
          "the bundled helper port differs from the CLI fallback")

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {"enabled": "true"}})
        issue = root / ".ana" / "issues" / "0001-fixture.md"
        run_name = "20261126-140000-worker"
        write_run(root, run_name, {"project": "proj", "agent": "worker"}, exit_code="0")
        looked = root / ".ana" / "runs" / run_name / "looked"
        agent = core.agent_file(root, "worker")
        log = tmp / "dispatch.jsonl"
        (tmp / "config.json").write_text(json.dumps({**CONFIG, "dispatchLog": str(log)}))

        class FixtureServer(helper.LeverServer):
            peer_override = None

            def get_request(self):
                request, peer = super().get_request()
                return request, self.peer_override or peer

        with FixtureServer(0, registry, {"dispatchLog": str(log)}, secret_file=tmp / "helper-secret") as server:
            check(server.server_address[0] == "127.0.0.1", f"helper bound to {server.server_address}")
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def post(action, **fields):
                conn = http.client.HTTPConnection(*server.server_address, timeout=10)
                try:
                    conn.request("POST", f"/levers/{action}", json.dumps({"project": "proj", **fields}),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {server.secret}"})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            def direct(*args):
                return subprocess.run([sys.executable, str(helper.CLI), *args], cwd=root, capture_output=True,
                                      text=True, timeout=10)

            # The helper is Tiago's lever, not a run: a suite run from inside an autopilot run
            # must not carry ANA_RUN_DIR into it, or `ana issue approve` refuses (0159).
            outside_run = patch.dict(os.environ)
            outside_run.start()
            os.environ.pop("ANA_RUN_DIR", None)
            try:
                for action, meta in (
                    ("ready", {"state": "backlog"}),
                    ("backlog", {"state": "ready", "assignee": "worker"}),
                    ("approve", {"state": "ready", "assignee": "human", "reviewVerdict": "pass"}),
                ):
                    initial = core.ana_items.dump({"id": "0001", "title": "Fixture", **meta}, "\n# Fixture\n")
                    issue.write_text(initial)
                    expected = direct("issue", action, "0001", "--dir", str(root))
                    expected_text = issue.read_text()
                    issue.write_text(initial)
                    status, actual = post(f"issue.{action}", id="0001")
                    check(status == 200 and expected.returncode == 0 and actual == {
                        "stdout": expected.stdout, "stderr": expected.stderr, "exitCode": expected.returncode,
                    }, f"issue.{action} CLI output differs: {status} {actual} vs {expected}")
                    check(issue.read_text() == expected_text and "## Log" in expected_text,
                          f"issue.{action} wrote different item or log content")

                initial = agent.read_text()
                expected = direct("agent", "set", "worker", "enabled", "false", "--dir", str(root))
                agent_result = expected
                expected_text = agent.read_text()
                agent.write_text(initial)
                status, actual = post("agent.set", agent="worker", key="enabled", value="false")
                check(status == 200 and expected.returncode == 0 and actual == {
                    "stdout": expected.stdout, "stderr": expected.stderr, "exitCode": expected.returncode,
                } and agent.read_text() == expected_text, f"agent.set differs from CLI: {actual}")

                expected = direct("runs", "look", f"proj/{run_name}", "--registry", str(registry))
                check(expected.returncode == 0 and looked.is_file(), f"direct runs look failed: {expected}")
                stamp = looked.read_text().strip()
                looked.unlink()
                status, actual = post("runs.look", run=run_name)
                check(status == 200 and actual["exitCode"] == 0 and actual["stderr"] == expected.stderr,
                      f"runs.look failed: {actual}")
                check(actual["stdout"] == expected.stdout.replace(stamp, looked.read_text().strip()),
                      f"runs.look output disagrees with its marker: {actual}")

                expected = direct("issue", "ready", "9999", "--dir", str(root))
                status, actual = post("issue.ready", id="9999")
                check(status == 422 and expected.returncode != 0 and actual == {
                    "stdout": expected.stdout, "stderr": expected.stderr, "exitCode": expected.returncode,
                }, f"CLI failure response differs: {actual}")

                for action, fields in (
                    ("issue.close", {"id": "0001"}),
                    ("issue.ready", {"project": str(root), "id": "0001"}),
                    ("runs.look", {"run": "../outside"}),
                    ("agent.set", {"agent": "worker", "key": "enabled", "value": "true", "args": ["--help"]}),
                ):
                    status, actual = post(action, **fields)
                    check(status == 400 and actual["exitCode"] is None, f"accepted {action}: {actual}")
                server.peer_override = ("192.0.2.1", 1234)
                status, actual = post("agent.set", agent="worker", key="enabled", value="true")
                check(status == 400 and actual.get("error") == "localhost peers only" and agent.read_text() == expected_text,
                      f"non-local request reached CLI: {status} {actual}")

                server.peer_override = None
                with patch.dict(server.config, dispatchLog=str(tmp)):
                    status, actual = post("agent.set", agent="worker", key="enabled", value="true")
                check(status == 500 and actual["exitCode"] is None and actual.get("auditError")
                      and agent.read_text() == expected_text, f"unavailable log allowed a mutation: {status} {actual}")

                agent.write_text(initial)
                with patch.object(core, "log_event", side_effect=OSError("fixture append failed")):
                    status, actual = post("agent.set", agent="worker", key="enabled", value="false")
                check(status == 500 and actual == {
                    "stdout": agent_result.stdout, "stderr": agent_result.stderr, "exitCode": 0,
                    "auditError": "fixture append failed",
                } and agent.read_text() == expected_text, f"append failure hid the CLI result: {status} {actual}")
                status, actual = post("agent.set", agent="worker", key="enabled", value="maybe")
                check(status == 422 and "enabled must be true or false" in actual["stderr"]
                      and agent.read_text() == expected_text, f"invalid enabled setting reached disk: {actual}")

                status, actual = post("agent.set", agent="worker", key="enabled", value="true")
                agent_meta, _ = core.ana_items.parse(agent.read_text())
                status_cli = direct("status", "--registry", str(registry), "--config", str(tmp / "config.json"),
                                    "--state", str(tmp / "state.json"))
                check(status == 200 and agent_meta["enabled"] == "true"
                      and status_cli.returncode == 0 and "worker:" in status_cli.stdout and "(off:" not in status_cli.stdout,
                      f"helper enable did not agree with status: {actual}, {status_cli}")

                status, actual = post("project.set", key="autopilot.enabled", value="false")
                check(status == 200 and core.project_settings(root)["enabled"] is False,
                      f"project toggle did not write a boolean: {actual}")
                status, actual = post("project.set", key="shipMode", value="true")
                check(status == 400 and actual["exitCode"] is None, f"project helper accepted unrelated key: {actual}")
            finally:
                outside_run.stop()
                server.shutdown()
                thread.join()

        entries = [json.loads(line) for line in log.read_text().splitlines()]
        check(len(entries) == 15 and all(event["event"] == "lever" and event.get("ts") for event in entries),
              f"expected one lever event per POST: {entries}")
        check([event["exitCode"] for event in entries[:5]] == [0] * 5 and entries[5]["exitCode"] != 0
              and all(event["exitCode"] is None for event in entries[6:11])
              and entries[11]["exitCode"] != 0 and [event["exitCode"] for event in entries[12:]] == [0, 0, None], f"incorrect exit codes: {entries}")
        check(entries[0]["project"] == "proj" and entries[0]["id"] == "0001"
              and entries[3]["agent"] == "worker" and entries[4]["run"] == run_name,
              f"missing lever target details: {entries}")


def test_lever_helper_intensity() -> None:
    """0199: intensity.set writes the same override `ana intensity` writes, into the helper's own state
    file, and refuses a bad payload before the CLI runs."""
    import http.client
    import threading
    from unittest.mock import patch

    import helper

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"worker": {}})
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        log = tmp / "dispatch.jsonl"

        def direct(*args):
            return subprocess.run([sys.executable, str(helper.CLI), "intensity", *args, "--config", str(cfg), "--state", str(state)],
                                  capture_output=True, text=True, timeout=10)

        with helper.LeverServer(0, registry, {"dispatchLog": str(log)}, secret_file=tmp / "helper-secret",
                                config_path=cfg, state_path=state) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def post(body):
                conn = http.client.HTTPConnection(*server.server_address, timeout=10)
                try:
                    conn.request("POST", "/levers/intensity.set", json.dumps(body),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {server.secret}"})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            outside_run = patch.dict(os.environ)
            outside_run.start()
            os.environ.pop("ANA_RUN_DIR", None)
            try:
                for level, until, cli_args in (
                    ("high", "change", ("high", "--until-change")),
                    ("low", "2h", ("low", "--for", "2h")),
                    ("medium", "", ("medium",)),
                    ("auto", "", ("auto",)),
                ):
                    expected = direct(*cli_args)
                    want = json.loads(state.read_text())["override"]
                    state.write_text(json.dumps({"override": {"intensity": "off", "until": None}}))
                    status, actual = post({"level": level, "for": until})
                    got = json.loads(state.read_text())["override"]
                    # A duration ends relative to the call's clock: allow the minute to tick over between them.
                    same = got == want or (until == "2h" and got["intensity"] == want["intensity"]
                                           and abs(datetime.fromisoformat(got["until"]) - datetime.fromisoformat(want["until"])) <= timedelta(minutes=1))
                    check(status == 200 and expected.returncode == 0 and actual["exitCode"] == 0 and same,
                          f"intensity.set {level} {until!r}: {status} {actual} wrote {got}, the CLI wrote {want}")

                state.write_text(json.dumps({"override": {"intensity": "off", "until": None}}))
                saved = state.read_bytes()
                for body in (
                    {"level": "max", "for": ""},
                    {"level": "high", "for": "forever"},
                    {"level": "high", "for": "0h"},
                    {"level": "high", "for": "2h --help"},
                    {"level": "auto", "for": "2h"},
                    {"level": "auto", "for": "change"},
                    {"level": "high", "for": "", "project": "proj"},
                    {"level": "high"},
                    {"level": ["high"], "for": ""},
                ):
                    status, actual = post(body)
                    check(status == 400 and actual["exitCode"] is None and state.read_bytes() == saved,
                          f"intensity.set accepted {body}: {status} {actual}")
            finally:
                outside_run.stop()
                server.shutdown()
                thread.join()

        entries = [json.loads(line) for line in log.read_text().splitlines()]
        check(len(entries) == 13 and all(e["event"] == "lever" and e["action"] == "intensity.set" and e["project"] is None for e in entries),
              f"expected one intensity lever event per POST: {entries}")
        check([(e["level"], e["for"], e["exitCode"]) for e in entries[:4]]
              == [("high", "change", 0), ("low", "2h", 0), ("medium", "", 0), ("auto", "", 0)]
              and all(e["exitCode"] is None for e in entries[4:]), f"intensity lever events: {entries}")


def test_lever_helper_secret() -> None:
    """The helper creates its secret 0600 at start and refuses, before building any CLI call, a lever
    request with no secret or a wrong one, whatever its peer and headers; the right secret goes through."""
    import http.client
    import threading
    from unittest.mock import patch

    import helper

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, _ = make_world(tmp, {"worker": {"enabled": "true"}})
        issue = root / ".ana" / "issues" / "0001-fixture.md"
        issue.write_text(core.ana_items.dump(
            {"id": "0001", "title": "Fixture", "state": "ready", "assignee": "human", "reviewVerdict": "pass"}, "\n# Fixture\n"))
        before = issue.read_bytes()
        secret_file = tmp / "state" / "helper-secret"
        check(not secret_file.exists(), "the fixture secret file exists before the helper starts")
        calls = []
        real_command = helper.command

        def recording(*args, **kwargs):
            calls.append(args[0])
            return real_command(*args, **kwargs)

        with patch.object(helper, "command", side_effect=recording), \
                helper.LeverServer(0, registry, {"dispatchLog": str(tmp / "dispatch.jsonl")}, secret_file=secret_file) as server:
            mode = secret_file.stat().st_mode & 0o777
            token = secret_file.read_text().strip()
            check(mode == 0o600 and len(token) == 64 and token == server.secret,
                  f"the secret file is not a 0600 token: mode {oct(mode)} token {token!r}")
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def post(headers, body=None):
                conn = http.client.HTTPConnection(*server.server_address, timeout=10)
                try:
                    payload = body if body is not None else json.dumps({"project": "proj", "id": "0001"})
                    conn.request("POST", "/levers/issue.approve", payload, {"Content-Type": "application/json", **headers})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                for label, headers in (
                    ("no secret", {}),
                    ("wrong secret", {"Authorization": "Bearer " + "0" * 64}),
                    ("not a bearer token", {"Authorization": token}),
                    ("forged Host", {"Host": "localhost"}),
                ):
                    status, actual = post(headers)
                    check(400 <= status < 500 and actual["exitCode"] is None and "secret" in actual.get("error", ""),
                          f"{label}: the helper did not refuse: {status} {actual}")
                status, actual = post({"Authorization": "Bearer wrong"}, body="x" * (helper.MAX_BODY + 1))
                check(status == 400 and actual.get("error") == "invalid body length",
                      f"an oversized body was not refused for its length first: {status} {actual}")
                check(calls == [] and issue.read_bytes() == before,
                      f"a refused request built a CLI call or changed the item: {calls}")
                status, actual = post({"Authorization": f"Bearer {token}"})
                meta = core.ana_items.read(issue)
                check(status == 200 and actual["exitCode"] == 0 and meta.get("approvedBy") == "human",
                      f"the right secret did not approve: {status} {actual} {meta}")
            finally:
                server.shutdown()
                thread.join()

        with helper.LeverServer(0, registry, {"dispatchLog": str(tmp / "dispatch.jsonl")}, secret_file=secret_file) as again:
            check(again.secret == token, "a restart replaced an existing secret")
        secret_file.write_text("")
        try:
            helper.LeverServer(0, registry, {}, secret_file=secret_file).server_close()
            fail("an empty secret file was accepted")
        except OSError as error:
            check("empty" in str(error), f"the empty-secret error does not say so: {error}")


def test_service_python() -> None:
    """The login service runs on a Python 3.11+ (tomllib): an older one first on PATH is passed over,
    none at all refuses the install, and the plist's PATH starts at the chosen Python's folder."""
    import service

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        old, new = tmp / "old", tmp / "new"
        for folder, code in ((old, 1), (new, 0)):
            folder.mkdir()
            fake = folder / "python3"
            fake.write_text(f"#!/bin/sh\nexit {code}\n")  # exits as the version check would
            fake.chmod(0o755)
        saved = service.PREFERRED_PYTHONS, sys.executable
        service.PREFERRED_PYTHONS = []
        sys.executable = str(old / "python3")
        try:
            chosen = service.choose_python(os.pathsep.join([str(old), str(new)]))
            check(chosen == str(new / "python3"), f"a 3.9 first on PATH was chosen over the 3.11+ after it: {chosen}")
            try:
                service.choose_python(str(old))
                fail("an install with only a too-old Python did not refuse")
            except RuntimeError as error:
                check("3.11" in str(error) and str(old / "python3") in str(error), f"refusal does not name the version and what it tried: {error}")
        finally:
            service.PREFERRED_PYTHONS, sys.executable = saved
        check(service.python_ok(sys.executable), "the Python running these tests did not pass the version check")
        check(service.PREFERRED_PYTHONS[0] == "/opt/homebrew/bin/python3", "Homebrew's unversioned python3 is not preferred")

        data = service.plist_data(60, python=str(new / "python3"))
        check(data["ProgramArguments"][0] == str(new / "python3"), "the plist does not run the chosen Python")
        check(data.get("ExitTimeOut") == 120, "launchd would SIGKILL the daemon before its tick finishes")
        path = data["EnvironmentVariables"]["PATH"].split(":")
        check(path[0] == str(new), f"the chosen Python's folder is not first on the plist PATH: {path}")
        check(path.index(str(new)) < path.index("/usr/bin"), "/usr/bin comes before the chosen Python on the plist PATH")

        broken = tmp / "broken"
        broken.write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'tomllib'\" >&2\nexit 1\n")
        broken.chmod(0o755)
        try:
            service.check_start({**data, "ProgramArguments": [str(broken), *data["ProgramArguments"][1:]]})
            fail("the install check passed an interpreter the daemon cannot start on")
        except RuntimeError as error:
            check("tomllib" in str(error) and "left as it was" in str(error), f"install check error does not say why: {error}")
        service.check_start(service.plist_data(60, python=sys.executable))  # the real daemon starts on this one
        helper = service.plist_data(60, python=sys.executable, helper=True)
        daemon = service.plist_data(60, python=sys.executable)
        check(helper["Label"] != daemon["Label"] and helper["RunAtLoad"] and helper["KeepAlive"],
              "helper lacks its own persistent login job")
        check(helper["ProgramArguments"] == [*daemon["ProgramArguments"][:2], "helper"]
              and helper["EnvironmentVariables"] == daemon["EnvironmentVariables"],
              "helper doesn't use the daemon's interpreter and PATH")
        service.check_start(helper)

    with tempfile.TemporaryDirectory() as t:
        _, registry, _ = make_world(Path(t), {"worker": {}})
        path = core.guard_env(core.find_agent(registry, "proj", "worker"))["PATH"].split(os.pathsep)
        python_dir = str(Path(sys.executable).parent)
        check(path[2] == python_dir, f"the daemon's Python is not right after autopilot and ana on the run's PATH: {path[:4]}")
        check(path.count(python_dir) == 1, "the daemon's Python folder is on the run's PATH twice")

    # A bootstrap right after bootout fails while launchd still holds the old job: wait, then retry.
    calls = []
    states = iter([True, True, False])  # still loaded twice after the bootout, then gone
    saved = service._launchctl, service.loaded, service.time.sleep
    service.loaded = lambda label: next(states, False)
    service.time.sleep = lambda seconds: None
    attempts = iter([5, 0])
    service._launchctl = lambda *args: (calls.append(args), subprocess.CompletedProcess(args, next(attempts), "", "Bootstrap failed: 5: Input/output error"))[1]
    try:
        result = service.bootstrap()
    finally:
        service._launchctl, service.loaded, service.time.sleep = saved
    check(result.returncode == 0 and [c[0] for c in calls] == ["bootstrap", "bootstrap"],
          f"bootstrap did not wait for the old job and retry the I/O error: {calls}")

    # The old daemon finishes its tick on SIGTERM, which can outlast ten polls (24 s on 2026-12-15, 0172):
    # wait as long as launchd lets it stop. launchctl refuses the bootstrap while the old job is loaded.
    def fake_launchd(stays: int):
        polls = {"n": 0}
        def is_loaded(label: str) -> bool:
            polls["n"] += 1
            return polls["n"] <= stays
        def launchctl(*args):
            ok = polls["n"] > stays
            return subprocess.CompletedProcess(args, 0 if ok else 5, "", "" if ok else "Bootstrap failed: 5: Input/output error")
        return is_loaded, launchctl, polls

    saved = service._launchctl, service.loaded, service.time.sleep
    slept = []
    service.time.sleep = slept.append
    try:
        service.loaded, service._launchctl, polls = fake_launchd(30)
        said = []
        result = service.bootstrap(say=said.append)
        check(result.returncode == 0, f"bootstrap gave up while the old daemon was still finishing its tick: {result} after {polls['n']} polls")
        check(len(said) == 1 and "finish" in said[0], f"the wait was not announced once: {said}")
        service.loaded, service._launchctl, polls = fake_launchd(10**6)
        slept.clear()
        said = []
        result = service.bootstrap(say=said.append)
        check(result.returncode != 0 and sum(slept) <= service.EXIT_TIMEOUT + 30, f"a job that never goes was waited on without a bound: {sum(slept)}s")
        service.loaded, service._launchctl, polls = fake_launchd(0)
        said = []
        result = service.bootstrap(say=said.append)
        check(result.returncode == 0 and said == [], f"a job already gone was waited on: {said}")
    finally:
        service._launchctl, service.loaded, service.time.sleep = saved
    check(service.plist_data(60)["ExitTimeOut"] == service.EXIT_TIMEOUT, "ExitTimeOut and the install's wait come from different values")

    for name in ("cli/ana", "autopilot/autopilot"):
        script = HERE.parent / name
        check("sys.version_info < (3, 11)" in script.read_text(), f"{name} lost its Python version guard")


def test_run_env_dotenv() -> None:
    """A run's environment carries ana's .env; the daemon's own environment wins."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, _ = make_world(tmp, {"worker": {}})
        worker = core.find_agent(registry, "proj", "worker")
        dotenv = tmp / ".env"
        dotenv.write_text("# secrets\nDEEPSEEK_API_KEY=sk-from-file\nexport QUOTED='a b'\nANA_TEST_SET=file\nnot a line\n")
        check(core.read_dotenv(dotenv) == {"DEEPSEEK_API_KEY": "sk-from-file", "QUOTED": "a b", "ANA_TEST_SET": "file"},
              f"read_dotenv: {core.read_dotenv(dotenv)}")
        check(core.read_dotenv(tmp / "missing") == {}, "a missing .env is not empty")
        saved = core.DOTENV
        core.DOTENV = dotenv
        os.environ["ANA_TEST_SET"] = "daemon"
        # A run launched by the daemon already carries the real key, and the daemon's environment wins.
        inherited_key = os.environ.pop("DEEPSEEK_API_KEY", None)
        try:
            env = core.guard_env(worker)
        finally:
            core.DOTENV = saved
            os.environ.pop("ANA_TEST_SET", None)
            if inherited_key is not None:
                os.environ["DEEPSEEK_API_KEY"] = inherited_key
        check(env.get("DEEPSEEK_API_KEY") == "sk-from-file", "the run did not get the .env key")
        check(env.get("ANA_TEST_SET") == "daemon", "the .env overrode the daemon's own environment")


def test_cli() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"project-manager": {"triggerSchedule": "0 9 * * 1"}})
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        base = [sys.executable, str(CLI), "--config", str(cfg), "--state", str(tmp / "state.json"), "--registry", str(registry)]

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([*base, *args], capture_output=True, text=True, timeout=20)

        out = run("status")
        check(out.returncode == 0 and "project proj: enabled" in out.stdout, f"status failed: {out.stdout}{out.stderr}")
        out = run("run", "proj", "project-manager", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout, f"run --dry-run failed: {out.stdout}{out.stderr}")
        check(not (tmp / "proj" / ".ana" / "runs").exists(), "dry run wrote a run directory")
        out = run("intensity", "off", "--for", "2h")
        check(out.returncode == 0 and "intensity: off (manual" in out.stdout, f"intensity lever failed: {out.stdout}")
        out = run("run", "proj", "nobody")
        check(out.returncode == 1 and "no agent" in out.stderr, "unknown agent not reported")



def test_run_pin_issue() -> None:
    """`ana run --issue` pins one waiting item; mismatches refuse; unpinned still works."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "planner": {"triggerSchedule": "0 9 * * 1"},
        })
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        flags = ["--config", str(cfg), "--state", str(state), "--registry", str(registry)]
        issues = root / ".ana" / "issues"
        (issues / "0001-one.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "one", "state": "ready"}, "\n"))
        (issues / "0002-two.md").write_text(core.ana_items.dump(
            {"id": "0002", "title": "two", "state": "ready", "priority": "1"}, "\n"))
        (issues / "0003-review.md").write_text(core.ana_items.dump(
            {"id": "0003", "title": "review me", "state": "ready", "assignee": "reviewer"}, "\n"))
        (issues / "0004-theirs.md").write_text(core.ana_items.dump(
            {"id": "0004", "title": "theirs", "state": "ready", "assignee": "other"}, "\n"))

        worker = core.find_agent(registry, "proj", "worker")
        pinned = core.pinned_items(worker, "2")
        check(pinned == ["0002"], f"pin did not normalize id: {pinned}")
        context = core.run_context(worker, tmp / "run", items=pinned)
        check("You were started for item 0002," in context and "0001" not in context.split("## This run")[1].split("##")[0],
              f"preamble did not pin 0002 alone: {context}")
        try:
            core.pinned_items(worker, "0003")
        except core.AutopilotError as err:
            check("not waiting" in err.message and "0003" in err.message, f"wrong refuse for review item: {err.message}")
        else:
            fail("worker accepted a review item")
        try:
            core.pinned_items(worker, "0004")
        except core.AutopilotError as err:
            check("not waiting" in err.message, f"wrong refuse for other assignee: {err.message}")
        else:
            fail("worker accepted an item assigned to someone else")
        try:
            core.pinned_items(core.find_agent(registry, "proj", "planner"), "0001")
        except core.AutopilotError as err:
            check("not item-triggered" in err.message, f"schedule-only agent pin message: {err.message}")
        else:
            fail("schedule-only agent accepted --issue")

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args, *flags], capture_output=True, text=True, timeout=20)

        out = run("run", "proj", "worker", "--issue", "0002", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout and "items: 0002" in out.stdout,
              f"pinned dry-run failed: {out.stdout}{out.stderr}")
        out = run("run", "proj", "worker", "--issue", "0003", "--dry-run")
        check(out.returncode == 1 and "not waiting" in out.stderr, f"mismatch not refused via cli: {out.stdout}{out.stderr}")
        out = run("run", "proj", "worker", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout and "items:" not in out.stdout,
              f"unpinned ana run broke: {out.stdout}{out.stderr}")
        help_out = run("run", "--help")
        check(help_out.returncode == 0 and "--issue" in help_out.stdout, f"ana run --help missing --issue: {help_out.stdout}")

        state_data = core.empty_state()
        run_rec = core.dispatch(config, state_data, worker, datetime.now(), "manual", dry_run=False, items=["0002"])
        meta = json.loads(Path(run_rec["runDir"]).joinpath("meta.json").read_text())
        check(meta.get("items") == ["0002"], f"meta.json items not singleton: {meta}")
        prompt = Path(run_rec["runDir"]).joinpath("prompt.md").read_text()
        # Claude path: preamble is system prompt, role file is prompt.md only — items are in meta + run_context.
        # With default claude engine, prompt.md is just the role. Check run_context + meta instead; for engines
        # that inline the preamble, also accept it in prompt.md.
        check(meta["items"] == ["0002"] and "0002" in core.run_context(worker, Path(run_rec["runDir"]), items=meta["items"]),
              "pinned dispatch did not record the singleton")
        # Sibling ready items stay ready; pin did not mutate them.
        ready = {core.item_id(p) for p in core.waiting_items(root, "worker", assigned_only=False)}
        check(ready == {"0001", "0002"}, f"pin mutated the ready set: {ready}")


def test_run_goal() -> None:
    """`ana run --goal` focuses an agent on a free-text goal; mutually exclusive with --issue."""
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "planner": {"triggerSchedule": "0 9 * * 1"},
            "cursorer": {"engine": "cursor", "model": "auto", "triggerSchedule": "0 9 * * 1"},
        })
        budget = tmp / "budget"
        budget.write_text("#!/bin/sh\necho available\n")
        budget.chmod(0o755)
        # Even with intensity off and schedule empty, manual --goal launches.
        config["defaultIntensity"] = "off"
        config["schedule"] = []
        config["budget"] = [str(budget)]
        config["engines"]["cursor"] = [config["engines"]["claude"][0]]
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        flags = ["--config", str(cfg), "--state", str(state), "--registry", str(registry)]
        issues = root / ".ana" / "issues"
        one_before = core.ana_items.dump({"id": "0001", "title": "one", "state": "ready"}, "\n")
        two_before = core.ana_items.dump({"id": "0002", "title": "two", "state": "ready", "assignee": "worker"}, "\n")
        (issues / "0001-one.md").write_text(one_before)
        (issues / "0002-two.md").write_text(two_before)

        worker = core.find_agent(registry, "proj", "worker")
        context = core.run_context(worker, tmp / "run", goal="audit the login flow")
        section = context.split("## This run")[1].split("##")[0]
        check("sole focus" in section and "audit the login flow" in section, f"goal missing from preamble: {context}")
        check("0001" not in section and "0002" not in section, f"goal preamble leaked ready items: {section}")

        for fn in (
            lambda: core.run_context(worker, tmp / "run", items=["0001"], goal="both"),
            lambda: core.dispatch(config, core.empty_state(), worker, datetime.now(), "manual", True,
                                  items=["0001"], goal="both"),
        ):
            try:
                fn()
            except core.AutopilotError:
                pass
            else:
                fail("accepted both items and goal")

        def run_cli(entry: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(entry), *args, *flags],
                                  capture_output=True, text=True, timeout=20)

        out = run_cli(cli, "run", "proj", "worker", "--goal", "audit the login flow", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout and "goal: audit the login flow" in out.stdout
              and "items:" not in out.stdout, f"goal dry-run failed: {out.stdout}{out.stderr}")
        out = run_cli(cli, "run", "proj", "planner", "--goal", "rebalance priorities", "--dry-run")
        check(out.returncode == 0 and "DRY RUN" in out.stdout and "goal: rebalance priorities" in out.stdout,
              f"goal dry-run failed for schedule-only agent: {out.stdout}{out.stderr}")

        for entry in (cli, CLI):
            both = run_cli(entry, "run", "proj", "worker", "--issue", "0001", "--goal", "audit", "--dry-run")
            check(both.returncode != 0 and "not allowed" in both.stderr,
                  f"--issue + --goal not refused by {entry.name}: {both.stdout}{both.stderr}")
        blank = run_cli(cli, "run", "proj", "worker", "--goal", "   ", "--dry-run")
        check(blank.returncode == 1 and "empty" in blank.stderr, f"blank goal not refused: {blank.stdout}{blank.stderr}")

        help_out = subprocess.run([sys.executable, str(cli), "run", "--help"],
                                  capture_output=True, text=True, timeout=20)
        check(help_out.returncode == 0 and "--goal" in help_out.stdout and "example:" in help_out.stdout.lower(),
              f"ana run --help missing --goal or example: {help_out.stdout}")
        check("--goal" in (HERE / "README.md").read_text(), "autopilot/README.md missing --goal")

        # Real launch on Claude path (preamble in --append-system-prompt) and Codex path (preamble in prompt.md).
        launched = run_cli(cli, "run", "proj", "worker", "--goal", "audit the login flow")
        check(launched.returncode == 0, f"goal run failed: {launched.stdout}{launched.stderr}")
        run_dir = Path([line.split("run dir: ")[1] for line in launched.stdout.splitlines() if "run dir: " in line][0])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (run_dir / "exit_code").is_file():
            time.sleep(0.05)
        check((run_dir / "exit_code").is_file(), "fake engine did not finish worker goal run")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta.get("goal") == "audit the login flow" and "items" not in meta, f"meta.json wrong for goal: {meta}")
        output = json.loads((run_dir / "output.json").read_text())
        check("audit the login flow" in output["args"] and "sole focus" in output["args"],
              f"claude system prompt missing goal: {output['args']}")
        check("audit the login flow" in output["env"].get("AGENT_REGISTRY_TITLE", ""),
              f"AGENT_REGISTRY_TITLE missing goal: {output['env']}")

        codex_launch = run_cli(cli, "run", "proj", "cursorer", "--goal", "check cursor goal")
        check(codex_launch.returncode == 0, f"cursor goal run failed: {codex_launch.stdout}{codex_launch.stderr}")
        codex_dir = Path([line.split("run dir: ")[1] for line in codex_launch.stdout.splitlines() if "run dir: " in line][0])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (codex_dir / "exit_code").is_file():
            time.sleep(0.05)
        check((codex_dir / "exit_code").is_file(), "fake engine did not finish codexer goal run")
        codex_meta = json.loads((codex_dir / "meta.json").read_text())
        codex_prompt = (codex_dir / "prompt.md").read_text()
        check(codex_meta.get("goal") == "check cursor goal" and "items" not in codex_meta,
              f"cursor meta.json wrong: {codex_meta}")
        check("check cursor goal" in codex_prompt and "sole focus" in codex_prompt,
              f"cursor prompt.md missing goal preamble: {codex_prompt}")

        # Ready items stay untouched.
        check((issues / "0001-one.md").read_text() == one_before and (issues / "0002-two.md").read_text() == two_before,
              "goal run mutated ready items")


def test_archive_agents_window() -> None:
    """A finished ana run is archived for its own engine only. off skips every engine."""
    import sqlite3

    previous = os.environ.get("ANA_AGENTS_WINDOW_DB")
    try:
        os.environ["ANA_AGENTS_WINDOW_DB"] = "off"
        check(core.archive_agents_window("/tmp/proj", "sid") == "skipped", "off did not skip")
        check(core.archive_codex_session("sid") == "skipped", "codex off did not skip")
        check(core.archive_cursor_session("sid") == "skipped", "cursor off did not skip")

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.vscdb"
            os.environ["ANA_AGENTS_WINDOW_DB"] = str(db)
            check(core.archive_agents_window("/tmp/proj", "sid") == "missing", "missing db was not missing")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
            con.execute(
                "CREATE TABLE composerHeaders ("
                "composerId TEXT PRIMARY KEY, isArchived INTEGER, lastUpdatedAt INTEGER, value TEXT)"
            )
            kept = core.agents_window_key("/keep", "kept-session")
            other = {"localComposerId": "composer-1", "associatedAt": 1}
            registry = {
                "archivedSessions": {kept: True},
                "composerAssociations": {kept: [other]},
            }
            con.execute(
                "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                (core.AGENTS_WINDOW_REGISTRY, json.dumps(registry)),
            )
            con.execute(
                "INSERT INTO composerHeaders (composerId, isArchived, lastUpdatedAt, value) VALUES (?, 0, 1, ?)",
                ("cursor-chat-1", json.dumps({"composerId": "cursor-chat-1", "isArchived": False})),
            )
            con.commit()
            con.close()

            check(core.archive_agents_window("/proj", "run-1") == "archived", "flag not written")
            check(core.archive_agents_window("/proj", "run-1") == "already", "second write was not a no-op")
            saved = json.loads(sqlite3.connect(db).execute(
                "SELECT value FROM ItemTable WHERE key = ?", (core.AGENTS_WINDOW_REGISTRY,)
            ).fetchone()[0])
            new_key = core.agents_window_key("/proj", "run-1")
            check(saved["archivedSessions"].get(kept) is True, "an older archive was dropped")
            check(saved["archivedSessions"].get(new_key) is True, "the new session was not flagged")
            check(saved["composerAssociations"][kept] == [other], "associations were rewritten")

            check(core.archive_cursor_session("cursor-chat-1") == "archived", "cursor composer not archived")
            check(core.archive_cursor_session("cursor-chat-1") == "already", "cursor second write was not a no-op")
            row = sqlite3.connect(db).execute(
                "SELECT isArchived, value FROM composerHeaders WHERE composerId = ?",
                ("cursor-chat-1",),
            ).fetchone()
            check(row and row[0] == 1, "cursor isArchived column not set")
            check(json.loads(row[1]).get("isArchived") is True, "cursor value flag not set")

            run_dir = Path(tmp) / "proj" / ".ana" / "runs" / "stamp-worker"
            run_dir.mkdir(parents=True)
            meta = {"engine": "claude", "sessionId": "run-2"}
            core.note_agents_window(meta, {"runDir": str(run_dir), "sessionId": "run-2"})
            check(meta.get("agentsWindow") == "archived", f"reap note wrong: {meta}")

            (run_dir / "output.json").write_text(json.dumps({
                "type": "result", "session_id": "cursor-chat-1", "result": "done",
            }))
            cursor = {"engine": "cursor", "sessionId": "launch-cursor"}
            core.note_agents_window(cursor, {"runDir": str(run_dir), "sessionId": "launch-cursor"})
            check(cursor.get("agentsWindow") == "already", f"cursor reap wrong: {cursor}")
            check(cursor.get("engineSessionId") == "cursor-chat-1", f"cursor engine id not recorded: {cursor}")

            (run_dir / "output.json").write_text(
                json.dumps({"type": "thread.started", "thread_id": "codex-thread-1"}) + "\n"
            )
            fake_codex = Path(tmp) / "fake-codex"
            fake_codex.write_text("#!/bin/sh\necho Archived session \"$2\".\n")
            fake_codex.chmod(0o755)
            previous_path = os.environ.get("PATH")
            os.environ["PATH"] = f"{tmp}:{previous_path}"
            try:
                # resolve_tool looks at homebrew/nvm first; force via wrapping archive_codex_session
                # by putting fake-codex as `codex` on PATH — resolve_tool may still find a real one.
                # Call the helper with a monkeypatch of resolve_tool instead.
                real_resolve = core.resolve_tool
                core.resolve_tool = lambda name: str(fake_codex) if name == "codex" else real_resolve(name)  # type: ignore[assignment]
                try:
                    codex = {"engine": "codex", "sessionId": "launch-codex"}
                    core.note_agents_window(codex, {"runDir": str(run_dir), "sessionId": "launch-codex"})
                    check(codex.get("agentsWindow") == "archived", f"codex reap wrong: {codex}")
                    check(codex.get("engineSessionId") == "codex-thread-1", f"codex engine id not recorded: {codex}")
                    check(core.cursor_session_id(run_dir) is None, "cursor parser read a codex event as a chat id")
                finally:
                    core.resolve_tool = real_resolve  # type: ignore[assignment]
            finally:
                if previous_path is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = previous_path

            mismatched = {"engine": "claude", "sessionId": "launched-id"}
            core.note_agents_window(mismatched, {"runDir": str(run_dir), "sessionId": "other-id"})
            check("agentsWindow" not in mismatched, "a session id ana did not launch was archived")
            missing_meta = {"engine": "claude"}
            core.note_agents_window(missing_meta, {"runDir": str(run_dir), "sessionId": "run-3"})
            check("agentsWindow" not in missing_meta, "a run without a launch session id was archived")

            # cursor_session_id reads the result object
            (run_dir / "output.json").write_text(json.dumps({
                "type": "result", "session_id": "from-result", "result": "ok",
            }))
            check(core.cursor_session_id(run_dir) == "from-result", "cursor session id not parsed")
    finally:
        if previous is None:
            os.environ.pop("ANA_AGENTS_WINDOW_DB", None)
        else:
            os.environ["ANA_AGENTS_WINDOW_DB"] = previous


def test_diagnose_launch() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5", "fallbacks": "deepseek/deepseek-v4-pro",
        }})
        config["engines"]["deepseek"] = [config["engines"]["claude"][0], "-p", "--output-format", "json"]
        agent = core.find_agent(registry, "proj", "worker")

        def budget(words: dict) -> None:
            script = tmp / "budget"
            script.write_text("#!" + sys.executable + "\nimport sys\n"
                              "k=sys.argv[sys.argv.index('--engine')+1]+'/'+sys.argv[sys.argv.index('--model')+1]\n"
                              "print(" + repr(words) + ".get(k, 'unknown'))\n")
            script.chmod(0o755)
            config["budget"] = [str(script)]

        budget({"claude/claude-opus-5-5": "unavailable"})
        rows = core.diagnose_launch(config, core.empty_state(), agent, {}, at(0, "12:00"))
        check(rows[0]["pickable"] is False and "unavailable" in rows[0]["reason"], f"unavailable not skipped: {rows[0]}")
        check(rows[1]["pickable"] is True and rows[1]["resolved"], f"fallback not pickable: {rows[1]}")

        budget({})
        rows = core.diagnose_launch(config, core.empty_state(), agent, {}, at(0, "12:00"))
        check(rows[0]["pickable"] is True and rows[0]["reason"] == "", f"unknown did not pick the primary: {rows[0]}")

        del config["engines"]["deepseek"]
        rows = core.diagnose_launch(config, core.empty_state(), agent, {}, at(0, "12:00"))
        check(rows[1]["reason"].endswith("engine not configured"), f"missing engine not reported: {rows[1]}")

        config["engines"]["deepseek"] = [config["engines"]["claude"][0], "-p", "--output-format", "json"]
        state = core.empty_state()
        state["exhausted"] = {"proj/worker": {"claude/claude-opus-5-5": {
            "at": "2026-11-20T00:00:00", "until": at(0, "18:00").isoformat(), "sawUnavailable": False}}}
        before = json.dumps(state)
        rows = core.diagnose_launch(config, state, agent, {}, at(0, "12:00"))
        check("out until" in rows[0]["reason"], f"exhausted mark not shown: {rows[0]}")
        check(json.dumps(state) == before, f"diagnose_launch mutated state: {state}")


def test_dispatch_test_command() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"worker": {"engine": "claude", "model": "claude-opus-5-5"}})
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        state.write_text(json.dumps(core.empty_state()))
        flags = ["--config", str(cfg), "--state", str(state), "--registry", str(registry)]
        out = subprocess.run([sys.executable, str(cli), "dispatch", "test", "proj", "worker", "--json", *flags],
                             capture_output=True, text=True, timeout=20)
        check(out.returncode == 0, f"ana dispatch test failed: {out.stdout}{out.stderr}")
        data = json.loads(out.stdout)
        check(data["candidates"][0]["key"] == "claude/claude-opus-5-5" and data["candidates"][0]["pickable"] is True,
              f"dispatch test json wrong: {data}")
        # --probe requires an explicit candidate
        out = subprocess.run([sys.executable, str(cli), "dispatch", "test", "proj", "worker", "--probe", *flags],
                             capture_output=True, text=True, timeout=20)
        check(out.returncode == 1 and "--model" in out.stderr, f"--probe without --model not refused: {out.stdout}{out.stderr}")


def test_dispatch_test_catalog() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        _, registry, config = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5", "fallbacks": "codex/gpt-6.2-sol"}})
        config["engines"]["codex"] = [config["engines"]["claude"][0], "exec"]
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        state.write_text(json.dumps(core.empty_state()))
        cache = tmp / "models.json"
        cache.write_text(json.dumps({"catalogs": {
            "claude": {"engine": "claude", "models": [{"id": "opus", "name": "Opus 5.5"}, {"id": "sonnet", "name": "Sonnet 5.5"}]},
            "codex": {"engine": "codex", "models": [{"id": "gpt-6.2-sol", "name": "GPT-6.2-Sol"}]},
        }}))
        env = {**os.environ, "AGT_MODELS_CACHE": str(cache)}
        flags = ["--config", str(cfg), "--state", str(state), "--registry", str(registry)]
        out = subprocess.run([sys.executable, str(cli), "dispatch", "test", "proj", "worker", "--json", *flags],
                             capture_output=True, text=True, timeout=20, env=env)
        check(out.returncode == 0, f"dispatch test catalog failed: {out.stdout}{out.stderr}")
        by_key = {r["key"]: r for r in json.loads(out.stdout)["candidates"]}
        check(by_key["claude/claude-opus-5-5"]["catalog"] == "unlisted",
              f"claude canonical id not marked unlisted: {by_key['claude/claude-opus-5-5']}")
        check(by_key["codex/gpt-6.2-sol"]["catalog"] == "in",
              f"codex catalog id not marked in: {by_key['codex/gpt-6.2-sol']}")


def test_dispatch_manual() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {
            "engine": "claude", "model": "claude-opus-5-5", "_prompt": "You are the worker."}})
        agent = core.find_agent(registry, "proj", "worker")
        role = core.manual_role(agent, "test run")
        check("You are the worker." in role and "## Your task" in role and role.endswith("test run\n"),
              f"manual role wrong: {role!r}")
        bare = core.Agent("proj", root, "dispatch", root / "x.md", {"engine": "claude"}, "")
        check(core.manual_role(bare, "bare test") == "bare test\n",
              f"bare manual role wrong: {core.manual_role(bare, 'bare test')!r}")
        state = core.empty_state()
        run = core.dispatch_manual(config, state, agent, "claude", "opus", "test run", datetime.now(), dry_run=True)
        check(run["trigger"] == "manual test claude/opus" and run["agent"] == "worker" and "items" not in run,
              f"manual dispatch record wrong: {run}")
        check(state.get("running") == [], f"dry-run appended a running run: {state}")


def test_dispatch_run_command() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, _, config = make_world(tmp, {"worker": {"engine": "claude", "model": "claude-opus-5-5"}})
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps(config))
        state = tmp / "state.json"
        state.write_text(json.dumps(core.empty_state()))
        base = [sys.executable, str(cli), "dispatch", "run", "--dir", str(root),
                "--config", str(cfg), "--state", str(state), "--dry-run"]
        out = subprocess.run([*base, "worker", "claude/opus", "test run"], capture_output=True, text=True, timeout=20)
        check(out.returncode == 0 and "DRY RUN" in out.stdout and "-worker" in out.stdout,
              f"dispatch run (agent) failed: {out.stdout}{out.stderr}")
        out = subprocess.run([*base, "claude/opus", "bare"], capture_output=True, text=True, timeout=20)
        check(out.returncode == 0 and "-dispatch" in out.stdout,
              f"dispatch run (bare) failed: {out.stdout}{out.stderr}")
        out = subprocess.run([*base, "worker", "nope"], capture_output=True, text=True, timeout=20)
        check(out.returncode == 1 and "ENGINE/MODEL" in out.stderr,
              f"bad model string not refused: {out.stdout}{out.stderr}")


def test_validate_command() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"triggerAssigned": "true", "takesUnassigned": "true"}})
        core.ana_rules.ensure_boundaries(root)
        core.ana_rules.ensure(root)
        out = subprocess.run([sys.executable, str(cli), "validate", "--dir", str(root),
                              "--registry", str(registry), "--json"], capture_output=True, text=True, timeout=20)
        check(out.returncode == 0, f"clean validate failed: {out.stdout}{out.stderr}")
        check(json.loads(out.stdout)["ok"] is True, f"clean validate not ok: {out.stdout}")

        issues = root / ".ana" / "issues"
        (issues / "0001-bad.md").write_text("---\nid: \"0001\"\ntitle: bad\nstate: notastate\nassignee: ghost\n---\nbody\n")
        bad = root / ".ana" / "agents" / "ghost2" / "agent.md"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("---\nname: ghost2\nbogusKey: x\n---\n\n")
        (root / ".ana" / "settings.json").write_text(json.dumps(
            {"version": 1, "autopilot": {"enabled": True, "maxAgents": 3, "maxAgentsWhenContended": -1}}))
        out = subprocess.run([sys.executable, str(cli), "validate", "--dir", str(root),
                              "--registry", str(registry), "--json"], capture_output=True, text=True, timeout=20)
        check(out.returncode == 1, f"broken validate did not exit 1: {out.stdout}{out.stderr}")
        data = json.loads(out.stdout)
        messages = [p["message"] for p in data["problems"]]
        check(any("notastate" in m for m in messages), f"bad state not reported: {messages}")
        check(any("ghost" in m for m in messages), f"dangling assignee not reported: {messages}")
        check(any("bogusKey" in m for m in messages), f"unknown agent key not reported: {messages}")
        refs = [p.get("ref") for p in data["problems"]]
        check("autopilot.maxAgentsWhenContended" in refs, f"a bad maxAgentsWhenContended not reported: {refs}")
        check("autopilot.maxAgents" not in refs, f"a good maxAgents reported: {refs}")


def test_digest_needs_a_look_idempotency_and_retry() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {}})
        other = tmp / "other"
        (other / ".ana" / "runs").mkdir(parents=True)
        (other / ".ana" / "settings.json").write_text(json.dumps({"version": 1, "autopilot": {"enabled": True}}))
        reg_data = json.loads(registry.read_text())
        reg_data["projects"].append({
            "path": str(other), "name": "other", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-11-23",
        })
        registry.write_text(json.dumps(reg_data))

        when = datetime(2026, 12, 9, 20, 0, 0)
        # 1. Failed run with stderr cause and taken issue
        r1 = write_run(root, "20261209-140000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-09T14:00:00",
            "ended": "2026-12-09T14:03:00", "items": ["0012"], "taken": ["0012"],
        }, exit_code="1")
        (r1 / "stderr.log").write_text("line 1\nAPI key missing in .env\n")
        # 2. Lost run with output.json result and handed (not taken) issue
        r2 = write_run(root, "20261209-150000-reviewer", {
            "project": "proj", "agent": "reviewer", "started": "2026-12-09T15:00:00",
            "ended": "2026-12-09T15:02:00", "items": ["0015"],
        })
        (r2 / "output.json").write_text(json.dumps({"result": "process terminated by signal"}))
        # 3. Looked failed run -> must be excluded
        r_looked = write_run(root, "20261209-130000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-09T13:00:00",
            "ended": "2026-12-09T13:01:00",
        }, exit_code="1")
        core.mark_looked(r_looked, when)
        # 4. Clean finished run -> must be excluded
        write_run(root, "20261209-120000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-09T12:00:00",
            "ended": "2026-12-09T12:05:00",
        }, exit_code="0", report="done\n")
        # 5. Stale failed run (> 1 day) -> must be excluded
        write_run(root, "20261208-100000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-08T10:00:00",
            "ended": "2026-12-08T10:02:00",
        }, exit_code="1")
        # 6. Other project failed run -> excluded when projects=["proj"]
        r_other = write_run(other, "20261209-160000-shipper", {
            "project": "other", "agent": "shipper", "started": "2026-12-09T16:00:00",
            "ended": "2026-12-09T16:01:00",
        }, exit_code="2")
        (r_other / "stderr.log").write_text("merge failed\n")

        inbox_log = tmp / "inbox.log"
        fail_flag = tmp / "fail_inbox"
        fail_flag.write_text("1")
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, pathlib, sys
if pathlib.Path({str(fail_flag)!r}).exists():
    sys.stderr.write("inbox unreachable\\n")
    sys.exit(1)
data = json.loads(sys.stdin.read())
log = pathlib.Path({str(inbox_log)!r})
n = len(log.read_text().splitlines()) + 1 if log.exists() else 1
open(log, "a").write(json.dumps(data) + "\\n")
print(json.dumps({{"entry": f"ib-dig-{{n}}"}}))
""")
        inbox.chmod(0o755)
        cfg = {**config, "inbox": [str(inbox)]}
        state = core.empty_state()

        # Pass 1: failed inbox post is retryable and marks nothing digested.
        first = core.digest_needs_a_look(cfg, state, registry, when, projects=["proj"])
        check(not first["posted"] and "error" in first, f"failed post did not return error: {first}")
        check(not (r1 / core.DIGESTED_FILE).exists() and not (r2 / core.DIGESTED_FILE).exists(),
              "failed post marked runs digested")
        check(not inbox_log.exists(), "failed post wrote to inbox log")

        # Pass 2: inbox recovers; both proj runs are summarized in one post, looked stays unset.
        fail_flag.unlink()
        second = core.digest_needs_a_look(cfg, state, registry, when, projects=["proj"])
        check(second.get("posted") is True and second.get("entry") == "ib-dig-1" and second.get("count") == 2,
              f"second pass did not post both runs: {second}")
        posts = [json.loads(line) for line in inbox_log.read_text().splitlines()]
        check(len(posts) == 1, f"expected 1 post, got {len(posts)}")
        post = posts[0]
        check("proj/worker" in post["summary"] and "issue 0012" in post["summary"]
              and "API key missing in .env" in post["summary"], f"missing r1 details: {post['summary']}")
        check("proj/reviewer" in post["summary"] and "0015" in post["summary"]
              and "process terminated by signal" in post["summary"], f"missing r2 details: {post['summary']}")
        check("20261209-130000-worker" not in post["detail"] and "20261208-100000-worker" not in post["detail"]
              and "other/shipper" not in post["detail"], f"unexpected run in detail: {post['detail']}")
        check(not (r1 / "looked").exists() and not (r2 / "looked").exists(),
              "digest marked runs looked instead of preserving manual looked status")
        check([r["name"] for r in core.list_runs(registry, state, now=when)["needsLook"]]
              == ["20261209-160000-shipper", "20261209-150000-reviewer", "20261209-140000-worker"],
              "digested runs disappeared from needsLook")

        # Pass 3: unchanged pile posts nothing.
        third = core.digest_needs_a_look(cfg, state, registry, when, projects=["proj"])
        check(third.get("posted") is False and third.get("reason") == "nothing new",
              f"unchanged pile posted again: {third}")
        check(len(inbox_log.read_text().splitlines()) == 1, "unchanged pile created a duplicate post")

        # Pass 4: a new failed run appears once, without repeating r1/r2.
        r3 = write_run(root, "20261209-170000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-09T17:00:00",
            "ended": "2026-12-09T17:04:00", "taken": ["0019"],
        }, exit_code="1")
        fourth = core.digest_needs_a_look(cfg, state, registry, when, projects=["proj"])
        check(fourth.get("posted") is True and fourth.get("entry") == "ib-dig-2" and fourth.get("count") == 1,
              f"new run pass wrong: {fourth}")
        posts = [json.loads(line) for line in inbox_log.read_text().splitlines()]
        check(len(posts) == 2 and "0019" in posts[1]["summary"] and "0012" not in posts[1]["detail"],
              f"new post repeated old runs or omitted 0019: {posts[1]}")
        check(core.read_digested(r3)["entry"] == "ib-dig-2", "new run missing digested receipt")


def test_scheduled_digest_and_cli() -> None:
    cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {}})
        inbox_log = tmp / "inbox.log"
        fail_flag = tmp / "fail_inbox"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, pathlib, sys
if pathlib.Path({str(fail_flag)!r}).exists():
    sys.exit(1)
data = json.loads(sys.stdin.read())
open({str(inbox_log)!r}, "a").write(json.dumps(data) + "\\n")
print(json.dumps({{"entry": "ib-sched"}}))
""")
        inbox.chmod(0o755)
        cfg = {**config, "inbox": [str(inbox)], "digest": {"schedule": "0 8,20 * * *", "projects": ["proj"]}}
        state = core.empty_state()

        write_run(root, "20261209-073000-worker", {
            "project": "proj", "agent": "worker", "started": "2026-12-09T07:30:00",
            "ended": "2026-12-09T07:32:00", "taken": ["0021"],
        }, exit_code="1")

        # First tick baselines the digest clock.
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 7, 45, 0))
        check(state.get("lastDigest") == "2026-12-09T07:45:00" and not inbox_log.exists(),
              f"first tick did not baseline digest: {state}")

        # Dry run at 08:05 does not post or mutate state.
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 8, 5, 0), dry_run=True)
        check(not inbox_log.exists() and state.get("lastDigest") == "2026-12-09T07:45:00",
              "dry-run tick mutated digest state or posted")

        # Failed scheduled post sets 15m retry and leaves lastDigest behind.
        fail_flag.write_text("1")
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 8, 5, 0))
        check(state.get("digestRetryAt") == "2026-12-09T08:20:00" and state.get("lastDigest") == "2026-12-09T07:45:00",
              f"failed scheduled digest did not set retry backoff: {state}")

        # Before retryAt, tick waits; at retryAt with recovered inbox, it posts once.
        fail_flag.unlink()
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 8, 10, 0))
        check(not inbox_log.exists(), "scheduled digest ignored retry backoff")
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 8, 20, 0))
        check(len(inbox_log.read_text().splitlines()) == 1 and "digestRetryAt" not in state,
              f"scheduled retry did not succeed cleanly: {state}")

        # Next cron window (20:05) with unchanged pile adds no duplicate post.
        core.tick(cfg, state, registry, datetime(2026, 12, 9, 20, 5, 0))
        check(len(inbox_log.read_text().splitlines()) == 1, "20:05 cron duplicated an already-digested run")

        # CLI dry-run + live run on a fresh failed run (started in the past 24h relative to wall clock).
        recent = (datetime.now() - timedelta(minutes=30)).replace(microsecond=0)
        write_run(root, f"{recent:%Y%m%d-%H%M%S}-worker", {
            "project": "proj", "agent": "worker", "started": recent.isoformat(),
            "ended": (recent + timedelta(minutes=1)).isoformat(), "taken": ["0022"],
        }, exit_code="1")
        cfg_file = tmp / "config.json"
        cfg_file.write_text(json.dumps(cfg))
        state_file = tmp / "state.json"
        state_file.write_text(json.dumps(state))
        dry = subprocess.run([
            sys.executable, str(cli), "runs", "digest", "--dry-run", "--json",
            "--config", str(cfg_file), "--registry", str(registry), "--state", str(state_file),
        ], capture_output=True, text=True, timeout=20)
        check(dry.returncode == 0 and json.loads(dry.stdout)["dryRun"] is True
              and json.loads(dry.stdout)["count"] == 1, f"CLI dry-run failed: {dry.stdout}{dry.stderr}")
        live = subprocess.run([
            sys.executable, str(cli), "runs", "digest", "--json",
            "--config", str(cfg_file), "--registry", str(registry), "--state", str(state_file),
        ], capture_output=True, text=True, timeout=20)
        check(live.returncode == 0 and json.loads(live.stdout)["posted"] is True,
              f"CLI digest failed: {live.stdout}{live.stderr}")
        again = subprocess.run([
            sys.executable, str(cli), "runs", "digest", "--json",
            "--config", str(cfg_file), "--registry", str(registry), "--state", str(state_file),
        ], capture_output=True, text=True, timeout=20)
        check(again.returncode == 0 and json.loads(again.stdout)["posted"] is False,
              f"CLI second digest posted duplicate: {again.stdout}{again.stderr}")


def test_drift_on_tick() -> None:
    import hashlib

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        templates = tmp / "templates"
        (templates / "worker").mkdir(parents=True)
        git = ["git", "-C", str(templates), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        v1 = "---\nenabled: false\n---\n\nWork on $project.\n"
        (templates / "worker" / "agent.md").write_text(v1)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
        v2 = "---\nenabled: false\n---\n\nWork on $project.\nTest it.\n"
        (templates / "worker" / "agent.md").write_text(v2)
        subprocess.run([*git, "commit", "-q", "-am", "v2"], check=True)

        proj_root, _, base_cfg = make_world(tmp / "demo", {"worker": {"triggerAssigned": "true"}}, settings={"enabled": False})
        (proj_root / ".ana" / "agents" / "worker" / "agent.md").write_text(v1.replace("$project", proj_root.name))
        (proj_root / ".ana" / "agents" / "worker" / "template.json").write_text(json.dumps(
            {"template": "worker", "sha256": hashlib.sha256(v1.encode()).hexdigest(), "copied": "2026-12-01"}))

        registry = tmp / "registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{"path": str(proj_root), "name": "demo", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-09"}],
        }))
        drift_file = tmp / "drift.json"
        config = {**base_cfg, "driftFile": str(drift_file), "templatesDir": str(templates)}
        now = at(0, "10:00")

        core.tick(config, core.empty_state(), registry, now, dry_run=True)
        check(not drift_file.exists(), "dry-run tick wrote drift.json")

        core.tick(config, core.empty_state(), registry, now)
        check(drift_file.exists(), "tick did not write drift.json")
        data = json.loads(drift_file.read_text())
        check(data["checkedAt"] == now.isoformat(timespec="seconds"), f"wrong checkedAt: {data}")
        entry = data["projects"]["demo"]
        check(len(entry["agents"]) == 1 and entry["agents"][0]["state"] == "behind", f"unexpected drift: {entry}")
        check("+Test it." in (entry["agents"][0]["templateDiff"] or ""), f"missing templateDiff: {entry}")

        broken_cmd = tmp / "broken-drift"
        broken_cmd.write_text(f"#!{sys.executable}\nimport sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
        broken_cmd.chmod(0o755)
        core.tick({**config, "driftCmd": [str(broken_cmd)]}, core.empty_state(), registry, now)
        failed = json.loads(drift_file.read_text())["projects"]["demo"]
        check(failed["agents"] == [] and "boom" in failed.get("error", ""), f"failed drift not recorded: {failed}")


def test_validate_on_tick() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        bad_root, _, base_cfg = make_world(tmp / "bad", {"worker": {"triggerAssigned": "true", "takesUnassigned": "true"}})
        core.ana_rules.ensure_boundaries(bad_root)
        core.ana_rules.ensure(bad_root)
        (bad_root / ".ana" / "issues" / "0082-bad.md").write_text(
            '---\nid: "0082"\ntitle: bad assignee\nstate: ready\nassignee: lead\n---\nbody\n'
        )
        # Second project is disabled in autopilot, yet still validated on tick.
        clean_root, _, _ = make_world(tmp / "clean", {"worker": {"triggerAssigned": "true"}}, settings={"enabled": False})
        core.ana_rules.ensure_boundaries(clean_root)
        core.ana_rules.ensure(clean_root)

        registry = tmp / "registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [
                {"path": str(bad_root), "name": "agent-tools", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-09"},
                {"path": str(clean_root), "name": "clean-proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-09"},
            ],
        }))
        validate_file = tmp / "validate.json"
        config = {**base_cfg, "validateFile": str(validate_file)}
        now = at(0, "10:00")

        core.tick(config, core.empty_state(), registry, now, dry_run=True)
        check(not validate_file.exists(), "dry-run tick wrote validate.json")

        core.tick(config, core.empty_state(), registry, now)
        check(validate_file.exists(), "tick did not write validate.json")
        data = json.loads(validate_file.read_text())
        check(data["checkedAt"] == now.isoformat(timespec="seconds"), f"wrong checkedAt: {data}")
        projects = data["projects"]
        check(set(projects.keys()) == {"agent-tools", "clean-proj"}, f"missing projects: {projects}")

        bad = projects["agent-tools"]
        check(bad["ok"] is False and bad["checkedAt"] == now.isoformat(timespec="seconds"), f"bad entry wrong: {bad}")
        check(any(p["area"] == "issues" and p["ref"] == "0082" and "lead" in p["message"] for p in bad["problems"]),
              f"bad assignee problem missing: {bad['problems']}")

        clean = projects["clean-proj"]
        check(clean["ok"] is True and clean["problems"] == [] and "error" not in clean, f"clean entry wrong: {clean}")

        # A failing validate command records an error instead of "no problems".
        broken_cmd = tmp / "broken-validate"
        broken_cmd.write_text(f"#!{sys.executable}\nimport sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
        broken_cmd.chmod(0o755)
        core.tick({**config, "validateCmd": [str(broken_cmd)]}, core.empty_state(), registry, now)
        failed = json.loads(validate_file.read_text())["projects"]["clean-proj"]
        check(failed["ok"] is False and failed["problems"] == [] and "boom" in failed.get("error", ""),
              f"failed validate not recorded as error: {failed}")


# --- The watchdog (ana 0127) -------------------------------------------------------------------------------

WATCH_NOW = datetime(2026, 12, 13, 12, 0, 0)


def _watch_run(root: Path, name: str, engine: str, started: datetime, proc: subprocess.Popen,
               items: list[str] | None = None) -> dict:
    """A live run folder: meta.json without `ended`, its pid a child process the test owns."""
    run_dir = root / ".ana" / "runs" / name
    run_dir.mkdir(parents=True)
    run = {"project": "proj", "agent": name.split("-", 2)[2], "runDir": str(run_dir), "sessionId": f"sess-{name}",
           "started": started.isoformat(timespec="seconds"), "trigger": "x", "essential": False, "pid": proc.pid}
    if items:
        run["items"] = items
    (run_dir / "meta.json").write_text(json.dumps({**run, "engine": engine, "model": None}))
    return run


def _touch(path: Path, when: datetime, text: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is not None or not path.exists():
        path.write_text(text or "")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def _transcript(run: dict) -> Path:
    return core.claude_transcript(Path(run["runDir"]).parents[2], run["sessionId"])


def _tool_use(name: str, given: dict) -> str:
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "working"}, {"type": "tool_use", "id": f"tu-{time.monotonic_ns()}", "name": name, "input": given}]}})


def _codex_command(item: int, command: str) -> str:
    started = {"type": "item.started", "item": {"id": f"item_{item}", "type": "command_execution", "command": command,
                                                 "aggregated_output": "", "exit_code": None, "status": "in_progress"}}
    done = {"type": "item.completed", "item": {"id": f"item_{item}", "type": "command_execution", "command": command,
                                               "aggregated_output": "ok", "exit_code": 0, "status": "completed"}}
    return json.dumps(started) + "\n" + json.dumps(done)


def _finished(root: Path, agent: str, minutes: list[float]) -> None:
    for n, length in enumerate(minutes):
        run_dir = root / ".ana" / "runs" / f"20261201-1{n:02d}000-{agent}"
        run_dir.mkdir(parents=True)
        start = datetime(2026, 12, 1, 10, n)
        (run_dir / "meta.json").write_text(json.dumps({
            "project": "proj", "agent": agent, "runDir": str(run_dir), "started": start.isoformat(timespec="seconds"),
            "ended": (start + timedelta(minutes=length)).isoformat(timespec="seconds"), "exitCode": "0"}))
        (run_dir / "report.md").write_text("done\n")


def _signals(run: dict, now: datetime, config: dict | None = None) -> set[str]:
    meta = json.loads((Path(run["runDir"]) / "meta.json").read_text())
    return {name for name, _ in core.watchdog_signals(run, meta, now, core.watchdog_config(config))}


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen(["sleep", "600"])


def test_watchdog_quiet() -> None:
    """E-1: quiet is the activity source's age, the transcript for Claude and the stream for Codex; with no
    source yet it counts from the run's start."""
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, _, _ = make_world(tmp, {})
        proc = _sleeper()
        try:
            start = WATCH_NOW - timedelta(minutes=25)
            claude = _watch_run(root, "20261213-113500-worker", "claude", start, proc)
            codex = _watch_run(root, "20261213-113501-reviewer", "codex", start, proc)
            transcript = _transcript(claude)
            check(str(transcript).startswith(str(tmp / "claude" / "projects")) and transcript.name == "sess-20261213-113500-worker.jsonl",
                  f"transcript path wrong: {transcript}")
            # Claude Code turns every character but letters and digits into "-": "/" and "." in ana's paths, and also
            # "_" and " " (checked against ~/.claude/projects, whose temp-folder and "Application Support" names show it).
            check(transcript.parent.name == "".join(c if c.isascii() and c.isalnum() else "-" for c in str(root)),
                  f"project folder not the cwd with every other character as -: {transcript}")
            check(core.claude_transcript("/Users/me/.x/a_b c", "s").parent.name == "-Users-me--x-a-b-c", "_ or space kept in the folder name")
            stream = Path(codex["runDir"]) / "output.json"
            for source, run in ((transcript, claude), (stream, codex)):
                _touch(source, WATCH_NOW - timedelta(minutes=21), json.dumps({"type": "noop"}) + "\n")
                check("quiet" in _signals(run, WATCH_NOW), f"{source.name}: not quiet at 21 minutes")
                _touch(source, WATCH_NOW - timedelta(minutes=19))
                check("quiet" not in _signals(run, WATCH_NOW), f"{source.name}: quiet at 19 minutes")
            fresh = _watch_run(root, "20261213-115000-worker", "claude", WATCH_NOW - timedelta(minutes=10), proc)
            check(not _transcript(fresh).exists(), "the fresh run has a transcript")
            check("quiet" not in _signals(fresh, WATCH_NOW + timedelta(minutes=9)), "no transcript, 19 minutes since start: flagged")
            check("quiet" in _signals(fresh, WATCH_NOW + timedelta(minutes=11)), "no transcript, 21 minutes since start: not flagged")
            check(not _signals(fresh, WATCH_NOW), "a run 10 minutes old tripped a signal")
        finally:
            proc.kill()
            proc.wait()


def _agy_guard_home(tmp: Path) -> Path:
    """A HOME whose Antigravity plugin points at this checkout's adapter, so launch_command can build agy argv."""
    home = tmp / "home"
    hooks = home / ".gemini" / "config" / "plugins" / "agent-guard" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps({"agent-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": [
        {"type": "command", "command": str(core.PLUGINS_DIR / "agy" / "agent-guard-agy"), "timeout": 10}]}]}}))
    return home


def test_cursor_and_agy_streams() -> None:
    with tempfile.TemporaryDirectory() as t:
        run_dir = Path(t)
        output = run_dir / "output.json"
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(_agy_guard_home(run_dir))
        try:
            for engine, sid, tokens, duration in (
                ("cursor", "b04c1ccb-eb34-495a-a7f3-637d6852bf34", (19656, 125, 20480), 7395),
                ("agy", "5a1a5054-91d3-49ae-8711-dfa28a370f85", (26797, 101, 22262), 8676),
            ):
                agent = core.Agent("proj", run_dir, "worker", run_dir / "agent.md", {"engine": engine}, "work")
                config = {"engines": {engine: ["/usr/bin/true"]}}
                for resume in (False, True):
                    cmd = core.launch_command(config, agent, sid, run_dir, resume=resume, context="")
                    check(cmd[cmd.index("--output-format") + 1] == "stream-json", f"{engine}: {cmd}")
                    check("--output-format" in cmd and "json" not in cmd, f"{engine}: old format in {cmd}")

                fixture = (HERE / "fixtures" / f"{engine}-stream.jsonl").read_text()
                output.write_text("stdout warning\n" + fixture + '{"cut off":')
                usage = core.run_usage(run_dir) or {}
                check(tuple(usage.get(k) for k in ("inputTokens", "outputTokens", "cacheReadTokens")) == tokens,
                      f"{engine}: unexpected stream tokens {usage}")
                check(usage.get("durationMs") == duration, f"{engine}: unexpected stream duration {usage}")
                session = core.cursor_session_id(run_dir) if engine == "cursor" else core.engine_session_id(run_dir, engine)
                check(session == sid, f"{engine}: unexpected session {session}")
                final = ("AMBER-1. Running `ls` next.AMBER-1\n\nPermission denied: Command blocked by permissions configuration"
                         if engine == "cursor" else "STREAM_PROBE_OK")
                check(core.engine_result(run_dir) == final, f"{engine}: final result missing")
                check(core.run_cause(run_dir) == " ".join(final.split()), f"{engine}: final result missing from cause")

                output.write_text("\n".join(fixture.splitlines()[:-1]) + '\n{"cut off":')
                check(core.run_usage(run_dir) is None and not core.engine_result(run_dir),
                      f"{engine}: a partial stream had a final result or usage")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home

        for error in (
            {"type": "result", "subtype": "error", "error": "rate_limit"},
            {"event": "result", "result": {"status": "ERROR", "errors": ["rate_limit"]}},
        ):
            output.write_text('{"event":"init"}\n' + json.dumps(error) + '\n{"cut off":')
            check(core.run_cause(run_dir) == "rate_limit", f"stream error not reported: {error}")
            check(core.window_failure(run_dir, WATCH_NOW)[0], f"stream quota error not detected: {error}")

        # Prompts and tool text can mention quotas in an otherwise unrelated failed run.
        for engine in ("cursor", "agy"):
            (run_dir / "meta.json").write_text(json.dumps({"engine": engine, "command": ["--output-format", "stream-json"]}))
            output.write_text('{"type":"user","message":"Investigate a rate limit"}\n{"cut off":')
            check(not core.window_failure(run_dir, WATCH_NOW)[0], f"{engine}: prompt text triggered a quota hold")
            (run_dir / "stderr.log").write_text("You hit your usage limit")
            check(core.window_failure(run_dir, WATCH_NOW)[0], f"{engine}: stderr quota error was missed")
            (run_dir / "stderr.log").unlink()


def test_cursor_and_agy_ask_from_legacy_result() -> None:
    with tempfile.TemporaryDirectory() as t, patch.object(core, "archive_cursor_session", return_value="skipped"):
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"cursor": {"engine": "cursor"}, "agy": {"engine": "agy"}})
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(_agy_guard_home(tmp))
        try:
            for engine, resume_flag in (("cursor", "--resume"), ("agy", "--conversation")):
                agent = core.find_agent(registry, "proj", engine)
                previous_dir = root / ".ana" / "runs" / f"20261213-100000-{engine}"
                previous_dir.mkdir(parents=True)
                (previous_dir / "meta.json").write_text(json.dumps({
                    "agent": engine, "engine": engine, "sessionId": "launch-id", "engineSessionId": "old-session",
                }))
                (previous_dir / "output.json").write_text(json.dumps({"total_cost_usd": 1.25, "usage": {}}))
                (previous_dir / "exit_code").write_text("0\n")
                result = {"result": "asked", "session_id": "old-session",
                          "total_cost_usd": 1.5, "usage": {"inputTokens": 5}}
                finish = ({"type": "result", **result} if engine == "cursor"
                          else {"event": "result", "result": {**result, "conversation_id": "old-session"}})
                executable = tmp / f"fake-{engine}"
                executable.write_text(
                    f"#!{sys.executable}\nimport json, sys\n"
                    f"assert sys.argv[sys.argv.index({resume_flag!r}) + 1] == 'old-session'\n"
                    "assert sys.argv[sys.argv.index('--output-format') + 1] == 'stream-json'\n"
                    f"prompt = {'sys.stdin.read()' if engine == 'cursor' else 'sys.argv[-1]'}\n"
                    "assert 'Follow up on the item' in prompt\n"
                    "print(json.dumps({'type': 'system'}))\n"
                    f"print(json.dumps({finish!r}))\n"
                )
                executable.chmod(0o755)
                config["engines"][engine] = [str(executable)]
                code, answer, run_dir = core.ask(config, agent, "Follow up on the item", WATCH_NOW)
                check((code, answer) == (0, "asked"), f"{engine}: ask returned {code}, {answer}")
                usage = json.loads((run_dir / "meta.json").read_text())["usage"]
                check(usage["costUsd"] == 0.25 and usage["sessionCostUsd"] == 1.5,
                      f"{engine}: mixed-format resume cost wrong: {usage}")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home



def test_watchdog_cursor_and_agy() -> None:
    with tempfile.TemporaryDirectory() as t:
        root, _, _ = make_world(Path(t), {})
        proc = _sleeper()
        try:
            for engine in ("cursor", "agy"):
                run = _watch_run(root, f"20261213-115500-{engine}", engine, WATCH_NOW - timedelta(minutes=22), proc)
                source = Path(run["runDir"]) / "output.json"
                fixture = (HERE / "fixtures" / f"{engine}-stream.jsonl").read_text()
                _touch(source, WATCH_NOW - timedelta(minutes=21), fixture)
                check(_signals(run, WATCH_NOW) == {"quiet"}, f"{engine}: not quiet at 21 minutes")
                _touch(source, WATCH_NOW - timedelta(minutes=19))
                check(not _signals(run, WATCH_NOW), f"{engine}: quiet at 19 minutes")

                rows = [json.loads(line) for line in fixture.splitlines()]
                started, completed = (rows[1], rows[2])

                def tool_events(index: int, command: str) -> str:
                    events = []
                    for template in (started, completed):
                        row = json.loads(json.dumps(template))
                        if engine == "cursor":
                            row["call_id"] = f"call-{index}"
                            args = row["tool_call"]["shellToolCall"].get("args")
                            if args is not None:
                                args.update(command=command, toolCallId=f"call-{index}", requestId=f"request-{index}")
                        else:
                            row["step_update"]["step_index"] = index
                            row["step_update"]["tool_info"]["parameters"]["CommandLine"] = command
                        events.append(json.dumps(row))
                    return "\n".join(events)

                def repeats(count: int) -> set[str]:
                    events = [tool_events(i, "ls" if i < count else f"ls {i}") for i in range(20)]
                    _touch(source, WATCH_NOW, "\n".join(events) + '\n{"cut off":')
                    return _signals(run, WATCH_NOW)

                check(repeats(5) == {"repeat"}, f"{engine}: 5 calls did not flag repeat")
                check(not repeats(4), f"{engine}: 4 calls flagged repeat (or updates were counted twice)")
                unique_tail = "\n".join(tool_events(i, f"ls {i}") for i in range(20, 40))
                head = "\n".join(tool_events(i, "ls") for i in range(5))
                _touch(source, WATCH_NOW, head + "\n" + ("x" * core.WATCHDOG_TAIL_BYTES) + "\n" + unique_tail)
                check(not _signals(run, WATCH_NOW), f"{engine}: calls outside the 256 KB tail counted")
        finally:
            proc.kill()
            proc.wait()


def test_watchdog_long() -> None:
    """E-2: long is 3 times the median of the agent's last 10 finished runs, at least 30 minutes, with 5 or more
    of them, else 120 minutes."""
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, _, _ = make_world(tmp, {})
        proc = _sleeper()
        try:
            # Ten finished worker runs, median 10 minutes; older ones, a failed one and a longer-named agent don't count.
            _finished(root, "worker", [5, 6, 7, 8, 10, 10, 12, 14, 15, 20])
            old = root / ".ana" / "runs" / "20261101-100000-worker"
            old.mkdir()
            (old / "meta.json").write_text(json.dumps({"agent": "worker", "started": "2026-11-01T10:00:00",
                                                       "ended": "2026-11-01T18:00:00", "exitCode": "0"}))
            (old / "report.md").write_text("old\n")
            failed = root / ".ana" / "runs" / "20261202-100000-worker"
            failed.mkdir()
            (failed / "meta.json").write_text(json.dumps({"agent": "worker", "started": "2026-12-02T10:00:00",
                                                          "ended": "2026-12-02T18:00:00", "exitCode": "1"}))
            _finished(root, "other-worker", [600] * 10)
            run = _watch_run(root, "20261213-113000-worker", "cursor", WATCH_NOW - timedelta(minutes=31), proc)
            _touch(Path(run["runDir"]) / "output.json", WATCH_NOW - timedelta(minutes=3), "")
            check(_signals(run, WATCH_NOW) == {"long"}, f"not long at 31 minutes (median 10): {_signals(run, WATCH_NOW)}")
            check(not _signals(run, WATCH_NOW - timedelta(minutes=2)), "long at 29 minutes")

            # Only four finished runs: the 120-minute fallback.
            few = tmp / "few"
            few_root, _, _ = make_world(few, {})
            _finished(few_root, "worker", [10, 10, 10, 10])
            lone = _watch_run(few_root, "20261213-100000-worker", "cursor", WATCH_NOW - timedelta(minutes=119), proc)
            check("long" not in _signals(lone, WATCH_NOW), "long at 119 minutes with four finished runs")
            check("long" in _signals(lone, WATCH_NOW + timedelta(minutes=2)), "not long at 121 minutes with four finished runs")
        finally:
            proc.kill()
            proc.wait()


def test_watchdog_repeat() -> None:
    """E-3: repeat is one exact tool call 5 times among the last 20: Claude tool_use blocks, Codex commands."""
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, _, _ = make_world(tmp, {})
        proc = _sleeper()
        try:
            start = WATCH_NOW - timedelta(minutes=5)
            run = _watch_run(root, "20261213-115500-worker", "claude", start, proc)

            def transcript(calls: list[tuple[str, dict]], extra: str = "") -> set[str]:
                _touch(_transcript(run), WATCH_NOW, extra + "\n".join(_tool_use(n, i) for n, i in calls) + "\n")
                return _signals(run, WATCH_NOW)

            same = ("Bash", {"command": "pytest -x", "description": "Run tests"})
            others = [("Read", {"file_path": f"/f{n}"}) for n in range(15)]
            check(transcript([same] * 5 + others) == {"repeat"}, "5 identical calls in the last 20: not repeat")
            check(not transcript([same] * 4 + others + others[:1]), "4 identical calls flagged repeat")
            # Older calls fall out of the window: 5 identical, then 20 distinct ones.
            check(not transcript([same] * 5 + [("Read", {"file_path": f"/g{n}"}) for n in range(20)]), "calls outside the last 20 counted")
            # Same name, a different input, is a different call: five inputs, four times each.
            check(not transcript([("Bash", {"command": f"ls {n % 5}"}) for n in range(20)]), "different inputs counted as one call")
            a, b = ("Bash", {"command": "git status"}), ("Bash", {"command": "git diff"})
            check(transcript([a, b] * 5) == {"repeat"}, "alternating A, B with A 5 times: not repeat")
            check(transcript([same] * 5, extra="{not json\n") == {"repeat"}, "a malformed line stopped the reader")
            # Only the last 256 KB is read: repeats before a long tail of other calls are not seen.
            filler = "\n".join(_tool_use("Read", {"file_path": "/x" * 200 + str(n)}) for n in range(700))
            check(len(filler) > core.WATCHDOG_TAIL_BYTES, "filler too short")
            _touch(_transcript(run), WATCH_NOW, "\n".join(_tool_use(*same) for _ in range(30)) + "\n" + filler + "\n")
            check(not _signals(run, WATCH_NOW), "read past the last 256 KB")

            codex = _watch_run(root, "20261213-115501-reviewer", "codex", start, proc)
            stream = Path(codex["runDir"]) / "output.json"
            lines = [json.dumps({"type": "thread.started", "thread_id": "th-1"})]
            lines += [_codex_command(n, "/bin/zsh -lc 'npm test'") for n in range(5)]
            _touch(stream, WATCH_NOW, "\n".join(lines) + "\n")
            check(_signals(codex, WATCH_NOW) == {"repeat"}, "5 identical codex commands: not repeat")
            # Logged at start and at completion, a command counts once: 3 commands are not 6.
            _touch(stream, WATCH_NOW, "\n".join(_codex_command(n, "npm test") for n in range(3)) + "\n")
            check(not _signals(codex, WATCH_NOW), "a codex command counted twice")
            # DSH streams but its calls are not read: quiet and long only.
            dsh = _watch_run(root, "20261213-115502-pm", "dsh", start, proc)
            _touch(Path(dsh["runDir"]) / "output.json", WATCH_NOW, "\n".join(_tool_use(*same) for _ in range(10)) + "\n")
            check(not _signals(dsh, WATCH_NOW), "a dsh run flagged repeat")
        finally:
            proc.kill()
            proc.wait()


def _watch_inbox(tmp: Path) -> tuple[Path, Path]:
    log = tmp / "watch-posts.jsonl"
    inbox = tmp / "watch-inbox"
    inbox.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps({{'args': sys.argv[1:], 'request': json.loads(sys.stdin.read())}}) + '\\n')\n"
        "print(json.dumps({'entry': 'ib-watch', 'state': 'open'}))\n")
    inbox.chmod(0o755)
    return inbox, log


def test_watchdog_records_once_and_stops_nothing() -> None:
    """E-4, E-5: a run tripping all three signals is flagged once per signal across ticks and a daemon restart,
    stays alive and tracked with its item untouched, and is reaped like any other once it exits."""
    with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(t) / "claude")}):
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"worker": {"enabled": "false"}})
        inbox, posts_log = _watch_inbox(tmp)
        config = {**config, "presets": {"off": {"maxAgents": 0}}, "schedule": [], "defaultIntensity": "off",
                  "inbox": [str(inbox)], "dispatchLog": str(tmp / "dispatch.jsonl")}
        issues = root / ".ana" / "issues"
        flagged_proc, plain_proc = _sleeper(), _sleeper()
        try:
            started = WATCH_NOW - timedelta(hours=3)
            flagged = _watch_run(root, "20261213-090000-worker", "claude", started, flagged_proc, items=["0001"])
            plain = _watch_run(root, "20261213-090001-worker", "cursor", WATCH_NOW - timedelta(minutes=1), plain_proc, items=["0002"])
            for n, run in (("0001", flagged), ("0002", plain)):
                (issues / f"{n}-item.md").write_text(core.ana_items.dump(
                    {"id": n, "title": "item", "state": "in-progress", "assignee": "worker", "takenBy": Path(run["runDir"]).name}, "\nbody\n"))
            item_before = (issues / "0001-item.md").read_bytes()
            same = ("Bash", {"command": "sleep 1"})
            _touch(_transcript(flagged), WATCH_NOW - timedelta(minutes=30), "\n".join(_tool_use(*same) for _ in range(6)) + "\n")

            state = {**core.empty_state(), "running": [flagged, plain]}
            for minute in range(3):
                core.tick(config, state, registry, WATCH_NOW + timedelta(minutes=minute))
            state_path = tmp / "state.json"
            core.save_json(state_path, state)
            state = core.load_json(state_path, {})
            core.tick(config, state, registry, WATCH_NOW + timedelta(minutes=5))

            meta = json.loads((Path(flagged["runDir"]) / "meta.json").read_text())
            signals = [entry["signal"] for entry in meta.get("watchdog", [])]
            check(sorted(signals) == ["long", "quiet", "repeat"], f"not one watchdog entry per signal: {meta.get('watchdog')}")
            check(all(set(e) >= {"signal", "at", "detail"} and e.get("inboxPost") == "ib-watch" for e in meta["watchdog"]),
                  f"watchdog entries lack their keys: {meta['watchdog']}")
            check(not json.loads((Path(plain["runDir"]) / "meta.json").read_text()).get("watchdog"), "the quiet, short run was flagged")
            events = [json.loads(line) for line in (tmp / "dispatch.jsonl").read_text().splitlines()]
            logged = [e for e in events if e["event"] == "run.watchdog"]
            check(sorted(e["signal"] for e in logged) == ["long", "quiet", "repeat"], f"not one run.watchdog per signal: {logged}")
            check(all(e["project"] == "proj" and e["agent"] == "worker" and e["runDir"] == flagged["runDir"] and e["detail"] for e in logged),
                  f"run.watchdog lacks a field: {logged}")
            posts = [json.loads(line) for line in posts_log.read_text().splitlines()]
            check(len(posts) == 3, f"not one inbox post per signal: {posts}")
            for post in posts:
                request = post["request"]
                check(post["args"][:3] == ["post", "--script", "autopilot"], f"not an info post: {post['args']}")
                text = request["detail"]
                check(flagged["runDir"] in text and "not stopped" in text and "0001" in text and str(flagged_proc.pid) in text
                      and "proj" in text and "worker" in text and "Elapsed: 3h0" in text,
                      f"the post does not name the run, its items, pid, elapsed time or that it was not stopped: {request}")
            check(any("same tool call 6 times" in p["request"]["detail"] and "sleep 1" in p["request"]["detail"] for p in posts),
                  f"the repeat post lacks its detail: {posts}")

            # E-5: nothing was stopped or changed.
            check(flagged_proc.poll() is None, "the flagged run's process was stopped")
            check([r["runDir"] for r in state["running"]] == [flagged["runDir"], plain["runDir"]], f"a run left state: {state['running']}")
            check((issues / "0001-item.md").read_bytes() == item_before, "the flagged run's item changed")

            # Once both exit the same way, they are reaped alike.
            for run, proc in ((flagged, flagged_proc), (plain, plain_proc)):
                (Path(run["runDir"]) / "exit_code").write_text("0\n")
                (Path(run["runDir"]) / "report.md").write_text("Done.\n\nNothing for you.\n")
                proc.kill()
                proc.wait()
            done = core.reap(state, config)
            check(len(done) == 2 and not state["running"], f"not both reaped: {done}")
            metas = [json.loads((Path(r["runDir"]) / "meta.json").read_text()) for r in (flagged, plain)]
            check(all(m["exitCode"] == "0" and m["ended"] for m in metas), f"flagged run reaped differently: {metas}")
            outcomes = {core.run_outcome(m, m["exitCode"], True) for m in metas}
            check(len(outcomes) == 1, f"outcomes differ: {outcomes}")
            items = [core.ana_items.read(issues / f"{n}-item.md") for n in ("0001", "0002")]
            check(items[0]["state"] == items[1]["state"] and items[0].get("assignee") == items[1].get("assignee"),
                  f"the flagged run's item settled differently: {items}")
            ends = [e for e in (json.loads(line) for line in (tmp / "dispatch.jsonl").read_text().splitlines()) if e["event"] == "run.end"]
            check(len({e["outcome"] for e in ends}) == 1 and len(ends) == 2, f"run.end differs: {ends}")
        finally:
            for proc in (flagged_proc, plain_proc):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

        # A `watchdog` object in config.json overrides one threshold at a time.
        check(core.watchdog_config({})["quietMinutes"] == 20 and core.watchdog_config({"watchdog": {"quietMinutes": 5}}) ==
              {**core.WATCHDOG_DEFAULTS, "quietMinutes": 5}, "watchdog config not merged over the defaults")
        proc = _sleeper()
        try:
            run = _watch_run(root, "20261213-115000-reviewer", "claude", WATCH_NOW - timedelta(minutes=10), proc)
            _touch(_transcript(run), WATCH_NOW - timedelta(minutes=6), json.dumps({"type": "noop"}) + "\n")
            check("quiet" in _signals(run, WATCH_NOW, {"watchdog": {"quietMinutes": 5}}), "quietMinutes: 5 not flagged at 6 minutes")
            check("quiet" not in _signals(run, WATCH_NOW), "flagged at 6 minutes with the default")
        finally:
            proc.kill()
            proc.wait()


def test_handoff_limit_question_reasons() -> None:
    """Handoff-limit asks list each counted move from dispatch.jsonl + run report, call out a shared
    cause in sentence 1, include title/summary/latest hand-over note, and follow 0100 title rules."""
    ana_cli = HERE.parent / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, _, config = make_world(tmp, {
            "shipper": {"triggerAssigned": "true"},
            "worker": {"triggerAssigned": "true", "takesUnassigned": "true"},
            "reviewer": {"triggerAssigned": "true"},
            "project-manager": {"triggerAssigned": "true"},
        })
        issues = root / ".ana" / "issues"
        dispatch_log = tmp / "dispatch.jsonl"
        inbox_log = tmp / "inbox.log"
        inbox = tmp / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
if sys.argv[1] == "get":
    print(json.dumps({{"id": sys.argv[2], "answer": None}}))
else:
    open({str(inbox_log)!r}, "a").write(json.dumps({{"verb": sys.argv[1], **json.loads(sys.stdin.read())}}) + "\\n")
    print(json.dumps({{"entry": "ib-limit"}}))
""")
        inbox.chmod(0o755)
        config = {**config, "inbox": [str(inbox)], "dispatchLog": str(dispatch_log)}

        # Case 1: 0391 case — three shipper resets whose reports all say checkout busy.
        (issues / "0391-kokoro-outside.md").write_text(core.ana_items.dump(
            {
                "id": "0391", "title": "Kokoro outside the image", "state": "ready",
                "assignee": "shipper", "handedBy": "reviewer", "handoffs": "3",
            },
            "\n# 0391 — Kokoro outside the image\n\n"
            "**Summary:** Run Kokoro TTS outside the worker Docker image.\n\n"
            "## Hand-over to shipper (2026-12-08)\n\n"
            "Review passed; ready to merge and reload once main checkout is free.\n",
        ))
        resets = [
            ("2026-12-08T19:20:48", "20261208-191815-shipper", "# Shipper run 20261208-191815 — 0391 not shipped (checkout busy)\n\ndetails\n"),
            ("2026-12-08T19:22:10", "20261208-192048-shipper", "# Shipper run 20261208-192048 — 0391 not shipped (checkout busy)\n\ndetails\n"),
            ("2026-12-08T19:23:27", "20261208-192210-shipper", "# Shipper run 20261208-192210 — 0391 not shipped (checkout busy)\n\ndetails\n"),
        ]
        for ts, run_name, report_text in resets:
            rdir = root / ".ana" / "runs" / run_name
            rdir.mkdir(parents=True)
            (rdir / "report.md").write_text(report_text)
            dispatch_log.open("a").write(json.dumps({
                "ts": ts, "event": "item.reset", "project": "am-videos",
                "agent": "shipper", "item": "0391", "runDir": str(rdir),
            }) + "\n")

        core.route_items(config, "am-videos", root)
        ask = json.loads(inbox_log.read_text().splitlines()[-1])
        title = ask["title"]
        check(title.endswith("?") and len(title) <= 80, f"title violates ? / 80-char rule: {title!r}")
        check(not title.startswith(("0391", "am-videos")), f"title carries leading id or project prefix: {title!r}")
        first_sentence = ask["summary"].split(". ", 1)[0]
        check("same cause" in first_sentence.lower() and "checkout busy" in first_sentence.lower(),
              f"first sentence missing shared cause: {first_sentence!r}")
        detail = ask["detail"]
        check("Item: /" not in detail, f"detail still points to a bare local path: {detail!r}")
        check("Kokoro outside the image" in detail
              and "Run Kokoro TTS outside the worker Docker image." in detail
              and "Review passed; ready to merge and reload once main checkout is free." in detail,
              f"detail missing title/summary/hand-over note: {detail!r}")
        for hhmm, run_name in (("19:20", "20261208-191815"), ("19:22", "20261208-192048"), ("19:23", "20261208-192210")):
            line = next((l for l in detail.splitlines() if hhmm in l and "shipper" in l and "reset" in l), "")
            check(line and "checkout busy" in line and run_name in line, f"missing move line for {hhmm}: {detail!r}")
        opts = ask["control"]["options"]
        check(ask["control"]["type"] == "choice" and any(o.get("id") == "retry_later" and o.get("recommended") for o in opts)
              and any(o.get("id") == "clear_holder" for o in opts),
              f"checkout-busy choices wrong: {ask['control']}")

        # Case 2: Mixed moves via cli/ana hand-over + verdict fail + item.reset, plus prior answered reset.
        (issues / "0391-kokoro-outside.md").unlink()
        long_title = "Refactor the authentication middleware token refresh loop across all background workers"
        (issues / "0402-long-auth.md").write_text(core.ana_items.dump(
            {"id": "0402", "title": long_title, "state": "ready", "assignee": "worker"},
            "\n**Summary:** Prevent expired tokens from stalling worker retries.\n\n"
            "## Hand-over to project-manager (2026-12-09)\n\n"
            "Needs scope decision before touching OAuth refresh.\n",
        ))
        # Old pre-answer and pre-start events must be ignored after item.answered / item.start.
        old_run = root / ".ana" / "runs" / "20261207-080000-worker"
        old_run.mkdir(parents=True)
        (old_run / "report.md").write_text("Stale pre-answer reset that should not appear\n")
        with dispatch_log.open("a") as fh:
            fh.write(json.dumps({"ts": "2026-12-07T08:05:00", "event": "item.reset", "project": "am-videos",
                                 "agent": "worker", "item": "0402", "runDir": str(old_run)}) + "\n")
            fh.write(json.dumps({"ts": "2026-12-07T09:00:00", "event": "item.answered", "project": "am-videos",
                                 "item": "0402", "inbox": "ib-old", "assignee": "worker"}) + "\n")
            fh.write(json.dumps({"ts": "2026-12-07T09:30:00", "event": "item.reset", "project": "am-videos",
                                 "agent": "worker", "item": "0402", "runDir": str(old_run)}) + "\n")
            fh.write(json.dumps({"ts": "2026-12-07T10:00:00", "event": "item.start", "project": "am-videos",
                                 "agent": "interactive-session", "session": "sess-1", "item": "0402"}) + "\n")

        run1 = root / ".ana" / "runs" / "20261209-100000-worker"
        run1.mkdir(parents=True)
        (run1 / "report.md").write_text("Needs scope decision before OAuth changes\n")
        env1 = {**os.environ, "ANA_PROJECT": "am-videos", "ANA_AGENT": "worker", "ANA_RUN_DIR": str(run1),
                "ANA_DISPATCH_LOG": str(dispatch_log)}
        res = subprocess.run([sys.executable, str(ana_cli), "issue", "hand-over", "0402", "--to", "project-manager",
                              "--dir", str(root)], env=env1, capture_output=True, text=True)
        check(res.returncode == 0, f"cli hand-over failed: {res.stderr}")
        core.ana_items.update(issues, "0402", lambda m: m.update(assignee="reviewer"))
        run2 = root / ".ana" / "runs" / "20261209-101000-reviewer"
        run2.mkdir(parents=True)
        (run2 / "report.md").write_text("Tests fail in test_refresh_token\n")
        env2 = {**os.environ, "ANA_PROJECT": "am-videos", "ANA_AGENT": "reviewer", "ANA_RUN_DIR": str(run2),
                "ANA_DISPATCH_LOG": str(dispatch_log)}
        res = subprocess.run([sys.executable, str(ana_cli), "issue", "verdict", "0402", "fail",
                              "--dir", str(root)], env=env2, capture_output=True, text=True)
        check(res.returncode == 0, f"cli verdict fail failed: {res.stderr}")
        run3 = root / ".ana" / "runs" / "20261209-102000-worker"
        run3.mkdir(parents=True)
        (run3 / "report.md").write_text("Worker hit rate limit before running tests\n")
        core.ana_items.take(issues, "0402", "worker", run3.name)
        (run3 / "exit_code").write_text("1\n")
        core.save_json(run3 / "meta.json", {})
        core.settle_items(config, {"project": "am-videos", "agent": "worker", "runDir": str(run3)}, {"exitCode": "1"})

        core.route_items(config, "am-videos", root)
        ask2 = json.loads(inbox_log.read_text().splitlines()[-1])
        title2 = ask2["title"]
        check(title2.endswith("?") and len(title2) <= 80, f"long title broke 80-char rule: {title2!r}")
        check(not title2.startswith(("0402", "am-videos")), f"long title had prefix: {title2!r}")
        first2 = ask2["summary"].split(". ", 1)[0]
        check("same cause" not in first2.lower(), f"mixed causes falsely claimed same cause: {first2!r}")
        detail2 = ask2["detail"]
        check("Stale pre-answer reset" not in detail2, f"pre-answer move leaked into detail: {detail2!r}")
        check("hand-over: Needs scope decision before OAuth changes" in detail2
              and "review fail: Tests fail in test_refresh_token" in detail2
              and "reset: Worker hit rate limit before running tests" in detail2,
              f"mixed move lines missing expected kinds/causes: {detail2!r}")

        # Case 3: Inherited ANA_DISPATCH_LOG + non-matching ANA_RUN_DIR on a temp dir must not log.
        before_lines = dispatch_log.read_text()
        unrelated_proj = tmp / "other"
        unrelated_issues = unrelated_proj / ".ana" / "issues"
        unrelated_issues.mkdir(parents=True)
        (unrelated_issues / "0001-u.md").write_text(core.ana_items.dump(
            {"id": "0001", "title": "Unrelated", "state": "ready", "assignee": "reviewer"}, "\n",
        ))
        res = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "verdict", "0001", "fail", "--dir", str(unrelated_proj)],
            env={**os.environ, "ANA_AGENT": "reviewer", "ANA_RUN_DIR": str(run1),
                 "ANA_DISPATCH_LOG": str(dispatch_log)},
            capture_output=True, text=True,
        )
        check(res.returncode == 0, f"unrelated cli verdict failed: {res.stderr}")
        check(dispatch_log.read_text() == before_lines, "non-matching ANA_RUN_DIR wrote to inherited ANA_DISPATCH_LOG")


def test_agent_guard_wiring() -> None:
    """agy and dsh launches carry agent-guard on every path; missing wiring is skipped or refused."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"engine": "agy", "model": "agy-model", "fallbacks": "claude/claude-opus-5-5"},
            "dsh-worker": {"engine": "dsh", "model": "dsh-model", "fallbacks": "claude/claude-opus-5-5"},
            "both-worker": {"engine": "agy", "model": "agy-model", "fallbacks": "dsh/dsh-model"},
        })
        home = tmp / "guard-home"
        hooks = home / ".gemini" / "config" / "plugins" / "agent-guard" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        adapter = core.PLUGINS_DIR / "agy" / "agent-guard-agy"
        hooks.write_text(json.dumps({"agent-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": [
            {"type": "command", "command": str(adapter), "timeout": 10}]}]}}))
        empty_home = tmp / "empty-home"
        empty_home.mkdir()

        marker = tmp / "invoked"
        seen = tmp / "dsh-seen.json"
        fake_agy = tmp / "fake-agy"
        fake_agy.write_text("#!" + sys.executable + "\n"
                            "import json\n"
                            "open(" + repr(str(marker)) + ", 'w').write('agy')\n"
                            "print(json.dumps({'conversation_id': 'conv-1', 'status': 'SUCCESS', 'response': 'OK-AGY'}))\n")
        fake_agy.chmod(0o755)
        fake_dsh = tmp / "fake-dsh"
        fake_dsh.write_text("#!" + sys.executable + "\n"
                            "import json, os, sys\n"
                            "args = sys.argv\n"
                            "if '--dump-config' in args:\n"
                            "    print(\"- id: agent-default-model\")\n"
                            "    print(\"  name: '@deepseek-ai/dsh-agent-default-model'\")\n"
                            "    print(\"  config:\")\n"
                            "    print(\"    provider: deepseek-official\")\n"
                            "    print(\"    model: deepseek-flash\")\n"
                            "    sys.exit(0)\n"
                            "patches = [args[i + 1] for i, a in enumerate(args) if a == '--patch']\n"
                            "sys.stdin.read()\n"
                            "open(" + repr(str(seen)) + ", 'w').write(json.dumps({'patches': patches, 'exists': {p: os.path.exists(p) for p in patches}}))\n"
                            "open(" + repr(str(marker)) + ", 'w').write('dsh')\n"
                            "print(json.dumps({'type': 'session', 'sessionId': 'session-1', 'cwd': os.getcwd()}))\n"
                            "print(json.dumps({'type': 'final', 'sessionId': 'session-1', 'text': 'OK-DSH'}))\n")
        fake_dsh.chmod(0o755)
        config["engines"]["agy"] = [str(fake_agy)]
        config["engines"]["dsh"] = [str(fake_dsh)]
        config["engines"]["deepseek"] = [config["engines"]["claude"][0]]
        worker = core.find_agent(registry, "proj", "worker")
        dsh_worker = core.find_agent(registry, "proj", "dsh-worker")
        both_worker = core.find_agent(registry, "proj", "both-worker")
        agy_agent = core.Agent("proj", root, "agy-agent", root / ".ana/agents/worker/agent.md",
                               {"engine": "agy", "model": "agy-model"}, "work\n")
        dsh_agent = core.Agent("proj", root, "dsh-agent", root / ".ana/agents/worker/agent.md",
                               {"engine": "dsh", "model": "dsh-model"}, "work\n")
        claude_agent = core.Agent("proj", root, "claude-agent", root / ".ana/agents/worker/agent.md",
                                  {"engine": "claude", "model": "claude-opus-5-5"}, "work\n")
        deepseek_agent = core.Agent("proj", root, "deepseek-agent", root / ".ana/agents/worker/agent.md",
                                    {"engine": "deepseek", "model": "deepseek-flash"}, "work\n")
        # Earlier finished runs, so ask has a session to resume.
        for name, engine in (("worker", "agy"), ("dsh-worker", "dsh")):
            earlier = root / ".ana" / "runs" / f"20260101-000000-{name}"
            earlier.mkdir(parents=True)
            (earlier / "exit_code").write_text("0\n")
            (earlier / "meta.json").write_text(json.dumps(
                {"agent": name, "sessionId": f"old-{name}", "engine": engine, "exitCode": "0"}))
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            # The installed agy plugin hook carries the adapter path; dsh carries its patch template.
            check(core.guard_wiring_problem("agy") is None, "agy guard wiring not confirmed")
            check(core.guard_wiring_problem("dsh") is None, "dsh guard wiring not confirmed")
            data = json.loads(hooks.read_text())
            command = data["agent-guard"]["PreToolUse"][0]["hooks"][0]["command"]
            check(command == str(adapter), f"agy plugin hook does not carry the adapter: {command}")
            tampered = json.loads(hooks.read_text())
            tampered["agent-guard"]["PreToolUse"][0]["hooks"][0]["command"] = "/usr/bin/true"
            hooks.write_text(json.dumps(tampered))
            check(core.guard_wiring_problem("agy") is not None,
                  "tampered agy plugin hook (/usr/bin/true) was confirmed as wired")
            tampered["agent-guard"]["PreToolUse"][0]["hooks"][0]["command"] = str(adapter) + " extra"
            hooks.write_text(json.dumps(tampered))
            check(core.guard_wiring_problem("agy") is not None,
                  "agy plugin hook with extra arguments was confirmed as wired")
            tampered["agent-guard"]["PreToolUse"][0]["hooks"][0]["command"] = "sh -c true"
            hooks.write_text(json.dumps(tampered))
            check(core.guard_wiring_problem("agy") is not None,
                  "agy plugin hook wrapped in sh was confirmed as wired")
            hooks.write_text(json.dumps(data))
            check(core.guard_wiring_problem("agy") is None, "restored agy guard wiring not confirmed")

            # build_command for agy: own engine, a fallback choice, and resume as ask calls it.
            for name, ag, choice in (("own", agy_agent, ("agy", "agy-model")),
                                     ("fallback", claude_agent, ("agy", "agy-model"))):
                cmd = core.build_command(config, ag, "sid", tmp / f"run-{name}", choice=choice)
                check("--dangerously-skip-permissions" in cmd and "--print" in cmd,
                      f"agy {name} command lost its flags: {cmd}")
                check(core.guard_wiring_problem("agy") is None, f"agy {name} command has no guard wiring")
            resumed = core.launch_command(config, agy_agent, "sess-1", tmp / "resume-agy", resume=True,
                                           context=core.ASK_CONTEXT)
            check("--conversation" in resumed and resumed[resumed.index("--conversation") + 1] == "sess-1",
                  f"agy resume wrong: {resumed}")

            # build_command for dsh: own engine, a fallback choice, and resume as ask calls it.
            for name, ag, choice in (("own", dsh_agent, ("dsh", "dsh-model")),
                                     ("fallback", claude_agent, ("dsh", "dsh-model"))):
                cmd = core.build_command(config, ag, "sid", tmp / f"run-dsh-{name}", choice=choice)
                patches = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--patch"]
                check(any(p.endswith("agent-guard.yml") for p in patches),
                      f"dsh {name} command lost the guard patch: {cmd}")
                check("--permission-mode" in cmd and cmd[cmd.index("--permission-mode") + 1] == "danger-full-access"
                      and cmd[cmd.index("--approval-policy") + 1] == "never", f"dsh {name} permissions wrong: {cmd}")
            resumed = core.launch_command(config, dsh_agent, "sess-1", tmp / "resume-dsh", resume=True,
                                          context=core.ASK_CONTEXT)
            patches = [resumed[i + 1] for i, a in enumerate(resumed) if a == "--patch"]
            check(any(p.endswith("agent-guard.yml") for p in patches), f"dsh resume lost the guard patch: {resumed}")

            # Claude-family argv still carries exactly guard_rules(agent) as --disallowedTools.
            rules = core.guard_rules(claude_agent)
            for name, ag, choice in (("claude", claude_agent, ("claude", "claude-opus-5-5")),
                                      ("deepseek", deepseek_agent, ("deepseek", "deepseek-flash"))):
                cmd = core.build_command(config, ag, "sid", tmp / f"run-{name}", choice=choice)
                check("--disallowedTools" in cmd, f"{name} lost --disallowedTools: {cmd}")
                i = cmd.index("--disallowedTools")
                check(cmd[i + 1:i + 1 + len(rules)] == rules, f"{name} disallowedTools changed: {cmd[i:i + len(rules) + 2]}")
                if choice[0] == name and i + 1 + len(rules) < len(cmd):
                    check(cmd[i + 1 + len(rules)].startswith("--"), f"{name} rules not exact: {cmd[i:i + len(rules) + 3]}")

            # The dsh per-run patch is written before launch from the template under agent-layer/.
            state = core.empty_state()
            run = core.dispatch(config, state, dsh_worker, datetime.now(), "manual", dry_run=False,
                                choice=("dsh", None))
            run_dir = Path(run["runDir"])
            for _ in range(50):
                if (run_dir / "exit_code").is_file():
                    break
                time.sleep(0.1)
            data = json.loads(seen.read_text())
            patch_path = run_dir / "agent-guard.yml"
            check(str(patch_path) in data["patches"] and data["exists"].get(str(patch_path)) is True,
                  f"dsh guard patch was not written before launch: {data}")
            template = core.PLUGINS_DIR / "dsh" / "agent-guard.yml"
            expected = template.read_text().replace("__ADAPTER__", str(core.PLUGINS_DIR / "dsh" / "index.js"))
            check(patch_path.read_text() == expected, "dsh guard patch is not from the agent-layer source")

            # dsh ask writes the patch before launching too, and passes it on resume.
            marker.unlink(missing_ok=True)
            seen.unlink(missing_ok=True)
            code, answer, ask_dir = core.ask(config, dsh_worker, "why?", datetime.now() + timedelta(seconds=5))
            data = json.loads(seen.read_text())
            check(code == 0 and answer == "OK-DSH", f"dsh ask failed: {code} {answer}")
            ask_patch = ask_dir / "agent-guard.yml"
            check(str(ask_patch) in data["patches"] and data["exists"].get(str(ask_patch)) is True,
                  f"dsh ask wrote no guard patch before launch: {data}")

            # agent-guard refuses a run's edit or shell write to the installed agy wiring.
            guard_path = core.PLUGINS_DIR / "claude" / "hooks" / "agent-guard"
            guard_env = {**os.environ, "ANA_AGENT": "worker", "HOME": str(home), "ANA_ROOT": str(root)}
            for event in (
                {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": str(hooks)}, "cwd": str(root)},
                {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_input": {"command": f"echo x >> {hooks}"}, "cwd": str(root)},
            ):
                out = subprocess.run([sys.executable, str(guard_path)], input=json.dumps(event),
                                     capture_output=True, text=True, env=guard_env)
                got = json.loads(out.stdout) if out.stdout.strip() else {}
                check(got.get("hookSpecificOutput", {}).get("permissionDecision") == "deny",
                      f"agent-guard allowed wiring change {event['tool_name']}: {got}")
            payload = {"hookEventName": "PreToolUse", "cwd": str(root),
                       "toolCall": {"id": "c1", "name": "run_command",
                                    "args": {"CommandLine": f"echo x >> {hooks}"}}}
            out = subprocess.run([sys.executable, str(core.PLUGINS_DIR / "agy" / "agent-guard-agy")],
                                 input=json.dumps(payload), capture_output=True, text=True, env=guard_env)
            got = json.loads(out.stdout) if out.stdout.strip() else {}
            check(got.get("decision") == "deny", f"agy run_command allowed a wiring write: {got}")

            # choose_launch / diagnose_launch: wiring present picks the engine; missing skips it.
            now = at(0, "12:00")
            choice, reason = core.choose_launch(config, core.empty_state(), worker, {}, now)
            check(choice == ("agy", "agy-model"), f"agy with wiring was not picked: {choice} {reason}")
            choice, reason = core.choose_launch(config, core.empty_state(), dsh_worker, {}, now)
            check(choice == ("dsh", "dsh-model"), f"dsh with wiring was not picked: {choice} {reason}")

            os.environ["HOME"] = str(empty_home)
            choice, reason = core.choose_launch(config, core.empty_state(), worker, {}, now)
            check(choice == ("claude", "claude-opus-5-5") and "agy" in reason and "guard wiring" in reason,
                  f"agy without wiring did not fall back: {choice} {reason}")
            rows = core.diagnose_launch(config, core.empty_state(), worker, {}, now)
            check(rows[0]["pickable"] is False and rows[0]["reason"].startswith("agy/agy-model guard wiring missing:"),
                  f"diagnose_launch hid the missing agy wiring: {rows[0]}")
            os.environ["HOME"] = str(home)
            with patch.object(core, "PLUGINS_DIR", tmp / "missing-plugins"):
                choice, reason = core.choose_launch(config, core.empty_state(), dsh_worker, {}, now)
                check(choice == ("claude", "claude-opus-5-5") and "dsh" in reason and "guard wiring" in reason,
                      f"dsh without wiring did not fall back: {choice} {reason}")
                rows = core.diagnose_launch(config, core.empty_state(), dsh_worker, {}, now)
                check(rows[0]["pickable"] is False
                      and rows[0]["reason"].startswith("dsh/dsh-model guard wiring missing:"),
                      f"diagnose_launch hid the missing dsh wiring: {rows[0]}")
                os.environ["HOME"] = str(empty_home)
                choice, reason = core.choose_launch(config, core.empty_state(), both_worker, {}, now)
                check(choice is None and reason.count("guard wiring missing") == 2,
                      f"no wiring candidate did not skip every engine: {choice} {reason}")
                os.environ["HOME"] = str(home)

                # ask refuses a resume when wiring cannot be confirmed: no process, no new run folder.
                marker.unlink(missing_ok=True)
                for ag, engine in ((worker, "agy"), (dsh_worker, "dsh")):
                    runs = root / ".ana" / "runs"
                    before = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
                    try:
                        core.ask(config, ag, "why?", now)
                    except core.AutopilotError as err:
                        check(engine in err.message and "guard wiring" in err.message,
                              f"{engine} ask refusal message wrong: {err.message}")
                    else:
                        fail(f"{engine} ask did not refuse an unconfirmable guard")
                    after = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
                    check(after == before, f"{engine} ask created a run folder while refusing: {after - before}")
                check(not marker.exists(), "ask invoked the fake engine despite missing wiring")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home


# ---------- ana 0221: Tiago's answer to the change-review question ----------

APPROVAL_HEAD = "a1b2c3d" + "0" * 33


def approval_world(tmp: Path, answer: dict | None, *, head: str = APPROVAL_HEAD) -> tuple[Path, dict, Path, Path]:
    """A project with item 0150 waiting for Tiago's approval on question x-q1, its change file, and an
    inbox whose `get` returns `answer` for x-q1."""
    root, _registry, config = make_world(tmp, {})
    issues = root / ".ana" / "issues"
    answers = tmp / "answers.json"
    answers.write_text(json.dumps({"x-q1": answer} if answer else {}))
    inbox = tmp / "approval-inbox"
    inbox.write_text(f"""#!{sys.executable}
import json, sys
answers = json.load(open({str(answers)!r}))
if sys.argv[1] == "get":
    print(json.dumps(answers.get(sys.argv[2]) or {{"id": sys.argv[2], "answer": None}}))
else:
    print(json.dumps({{"entry": "x-other"}}))
""")
    inbox.chmod(0o755)
    config["inbox"] = [str(inbox)]
    config["engines"] = {}
    (issues / "0150-images.md").write_text(core.ana_items.dump({
        "id": "0150", "title": "Images", "state": "ready", "assignee": "human", "reviewVerdict": "pass",
        "handedBy": "reviewer", "branch": "tn/fix/0150-images", "reportInbox": "x-i1", "reportCommit": head,
        "approvalInbox": "x-q1", "approvalCommit": head,
    }, "\n# 0150 — Images\n\n## Work (2026-12-22)\n\nDone.\n\n## Log\n\n- 2026-12-22 — human — filed\n"))
    change = root / ".ana" / "changes" / "wt.md"
    core.ana_changes.write(change, {
        "id": "wt", "title": "Images", "items": ["0150"], "state": "open", "branch": "tn/fix/0150-images",
        "base": "main", "head": head, "commits": [], "files": [], "labels": [], "approvalInbox": "x-q1",
        "created": "2026-12-22T10:00:00", "updated": "2026-12-22T10:00:00",
    }, "\n# wt — Images\n\n## Description\n\nImages.\n\n## Log\n\n- 2026-12-22 10:00 — worker — created\n")
    return root, config, issues / "0150-images.md", change


def test_approval_answer_approve_ships_it() -> None:
    """E-4: Approve for the item's tested commit approves it as Tiago and marks the change approved."""
    for via in ("web", "chat"):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            root, config, path, change = approval_world(tmp, {
                "id": "x-q1", "state": "answered" if via == "web" else "delivered",
                "answer": {"value": "approve", "comment": None, "via": via, "comments": []},
                "change": {"head": APPROVAL_HEAD},
            })
            core.route_items(config, "proj", root)
            meta = core.ana_items.read(path)
            check((meta.get("state"), meta.get("assignee")) == ("ready", "shipper"), f"E-4 ({via}) not ready for the shipper: {meta}")
            check(meta.get("approved") == date.today().isoformat() and meta.get("approvedBy") == "human",
                  f"E-4 ({via}) approval: {meta}")
            cmeta, cbody = core.ana_changes.read(change)
            check(cmeta.get("state") == "approved", f"E-4 ({via}) change state: {cmeta.get('state')}")
            check("## Review comments" not in cbody, f"E-4 ({via}) an approval with no comments wrote a section")


def test_approval_answer_request_changes_goes_to_the_worker() -> None:
    """E-5: Request changes saves the note and line comments and sends the item to the worker."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, config, path, change = approval_world(tmp, {
            "id": "x-q1", "state": "answered",
            "answer": {"value": "revise", "comment": "two things", "via": "web", "comments": [
                {"path": "a.py", "side": "new", "start": 5, "end": 7, "commit": APPROVAL_HEAD, "text": "Name this better."},
                {"path": "b.md", "side": "old", "start": 1, "end": 1, "commit": APPROVAL_HEAD, "text": "Keep the old line."},
            ]},
            "change": {"head": APPROVAL_HEAD},
        })
        core.route_items(config, "proj", root)
        today = date.today().isoformat()
        cmeta, cbody = core.ana_changes.read(change)
        check(cmeta.get("state") == "changes-requested", f"E-5 change state: {cmeta.get('state')}")
        check(f"## Review comments ({today})" in cbody and "**Note:** two things" in cbody, f"E-5 section: {cbody}")
        check("- `a.py:5-7` (new side, at a1b2c3d): Name this better." in cbody, f"E-5 a.py comment: {cbody}")
        check("- `b.md:1-1` (old side, at a1b2c3d): Keep the old line." in cbody, f"E-5 b.md comment: {cbody}")
        check(cbody.index("## Review comments") < cbody.index("## Log"), "E-5 the section is not above the Log")
        meta, body = core.ana_items.parse(path.read_text())
        check((meta.get("state"), meta.get("assignee")) == ("ready", "worker"), f"E-5 not ready for the worker: {meta}")
        for key in ("reviewVerdict", "approved", "approvedBy", "approvalInbox"):
            check(key not in meta, f"E-5 {key} left on the item: {meta}")
        check(f"## Hand-back from Tiago ({today})" in body and "**Note:** two things" in body, f"E-5 hand-back: {body}")
        check(f"`## Review comments ({today})` section of {change}" in body, f"E-5 hand-back does not point to the change file: {body}")
        check(body.index("## Hand-back from Tiago") < body.index("## Log"), "E-5 hand-back below the Log")


def test_approval_for_an_older_commit_is_not_applied() -> None:
    """E-6: an approval for a commit the item no longer has is refused, and logged once."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, config, path, change = approval_world(tmp, {
            "id": "x-q1", "state": "answered",
            "answer": {"value": "approve", "comment": None, "via": "web", "comments": []},
            "change": {"head": "9f8e7d6" + "0" * 33},
        })
        core.route_items(config, "proj", root)
        core.route_items(config, "proj", root)
        meta, body = core.ana_items.parse(path.read_text())
        check("approvedBy" not in meta and (meta.get("state"), meta.get("assignee")) == ("ready", "human"),
              f"E-6 a stale approval was applied: {meta}")
        lines = [line for line in body.splitlines() if "was for 9f8e7d6, not the tested commit a1b2c3d" in line]
        check(len(lines) == 1, f"E-6 the item Log has {len(lines)} stale lines, not 1: {body}")
        _, cbody = core.ana_changes.read(change)
        check(cbody.count("was for 9f8e7d6") == 1, f"E-6 the change Log: {cbody}")
        check(core.ana_changes.read(change)[0].get("state") == "open", "E-6 the change left open")


def test_unanswered_approval_question_changes_nothing() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, config, path, change = approval_world(tmp, None)
        before, cbefore = path.read_bytes(), change.read_bytes()
        core.route_items(config, "proj", root)
        check(path.read_bytes() == before and change.read_bytes() == cbefore, "an unanswered question changed the item")


def main() -> None:
    test_guard_rules_cover_linked_worktrees()
    test_cron()
    test_trigger_schedule_aliases_load()
    test_intensity()
    test_tick_schedule_and_capacity()
    test_agent_schedule_display()
    test_project_cap_and_disabled()
    test_broken_agent()
    test_routes_by_assignee()
    test_item_trigger()
    test_dispatch_after_waiting()
    test_dispatch_after_with_offset()
    test_tick_survives_one_bad_item()
    test_ship_queue_is_ready_for_shipper()
    test_answer_restores_ship_queue()
    test_dispatch_after_clears_unchanged()
    test_dispatch_after_fires_once_when_due()
    test_deferred_taken_item_released_without_handoff()
    test_item_project_cap()
    test_fair_slots()
    test_item_retries()
    test_busy_claim_retries()
    test_preamble()
    test_child_repo_links()
    test_fallback_list()
    test_budget_answer()
    test_choose_launch()
    test_dispatch_uses_fallback()
    test_codex_fallback_pastes_boundaries()
    test_boundaries_sections_in_preambles()
    test_compass_in_preambles()
    test_compass_refreshed_before_a_claude_run()
    test_window_failure_tries_the_next_model()
    test_auth_failure_holds_the_pair()
    test_non_auth_failure_is_an_ordinary_retry()
    test_exhausted_mark()
    test_try_again_reset()
    test_antigravity_and_dsh_engines()
    test_agent_guard_wiring()
    test_cursor_codex_guard_wiring()
    test_cursor_engine()
    test_deepseek_engine()
    test_archive_agents_window()
    test_dispatch_and_reap()
    test_reap_ended_from_exit_mtime()
    test_worker_main_checkout_dirt()
    test_checkout_dirt_skips_ana_layer()
    test_main_checkout_dirt_without_a_write_is_a_note()
    test_codex_engine()
    test_edit_claude_folders_opt_in()
    test_claude_ignores_allowed_tools_frontmatter()
    test_dev_env_claims()
    test_live_check_guards()
    test_left_checkout_held_not_handed_on()
    test_reap_posts_to_inbox()
    test_assignment_and_hand_over()
    test_inbox_followup_dispatch()
    test_inbox_followup_launch_failure()
    test_answer_returns_item_to_asker()
    test_human_assignee_without_inbox_is_not_routed()
    test_answered_route_writes_no_human_reason()
    test_handoff_limit_writes_blocked_by()
    test_agent_templates()
    test_coordinator_template()
    test_agent_drift()
    test_agent_caught_up()
    test_agent_template_from_a_merge()
    test_agent_export()
    test_ask_resumes_latest_session()
    test_dispatch_log()
    test_subagents()
    test_claude_slash_skills()
    test_cursor_slash_skills()
    test_subagent_targets_follow_engines()
    test_install_rename()
    test_cli()
    test_run_list()
    test_run_list_engine_and_model()
    test_run_list_orders_by_end()
    test_run_list_pre_reap_exit_code()
    test_dispatch_log_names_items()
    test_take_records_the_issue()
    test_projects_counts_open_issues()
    test_nearest_ana_dir()
    test_project_set()
    test_agent_set()
    test_runs_look()
    test_engine_found_off_path()
    test_memory_notes_mistakes()
    test_issues_command()
    test_issue_tags()
    test_ana_command_path()
    test_ana_runs_command()
    test_ana_daemon_verbs()
    test_run_pin_issue()
    test_run_goal()
    test_diagnose_launch()
    test_dispatch_test_command()
    test_dispatch_test_catalog()
    test_dispatch_manual()
    test_dispatch_run_command()
    test_validate_command()
    test_validate_on_tick()
    test_unreadable_item_is_skipped_and_reported()
    test_item_candidate_routes_waiting_held_and_unreadable()
    test_item_candidate_reads_items_once_per_agent()
    test_dependency_gate()
    test_dependency_reasons_do_not_change_dispatch()
    test_plan_no_hold()
    test_daemon_stops_cleanly()
    test_run_saved_at_launch_and_orphans_adopted()
    test_state_writers_lose_nothing()
    test_state_lock_wait_notice()
    test_cli_write_during_tick_survives()
    test_tick_launch_under_lock()
    test_service_python()
    test_lever_helper()
    test_lever_helper_intensity()
    test_lever_helper_secret()
    test_run_env_dotenv()
    test_digest_needs_a_look_idempotency_and_retry()
    test_scheduled_digest_and_cli()
    test_drift_on_tick()
    test_handoff_limit_question_reasons()
    test_watchdog_quiet()
    test_cursor_and_agy_streams()
    test_cursor_and_agy_ask_from_legacy_result()
    test_watchdog_cursor_and_agy()
    test_watchdog_long()
    test_watchdog_repeat()
    test_watchdog_records_once_and_stops_nothing()
    test_approval_answer_approve_ships_it()
    test_approval_answer_request_changes_goes_to_the_worker()
    test_approval_for_an_older_commit_is_not_applied()
    test_unanswered_approval_question_changes_nothing()
    print("ok: autopilot")


if __name__ == "__main__":
    main()
