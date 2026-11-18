#!/usr/bin/env python3
"""Contract tests for the ana project registry."""
from __future__ import annotations

import json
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

    print("ok")


if __name__ == "__main__":
    main()
