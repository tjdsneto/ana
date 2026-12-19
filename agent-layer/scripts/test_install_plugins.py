#!/usr/bin/env python3
"""install refreshes the ana-project skill in every engine's installed copy."""
from __future__ import annotations

import json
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


def test_codex_session_hook(mod) -> None:
    """The session-rules group is appended last under SessionStart, once, leaving every other group as it was."""
    registry = {"hooks": [{"type": "command", "command": "/x/registry-hook codex ensure"}]}
    stop = {"hooks": [{"type": "command", "command": "/x/play-stop-sound"}]}
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        path = plant(home, ".codex/hooks.json", json.dumps({"hooks": {"SessionStart": [registry], "Stop": [stop]}}))
        before = path.read_bytes()
        mod.ensure_codex_session_hook(home, dry=True)
        if path.read_bytes() != before:
            fail("dry run changed ~/.codex/hooks.json")
        mod.ensure_codex_session_hook(home, dry=False)
        data = json.loads(path.read_text())
        start = data["hooks"]["SessionStart"]
        if len(start) != 2 or start[0] != registry:
            fail(f"the existing SessionStart group moved or changed: {start}")
        command = start[1]["hooks"][0]["command"]
        if command != f"{mod.SESSION_RULES} codex" or not command.endswith("session-rules codex"):
            fail(f"wrong session-rules command: {command}")
        if start[1].get("matcher") != "*" or data["hooks"]["Stop"] != [stop]:
            fail(f"wrong group or Stop changed: {data}")
        after = path.read_bytes()
        mod.ensure_codex_session_hook(home, dry=False)
        if path.read_bytes() != after:
            fail("a second run changed ~/.codex/hooks.json")
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        mod.ensure_codex_session_hook(home, dry=False)
        data = json.loads((home / ".codex" / "hooks.json").read_text())
        if list(data["hooks"]) != ["SessionStart"] or len(data["hooks"]["SessionStart"]) != 1:
            fail(f"a missing hooks.json was not created with only the new group: {data}")


def test_agy_guard_plugin(mod) -> None:
    """The Antigravity plugin is staged with its hook pointing at the adapter's absolute path."""
    with tempfile.TemporaryDirectory() as t:
        dest = Path(t) / "agent-guard"
        src = mod.ROOT / "plugins" / "agy"
        adapter = src / "agent-guard-agy"
        mod.render_agy_guard(src, dest, adapter)
        hooks = json.loads((dest / "hooks.json").read_text())
        command = hooks["agent-guard"]["PreToolUse"][0]["hooks"][0]["command"]
        if "__GUARD__" in command or str(adapter) not in command:
            fail(f"staged agy hooks do not point at the adapter: {command}")
        if not (dest / "plugin.json").is_file() or not (dest / "agent-guard-agy").is_file():
            fail("staged agy plugin is missing its files")
    mod.ensure_agy_guard(True)


def main() -> None:
    mod = load()
    test_codex_session_hook(mod)
    test_agy_guard_plugin(mod)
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
