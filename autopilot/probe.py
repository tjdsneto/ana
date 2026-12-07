"""An opt-in, throwaway generation probe for one engine/model candidate.

It reuses the daemon's engine map and model-selection flag (`--model`), but runs a harmless
prompt in a fresh session with tools disabled where the harness supports it. It never loads or
runs the agent's task and never hands the agent its production tools or credentials. The probe
isolation (cwd, tools, throwaway session) is reported, and a failure is classified, not masked.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

from autopilot_core import CLAUDE_FAMILY, resolve_tool

HARMLESS_PROMPT = "Reply with the single word OK."

TOOLS_OFF = {  # whether the harness has a flag that disables built-in tools for the probe
    "claude": "disabled (--tools '')",
    "deepseek": "disabled (--tools '')",
    "codex": "not supported (no tools flag)",
    "cursor": "not supported (no tools flag)",
}


def probe_command(config: dict, engine: str, model: str, prompt: str, workdir: Path) -> list[str]:
    """The probe argv. Claude/DeepSeek take the prompt as an argument; codex reads it on stdin."""
    base = config.get("engines", {}).get(engine) or []
    if not base:
        raise ValueError(f"engine {engine!r} is not configured")
    binary = resolve_tool(base[0])
    if engine in CLAUDE_FAMILY:
        return [binary, "-p", "--output-format", "json", "--model", model,
                "--tools", "", "--session-id", str(uuid.uuid4()), prompt]
    if engine == "codex":
        return [binary, "-c", 'shell_environment_policy.inherit="all"', "exec", "--json",
                "--color", "never", "--skip-git-repo-check", "--model", model,
                "--output-last-message", str(workdir / "last_message.md"), "-"]
    if engine == "cursor":
        return [binary, "-p", "--print", "--output-format", "json", "--force", "--trust",
                "--model", model, prompt]
    raise ValueError(f"no probe adapter for engine {engine!r}")


def _classify(code: int, timed_out: bool, text: str) -> str | None:
    low = text.lower()
    if timed_out:
        return "timeout"
    if "usage limit" in low or "rate limit" in low or ("hit your" in low and "limit" in low):
        return "usage_limit"
    if "authentication" in low or "unauthorized" in low or "invalid api key" in low or "401" in text:
        return "auth"
    if "prompt is too long" in low or "too many tokens" in low or "context_length" in low:
        return "prompt_too_long"
    if code != 0:
        return f"exit_{code}"
    return None


def _reported_model(engine: str, stdout: str) -> str:
    text = (stdout or "").strip()
    if not text:
        return "not reported"
    if engine in CLAUDE_FAMILY:
        try:
            obj = json.loads(text)
        except ValueError:
            return "not reported"
        usage = obj.get("modelUsage") if isinstance(obj, dict) else None
        if isinstance(usage, dict) and usage:
            return ", ".join(sorted(usage.keys()))
        return "not reported"
    found: list[str] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            for key in ("model", "model_name", "model_id"):
                if row.get(key):
                    found.append(str(row[key]))
    if found:
        return ", ".join(dict.fromkeys(found))
    try:
        obj = json.loads(text)
    except ValueError:
        return "not reported"
    if isinstance(obj, dict) and obj.get("model"):
        return str(obj["model"])
    return "not reported"


def run_probe(config: dict, engine: str, model: str, prompt: str = HARMLESS_PROMPT,
              timeout: int = 120, workdir: Path | None = None) -> dict:
    """Run one probe. Never mutates daemon state; a throwaway directory holds the evidence
    unless `workdir` is given (a supervised smoke test keeps its artifacts there)."""
    try:
        if workdir is None:
            with tempfile.TemporaryDirectory(prefix="ana-probe-") as t:
                return _run_probe(config, engine, model, prompt, timeout, Path(t))
        workdir.mkdir(parents=True, exist_ok=True)
        return _run_probe(config, engine, model, prompt, timeout, workdir)
    except (OSError, ValueError) as exc:
        return {
            "engine": engine, "harness": None, "model_requested": model,
            "model_reported": "not reported", "tools": TOOLS_OFF.get(engine, "unknown"),
            "isolation": {"cwd": None, "session": "throwaway"}, "exit": None, "timed_out": False,
            "failure": type(exc).__name__, "response": "", "error_tail": str(exc)[:500],
        }


def _run_probe(config: dict, engine: str, model: str, prompt: str, timeout: int, tmp: Path) -> dict:
    command = probe_command(config, engine, model, prompt, tmp)
    try:
        proc = subprocess.run(
            command, cwd=tmp, input=(prompt + "\n") if engine == "codex" else None,
            capture_output=True, text=True, timeout=timeout,
        )
        timed_out = False
    except subprocess.TimeoutExpired:
        proc = None
        timed_out = True
    stdout = proc.stdout if proc else ""
    stderr = proc.stderr if proc else ""
    (tmp / "output.json").write_text(stdout)
    (tmp / "stderr.log").write_text(stderr)
    text = f"{stdout}\n{stderr}"
    exit_code = proc.returncode if proc else None
    response = ""
    if engine == "codex" and (tmp / "last_message.md").is_file():
        response = (tmp / "last_message.md").read_text().strip()
    elif stdout.strip():
        try:
            obj = json.loads(stdout.strip())
            response = str(obj.get("result") or "") if isinstance(obj, dict) else stdout.strip()[:500]
        except ValueError:
            response = stdout.strip()[:500]
    return {
        "engine": engine, "harness": command[0], "model_requested": model,
        "model_reported": _reported_model(engine, stdout) if not timed_out else "not reported",
        "tools": TOOLS_OFF.get(engine, "unknown"),
        "isolation": {"cwd": str(tmp), "session": "throwaway"},
        "exit": exit_code, "timed_out": timed_out,
        "failure": _classify(exit_code or 0, timed_out, text),
        "response": response[:2000],
        "error_tail": "\n".join((stderr or "").strip().splitlines()[-5:]),
    }
