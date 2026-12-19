#!/usr/bin/env python3
"""Where a coordinated item stands on its way to shipping, computed from facts already on disk (ana 0174).

A step is the agent whose turn the item is: worker, then reviewer, then Tiago's approval when the ship mode
needs it, then shipper. Nothing stores a step or an estimate: `progress` reads them off the item's state,
assignee, verdict and inbox entry, the runs on it, and how long recent runs of each agent took. Pure
functions over plain data, so `ana issue mine` gathers and the tests drive them; the daemon does not import
this module.
"""
from __future__ import annotations

import re
from datetime import datetime
from statistics import median
from typing import Callable

import ana_items

WORKER, REVIEWER, SHIPPER = "worker", "reviewer", "shipper"
APPROVAL, QUESTION, HUMAN_WAIT = "approval", "question", "human"
SESSION, BACKLOG, SPLIT = "session", "backlog", "split"
WAITS_ON_TIAGO = (APPROVAL, QUESTION, HUMAN_WAIT)
NOT_AN_AGENT = (*WAITS_ON_TIAGO, SESSION, BACKLOG, SPLIT)

USUAL_RUNS = 10  # the usual time is the median of an agent's newest finished runs, this many at most
USUAL_FROM = 3  # fewer finished runs than this and the usual time is unknown
# A run is stuck once it runs this many minutes longer than its agent's longest recent finished run, and
# never later than OVERRUN_CAP minutes. Measured on 2026-12-15 over ~1,400 finished runs in three projects:
# 0-7% of normal runs would have been flagged, and a hung run is flagged within about an hour at most.
# Twice the median flagged 11-12% of normal worker runs, whose times vary widely.
OVERRUN_MARGIN = 10
OVERRUN_CAP = 60

LOG_TIME_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) ")


def pipeline(needs_approval: bool) -> list[str]:
    """The steps a code item goes through, in order."""
    return [WORKER, REVIEWER, *([APPROVAL] if needs_approval else []), SHIPPER]


def needs_approval(meta: dict, project_ship_mode: str | None) -> bool:
    """Tiago approves after a pass unless both the project and the item ship without him."""
    return project_ship_mode != "ship" or meta.get("shipMode") == "human"


def step_of(meta: dict) -> str:
    """Whose turn the item is."""
    state = meta.get("state")
    if state == "backlog":
        return BACKLOG
    if state == "split":
        return SPLIT
    assignee = meta.get("assignee") or ""
    if assignee in ("", WORKER):
        return WORKER
    if assignee == "interactive-session":
        return SESSION
    if assignee == "human":
        if meta.get("inbox"):
            return QUESTION
        if meta.get("reviewVerdict") == "pass" and not meta.get("approvedBy"):
            return APPROVAL
        return HUMAN_WAIT
    return assignee


def steps_left(meta: dict, step: str, needs_human: bool) -> list[str]:
    """The steps after this one. A question returns to the agent that asked, and so does any other agent
    the item was handed to; with no such agent named, the whole way is still ahead."""
    way = pipeline(needs_human)
    if step in way:
        return way[way.index(step) + 1:]
    if step in (SESSION, SPLIT):
        return []
    if step == BACKLOG:
        return way
    back_to = meta.get("handedBy") or ""
    return way[way.index(back_to):] if back_to in way else way


def run_name_agent(name: str) -> str:
    """A run folder is `YYYYMMDD-HHMMSS-<agent>`."""
    return name[16:] if len(name) > 16 and name[15] == "-" else ""


def minutes_between(start: str | None, end: datetime) -> int | None:
    try:
        began = datetime.fromisoformat(start) if start else None
    except ValueError:
        return None
    if began is None:
        return None
    return max(int((end - began).total_seconds() // 60), 0)


def usual_minutes(durations: list[float]) -> int | None:
    """The median of the newest finished runs (newest first), or None with too few of them."""
    newest = durations[:USUAL_RUNS]
    return round(median(newest)) if len(newest) >= USUAL_FROM else None


def run_duration(run: dict) -> float | None:
    try:
        began, ended = datetime.fromisoformat(run["started"]), datetime.fromisoformat(run["ended"])
    except (KeyError, TypeError, ValueError):
        return None
    return max((ended - began).total_seconds() / 60, 0.0)


def longest_minutes(durations: list[float]) -> int | None:
    """The longest of the newest finished runs (newest first), or None with too few of them."""
    newest = durations[:USUAL_RUNS]
    return round(max(newest)) if len(newest) >= USUAL_FROM else None


def durations_by_agent(finished: list[dict]) -> dict[str, list[float]]:
    """Each agent's finished-run minutes, newest first (outcome `finished` only)."""
    durations: dict[str, list[float]] = {}
    for run in finished:
        if run.get("outcome") != "finished":
            continue
        minutes = run_duration(run)
        if minutes is not None:
            durations.setdefault(run.get("agent") or "", []).append(minutes)
    return durations


def usual_by_agent(finished: list[dict]) -> dict[str, int | None]:
    """Each agent's usual minutes: the median of its newest finished runs."""
    return {agent: usual_minutes(values) for agent, values in durations_by_agent(finished).items()}


def longest_by_agent(finished: list[dict]) -> dict[str, int | None]:
    """Each agent's longest newest finished run, in minutes."""
    return {agent: longest_minutes(values) for agent, values in durations_by_agent(finished).items()}


def stuck_after(longest: int | None) -> int:
    """The minutes after which a run is stuck: its agent's longest recent run plus the margin, capped."""
    return OVERRUN_CAP if longest is None else min(longest + OVERRUN_MARGIN, OVERRUN_CAP)


def on_item(run: dict, item_id: str, agent: str | None = None) -> bool:
    """The run took the item, or was started for it as the agent whose step it is."""
    if item_id in (run.get("taken") or []):
        return True
    return item_id in (run.get("items") or []) and agent is not None and run.get("agent") == agent


def last_log_time(last_log: str) -> datetime | None:
    """The time of a `- YYYY-MM-DD HH:MM — who — what` line; None for a date-only or missing line."""
    match = LOG_TIME_RE.match(last_log or "")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def progress(meta: dict, last_log: str, running: list[dict], finished: list[dict], usual: dict[str, int | None],
             project_ship_mode: str | None, now: datetime, longest: dict[str, int | None] | None = None) -> dict:
    """Where the item stands: its step, the run on it, what is left, and whether it looks stuck.

    `running` and `finished` are this project's runs (`finished` newest first), each with `agent`, `name`,
    `started`, `ended`, `outcome`, `items` and `taken`. `usual` and `longest` are each agent's median and
    longest recent finished run, in minutes; an agent missing from `longest` is held to the cap alone."""
    item_id = str(meta.get("id") or "")
    step = step_of(meta)
    agent = None if step in NOT_AN_AGENT else step
    left = steps_left(meta, step, needs_approval(meta, project_ship_mode))
    run = next((r for r in running if on_item(r, item_id, agent)), None)
    run_info = None
    if run is not None:
        run_agent = run.get("agent") or ""
        run_info = {"name": run.get("name"), "agent": run_agent, "started": run.get("started"),
                    "minutes": minutes_between(run.get("started"), now), "usualMinutes": usual.get(run_agent),
                    "longestMinutes": (longest or {}).get(run_agent),
                    "stuckAfterMinutes": stuck_after((longest or {}).get(run_agent))}
    deferred = ana_items.dispatch_after_local(meta.get("dispatchAfter"))
    deferred_until = deferred.isoformat(timespec="minutes") if deferred is not None and deferred > now else None
    idle = None
    if run is None:
        logged = last_log_time(last_log)
        idle = max(int((now - logged).total_seconds() // 60), 0) if logged else None

    minutes_left: int | None = None
    if step not in (SESSION, SPLIT):
        total = 0
        known = True
        if agent is not None:
            mine = usual.get(agent)
            if mine is None:
                known = False
            elif run_info is not None and run_info["agent"] == agent and run_info["minutes"] is not None:
                total += max(mine - run_info["minutes"], 0)
            else:
                total += mine
        for later in left:
            if later in WAITS_ON_TIAGO:
                continue
            later_usual = usual.get(later)
            if later_usual is None:
                known = False
                break
            total += later_usual
        minutes_left = total if known else None

    stuck = None
    if run_info is not None:
        took, limit, longest_run = run_info["minutes"], run_info["stuckAfterMinutes"], run_info["longestMinutes"]
        if took is not None and took > limit:
            if limit < OVERRUN_CAP and longest_run is not None:
                stuck = f"{run_info['agent']} running {took}m; its longest recent run took {longest_run}m"
            else:
                stuck = f"{run_info['agent']} running {took}m, past the {OVERRUN_CAP}m limit"
    elif agent is not None and deferred_until is None:
        last = next((r for r in finished if r.get("agent") == agent and on_item(r, item_id, agent)), None)
        if last is not None and last.get("outcome") in ("failed", "lost"):
            ended = "was lost" if last.get("outcome") == "lost" else "failed"
            stuck = f"the last {agent} run on it ({last.get('name')}) {ended}, and none is running"

    return {"step": step, "run": run_info, "idleMinutes": idle, "deferredUntil": deferred_until, "stepsLeft": left,
            "minutesLeft": minutes_left, "waitsOnYou": step in WAITS_ON_TIAGO, "stuck": stuck}


def in_flight(prog: dict) -> bool:
    """An agent has the item, or a run is still on it."""
    return prog.get("run") is not None or prog.get("step") not in NOT_AN_AGENT


def describe(prog: dict) -> str:
    """One line for `ana issue mine`'s text output."""
    step, run = prog.get("step"), prog.get("run")
    parts = []
    if prog.get("stuck"):
        parts.append(f"STUCK: {prog['stuck']}")
    if prog.get("waitsOnYou"):
        parts.append({APPROVAL: "waits on you: approval", QUESTION: "waits on you: a question"}.get(str(step), "waits on you"))
    elif step == SESSION:
        parts.append("held by a session")
    elif step == SPLIT:
        parts.append("split: its parts carry the work")
    elif step == BACKLOG:
        parts.append("backlog: not handed off")
    if run is not None and (run["agent"] == step or step in NOT_AN_AGENT):
        usual = f", usually {run['usualMinutes']}m" if run.get("usualMinutes") is not None else ""
        parts.append(f"{run['agent']} running {run['minutes']}m{usual}")
    elif run is not None:  # the item moved on while the run that moved it is still ending
        parts.append(f"{step} next; the {run['agent']} run is still ending ({run['minutes']}m)")
    elif step not in NOT_AN_AGENT and prog.get("deferredUntil"):
        parts.append(f"{step}: deferred until {prog['deferredUntil'].replace('T', ' ')}")
    elif step not in NOT_AN_AGENT:
        idle = f", idle {prog['idleMinutes']}m" if prog.get("idleMinutes") is not None else ""
        parts.append(f"{step}: no run yet{idle}")
    if prog.get("stepsLeft"):
        parts.append(("ahead: " if step == BACKLOG else "then ") + ", ".join(prog["stepsLeft"]))
    elif step not in (SESSION, SPLIT, BACKLOG) and not prog.get("waitsOnYou"):
        parts.append("last step")
    if prog.get("minutesLeft") is not None:
        parts.append(f"~{prog['minutesLeft']}m of agent time left")
    return " · ".join(parts)


def change_key(rows: list[dict]) -> list:
    """What counts as a change for the poll: minutes passing do not, a step, run, stuck or inbox change does."""
    return sorted(
        (str(r.get("id")), r["progress"].get("step"), (r["progress"].get("run") or {}).get("name"),
         bool(r["progress"].get("stuck")), r.get("inbox") or "")
        for r in rows
    )


def poll(snapshot: Callable[[], list[dict]], emit: Callable[[str, list[dict]], None], sleep: Callable[[float], None],
         clock: Callable[[], float], interval: float, beat: float, rounds: int | None = None) -> None:
    """Emit the rows at once ("start"), on each change ("change"), and every `beat` seconds without one
    ("beat"). Stop once no row is in flight, after emitting the rows that show it."""
    last_key = None
    last_emit = 0.0
    done = 0
    while True:
        rows = snapshot()
        key = change_key(rows)
        moment = clock()
        reason = None
        if last_key is None:
            reason = "start"
        elif key != last_key:
            reason = "change"
        elif moment - last_emit >= beat:
            reason = "beat"
        if reason:
            emit(reason, rows)
            last_emit, last_key = moment, key
        if not any(in_flight(r["progress"]) for r in rows):
            return
        done += 1
        if rounds is not None and done >= rounds:
            return
        sleep(interval)
