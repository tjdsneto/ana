"""Read the enabled-harness registry agent-tools keeps.

agent-tools' manifest.toml defines every harness ([harness.*]: engines, project-agent
targets); which ones this machine uses is the agent-tools user config's `harnesses`
(~/.config/agent-tools/config.toml), read through agent-tools' lib/user_config.py the
way agent-tools' own modules read it. With no user config, that reader detects the
harnesses, as `agt harnesses` does.

Ana uses it to answer three questions:
  * which engines may an agent be set to (harness enabled, engine defined);
  * which harness owns a project-agent target (folder, filename, renderer);
  * which harness dirs does a project need for the engines its agents name.

When agent-tools is not checked out, or names no enabled harness, the fallback is the
five-harness set this daemon shipped before the registry existed. An agent-tools copy
without lib/user_config.py falls back to its manifest's old [enabled] table, else to
every harness the manifest defines.
"""
from __future__ import annotations

import importlib.util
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


def _user_config_enabled(manifest: dict) -> list[str] | None:
    """The enabled harnesses from agent-tools' user config, or None when it cannot say."""
    lib = manifest_path().parent / "lib" / "user_config.py"
    if not lib.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("agent_tools_user_config", lib)
        user_config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(user_config)
    except (OSError, ImportError, SyntaxError):
        return None
    try:
        cfg = user_config.load(user_config.config_path())
        return list(user_config.enabled_harnesses(manifest, cfg, Path.home()))
    except (user_config.ConfigError, OSError, RuntimeError):
        return None


def registry() -> dict:
    global _CACHE
    if _CACHE is None:
        try:
            data = tomllib.loads(manifest_path().read_text(encoding="utf-8"))
            if not data.get("harness"):
                raise ValueError("manifest defines no harness")
            enabled = _user_config_enabled(data)
            if enabled is None:
                enabled = data.get("enabled", {}).get("harnesses") or list(data["harness"])
            if not enabled:
                raise ValueError("no enabled harness")
            _CACHE = {**data, "enabled": {"harnesses": enabled}}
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
