#!/usr/bin/env python3
"""Contract tests for the ana project registry."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import ana_registry


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


ROOT = SCRIPTS.parent
APPLY = SCRIPTS / "apply-ana-project"
REAL_REGISTRY = ROOT / "registry.json"


def run_apply(args: list[str], registry: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(APPLY), "--registry", str(registry), *args],
        capture_output=True, text=True, timeout=20,
    )


def real_registry_bytes() -> bytes | None:
    return REAL_REGISTRY.read_bytes() if REAL_REGISTRY.is_file() else None


def require_real_registry_unchanged(before: bytes | None) -> None:
    if real_registry_bytes() != before:
        fail("real registry.json changed")


UPDATE = SCRIPTS / "update-ana-projects"


def run_update(args: list[str], registry: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(UPDATE), "--registry", str(registry), *args],
        capture_output=True, text=True, timeout=30,
    )


def snapshot(root: Path) -> dict[str, bytes]:
    found = {}
    for path in root.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            found[str(path.relative_to(root))] = path.read_bytes()
    return found


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ana-registry-") as tmp:
        root = Path(tmp)
        registry = root / "registry.json"
        project = root / "demo"
        project.mkdir()

        try:
            ana_registry.load(registry)
            fail("load of a missing file should raise")
        except ana_registry.RegistryError:
            pass

        created = ana_registry.load_or_create(registry)
        if created != {"protocolVersion": 1, "projects": []}:
            fail(f"load_or_create missing file: {created}")
        if registry.exists():
            fail("load_or_create must not write the file")

        registry.write_text("{")
        try:
            ana_registry.load(registry)
            fail("invalid JSON should raise")
        except ana_registry.RegistryError:
            pass
        registry.write_text(json.dumps({"protocolVersion": True, "projects": []}))
        try:
            ana_registry.load(registry)
            fail("bool protocolVersion should raise")
        except ana_registry.RegistryError:
            pass

        registry.unlink()
        note = ana_registry.record_apply(registry, project, "wrapper", warned=False)
        if note is not None:
            fail(f"clean stamp returned {note}")
        data = json.loads(registry.read_text())
        if data["protocolVersion"] != 1 or len(data["projects"]) != 1:
            fail(f"unexpected registry: {data}")
        entry = data["projects"][0]
        if entry["path"] != str(project.resolve()):
            fail(f"path not resolved: {entry}")
        if entry["name"] != "demo" or entry["layout"] != "wrapper":
            fail(f"name or layout wrong: {entry}")
        if entry["appliedVersion"] != 1 or entry["appliedAt"] != date.today().isoformat():
            fail(f"stamp wrong: {entry}")
        if not registry.read_text().endswith("\n"):
            fail("registry file must end with a newline")

        note = ana_registry.record_apply(registry, project, "local", warned=False)
        data = json.loads(registry.read_text())
        if len(data["projects"]) != 1 or data["projects"][0]["layout"] != "local":
            fail(f"second stamp did not update in place: {data}")

        stamped_at = data["projects"][0]["appliedAt"]
        note = ana_registry.record_apply(registry, project, "local", warned=True)
        if note != "version not advanced":
            fail(f"warning note: {note}")
        data = json.loads(registry.read_text())
        if data["projects"][0]["appliedVersion"] != 1:
            fail("warning advanced the version")
        if data["projects"][0]["appliedAt"] != stamped_at:
            fail("warning refreshed appliedAt")

        other = root / "other"
        other.mkdir()
        note = ana_registry.record_apply(registry, other, "wrapper", warned=True)
        if note != "version not advanced":
            fail(f"new warning note: {note}")
        data = json.loads(registry.read_text())
        if len(data["projects"]) != 2:
            fail(f"expected two projects: {data}")
        fresh = next(e for e in data["projects"] if e["name"] == "other")
        if fresh["appliedVersion"] != 0 or fresh["appliedAt"] != date.today().isoformat():
            fail(f"new warned entry: {fresh}")

    before_real = real_registry_bytes()
    with tempfile.TemporaryDirectory(prefix="ana-apply-") as tmp:
        root = Path(tmp) / "proj"
        root.mkdir()
        registry = Path(tmp) / "registry.json"
        dry = run_apply(["--layout", "wrapper", "--root", str(root), "--dry-run"], registry)
        if dry.returncode != 0:
            fail(f"dry-run exited {dry.returncode}: {dry.stderr}")
        if "WOULD create" not in dry.stdout:
            fail(f"dry-run listed nothing:\n{dry.stdout}")
        if registry.exists():
            fail("dry-run wrote the registry")
        if (root / ".ana" / "settings.json").exists():
            fail("dry-run created settings.json")

        first = run_apply(["--layout", "wrapper", "--root", str(root)], registry)
        if first.returncode != 0:
            fail(f"apply exited {first.returncode}: {first.stderr}")
        if not (root / ".ana" / "settings.json").is_file():
            fail("apply did not create settings.json")
        data = json.loads(registry.read_text())
        if len(data["projects"]) != 1 or data["projects"][0]["appliedVersion"] != 1:
            fail(f"first apply registry: {data}")
        if data["projects"][0]["path"] != str(root.resolve()):
            fail("registered path is not resolved")
        reminder = f"Commit {registry.resolve()} in its own repository"
        if reminder not in first.stdout:
            fail(f"apply changed the registry without saying to commit it:\n{first.stdout}")
        if reminder in dry.stdout:
            fail("dry-run asked for a registry commit")

        second = run_apply(["--layout", "wrapper", "--root", str(root)], registry)
        if second.returncode != 0:
            fail(f"second apply exited {second.returncode}: {second.stderr}")
        if reminder in second.stdout:
            fail("apply asked for a commit of an unchanged registry")
        data = json.loads(registry.read_text())
        if len(data["projects"]) != 1:
            fail(f"second apply added a row: {data}")

        learnings = root / ".ana" / "learnings.md"
        learnings.write_text("keep me\n")
        settings = root / ".claude" / "settings.json"
        settings.write_text("{")
        warned = run_apply(["--layout", "wrapper", "--root", str(root)], registry)
        if warned.returncode != 0:
            fail(f"warned apply exited {warned.returncode}: {warned.stderr}")
        if "version not advanced" not in warned.stdout:
            fail(f"missing version note:\n{warned.stdout}")
        if learnings.read_text() != "keep me\n":
            fail("learnings was rewritten")
        data = json.loads(registry.read_text())
        if len(data["projects"]) != 1 or data["projects"][0]["appliedVersion"] != 1:
            fail(f"warning changed the stamp: {data}")
    require_real_registry_unchanged(before_real)

    before_real = real_registry_bytes()
    with tempfile.TemporaryDirectory(prefix="ana-update-") as tmp:
        base = Path(tmp)
        registry = base / "registry.json"
        missing = run_update([], registry)
        if missing.returncode != 2:
            fail(f"missing registry exited {missing.returncode}")
        if registry.exists():
            fail("update created a missing registry")

        registry.write_text("{")
        invalid = run_update([], registry)
        if invalid.returncode != 2:
            fail(f"invalid registry exited {invalid.returncode}")
        if registry.read_text() != "{":
            fail("invalid registry was rewritten")

        project = base / "partial"
        project.mkdir()
        (project / "CLAUDE.md").write_text("personal\n")
        ana = project / ".ana"
        ana.mkdir()
        (ana / "settings.json").write_text('{"version": 1}\n')
        (ana / "learnings.md").write_text("keep me\n")
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{
                "path": str(project.resolve()),
                "name": project.name,
                "layout": "wrapper",
                "appliedVersion": 0,
                "appliedAt": "2026-11-18",
            }],
        }, indent=2) + "\n")
        before = registry.read_text()
        files_before = snapshot(project)
        preview = run_update([], registry)
        if preview.returncode != 0:
            fail(f"preview exited {preview.returncode}: {preview.stderr}")
        line = f"{project.name}  {project.resolve()}  applied 0  behind"
        if line not in preview.stdout or "protocol 1" not in preview.stdout:
            fail(f"preview shape:\n{preview.stdout}")
        if "WOULD create" not in preview.stdout:
            fail(f"preview hid the actions:\n{preview.stdout}")
        if registry.read_text() != before or snapshot(project) != files_before:
            fail("preview wrote the registry or the project")

        applied = run_update(["--apply"], registry)
        if applied.returncode != 0:
            fail(f"apply exited {applied.returncode}: {applied.stderr}")
        if (project / "CLAUDE.md").read_text() != "personal\n":
            fail("CLAUDE.md changed")
        if (project / ".ana" / "learnings.md").read_text() != "keep me\n":
            fail("learnings changed")
        if not (project / ".ana" / "mistakes.json").is_file():
            fail("apply did not create the missing mistakes file")
        data = json.loads(registry.read_text())
        if data["projects"][0]["appliedVersion"] != 1:
            fail(f"apply did not stamp: {data}")

        data["projects"][0]["appliedVersion"] = 0
        registry.write_text(json.dumps(data, indent=2) + "\n")
        quiet_before = snapshot(project)
        quiet = run_update(["--apply"], registry)
        if quiet.returncode != 0:
            fail(f"stamp-only apply exited {quiet.returncode}: {quiet.stderr}")
        if snapshot(project) != quiet_before:
            fail("stamp-only apply wrote a project file")
        data = json.loads(registry.read_text())
        if data["projects"][0]["appliedVersion"] != 1:
            fail(f"stamp-only apply left {data}")

        data["projects"][0]["appliedVersion"] = 2
        registry.write_text(json.dumps(data, indent=2) + "\n")
        ahead = run_update(["--apply"], registry)
        if ahead.returncode != 0 or "ahead" not in ahead.stdout:
            fail(f"ahead preview:\n{ahead.stdout}")
        data = json.loads(registry.read_text())
        if data["projects"][0]["appliedVersion"] != 2:
            fail("ahead project was modified")

        gone = str(base / "gone")
        data["projects"].append({
            "path": gone,
            "name": "gone",
            "layout": "wrapper",
            "appliedVersion": 1,
            "appliedAt": "2026-11-18",
        })
        registry.write_text(json.dumps(data, indent=2) + "\n")
        reported = run_update([], registry)
        if reported.returncode != 0 or f"gone  {gone}  applied 1  missing" not in reported.stdout:
            fail(f"missing line:\n{reported.stdout}")
        if gone not in registry.read_text():
            fail("preview dropped the missing entry")
        pruned = run_update(["--prune"], registry)
        if pruned.returncode != 0 or f"prune {gone}" not in pruned.stdout:
            fail(f"prune output:\n{pruned.stdout}")
        if gone in registry.read_text():
            fail("prune left the entry")

        unknown = run_update(["--project", str(base / "nope")], registry)
        if unknown.returncode != 2:
            fail(f"unknown --project exited {unknown.returncode}")

        broken = base / "broken"
        broken.mkdir()
        (broken / ".ana").mkdir()
        (broken / ".claude").mkdir()
        (broken / ".ana" / "learnings.md").write_text("keep me\n")
        (broken / ".claude" / "settings.json").write_text("{")
        data = json.loads(registry.read_text())
        data["projects"].append({
            "path": str(broken.resolve()),
            "name": broken.name,
            "layout": "wrapper",
            "appliedVersion": 1,
            "appliedAt": "2026-11-18",
        })
        registry.write_text(json.dumps(data, indent=2) + "\n")
        bad = run_update(["--apply", "--project", str(broken)], registry)
        if bad.returncode != 1:
            fail(f"warned update exited {bad.returncode}: {bad.stderr}\n{bad.stdout}")
        if (broken / ".ana" / "learnings.md").read_text() != "keep me\n":
            fail("warned update rewritten learnings")
    require_real_registry_unchanged(before_real)

    before_real = real_registry_bytes()
    with tempfile.TemporaryDirectory(prefix="ana-discover-") as tmp:
        base = Path(tmp)
        registry = base / "registry.json"
        registry.write_text('{"protocolVersion": 1, "projects": []}\n')

        dirty = base / "dirty"
        (dirty / ".ana").mkdir(parents=True)
        (dirty / ".ana" / "settings.json").write_text('{"version": 1}\n')
        (dirty / "sentinel.txt").write_text("stay\n")

        clean = base / "clean"
        made = run_apply(["--layout", "wrapper", "--root", str(clean)], registry)
        if made.returncode != 0:
            fail(f"setup apply exited {made.returncode}: {made.stderr}")
        data = json.loads(registry.read_text())
        data["projects"] = [entry for entry in data["projects"] if entry["name"] != "clean"]
        registry.write_text(json.dumps(data, indent=2) + "\n")
        clean_before = snapshot(clean)

        nested = base / "nest" / "deep"
        (nested / ".ana").mkdir(parents=True)
        (nested / ".ana" / "settings.json").write_text('{"version": 1}\n')

        found = run_update(["--discover", str(base), "--apply"], registry)
        if found.returncode != 0:
            fail(f"discover exited {found.returncode}: {found.stderr}\n{found.stdout}")
        data = json.loads(registry.read_text())
        by_name = {entry["name"]: entry for entry in data["projects"]}
        if "dirty" not in by_name or by_name["dirty"]["appliedVersion"] != 0:
            fail(f"dirty discover: {data}")
        if (dirty / ".ana" / "learnings.md").exists():
            fail("discover --apply wrote into the newly listed project")
        if (dirty / "sentinel.txt").read_text() != "stay\n":
            fail("sentinel changed")
        if "clean" not in by_name or by_name["clean"]["appliedVersion"] != 1:
            fail(f"clean discover did not stamp: {data}")
        if snapshot(clean) != clean_before:
            fail("stamping the clean project wrote a file")
        if str(nested.resolve()) in registry.read_text():
            fail("discover descended past one directory")

        held = base / "held"
        held.mkdir()
        subprocess.run(["git", "-C", str(held), "init", "-q"], check=True, timeout=15)
        (held / ".gitignore").write_text(".ana/\n")
        (held / ".ana").mkdir()
        (held / ".ana" / "settings.json").write_text('{"version": 1}\n')
        data = json.loads(registry.read_text())
        data["projects"].append({
            "path": str(held.resolve()),
            "name": "held",
            "layout": "wrapper-git",
            "appliedVersion": 1,
            "appliedAt": "2026-11-18",
        })
        registry.write_text(json.dumps(data, indent=2) + "\n")
        again = run_update(["--discover", str(base)], registry)
        if again.returncode != 0:
            fail(f"second discover exited {again.returncode}: {again.stderr}")
        data = json.loads(registry.read_text())
        held_entry = next(entry for entry in data["projects"] if entry["name"] == "held")
        if held_entry["layout"] != "wrapper-git":
            fail(f"discover rewrote layout: {held_entry}")
    require_real_registry_unchanged(before_real)

    skill = (ROOT / "skills" / "ana-project" / "SKILL.md").read_text()
    readme = (ROOT / "README.md").read_text()
    for needle in (
        "agent-layer/registry.json",
        "protocol version last applied",
        "update-ana-projects",
        "settings.json` gains no keys",
        "Do not invent keys.",
    ):
        if needle not in skill:
            fail(f"skill missing: {needle}")
    start = skill.split("## On every session in an ana project", 1)[1].split("\n## ", 1)[0]
    for needle in ("settings.json", "learnings.md", "mistakes.json", "MEMORY.md"):
        if needle not in start:
            fail(f"session-start lost {needle}")
    if "registry.json" in start:
        fail("session-start lists the registry")
    for needle in ("`registry.json`", "`scripts/update-ana-projects`"):
        if needle not in readme:
            fail(f"readme missing: {needle}")

    print("ok")


if __name__ == "__main__":
    main()
