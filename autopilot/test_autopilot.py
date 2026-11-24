#!/usr/bin/env python3
"""Contract tests for the autopilot daemon. No model, no network: the engine is a fake script."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autopilot_core as core
from cron import Cron, CronError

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
    for bad in ("* * * *", "61 * * * *", "*/0 * * * *", "x * * * *"):
        try:
            Cron(bad)
        except CronError:
            continue
        fail(f"bad cron accepted: {bad!r}")


CONFIG = {
    "presets": {"off": {"maxAgents": 0}, "low": {"maxAgents": 0}, "medium": {"maxAgents": 1}, "high": {"maxAgents": 2}},
    "schedule": [
        {"days": "mon-fri", "from": "08:00", "to": "18:00", "intensity": "low"},
        {"days": "*", "from": "03:00", "to": "08:00", "intensity": "off"},
    ],
    "defaultIntensity": "high",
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


FAKE_ENGINE = f"""#!{sys.executable}
import json, sys
print(json.dumps({{"args": " ".join(sys.argv[1:]), "prompt": sys.stdin.read().strip()}}))
"""


def make_world(tmp: Path, agents: dict[str, dict], settings: dict | None = None) -> tuple[Path, Path, dict]:
    root = tmp / "proj"
    (root / ".ana" / "agents").mkdir(parents=True)
    (root / ".ana" / "issues").mkdir()
    (root / ".ana" / "settings.json").write_text(json.dumps(
        {"version": 1, "autopilot": settings if settings is not None else {"enabled": True, "maxAgents": 1}}))
    for name, meta in agents.items():
        prompt = meta.pop("_prompt", f"do the {name} job")
        (root / ".ana" / "agents" / f"{name}.md").write_text(core.ana_items.dump(meta, f"\n{prompt}\n"))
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
        })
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


def test_requires_ready_and_broken_agent() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {
            "worker": {"triggerSchedule": "*/20 * * * *", "requiresState": "ready"},
            "reviewer": {"triggerSchedule": "*/20 * * * *", "requiresState": "review", "requiresMissing": "reviewVerdict"},
            "broken": {"triggerSchedule": "nope"},
            "typo": {"triggerSchedule": "0 * * * *", "requiresState": "redy"},
        })
        state = core.empty_state()
        state["lastFired"] = {"proj/worker": at(-1, "20:00").isoformat(), "proj/reviewer": at(-1, "20:00").isoformat()}
        got = actions(core.tick(config, state, registry, at(-1, "21:00"), dry_run=True))
        check(got.get("proj/worker") == "skip", f"worker ran with no ready item: {got}")
        check(got.get("proj/broken") == "skip" and got.get("proj/typo") == "skip", f"broken agents not reported: {got}")
        issues = root / ".ana" / "issues"
        (issues / "0001-x.md").write_text(core.ana_items.dump({"id": "0001", "title": "x", "state": "ready"}, "\n"))
        (issues / "0002-y.md").write_text(core.ana_items.dump({"id": "0002", "title": "y", "state": "review", "reviewVerdict": "pass"}, "\n"))
        got = actions(core.tick(config, state, registry, at(-1, "21:20"), dry_run=True))
        check(got.get("proj/worker") == "fire", f"worker did not fire with a ready item: {got}")
        check(got.get("proj/reviewer") == "skip", f"reviewer fired on an already-reviewed item: {got}")
        (issues / "0002-y.md").write_text(core.ana_items.dump({"id": "0002", "title": "y", "state": "review"}, "\n"))
        got = actions(core.tick(config, state, registry, at(-1, "21:40"), dry_run=True))
        check(got.get("proj/reviewer") == "fire", f"reviewer did not fire on an unreviewed item: {got}")


def test_dispatch_and_reap() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, registry, config = make_world(tmp, {"project-manager": {
            "model": "sonnet", "allowedTools": "Read, Bash(git -C repo log:*)", "_prompt": "assess the backlog"}})
        agent = core.find_agent(registry, "proj", "project-manager")
        cmd = core.build_command(config, agent, "sid", tmp)
        start = cmd.index("--allowedTools")
        check(cmd[start + 1:start + 3] == ["Read", "Bash(git -C repo log:*)"], f"allowedTools split wrong: {cmd}")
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
        check("--model sonnet" in out["args"] and "--allowedTools Read Bash(git -C repo log:*)" in out["args"], f"agent options not passed: {out['args']}")
        check(str(run_dir) in out["args"], "run context does not name the run directory")
        finished = core.reap(state)
        check(len(finished) == 1 and state["running"] == [], "finished run not reaped")
        meta = json.loads((run_dir / "meta.json").read_text())
        check(meta["exitCode"] == "0" and meta["ended"] and meta["sessionId"] == run["sessionId"], f"meta not stamped: {meta}")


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


def main() -> None:
    test_cron()
    test_intensity()
    test_tick_schedule_and_capacity()
    test_project_cap_and_disabled()
    test_requires_ready_and_broken_agent()
    test_dispatch_and_reap()
    test_cli()
    print("ok: autopilot")


if __name__ == "__main__":
    main()
