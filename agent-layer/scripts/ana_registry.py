#!/usr/bin/env python3
"""Read and stamp agent-layer/registry.json. Does not write project files."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

LAYOUTS = {"local", "wrapper", "wrapper-git"}
ENTRY_STRINGS = ("path", "name", "appliedAt")


class RegistryError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def default_registry_path() -> Path:
    return Path(__file__).resolve().parent.parent / "registry.json"


def invalid_reason(data: object) -> str | None:
    if not isinstance(data, dict):
        return "not a JSON object"
    version = data.get("protocolVersion")
    if isinstance(version, bool) or not isinstance(version, int):
        return "protocolVersion is not an integer"
    projects = data.get("projects")
    if not isinstance(projects, list):
        return "projects is not a list"
    for index, entry in enumerate(projects):
        if not isinstance(entry, dict):
            return f"projects[{index}] is not an object"
        for key in ENTRY_STRINGS:
            if not isinstance(entry.get(key), str):
                return f"projects[{index}].{key} is not a string"
        applied = entry.get("appliedVersion")
        if isinstance(applied, bool) or not isinstance(applied, int):
            return f"projects[{index}].appliedVersion is not an integer"
        if entry.get("layout") not in LAYOUTS:
            return f"projects[{index}].layout is not a known layout"
    return None


def load(path: Path) -> dict:
    if not path.is_file():
        raise RegistryError(f"registry missing: {path}")
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as err:
        raise RegistryError(f"registry invalid: {path}: {err}") from err
    reason = invalid_reason(data)
    if reason:
        raise RegistryError(f"registry invalid: {path}: {reason}")
    return data


def load_or_create(path: Path) -> dict:
    if not path.exists():
        return {"protocolVersion": 1, "projects": []}
    return load(path)


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def _find(projects: list, resolved: str) -> dict | None:
    for entry in projects:
        if entry.get("path") == resolved:
            return entry
    return None


def record_apply(path: Path, root: Path, layout: str, warned: bool) -> str | None:
    data = load_or_create(path)
    resolved = str(root.resolve())
    entry = _find(data["projects"], resolved)
    today = date.today().isoformat()
    is_new = entry is None
    if entry is None:
        entry = {
            "path": resolved,
            "name": root.name,
            "layout": layout,
            "appliedVersion": 0,
            "appliedAt": today,
        }
        data["projects"].append(entry)
    else:
        entry["name"] = root.name
        entry["layout"] = layout
    note = None
    if warned:
        note = "version not advanced"
    else:
        entry["appliedVersion"] = data["protocolVersion"]
        entry["appliedAt"] = today
    if is_new and warned:
        entry["appliedAt"] = today
    save(path, data)
    return note


def insert_unstamped(path: Path, root: Path, layout: str) -> None:
    data = load(path)
    resolved = str(root.resolve())
    if _find(data["projects"], resolved) is not None:
        return
    data["projects"].append({
        "path": resolved,
        "name": root.name,
        "layout": layout,
        "appliedVersion": 0,
        "appliedAt": date.today().isoformat(),
    })
    save(path, data)
