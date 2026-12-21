#!/usr/bin/env python3
"""harnesses.py takes the enabled list from agent-tools' user config (ana 0212)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harnesses  # noqa: E402

AGENT_TOOLS = Path(os.environ.get("AGENT_TOOLS_HOME", Path.home() / "projects" / "agent-tools"))

MANIFEST = """
[harness.claude]
skill_root = "~/.claude/skills"
[harness.claude.engines.claude]
binary = "claude-binary-not-on-path"
[harness.claude.agents]
dir = ".claude/agents"
file = "{name}.md"
layout = "flat"
format = "claude"

[harness.cursor]
skill_root = "~/.cursor/skills"
[harness.cursor.engines.cursor]
binary = "cursor-binary-not-on-path"
[harness.cursor.agents]
dir = ".cursor/agents"
file = "{name}.md"
layout = "flat"
format = "cursor"
"""


def check(cond: bool, msg: str) -> None:
    if not cond:
        print(f"FAIL {msg}")
        sys.exit(1)


def fresh(root: Path, home: Path, manifest: str | None, with_lib: bool, config: str | None) -> None:
    """An agent-tools copy at root and a home, then a cold reader pointed at them."""
    for path in (root, home):
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir(parents=True)
    if manifest is not None:
        (root / "manifest.toml").write_text(manifest, encoding="utf-8")
    if with_lib:
        (root / "lib").mkdir()
        shutil.copy(AGENT_TOOLS / "lib" / "user_config.py", root / "lib" / "user_config.py")
    if config is not None:
        (home / ".config" / "agent-tools").mkdir(parents=True)
        (home / ".config" / "agent-tools" / "config.toml").write_text(config, encoding="utf-8")
    os.environ["AGENT_TOOLS_HOME"] = str(root)
    os.environ["HOME"] = str(home)
    os.environ["XDG_CONFIG_HOME"] = str(home / ".config")
    harnesses._CACHE = None


def main() -> None:
    if not (AGENT_TOOLS / "lib" / "user_config.py").is_file():
        print("SKIP test_harnesses: agent-tools lib/user_config.py not found")
        return
    saved = {k: os.environ.get(k) for k in ("AGENT_TOOLS_HOME", "HOME", "XDG_CONFIG_HOME")}
    with tempfile.TemporaryDirectory() as t:
        root, home = Path(t) / "agent-tools", Path(t) / "home"
        try:
            # The user config decides, against a manifest with no [enabled].
            fresh(root, home, MANIFEST, True, 'harnesses = ["cursor"]\n')
            check(harnesses.enabled_names() == ["cursor"], f"config cursor-only gave {harnesses.enabled_names()}")
            check(list(harnesses.engines()) == ["cursor"], f"engines {list(harnesses.engines())}")
            check([a["harness"] for a in harnesses.agent_targets()] == ["cursor"], "agent targets not cursor-only")
            check(harnesses.all_engine_names() == {"claude", "cursor"}, "all_engine_names lost a defined engine")

            # No user config: what agent-tools detects (here, only Claude's folder exists).
            fresh(root, home, MANIFEST, True, None)
            (home / ".claude").mkdir()
            harnesses._CACHE = None
            check(harnesses.enabled_names() == ["claude"], f"detected {harnesses.enabled_names()}")

            # A copy without lib/user_config.py: the old [enabled] table, else every harness.
            fresh(root, home, MANIFEST + '\n[enabled]\nharnesses = ["claude"]\n', False, None)
            check(harnesses.enabled_names() == ["claude"], f"old [enabled] gave {harnesses.enabled_names()}")
            fresh(root, home, MANIFEST, False, None)
            check(harnesses.enabled_names() == ["claude", "cursor"], f"no [enabled] gave {harnesses.enabled_names()}")

            # A config naming no harness, or no manifest at all: the built-in fallback.
            fresh(root, home, MANIFEST, True, "harnesses = []\n")
            check(harnesses.registry() is harnesses.FALLBACK, "empty harness list did not fall back")
            fresh(root, home, None, True, None)
            check(harnesses.registry() is harnesses.FALLBACK, "missing manifest did not fall back")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            harnesses._CACHE = None
    print("OK test_harnesses")


if __name__ == "__main__":
    main()
