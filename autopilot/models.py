"""Model-catalog discovery per harness, for `ana models` and `ana dispatch test`.

Read-only: no task runs, no items, no agent definitions change. Each adapter lists the models
its harness accepts; none of it is a quota check, and none of it prints or stores credentials.
A catalog says what a harness will *accept*, not what it can still spend.

This module is Python 3 standard library only, like the daemon and the agent layer.
"""
from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# The ana engine names the daemon config knows, mapped to the discovery method each one needs.
# `cursor` lists through the agent CLI; `codex` through the app-server JSON-RPC `model/list`;
# `claude` through the Claude Code SDK control `initialize` response; `deepseek` through the
# authenticated REST API (its binary is `claude-deepseek`, Claude Code pointed at DeepSeek).
DISCOVERERS = ("claude", "codex", "cursor", "deepseek")

# How the `id` of a catalog entry should be read. Claude Code entries are picker aliases whose
# canonical model id only appears at generation time (`modelUsage`); the others are ids you pass
# to the engine as-is.
ALIAS_KINDS = {"claude": "alias", "cursor": "model", "codex": "canonical", "deepseek": "canonical"}

DEFAULT_CACHE = "state/models.json"  # relative to the autopilot folder


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def harness_binary(config: dict, engine: str) -> str:
    """The first word of the engine's command (its binary), as configured."""
    base = config.get("engines", {}).get(engine) or []
    return base[0] if base else ""


def resolved_binary(name: str) -> str | None:
    if not name:
        return None
    found = shutil.which(name)
    return found or None


# ---------- parsers (pure, so tests cover them with canned payloads) ----------

def parse_cursor(text: str) -> list[dict]:
    """`agent models` prints one `id - label` per line."""
    models: list[dict] = []
    for line in text.splitlines():
        if " - " not in line:
            continue
        identifier, label = line.strip().split(" - ", 1)
        models.append({"id": identifier, "name": label})
    return models


def parse_codex(data: dict) -> list[dict]:
    """The `model/list` result: `data[].model` (id) and `displayName`, `isDefault`."""
    result = data.get("result", {})
    models = []
    for m in result.get("data", []):
        entry = {"id": m.get("model", m.get("id")), "name": m.get("displayName")}
        if m.get("isDefault") is not None:
            entry["default"] = bool(m.get("isDefault"))
        models.append(entry)
    return models


def parse_claude(data: dict) -> list[dict]:
    """The SDK control `initialize` response: `response.response.models[].value` are aliases."""
    response = data.get("response", {})
    result = response.get("response", {})
    models = []
    for m in result.get("models", []):
        entry = {"id": m.get("value", m.get("id")), "name": m.get("displayName", m.get("name"))}
        if m.get("description"):
            entry["description"] = m.get("description")
        models.append(entry)
    return models


def parse_deepseek(data: dict) -> list[dict]:
    """`GET /models`: `data[].id` is the API model id."""
    models = []
    for m in data.get("data", []):
        entry = {"id": m["id"], "name": m.get("name")}
        if m.get("context_window") is not None:
            entry["context_window"] = m.get("context_window")
        models.append(entry)
    return models


# ---------- live discovery ----------

def _rpc(argv: list[str], initialize: dict, request: dict | None, notifications=(), cwd: str | None = None):
    """Run a stdio JSON-line process, handshake it, and return one response object.

    Handles both JSON-RPC (`id`) and Claude Code control (`request_id`) frames. Used for codex
    (`model/list`) and claude (control `initialize`). Never leaks stderr into a caller.
    """
    proc = subprocess.Popen(argv, cwd=cwd or os.getcwd(), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    pending = b""

    def send(message: dict) -> None:
        proc.stdin.write((json.dumps(message) + "\n").encode())
        proc.stdin.flush()

    def receive(predicate):
        nonlocal pending
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if predicate(obj):
                    return obj
            if not selector.select(max(0, deadline - time.monotonic())):
                break
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("catalog process ended before a response")
            pending += chunk
        raise TimeoutError("catalog handshake timed out")

    try:
        send(initialize)
        if "request_id" in initialize:
            receive(lambda x: x.get("type") == "control_response"
                   and x.get("response", {}).get("request_id") == initialize["request_id"])
        else:
            receive(lambda x: x.get("id") == initialize["id"])
        if request is None:
            return None
        for note in notifications:
            send(note)
        send(request)
        return receive(lambda x: x.get("id") == request["id"])
    finally:
        selector.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def discover_cursor(config: dict, run=None) -> dict:
    run = run or subprocess.run
    binary = harness_binary(config, "cursor") or "agent"
    p = run([binary, "models"], capture_output=True, text=True, timeout=45)
    if p.returncode != 0:
        raise RuntimeError(f"{binary} models exited {p.returncode}")
    models = parse_cursor(p.stdout)
    if not models:
        raise RuntimeError("no models parsed from the CLI response")
    return {"models": models}


def discover_codex(config: dict, run=None) -> dict:
    run = run or subprocess.run  # run is unused here; the RPC runs its own process
    binary = harness_binary(config, "codex") or "codex"
    data = _rpc(
        [binary, "app-server", "--stdio"],
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "ana_model_catalog", "version": "1.0"}}},
        {"id": 2, "method": "model/list", "params": {"limit": 100, "includeHidden": False}},
        [{"method": "initialized"}],
    )
    if "error" in data:
        raise RuntimeError(json.dumps(data["error"])[:160])
    models = parse_codex(data)
    if not models:
        raise RuntimeError("model/list returned no models")
    return {"models": models, "next_cursor": data.get("result", {}).get("nextCursor")}


def discover_claude(config: dict, run=None) -> dict:
    run = run or subprocess.run  # unused; the RPC runs its own process
    binary = harness_binary(config, "claude") or "claude"
    argv = [binary, "-p", "--safe-mode", "--tools", "", "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose", "--no-session-persistence"]
    data = _rpc(argv, {"type": "control_request", "request_id": "ana-catalog-init",
                       "request": {"subtype": "initialize", "hooks": None}})
    response = data.get("response", {})
    if response.get("subtype") == "error":
        raise RuntimeError(str(response.get("error", "control initialization failed"))[:160])
    models = parse_claude(data)
    if not models:
        raise RuntimeError("initialize returned no model catalog; response keys: "
                           + ", ".join(response.get("response", {})))
    return {"models": models}


def discover_deepseek(config: dict, run=None, key_reader=None) -> dict:
    run = run or subprocess.run
    key_reader = key_reader or _deepseek_key
    key = key_reader(run)
    req = urllib.request.Request("https://api.deepseek.com/models", headers={"Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    models = parse_deepseek(data)
    if not models:
        raise RuntimeError("DeepSeek /models returned no models")
    return {"models": models}


def _deepseek_key(run) -> str:
    """Read the API key into memory only, from the 1Password item the setup keeps it in."""
    p = run(["opc", "item", "get", "DeepSeek - API Key", "--vault", "Private",
             "--account", "my.1password.com", "--fields", "label=credential", "--reveal"],
            capture_output=True, text=True, timeout=40)
    if p.returncode != 0:
        raise RuntimeError("1Password read failed with exit " + str(p.returncode))
    key = p.stdout.strip()
    if not key:
        raise RuntimeError("1Password returned no credential")
    return key


DISCOVERY = {
    "cursor": discover_cursor,
    "codex": discover_codex,
    "claude": discover_claude,
    "deepseek": discover_deepseek,
}

SOURCES = {
    "cursor": "agent models",
    "codex": "Codex app-server model/list",
    "claude": "Claude Code SDK control initialize response, without user prompt",
    "deepseek": "authenticated GET https://api.deepseek.com/models",
}

NOTES = {
    "cursor": "Catalog presence does not establish remaining quota.",
    "codex": "No Codex task was started; listing is not a quota or generation test.",
    "claude": "Picker aliases are distinct from canonical model ids reported by generation.",
    "deepseek": "Ana maps engine deepseek to claude-deepseek, not native dsh. [1m] is a Claude Code "
               "context suffix, not a DeepSeek API model id. API credentials are not saved.",
}


def discover(config: dict, engine: str, run=None, key_reader=None, at: str | None = None) -> dict:
    """One live catalog for `engine`. Raises; a caller that wants the failure inside the record
    should use `discover_safe`."""
    fn = DISCOVERY[engine]
    payload = fn(config, run=run, key_reader=key_reader) if engine == "deepseek" else fn(config, run=run)
    return {
        "engine": engine,
        "harness": harness_binary(config, engine),
        "resolved": resolved_binary(harness_binary(config, engine)),
        "source": SOURCES[engine],
        "id_kind": ALIAS_KINDS[engine],
        "at": at or now_iso(),
        "live": True,
        "note": NOTES[engine],
        "models": payload["models"],
        "next_cursor": payload.get("next_cursor"),
    }


def discover_safe(config: dict, engine: str, run=None, key_reader=None, at: str | None = None) -> dict:
    try:
        return discover(config, engine, run=run, key_reader=key_reader, at=at)
    except Exception as exc:  # noqa: BLE001 — a discovery failure is data, not a crash
        return {
            "engine": engine,
            "harness": harness_binary(config, engine),
            "resolved": resolved_binary(harness_binary(config, engine)),
            "source": SOURCES.get(engine, ""),
            "id_kind": ALIAS_KINDS.get(engine),
            "at": at or now_iso(),
            "live": True,
            "note": NOTES.get(engine),
            "models": [],
            "error": {"type": type(exc).__name__, "detail": str(exc)[:180]},
        }


# ---------- cache ----------

HERE = Path(__file__).resolve().parent


def cache_path(config: dict, given: Path | None = None) -> Path:
    path = given or Path(config.get("modelCache", DEFAULT_CACHE))
    return path if path.is_absolute() else HERE / path


def read_cache(config: dict, given: Path | None = None) -> dict:
    path = cache_path(config, given)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_cache(config: dict, catalogs: dict[str, dict], given: Path | None = None) -> Path:
    path = cache_path(config, given)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"catalogs": catalogs}, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)
    return path


def catalog(config: dict, engine: str, refresh: bool = False, run=None, key_reader=None,
            given: Path | None = None, at: str | None = None) -> dict:
    """One engine's catalog, live when `refresh` or never cached, else the cached record.

    The cached record is served as-is with `live` forced to False; its `at` stays the capture time.
    """
    cache = read_cache(config, given).get("catalogs", {})
    if not refresh and engine in cache and cache[engine].get("models"):
        record = dict(cache[engine])
        record["live"] = False
        return record
    record = discover_safe(config, engine, run=run, key_reader=key_reader, at=at)
    if not record.get("error"):
        cache[engine] = record
        write_cache(config, cache, given=given)
    return record


def catalogs(config: dict, refresh: bool = False, engines=None, run=None, key_reader=None,
             given: Path | None = None, at: str | None = None) -> list[dict]:
    wanted = list(engines) if engines else [e for e in DISCOVERERS if e in config.get("engines", {})]
    return [catalog(config, e, refresh=refresh, run=run, key_reader=key_reader, given=given, at=at) for e in wanted]
