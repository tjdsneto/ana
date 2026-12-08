"""Read the canonical enabled-harness registry from agent-tools/manifest.toml.

Ana uses it to answer three questions:
  * which engines may an agent be set to (harness enabled, engine defined);
  * which harness owns a project-agent target (folder, filename, renderer);
  * which harness dirs does a project need for the engines its agents name.

When agent-tools is not checked out, the fallback is the five-harness set this
daemon shipped before the registry existed.
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

FALLBACK = {
    "enabled": {"harnesses": ["claude", "cursor", "codex", "agy", "dsh"]},
    "harness": {
        "claude": {
            "engines": {
                "claude": {"binary": "claude", "provider": "anthropic", "session_env": "CLAUDE_CODE_SESSION_ID",
                            "models_adapter": "claude", "id_kind": "alias", "tools_off": "disabled (--tools '')", "family": "claude"},
                "deepseek": {"binary": "claude-deepseek", "provider": "deepseek", "session_env": "CLAUDE_CODE_SESSION_ID",
                              "models_adapter": "deepseek", "id_kind": "canonical", "tools_off": "disabled (--tools '')", "family": "claude"},
            },
            "agents": {"dir": ".claude/agents", "file": "{name}.md", "layout": "flat", "format": "claude"},
        },
        "cursor": {
            "engines": {"cursor": {"binary": "agent", "provider": "cursor-plan", "session_env": "CURSOR_CONVERSATION_ID",
                                    "models_adapter": "cursor", "id_kind": "model", "tools_off": "not supported (no tools flag)", "family": "cursor"}},
            "agents": {"dir": ".cursor/agents", "file": "{name}.md", "layout": "flat", "format": "cursor"},
        },
        "codex": {
            "engines": {"codex": {"binary": "codex", "provider": "openai", "session_env": "CODEX_THREAD_ID",
                                   "models_adapter": "codex", "id_kind": "canonical", "tools_off": "not supported (no tools flag)", "family": "codex"}},
            "agents": {"dir": ".codex/agents", "file": "{name}.toml", "layout": "flat", "format": "codex"},
        },
        "agy": {
            "engines": {"agy": {"binary": "agy", "provider": "google", "session_env": "AGY_CONVERSATION_ID",
                                 "models_adapter": "agy", "id_kind": "model", "tools_off": "read-only (--mode plan)", "family": "agy"}},
            "agents": {"dir": ".agents/agents", "file": "{name}/agent.md", "layout": "per-dir", "format": "antigravity"},
        },
        "dsh": {
            "engines": {"dsh": {"binary": "dsh", "provider": "deepseek", "session_env": "DSH_SESSION_ID",
                                 "models_adapter": "dsh", "id_kind": "model", "tools_off": "read-only (--permission-mode read-only)", "family": "dsh"}},
            "agents": {"dir": ".dsh/skills", "file": "{name}/SKILL.md", "layout": "per-dir", "format": "dsh"},
        },
    },
}

_CACHE: dict | None = None


def manifest_path() -> Path:
    return Path(os.environ.get("AGENT_TOOLS_HOME", Path.home() / "projects" / "agent-tools")) / "manifest.toml"


def registry() -> dict:
    global _CACHE
    if _CACHE is None:
        try:
            data = tomllib.loads(manifest_path().read_text(encoding="utf-8"))
            if not data.get("enabled", {}).get("harnesses"):
                raise ValueError("manifest has no enabled harnesses")
            _CACHE = data
        except (OSError, ValueError):
            _CACHE = FALLBACK
    return _CACHE


def enabled_names(data: dict | None = None) -> list[str]:
    data = data or registry()
    defined = data.get("harness", {})
    return [h for h in data.get("enabled", {}).get("harnesses", []) if h in defined]


def engines(data: dict | None = None) -> dict[str, dict]:
    """engine -> route fields + harness, for enabled harnesses only, in manifest order."""
    data = data or registry()
    out: dict[str, dict] = {}
    for harness in enabled_names(data):
        for engine, route in data["harness"][harness].get("engines", {}).items():
            out[engine] = {"harness": harness, **route}
    return out


def all_engine_names(data: dict | None = None) -> set[str]:
    data = data or registry()
    return {e for harness in data.get("harness", {}).values() for e in harness.get("engines", {})}


def harness_for_engine(engine: str, data: dict | None = None) -> str | None:
    route = engines(data).get(engine)
    return route["harness"] if route else None


def agent_targets(used_engines: set[str] | None = None, data: dict | None = None) -> list[dict]:
    """Project-agent targets for the harnesses the given engines belong to.

    `used_engines=None` means every enabled harness. A harness with no `agents`
    block (Hermes) contributes nothing.
    """
    data = data or registry()
    routes = engines(data)
    wanted = None if used_engines is None else {routes[e]["harness"] for e in used_engines if e in routes}
    out: list[dict] = []
    for harness in enabled_names(data):
        if wanted is not None and harness not in wanted:
            continue
        spec = data["harness"][harness]
        agents = spec.get("agents")
        if agents:
            out.append({"harness": harness, **agents})
    return out
