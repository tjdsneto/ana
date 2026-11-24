"""Install an agent into a project under the name Tiago picks, or rename one already there.

An agent's name is its file name (`.ana/agents/<name>.md`), its `name` field, its folder
(`.ana/agents/<name>/`), its skill, and the key the daemon tracks it by. Installing or
renaming keeps all of them in step, then syncs the project's skills.
"""
from __future__ import annotations

import re
from pathlib import Path

import autopilot_core as core
import skills

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _check_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise core.AutopilotError(f"agent name {name!r} must be lowercase letters, digits and dashes")


def install(project: str, root: Path, source: Path, name: str | None = None) -> list[str]:
    """Copy an agent file into the project, named `name` (default: the source's own name)."""
    try:
        meta, body = core.ana_items.parse(source.read_text())
    except OSError as err:
        raise core.AutopilotError(f"cannot read {source}: {err}") from err
    name = name or meta.get("name") or source.stem
    _check_name(name)
    target = root / ".ana" / "agents" / f"{name}.md"
    if target.exists():
        raise core.AutopilotError(f"{project} already has an agent named {name}; pick another name")
    meta["name"] = name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(core.ana_items.dump(meta, body))
    return [f"installed {target}", *skills.sync(project, root)]


def rename(project: str, root: Path, old: str, new: str, state: dict) -> list[str]:
    """Rename an agent everywhere its name lives. Mutates `state` (the daemon's keys)."""
    _check_name(new)
    agents_dir = root / ".ana" / "agents"
    source, target = agents_dir / f"{old}.md", agents_dir / f"{new}.md"
    if not source.is_file():
        raise core.AutopilotError(f"{project} has no agent named {old}")
    if target.exists() or (agents_dir / new).exists():
        raise core.AutopilotError(f"{project} already has an agent named {new}")
    if any(r["project"] == project and r["agent"] == old for r in state.get("running", [])):
        raise core.AutopilotError(f"{project}/{old} is running; rename it when it finishes")
    meta, body = core.ana_items.parse(source.read_text())
    meta["name"] = new
    target.write_text(core.ana_items.dump(meta, body))
    source.unlink()
    changes = [f"renamed {source.name} to {target.name}"]
    if (agents_dir / old).is_dir():
        (agents_dir / old).rename(agents_dir / new)
        changes.append(f"moved .ana/agents/{old}/ to .ana/agents/{new}/")
    # Earlier runs stay where they are but now belong to the new name, so `ask` still finds its session.
    for meta_path in sorted((root / ".ana" / "runs").glob("*/meta.json")):
        run_meta = core.load_json(meta_path, {})
        if run_meta.get("agent") == old:
            run_meta["agent"] = new
            run_meta.setdefault("formerName", old)
            core.save_json(meta_path, run_meta)
    for table in ("lastFired", "lastDecision"):
        keys = state.get(table, {})
        if f"{project}/{old}" in keys:
            keys[f"{project}/{new}"] = keys.pop(f"{project}/{old}")
    return changes + skills.sync(project, root)
