#!/usr/bin/env python3
"""The roadmap: milestone files under `.ana/roadmap/<id>.md`, which of them are active on a date, what is
wrong with them, and what is wrong with an issue's `milestone` link (ana 0122).

The design is docs/superpowers/specs/2026-12-13-compass-roadmap-milestones-design.md, sections 5.2 to 5.4.
The planner writes these files by hand; this module only reads them. `deviations.md` in the same folder is
the log of work that left the plan and is never read as a milestone."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import ana_items

ROADMAP_DIR = Path(".ana") / "roadmap"
DEVIATIONS = "deviations.md"
KINDS = ("date", "goal")
STATUSES = ("open", "done", "dropped")
MAINTENANCE = "maintenance"
DATE_KEYS = ("starts", "ends", "reviewBy")


@dataclass
class Roadmap:
    """What `.ana/roadmap/` holds: the milestones that parse, by id, and the files that do not, by name."""
    exists: bool = False
    milestones: dict[str, dict[str, str]] = field(default_factory=dict)
    broken: dict[str, str] = field(default_factory=dict)


def folder(root: Path) -> Path:
    return root / ROADMAP_DIR


def _day(value: str) -> date:
    return date.fromisoformat(value)


def _problem(path: Path, meta: dict[str, str]) -> str | None:
    """Why a milestone file's frontmatter cannot be read as a milestone, or None."""
    if not meta:
        return "has no frontmatter"
    if not meta.get("id"):
        return "has no id"
    if meta["id"] != path.stem:
        return f"id {meta['id']!r} is not its file name ({path.stem})"
    if not meta.get("title"):
        return "has no title"
    if meta.get("kind") not in KINDS:
        return f"kind {meta.get('kind', '')!r} is not one of {', '.join(KINDS)}"
    if meta.get("status") not in STATUSES:
        return f"status {meta.get('status', '')!r} is not one of {', '.join(STATUSES)}"
    for key in DATE_KEYS:
        if meta.get(key):
            try:
                _day(meta[key])
            except ValueError:
                return f"{key} {meta[key]!r} is not a date (YYYY-MM-DD)"
    if meta.get("lockedAt"):
        try:
            datetime.fromisoformat(meta["lockedAt"])
        except ValueError:
            return f"lockedAt {meta['lockedAt']!r} is not a date"
    return None


def load(root: Path) -> Roadmap:
    """Read every milestone file of the project at `root`. A file that does not parse is reported in
    `broken` with the reason, never raised."""
    where = folder(root)
    roadmap = Roadmap(exists=where.is_dir())
    if not roadmap.exists:
        return roadmap
    for path in sorted(where.glob("*.md")):
        if path.name == DEVIATIONS:
            continue
        try:
            meta, _body = ana_items.parse(path.read_text())
        except (OSError, UnicodeDecodeError, ana_items.ItemError) as err:
            roadmap.broken[path.name] = str(err)
            continue
        reason = _problem(path, meta)
        if reason:
            roadmap.broken[path.name] = reason
        else:
            roadmap.milestones[meta["id"]] = meta
    return roadmap


def is_active(meta: dict[str, str], today: date) -> bool:
    """A milestone is active when it is locked, open, on or after its `starts`, and, for a date milestone, on
    or before its `ends`. A goal milestone past its `reviewBy` stays active: that date is a reminder. The
    answer depends only on the milestone's own file, never on its parent's."""
    if not meta.get("lockedAt") or meta.get("status") != "open" or not meta.get("starts"):
        return False
    try:
        if today < _day(meta["starts"]):
            return False
        if meta.get("kind") == "date":
            return bool(meta.get("ends")) and today <= _day(meta["ends"])
    except ValueError:
        return False
    return meta.get("kind") == "goal"


def active(roadmap: Roadmap, today: date) -> list[dict[str, str]]:
    return [meta for meta in roadmap.milestones.values() if is_active(meta, today)]


def where_it_stands(meta: dict[str, str], today: date) -> str:
    """One word for a milestone on `today`: active, draft, upcoming, ended, done, dropped, or inactive (locked
    and open but missing a date `ana roadmap check` reports)."""
    if meta.get("status") != "open":
        return meta.get("status", "")
    if is_active(meta, today):
        return "active"
    if not meta.get("lockedAt"):
        return "draft"
    if meta.get("starts") and today < _day(meta["starts"]):
        return "upcoming"
    if meta.get("kind") == "date" and meta.get("ends") and today > _day(meta["ends"]):
        return "ended"
    return "inactive"


def check(roadmap: Roadmap) -> list[dict[str, str]]:
    """What is wrong with the roadmap, as {"ref", "message"}: a file that does not parse, a goal milestone
    without `reviewBy`, a date milestone without `ends` or ending before it starts, a milestone without
    `starts`, a `parent` that does not exist, and an open child under a closed parent."""
    problems = [{"ref": name, "message": f"does not parse: {why}"} for name, why in roadmap.broken.items()]
    broken_ids = {Path(name).stem for name in roadmap.broken}
    for mid, meta in roadmap.milestones.items():
        if not meta.get("starts"):
            problems.append({"ref": mid, "message": "has no starts"})
        if meta["kind"] == "goal" and not meta.get("reviewBy"):
            problems.append({"ref": mid, "message": "is a goal milestone without reviewBy"})
        if meta["kind"] == "date":
            if not meta.get("ends"):
                problems.append({"ref": mid, "message": "is a date milestone without ends"})
            elif meta.get("starts") and _day(meta["ends"]) < _day(meta["starts"]):
                problems.append({"ref": mid, "message": f"ends {meta['ends']} before it starts ({meta['starts']})"})
        parent_id = meta.get("parent")
        if not parent_id:
            continue
        parent = roadmap.milestones.get(parent_id)
        if parent is None:
            if parent_id not in broken_ids:
                problems.append({"ref": mid, "message": f"parent {parent_id} has no milestone file"})
        elif meta["status"] == "open" and parent["status"] != "open":
            problems.append({"ref": mid, "message": f"is open under {parent_id}, which is {parent['status']}"})
    return problems


def issue_warnings(meta: dict[str, str], roadmap: Roadmap) -> list[str]:
    """What is wrong with an open issue's `milestone` key, as warnings: never errors, because a missing or
    stale link must not stop the backlog. No key means unplanned, which is valid."""
    target = meta.get("milestone")
    if not target or meta.get("state") == "done":
        return []
    item_id = meta.get("id", "?")
    if target == MAINTENANCE:
        if meta.get("type") == "bug":
            return []
        kind = meta.get("type") or "not set"
        return [f"issue {item_id} has milestone maintenance but its type is {kind}; the maintenance lane is for bugs"]
    if target in roadmap.milestones:
        return []
    if f"{target}.md" in roadmap.broken:
        return [f"issue {item_id} names milestone {target}, whose file does not parse"]
    return [f"issue {item_id} names milestone {target}, which has no file in {ROADMAP_DIR}/"]
