#!/usr/bin/env python3
"""install refreshes the ana-project skill in every engine's installed copy."""
from __future__ import annotations

import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANON = ROOT / "skills" / "ana-project" / "SKILL.md"
REVIEW = ROOT / "skills" / "needs-a-look" / "SKILL.md"
SCRIPT = ROOT / "scripts" / "install-plugins"


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def load():
    mod = types.ModuleType("install_plugins")
    mod.__file__ = str(SCRIPT)
    exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), mod.__dict__)
    return mod


def plant(home: Path, rel: str, text: str) -> Path:
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def main() -> None:
    mod = load()
    canon = CANON.read_text()
    stale = "stale skill\n"
    copies = (
        ".claude/plugins/cache/ana/ana-learnings/1.2.0/skills/ana-project/SKILL.md",
        ".claude/plugins/cache/ana/ana-learnings/1.3.4/skills/ana-project/SKILL.md",
        ".codex/plugins/cache/ana/ana-learnings/1.0.0/skills/ana-project/SKILL.md",
        ".cursor/plugins/local/ana-learnings/skills/ana-project/SKILL.md",
    )
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        paths = [plant(home, rel, stale) for rel in copies]
        mod.refresh_installed_skills(home, dry=True)
        for path in paths:
            if path.read_text() != stale:
                fail(f"dry-run wrote {path}")
        mod.refresh_installed_skills(home, dry=False)
        for path in paths:
            if path.read_text() != canon:
                fail(f"installed skill was not refreshed: {path}")
            review = path.parents[1] / "needs-a-look" / "SKILL.md"
            if not REVIEW.is_file() or review.read_text() != REVIEW.read_text():
                fail(f"installed copy is missing needs-a-look: {review}")
        absent = home / ".claude/plugins/cache/ana/ana-learnings/9.9.9/skills/ana-project/SKILL.md"
        if absent.exists():
            fail("refresh created a plugin version that was not installed")
    print("ok")


if __name__ == "__main__":
    main()
