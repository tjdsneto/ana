"""The autopilot daemon's logic: intensity, agent files, due checks, dispatch, run records.

No model runs here. Every judgment happens in an agent this launches.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGINS_DIR = HERE.parent / "agent-layer" / "plugins"
sys.path.insert(0, str(HERE.parent / "agent-layer" / "scripts"))
import ana_items  # noqa: E402
import ana_changes  # noqa: E402
import ana_registry  # noqa: E402
import harnesses  # noqa: E402
from cron import Cron, CronError, expand_schedule  # noqa: E402

# These ship inside the plugin so its hook can import them from the installed cache.
sys.path.insert(0, str(HERE.parent / "agent-layer" / "plugins" / "claude" / "hooks"))
import ana_guard_list  # noqa: E402
from ana_worktrees import LEGACY_WORKTREES, project_checkouts  # noqa: E402

INTENSITIES = ("off", "low", "medium", "high")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class AutopilotError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ---------- config and state ----------

def load_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as err:
        raise AutopilotError(f"invalid JSON: {path}: {err}") from err


def save_json(path: Path, data: dict) -> None:
    """Write `data` whole: through a temporary file of this save's own in the same folder, moved into place
    with an atomic replace. A reader sees the old file or the new one, never half of one, and two processes
    saving the same path at the same moment do not trip over each other's temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
    # O_EXCL on a unique name; mode 0o666 under the umask, so the file keeps the permissions write_text gave it.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def empty_state() -> dict:
    return {"override": None, "lastFired": {}, "running": []}


# How long a writer waits for the state lock before it says it is waiting.
STATE_LOCK_NOTICE_SECONDS = 1.0
# State files whose lock this process holds now, so a nested update_state fails instead of deadlocking.
_HELD_STATE_LOCKS: set[str] = set()


def state_lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


@contextlib.contextmanager
def update_state(path: Path):
    """Serialize a read-modify-write of a state file across processes (the daemon and every CLI writer).

    Takes `fcntl.flock(LOCK_EX)` on the sibling `<path>.lock` (created when missing), reads the state fresh
    from `path` (`empty_state()` when missing) and yields it. A clean exit saves it with `save_json`, then
    releases the lock; a block that raises saves nothing, releases the lock and re-raises. A writer that
    waits longer than a second prints one line to stderr and keeps waiting: there is no timeout, because a
    CLI writer such as `ana run` has already launched its agent when it saves.

    The lock lives on an open file description: the kernel releases it when the process exits, however it
    exits. The descriptor is not inheritable, so an agent the block launches does not keep the lock."""
    path = Path(path)
    key = str(path.resolve())
    if key in _HELD_STATE_LOCKS:
        raise AutopilotError(f"update_state({path}) is already held by this process")
    lock_path = state_lock_path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        _acquire_state_lock(fd, lock_path)
        _HELD_STATE_LOCKS.add(key)
        try:
            state = load_json(path, empty_state())
            yield state
            save_json(path, state)
        finally:
            _HELD_STATE_LOCKS.discard(key)
    finally:
        os.close(fd)  # closing the only descriptor on it releases the flock


def _acquire_state_lock(fd: int, lock_path: Path) -> None:
    deadline = time.monotonic() + STATE_LOCK_NOTICE_SECONDS
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    print(f"waiting for {lock_path}: another autopilot process holds it", file=sys.stderr, flush=True)
    fcntl.flock(fd, fcntl.LOCK_EX)


# ---------- intensity ----------

def _days(spec: str) -> set[int]:
    if spec.strip() == "*":
        return set(range(7))
    days: set[int] = set()
    for part in spec.lower().split(","):
        a, _, b = part.strip().partition("-")
        if a not in DAY_NAMES or (b and b not in DAY_NAMES):
            raise AutopilotError(f"bad days {spec!r}")
        start, end = DAY_NAMES.index(a), DAY_NAMES.index(b or a)
        days.update(range(start, end + 1) if start <= end else [*range(start, 7), *range(0, end + 1)])
    return days


def _minutes(hhmm: str) -> int:
    match = re.fullmatch(r"(\d{2}):(\d{2})", hhmm)
    if not match:
        raise AutopilotError(f"bad time {hhmm!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def scheduled_intensity(config: dict, now: datetime) -> tuple[str, str]:
    """First matching schedule rule wins. A window may wrap past midnight."""
    minute = now.hour * 60 + now.minute
    for rule in config.get("schedule", []):
        start, end = _minutes(rule["from"]), _minutes(rule["to"])
        if start <= end:
            inside, day = start <= minute < end, now.weekday()
        else:
            inside = minute >= start or minute < end
            day = now.weekday() if minute >= start else (now.weekday() - 1) % 7
        if inside and day in _days(rule["days"]):
            return rule["intensity"], f"schedule {rule['days']} {rule['from']}-{rule['to']}"
    return config.get("defaultIntensity", "off"), "schedule default"


def next_schedule_change(config: dict, now: datetime, horizon: timedelta = timedelta(days=8)) -> tuple[datetime, str] | None:
    """The first minute after `now` at which the scheduled level differs from the one now, and that level.

    The scheduled level can only change on a minute some rule starts or ends at, so only those minutes are
    checked, in order. None when it does not change within `horizon`.
    """
    current, _ = scheduled_intensity(config, now)
    marks = sorted({_minutes(rule[key]) for rule in config.get("schedule", []) for key in ("from", "to")})
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in range(horizon.days + 2):
        for minute in marks:
            at = midnight + timedelta(days=day, minutes=minute)
            if at <= now:
                continue
            if at - now > horizon:
                return None
            level, _ = scheduled_intensity(config, at)
            if level != current:
                return at, level
    return None


def current_intensity(config: dict, state: dict, now: datetime) -> tuple[str, str]:
    override = state.get("override")
    if override:
        until = override.get("until")
        if until is None or datetime.fromisoformat(until) > now:
            return override["intensity"], f"manual until {until}" if until else "manual"
    return scheduled_intensity(config, now)


def max_agents(config: dict, intensity: str) -> int:
    return int(config.get("presets", {}).get(intensity, {}).get("maxAgents", 0))


def intensity_now(config: dict, state: dict, now: datetime) -> dict | None:
    """The level now, why, and its agent slots, as `ana status` prints them: for `ana runs`.

    `levels` gives every preset's slots, so a level picker can say what each one allows.
    None when the config cannot say, so a bad schedule leaves the level unknown instead of breaking the run list.
    """
    try:
        level, why = current_intensity(config, state, now)
        levels = {name: max_agents(config, name) for name in config.get("presets", {})}
        return {"level": level, "reason": why, "slots": max_agents(config, level), "levels": levels}
    except (AutopilotError, KeyError, TypeError, ValueError):
        return None


# ---------- projects and agents ----------

@dataclass
class Agent:
    project: str
    root: Path
    name: str
    path: Path
    meta: dict
    prompt: str
    cron: Cron | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.project}/{self.name}"

    def flag(self, name: str) -> bool:
        return str(self.meta.get(name, "")).lower() in ("true", "yes", "1")


def project_settings(root: Path) -> dict:
    data = load_json(root / ".ana" / "settings.json", {})
    auto = data.get("autopilot")
    return auto if isinstance(auto, dict) else {}


def handoff_section(root: Path) -> str:
    """How work reaches the reviewer in this project, from `reviewMode` in its `.ana/settings.json`."""
    value = load_json(root / ".ana" / "settings.json", {}).get("reviewMode")
    if ana_items.effective_review_mode(value) == "pull-request":
        text = ("This project hands work in as a pull request (`reviewMode` is `pull-request` in `.ana/settings.json`). "
                "The worker opens it and names it in the item, and that pull request is the handoff: the reviewer "
                "reviews it.")
    else:
        text = ("This project hands work in through the item (`reviewMode` in `.ana/settings.json` is `issue`, or "
                "missing, which means `issue`). The handoff is the report in the item, `## Work`, with its branch, and "
                "the reviewer reviews that. No pull request is opened for it, even when the repository has a GitHub "
                "remote.")
    problem = ana_items.review_mode_problem(value)
    if problem:
        text += f" The setting is wrong ({problem}): say so in your report."
    return text + " Either way the verdict is written back into the item."


def registry_projects(registry: Path) -> list[tuple[str, Path]]:
    data = ana_registry.load(registry)
    return [(entry["name"], Path(entry["path"])) for entry in data["projects"]]


# Every key an agent file may carry. A key outside this set is reported rather than ignored: an agent
# written for a newer daemon (say, a gate this one does not know) must not run with the gate dropped.
# `allowedTools` and `waitsForDependencies` are retired and ignored (kept so older agent files parse).
AGENT_KEYS = {
    "name", "description", "enabled", "essential", "engine", "model", "fallbacks", "allowedTools", "editClaudeFolders",
    "devEnv", "mayMerge", "triggerSchedule", "triggerAssigned", "takesUnassigned", "waitsForDependencies", "retries",
}

# The routing keys from before the ready + assignee model (0052), no longer read (0058). An agent file that
# still has one is held with a problem that says what replaces it, rather than run with its routing dropped.
REMOVED_KEYS = ("triggerState", "requiresState", "requiresFields", "requiresMissing")


def agent_file(root: Path, name: str) -> Path:
    """Where an agent lives: its own folder, which also holds its skill and what it keeps."""
    return root / ".ana" / "agents" / name / "agent.md"


def load_agents(project: str, root: Path) -> list[Agent]:
    agents_dir = root / ".ana" / "agents"
    agents = []
    # Older layouts are reported, so a file left in one is never silently ignored.
    for path in sorted(agents_dir.glob("*.md")):
        agents.append(Agent(project, root, path.stem, path, {}, "", problems=[f"move it to .ana/agents/{path.stem}/agent.md"]))
    for path in sorted(p for p in agents_dir.glob("*/*.md") if p.stem == p.parent.name and not (p.parent / "agent.md").exists()):
        agents.append(Agent(project, root, path.stem, path, {}, "", problems=["rename it to agent.md"]))
    for path in sorted(agents_dir.glob("*/agent.md")):
        name = path.parent.name
        try:
            meta, body = ana_items.parse(path.read_text())
        except (OSError, ana_items.ItemError) as err:
            agents.append(Agent(project, root, name, path, {}, "", problems=[str(err)]))
            continue
        agent = Agent(project, root, name, path, meta, body.strip())
        removed = [key for key in REMOVED_KEYS if key in meta]
        if removed:
            agent.problems.append(f"{', '.join(removed)}: routing from before the ready + assignee model, no longer read; "
                                  "use triggerAssigned: true (with takesUnassigned: true on the worker)")
        unknown = sorted(set(meta) - AGENT_KEYS - set(REMOVED_KEYS))
        if unknown:
            agent.problems.append(f"unknown {'key' if len(unknown) == 1 else 'keys'} {', '.join(unknown)}; the daemon may be older than this file")
        if meta.get("name") and meta["name"] != name:
            agent.problems.append(f"name {meta['name']!r} does not match its folder {name!r}")
        if meta.get("triggerSchedule"):
            try:
                agent.cron = Cron(expand_schedule(meta["triggerSchedule"]))
            except CronError as err:
                agent.problems.append(f"triggerSchedule: {err.message}")
        for entry in _fields(meta.get("fallbacks")):
            engine, slash, model = entry.partition("/")
            if not slash or not engine or not model:
                agent.problems.append(f"fallbacks entry {entry!r} is not engine/model")
                continue
            if normalize_engine(engine) not in harnesses.all_engine_names():
                agent.problems.append(f"fallbacks entry {entry!r} names an engine outside the harness registry")
        if not agent.prompt:
            agent.problems.append("empty prompt")
        if normalize_engine(meta.get("engine")) not in harnesses.all_engine_names():
            agent.problems.append(f"engine {meta.get('engine')!r} is outside the harness registry")
        agents.append(agent)
    return agents


def _fields(spec: str | None) -> list[str]:
    return [f.strip() for f in (spec or "").split(",") if f.strip()]


# Engines that run Claude Code: a session id we choose, the allow-list, the preamble as a system prompt, and
# the boundaries from the project's rules file. `deepseek` is `claude-deepseek`, Claude Code on DeepSeek's API.
CLAUDE_FAMILY = frozenset({"claude", "deepseek"})

# Another name for the same harness, so an agent file may say `antigravity` or `deepseek-harness`.
ENGINE_ALIASES = {"antigravity": "agy", "deepseek-harness": "dsh"}


def normalize_engine(name: str | None) -> str:
    key = (name or "claude").strip().lower()
    return ENGINE_ALIASES.get(key, key)


_DSH_ROUTE: dict = {}


def dsh_route(config: dict) -> dict:
    """The headless profile's default route ({provider, model}), read once from `dsh --dump-config`.

    DeepSeek Harness pins a model per session; a run overrides the profile's `agent-default-model` entry
    with a patch, and that entry requires a provider as well as a model. The provider is whatever the
    profile routes by default, so an agent names only the model.
    """
    import subprocess

    if _DSH_ROUTE:
        return _DSH_ROUTE
    base = [str(part) for part in config.get("engines", {}).get("dsh") or ["dsh"]]
    binary = resolve_tool(base[0])
    try:
        out = subprocess.run([binary, "--profile", "headless", "--dump-config"],
                             capture_output=True, text=True, timeout=60)
        lines = out.stdout.splitlines() if out.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        lines = []
    provider = model = None
    for i, line in enumerate(lines):
        if line.strip() != "- id: agent-default-model":
            continue
        for row in lines[i + 1:]:
            if row.startswith("- id:") or row.startswith("# =="):
                break
            key, _, value = row.strip().partition(":")
            if key == "provider" and value.strip():
                provider = value.strip()
            elif key == "model" and value.strip():
                model = value.strip()
        break
    if current := {"provider": provider, "model": model} if provider else {}:
        _DSH_ROUTE.update(current)
        return _DSH_ROUTE
    raise AutopilotError("dsh: could not read the headless profile's agent-default-model provider from `dsh --dump-config`")


def agent_candidates(agent: Agent) -> list[tuple[str, str | None]]:
    """Primary (engine, model), then each fallback. A repeated pair is dropped. Model may be None."""
    engine = normalize_engine(agent.meta.get("engine"))
    primary = (engine, agent.meta.get("model") or None)
    seen = {primary}
    out = [primary]
    for entry in _fields(agent.meta.get("fallbacks")):
        eng, slash, model = entry.partition("/")
        if not slash or not eng or not model:
            continue
        pair = (normalize_engine(eng), model)
        if pair in seen:
            continue
        seen.add(pair)
        out.append(pair)
    return out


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


def _pair_key(engine: str, model: str | None) -> str:
    return f"{engine}/{model or ''}"


def choose_launch(config: dict, state: dict, agent: Agent, settings: dict, now: datetime
                  ) -> tuple[tuple[str, str | None] | None, str]:
    """The first candidate the budget tool allows, and a reason naming every skip."""
    allowed = settings.get("engines")
    enabled = harnesses.engines()
    notes: list[str] = []
    for engine, model in agent_candidates(agent):
        key = _pair_key(engine, model)
        if engine not in enabled:
            notes.append(f"{key} engine not enabled")
            continue
        if engine not in config.get("engines", {}):
            notes.append(f"{key} engine not configured")
            continue
        if allowed and engine not in allowed:
            notes.append(f"{key} engine not allowed")
            continue
        if problem := guard_wiring_problem(engine):
            notes.append(f"{key} guard wiring missing: {problem}")
            continue
        answer, _reset = budget_answer(config, engine, model)
        mark = state.get("exhausted", {}).get(agent.key, {}).get(key)
        if mark:
            if answer == "unavailable":
                mark["sawUnavailable"] = True
            until = datetime.fromisoformat(mark["until"])
            # A passed clock is not a budget read. Only `available` lifts a model that already
            # hit its window, and only once the hold is over or the tool has seen it unavailable.
            cleared = answer == "available" and (now >= until or mark.get("sawUnavailable"))
            if cleared:
                state["exhausted"][agent.key].pop(key, None)
            else:
                if now >= until:
                    notes.append(f"{key} waiting on availability ({answer})")
                else:
                    notes.append(f"{key} out until {mark['until']}")
                continue
        if answer == "unavailable":
            notes.append(f"{key} unavailable")
            continue
        why = ", ".join(notes)
        return (engine, model), (f"{key} ({why})" if why else key)
    return None, "; ".join(notes) if notes else "no model"


def diagnose_launch(config: dict, state: dict, agent: Agent, settings: dict, now: datetime) -> list[dict]:
    """Read-only dispatch walk: every candidate in order, its resolved binary, the command the
    daemon would build, and why each candidate is picked or skipped. Mirrors `choose_launch`
    (same per-candidate rules and reason strings) but never mutates the daemon's state, its
    cooldowns, items or agent definitions; a throwaway copy holds the walk."""
    import copy

    snapshot = copy.deepcopy(state)
    allowed = settings.get("engines")
    enabled = harnesses.engines()
    rows: list[dict] = []
    for engine, model in agent_candidates(agent):
        key = _pair_key(engine, model)
        base = config.get("engines", {}).get(engine) or []
        resolved = resolve_tool(base[0]) if base else None
        row = {"engine": engine, "model": model, "key": key, "resolved": resolved,
               "pickable": False, "reason": ""}
        if engine not in enabled:
            row["reason"] = f"{key} engine not enabled"
        elif engine not in config.get("engines", {}):
            row["reason"] = f"{key} engine not configured"
        elif allowed and engine not in allowed:
            row["reason"] = f"{key} engine not allowed"
        elif (problem := guard_wiring_problem(engine)):
            row["reason"] = f"{key} guard wiring missing: {problem}"
        else:
            answer, _reset = budget_answer(config, engine, model)
            mark = snapshot.get("exhausted", {}).get(agent.key, {}).get(key)
            if mark:
                until = datetime.fromisoformat(mark["until"])
                cleared = answer == "available" and (now >= until or mark.get("sawUnavailable"))
                if cleared:
                    row["pickable"] = True
                elif now >= until:
                    row["reason"] = f"{key} waiting on availability ({answer})"
                else:
                    row["reason"] = f"{key} out until {mark['until']}"
            elif answer == "unavailable":
                row["reason"] = f"{key} unavailable"
            else:
                row["pickable"] = True
        if row["pickable"]:
            run_dir = agent.root / ".ana" / "tmp" / "dispatch-test"
            row["command"] = build_command(config, agent, str(uuid.uuid4()), run_dir, items=None,
                                           choice=(engine, model))
        rows.append(row)
    return rows


def _dispatch_after_time(meta: dict) -> datetime | None:
    """`dispatchAfter` as naive local time; an offset is converted, not dropped (ana_items.dispatch_after_local)."""
    return ana_items.dispatch_after_local(meta.get("dispatchAfter"))


def dispatch_deferred(meta: dict, now: datetime | None = None) -> bool:
    """True when dispatchAfter is a future time — item must not wait yet."""
    when = _dispatch_after_time(meta)
    if when is None:
        return False
    now = now or datetime.now()
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    return when > now


def waiting_items(root: Path, agent: str, assigned_only: bool = True, now: datetime | None = None,
                  readable: list[tuple[Path, dict[str, str]]] | None = None) -> list[Path]:
    """The ready items waiting for `agent`: assigned to it, and unless `assigned_only` the unassigned ones too.
    An item held back by `dispatchAfter` is left out until then. A caller that already read the folder
    passes its `readable` snapshot to avoid reading every item file again."""
    issues = root / ".ana" / "issues"
    if readable is None:
        if not issues.is_dir():
            return []
        readable, _ = ana_items.readable_items(issues)  # an unreadable file is reported, not routed (report_unreadable_items)
    accepted = (agent,) if assigned_only else (None, "", agent)
    return [
        path for path, meta in readable
        if meta["state"] == "ready" and meta.get("assignee") in accepted and not dispatch_deferred(meta, now)
    ]


def dependency_held(root: Path, paths: list[Path], *, past_review: bool = False,
                    readable: list[tuple[Path, dict[str, str]]] | None = None) -> dict[Path, str]:
    """The items among `paths` whose `dependsOn` is not complete yet, each with the reason for the log.
    A caller that already read the folder passes its `readable` snapshot to avoid reading it again."""
    if readable is None:
        readable, _ = ana_items.readable_items(root / ".ana" / "issues")
    by_id = {meta["id"]: meta for _, meta in readable}
    metas = dict(readable)
    held = {}
    for path in paths:
        meta = metas.get(path)
        deps = ana_items.unshipped_dependencies(meta, by_id, past_review=past_review) if meta else []
        if deps:
            held[path] = ana_items.dependency_reason(meta["id"], deps)
    return held


def agent_waiting(agent: "Agent", now: datetime | None = None, held: dict | None = None,
                  readable: list[tuple[Path, dict[str, str]]] | None = None) -> list[Path]:
    """The items an item-triggered agent is started for: the ready ones assigned to it, and with
    `takesUnassigned` the unassigned ones too. No agent is started for an item assigned to `human` or
    `interactive-session`. An item whose `dependsOn` is not complete is left out until it is: for the
    shipper (`shipper` or `mayMerge`), every dependency must be closed as completed; for every other
    agent, every dependency must have passed review (`reviewVerdict: pass`) or closed as completed. The
    daemon holds that wait with no agent key needed, and adds those left out to `held` with the reason.
    Passing `readable` (an `ana_items.readable_items` snapshot) reuses it for both checks."""
    waiting = waiting_items(agent.root, agent.name, assigned_only=not agent.flag("takesUnassigned"), now=now,
                            readable=readable)
    past_review = agent.name != ana_items.SHIPPER and not agent.flag("mayMerge")
    blocked = dependency_held(agent.root, waiting, past_review=past_review, readable=readable)
    if held is not None:
        held.update(blocked)
    return [path for path in waiting if path not in blocked]


def item_id(path: Path) -> str:
    return path.name.split("-", 1)[0]


def items_fingerprint(paths: list[Path]) -> str:
    """Changes when an item joins or leaves the set, or any of their files is edited."""
    digest = hashlib.sha1()
    for path in sorted(paths):
        digest.update(path.name.encode() + b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            pass
        digest.update(b"\0")
    return digest.hexdigest()


def pinned_items(agent: Agent, issue_id: str, now: datetime | None = None) -> list[str]:
    """Resolve `ana run --issue`: the id must be one this agent would normally wait on.

    Returns a singleton list for dispatch / meta / the preamble. Refuses when the agent is not
    item-triggered, the file is missing, or the item fails the same state / assignee / dispatchAfter
    checks as a normal fire.
    """
    issues = agent.root / ".ana" / "issues"
    try:
        path = ana_items.find(issues, issue_id)
    except ana_items.ItemError as err:
        raise AutopilotError(err.message) from err
    meta = ana_items.read(path)
    iid = item_id(path)
    if not agent.flag("triggerAssigned"):
        raise AutopilotError(f"{agent.key} is not item-triggered; --issue needs triggerAssigned")
    if dispatch_deferred(meta, now):
        raise AutopilotError(f"--issue {iid}: dispatchAfter is still in the future")
    held: dict = {}
    if path not in agent_waiting(agent, now, held):
        if path in held:
            raise AutopilotError(f"--issue {iid}: {held[path]}")
        whose = f"assigned to {agent.name}" + (" or unassigned" if agent.flag("takesUnassigned") else "")
        raise AutopilotError(f"--issue {iid}: not waiting for {agent.name} (it is {meta['state']} for "
                             f"{meta.get('assignee') or 'nobody'}; it needs to be ready, {whose})")
    return [iid]


# ---------- runs ----------

def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _first_paragraph(text: str, limit: int = 500) -> str:
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if block and not block.startswith("#"):
            return block if len(block) <= limit else block[:limit].rstrip() + "…"
    return ""


def _git_checkout_dirt(root: Path) -> dict[str, str] | None:
    """Fingerprint tracked changes at a Git root without refreshing the index."""
    try:
        top = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            stderr=subprocess.DEVNULL, timeout=10,
        )
        if Path(os.fsdecode(top.removesuffix(b"\n"))).resolve() != root.resolve():
            return None
        status = subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(root), "status", "--porcelain=v2",
             "-z", "--untracked-files=no", "--no-renames"],
            stderr=subprocess.DEVNULL, timeout=10,
        )
        dirty = {}
        for entry in status.split(b"\0"):
            if not entry:
                continue
            # Porcelain v2 keeps index object IDs and modes, even when the worktree looks unchanged.
            unmerged = entry.startswith(b"u ")
            *fields, path = entry.split(b" ", 10 if unmerged else 8)
            name = os.fsdecode(path)
            file = root / name
            fingerprint = hashlib.sha256(b" ".join(fields) + b"\0")
            if fields[6 if unmerged else 5] == b"000000":
                dirty[name] = fingerprint.hexdigest()
                continue
            try:
                mode = file.lstat().st_mode
                fingerprint.update(str(mode).encode())
                if stat.S_ISLNK(mode):
                    fingerprint.update(os.fsencode(os.readlink(file)))
                elif stat.S_ISREG(mode):
                    with file.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(65536), b""):
                            fingerprint.update(chunk)
            except FileNotFoundError:
                pass  # A tracked deletion is already represented in the status record.
            dirty[name] = fingerprint.hexdigest()
        return dirty
    except (OSError, subprocess.SubprocessError):
        return None


def checkout_dirt(root: Path) -> dict[str, str] | None:
    """Inspect the project root and the immediate Git checkouts inside a wrapper.

    The project's own ana layer is left out: agents write their items and logs in `.ana/`, whether the
    root repo tracks it (wrapper-git) or `.ana/` is a repo of its own (0225)."""
    dirty = _git_checkout_dirt(root)
    if dirty is not None:
        dirty = {path: fingerprint for path, fingerprint in dirty.items() if path.split("/", 1)[0] != ".ana"}
    for marker in sorted(root.glob("*/.git")):
        child = marker.parent
        if child.name == ".ana":
            continue
        changes = _git_checkout_dirt(child)
        if changes is not None:
            if dirty is None:
                dirty = {}
            dirty.update({f"{child.name}/{path}": fingerprint for path, fingerprint in changes.items()})
    return dirty


def checkout_dirt_reason(paths: list[str]) -> str:
    return "Main checkout changed during worker run: " + ", ".join(paths)


def checkout_write_reason(paths: list[str]) -> str:
    return "Worker run wrote to the main checkout: " + ", ".join(paths)


def checkout_dirt_runs(root: Path) -> dict[str, str]:
    """Match current dirty files to the most recent worker run that recorded the same state."""
    current = checkout_dirt(root) or {}
    matches = {}
    for meta_path in sorted((root / ".ana" / "runs").glob("*/meta.json"), reverse=True):
        if len(matches) == len(current):
            break
        try:
            meta = load_json(meta_path, {})
        except AutopilotError:
            continue
        fingerprints = meta.get("mainCheckoutDirtFingerprints") if isinstance(meta, dict) else None
        if not isinstance(fingerprints, dict):
            continue
        for path, fingerprint in fingerprints.items():
            if path not in matches and current.get(path) == fingerprint:
                matches[path] = meta_path.parent.name
    return matches


GIST_LIMIT = 300
TITLE_OUTCOME_LIMIT = 100

_INBOX_ID_RE = re.compile(r"\bib-[a-z0-9]{4,}\b", re.IGNORECASE)
_GIST_OUTCOME_PREFIX_RE = re.compile(r"^(?:\*\*|__)?outcome(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*", re.IGNORECASE)
_GIST_NEEDS_PREFIX_RE = re.compile(
    r"^(?:\*\*|__)?(?:needs you|for you|action)(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*",
    re.IGNORECASE,
)
_NEEDS_LINE_RE = re.compile(
    r"^(?:nothing for you\b|no action\b|needs you\b|for you\b|answer\b|approve\b|review\b|check\b|decide\b|merge\b|restart\b|tiago\b)"
    r"|\bib-[a-z0-9]{4,}\b",
    re.IGNORECASE,
)


def _clean_md_line(line: str) -> str:
    """Strip list prefixes and inline emphasis from one Markdown line."""
    text = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", line.strip())
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    return " ".join(text.split())


def _is_plain_prose_line(raw: str) -> bool:
    s = raw.strip()
    return bool(
        s
        and not s.startswith("#")
        and not re.match(r"^(?:[-*+]|\d+\.)\s+", s)
        and not s.startswith(">")
        and not s.startswith("```")
        and not re.match(r"^(?:---+|===+|\*\*\*+)$", s)
    )


def _truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)
    first = parts[0].strip()
    return first if len(first) >= 4 else cleaned


def _question_lead(line: str) -> str:
    lead = _first_sentence(_clean_md_line(line))
    return re.sub(r"\s*\(https?://[^)]+\)\.?$", "", lead).strip()


def _compose_summary(outcome: str, needs: str, limit: int = GIST_LIMIT) -> str:
    """Format outcome + needs-you lines within `limit`, preserving `needs` when `outcome` is long."""
    if not needs:
        return _truncate(outcome, limit)
    combined = f"{outcome}\n{needs}"
    if len(combined) <= limit:
        return combined
    short_outcome = _first_sentence(outcome)
    if len(short_outcome) + 1 + len(needs) <= limit:
        return f"{short_outcome}\n{needs}"
    if len(needs) <= limit - 20:
        return f"{_truncate(short_outcome or outcome, limit - 1 - len(needs))}\n{needs}"
    return _truncate(combined, limit)


def _extract_explicit_gist(lines: list[str]) -> tuple[str, str] | None:
    """Extract an explicit (outcome, needs-you) two-line gist from the top of `report.md`."""
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    # Allow an optional leading title heading if prose follows it.
    if idx < len(lines) and lines[idx].strip().startswith("#"):
        probe = idx + 1
        while probe < len(lines) and (not lines[probe].strip() or lines[probe].strip().startswith("#")):
            probe += 1
        if probe < len(lines):
            idx = probe
    block: list[str] = []
    while idx < len(lines) and lines[idx].strip():
        block.append(lines[idx])
        idx += 1
    if not block:
        return None
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    has_rest = idx < len(lines)

    if _GIST_OUTCOME_PREFIX_RE.match(block[0].strip()):
        outcome = _GIST_OUTCOME_PREFIX_RE.sub("", _clean_md_line(block[0])).strip()
        if outcome:
            if len(block) >= 2 and _GIST_NEEDS_PREFIX_RE.match(block[1].strip()):
                return outcome, _GIST_NEEDS_PREFIX_RE.sub("", _clean_md_line(block[1])).strip()
            if len(block) == 2 and _is_plain_prose_line(block[1]):
                return outcome, _clean_md_line(block[1])
            if len(block) == 1 and has_rest and _GIST_NEEDS_PREFIX_RE.match(lines[idx].strip()):
                return outcome, _GIST_NEEDS_PREFIX_RE.sub("", _clean_md_line(lines[idx])).strip()

    if len(block) == 2 and _is_plain_prose_line(block[0]) and _is_plain_prose_line(block[1]):
        line1 = _GIST_OUTCOME_PREFIX_RE.sub("", _clean_md_line(block[0])).strip()
        line2_raw = _clean_md_line(block[1])
        if has_rest or _GIST_NEEDS_PREFIX_RE.match(line2_raw) or _NEEDS_LINE_RE.search(line2_raw):
            line2 = _GIST_NEEDS_PREFIX_RE.sub("", line2_raw).strip()
            if line1:
                return line1, line2

    if len(block) == 1 and _is_plain_prose_line(block[0]) and has_rest:
        next_block: list[str] = []
        probe = idx
        while probe < len(lines) and lines[probe].strip():
            next_block.append(lines[probe])
            probe += 1
        if len(next_block) == 1 and _is_plain_prose_line(next_block[0]):
            line2_raw = _clean_md_line(next_block[0])
            if (
                _GIST_NEEDS_PREFIX_RE.match(line2_raw)
                or re.match(r"^(?:nothing for you\b|no action\b)", line2_raw, re.IGNORECASE)
                or (_INBOX_ID_RE.search(line2_raw) and "completion report" not in line2_raw.lower())
            ):
                line1 = _GIST_OUTCOME_PREFIX_RE.sub("", _clean_md_line(block[0])).strip()
                line2 = _GIST_NEEDS_PREFIX_RE.sub("", line2_raw).strip()
                if line1:
                    return line1, line2
    return None


def _report_gist(report: str, limit: int = GIST_LIMIT) -> tuple[str, str]:
    """Return `(title_outcome, summary)` from a run report, falling back to its first line."""
    lines = report.splitlines()
    explicit = _extract_explicit_gist(lines)
    if explicit is not None:
        outcome, needs = explicit
        return _one_line(_first_sentence(outcome), limit=TITLE_OUTCOME_LIMIT), _compose_summary(outcome, needs, limit)

    first_idx = None
    first_line = ""
    in_fence = False
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped or stripped.startswith("#") or re.match(r"^(?:---+|===+|\*\*\*+)$", stripped):
            continue
        first_idx = i
        first_line = _clean_md_line(stripped)
        if first_line:
            break
    if not first_line:
        for raw in lines:
            stripped = raw.strip().lstrip("#").strip()
            if stripped:
                first_line = _clean_md_line(stripped)
                break
    if not first_line:
        return "", "Report written; see detail."

    needs_leads: list[str] = []
    seen_ids = {m.lower() for m in _INBOX_ID_RE.findall(first_line)}
    if first_idx is not None:
        for raw in lines[first_idx + 1 :]:
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            lead = _question_lead(stripped)
            if not lead or "completion report" in lead.lower():
                continue
            ids = [m.lower() for m in _INBOX_ID_RE.findall(lead)]
            if any(eid not in seen_ids for eid in ids):
                seen_ids.update(ids)
                needs_leads.append(lead)

    summary = _compose_summary(first_line, "; ".join(needs_leads), limit)
    title_outcome = _one_line(_first_sentence(first_line), limit=TITLE_OUTCOME_LIMIT)
    return title_outcome, summary


def run_post(run: dict, meta: dict) -> dict:
    """The inbox post for a finished run: its gist and outcome, or why there is none."""
    run_dir = Path(run["runDir"])
    report_path = run_dir / "report.md"
    report = report_path.read_text() if report_path.is_file() else ""
    code = meta.get("exitCode")
    ok = code == "0" and report.strip() != ""
    if report.strip():
        title_outcome, summary = _report_gist(report)
    else:
        stderr = run_dir / "stderr.log"
        tail = stderr.read_text().strip().splitlines()[-5:] if stderr.is_file() else []
        summary = f"Exit {code}, no report.md written." + ("\n\n```\n" + "\n".join(tail) + "\n```" if tail else "")
        title_outcome = f"exit {code}, no report.md" if code is not None else "no report.md"

    trigger = meta.get("trigger") or run.get("trigger")
    engine = meta.get("engine") or run.get("engine")
    model = meta.get("model") or run.get("model")
    meta_lines = []
    if trigger:
        meta_lines.append(f"- Trigger: {trigger}")
    if engine and model:
        meta_lines.append(f"- Model: {engine}/{model}")
    elif engine:
        meta_lines.append(f"- Engine: {engine}")
    elif model:
        meta_lines.append(f"- Model: {model}")
    meta_lines.append(f"- Run folder: `{run_dir}`")
    detail = (report.strip() + "\n\n" if report.strip() else "") + "\n".join(meta_lines)

    paths = meta.get("dirtiedMainCheckout")
    if paths:
        writes = meta.get("mainCheckoutWrites") or []
        item_ids = run_taken(run_dir) or _items(run.get("items"))
        if not report.strip():
            detail = summary + "\n\n" + detail
        elif code != "0":
            detail = f"Exit {code}.\n\n" + detail
        summary = checkout_write_reason(writes) if writes else checkout_dirt_reason(paths)
        if writes:
            record_line = "Its engine record shows it wrote: " + ", ".join(writes) + ".\n\n"
        elif engine_write_record(run_dir, meta)[1]:
            record_line = "Its engine record shows no write to these paths.\n\n"
        else:
            record_line = "Its engine keeps no record of file writes.\n\n"
        returned = meta.get("itemsReset") or []
        item_status = f"Issues returned to ready: {', '.join(returned)}\n\n" if returned else ""
        detail = (
            f"Run: {run['project']}/{run_dir.name}\n\n"
            f"Issues: {', '.join(item_ids) or 'none recorded'}\n\n"
            + item_status
            + "The tracked changes below appeared or changed during this run. "
            "Another session editing at the same time could have contributed.\n\n"
            + record_line
            + "\n".join(f"- {json.dumps(path, ensure_ascii=True)}" for path in paths)
            + "\n\n" + detail
        )
        return {
            "title": f"{run['project']}/{run_dir.name}: "
                     + ("wrote to the main checkout" if writes else "main checkout changed"),
            "summary": _one_line(summary),
            "detail": detail,
            "priority": "normal",
        }
    status_word = "finished" if ok else "failed"
    title = f"{run['project']}/{run['agent']} {status_word}" + (f": {title_outcome}" if title_outcome else "")
    return {
        "title": title,
        "summary": summary,
        "detail": detail,
        "priority": "low" if ok else "normal",
    }


def post_to_inbox(config: dict, run: dict, meta: dict) -> str:
    """Post a finished run to the inbox when `inbox` is configured. Returns the entry id or the error."""
    return post_entry(config, Path(run["runDir"]).parents[2], run_post(run, meta))


def post_entry(config: dict, root: Path, entry: dict, verb: str = "post") -> str:
    """Post one entry (or, with verb `ask`, a question) to the `inbox` command as script `autopilot`.
    Returns the entry id or the error."""
    import subprocess

    request = json.dumps(entry)
    root = str(root)
    try:
        out = subprocess.run(
            [*config["inbox"], verb, "--script", "autopilot", "--cwd", root],
            input=request, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        return f"error: {err}"
    if out.returncode != 0:
        return f"error: exit {out.returncode}: {out.stderr.strip()[:300]}"
    try:
        return json.loads(out.stdout)["entry"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return f"error: unexpected output: {out.stdout.strip()[:300]}"


def inbox_entry(config: dict, entry_id: str) -> dict:
    """Read the question and its thread in one request."""
    import subprocess

    try:
        out = subprocess.run([*config["inbox"], "get", entry_id], capture_output=True, text=True, timeout=30)
        entry = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    return entry if isinstance(entry, dict) else {}


@dataclass(frozen=True)
class InboxFollowup:
    item: str
    entry: str
    seq: int
    text: str

    def goal(self) -> str:
        return (
            f"Respond to Tiago's inbox follow-up on item {self.item}, question {self.entry}. "
            "Read the item and the current inbox entry for context. If the entry is already answered or closed, "
            "report that and stop. If Tiago asked for more information "
            f"or a simpler version, revise that entry using `agt inbox update {self.entry}` with JSON on stdin. "
            f"Otherwise respond with `agt inbox reply {self.entry} --text TEXT`. "
            "Do not open a second question. Work only on this response and keep the item waiting on "
            f"the same inbox entry.\n\nTiago's follow-up:\n{self.text}"
        )


def followup_sequence(item: dict) -> int:
    try:
        return int(item.get("inboxFollowup", "0"))
    except ValueError:
        return 0


def pending_followup(item: dict, entry: dict) -> InboxFollowup | None:
    thread = entry.get("thread")
    if entry.get("state") != "open" or not isinstance(thread, list):
        return None
    seen = followup_sequence(item)
    messages = (
        event for event in thread if isinstance(event, dict) and event.get("type") == "followup"
        and type(event.get("seq")) is int and event["seq"] > seen
        and isinstance(event.get("text"), str) and event["text"].strip()
    )
    event = min(messages, key=lambda event: event["seq"], default=None)
    if event is None:
        return None
    return InboxFollowup(item["id"], item["inbox"], event["seq"], event["text"])


# ---------- routing items between agents and Tiago ----------
#
# Agents take and hand over items through `ana issue` (ana_items). The daemon does the rest, without judging:
# it puts back an item a run left in progress, sends an item that keeps moving between agents to Tiago, and
# gives an item back to the agent that asked him once he has answered.

def _item_change(config: dict, root: Path, item: str, change, event: dict) -> bool:
    issues = root / ".ana" / "issues"
    try:
        ana_items.update(issues, item, change)
        ana_items.write_index(issues)
    except (OSError, ana_items.ItemError) as err:
        log_event(config, {**event, "error": str(err)})
        return False
    log_event(config, event)
    return True


def _open_items(root: Path) -> list[tuple[Path, dict]]:
    issues = root / ".ana" / "issues"
    return ana_items.readable_items(issues)[0] if issues.is_dir() else []


def unreadable_items(root: Path) -> list[tuple[Path, str]]:
    issues = root / ".ana" / "issues"
    return ana_items.readable_items(issues)[1] if issues.is_dir() else []


def report_unreadable_items(config: dict, project: str, root: Path, state: dict) -> list[tuple[Path, str]]:
    """An item file that cannot be read is skipped, so it does not stop the project's other items. Each
    one is logged and posted to the inbox once per file and error: again only when its error changes, or
    after it was fixed and broke again. Returns the unreadable files."""
    bad = unreadable_items(root)
    known = state.setdefault("unreadableItems", {})
    seen = known.get(project, {})
    now_bad = {path.name: error for path, error in bad}
    for path, error in bad:
        if seen.get(path.name) == error:
            continue
        event = {"event": "item.unreadable", "project": project, "file": path.name, "error": error}
        if config.get("inbox"):
            event["inbox"] = post_entry(config, root, {
                "title": f"{project}: item file {path.name} cannot be read; the autopilot skips it",
                "summary": (f"{error}. The other items of {project} are still routed; this one is not, so no agent "
                            f"works on it until the file is fixed."),
                "detail": f"Item file: `{path}`\n\nCheck the project with `ana validate` in `{root}` after the fix.",
                "priority": "normal", "source": {"kind": "file", "ref": str(path)},
            })
        log_event(config, event)
    if now_bad:
        known[project] = now_bad
    else:
        known.pop(project, None)
    return bad


def settle_items(config: dict, run: dict, meta: dict) -> None:
    """An item this run took (`takenBy`) and left in progress goes back to ready. A run that stopped on a
    temporary blocker defers the item first (`dispatchAfter`), so putting it back is not a hand-over: it is
    released without counting, and Tiago is not told. Any other in-progress item is a hand-over: counted,
    and Tiago is told."""
    if meta.get("itemsSettled"):
        return
    run_dir = Path(run["runDir"])
    root = run_dir.parents[2]
    reset = []       # left in progress, neither finished nor handed on: a hand-over
    deferred = []    # deferred by the run: released without counting a hand-over
    for _, item in _open_items(root):
        if item["state"] != "in-progress" or item.get("takenBy") != run_dir.name:
            continue
        if item.get("dispatchAfter"):
            if _item_change(config, root, item["id"],
                            lambda m: m.update(state="ready", takenBy=None),
                            {"event": "item.deferred", "project": run["project"], "agent": run["agent"],
                             "item": item["id"], "runDir": str(run_dir)}):
                deferred.append(item["id"])
        elif _item_change(config, root, item["id"],
                          lambda m: m.update(state="ready", takenBy=None,
                                             handoffs=str(ana_items.handoffs(m) + 1)),
                          {"event": "item.reset", "project": run["project"], "agent": run["agent"],
                           "item": item["id"], "runDir": str(run_dir)}):
            reset.append(item["id"])
    meta["itemsSettled"] = True
    meta["itemsReset"] = reset + deferred
    if not reset or meta.get("dirtiedMainCheckout"):
        return
    if config.get("inbox"):
        ids = ", ".join(reset)
        post_entry(config, root, {
            "title": f"{run['project']}/{run['agent']} left {ids} in progress; put back to ready",
            "summary": (f"Run {run_dir.name} ended (exit {meta.get('exitCode')}) with {ids} still in progress, neither finished "
                        "nor handed on. It is ready again, for the same agent, and counted as a hand-over."),
            "detail": f"Run folder: `{run_dir}`", "priority": "normal",
        })


def _format_move_time(ts: str) -> str:
    """Format an ISO timestamp from dispatch.jsonl into local YYYY-MM-DD HH:MM, or 'unknown time'."""
    if not ts:
        return "unknown time"
    try:
        return datetime.fromisoformat(ts).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ts[:16].replace("T", " ")


def _move_report_line(run_dir_str: str, fallback: str = "") -> str:
    """First usable line of a run's `report.md`, or a fallback note when no report was written."""
    if run_dir_str:
        run_dir = Path(run_dir_str)
        report = run_dir / "report.md"
        if report.is_file():
            try:
                lines = report.read_text().splitlines()
            except OSError:
                lines = []
            for raw in lines:
                stripped = raw.strip().lstrip("#").strip()
                if not stripped or re.match(r"^(?:---+|===+|\*\*\*+)$", stripped):
                    continue
                cleaned = _GIST_OUTCOME_PREFIX_RE.sub("", _clean_md_line(stripped)).strip()
                if cleaned:
                    return _truncate(cleaned, 180)
        if fallback:
            return _truncate(_clean_md_line(fallback), 180)
        code = None
        exit_file = run_dir / "exit_code"
        if exit_file.is_file():
            try:
                code = exit_file.read_text().strip()
            except OSError:
                code = None
        if not code:
            code = load_json(run_dir / "meta.json", {}).get("exitCode")
        return f"no report written (exit {code})" if code else "no report written"
    return _truncate(_clean_md_line(fallback), 180) if fallback else "no run report"


def _counted_moves(config: dict, project: str, item_id: str, count: int) -> list[dict]:
    """Read counted hand-over moves for `(project, item_id)` since the last answer, start, or limit reset."""
    log_path = dispatch_log_path(config)
    if log_path is None or not log_path.is_file():
        return []
    try:
        lines = log_path.read_text().splitlines()
    except OSError:
        return []
    moves: list[dict] = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or entry.get("project") != project or str(entry.get("item") or "") != item_id:
            continue
        ev = entry.get("event")
        if ev in ("item.answered", "item.limit", "item.start"):
            moves.clear()
            continue
        if ev == "item.reset":
            kind = "reset"
            default_agent = "unknown"
        elif (ev == "item.verdict" and entry.get("verdict") == "fail") or ev in ("item.verdict.fail", "verdict fail") or (ev == "verdict" and entry.get("verdict") == "fail"):
            kind = "review fail"
            default_agent = "reviewer"
        elif ev in ("item.hand_over", "hand-over", "item.hand-over"):
            kind = "hand-over"
            default_agent = "unknown"
        else:
            continue
        moves.append({
            "kind": kind,
            "agent": entry.get("agent") or default_agent,
            "to": entry.get("to") or "",
            "ts": entry.get("ts") or "",
            "run_dir": entry.get("runDir") or "",
            "reason": entry.get("reason") or entry.get("cause") or "",
        })
    if count > 0 and len(moves) > count:
        moves = moves[-count:]
    for move in moves:
        move["when"] = _format_move_time(move["ts"])
        move["report"] = _move_report_line(move["run_dir"], move["reason"])
    return moves


def _classify_cause(report_line: str) -> tuple[str | None, str]:
    """Classify a move's report line into `(cause_key, label)` for same-cause detection."""
    if not report_line or report_line == "no run report":
        return None, report_line
    low = report_line.lower()
    if ("checkout" in low or "claim" in low) and ("busy" in low or "held by" in low):
        return "checkout_busy", "checkout busy"
    if ("dirty" in low or "uncommitted" in low or "tracked changes" in low) and ("checkout" in low or "master" in low or "main" in low):
        return "checkout_dirty", "dirty main checkout"
    if any(token in low for token in ("rate limit", "quota", "budget unavailable", "budget exhausted", "window limit")):
        return "quota_limit", "quota / rate limit"
    norm = re.sub(r"\b20\d{6}-\d{6}(?:-[a-z0-9_-]+)?\b", "", low)
    norm = re.sub(r"\b\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}(?::\d{2})?\b", "", norm)
    norm = " ".join(norm.split()).rstrip(".;:")
    if not norm:
        return None, report_line
    return f"text:{norm}", report_line


def _same_cause(moves: list[dict], count: int) -> tuple[str, str] | None:
    """Return `(cause_key, cause_display)` when every counted move shares the same cause."""
    if len(moves) < max(2, count):
        return None
    classified = [_classify_cause(m["report"]) for m in moves]
    keys = {key for key, _ in classified}
    if len(keys) != 1:
        return None
    key = next(iter(keys))
    if key is None:
        return None
    stripped = {
        " ".join(re.sub(r"\b20\d{6}-\d{6}(?:-[a-z0-9_-]+)?\b", "", m["report"]).split()).strip()
        for m in moves
    }
    display = moves[0]["report"] if len(stripped) == 1 else classified[0][1]
    return key, display


def _item_summary_and_note(path: Path) -> tuple[str, tuple[str, str] | None]:
    """Extract the item's summary paragraph and its latest hand-over (or review) note."""
    try:
        _, body = ana_items.parse(path.read_text())
    except (OSError, ana_items.ItemError):
        return "", None
    lines = body.splitlines()
    summary = ""
    for i, raw in enumerate(lines):
        match = re.match(r"^\s*(?:\*\*Summary:\*\*|Summary:)\s*(.*)$", raw)
        if not match:
            continue
        parts = [match.group(1).strip()] if match.group(1).strip() else []
        for nxt in lines[i + 1:]:
            s = nxt.strip()
            if not s or s.startswith("## ") or re.match(r"^\*\*[A-Za-z][^*]*:\*\*", s):
                break
            parts.append(s)
        summary = _truncate(_clean_md_line(" ".join(parts)), 400)
        break
    if not summary:
        match = re.search(r"^## Summary[ \t]*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
        if match:
            summary = _truncate(_clean_md_line(" ".join(match.group(1).split())), 400)
    if not summary:
        para: list[str] = []
        for raw in lines:
            s = raw.strip()
            if not s:
                if para:
                    break
                continue
            if s.startswith("#") or re.match(r"^(?:---+|===+|\*\*\*+)$", s) or re.match(r"^\*\*[A-Za-z][^*]*:\*\*", s):
                if para:
                    break
                continue
            para.append(_clean_md_line(s))
        if para:
            summary = _truncate(" ".join(para), 400)

    headings = list(re.finditer(r"^##\s+([^\n]+?)\s*$", body, re.MULTILINE))
    handovers: list[tuple[str, str]] = []
    reviews: list[tuple[str, str]] = []
    for idx, match in enumerate(headings):
        heading = match.group(1).strip()
        start = match.end()
        end = headings[idx + 1].start() if idx + 1 < len(headings) else len(body)
        content = body[start:end].strip()
        if not content:
            continue
        low = heading.lower()
        if low.startswith("hand-over") or low.startswith("hand-back"):
            handovers.append((heading, _truncate(content, 600)))
        elif low.startswith("review"):
            reviews.append((heading, _truncate(content, 600)))
    note = handovers[-1] if handovers else (reviews[-1] if reviews else None)
    return summary, note


def _fit_question(prefix: str, subject: str, suffix: str, limit: int = 80) -> str:
    """Format a single-line question ending in `?` within `limit` characters."""
    cleaned = " ".join((subject or "").replace('"', "'").split()).strip() or "this item"
    budget = limit - len(prefix) - len(suffix)
    if budget < 4:
        return _truncate(f"{prefix}{suffix}", limit - 1) + "?"
    return f"{prefix}{_truncate(cleaned, budget)}{suffix}"


def _limit_question_title(item_title: str, same_cause_key: str | None) -> str:
    """Build a decision-first title <= 80 chars, ending with `?`, without project or id prefix."""
    if same_cause_key == "checkout_busy":
        return _fit_question('Retry "', item_title, '" later, or clear the checkout hold?')
    if same_cause_key == "checkout_dirty":
        return _fit_question('Clean the checkout to retry "', item_title, '", or pause it?')
    if same_cause_key == "quota_limit":
        return _fit_question('Retry "', item_title, '" after quota resets, or pause it?')
    if same_cause_key is not None:
        return _fit_question('Retry "', item_title, '" after repeated stops, or redirect it?')
    return _fit_question('Should "', item_title, '" retry, redirect, or pause?')


def _limit_options(who: str, same_cause_key: str | None) -> list[dict]:
    if same_cause_key == "checkout_busy":
        return [
            {
                "id": "retry_later",
                "label": "Retry once the checkout is free",
                "description": f"Resets the counter so {who} tries again after the current checkout holder finishes.",
                "recommended": True,
            },
            {
                "id": "clear_holder",
                "label": "Clear the stale checkout hold",
                "description": f"Directs {who} to clear a stale hold if no active session is still using the checkout.",
            },
            {
                "id": "pause",
                "label": "Move back to backlog",
                "description": "Stops autopilot retries until you mark the item ready again.",
            },
        ]
    if same_cause_key == "checkout_dirty":
        return [
            {
                "id": "retry_after_clean",
                "label": "Clean the checkout and retry",
                "description": f"Resets the counter so {who} tries again once the checkout is clean.",
                "recommended": True,
            },
            {
                "id": "pause",
                "label": "Move back to backlog",
                "description": "Stops autopilot retries until you mark the item ready again.",
            },
        ]
    if same_cause_key == "quota_limit":
        return [
            {
                "id": "retry_later",
                "label": "Retry after the quota window resets",
                "description": f"Resets the counter so {who} retries when budget is available.",
                "recommended": True,
            },
            {
                "id": "pause",
                "label": "Move back to backlog",
                "description": "Holds this item out of the queue until you mark it ready.",
            },
        ]
    if same_cause_key is not None:
        return [
            {
                "id": "retry",
                "label": f"Retry with {who}",
                "description": f"Resets the counter and sends the item back to {who} to try again.",
                "recommended": True,
            },
            {
                "id": "redirect",
                "label": "Hand to project manager to reassess or split",
                "description": f"Asks {who} to pass this item to project-manager instead of looping on the same blocker.",
            },
            {
                "id": "pause",
                "label": "Move back to backlog",
                "description": "Stops autopilot retries until you mark the item ready again.",
            },
        ]
    return [
        {
            "id": "redirect",
            "label": "Hand to project manager to clarify or split",
            "description": f"Resets the counter so {who} hands this item to project-manager to break the loop.",
            "recommended": True,
        },
        {
            "id": "retry",
            "label": f"Retry with {who}",
            "description": f"Resets the counter and gives {who} another attempt as-is.",
        },
        {
            "id": "pause",
            "label": "Move back to backlog",
            "description": "Stops autopilot retries until you decide how to proceed.",
        },
    ]


def _handoff_limit_entry(config: dict, project: str, path: Path, item: dict) -> dict:
    """Build the self-contained inbox question when an item hits `handoffLimit`."""
    count = ana_items.handoffs(item)
    who = item.get("assignee") or "worker"
    item_title = (item.get("title") or "").strip() or f"item {item['id']}"
    moves = _counted_moves(config, project, item["id"], count)
    same = _same_cause(moves, count)
    same_key = same[0] if same else None
    title = _limit_question_title(item_title, same_key)

    if same:
        _, cause_display = same
        kinds = {m["kind"] for m in moves}
        kind_label = (
            {"reset": "resets", "review fail": "review fails", "hand-over": "hand-overs"}.get(next(iter(kinds)), "counted moves")
            if len(kinds) == 1 else "counted moves"
        )
        summary = (
            f'All {len(moves)} {kind_label} hit the same cause: {cause_display}, so "{item_title}" is paused for {who}. '
            f"Pick how to unblock it; your answer returns it to {who}."
        )
    elif moves:
        last = moves[-1]
        summary = (
            f'"{item_title}" hit {count} counted moves and is paused for {who} until you decide. '
            f"The latest move was {last['agent']} ({last['kind']}: {last['report']}); your answer returns it to {who}."
        )
    else:
        summary = (
            f'"{item_title}" reached {count} counted moves and is paused for {who} until you decide. '
            f"Review the item context below; your answer returns it to {who}."
        )

    item_summary, note = _item_summary_and_note(path)
    detail_parts = [f"**Item:** {item['id']} — {item_title}" + (f"\n\n{item_summary}" if item_summary else "")]
    if moves:
        move_lines = []
        for m in moves:
            actor = f"{m['agent']} -> {m['to']}" if m.get("to") and m["kind"] == "hand-over" else m["agent"]
            move_lines.append(f"- {m['when']} — {actor} — {m['kind']}: {m['report']}")
        detail_parts.append(f"### Counted moves ({len(moves)})\n\n" + "\n".join(move_lines))
    else:
        detail_parts.append(
            f"### Counted moves ({count})\n\n"
            f"- No move events found in the dispatch log (last handed by {item.get('handedBy') or 'unknown'} to {who})."
        )
    if note:
        heading, note_body = note
        detail_parts.append(f"### Latest hand-over note\n\n**{heading}:**\n{note_body}")
    else:
        detail_parts.append("### Latest hand-over note\n\nNo hand-over note recorded on the item.")
    detail_parts.append(f"Your answer returns this item to {who} with the bounce counter reset to 0.")

    return {
        "title": title,
        "summary": summary,
        "detail": "\n\n".join(detail_parts),
        "priority": "normal",
        "control": {"type": "choice", "options": _limit_options(who, same_key)},
        "source": {"kind": "file", "ref": str(path)},
    }


def route_items(config: dict, project: str, root: Path, state: dict | None = None,
                *, dry_run: bool = False) -> dict[str, InboxFollowup]:
    """Between runs: an item handed over `handoffLimit` times (default 3) goes to Tiago with a question, an
    item waiting on his answer goes back to whoever asked him once he has answered, an item waiting for
    his approval takes his answer to its change-review question, and a split item whose parts are all
    done is closed. Return the next unanswered follow-up for each asking agent."""
    followups: dict[str, InboxFollowup] = {}
    limit = int(config.get("handoffLimit", 3))
    for path, item in _open_items(root):
        who = item.get("assignee")
        event = {"project": project, "item": item["id"]}
        if (not dry_run and item["state"] == "ready" and who and who != ana_items.HUMAN
                and ana_items.handoffs(item) >= limit):
            asked = None
            question = _handoff_limit_entry(config, project, path, item)
            if config.get("inbox"):
                asked = post_entry(config, root, question, verb="ask")
            asked = asked if asked and not asked.startswith("error:") else None
            if asked:
                blocked = ana_items.default_blocked_by(asked, question.get("title")) or "hand-over limit reached"
            else:
                blocked = "hand-over limit reached"

            def to_human(m: dict, who=who, asked=asked, blocked=blocked) -> None:
                m.update(state="ready", assignee=ana_items.HUMAN, handedBy=who, inbox=asked, takenBy=None,
                         inboxFollowup=None, errorSlug=None, errorAttempts=None, blockedBy=blocked)
            _item_change(config, root, item["id"], to_human, {**event, "event": "item.limit", "inbox": asked})
        elif (ana_items.waits_for_approval(item) and item.get(ana_changes.APPROVAL_INBOX_KEY)
              and config.get("inbox")):
            # Tiago's answer to the change-review question: approve ships it, request changes sends
            # it back to the worker with his line comments saved in the change file.
            entry = inbox_entry(config, item[ana_changes.APPROVAL_INBOX_KEY])
            answer = entry.get("answer")
            if dry_run or not isinstance(answer, dict) or answer.get("value") in (None, ""):
                continue
            issues = root / ".ana" / "issues"
            try:
                done = ana_changes.apply_answer(issues, item["id"], entry)
            except (OSError, ValueError, ana_items.ItemError) as err:
                log_event(config, {**event, "event": "item.approval", "inbox": item[ana_changes.APPROVAL_INBOX_KEY],
                                   "error": str(err)})
                continue
            if done != "waiting":
                log_event(config, {**event, "event": "item.approval", "inbox": item[ana_changes.APPROVAL_INBOX_KEY],
                                   "outcome": done})
        elif (item["state"] == "ready" and who == ana_items.HUMAN and item.get("inbox")
              and config.get("inbox")):
            entry = inbox_entry(config, item["inbox"])
            answer = entry.get("answer")
            if not isinstance(answer, dict) or answer.get("value") in (None, ""):
                followup = pending_followup(item, entry)
                identity = entry.get("asker")
                agent_name = (identity.get("agent") if isinstance(identity, dict) else None) or item.get("handedBy")
                if followup and isinstance(agent_name, str):
                    previous = followups.get(agent_name)
                    if previous is None or followup.seq < previous.seq:
                        followups[agent_name] = followup
                continue

            if dry_run:
                continue
            asker = item.get("handedBy")

            def back(m: dict) -> None:
                if m.get("state") != "ready" or m.get("assignee") != ana_items.HUMAN or m.get("inbox") != item["inbox"]:
                    raise ana_items.ItemError("the item no longer waits on this question")
                # handedBy is cleared: the item is the asker's own again, not one handed to it to hand back.
                # It is always ready again: a review is `ready` for the reviewer, so nothing else to resume.
                m.update(
                    state="ready",
                    assignee=m.get("handedBy"),
                    handedBy=None,
                    handoffs="0",
                    answered=m["inbox"],
                    inbox=None,
                    inboxFollowup=None,
                    blockedBy=None,
                )
                for key in ("resumeState", "dispatchAfter", "dispatchDeferReason", "dispatchAttempts"):
                    m.pop(key, None)

            if _item_change(
                config, root, item["id"], back,
                {**event, "event": "item.answered", "inbox": item["inbox"], "assignee": item.get("handedBy")},
            ):
                if state is not None:
                    seen = state.setdefault("lastItems", {})
                    if asker:
                        seen.pop(f"{project}/{asker}", None)
    if dry_run:
        return followups
    # A split item is finished when all its parts are; a closed split can finish its own parent in turn.
    issues = root / ".ana" / "issues"
    for _ in range(10):
        try:
            finished = ana_items.finished_splits(issues) if issues.is_dir() else []
            for item_id in finished:
                ana_items.close_item(issues, item_id)
                log_event(config, {"event": "item.closed", "project": project, "item": item_id, "reason": "all its parts are done"})
            if finished:
                ana_items.write_index(issues)
        except (OSError, ana_items.ItemError) as err:
            log_event(config, {"event": "item.closed", "project": project, "error": str(err)})
            break
        if not finished:
            break
    return followups


def run_outcome(meta: dict, exit_code: str | None, has_report: bool) -> str:
    """Same rule as the web app: no exit is lost once the run ended, otherwise still running;
    a zero exit finishes a run that wrote a report or answered a question, unless its engine record
    shows it wrote to the main checkout."""
    if exit_code is None:
        return "lost" if meta.get("ended") else "running"
    if exit_code != "0" or meta.get("mainCheckoutWrites"):
        return "failed"
    return "finished" if has_report or meta.get("trigger") == "question from Tiago" else "failed"


def _resolved(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return path


def _items(value) -> list:
    return [str(item) for item in value] if isinstance(value, list) else []


def _run_row(project, agent, name, run_dir, started, ended, trigger, outcome, items, taken,
             engine=None, model=None) -> dict:
    return {
        "project": project, "agent": agent, "name": name, "runDir": run_dir,
        "started": started, "ended": ended, "trigger": trigger, "outcome": outcome,
        "items": _items(items), "taken": _items(taken),
        "engine": engine, "model": model,
    }


def note_taken(run_dir: Path, item_id: str) -> list[str]:
    """Remember that this run took `item_id`. A second note of the same id leaves the list as it was."""
    meta_path = Path(run_dir) / "meta.json"
    meta = load_json(meta_path, {})
    if not isinstance(meta, dict):
        meta = {}
    taken = _items(meta.get("taken"))
    item_id = str(item_id).zfill(4) if str(item_id).isdigit() else str(item_id)
    if item_id not in taken:
        taken.append(item_id)
        meta["taken"] = taken
        save_json(meta_path, meta)
    return taken


def _taken_index(root: Path) -> dict[str, list[str]]:
    """Run name -> issue ids whose `takenBy` still names that run, from one read of the issues."""
    issues = root / ".ana" / "issues"
    if not issues.is_dir():
        return {}
    try:
        entries = ana_items.items(issues)
    except ana_items.ItemError:
        return {}
    index: dict[str, list[str]] = {}
    for _, meta in entries:
        run_name = meta.get("takenBy")
        if run_name and meta.get("id"):
            index.setdefault(str(run_name), []).append(meta["id"])
    return index


def _taken_by(root: Path, run_name: str, cache: dict | None = None) -> list[str]:
    """Issue ids whose `takenBy` is still this run. A later take of the same item replaces it.

    Pass the same `cache` across calls to read each project's issues once, not once per run.
    """
    if cache is None:
        return list(_taken_index(root).get(run_name, []))
    key = str(root)
    if key not in cache:
        cache[key] = _taken_index(root)
    return list(cache[key].get(run_name, []))


def run_taken(run_dir: Path, cache: dict | None = None, meta: dict | None = None) -> list[str]:
    """The issues this run took, from its own record, or from an item that still names the run."""
    if meta is None:
        meta = load_json(Path(run_dir) / "meta.json", {})
    taken = _items(meta.get("taken")) if isinstance(meta, dict) else []
    if taken:
        return taken
    path = Path(run_dir)
    root = path.parents[2] if len(path.parents) > 2 else None
    return _taken_by(root, path.name, cache) if root is not None else []


def mark_looked(run_dir: Path, now: datetime | None = None) -> str:
    """Record that this run has been looked at. The file is the mark; reap does not rewrite it."""
    run_dir = Path(run_dir)
    if not (run_dir / "meta.json").is_file():
        raise AutopilotError(f"no run at {run_dir}")
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    (run_dir / "looked").write_text(stamp + "\n")
    return stamp


def list_runs(registry: Path, state: dict, limit: int = 8, now: datetime | None = None) -> dict:
    """Running runs, the ones that need a look, then the newest finished ones.

    Needs a look: failed or lost, started within the last day, and not yet marked looked.
    A run the daemon still lists is treated as finished once its `exit_code` is on disk, using that
    file's mtime as `ended` until the reap stamps `meta.json`. A folder with no exit and no end stays
    out until it ends.
    """
    moment = now or datetime.now()
    taken_cache: dict = {}
    running = []
    running_dirs = set()
    pending_reap_dirs = set()
    for run in state.get("running") or []:
        run_dir = str(run.get("runDir") or "")
        if run_dir and _run_exit_code(Path(run_dir)) is not None:
            pending_reap_dirs.add(_resolved(run_dir))
            continue
        if run_dir:
            running_dirs.add(_resolved(run_dir))
        meta = load_json(Path(run_dir) / "meta.json", {}) if run_dir else {}
        if not isinstance(meta, dict):
            meta = {}
        running.append(_run_row(
            run.get("project"), run.get("agent"), Path(run_dir).name, run_dir,
            run.get("started"), None, run.get("trigger"), "running", run.get("items"),
            run_taken(Path(run_dir), taken_cache, meta=meta) if run_dir else [],
            engine=meta.get("engine") or run.get("engine") or None,
            model=meta.get("model") or run.get("model") or None,
        ))
    finished = []
    for _project, root in registry_projects(registry):
        runs = root / ".ana" / "runs"
        if not runs.is_dir():
            continue
        for run_dir in runs.iterdir():
            if not run_dir.is_dir() or not (run_dir / "meta.json").is_file():
                continue
            resolved_dir = _resolved(str(run_dir))
            if resolved_dir in running_dirs:
                continue
            meta = load_json(run_dir / "meta.json", {})
            if not isinstance(meta, dict):
                meta = {}
            exit_file = run_dir / "exit_code"
            exit_code = _run_exit_code(run_dir)
            outcome = run_outcome(meta, exit_code, (run_dir / "report.md").is_file())
            if outcome == "running":
                continue
            ended = meta.get("ended")
            if not ended and resolved_dir in pending_reap_dirs:
                ended = _ended_at(exit_file, moment).isoformat(timespec="seconds")
            finished.append(_run_row(
                meta.get("project"), meta.get("agent"), run_dir.name, str(run_dir),
                meta.get("started"), ended, meta.get("trigger"), outcome, meta.get("items"),
                run_taken(run_dir, taken_cache, meta=meta),
                engine=meta.get("engine") or None,
                model=meta.get("model") or None,
            ))
            if meta.get("mainCheckoutWrites"):
                finished[-1]["cause"] = checkout_write_reason(meta["mainCheckoutWrites"])
            elif meta.get("dirtiedMainCheckout"):
                finished[-1]["cause"] = checkout_dirt_reason(meta["dirtiedMainCheckout"])
    finished.sort(key=lambda row: (row.get("ended") or row.get("started") or "", row.get("name") or ""), reverse=True)
    needs = []
    for row in finished:
        if row["outcome"] not in ("failed", "lost") or not row.get("started"):
            continue
        try:
            started = datetime.fromisoformat(row["started"])
        except ValueError:
            continue
        if timedelta(0) <= moment - started < timedelta(days=1) and not (Path(row["runDir"]) / "looked").is_file():
            needs.append(row)
    return {"needsLook": needs, "running": running, "latest": finished[:limit]}


DIGESTED_FILE = "digested"


def _one_line(text: str, limit: int = 160) -> str:
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return ""
    return collapsed if len(collapsed) <= limit else collapsed[:limit].rstrip() + "…"


def run_cause(run_dir: Path, outcome: str | None = None, exit_code: str | None = None) -> str:
    """One-line cause for a failed or lost run: report.md -> output.json -> stderr.log -> fallback."""
    meta = load_json(run_dir / "meta.json", {})
    if isinstance(meta, dict) and meta.get("mainCheckoutWrites"):
        return _one_line(checkout_write_reason(meta["mainCheckoutWrites"]))
    if isinstance(meta, dict) and meta.get("dirtiedMainCheckout"):
        return _one_line(checkout_dirt_reason(meta["dirtiedMainCheckout"]))
    report_path = run_dir / "report.md"
    if report_path.is_file():
        try:
            bit = _first_paragraph(report_path.read_text(errors="replace"), limit=200)
        except OSError:
            bit = ""
        line = _one_line(bit)
        if line:
            return line
    result = _one_line(engine_result(run_dir))
    if result:
        return result
    out_path = run_dir / "output.json"
    if out_path.is_file():
        try:
            raw_out = out_path.read_text(errors="replace")
        except OSError:
            raw_out = ""
        errors = _json_errors(raw_out)
        if not errors and raw_out.strip():
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, dict) and isinstance(parsed.get("errors"), list):
                    errors = [str(e) for e in parsed["errors"] if isinstance(e, str) and e.strip()]
            except json.JSONDecodeError:
                pass
        if errors:
            line = _one_line("; ".join(errors))
            if line:
                return line
    stderr_path = run_dir / "stderr.log"
    if stderr_path.is_file():
        try:
            lines = [ln.strip() for ln in stderr_path.read_text(errors="replace").splitlines() if ln.strip()]
        except OSError:
            lines = []
        if lines:
            return _one_line(lines[-1])
    if exit_code == "0":
        return "exit 0 without report.md"
    if exit_code is not None:
        return f"exit {exit_code}, ended with no output"
    if outcome == "lost":
        return "lost (ended with no exit code)"
    return "ended with no output"


def read_digested(run_dir: Path) -> dict | None:
    """Return the digest receipt recorded on `run_dir`, or None when missing/invalid."""
    path = Path(run_dir) / DIGESTED_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    entry = data.get("entry")
    if not isinstance(entry, str) or not entry.strip() or entry.startswith("error:"):
        return None
    return data


def mark_digested(
    run_dir: Path, entry_id: str, outcome: str, exit_code: str | None, now: datetime | None = None,
) -> dict:
    """Record the digest inbox entry id on `run_dir` (sibling of meta.json and looked)."""
    run_dir = Path(run_dir)
    if not (run_dir / "meta.json").is_file():
        raise AutopilotError(f"no run at {run_dir}")
    record = {
        "entry": entry_id,
        "at": (now or datetime.now()).isoformat(timespec="seconds"),
        "outcome": outcome,
        "exitCode": exit_code,
    }
    (run_dir / DIGESTED_FILE).write_text(json.dumps(record, indent=2) + "\n")
    return record


def is_run_digested(run_dir: Path, outcome: str, exit_code: str | None) -> bool:
    """True when this run already has a recorded digest entry for the same outcome and exit code."""
    rec = read_digested(run_dir)
    if rec is None:
        return False
    return rec.get("outcome") == outcome and rec.get("exitCode") == exit_code


def _run_exit_code(run_dir: Path) -> str | None:
    exit_file = run_dir / "exit_code"
    if not exit_file.is_file():
        return None
    try:
        return exit_file.read_text().strip()
    except OSError:
        return None


def needs_a_look_undigested(
    registry: Path, state: dict, now: datetime | None = None, *, projects: list[str] | None = None,
) -> list[dict]:
    """Current needs-a-look runs (failed or lost, <24h, not marked looked) that have not been digested."""
    snapshot = list_runs(registry, state, now=now)
    allowed = set(projects) if projects else None
    pending: list[dict] = []
    for row in snapshot.get("needsLook") or []:
        if allowed is not None and row.get("project") not in allowed:
            continue
        run_dir = Path(row["runDir"])
        exit_code = _run_exit_code(run_dir)
        if is_run_digested(run_dir, row["outcome"], exit_code):
            continue
        pending.append({
            **row,
            "exitCode": exit_code,
            "cause": run_cause(run_dir, outcome=row["outcome"], exit_code=exit_code),
        })
    return pending


def _format_run_window(started: str | None, ended: str | None) -> str:
    if not started:
        return "time unknown"
    start_short = started.replace("T", " ")[:16]
    if not ended:
        return start_short
    end_short = ended.replace("T", " ")[11:16] if ended[:10] == started[:10] else ended.replace("T", " ")[:16]
    return f"{start_short}–{end_short}"


def _format_issue_ids(run: dict) -> str:
    taken = run.get("taken") or []
    if taken:
        noun = "issue" if len(taken) == 1 else "issues"
        return f"{noun} {', '.join(taken)}"
    items = run.get("items") or []
    if items:
        return f"handed {', '.join(items)} (not taken)"
    return ""


def build_needs_a_look_digest(runs: list[dict]) -> dict:
    """Build one readable inbox entry summarizing undigested needs-a-look runs."""
    projects = list(dict.fromkeys(str(r.get("project") or "unknown") for r in runs))
    noun = "run" if len(runs) == 1 else "runs"
    proj_label = ", ".join(projects[:3]) + ("…" if len(projects) > 3 else "")
    title = f"Needs a look: {len(runs)} {noun} ({proj_label})"

    summary_lines = [f"{len(runs)} failed or lost {noun} needing a look:"]
    for row in runs[:15]:
        issue_text = _format_issue_ids(row)
        parts = [row["outcome"]]
        if issue_text:
            parts.append(issue_text)
        parts.append(_format_run_window(row.get("started"), row.get("ended")))
        summary_lines.append(f"- {row['project']}/{row['agent']} ({', '.join(parts)}) — {row['cause']}")
    if len(runs) > 15:
        summary_lines.append(f"- … and {len(runs) - 15} more (see detail)")

    detail_lines = [
        "Runs in `needs a look` stay there until marked looked (`ana runs look <project>/<name>` or the Now page).",
        "",
    ]
    look_refs = []
    for row in runs:
        issue_text = _format_issue_ids(row) or "none"
        exit_part = f" (exit {row['exitCode']})" if row.get("exitCode") is not None else ""
        when = _format_run_window(row.get("started"), row.get("ended"))
        detail_lines.append(f"- **{row['project']}/{row['agent']}** — `{row['outcome']}`{exit_part} · {issue_text} · {when}")
        detail_lines.append(f"  - Cause: {row['cause']}")
        detail_lines.append(f"  - Run: `{row['runDir']}`")
        look_refs.append(f"{row['project']}/{row['name']}")
    detail_lines.extend(["", "Mark looked after checking:", f"`ana runs look {' '.join(look_refs)}`"])

    entry: dict = {
        "title": title,
        "summary": "\n".join(summary_lines),
        "detail": "\n".join(detail_lines) + "\n",
        "priority": "normal",
    }
    if len(runs) == 1:
        entry["source"] = {"kind": "file", "ref": runs[0]["runDir"]}
    return entry


def digest_needs_a_look(
    config: dict,
    state: dict,
    registry: Path,
    now: datetime | None = None,
    *,
    projects: list[str] | None = None,
    dry_run: bool = False,
) -> dict:
    """Summarize undigested needs-a-look runs into one inbox post and record the entry id on each run.

    Preserves manual `looked` status. If posting fails, no run is marked digested so a later pass retries.
    """
    moment = now or datetime.now()
    pending = needs_a_look_undigested(registry, state, moment, projects=projects)
    if not pending:
        return {"posted": False, "reason": "nothing new", "count": 0, "runs": [], "projects": list(projects or [])}

    entry = build_needs_a_look_digest(pending)
    run_dirs = [r["runDir"] for r in pending]
    if dry_run:
        return {"posted": False, "dryRun": True, "count": len(pending), "runs": run_dirs, "entryPayload": entry}

    if not config.get("inbox"):
        return {"posted": False, "error": "no inbox command configured", "count": len(pending), "runs": run_dirs}

    first_dir = Path(pending[0]["runDir"])
    cwd = first_dir.parents[2] if len(first_dir.parents) > 2 else HERE.parent
    posted = post_entry(config, cwd, entry)
    if posted.startswith("error:"):
        log_event(config, {"event": "runs.digest.error", "count": len(pending), "runs": run_dirs, "error": posted})
        return {"posted": False, "error": posted, "count": len(pending), "runs": run_dirs}

    for row in pending:
        mark_digested(Path(row["runDir"]), posted, row["outcome"], row.get("exitCode"), now=moment)
    log_event(config, {"event": "runs.digest", "entry": posted, "count": len(pending), "runs": run_dirs})
    return {"posted": True, "entry": posted, "count": len(pending), "runs": run_dirs, "title": entry["title"]}


def scheduled_digest(
    config: dict, state: dict, registry: Path, now: datetime, dry_run: bool = False,
) -> dict | None:
    """Run the scheduled needs-a-look inbox digest when configured and due."""
    digest_cfg = config.get("digest")
    if not isinstance(digest_cfg, dict) or digest_cfg.get("enabled") is False:
        return None
    schedule = digest_cfg.get("schedule")
    if not schedule:
        return None
    try:
        cron = Cron(expand_schedule(str(schedule)))
    except CronError as err:
        if not dry_run:
            log_event(config, {"event": "runs.digest.error", "error": f"bad schedule: {err.message}"})
        return {"posted": False, "error": f"bad schedule: {err.message}"}

    previous = state.get("lastDigest")
    if previous is None:
        if not dry_run:
            state["lastDigest"] = now.isoformat(timespec="seconds")
        return None

    retry_at = state.get("digestRetryAt")
    if retry_at:
        try:
            if now < datetime.fromisoformat(retry_at):
                return None
        except ValueError:
            pass
    else:
        due = cron.last_at_or_before(now, datetime.fromisoformat(previous))
        if due is None:
            return None

    raw_projects = digest_cfg.get("projects")
    projects = [str(p) for p in raw_projects] if isinstance(raw_projects, list) and raw_projects else None
    result = digest_needs_a_look(config, state, registry, now, projects=projects, dry_run=dry_run)
    if not dry_run:
        if result.get("error"):
            state["digestRetryAt"] = (now + timedelta(minutes=15)).isoformat(timespec="seconds")
        else:
            state.pop("digestRetryAt", None)
            state["lastDigest"] = now.isoformat(timespec="seconds")
    return result


def poll_runs(registry: Path, state_path: Path, limit: int, interval: float, sleep, emit, rounds: int | None = None,
              config: dict | None = None) -> None:
    """Emit a snapshot now, then again whenever the list changes. `rounds` stops a test.

    With `config`, each snapshot also carries the intensity, so a change of level alone is emitted too.
    """
    previous = None
    n = 0
    while rounds is None or n < rounds:
        state = load_json(state_path, empty_state())
        if not isinstance(state, dict):
            state = empty_state()
        snapshot = list_runs(registry, state, limit)
        if config is not None:
            snapshot["intensity"] = intensity_now(config, state, datetime.now())
        encoded = json.dumps(snapshot, sort_keys=True)
        if encoded != previous:
            emit(snapshot)
            previous = encoded
        n += 1
        if rounds is not None and n >= rounds:
            return
        sleep(interval)


def _ndjson_objects(lines: Iterable[str]) -> Iterator[dict]:
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            yield row


def _stream_result(row: dict) -> dict | None:
    """Cursor writes the result fields on the event, Antigravity nests them."""
    if row.get("type") == "result":
        return row
    if row.get("event") == "result" and isinstance(row.get("result"), dict):
        return row["result"]
    return None


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _extract_cost(out: dict, usage: dict):
    for candidate in (
        out.get("total_cost_usd"),
        out.get("totalCostUsd"),
        out.get("cost_usd"),
        out.get("costUsd"),
        usage.get("total_cost_usd"),
        usage.get("cost_usd"),
        usage.get("costUsd"),
    ):
        n = _num(candidate)
        if n is not None:
            return n
    model_usage = out.get("modelUsage")
    if isinstance(model_usage, dict):
        total, found = 0.0, False
        for entry in model_usage.values():
            if not isinstance(entry, dict):
                continue
            c = _num(entry.get("costUSD"))
            if c is None:
                c = _num(entry.get("costUsd"))
            if c is None:
                c = _num(entry.get("cost_usd"))
            if c is not None:
                total += c
                found = True
        if found:
            return round(total, 9)
    return None


def _usage_dict(usage: dict, out: dict, turns, duration) -> dict:
    duration_ms = _num(out.get("duration_ms"))
    if duration_ms is None and _num(out.get("duration_seconds")) is not None:
        duration_ms = round(float(out["duration_seconds"]) * 1000)

    def pick(mapping: dict, *keys: str, default=0):
        for key in keys:
            n = _num(mapping.get(key))
            if n is not None:
                return n
        return default

    return {
        "inputTokens": pick(usage, "input_tokens", "inputTokens"),
        "cacheCreationTokens": pick(usage, "cache_creation_input_tokens", "cache_write_input_tokens", "cacheWriteTokens"),
        "cacheReadTokens": pick(usage, "cache_read_input_tokens", "cached_input_tokens", "cache_read_tokens", "cacheReadTokens"),
        "outputTokens": pick(usage, "output_tokens", "outputTokens"),
        "costUsd": _extract_cost(out, usage),
        "turns": out.get("num_turns", out.get("turns")) if turns is None else turns,
        "durationMs": duration_ms if duration is None else duration,
    }


def _dsh_usage(text: str) -> dict | None:
    """DeepSeek Harness writes newline-delimited events; the last step carries camelCase usage."""
    last_row, turns, cost = None, 0, None
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("phase") == "turn_end":
            turns += 1
        if isinstance(row.get("usage"), dict):
            last_row = row
        row_cost = _extract_cost(row, row.get("usage") if isinstance(row.get("usage"), dict) else {})
        if row_cost is not None:
            cost = row_cost
    if last_row is None and cost is None:
        return None
    usage = last_row["usage"] if last_row is not None else {}
    result = _usage_dict(usage, last_row or {}, turns or None, None)
    if cost is not None and result["costUsd"] is None:
        result["costUsd"] = cost
    return result


def run_usage(run_dir: Path) -> dict | None:
    """Tokens, cost, turns and duration from the engine's JSON result, when it wrote one.

    Claude and older Cursor and Antigravity runs write one object. The other runs write newline-delimited events.
    """
    try:
        text = (run_dir / "output.json").read_text()
    except OSError:
        return None
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        out = None
    if isinstance(out, dict):
        u = out.get("usage")
        if isinstance(u, dict) or _extract_cost(out, {}) is not None:
            return _usage_dict(u if isinstance(u, dict) else {}, out, None, None)
    if '"type":"session"' in text.replace(" ", "") or "\"type\": \"session\"" in text:
        dsh = _dsh_usage(text)
        if dsh is not None:
            return dsh
    last, turns, result = None, 0, None
    rows = (out,) if isinstance(out, dict) else _ndjson_objects(text.splitlines())
    for row in rows:
        if row.get("type") == "turn.completed" and isinstance(row.get("usage"), dict):
            last, turns = row, turns + 1
        final = _stream_result(row)
        if final is not None:
            result = final
    if last is not None:
        return _usage_dict(last["usage"], last, turns, None)
    if result is not None:
        usage = result.get("usage")
        if isinstance(usage, dict) or _extract_cost(result, {}) is not None:
            return _usage_dict(usage if isinstance(usage, dict) else {}, result, None, None)
    return None


# Finished ana dispatches are archived per engine so they leave the session lists Tiago browses.
# Claude: Cursor Agents-window flag (transcript untouched). Cursor: composerHeaders / chat meta.
# Codex: `codex archive`. `ANA_AGENTS_WINDOW_DB=off` (or empty) disables every engine's archive.
AGENTS_WINDOW_REGISTRY = "glass.claudeCodeSessionRegistry.v1"


def session_archive_enabled() -> bool:
    """False when archiving is turned off for tests or an explicit opt-out."""
    override = os.environ.get("ANA_AGENTS_WINDOW_DB")
    return override not in ("", "off")


def agents_window_db() -> Path | None:
    """Where Cursor keeps Agents-window state, or None when archiving is off.

    `ANA_AGENTS_WINDOW_DB=off` (or empty) skips archive for every engine. Any other value is the
    database path for Claude/Cursor writes. Unset uses Cursor's own database on this Mac.
    """
    if not session_archive_enabled():
        return None
    override = os.environ.get("ANA_AGENTS_WINDOW_DB")
    if override is not None:
        return Path(override)
    return Path.home() / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"


def agents_window_key(cwd: str, session_id: str) -> str:
    return json.dumps({"cwd": cwd, "sessionId": session_id}, separators=(",", ":"), ensure_ascii=False)


def archive_agents_window(cwd: str, session_id: str) -> str:
    """Hide this Claude session from the Agents window. Returns a short status. Never raises.

    `archived` means the flag was written, `already` means it was set, `skipped` means archiving
    is off, `missing` means Cursor's database is not there. Anything else starts with `error:`.
    """
    path = agents_window_db()
    if path is None:
        return "skipped"
    if not path.is_file():
        return "missing"
    key = agents_window_key(cwd, session_id)
    try:
        import sqlite3
        con = sqlite3.connect(path, timeout=5)
    except sqlite3.Error as exc:
        return f"error: {exc}"
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT value FROM ItemTable WHERE key = ?", (AGENTS_WINDOW_REGISTRY,)
        ).fetchone()
        if row is None:
            registry: dict = {"archivedSessions": {}, "composerAssociations": {}}
        else:
            registry = json.loads(row[0])
        archived = registry.setdefault("archivedSessions", {})
        if archived.get(key) is True:
            con.rollback()
            return "already"
        archived[key] = True
        registry.setdefault("composerAssociations", {})
        payload = json.dumps(registry, separators=(",", ":"), ensure_ascii=False)
        if row is None:
            con.execute(
                "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                (AGENTS_WINDOW_REGISTRY, payload),
            )
        else:
            con.execute(
                "UPDATE ItemTable SET value = ? WHERE key = ?",
                (payload, AGENTS_WINDOW_REGISTRY),
            )
        con.commit()
        return "archived"
    except (OSError, sqlite3.Error, json.JSONDecodeError, TypeError, KeyError) as exc:
        try:
            con.rollback()
        except sqlite3.Error:
            pass
        return f"error: {exc}"
    finally:
        con.close()


def archive_cursor_session(session_id: str) -> str:
    """Hide a Cursor-engine chat from the Agents window when Cursor has indexed it. Never raises."""
    path = agents_window_db()
    if path is None:
        return "skipped"
    if not path.is_file():
        return "missing"
    now_ms = int(datetime.now().timestamp() * 1000)
    try:
        import sqlite3
        con = sqlite3.connect(path, timeout=5)
    except sqlite3.Error as exc:
        return f"error: {exc}"
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT isArchived, value FROM composerHeaders WHERE composerId = ?",
            (session_id,),
        ).fetchone()
        if row is not None:
            was_archived, raw = row
            if was_archived:
                con.rollback()
                return "already"
            try:
                header = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                header = {}
            if not isinstance(header, dict):
                header = {}
            header["isArchived"] = True
            header["archivedAt"] = now_ms
            con.execute(
                "UPDATE composerHeaders SET isArchived = 1, value = ?, lastUpdatedAt = ? WHERE composerId = ?",
                (json.dumps(header, separators=(",", ":"), ensure_ascii=False), now_ms, session_id),
            )
            con.commit()
            return "archived"
        con.rollback()
    except (OSError, sqlite3.Error, TypeError) as exc:
        try:
            con.rollback()
        except sqlite3.Error:
            pass
        return f"error: {exc}"
    finally:
        con.close()
    # Headless `agent -p` chats often never get a composerHeaders row. Mark the on-disk chat meta
    # so a later Agents-window import can treat it as archived.
    metas = list((Path.home() / ".cursor" / "chats").glob(f"*/{session_id}/meta.json"))
    if not metas:
        return "missing"
    meta_path = metas[0]
    try:
        chat_meta = json.loads(meta_path.read_text())
        if not isinstance(chat_meta, dict):
            chat_meta = {}
        if chat_meta.get("isArchived") is True:
            return "already"
        chat_meta["isArchived"] = True
        chat_meta["archivedAt"] = now_ms
        meta_path.write_text(json.dumps(chat_meta, indent=2, ensure_ascii=False) + "\n")
        return "archived"
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        return f"error: {exc}"


def archive_codex_session(session_id: str) -> str:
    """Move a Codex thread into ~/.codex/archived_sessions via `codex archive`. Never raises."""
    if not session_archive_enabled():
        return "skipped"
    archived_dir = Path.home() / ".codex" / "archived_sessions"
    if archived_dir.is_dir() and any(session_id in path.name for path in archived_dir.iterdir()):
        return "already"
    import subprocess
    try:
        proc = subprocess.run(
            [resolve_tool("codex"), "archive", session_id],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"error: {exc}"
    if proc.returncode == 0:
        return "archived"
    if archived_dir.is_dir() and any(session_id in path.name for path in archived_dir.iterdir()):
        return "already"
    detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
    return f"error: {detail}"


def note_agents_window(meta: dict, run: dict) -> None:
    """Archive this run's own engine session, and record the status on the run.

    Only a session that belongs to this ana run is archived: the launch id on `meta` must match
    the run, then the engine-native id (Claude's launch id, Cursor's `session_id`, Codex's
    `thread_id`) is the one that is flagged.
    """
    launch_id = run.get("sessionId")
    if not launch_id or str(meta.get("sessionId") or "") != str(launch_id):
        return
    try:
        run_dir = Path(run["runDir"])
        cwd = str(run_dir.parents[2])  # <project>/.ana/runs/<stamp>
    except (KeyError, IndexError, TypeError):
        return
    engine = meta.get("engine", "claude")
    if engine in CLAUDE_FAMILY:
        result = archive_agents_window(cwd, str(launch_id))
    elif engine == "cursor":
        engine_id = cursor_session_id(run_dir) or str(launch_id)
        if engine_id != str(launch_id):
            meta["engineSessionId"] = engine_id
        result = archive_cursor_session(engine_id)
    elif engine == "codex":
        engine_id = codex_thread_id(run_dir) or str(launch_id)
        if engine_id != str(launch_id):
            meta["engineSessionId"] = engine_id
        result = archive_codex_session(engine_id)
    elif engine in ("agy", "dsh"):
        engine_id = engine_session_id(run_dir, normalize_engine(engine))
        if engine_id:
            meta["engineSessionId"] = engine_id
        result = f"skipped: engine {engine}"
    else:
        result = f"skipped: engine {engine}"
    if result != "skipped":
        meta["agentsWindow"] = result


def codex_thread_id(run_dir: Path) -> str | None:
    """The session id Codex assigned, from its `thread.started` event. Claude's result has none."""
    try:
        lines = (run_dir / "output.json").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("type") == "thread.started" and row.get("thread_id"):
            return str(row["thread_id"])
    return None


def cursor_session_id(run_dir: Path) -> str | None:
    """The chat id Cursor's `agent` assigned, from the run's JSON result `session_id`."""
    try:
        text = (run_dir / "output.json").read_text().strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        parsed = json.loads(text)
        candidates = [parsed] if isinstance(parsed, dict) else []
    except json.JSONDecodeError:
        candidates = list(_ndjson_objects(text.splitlines()))
    for row in reversed(candidates):
        sid = row.get("session_id") or row.get("sessionId")
        if sid:
            return str(sid)
    return None


def engine_result(run_dir: Path) -> str:
    """The engine's final message: Codex's last-message file, or the `result` field of Claude's JSON."""
    last = run_dir / "last_message.md"
    try:
        text = last.read_text().strip()
    except OSError:
        text = ""
    if text:
        return text
    try:
        raw = (run_dir / "output.json").read_text()
    except OSError:
        return ""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        for row in _ndjson_objects(reversed(raw.splitlines())):
            result = _stream_result(row)
            if result is not None:
                return str(result.get("result") or result.get("response") or "").strip()
        return dsh_final_text(run_dir)
    if isinstance(parsed, dict):
        result = _stream_result(parsed)
        if result is None:
            result = parsed
        return str(result.get("result") or result.get("response") or "").strip()
    return ""


def dsh_final_text(run_dir: Path) -> str:
    """The `final` event's text from a DeepSeek Harness run's newline-delimited output."""
    try:
        lines = (run_dir / "output.json").read_text().splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("type") == "final":
            return str(row.get("text") or "").strip()
    return ""


def engine_session_id(run_dir: Path, engine: str) -> str | None:
    """The session id the engine assigned: Antigravity's conversation id, or DSH's first event.

    Claude's is the one ana chose; Codex and Cursor have their own readers.
    """
    try:
        text = (run_dir / "output.json").read_text()
    except OSError:
        return None
    if engine == "agy":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            rows = _ndjson_objects(reversed(text.splitlines()))
        else:
            rows = iter((parsed,)) if isinstance(parsed, dict) else iter(())
        for row in rows:
            result = _stream_result(row) or row
            sid = result.get("conversation_id") or row.get("conversation_id")
            if sid:
                return str(sid)
        return None
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("sessionId"):
            return str(row["sessionId"])
    return None


def dispatch_log_path(config: dict | None) -> Path | None:
    """The configured dispatch log path, resolved relative to this folder, or None."""
    if not config or not config.get("dispatchLog"):
        return None
    path = Path(config["dispatchLog"])
    return path if path.is_absolute() else HERE / path


def open_dispatch_log(config: dict):
    """Open the configured dispatch log for append, relative to this folder."""
    path = dispatch_log_path(config)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("a")


def log_event(config: dict | None, event: dict) -> None:
    """Append one event to the dispatch log named by `dispatchLog` (relative to this folder)."""
    if not config or not config.get("dispatchLog"):
        return
    line = {"ts": datetime.now().isoformat(timespec="seconds"), **event}
    with open_dispatch_log(config) as fh:
        fh.write(json.dumps(line) + "\n")


def drift_path(config: dict | None) -> Path | None:
    """Where `drift_projects` writes its observations (`driftFile`, or sibling of `dispatchLog`)."""
    if not config:
        return None
    raw = config.get("driftFile")
    if raw:
        path = Path(raw)
        return path if path.is_absolute() else HERE / path
    if config.get("dispatchLog"):
        path = Path(config["dispatchLog"])
        path = path if path.is_absolute() else HERE / path
        return path.with_name("drift.json")
    return None


def _drift_one(base_cmd: list[str], project: str, root: Path, checked_at: str, templates_dir: str | None = None) -> dict:
    import subprocess

    cmd = [*base_cmd, "agent", "drift", "--all", "--dir", str(root), "--json"]
    if templates_dir:
        cmd += ["--templates", templates_dir]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as err:
        return {
            "project": project,
            "root": str(root),
            "agents": [],
            "error": str(err),
            "checkedAt": checked_at,
        }
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        tail = f": {detail.splitlines()[-1]}" if detail else ""
        return {
            "project": project,
            "root": str(root),
            "agents": [],
            "error": f"drift exited {proc.returncode}{tail}",
            "checkedAt": checked_at,
        }
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as err:
        detail = (proc.stderr or proc.stdout or "").strip()
        msg = f"invalid drift output: {err}" + (f" ({detail.splitlines()[-1]})" if detail else "")
        return {
            "project": project,
            "root": str(root),
            "agents": [],
            "error": msg,
            "checkedAt": checked_at,
        }
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        return {
            "project": project,
            "root": str(root),
            "agents": [],
            "error": "drift output missed expected fields",
            "checkedAt": checked_at,
        }
    return {
        "project": project,
        "root": data.get("root", str(root)),
        "agents": data["agents"],
        "checkedAt": checked_at,
    }


def drift_projects(config: dict | None, registry: Path, now: datetime, path: Path | None = None) -> dict | None:
    """Run `ana agent drift --all --json` for every registered project and save the results to `drift.json`."""
    target = path or drift_path(config)
    if target is None:
        return None
    checked_at = now.isoformat(timespec="seconds")
    raw_cmd = config.get("driftCmd") if config else None
    base_cmd = list(raw_cmd) if raw_cmd else [sys.executable, str(HERE.parent / "cli" / "ana")]
    templates_dir = str(config["templatesDir"]) if config and config.get("templatesDir") else None
    projects = {}
    for project, root in registry_projects(registry):
        projects[project] = _drift_one(base_cmd, project, root, checked_at, templates_dir=templates_dir)
    payload = {"checkedAt": checked_at, "projects": projects}
    save_json(target, payload)
    return payload


def validate_path(config: dict | None) -> Path | None:
    """Where `validate_projects` writes its observations (`validateFile`, or sibling of `dispatchLog`)."""
    if not config:
        return None
    raw = config.get("validateFile")
    if raw:
        path = Path(raw)
        return path if path.is_absolute() else HERE / path
    if config.get("dispatchLog"):
        path = Path(config["dispatchLog"])
        path = path if path.is_absolute() else HERE / path
        return path.with_name("validate.json")
    return None


def _validate_one(base_cmd: list[str], project: str, root: Path, registry: Path, checked_at: str) -> dict:
    import subprocess

    cmd = [*base_cmd, "validate", "--dir", str(root), "--registry", str(registry), "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as err:
        return {
            "project": project,
            "root": str(root),
            "ok": False,
            "problems": [],
            "error": str(err),
            "checkedAt": checked_at,
        }
    if proc.returncode not in (0, 1):
        detail = (proc.stderr or proc.stdout or "").strip()
        tail = f": {detail.splitlines()[-1]}" if detail else ""
        return {
            "project": project,
            "root": str(root),
            "ok": False,
            "problems": [],
            "error": f"validate exited {proc.returncode}{tail}",
            "checkedAt": checked_at,
        }
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as err:
        detail = (proc.stderr or proc.stdout or "").strip()
        msg = f"invalid validate output: {err}" + (f" ({detail.splitlines()[-1]})" if detail else "")
        return {
            "project": project,
            "root": str(root),
            "ok": False,
            "problems": [],
            "error": msg,
            "checkedAt": checked_at,
        }
    if not isinstance(data, dict) or not isinstance(data.get("problems"), list) or not isinstance(data.get("ok"), bool):
        return {
            "project": project,
            "root": str(root),
            "ok": False,
            "problems": [],
            "error": "validate output missed expected fields",
            "checkedAt": checked_at,
        }
    return {
        "project": project,
        "root": data.get("root", str(root)),
        "ok": bool(data["ok"]),
        "problems": data["problems"],
        "checkedAt": checked_at,
    }


def validate_projects(config: dict | None, registry: Path, now: datetime, path: Path | None = None) -> dict | None:
    """Run `ana validate --json` for every registered project and save the results to `validate.json`."""
    target = path or validate_path(config)
    if target is None:
        return None
    checked_at = now.isoformat(timespec="seconds")
    raw_cmd = config.get("validateCmd") if config else None
    base_cmd = list(raw_cmd) if raw_cmd else [sys.executable, str(ANA_BIN / "ana")]
    projects = {}
    for project, root in registry_projects(registry):
        projects[project] = _validate_one(base_cmd, project, root, registry, checked_at)
    payload = {"checkedAt": checked_at, "projects": projects}
    save_json(target, payload)
    return payload


_WINDOW_ERRORS = frozenset({"rate_limit", "rate_limit_error"})
_TOO_LONG = ("prompt_too_long", "prompt is too long", "context_length", "maximum context", "token limit", "too many tokens")
_RESET = re.compile(r"resets ([A-Za-z]+ \d+ at \d+(?::\d+)?[ap]m)", re.IGNORECASE)
_TRY_AGAIN = re.compile(
    r"try again at ([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,\s*(\d{4})\s+(\d{1,2}):(\d{2})\s*([ap]m)",
    re.IGNORECASE,
)


def _json_errors(text: str) -> list[str]:
    single_object = True
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        single_object = False
        rows = _ndjson_objects(text.splitlines())
    else:
        rows = iter((parsed,)) if isinstance(parsed, dict) else iter(())
    found: list[str] = []
    for row in rows:
        if isinstance(row.get("error"), str):
            found.append(row["error"])
        result = _stream_result(row)
        if result is None or (single_object and result is row):
            continue
        if result is not row and isinstance(result.get("error"), str):
            found.append(result["error"])
        if isinstance(result.get("errors"), list):
            found.extend(error for error in result["errors"] if isinstance(error, str) and error.strip())
    return found


def reset_from(text: str, now: datetime) -> datetime | None:
    again = _TRY_AGAIN.search(text)
    if again:
        month, day, year, hour, minute, ampm = again.groups()
        raw = f"{month.title()} {int(day)} {year} {int(hour)}:{minute} {ampm.upper()}"
        try:
            return datetime.strptime(raw, "%b %d %Y %I:%M %p")
        except ValueError:
            pass
    match = _RESET.search(text)
    if not match:
        return None
    raw = re.sub(r" at ", " ", match.group(1))
    raw = re.sub(r"(\d)([ap]m)", r"\1 \2", raw, flags=re.IGNORECASE)
    stamped = raw.title().replace(" Am", " AM").replace(" Pm", " PM")
    # Python 3.15+ refuses %d without a year (cpython#70647); pin now.year then roll forward.
    for fmt in ("%b %d %I:%M %p", "%b %d %I %p"):
        try:
            parsed = datetime.strptime(f"{stamped} {now.year}", f"{fmt} %Y")
        except ValueError:
            continue
        if parsed < now - timedelta(days=1):
            parsed = parsed.replace(year=now.year + 1)
        return parsed
    return None


def window_failure(run_dir: Path, now: datetime) -> tuple[bool, datetime | None]:
    """True when the run's output says the account window is used up. Too-long prompts are False."""
    meta = load_json(run_dir / "meta.json", {})
    command = meta.get("command") if isinstance(meta, dict) else None
    streamed = isinstance(command, list) and "stream-json" in command
    chunks = []
    for name in ("output.json", "stderr.log"):
        path = run_dir / name
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        if name == "output.json" and streamed:
            # User prompts and tool output can themselves mention limits. Inspect terminal and error events.
            chunks.extend(json.dumps(row) for row in _ndjson_objects(text.splitlines())
                          if _stream_result(row) is not None or isinstance(row.get("error"), str))
        else:
            chunks.append(text)
    text = "\n".join(chunks)
    low = text.lower()
    window = any(err.lower() in _WINDOW_ERRORS for err in _json_errors(text))
    window = window or ("hit your" in low and "limit" in low) or ("rate limit" in low) or ("usage limit" in low)
    if not window:
        return False, None
    return True, reset_from(text, now)


AUTH_HOLD_MINUTES = 60


def _result_objects(text: str) -> list[dict]:
    """The top-level result objects of a Claude Code output.json: the one `--output-format json` object, or
    the `type: result` entries of a JSON array or stream-json lines. Nested tool results are never returned."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        lines = []
        for line in text.splitlines():
            try:
                lines.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return [obj for obj in lines if isinstance(obj, dict) and obj.get("type") == "result"]
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [obj for obj in parsed if isinstance(obj, dict) and obj.get("type") == "result"]
    return []


def auth_failure(run_dir: Path) -> bool:
    """True when Claude Code's own result in output.json says the API refused its credentials
    (`api_error_status` 401 or `api_error_type` `authentication_error`). No text match: a 401 a tool got,
    a wrapper's refusal on stderr, or output that is not JSON are all ordinary failures."""
    path = run_dir / "output.json"
    if not path.is_file():
        return False
    for obj in _result_objects(path.read_text(errors="replace")):
        status = obj.get("api_error_status")
        if status == 401 or str(status) == "401" or obj.get("api_error_type") == "authentication_error":
            return True
    return False


# What a run record in state["running"] carries; meta.json holds the same keys, so a lost run can be rebuilt.
RUN_KEYS = ("project", "agent", "runDir", "sessionId", "started", "trigger", "essential", "engine", "model", "items", "goal", "pid")


def adopt_orphans(state: dict, registry: Path, config: dict | None = None) -> list[dict]:
    """Track again a run the state lost: one launched (its meta.json has a pid) and never reaped (no `ended`),
    with no entry in state["running"]. A daemon or a manual run stopped or crashed between a launch and its
    save leaves one (every writer holds the state lock from 0175, so a save no longer loses a race with
    another's); unadopted, its item stays in progress for good. Reaping
    an adopted run then settles it like any other: items put back, inbox post, run.end."""
    known = {r.get("runDir") for r in state.get("running", [])}
    adopted = []
    for project, root in registry_projects(registry):
        for meta_path in sorted((root / ".ana" / "runs").glob("*/meta.json")):
            run_dir = str(meta_path.parent)
            if run_dir in known:
                continue
            meta = load_json(meta_path, {})
            if not isinstance(meta, dict) or "ended" in meta or not meta.get("pid"):
                continue
            run = {key: meta[key] for key in RUN_KEYS if key in meta}
            run.update(runDir=run_dir, project=meta.get("project", project), agent=meta.get("agent", meta_path.parent.name.split("-", 2)[-1]))
            state.setdefault("running", []).append(run)
            known.add(run_dir)
            adopted.append(run)
            log_event(config, {"event": "run.adopted", "project": run["project"], "agent": run["agent"], "runDir": run_dir,
                               "pid": run["pid"], "alive": pid_alive(int(run["pid"]))})
    return adopted


# Set by a tick while it holds the state lock (update_state): saves the state at once, under that lock and
# without taking it again, so a run is on disk from its launch, not only at the tick's end.
persist_state = None


def _ended_at(exit_file: Path, now: datetime) -> datetime:
    """Exit time from `exit_code`'s mtime when present and not ahead of `now`, else `now`."""
    if not exit_file.is_file():
        return now
    try:
        mtime = datetime.fromtimestamp(exit_file.stat().st_mtime)
    except OSError:
        return now
    return mtime if mtime <= now else now


def reap(state: dict, config: dict | None = None) -> list[dict]:
    """Drop finished runs from state and stamp their meta.json. Returns the finished ones.

    With a config, each finished run is also posted to the `inbox` command and logged as
    `run.end`, each at most once (meta.json records both).
    """
    still, done = [], []
    for run in state.get("running", []):
        run_dir = Path(run["runDir"])
        exit_file = run_dir / "exit_code"
        if exit_file.is_file() or not pid_alive(run["pid"]):
            meta_path = run_dir / "meta.json"
            meta = load_json(meta_path, {})
            code = exit_file.read_text().strip() if exit_file.is_file() else None
            ended_at = _ended_at(exit_file, datetime.now())
            meta.setdefault("ended", ended_at.isoformat(timespec="seconds"))
            meta["exitCode"] = code
            thread_id = codex_thread_id(run_dir)
            if thread_id:
                meta["sessionId"] = thread_id
                run["sessionId"] = thread_id
            usage = run_usage(run_dir)
            if usage:
                meta["usage"] = usage
            before = meta.pop("mainCheckoutDirtBaseline", None)
            if before is not None:
                after = checkout_dirt(run_dir.parents[2])
                if after is not None:
                    changes = {path: value for path, value in after.items() if before.get(path) != value}
                    if changes:
                        meta["dirtiedMainCheckout"] = sorted(changes)
                        meta["mainCheckoutDirtFingerprints"] = changes
                        writes = main_checkout_writes(run_dir, meta, meta["dirtiedMainCheckout"])
                        if writes:
                            meta["mainCheckoutWrites"] = writes
            if config is not None:
                settle_claims(config, run, meta, state)
            settle_items(config or {}, run, meta)
            if config and config.get("inbox") and "inboxPost" not in meta:
                meta["inboxPost"] = post_to_inbox(config, run, meta)
                if meta.get("dirtiedMainCheckout") and str(meta["inboxPost"]).startswith("ib-"):
                    mark_digested(run_dir, meta["inboxPost"], run_outcome(meta, code, True), code)
            # Checkout alerts affect the review queue; engine outcomes still govern dispatch retries.
            outcome = "lost" if code is None else ("finished" if code == "0" and (run_dir / "report.md").is_file() else "failed")
            key = f"{run['project']}/{run['agent']}"
            failures = state.setdefault("failures", {})
            limited = False
            reset_at = None
            denied = False
            if outcome == "failed":
                denied = auth_failure(run_dir)
                if not denied:
                    limited, reset_at = window_failure(run_dir, datetime.fromisoformat(meta["ended"]))
            if outcome == "finished":
                failures.pop(key, None)
            elif denied:
                # The engine refused its credentials: hold that pair for this agent so the next dispatch
                # takes the next fallback, instead of retrying the same broken engine (ana 0178).
                meta["limit"] = "auth"
                model_key = f"{meta.get('engine', 'claude')}/{meta.get('model') or ''}"
                hold = int((config or {}).get("authHoldMinutes", AUTH_HOLD_MINUTES))
                until = datetime.fromisoformat(meta["ended"]) + timedelta(minutes=hold)
                state.setdefault("exhausted", {}).setdefault(key, {})[model_key] = {
                    "at": meta["ended"], "until": until.isoformat(timespec="seconds"), "sawUnavailable": False,
                }
                state.get("lastItems", {}).pop(key, None)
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
            # A run that found the checkout it needed busy is retried later (item_trigger), not counted as failed.
            busy = busy_dirs(run_dir)
            if busy:
                previous = state.setdefault("busy", {}).get(key, {})
                state["busy"][key] = {"count": previous.get("count", 0) + 1, "at": meta["ended"], "dir": busy[0]}
                meta["busy"] = busy
            else:
                state.get("busy", {}).pop(key, None)
            note_agents_window(meta, run)
            if config and config.get("dispatchLog") and not meta.get("endLogged"):
                log_event(config, {
                    "event": "run.end", "project": run["project"], "agent": run["agent"], "runDir": str(run_dir),
                    "sessionId": run.get("sessionId"), "exitCode": code, "outcome": run_outcome(meta, code, (run_dir / "report.md").is_file()),
                    "usage": usage, "inboxPost": meta.get("inboxPost"),
                    **({"items": run["items"]} if run.get("items") else {}),
                    **({"goal": run["goal"]} if run.get("goal") else {}),
                    **({"taken": meta["taken"]} if meta.get("taken") else {}),
                    **({"limit": meta["limit"]} if meta.get("limit") else {}),
                })
                meta["endLogged"] = True
            save_json(meta_path, meta)
            done.append(run)
        else:
            still.append(run)
    state["running"] = still
    if config is not None:
        tend_holds(state, config)
    return done


# The watchdog (ana 0127): every tick, after `reap`, each live run is checked for three fixed signals. A flag
# is recorded in the run's meta.json, logged and posted once; the run is never stopped or changed.
WATCHDOG_DEFAULTS = {"quietMinutes": 20, "longFactor": 3, "longFallbackMinutes": 120, "repeatWindow": 20, "repeatCount": 5}
WATCHDOG_LONG_FLOOR_MINUTES = 30
WATCHDOG_HISTORY = 10
WATCHDOG_MIN_HISTORY = 5
WATCHDOG_TAIL_BYTES = 256 * 1024
STREAMED_ENGINES = frozenset({"codex", "dsh", "cursor", "agy"})
STREAMED_TOOL_ENGINES = frozenset({"codex", "cursor", "agy"})


def watchdog_config(config: dict | None) -> dict:
    """The thresholds: `watchdog` in config.json over the defaults, one key at a time."""
    given = (config or {}).get("watchdog")
    merged = dict(WATCHDOG_DEFAULTS)
    if isinstance(given, dict):
        for key in WATCHDOG_DEFAULTS:
            value = given.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                merged[key] = value
    return merged


def claude_projects_dir() -> Path:
    """Where Claude Code keeps its session transcripts."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "projects"


def claude_transcript(cwd: Path | str, session_id: str) -> Path:
    """The transcript Claude Code writes while a session runs: its project folder is the cwd with every
    character that is not a letter or a digit ("/" and "." in practice) turned into "-"."""
    return claude_projects_dir() / re.sub(r"[^A-Za-z0-9]", "-", str(cwd)) / f"{session_id}.jsonl"


WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


def _claude_write_paths(transcript: Path) -> list[str]:
    """Paths named by file-edit tool_use blocks in a Claude-family session transcript."""
    writes: list[str] = []
    try:
        lines = transcript.read_text(errors="replace").splitlines()
    except OSError:
        return writes
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = block.get("name")
            if name not in WRITE_TOOLS:
                continue
            given = block.get("input")
            if not isinstance(given, dict):
                continue
            key = "notebook_path" if name == "NotebookEdit" else "file_path"
            path = given.get(key)
            if isinstance(path, str) and path:
                writes.append(path)
    return writes


def _codex_write_paths(output: Path) -> list[str]:
    """Paths named by completed `file_change` items in a Codex run's output.json."""
    writes: list[str] = []
    try:
        lines = output.read_text(errors="replace").splitlines()
    except OSError:
        return writes
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or row.get("type") != "item.completed":
            continue
        item = row.get("item")
        if not isinstance(item, dict) or item.get("type") != "file_change":
            continue
        changes = item.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if isinstance(change, dict) and isinstance(change.get("path"), str) and change["path"]:
                writes.append(change["path"])
    return writes


def engine_write_record(run_dir: Path, meta: dict) -> tuple[list[str], bool]:
    """The paths the run's own engine record shows it writing, and whether the engine keeps such a record.

    A Claude-family run records file-edit tool calls in its session transcript; a Codex run records
    `file_change` items in output.json. Every other engine, and a run whose record file is missing,
    keeps no record of file writes.
    """
    run_dir = Path(run_dir)
    engine = normalize_engine(meta.get("engine") or "claude")
    if engine in CLAUDE_FAMILY:
        session_id = meta.get("sessionId")
        if not session_id or len(run_dir.parents) <= 2:
            return [], False
        transcript = claude_transcript(run_dir.parents[2], str(session_id))
        if not transcript.is_file():
            return [], False
        return _claude_write_paths(transcript), True
    if engine == "codex":
        output = run_dir / "output.json"
        if not output.is_file():
            return [], False
        return _codex_write_paths(output), True
    return [], False


def _root_relative(recorded: str, root: Path) -> str | None:
    """A recorded path resolved against the project root, as a root-relative path; None when outside it."""
    path = Path(recorded)
    if not path.is_absolute():
        path = root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def main_checkout_writes(run_dir: Path, meta: dict, dirtied: list[str]) -> list[str]:
    """The dirtied main-checkout paths the run's own engine record shows it writing, sorted."""
    if not dirtied:
        return []
    writes, _ = engine_write_record(run_dir, meta)
    root = Path(run_dir).parents[2]
    recorded = {relative for relative in (_root_relative(path, root) for path in writes) if relative is not None}
    return sorted(path for path in dirtied if path in recorded)


def activity_source(run_dir: Path, meta: dict) -> Path | None:
    """The file a live run writes as it works, by engine, or None when its engine writes nothing until exit.
    Every engine starts in the project root, the folder that holds the run's `.ana`."""
    engine = normalize_engine(meta.get("engine") or "claude")
    if engine in CLAUDE_FAMILY:
        session_id = meta.get("sessionId")
        return claude_transcript(run_dir.parents[2], session_id) if session_id else None
    if engine in STREAMED_ENGINES:
        return run_dir / "output.json"
    return None


def _tail_lines(path: Path, limit: int = WATCHDOG_TAIL_BYTES) -> list[str]:
    """The last `limit` bytes of a file as lines; the first, cut-off line is dropped."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - limit)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if start > 0 else lines


def tool_calls(source: Path, engine: str) -> list[str]:
    """The run's tool calls in order, each as its tool name and exact input, from the source's last 256 KB:
    Claude tool-use blocks or streamed calls from Codex, Cursor and Antigravity. Repeated updates
    for a single call are counted once."""
    engine = normalize_engine(engine)
    calls: list[str] = []
    seen_items: set[str] = set()
    for row in _ndjson_objects(_tail_lines(source)):
        if engine in CLAUDE_FAMILY:
            message = row.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if row.get("type") != "assistant" or not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls.append(json.dumps([block.get("name"), block.get("input")], sort_keys=True))
        elif engine == "codex":
            item = row.get("item")
            if not isinstance(item, dict) or item.get("type") != "command_execution":
                continue
            item_key = str(item.get("id") or "")
            if item_key and item_key in seen_items:
                continue
            if item_key:
                seen_items.add(item_key)
            calls.append(json.dumps(["command_execution", item.get("command")], sort_keys=True))
        elif engine == "cursor":
            tool = row.get("tool_call")
            if row.get("type") != "tool_call" or not isinstance(tool, dict):
                continue
            for name, payload in tool.items():
                args = payload.get("args") if isinstance(payload, dict) else None
                if not isinstance(args, dict):
                    continue
                call_id = row.get("call_id") or tool.get("toolCallId")
                if call_id and str(call_id) in seen_items:
                    break
                if call_id:
                    seen_items.add(str(call_id))
                # The CLI attaches new request and call identifiers to the same tool inputs.
                given = {key: value for key, value in args.items()
                         if key not in {"toolCallId", "requestId", "conversationId"}}
                calls.append(json.dumps([name, given], sort_keys=True))
                break
        elif engine == "agy":
            step = row.get("step_update")
            if row.get("event") != "step_update" or not isinstance(step, dict) or step.get("step_type") != "tool":
                continue
            tool = step.get("tool_info")
            if not isinstance(tool, dict) or not tool.get("name") or not isinstance(tool.get("parameters"), dict):
                continue
            step_index = step.get("step_index")
            if step_index is not None and str(step_index) in seen_items:
                continue
            if step_index is not None:
                seen_items.add(str(step_index))
            calls.append(json.dumps([tool["name"], tool["parameters"]], sort_keys=True))
    return calls


def _finished_minutes(root: Path, agent: str) -> list[float]:
    """Durations in minutes of the project's and agent's last 10 finished runs: exit code 0 and a report."""
    durations: list[float] = []
    runs = root / ".ana" / "runs"
    for meta_path in sorted(runs.glob("*/meta.json"), reverse=True):
        run_dir = meta_path.parent
        parts = run_dir.name.split("-", 2)
        meta = _meta_or_none(meta_path)
        if meta is None or (meta.get("agent") or (parts[2] if len(parts) == 3 else "")) != agent:
            continue
        if meta.get("exitCode") != "0" or not (run_dir / "report.md").is_file():
            continue
        try:
            started = datetime.fromisoformat(str(meta["started"]))
            ended = datetime.fromisoformat(str(meta["ended"]))
        except (KeyError, ValueError):
            continue
        durations.append((ended - started).total_seconds() / 60)
        if len(durations) == WATCHDOG_HISTORY:
            break
    return durations


def long_threshold_minutes(root: Path, agent: str, settings: dict) -> tuple[float, str]:
    """How long the agent's run may go before it is flagged `long`, and how that was worked out."""
    durations = sorted(_finished_minutes(root, agent))
    if len(durations) < WATCHDOG_MIN_HISTORY:
        minutes = float(settings["longFallbackMinutes"])
        return minutes, f"fewer than {WATCHDOG_MIN_HISTORY} finished runs to compare with, so the fallback of {minutes:g} minutes"
    mid = len(durations) // 2
    median = durations[mid] if len(durations) % 2 else (durations[mid - 1] + durations[mid]) / 2
    minutes = max(settings["longFactor"] * median, WATCHDOG_LONG_FLOOR_MINUTES)
    return minutes, (f"{settings['longFactor']:g} times the median of its last {len(durations)} finished runs "
                     f"({median:.0f} minutes), at least {WATCHDOG_LONG_FLOOR_MINUTES}")


def _minutes_text(minutes: float) -> str:
    whole = int(minutes)
    return f"{whole // 60}h{whole % 60:02d}m" if whole >= 60 else f"{whole} min"


def watchdog_signals(run: dict, meta: dict, now: datetime, settings: dict) -> list[tuple[str, str]]:
    """The signals a live run trips now, each with its detail. Reads the run's files; changes nothing."""
    run_dir = Path(run["runDir"])
    try:
        started = datetime.fromisoformat(str(meta.get("started") or run.get("started")))
    except ValueError:
        return []
    elapsed = (now - started).total_seconds() / 60
    engine = normalize_engine(meta.get("engine") or "claude")
    source = activity_source(run_dir, meta)
    tripped: list[tuple[str, str]] = []

    if source is not None:
        try:
            last = datetime.fromtimestamp(source.stat().st_mtime)
            since = f"its activity source `{source}` was last written"
        except OSError:
            last = started
            since = f"its activity source `{source}` does not exist yet; it started"
        quiet = (now - last).total_seconds() / 60
        if quiet >= settings["quietMinutes"]:
            tripped.append(("quiet", f"No activity for {_minutes_text(quiet)}: {since} at {last:%Y-%m-%d %H:%M} "
                                     f"(threshold {settings['quietMinutes']:g} minutes)."))

    limit, how = long_threshold_minutes(run_dir.parents[2], run.get("agent") or meta.get("agent") or "", settings)
    if elapsed >= limit:
        tripped.append(("long", f"Running for {_minutes_text(elapsed)}; the threshold is {_minutes_text(limit)}, {how}."))

    if source is not None and (engine in CLAUDE_FAMILY or engine in STREAMED_TOOL_ENGINES):
        window = tool_calls(source, engine)[-int(settings["repeatWindow"]):]
        counts: dict[str, int] = {}
        for call in window:
            counts[call] = counts.get(call, 0) + 1
        if counts:
            call, count = max(counts.items(), key=lambda pair: pair[1])
            if count >= settings["repeatCount"]:
                name, given = json.loads(call)
                shown = given if isinstance(given, str) else json.dumps(given, sort_keys=True)
                tripped.append(("repeat", f"The same tool call {count} times among its last {len(window)}: "
                                          f"{name} {_truncate(str(shown), 300)}"))
    return tripped


def watchdog_entry(run: dict, meta: dict, signal: str, detail: str, now: datetime) -> dict:
    """The inbox info post for one watchdog flag."""
    run_dir = Path(run["runDir"])
    project = run.get("project") or meta.get("project")
    agent = run.get("agent") or meta.get("agent")
    items = _items(meta.get("taken")) or _items(run.get("items") or meta.get("items"))
    try:
        elapsed = _minutes_text((now - datetime.fromisoformat(str(meta.get("started") or run.get("started")))).total_seconds() / 60)
    except ValueError:
        elapsed = "unknown"
    words = {"quiet": "has gone quiet", "long": "is running far past its usual time", "repeat": "keeps making the same tool call"}
    return {
        "title": f"{project}/{agent} run {words[signal]}",
        "summary": _one_line(f"Watchdog flag `{signal}` on {project}/{run_dir.name}; the run was not stopped."),
        "detail": (
            f"The autopilot's watchdog flagged a live run: `{signal}`.\n\n"
            f"{detail}\n\n"
            f"- Project: {project}\n- Agent: {agent}\n- Run folder: `{run_dir}`\n"
            f"- Items: {', '.join(items) or 'none'}\n- Pid: {run.get('pid') or meta.get('pid')}\n- Elapsed: {elapsed}\n\n"
            "The run was not stopped: the watchdog only flags. It keeps its slot and its items until it exits, "
            "and is reaped like any other run. Stop it yourself if it is stuck."
        ),
        "priority": "normal",
    }


def _meta_or_none(meta_path: Path) -> dict | None:
    try:
        meta = load_json(meta_path, {})
    except AutopilotError:
        return None
    return meta if isinstance(meta, dict) and meta else None


def watchdog(state: dict, config: dict | None, now: datetime) -> list[dict]:
    """Check every live run for the three signals and record each new one once: a `watchdog` entry in its
    meta.json, a `run.watchdog` log line and one inbox info post. Stops nothing, changes no run or item.
    Returns the new flags."""
    settings = watchdog_config(config)
    flagged: list[dict] = []
    for run in list(state.get("running", [])):
        run_dir = Path(run.get("runDir", ""))
        meta_path = run_dir / "meta.json"
        meta = _meta_or_none(meta_path)
        if meta is None or "ended" in meta:
            continue
        try:
            tripped = watchdog_signals(run, meta, now, settings)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AutopilotError):
            continue
        recorded = {entry.get("signal") for entry in meta.get("watchdog") or [] if isinstance(entry, dict)}
        for signal, detail in tripped:
            if signal in recorded:
                continue
            entry = {"signal": signal, "at": now.isoformat(timespec="seconds"), "detail": detail}
            # Recorded before it is posted: a daemon stopped in between loses the post, never repeats it.
            # Re-read just before each write, since the run itself adds to meta.json (`taken`).
            fresh = _meta_or_none(meta_path) or meta
            fresh.setdefault("watchdog", []).append(entry)
            save_json(meta_path, fresh)
            meta = fresh
            recorded.add(signal)
            log_event(config, {"event": "run.watchdog", "project": run.get("project"), "agent": run.get("agent"),
                               "runDir": str(run_dir), "signal": signal, "detail": detail})
            if config and config.get("inbox"):
                post = post_entry(config, run_dir.parents[2], watchdog_entry(run, meta, signal, detail, now))
                fresh = _meta_or_none(meta_path) or meta
                for saved in fresh.get("watchdog") or []:
                    if isinstance(saved, dict) and saved.get("signal") == signal:
                        saved["inboxPost"] = post
                save_json(meta_path, fresh)
                meta = fresh
            flagged.append({"runDir": str(run_dir), **entry})
    return flagged


PREAMBLE = HERE / "preamble.md"
# On every Claude-family run PATH, so `ana` resolves without an allow-list entry.
ANA_BIN = HERE.parent / "cli"

import ana_rules  # noqa: E402  the project's .claude/rules/ana.md, owned by the ana protocol

RULES = ana_rules.RULES


def boundaries_in_instructions(root: Path) -> bool:
    """True when the project's rules file (`.claude/rules/ana.md`) carries the boundaries, the general ones and
    the project's own, as they are now. Brings the file up to date first, so an edit never holds a run back,
    and the compass a Claude run is told about is there too (0173)."""
    try:
        ana_rules.ensure(root)
        return ana_rules.current(root)
    except OSError:
        return False  # unreadable or unwritable: hold the run rather than start it without its boundaries


def boundaries_section(root: Path, paste: bool, unattended: bool = True) -> str:
    """The Boundaries section of a preamble. Claude gets them from the rules file, so the preamble only
    says so; an engine that cannot load it (Codex) gets them pasted in. A dispatched run is told it is
    unattended; a chat subagent (`unattended=False`) is told how to tell."""
    own = ana_rules.boundaries_text(root)
    head = ("## Boundaries\n\nThese boundaries beat everything else you are told, this preamble and your role "
            "included: a role may be stricter, never looser. " + ana_rules.LAYERS)
    if unattended:
        head += (f" You are an unattended run, so the rules under `{ana_rules.EVERY}` and `{ana_rules.UNATTENDED}` "
                 f"bind you, and you may not do what `{ana_rules.ATTENDED}` lists except where "
                 f"`{ana_rules.UNATTENDED}` says you may.")
    else:
        head += " " + ana_rules.sections_note()
    if own and not ana_rules.has_sections(own):
        head += " " + ana_rules.NO_SECTIONS
    if not own:
        head += (" This project has written no boundaries yet. Do nothing you could not undo, and ask before "
                 "anything that leaves this machine.")
    if paste:
        return f"{head} Here they are, as written:\n\n{ana_rules.boundaries_block(root)}"
    return f"{head} They are already in your instructions, from the project's `{RULES}`; obey them before anything here."


def compass_section(root: Path, paste: bool) -> str:
    """The Compass section of a preamble, with its leading blank line, or "" when the project has no compass.
    Claude gets it from the rules file, so the preamble only says so; another engine gets it pasted in."""
    text = ana_rules.compass_text(root)
    if not text:
        return ""
    if paste:
        return f"\n\n## Compass\n\n{ana_rules.COMPASS_INTRO}\n\n<compass>\n{text}\n</compass>"
    return (f"\n\n## Compass\n\nThe project's compass (`{ana_rules.COMPASS}`), what it is for and what it focuses on "
            f"now, is already in your instructions, from the project's `{RULES}`.")


def run_context(agent: Agent, run_dir: Path, items: list[str] | None = None, engine: str | None = None,
                goal: str | None = None) -> str:
    """The preamble every ana agent runs under (`preamble.md`), filled in for this run.

    The daemon owns what holds for all agents (boundaries, where the report goes, how to ask Tiago), so an
    agent's own file says only what its role is in its project. The boundaries and the compass themselves
    reach a Claude run through .claude/rules/ana.md and are pasted in for other engines; mistakes and
    learnings are read when they bear on a step, not loaded.
    """
    from string import Template

    if items and goal:
        raise AutopilotError("cannot set both items and goal on one run")
    extra = ""
    if items:
        extra += (f"\n## This run\n\nYou were started for {'item' if len(items) == 1 else 'items'} {', '.join(items)}, "
                  "waiting for you now. Your prompt says how to choose among them.\n")
    elif goal:
        extra += (f"\n## This run\n\nYour sole focus for this run is this goal from Tiago:\n\n"
                  f"{goal}\n\nWork only on this goal; do not take or modify ready items.\n")
    if agent.name == "shipper":
        extra += (
            "\n## If the main checkout is dirty\n\n"
            "Before asking Tiago about dirty files, run `ana runs checkout-dirt` in the project root. "
            "Name each matching worker run and its matching files in the inbox question. "
            "Say those edits were observed during the run and concurrent edits are possible. "
            "Describe any other files as changes with no matching run record.\n"
        )
    if agent.flag("editClaudeFolders"):
        extra += ("\nYou may edit a nested `.claude/skills`, `.claude/commands` or `.claude/agents` folder inside the "
                  "repo (a craft skill), with the Edit or Write tool only. The project's own Claude, Codex and Cursor "
                  "agents and skills stay closed, and Bash writes there are refused.\n")
    if agent.flag("devEnv"):
        extra += (f"\n## Claiming a runnable dir\n\nClaim a runnable dir (a main checkout) with `ana claim <dir> --task \"<what>\"` "
                  f"(add `--branch <branch>` when you test one), and free it with `ana release <dir>` as soon as you are done, "
                  "also when you stop early. The command names this run's session and process for you; never call `dev-env` "
                  "yourself. A refused claim means the dir is busy: that is a temporary blocker — defer the item (see your "
                  "role's \"Temporary blockers\" rule) and stop, rather than waiting or forcing it. Whatever you leave "
                  "claimed is released when this run ends, unless the checkout is not back where you claimed it (below).\n"
                  "\n### Testing a branch on a claimed dir\n\n"
                  "When your prompt has you check a branch live on a claimed checkout, do all of it, in this order:\n\n"
                  "1. Preflight, and release and report instead if any of it fails: the checkout is on its default branch and "
                  "clean; nothing is mid-step there (your project says how to tell); the branch adds no migration or other "
                  "change that checking out the default branch again would not undo.\n"
                  "2. `git -C <dir> checkout --detach <branch tip>`.\n"
                  "3. Rebuild only what the branch touched (`git diff --name-only <base>...<tip>`), the way your project says.\n"
                  "4. Run the checks your item names, with a time limit, and keep the evidence in this run's folder.\n"
                  "5. Restore: check out the branch the checkout was on, rebuild the same parts, and confirm it is healthy. "
                  "Write the restored HEAD (`git -C <dir> rev-parse HEAD`) and the health result in your report.\n"
                  f"6. `ana release <dir>`. It refuses while the checkout is not back where you claimed it.\n\n"
                  "Never merge, push or commit there. If you cannot restore it, say so first in your report; when the run "
                  "ends with the checkout elsewhere, the autopilot keeps it claimed, so no queued session gets it, and asks "
                  "Tiago to restore it.\n")
    # The file's engine is the primary. A fallback launch passes the engine it is actually starting.
    paste = (engine or agent.meta.get("engine", "claude")) not in CLAUDE_FAMILY
    return Template(PREAMBLE.read_text()).safe_substitute(
        agent=agent.name, project=agent.project, root=agent.root, agent_file=agent.path, run_dir=run_dir,
        report=run_dir / "report.md", documents=agent.root / ".ana" / "agents" / agent.name,
        scratch=agent.root / ".ana" / "tmp" / agent.name,
        boundaries=boundaries_section(agent.root, paste), compass=compass_section(agent.root, paste),
        handoff=handoff_section(agent.root), extra=extra,
    ).strip()


def _guard_home() -> Path:
    return Path(os.environ.get("HOME") or str(Path.home()))


def _agy_wiring_problem() -> str | None:
    """What is missing from the installed Antigravity agent-guard plugin, or None when it is wired."""
    adapter = PLUGINS_DIR / "agy" / "agent-guard-agy"
    if not adapter.is_file():
        return f"adapter {adapter} is missing"
    plugin = _guard_home() / ".gemini" / "config" / "plugins" / "agent-guard"
    hooks = plugin / "hooks.json"
    if not hooks.is_file():
        return f"plugin {hooks} is not installed (run agent-layer/scripts/install-plugins)"
    try:
        data = json.loads(hooks.read_text())
    except (OSError, json.JSONDecodeError) as err:
        return f"plugin {hooks} is unreadable: {err}"
    commands: list[str] = []
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, dict) and isinstance(value.get("PreToolUse"), list):
                for entry in value["PreToolUse"]:
                    if not isinstance(entry, dict):
                        continue
                    for hook in entry.get("hooks") or []:
                        if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                            commands.append(hook["command"])
    if not commands:
        return f"plugin {hooks} has no PreToolUse hook command"
    for command in commands:
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = []
        if not parts or not Path(parts[0]).is_file():
            return f"plugin {hooks} points at a missing adapter: {command}"
        if len(parts) != 1:
            return f"plugin {hooks} hook command is not just this agent-guard adapter {adapter}: {command}"
        if Path(parts[0]).resolve() != adapter.resolve():
            return f"plugin {hooks} points at {parts[0]}, not this agent-guard adapter {adapter}"
    config_path = _guard_home() / ".gemini" / "config" / "config.json"
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text())
            entry = (config.get("plugins") or {}).get("agent-guard") if isinstance(config, dict) else None
        except (OSError, json.JSONDecodeError, AttributeError):
            entry = None
        if isinstance(entry, dict) and entry.get("enabled") is False:
            return f"plugin agent-guard is disabled in {config_path}"
    return None


def _dsh_wiring_problem() -> str | None:
    """What is missing from the DeepSeek Harness guard wiring, or None when it is wired."""
    adapter = PLUGINS_DIR / "dsh" / "index.js"
    template = PLUGINS_DIR / "dsh" / "agent-guard.yml"
    if not adapter.is_file():
        return f"adapter {adapter} is missing"
    if not template.is_file():
        return f"patch template {template} is missing"
    return None


CURSOR_GUARD_PLUGIN = "grok-guard"
CURSOR_GUARD_ADAPTER = "agent-guard-grok"


def _cursor_wiring_problem() -> str | None:
    """What is missing from the agent-guard plugin the cursor engine loads, or None when it is wired.

    Since 2026-12-24 `agent` is Grok's agent host, which reads a `--plugin-dir` hooks.json in Grok's own
    format (ana 0234). The plugin lives in ana's own sources (`agent-layer/plugins/grok-guard`) and is passed
    at launch. Its `PreToolUse` group must have no matcher, so every tool call reaches the adapter, and an
    inner `hooks` handler must run ana's Grok adapter (through ${GROK_PLUGIN_ROOT}) with `failClosed: true`.
    """
    plugin = PLUGINS_DIR / CURSOR_GUARD_PLUGIN
    manifest = plugin / ".grok-plugin" / "plugin.json"
    hooks = plugin / "hooks" / "hooks.json"
    adapter = plugin / "hooks" / CURSOR_GUARD_ADAPTER
    if not plugin.is_dir():
        return f"plugin folder {plugin} is missing"
    if not manifest.is_file():
        return f"plugin manifest {manifest} is missing"
    if not hooks.is_file():
        return f"plugin hooks {hooks} is missing"
    if not adapter.is_file():
        return f"adapter {adapter} is missing"
    try:
        data = json.loads(hooks.read_text())
    except (OSError, json.JSONDecodeError) as err:
        return f"plugin {hooks} is unreadable: {err}"
    pre = (data.get("hooks") or {}).get("PreToolUse") if isinstance(data, dict) else None
    groups = [group for group in pre if isinstance(group, dict)] if isinstance(pre, list) else []
    if not groups:
        return f"plugin {hooks} has no PreToolUse hook group"
    expected = adapter.resolve()
    matched: tuple[dict, dict] | None = None
    for group in groups:
        handlers = group.get("hooks")
        for handler in handlers if isinstance(handlers, list) else []:
            command = handler.get("command") if isinstance(handler, dict) else None
            if not isinstance(command, str):
                continue
            resolved = command.replace("${GROK_PLUGIN_ROOT}", str(plugin)).replace("${CLAUDE_PLUGIN_ROOT}", str(plugin))
            try:
                parts = shlex.split(resolved)
            except ValueError:
                parts = []
            if len(parts) == 2 and os.path.basename(parts[0]).startswith("python"):
                script = Path(parts[1])
            elif len(parts) == 1:
                script = Path(parts[0])
            else:
                continue
            if script.resolve() == expected:
                matched = (group, handler)
                break
        if matched:
            break
    if matched is None:
        return f"plugin {hooks} has no PreToolUse agent-guard handler naming {adapter}"
    group, handler = matched
    if handler.get("failClosed") is not True and handler.get("fail_closed") is not True:
        return f"plugin {hooks} agent-guard PreToolUse handler is not failClosed"
    if group.get("matcher"):
        return f"plugin {hooks} agent-guard PreToolUse group has a matcher; it must reach every tool call"
    return None


def guard_wiring_problem(engine: str) -> str | None:
    """Why the agent-guard wiring for this engine cannot be confirmed, or None when it is."""
    engine = normalize_engine(engine)
    if engine == "cursor":
        return _cursor_wiring_problem()
    if engine == "codex":
        return "codex has no agent-guard adapter"
    if engine == "agy":
        return _agy_wiring_problem()
    if engine == "dsh":
        return _dsh_wiring_problem()
    return None


def dsh_guard_patch() -> str:
    """The per-run Cordis patch that loads ana's dsh agent-guard adapter, from the source in agent-layer."""
    template = PLUGINS_DIR / "dsh" / "agent-guard.yml"
    adapter = PLUGINS_DIR / "dsh" / "index.js"
    return template.read_text().replace("__ADAPTER__", str(adapter))


def write_guard_wiring(engine: str, run_dir: Path) -> None:
    """Write the per-run guard wiring file for an engine, when its wiring is per-run (dsh)."""
    if normalize_engine(engine) != "dsh":
        return
    (Path(run_dir) / "agent-guard.yml").write_text(dsh_guard_patch())


def guard_rules(agent: Agent) -> list[str]:
    """Deny rules for the only paths an autopilot agent may not change: ana agents, ana skills, this
    project's Claude, Codex and Cursor agents and skills, and the agent guard's lists of read-only commands
    (the project's and the global one). Edit, Write and MultiEdit. They hold in every permission mode. The
    agent-guard hook covers Bash and the same paths. Further denies are added when a run shows they are needed."""
    root = agent.root.resolve()
    bases = (*project_checkouts(root), root / LEGACY_WORKTREES / "*")
    tails = [
        ".ana/agents/**/agent.md", ".ana/agents/**/SKILL.md",
        ".claude/agents/**", ".claude/skills/**",
        ".codex/agents/**", ".codex/skills/**",
        ".cursor/agents/**", ".cursor/skills/**",
        ".agents/skills/**",
        "agent-layer/skills/**", "agent-layer/plugins/**/skills/**",
        f".ana/{ana_guard_list.NAME}", f"agent-layer/{ana_guard_list.NAME}",
    ]
    # The global list grants in every project, so a run in any of them is kept off it.
    paths = [*(f"{base}/{tail}" for base in bases for tail in tails), str(ana_guard_list.GLOBAL_FILE)]
    return [f"{tool}(//{path.lstrip('/')})" for tool in ("Edit", "Write", "MultiEdit") for path in paths]


RUN_ENV = ("ANA_SESSION_ID", "ANA_RUN_DIR", "ANA_RUN_PID")

# Secrets every run gets (API keys the engine wrappers would otherwise read from 1Password, whose
# authorization can time out on an unattended run). Gitignored; read at each launch, so an edit needs
# no restart. A variable already set in the daemon's environment wins.
DOTENV = HERE.parent / ".env"


def read_dotenv(path: Path) -> dict:
    """KEY=VALUE lines; blank lines and # comments skipped, `export ` and surrounding quotes dropped."""
    values: dict = {}
    try:
        text = path.read_text()
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            values[key] = value
    return values


def guard_env(agent: Agent, session_id: str | None = None, run_dir: Path | None = None,
              items: list[str] | None = None, goal: str | None = None,
              dispatch_log: str | Path | None = None) -> dict:
    """The environment of an autopilot run: names the agent for the ana plugin's agent-guard hook, passes
    the agent's opt-in to edit the project's .claude/skills|commands|agents folders, and names the run's
    session and folder for `autopilot claim`. ANA_RUN_PID is set by whoever owns the run's process.
    AGENT_REGISTRY_TITLE is the board name, since a headless run has no session title of its own."""
    env = {**read_dotenv(DOTENV), **os.environ, "ANA_AGENT": agent.name, "ANA_PROJECT": agent.project, "ANA_ROOT": str(agent.root)}
    for key in ("ANA_EDIT_CLAUDE_FOLDERS", "ANA_NO_MERGE", "ANA_DISPATCH_LOG", *RUN_ENV):
        env.pop(key, None)  # never inherited from whoever started the daemon
    if agent.flag("editClaudeFolders"):
        env["ANA_EDIT_CLAUDE_FOLDERS"] = "1"
    # `autopilot claim` / `release` by their bare name, as an agent's prompt may write them.
    # `ana issue take` / `hand-over` by their bare name too.
    # The daemon's own Python next, so `python3` (and the `#!/usr/bin/env python3` of ana and autopilot)
    # resolves to an interpreter that can import them, not an older one earlier on PATH.
    python_dir = str(Path(sys.executable).parent)
    path = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in (str(HERE), str(ANA_BIN), python_dir)]
    env["PATH"] = os.pathsep.join([str(HERE), str(ANA_BIN), python_dir, *path])
    if session_id:
        env["ANA_SESSION_ID"] = session_id
    if run_dir:
        env["ANA_RUN_DIR"] = str(run_dir)
    if dispatch_log:
        env["ANA_DISPATCH_LOG"] = str(dispatch_log)
    title = agent.name
    if items:
        title = f"{agent.name} · {', '.join(items)}"
    elif goal:
        title = f"{agent.name} · {goal}"
    env["AGENT_REGISTRY_TITLE"] = title[:80]
    return env


# ---------- claiming a runnable dir (Watts's dev-env) ----------

CLI = HERE / "autopilot"


def _run_env(env: dict) -> tuple[str, str, Path]:
    missing = [k for k in ("ANA_PROJECT", "ANA_AGENT", "ANA_ROOT", *RUN_ENV) if not env.get(k)]
    if missing:
        raise AutopilotError(f"claim and release run only inside an autopilot run ({', '.join(missing)} not set)")
    return env["ANA_SESSION_ID"], env["ANA_RUN_PID"], Path(env["ANA_RUN_DIR"])


# dev-env claim's exit codes for a dir that is claimed by someone else (2) or a kind at its cap (3).
DEV_ENV_BUSY = (2, 3)


def _claims(run_dir: Path) -> list[dict]:
    """The run's claims: {dir, ref, sha, released}, or {dir, busy} for a claim refused as busy. An older run
    folder holds bare dir strings."""
    return [c if isinstance(c, dict) else {"dir": c} for c in load_json(run_dir / "claims.json", [])]


def _holds(entry: dict) -> bool:
    return not entry.get("released") and "busy" not in entry


def busy_dirs(run_dir: Path) -> list[str]:
    """Dirs this run found busy and never got."""
    claims = _claims(run_dir)
    got = {c["dir"] for c in claims if "busy" not in c}
    return sorted({c["dir"] for c in claims if "busy" in c} - got)


def checkout_state(directory: str) -> tuple[str | None, str | None]:
    """(symbolic ref, commit) of a git checkout: ("refs/heads/master", sha), (None, sha) when detached, and
    (None, None) for a dir that is not a git checkout."""
    import subprocess

    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", "-C", directory, *args], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None

    return git("symbolic-ref", "-q", "HEAD"), git("rev-parse", "HEAD")


def restored(entry: dict) -> tuple[bool, str]:
    """Whether a claimed checkout is back where it was claimed, and where it is now. A checkout claimed on a
    branch must be on that branch again (its tip may have moved, as after a merge); one claimed detached, on
    that commit. A dir that was not a git checkout has nothing to restore."""
    if not entry.get("ref") and not entry.get("sha"):
        return True, ""
    ref, sha = checkout_state(entry["dir"])
    here = ref or (f"detached at {sha[:12]}" if sha else "unreadable")
    if entry.get("ref"):
        return ref == entry["ref"], here
    return ref is None and sha == entry.get("sha"), here


def _where(entry: dict) -> str:
    return entry.get("ref") or f"commit {str(entry.get('sha'))[:12]}"


def _dev_env(config: dict, *args: str) -> tuple[int, str]:
    import subprocess

    try:
        proc = subprocess.run([*config.get("devEnv", ["dev-env"]), *args], capture_output=True, text=True)
    except OSError as err:
        return 127, f"dev-env could not start: {err}"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def claim(config: dict, env: dict, directory: str, task: str, branch: str | None = None) -> tuple[int, str]:
    """Claim a runnable dir for this run with `dev-env claim`, as the run's session, with the pid of the run's
    own process, so a run that dies is freed by dev-env's reaper and one that ends is released by `reap`.
    Never queues (`--wait`) or jumps the queue: a busy dir is reported back, and a later run tries again."""
    session_id, pid, run_dir = _run_env(env)
    # The agent is read from the run's own project, so a claim does not depend on which registry launched it.
    agent = next((a for a in load_agents(env["ANA_PROJECT"], Path(env["ANA_ROOT"])) if a.name == env["ANA_AGENT"]), None)
    if agent is None:
        raise AutopilotError(f"{env['ANA_PROJECT']} has no agent {env['ANA_AGENT']!r}")
    if not agent.flag("devEnv"):
        raise AutopilotError(f"{agent.key} may not claim a runnable dir (it has no `devEnv: true`)")
    directory = os.path.abspath(os.path.expanduser(directory))
    args = ["claim", directory, "--who", session_id, "--pid", pid, "--task", f"{agent.key}: {task}"]
    if branch:
        args += ["--branch", branch]
    code, out = _dev_env(config, *args)
    if code == 0:
        # Where the checkout is now is where it must be again before it is released (the restore ref).
        ref, sha = checkout_state(directory)
        claims = [c for c in _claims(run_dir) if not (c["dir"] == directory and _holds(c))]
        save_json(run_dir / "claims.json", [*claims, {"dir": directory, "ref": ref, "sha": sha, "released": False}])
    elif code in DEV_ENV_BUSY:
        # Recorded so the daemon retries this agent later: its items did not change, but the checkout may free.
        save_json(run_dir / "claims.json", [*_claims(run_dir), {"dir": directory, "busy": code}])
    return code, out


def release(config: dict, env: dict, directory: str) -> tuple[int, str]:
    """Release a dir this run claimed (`dev-env release`, which also dials the next waiter). Refused while the
    checkout is not back on the ref it was claimed on, so a live check cannot hand on a checkout left on a branch."""
    session_id, _, run_dir = _run_env(env)
    directory = os.path.abspath(os.path.expanduser(directory))
    claims = _claims(run_dir)
    entry = next((c for c in claims if c["dir"] == directory and _holds(c)), None)
    if entry is not None:
        ok, here = restored(entry)
        if not ok:
            return 3, (f"REFUSED: {directory} is on {here}, not {_where(entry)} where this run claimed it. "
                       f"Check out {_where(entry)} again (and rebuild what you changed), then release.")
    code, out = _dev_env(config, "release", directory, "--who", session_id)
    if code == 0 and entry is not None:
        entry["released"] = True
        save_json(run_dir / "claims.json", claims)
    return code, out


def _dir_status(config: dict, directory: str) -> dict | None:
    """The dev-env registry entry for a dir (status, holder, task, pid, queue), or None when it cannot be read."""
    code, out = _dev_env(config, "status", "--json")
    if code != 0:
        return None
    try:
        dirs = json.loads(out)
    except json.JSONDecodeError:
        return None
    return next((d for d in dirs if isinstance(d, dict) and d.get("dir") == directory), None) if isinstance(dirs, list) else None


def _who_holds(status: dict | None) -> str:
    """Who holds a dir now, in words for Tiago."""
    if status is None:
        return "unknown (dev-env status could not be read)"
    if status.get("status") != "claimed":
        return "nobody: it is free"
    return f"session `{status.get('holder')}` (task: {status.get('task')})"


def _taken_by_other(status: dict | None, session: str) -> bool:
    return status is not None and status.get("status") == "claimed" and status.get("holder") != session


def _hold(config: dict, run: dict, entry: dict, here: str) -> tuple[bool, dict | None]:
    """Keep a checkout a run left off its claimed ref blocked: claim it again for the run's session with the
    daemon's own pid, so dev-env's reaper does not free it to the queue when the run's process is gone. Never
    takes a dir another live session already holds. Returns (held, the dir's dev-env status now)."""
    directory, session = entry["dir"], run["sessionId"]
    status = _dir_status(config, directory)
    if status is None or _taken_by_other(status, session):
        # Unreadable, or a live session has it already: forcing the claim could take it from that session.
        return False, status
    task = (f"HELD by the autopilot: {run['project']}/{run['agent']} run {Path(run['runDir']).name} left it on {here}, "
            f"claimed on {_where(entry)}. Restore it, then answer the inbox or `dev-env release {directory}`")
    code, _ = _dev_env(config, "claim", directory, "--who", session, "--pid", str(os.getpid()), "--task", task, "--force")
    if code != 0:
        return False, _dir_status(config, directory)
    return True, _dir_status(config, directory) or {"status": "claimed", "holder": session, "task": task}


def settle_claims(config: dict, run: dict, meta: dict, state: dict | None = None) -> None:
    """When a run ends: release what it still holds when the checkout is back where it was claimed. A checkout
    left away from that ref (a live check that crashed or ran out mid-way) is not released, because a release
    grants it to the queue head, who would then build on a branch: it is held for Tiago, who is asked to
    restore it (tend_holds releases it once he has). Only when it cannot be held is it released, and the
    urgent entry names who holds it now. The daemon never restores or rebuilds itself: what to rebuild, and
    whether a production is running, are the project's judgment."""
    run_dir = Path(run["runDir"])
    claims = _claims(run_dir)
    held = [c for c in claims if _holds(c)]
    if not held or not run.get("sessionId"):
        return
    released, left = [], []
    for entry in held:
        ok, here = restored(entry)
        if not ok:
            kept, status = _hold(config, run, entry, here)
            holder = (f"session `{run['sessionId']}` (the ended run's), kept alive by the autopilot" if kept
                      else _who_holds(status))
            left.append({"dir": entry["dir"], "claimedOn": _where(entry), "leftOn": here, "held": kept, "holder": holder})
            if kept:
                # Still held: the hold moves from the run to the daemon's state.
                entry["released"] = True
                entry["heldByAutopilot"] = True
                continue
            if _taken_by_other(status, run["sessionId"]):
                # Another session took it already; releasing would free that session's claim.
                entry["released"] = True
                continue
        code, _ = _dev_env(config, "release", entry["dir"], "--who", run["sessionId"])
        released.append({"dir": entry["dir"], "exitCode": code})
        entry["released"] = True
        if not ok:
            left[-1]["holder"] = _who_holds(_dir_status(config, entry["dir"]))
    if released:
        meta["claimsReleased"] = meta.get("claimsReleased", []) + released
    save_json(run_dir / "claims.json", claims)
    if not left:
        return
    meta["checkoutsLeft"] = meta.get("checkoutsLeft", []) + left
    for c in left:
        lines = (f"- `{c['dir']}` is on {c['leftOn']}; it was claimed on {c['claimedOn']}.\n"
                 f"- It is held by {c['holder']}.")
        if c["held"]:
            request = {
                "title": f"{run['project']}/{run['agent']} left a checkout off its branch: held, not handed on",
                "summary": ("A run ended with a checkout it claimed not restored:\n" + lines
                            + "\n\nIt has not been released, so no queued session gets it on a branch. Restore it: check out "
                            f"{c['claimedOn']}, and rebuild what the branch changed once no production is running. Then answer "
                            "here; the autopilot checks it is back and releases it to the queue. Or release it yourself: "
                            f"`dev-env release {c['dir']}`."),
                "detail": f"Run folder: `{run_dir}`",
                "priority": "urgent",
                "control": {"type": "text"},
            }
            verb = "ask"
        else:
            request = {
                "title": f"{run['project']}/{run['agent']} left a checkout off its branch",
                "summary": ("A run ended with a checkout it claimed not restored:\n" + lines
                            + "\n\nIt could not be kept blocked. Ask whoever holds it to stop, and restore it (check out the "
                            "branch, rebuild) before anyone builds on it."),
                "detail": f"Run folder: `{run_dir}`",
                "priority": "urgent",
            }
            verb = "post"
        entry_id = post_entry(config, run_dir.parents[2], request, verb=verb) if config.get("inbox") else None
        if entry_id:
            meta.setdefault("checkoutAlerts", []).append(entry_id)
            meta.setdefault("checkoutAlert", entry_id)
        if c["held"] and state is not None:
            source = next(e for e in held if e["dir"] == c["dir"])
            state.setdefault("checkoutHolds", []).append({
                "dir": c["dir"], "ref": source.get("ref"), "sha": source.get("sha"), "who": run["sessionId"],
                "project": run["project"], "agent": run["agent"], "runDir": str(run_dir),
                "inbox": entry_id if entry_id and str(entry_id).startswith("ib-") else None,
                "since": datetime.now().isoformat(timespec="seconds"),
            })
    log_event(config, {"event": "checkout.left", "project": run["project"], "agent": run["agent"],
                       "runDir": str(run_dir), "checkouts": left, "inboxPost": meta.get("checkoutAlert")})


def tend_holds(state: dict, config: dict) -> None:
    """Each tick, for every checkout the autopilot holds for Tiago: drop the hold once somebody else released or
    took the dir; release it to the queue once it is back on its claimed ref and Tiago has answered; otherwise
    keep it claimed with the daemon's current pid, so a daemon restart does not let the reaper free it."""
    holds = state.get("checkoutHolds") or []
    if not holds:
        return
    kept = []
    for hold in holds:
        status = _dir_status(config, hold["dir"])
        if status is None:
            kept.append(hold)
            continue
        event = {"project": hold["project"], "agent": hold["agent"], "dir": hold["dir"], "runDir": hold["runDir"]}
        if status.get("status") != "claimed" or status.get("holder") != hold["who"]:
            log_event(config, {**event, "event": "checkout.hold.ended", "holder": status.get("holder")})
            continue
        ok, here = restored(hold)
        answer = inbox_entry(config, hold["inbox"]).get("answer") if hold.get("inbox") else None
        answered = isinstance(answer, dict) and answer.get("value") not in (None, "")
        if ok and answered:
            code, _ = _dev_env(config, "release", hold["dir"], "--who", hold["who"])
            if code == 0:
                log_event(config, {**event, "event": "checkout.hold.released", "inbox": hold["inbox"]})
                continue
        elif answered and not hold.get("stillOff"):
            # Answered, but the checkout is still elsewhere: say so once, and keep it held.
            hold["stillOff"] = post_entry(config, Path(hold["runDir"]).parents[2], {
                "title": f"{hold['project']}: the held checkout is still off {_where(hold)}",
                "summary": (f"`{hold['dir']}` is on {here}, not {_where(hold)}, so the autopilot keeps holding it. Check out "
                            f"{_where(hold)} and rebuild, or release it yourself: `dev-env release {hold['dir']}`."),
                "detail": f"Run folder: `{hold['runDir']}`", "priority": "urgent",
            }) if config.get("inbox") else True
        if str(status.get("pid")) != str(os.getpid()):
            _dev_env(config, "claim", hold["dir"], "--who", hold["who"], "--pid", str(os.getpid()),
                     "--task", status.get("task") or "HELD by the autopilot", "--force")
        kept.append(hold)
    state["checkoutHolds"] = kept


def engine_options(agent: Agent, engine: str | None = None) -> list[str]:
    """Model and, for Claude-family engines, the definition deny rules; shared by a run and an ask.

    No positive `--allowedTools` list: Claude and DeepSeek explore with the engine's defaults. The self-edit
    wall stays as `--disallowedTools` from `guard_rules` (plus the agent-guard hook). `allowedTools` in an
    agent file is ignored for dispatch (kept only so older files parse; chat subagents may still read it).
    `engine` is the one being launched (a fallback's), else the file's. Codex and Cursor never take these
    flags — their model is passed by `launch_command`; sandbox and approvals stay in their own config.
    """
    claude = (engine or agent.meta.get("engine", "claude")) in CLAUDE_FAMILY
    opts: list[str] = []
    if agent.meta.get("model"):
        opts += ["--model", agent.meta["model"]]
    if claude:
        opts += ["--disallowedTools", *guard_rules(agent)]
    return opts


def resolve_tool(name: str, home: Path | None = None) -> str:
    """The absolute path of an engine binary.

    launchd's PATH is a short list captured at install, and `claude` lives under nvm, so a run
    whose command is the bare name exits with "command not found". An absolute path is used as
    given. Otherwise the daemon's PATH wins, then the newest nvm install, then the usual bins.
    """
    if os.sep in name:
        return name
    found = shutil.which(name)
    if found:
        return found
    home = home or Path.home()
    candidates: list[Path] = []
    nvm = home / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        candidates += [path for path in nvm.glob(f"*/bin/{name}") if path.is_file() and os.access(path, os.X_OK)]
        candidates.sort(key=lambda path: [int(part) if part.isdigit() else 0 for part in path.parents[1].name.lstrip("v").split(".")], reverse=True)
    candidates += [home / ".local" / "bin" / name, Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return name


def launch_command(config: dict, agent: Agent, session_id: str, run_dir: Path, *, resume: bool, context: str,
                   choice: tuple[str, str | None] | None = None) -> list[str]:
    """The engine argv for a new run or an ask.

    Claude takes a session id we choose, the definition deny list, and the preamble as a system prompt. Codex (`codex exec`)
    and Cursor (`agent -p`) assign the session themselves, take the model only, and read the prompt on stdin.
    The preamble is part of that prompt: neither has a system-prompt flag that keeps its own instructions.
    Cursor is `--force` and `--trust` so an unattended run does not stop on an approval or a trust prompt, and
    loads the agent-guard plugin from `agent-layer/plugins/grok-guard` with `--plugin-dir` on new runs and resumes
    (`agent` is Grok's agent host since 2026-12-24, ana 0234).
    """
    if choice is None:
        engine, model = agent.meta.get("engine", "claude"), agent.meta.get("model")
    else:
        engine, model = choice
    engine = normalize_engine(engine)
    base = [str(part) for part in config.get("engines", {}).get(engine) or []]
    if not base:
        raise AutopilotError(f"{agent.key}: engine {engine!r} is not configured")
    base[0] = resolve_tool(base[0])
    if engine == "codex":
        # ana 0039: codex's shell_environment_policy inherit="core" (~/.codex/config.toml) strips the
        # autopilot's ANA_* run vars from the agent's shell commands, so `autopilot claim` / `ana issue`
        # refuse and nothing ships. Pass the process env through (the codex process already holds ANA_*,
        # including the live ANA_RUN_PID) as a global `-c` before the subcommand. Scoped to autopilot
        # codex runs; Claude already inherits its full env. Verified: with this flag codex forwards ANA_*
        # to the agent's shell; without it the shipper's claim refused.
        cmd = [base[0], "-c", 'shell_environment_policy.inherit="all"', *base[1:]]
        if resume:
            # `exec resume` has no `--color`. The other flags match `exec`.
            cmd += ["resume", session_id, "--json", "--skip-git-repo-check"]
        else:
            cmd += ["--json", "--color", "never", "--skip-git-repo-check"]
        if model:
            cmd += ["--model", model]
        cmd += ["--output-last-message", str(Path(run_dir) / "last_message.md"), "-"]
        return cmd
    if engine == "cursor":
        cmd = [*base, "--print", "--output-format", "stream-json", "--force", "--trust",
               "--plugin-dir", str(PLUGINS_DIR / CURSOR_GUARD_PLUGIN)]
        if resume and session_id:
            cmd += ["--resume", session_id]
        if model:
            cmd += ["--model", model]
        return cmd
    if engine == "agy":
        # Antigravity takes the prompt as the value of --print, so dispatch's shell appends it as an argument.
        cmd = [*base, "--output-format", "stream-json", "--dangerously-skip-permissions"]
        if resume and session_id:
            cmd += ["--conversation", session_id]
        if model:
            cmd += ["--model", model]
        cmd += ["--print"]
        return cmd
    if engine == "dsh":
        # The launcher's own flags (--profile, --patch) must precede the headless app's; `-` reads the task from stdin.
        cmd = [base[0], "--profile", "headless", *base[1:]]
        cmd += ["--patch", str(Path(run_dir) / "agent-guard.yml")]
        if model:
            cmd += ["--patch", str(Path(run_dir) / "model.yml")]
        cmd += ["--json", "--permission-mode", "danger-full-access", "--approval-policy", "never"]
        if resume and session_id:
            cmd += ["--session-id", session_id]
        cmd += ["-"]
        return cmd
    cmd = [*base, "--resume" if resume else "--session-id", session_id]
    if model:
        cmd += ["--model", model]
    opts = engine_options(agent, engine)
    if opts[:1] == ["--model"]:
        opts = opts[2:]
    cmd += opts
    if not resume:
        # A dispatched Claude-family run is unattended: `claude -p` approves nothing by default, so with
        # no allow-list (2c3e2c3) every Bash call and write was refused. Bypass prompts, like Cursor's
        # `--force`; the self-edit wall (--disallowedTools) and the agent-guard hook still apply.
        # An ask (resume) keeps permission checks on.
        cmd += ["--permission-mode", "bypassPermissions"]
    cmd += ["--append-system-prompt", context]
    return cmd


def build_command(config: dict, agent: Agent, session_id: str, run_dir: Path, items: list[str] | None = None,
                  choice: tuple[str, str | None] | None = None, goal: str | None = None) -> list[str]:
    which = choice[0] if choice is not None else agent.meta.get("engine", "claude")
    engine = normalize_engine(which)
    if problem := guard_wiring_problem(engine):
        raise AutopilotError(f"{agent.key}: {engine} guard wiring missing: {problem}")
    return launch_command(config, agent, session_id, run_dir, resume=False,
                          context=run_context(agent, run_dir, items, engine=which, goal=goal), choice=choice)


def dispatch(config: dict, state: dict, agent: Agent, now: datetime, trigger: str, dry_run: bool,
             items: list[str] | None = None, choice: tuple[str, str | None] | None = None,
             role: str | None = None, meta_extra: dict | None = None, goal: str | None = None,
             on_spawn: Callable[[], None] | None = None) -> dict:
    if items and goal:
        raise AutopilotError("cannot set both items and goal on one run")
    engine, model = choice if choice is not None else (agent.meta.get("engine", "claude"), agent.meta.get("model"))
    engine = normalize_engine(engine)
    if engine in CLAUDE_FAMILY and not boundaries_in_instructions(agent.root):
        raise AutopilotError(f"{agent.key}: {RULES} does not carry the boundaries and could not be updated")
    stamp = now.strftime("%Y%m%d-%H%M%S")
    run_dir = agent.root / ".ana" / "runs" / f"{stamp}-{agent.name}"
    session_id = str(uuid.uuid4())
    cmd = build_command(config, agent, session_id, run_dir, items, choice=choice, goal=goal)
    run = {
        "project": agent.project, "agent": agent.name, "runDir": str(run_dir),
        "sessionId": session_id, "started": now.isoformat(timespec="seconds"),
        "trigger": trigger, "essential": agent.flag("essential"),
        "engine": engine, "model": model,
    }
    if items:
        run["items"] = items
    if goal:
        run["goal"] = goal
    if dry_run:
        return run
    import subprocess

    run_dir.mkdir(parents=True, exist_ok=False)
    if role is None:
        role = agent.prompt if agent.prompt.endswith("\n") else agent.prompt + "\n"
    write_guard_wiring(engine, run_dir)
    # Codex, Cursor, Antigravity and DeepSeek Harness have no system-prompt flag, so the preamble goes in
    # front of the role. Claude gets it as a system prompt.
    if engine in ("codex", "cursor", "agy", "dsh"):
        role = f"{run_context(agent, run_dir, items, engine=engine, goal=goal)}\n\n# Your role\n\n{role}"
    (run_dir / "prompt.md").write_text(role)
    meta = {**run, "command": cmd, **(meta_extra or {})}
    if agent.name == "worker":
        baseline = checkout_dirt(agent.root)
        if baseline is not None:
            meta["mainCheckoutDirtBaseline"] = baseline
    save_json(run_dir / "meta.json", meta)
    # The engine starts in the project root, like `ask`: Claude Code resolves relative permission rules
    # (Edit(.ana/**), Bash(git -C repo …)) against its cwd, so starting in the run folder denied every write.
    # The run files are addressed through the run folder ($0) instead. ANA_RUN_PID is this shell, which lives
    # exactly as long as the run: the pid `autopilot claim` hands dev-env.
    if engine == "dsh" and model:
        # A DSH session picks its route per session; a patch pins this run's model on the profile's provider.
        route = dsh_route(config)
        (run_dir / "model.yml").write_text(
            "- id: agent-default-model\n"
            "  name: '@deepseek-ai/dsh-agent-default-model'\n"
            "  config:\n"
            f"    provider: {route['provider']}\n"
            f"    model: {model}\n")
    # Antigravity takes its prompt as an argument; every other engine reads it on stdin.
    if engine == "agy":
        shell = 'ANA_RUN_PID=$$; export ANA_RUN_PID; "$@" "$(cat "$0/prompt.md")" < /dev/null > "$0/output.json" 2> "$0/stderr.log"; echo $? > "$0/exit_code"'
    else:
        shell = 'ANA_RUN_PID=$$; export ANA_RUN_PID; "$@" < "$0/prompt.md" > "$0/output.json" 2> "$0/stderr.log"; echo $? > "$0/exit_code"'
    proc = subprocess.Popen(
        ["/bin/sh", "-c", shell, str(run_dir), *cmd],
        cwd=agent.root,
        env=guard_env(agent, session_id, run_dir, items, goal=goal, dispatch_log=dispatch_log_path(config)),
        start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if on_spawn is not None:
        on_spawn()
    run["pid"] = proc.pid
    state.setdefault("running", []).append(run)
    meta["pid"] = proc.pid
    save_json(run_dir / "meta.json", meta)
    if persist_state is not None:
        persist_state(state)
    log_event(config, {
        "event": "run.start", "project": agent.project, "agent": agent.name, "runDir": str(run_dir),
        "sessionId": session_id, "trigger": trigger, "pid": proc.pid, "engine": engine, "model": model,
        **({"items": items} if items else {}),
        **({"goal": goal} if goal else {}),
    })
    return run


def manual_role(agent: Agent, prompt: str) -> str:
    """The task a manual test run gets: the agent's role (when it has one) plus the custom prompt."""
    task = prompt.strip()
    base = agent.prompt.strip()
    if base:
        return (agent.prompt if agent.prompt.endswith("\n") else agent.prompt + "\n") + "\n## Your task\n" + task + "\n"
    return task + "\n"


def dispatch_manual(config: dict, state: dict, agent: Agent, engine: str, model: str, prompt: str,
                    now: datetime, dry_run: bool = False) -> dict:
    """A manual test dispatch: run `agent` under exactly `engine/model` with a custom prompt.

    The agent's role is kept when it has one; the prompt is appended as the task. No items, no
    fallback chain, no budget gating — the point is to prove this exact model works for this agent.
    """
    return dispatch(config, state, agent, now, f"manual test {engine}/{model}", dry_run,
                    items=None, choice=(engine, model), role=manual_role(agent, prompt),
                    meta_extra={"inboxPost": "skipped: manual test dispatch"})


# ---------- asking an agent ----------

ASK_CONTEXT = (
    "Tiago is asking you a question about your earlier work in this session. Answer him directly in your reply, "
    "citing the files you rely on. Change files only if he asks you to, and stay within .ana/boundaries.md."
)


def latest_run(agent: Agent, engine: str | None = None) -> tuple[Path, dict] | None:
    """The newest run record of this agent that has a session id, by run folder name (a timestamp).

    With `engine`, only a run of that engine. An ask stays on the agent's own engine, so a Codex
    fallback's thread is not handed to Claude.
    """
    runs = agent.root / ".ana" / "runs"
    for run_dir in sorted(runs.glob("*"), reverse=True) if runs.is_dir() else []:
        meta = load_json(run_dir / "meta.json", {})
        if meta.get("agent") != agent.name or not meta.get("sessionId"):
            continue
        if engine is not None and meta.get("engine", "claude") != engine:
            continue
        return run_dir, meta
    return None


def ask(config: dict, agent: Agent, question: str, now: datetime) -> tuple[int, str, Path]:
    """Resume the latest session of the agent's own engine, under its own model and tools.

    Runs in the foreground and is recorded like any run. Returns (exit code, answer, run folder).
    """
    import subprocess

    engine = normalize_engine(agent.meta.get("engine"))
    found = latest_run(agent, engine=engine)
    if found is None:
        raise AutopilotError(f"{agent.key} has no run to ask about yet")
    previous_dir, previous = found
    if not (previous_dir / "exit_code").is_file() and previous.get("pid") and pid_alive(previous["pid"]):
        raise AutopilotError(f"{agent.key} is still running ({previous_dir.name}); ask when it finishes")
    if engine == "codex":
        session_id = codex_thread_id(previous_dir) or previous["sessionId"]
    elif engine == "cursor":
        session_id = (
            previous.get("engineSessionId")
            or cursor_session_id(previous_dir)
            or previous["sessionId"]
        )
    elif engine in ("agy", "dsh"):
        session_id = previous.get("engineSessionId") or previous["sessionId"]
    else:
        session_id = previous["sessionId"]
    run_dir = agent.root / ".ana" / "runs" / f"{now:%Y%m%d-%H%M%S}-{agent.name}"
    # Refuse a missing guard before creating the folder.
    if problem := guard_wiring_problem(engine):
        raise AutopilotError(f"{agent.key}: {engine} guard wiring missing: {problem}")
    # Refuse a missing engine before creating the folder. The last-message path does not need the folder yet.
    cmd = launch_command(config, agent, session_id, run_dir, resume=True, context=ASK_CONTEXT)
    run_dir.mkdir(parents=True, exist_ok=False)
    write_guard_wiring(engine, run_dir)
    (run_dir / "prompt.md").write_text(question.strip() + "\n")
    meta = {
        "project": agent.project, "agent": agent.name, "runDir": str(run_dir), "sessionId": session_id,
        "started": now.isoformat(timespec="seconds"), "trigger": "question from Tiago",
        "resumedFrom": previous_dir.name, "engine": engine, "model": agent.meta.get("model"), "command": cmd,
        # Asked in the foreground: the answer is printed, so it is not posted to the inbox.
        "inboxPost": "skipped: asked in the foreground",
    }
    save_json(run_dir / "meta.json", meta)
    log_event(config, {
        "event": "run.start", "project": agent.project, "agent": agent.name, "runDir": str(run_dir),
        "sessionId": session_id, "trigger": meta["trigger"], "model": agent.meta.get("model"),
    })
    # Asked in the foreground: this process lives as long as the asked session, so it is the run's pid.
    env = {
        **guard_env(agent, session_id, run_dir, dispatch_log=dispatch_log_path(config)),
        "ANA_RUN_PID": str(os.getpid()),
    }
    # Codex, Cursor, Antigravity and DeepSeek Harness have no system-prompt flag, so the ask context rides in
    # front of the question. Antigravity takes the whole prompt as the value of --print, as an argument.
    prompt = f"{ASK_CONTEXT}\n\n{question}" if engine in ("codex", "cursor", "agy", "dsh") else question
    streams_output = engine in {"cursor", "agy"}
    if streams_output:
        with (run_dir / "output.json").open("w") as stdout, (run_dir / "stderr.log").open("w") as stderr:
            if engine == "agy":
                proc = subprocess.run([*cmd, prompt], cwd=agent.root, env=env, stdin=subprocess.DEVNULL,
                                      stdout=stdout, stderr=stderr, text=True)
            else:
                proc = subprocess.run(cmd, cwd=agent.root, env=env, input=prompt,
                                      stdout=stdout, stderr=stderr, text=True)
    else:
        proc = subprocess.run(cmd, cwd=agent.root, env=env, input=prompt, capture_output=True, text=True)
        (run_dir / "output.json").write_text(proc.stdout)
        (run_dir / "stderr.log").write_text(proc.stderr)
    (run_dir / "exit_code").write_text(f"{proc.returncode}\n")
    thread_id = codex_thread_id(run_dir)
    if thread_id:
        session_id = thread_id
        meta["sessionId"] = thread_id
    usage = run_usage(run_dir)
    # A resumed session reports its running total cost; this run cost the difference.
    previous_usage = run_usage(previous_dir)
    if usage and previous_usage and usage.get("costUsd") is not None and previous_usage.get("costUsd") is not None:
        usage["sessionCostUsd"] = usage["costUsd"]
        usage["costUsd"] = round(usage["costUsd"] - previous_usage["costUsd"], 6)
    meta.update({"ended": datetime.now().isoformat(timespec="seconds"), "exitCode": str(proc.returncode), "endLogged": True})
    note_agents_window(meta, {"runDir": str(run_dir), "sessionId": session_id})
    if usage:
        meta["usage"] = usage
    save_json(run_dir / "meta.json", meta)
    log_event(config, {
        "event": "run.end", "project": agent.project, "agent": agent.name, "runDir": str(run_dir),
        "sessionId": session_id, "exitCode": str(proc.returncode),
        "outcome": "finished" if proc.returncode == 0 else "failed", "usage": usage,
    })
    if streams_output:
        answer = engine_result(run_dir)
        if not answer and proc.returncode != 0:
            answer = run_cause(run_dir, exit_code=str(proc.returncode))
        return proc.returncode, answer, run_dir
    answer = engine_result(run_dir) or proc.stdout.strip()
    return proc.returncode, answer or proc.stderr.strip(), run_dir


# ---------- the tick ----------

@dataclass
class Decision:
    agent: str
    action: str  # fire | wait | skip | baseline
    reason: str


@dataclass
class Candidate:
    """An agent that would start this tick if it had an agent slot: every gate but the slot has passed."""
    agent: Agent
    settings: dict
    seq: int
    kind: str  # item | schedule | followup
    reason: str
    waiting: list[Path] = field(default_factory=list)
    fingerprint: str = ""
    unchanged: bool = False
    due: datetime | None = None
    followup: InboxFollowup | None = None


def fire_followup(config: dict, state: dict, agent: Agent, followup: InboxFollowup,
                  choice: tuple[str, str | None], picked: str, now: datetime, dry_run: bool) -> Decision:
    trigger = f"inbox follow-up on item {followup.item}; {picked}"
    if dry_run:
        return Decision(agent.key, "fire", trigger)

    issues = agent.root / ".ana" / "issues"
    previous_sequence = None
    spawned = False

    # Keep the reservation through launch, even if bookkeeping after process creation fails.
    def reserve(meta: dict) -> None:
        nonlocal previous_sequence
        if (meta.get("state") != "ready" or meta.get("assignee") != ana_items.HUMAN
                or meta.get("inbox") != followup.entry or followup_sequence(meta) >= followup.seq):
            raise ana_items.ItemError("the item no longer waits for this follow-up")
        previous_sequence = meta.get("inboxFollowup")
        meta["inboxFollowup"] = str(followup.seq)

    def release(meta: dict) -> None:
        if (meta.get("state") != "ready" or meta.get("assignee") != ana_items.HUMAN
                or meta.get("inbox") != followup.entry or followup_sequence(meta) != followup.seq):
            raise ana_items.ItemError("the follow-up reservation changed")
        meta["inboxFollowup"] = previous_sequence

    def mark_spawned() -> None:
        nonlocal spawned
        spawned = True

    event = {"project": agent.project, "agent": agent.name, "item": followup.item,
             "inbox": followup.entry, "seq": followup.seq}
    try:
        ana_items.update(issues, followup.item, reserve)
    except (OSError, ana_items.ItemError) as err:
        return Decision(agent.key, "wait", str(err))

    try:
        dispatch(config, state, agent, now, trigger, False, choice=choice, goal=followup.goal(),
                 on_spawn=mark_spawned)
    except (OSError, AutopilotError) as err:
        error = str(err)
        if not spawned:
            try:
                ana_items.update(issues, followup.item, release)
            except (OSError, ana_items.ItemError) as release_err:
                error += f"; could not release follow-up reservation: {release_err}"
        phase = "bookkeeping" if spawned else "launch"
        log_event(config, {**event, "event": "item.followup", "error": error})
        return Decision(agent.key, "fire" if spawned else "skip", f"inbox follow-up {phase} failed: {error}")
    log_event(config, {**event, "event": "item.followup"})
    return Decision(agent.key, "fire", trigger)


def project_caps(settings: dict) -> tuple[int, int]:
    """A project's own cap (`maxAgents`, default 1) and the lower cap it keeps while another project waits
    for a slot (`maxAgentsWhenContended`, default the same, never above `maxAgents`)."""
    cap = int(settings.get("maxAgents", 1))
    contended = int(settings.get("maxAgentsWhenContended", cap))
    return cap, max(0, min(cap, contended))


def project_last_fired(state: dict, project: str) -> str:
    """When the project last had an agent started by a tick; "" (never) sorts as the longest wait."""
    at = state.get("projectFiredAt", {}).get(project)
    if at:
        return at
    prefix = f"{project}/"
    seen = [v for k, v in state.get("lastItemsAt", {}).items() if k.startswith(prefix)]
    return max(seen, default="")


def tick(config: dict, state: dict, registry: Path, now: datetime, dry_run: bool = False,
         drift_out: Path | None = None, validate_out: Path | None = None) -> list[Decision]:
    """One pass: adopt lost runs, reap, flag live runs that look stuck (the watchdog, which stops nothing),
    collect every agent that is due, then share the free slots. Mutates state.

    Slots are shared, not first-come in registry order: each round gives the next slot to the waiting project
    that holds the fewest slots, the one that last fired longest ago first, then registry order. A project
    stops at `maxAgents`, or at `maxAgentsWhenContended` while another project still waits for a slot.
    Essential agents start outside the count, as soon as they are due.
    """
    if not dry_run:
        adopt_orphans(state, registry, config)
        reap(state, config)
        watchdog(state, config, now)
    scheduled_digest(config, state, registry, now, dry_run=dry_run)
    intensity, _ = current_intensity(config, state, now)
    running = [r for r in state.get("running", []) if not r.get("essential")]
    capacity = max_agents(config, intensity) - len(running)
    decided: list[tuple[int, Decision]] = []
    last_fired = state.setdefault("lastFired", {})
    schedules: dict[str, tuple[Agent, bool]] = {}
    candidates: dict[str, list[Candidate]] = {}
    order: list[str] = []
    seq = 0

    def launch(cand: Candidate, choice: tuple[str, str | None], picked: str) -> Decision:
        if cand.kind == "item":
            return fire_item(config, state, cand, choice, picked, now, dry_run)
        agent = cand.agent
        if cand.followup is not None:
            return fire_followup(config, state, agent, cand.followup, choice, picked, now, dry_run)
        trigger = f"schedule {agent.cron.expr} due {cand.due:%Y-%m-%d %H:%M}; {picked}"
        dispatch(config, state, agent, now, trigger, dry_run, choice=choice)
        if not dry_run:
            last_fired[agent.key] = now.isoformat(timespec="seconds")
        return Decision(agent.key, "fire", f"due {cand.due:%Y-%m-%d %H:%M}; {picked}")

    for project, root in registry_projects(registry):
        settings = project_settings(root)
        enabled = bool(settings.get("enabled"))
        followups = {}
        if enabled:
            order.append(project)
            if not dry_run:
                report_unreadable_items(config, project, root, state)
            followups = route_items(config, project, root, state, dry_run=dry_run)
        for agent in load_agents(project, root):
            active = enabled and not agent.problems and agent.meta.get("enabled", "true").lower() != "false"
            if agent.cron is not None and not dry_run:
                schedules[agent.key] = (agent, active)
            if not enabled:
                continue
            seq += 1
            if agent.problems:
                decided.append((seq, Decision(agent.key, "skip", "; ".join(agent.problems))))
                continue
            if agent.meta.get("enabled", "true").lower() == "false":
                continue
            if agent.meta.get("engine", "claude") in CLAUDE_FAMILY and not boundaries_in_instructions(root):
                decided.append((seq, Decision(agent.key, "skip", f"{RULES} does not carry the boundaries and could not be updated")))
                continue
            cand: Candidate | None = None
            assigned = None
            followup = followups.get(agent.name)
            if followup:
                if any(r["project"] == project and r["agent"] == agent.name for r in state.get("running", [])):
                    decided.append((seq, Decision(agent.key, "wait", "its previous run is still going")))
                    continue
                cand = Candidate(agent, settings, seq, "followup", "", followup=followup)
            elif agent.flag("triggerAssigned"):
                # Items handed to it fire it at once; its schedule, if it has one, still runs on its own.
                try:
                    found = item_candidate(config, state, agent, settings, seq, now, dry_run)
                except Exception as err:  # one bad item skips this agent's items, not the whole tick (0163)
                    found = Decision(agent.key, "skip", f"could not read its waiting items: {type(err).__name__}: {err}")
                busy = any(r["project"] == project and r["agent"] == agent.name for r in state.get("running", []))
                if isinstance(found, Candidate):
                    cand = found
                else:
                    assigned = found
                    if agent.cron is None or busy:
                        decided.append((seq, assigned))
                        continue
            if cand is None:
                if agent.cron is None:
                    continue
                previous = last_fired.get(agent.key)
                if previous is None:
                    # First sight: start the clock now rather than replaying history.
                    last_fired[agent.key] = now.isoformat(timespec="seconds")
                    decided.append((seq, Decision(agent.key, "baseline", "first seen; schedule starts now")))
                    continue
                due = agent.cron.last_at_or_before(now, datetime.fromisoformat(previous))
                if due is None:
                    if assigned:
                        decided.append((seq, assigned))
                    continue
                cand = Candidate(agent, settings, seq, "schedule", "", due=due)
            if agent.flag("essential"):
                choice, picked = choose_launch(config, state, agent, settings, now)
                decided.append((seq, launch(cand, choice, picked) if choice is not None
                                else Decision(agent.key, "wait", picked)))
                continue
            candidates.setdefault(project, []).append(cand)

    # Share the free slots among the projects with an agent waiting for one. First every project up to its
    # contended cap, then, with slots still free, up to its own cap: a project passes its contended cap only
    # when no other project can use the slot.
    held = {p: sum(1 for r in running if r["project"] == p) for p in order}
    caps = {p: project_caps(candidates[p][0].settings) for p in candidates}
    rank = {p: i for i, p in enumerate(order)}
    fired_at = {p: project_last_fired(state, p) for p in candidates}
    for stage in (1, 0):
        while capacity > 0:
            open_ = [p for p in candidates if candidates[p] and held[p] < caps[p][stage]]
            if not open_:
                break
            project = min(open_, key=lambda p: (held[p], fired_at[p], rank[p]))
            cand = candidates[project].pop(0)
            choice, picked = choose_launch(config, state, cand.agent, cand.settings, now)
            if choice is None:
                decided.append((cand.seq, Decision(cand.agent.key, "wait", picked)))
                continue
            decision = launch(cand, choice, picked)
            decided.append((cand.seq, decision))
            if decision.action != "fire":
                continue
            held[project] += 1
            capacity -= 1
            fired_at[project] = now.isoformat(timespec="seconds")
            if not dry_run:
                state.setdefault("projectFiredAt", {})[project] = fired_at[project]

    for project, left in candidates.items():
        cap, lower = caps[project]
        others = any(candidates[q] and held[q] < caps[q][0] for q in candidates if q != project)
        for cand in left:
            if held[project] >= cap:
                why = f"project at its cap of {cap}"
            elif held[project] >= lower and others:
                why = f"project at its cap of {lower} while other projects wait for a slot"
            else:
                why = f"intensity {intensity} has no free agent slot"
            decided.append((cand.seq, Decision(cand.agent.key, "wait", why)))

    decisions = [d for _, d in sorted(decided, key=lambda pair: pair[0])]
    if not dry_run:
        schedule_info = {}
        for key, (agent, active) in schedules.items():
            cron = agent.cron
            due = None
            if active:
                previous = last_fired.get(key)
                if previous:
                    due = cron.last_at_or_before(now, datetime.fromisoformat(previous))
                due = due or cron.next_after(now)
            schedule_info[key] = {
                "raw": agent.meta["triggerSchedule"], "label": cron.description(),
                "nextDue": due.isoformat(timespec="minutes") if due else None,
            }
        state["agentSchedules"] = schedule_info
        log_tick(config, state, intensity, decisions)
        drift_projects(config, registry, now, drift_out)
        validate_projects(config, registry, now, validate_out)
    return decisions


def item_candidate(config: dict, state: dict, agent: Agent, settings: dict, seq: int, now: datetime,
                   dry_run: bool) -> Decision | Candidate:
    """Decide an agent that runs when an item is waiting for it (`triggerAssigned`): a ready item assigned to
    it, or with `takesUnassigned` one with no assignee. A Candidate means it should start once it has a slot;
    a Decision says why it does not.

    It fires as soon as such an item is there, one run at a time, and again after each run while items are
    still waiting. If a run leaves the waiting items exactly as it found them, it would only repeat itself, so
    it waits until one of them changes, except that a failed run is retried up to `retries` times (default 3),
    after `retryAfterMinutes` (config, default 15) and twice as long each time after that. Its
    `triggerSchedule`, if it has one, is its own and is left to the caller.
    """
    issues = agent.root / ".ana" / "issues"
    readable, bad = ana_items.readable_items(issues) if issues.is_dir() else ([], [])
    held: dict = {}
    waiting = agent_waiting(agent, now, held, readable=readable)
    seen = state.setdefault("lastItems", {})
    running = any(r["project"] == agent.project and r["agent"] == agent.name for r in state.get("running", []))
    if not waiting:
        # Between runs, forget what it last saw, so an item that comes back unchanged still counts
        # as new. Not during a run: a run that moves its item out and back must not refire itself.
        if not running and not dry_run:
            seen.pop(agent.key, None)
        unassigned = " or unassigned" if agent.flag("takesUnassigned") else ""
        reason = f"no ready item assigned to it{unassigned}"
        if held:
            reason = f"no ready item it can take: {'; '.join(held[p] for p in sorted(held))}"
        if bad:
            reason += f"; skipped unreadable {', '.join(path.name for path, _ in bad)}"
        return Decision(agent.key, "skip", reason)
    noun = "item" if len(waiting) == 1 else "items"
    if agent.flag("takesUnassigned"):
        count = f"{len(waiting)} ready {noun} (assigned to it or unassigned)"
    else:
        count = f"{len(waiting)} ready {noun} assigned to it"
    if running:
        return Decision(agent.key, "wait", "its previous run is still going")
    fingerprint = items_fingerprint(waiting)
    # A defer that came due since the agent last fired lifts the hold once; a run that leaves it behind
    # falls back to the normal unchanged and failed-run rules.
    seen_at = state.setdefault("lastItemsAt", {}).get(agent.key)
    metas = dict(readable)
    due = [when for p in waiting if (when := _dispatch_after_time(metas[p])) is not None]
    if due and (seen_at is None or max(due) > datetime.fromisoformat(seen_at)):
        seen.pop(agent.key, None)
    unchanged = seen.get(agent.key) == fingerprint
    reason = count
    if unchanged:
        failed = state.get("failures", {}).get(agent.key)
        tries = int(agent.meta.get("retries", 3))
        busy = state.get("busy", {}).get(agent.key)
        if busy:
            # 10, 20, 40 minutes, then hourly, until a run gets the checkout it needs.
            wait = timedelta(minutes=min(int(config.get("busyRetryMinutes", 10)) * 2 ** (busy["count"] - 1), 60))
            at = datetime.fromisoformat(busy["at"]) + wait
            if now < at:
                return Decision(agent.key, "wait", f"{busy['dir']} was busy; retry at {at:%H:%M}")
            reason = f"retry: {busy['dir']} was busy"
        elif failed and failed["count"] <= tries:
            wait = timedelta(minutes=int(config.get("retryAfterMinutes", 15)) * 2 ** (failed["count"] - 1))
            at = datetime.fromisoformat(failed["at"]) + wait
            if now < at:
                return Decision(agent.key, "wait", f"its last run failed; retry {failed['count']} of {tries} at {at:%H:%M}")
            reason = f"retry {failed['count']} of {tries} after a failed run"
        elif failed:
            return Decision(agent.key, "wait", f"gave up after {failed['count']} failed runs; waiting for one of the {count} to change")
        else:
            return Decision(agent.key, "wait", f"{count} unchanged since its last run")
    return Candidate(agent, settings, seq, "item", reason, waiting=waiting, fingerprint=fingerprint, unchanged=unchanged)


def fire_item(config: dict, state: dict, cand: Candidate, choice: tuple[str, str | None], picked: str,
              now: datetime, dry_run: bool) -> Decision:
    """Start an item-triggered agent that got its slot, and remember the items it was started for."""
    agent = cand.agent
    fire_reason = f"{cand.reason}; {picked}"
    dispatch(config, state, agent, now, fire_reason, dry_run, items=[item_id(p) for p in sorted(cand.waiting)],
             choice=choice)
    if not dry_run:
        if not cand.unchanged:
            # New work starts a fresh count of failures.
            state.setdefault("failures", {}).pop(agent.key, None)
        state.setdefault("lastItems", {})[agent.key] = cand.fingerprint
        state.setdefault("lastItemsAt", {})[agent.key] = now.isoformat(timespec="seconds")
    return Decision(agent.key, "fire", fire_reason)


def log_tick(config: dict, state: dict, intensity: str, decisions: list[Decision]) -> None:
    """Log what changed: the intensity, and each agent's decision when it differs from the last one logged.

    A held agent is decided every tick; logging only the change keeps "why didn't X run?" answerable
    without a line per minute.
    """
    if state.get("lastIntensity") != intensity:
        log_event(config, {"event": "intensity", "intensity": intensity, "previous": state.get("lastIntensity")})
        state["lastIntensity"] = intensity
    last = state.setdefault("lastDecision", {})
    for d in decisions:
        signature = f"{d.action}|{d.reason}"
        if d.action == "fire" or last.get(d.agent) != signature:
            project, _, agent = d.agent.partition("/")
            log_event(config, {"event": "decision", "project": project, "agent": agent, "action": d.action, "reason": d.reason})
            last[d.agent] = signature


def find_agent(registry: Path, project: str, name: str) -> Agent:
    for proj, root in registry_projects(registry):
        if proj == project:
            for agent in load_agents(proj, root):
                if agent.name == name:
                    if agent.problems:
                        raise AutopilotError(f"{agent.key}: {'; '.join(agent.problems)}")
                    return agent
            raise AutopilotError(f"no agent {name!r} in {root / '.ana' / 'agents'}")
    raise AutopilotError(f"no project {project!r} in the registry")


def parse_duration(text: str) -> timedelta:
    match = re.fullmatch(r"(\d+)([mhd])", text)
    if not match:
        raise AutopilotError(f"bad duration {text!r}; use e.g. 30m, 2h, 1d")
    unit = {"m": "minutes", "h": "hours", "d": "days"}[match.group(2)]
    return timedelta(**{unit: int(match.group(1))})
