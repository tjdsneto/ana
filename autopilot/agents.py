"""Install an agent into a project under the name Tiago picks, or rename one already there.

An agent's name is its folder (`.ana/agents/<name>/`), the file in it (`<name>.md`), its `name`
field, its skill, and the key the daemon tracks it by. Installing or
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
    target = core.agent_file(root, name)
    if target.parent.exists():
        raise core.AutopilotError(f"{project} already has an agent named {name}; pick another name")
    meta["name"] = name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(core.ana_items.dump(meta, body))
    return [f"installed {target}", *skills.sync(project, root)]


def rename(project: str, root: Path, old: str, new: str, state: dict) -> list[str]:
    """Rename an agent everywhere its name lives. Mutates `state` (the daemon's keys)."""
    _check_name(new)
    source = core.agent_file(root, old)
    if not source.is_file():
        raise core.AutopilotError(f"{project} has no agent named {old}")
    if core.agent_file(root, new).parent.exists():
        raise core.AutopilotError(f"{project} already has an agent named {new}")
    if any(r["project"] == project and r["agent"] == old for r in state.get("running", [])):
        raise core.AutopilotError(f"{project}/{old} is running; rename it when it finishes")
    # The folder carries everything with it: the definition, the skill, what the agent keeps.
    source.parent.rename(core.agent_file(root, new).parent)
    moved = core.agent_file(root, new).parent / source.name
    meta, body = core.ana_items.parse(moved.read_text())
    meta["name"] = new
    core.agent_file(root, new).write_text(core.ana_items.dump(meta, body))
    moved.unlink()
    changes = [f"renamed .ana/agents/{old}/ to .ana/agents/{new}/"]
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
