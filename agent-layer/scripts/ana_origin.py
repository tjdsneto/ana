"""Where an item was born (ana 0119): the session or autopilot run that filed it, and that session's intent.

`ana issue new` stamps it. The agent registry (agent-tools, `agt registry`) keeps each session's intent,
topics and notes; ana copies what it needs onto the item, so the item reads on its own even after the
registry forgets the session, and then tells the session which item it filed, so the link reads from both
sides. Agent-tools knows nothing of ana's items or plans: both calls are plain registry commands.

The origin is not `coordinatedBy`: that names the session following an item now and changes when another
session adopts it; the origin names where the item was born and never changes.

Anything that goes wrong with the registry (no `agt`, an error, output it cannot read) only leaves the
intent out: filing an item never fails because of it.

Standard library only, like the rest of agent-layer.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

# The session's latest decisions copied into the Found via line; the rest stay in the registry.
DECIDED_KEPT = 3
REGISTRY_TIMEOUT = 10


def session(environ: Mapping[str, str], engines: Mapping[str, dict], explicit: str | None = None) -> tuple[str | None, str] | None:
    """The session acting, as (engine, id): `explicit` (engine unknown), else $CLAUDE_CODE_SESSION_ID (claude),
    else $ANA_SESSION_ID (engine unknown), else the first session variable set among the harnesses' engines."""
    if explicit:
        return None, explicit
    order = [("claude", "CLAUDE_CODE_SESSION_ID"), (None, "ANA_SESSION_ID"),
             *((name, engine["session_env"]) for name, engine in engines.items() if engine.get("session_env"))]
    for engine, var in order:
        if environ.get(var):
            return engine, environ[var]
    return None


def _registry(words: list[str], engine: str | None, run: Callable) -> subprocess.CompletedProcess | None:
    command = ["agt", "registry", *words, *(["--type", engine] if engine else [])]
    try:
        return run(command, capture_output=True, text=True, timeout=REGISTRY_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None


def registry_context(engine: str | None, session_id: str, run: Callable = subprocess.run) -> dict | None:
    """The session's intent (id and title) and the latest decided notes of the intent and of the topic open
    now, oldest first; None when the registry cannot say."""
    out = _registry(["topics", "--session", session_id], engine, run)
    if out is None or out.returncode != 0:
        return None
    try:
        data = json.loads(out.stdout)
    except ValueError:
        return None
    intent = data.get("intent") if isinstance(data, dict) else None
    if not isinstance(intent, dict) or not intent.get("id"):
        return None
    topic = data.get("topic")
    wanted = {intent["id"], *([topic["id"]] if isinstance(topic, dict) and topic.get("id") else [])}
    notes = [n for t in data.get("topics") or [] if isinstance(t, dict) and t.get("id") in wanted
             for n in t.get("notes") or []
             if isinstance(n, dict) and n.get("kind") == "decided" and str(n.get("text") or "").strip()]
    notes.sort(key=lambda n: str(n.get("at") or ""))
    decided = [n["text"].strip().rstrip(".") for n in notes]
    return {"intent": intent["id"], "title": str(intent.get("title") or ""), "decided": decided[-DECIDED_KEPT:]}


def origin(environ: Mapping[str, str], engines: Mapping[str, dict], explicit: str | None = None,
           run: Callable = subprocess.run) -> dict | None:
    """What to stamp on an item filed now: `meta` (frontmatter keys), `found_via` (the body line's text) and
    `session` (the session to tell, or None). Inside an autopilot run the run is stamped, not the engine's
    session. None when no session or run is filing."""
    run_dir = environ.get("ANA_RUN_DIR")
    if run_dir:
        name = Path(run_dir).name
        return {"meta": {"filedBy": f"run:{name}"}, "found_via": f"filed by the autopilot run {name}.", "session": None}
    found = session(environ, engines, explicit)
    if not found:
        return None
    engine, session_id = found
    who = f"{engine}:{session_id}" if engine else session_id
    meta = {"filedBy": who}
    context = registry_context(engine, session_id, run)
    if context:
        meta["filedIntent"] = context["intent"]
        line = f'filed in session {who}, under the intent "{context["title"]}" ({context["intent"]}).'
        if context["decided"]:
            line += " Decided: " + " ".join(f"({n}) {text}." for n, text in enumerate(context["decided"], 1))
    else:
        line = f"filed in session {who}."
    return {"meta": meta, "found_via": line, "session": found}


def tell_session(found: tuple[str | None, str], project: str, item_id: str, title: str,
                 run: Callable = subprocess.run) -> None:
    """Leave a `done` note on the filing session naming the item, so the session lists what it filed."""
    engine, session_id = found
    _registry(["note", "done", f"filed {project} issue {item_id}: {title}", "--session-id", session_id],
              engine, run)
