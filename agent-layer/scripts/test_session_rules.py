#!/usr/bin/env python3
"""Black-box tests for session-rules, the session-start hook that prints a project's rules (ana 0148)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SCRIPT = SCRIPTS / "session-rules"
WRAP_LINE = "Obra sem retrabalho, ação já."
# A Codex hook process may start the hook with the system Python (3.9 on this machine), not the one running
# these tests; a 3.10+ construct there would pass here and silently empty every Codex session (0173).
SYSTEM_PYTHON = "/usr/bin/python3"
PYTHONS = [sys.executable] + ([SYSTEM_PYTHON] if os.path.exists(SYSTEM_PYTHON) and
                              os.path.realpath(SYSTEM_PYTHON) != os.path.realpath(sys.executable) else [])
PYTHON = sys.executable


def fail(msg: str) -> None:
    print(f"FAIL ({PYTHON}): {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


def run(engine: str, payload: dict | str, registry: Path, env_extra: dict | None = None) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k != "ANA_RUN_DIR"}
    env["ANA_REGISTRY"] = str(registry)
    env.update(env_extra or {})
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run([PYTHON, str(SCRIPT), engine], input=stdin, capture_output=True, text=True,
                          env=env, timeout=30)
    return proc.returncode, proc.stdout


def scratch(t: str) -> dict[str, Path]:
    """A wrapper with a team repo and a stray .ana, two nested registered projects, a sibling, a registry."""
    base = Path(t).resolve()
    w, n = base / "w", base / "n"
    inner = n / "inner"
    (w / ".ana").mkdir(parents=True)
    (w / ".ana" / "compass.md").write_text(f"# Compass\n\n{WRAP_LINE}\n")
    (w / "team" / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(w / "team")], check=True)
    (w / "team" / "stray" / ".ana").mkdir(parents=True)
    (inner / ".ana").mkdir(parents=True)
    (n / ".ana").mkdir()
    (n / ".ana" / "compass.md").write_text("# Compass\n\nZN-OUTER compass.\n")
    (inner / ".ana" / "compass.md").write_text("# Compass\n\nZN-INNER compass.\n")
    (base / "w-wt").mkdir()

    def entry(path: Path, layout: str) -> dict:
        return {"path": str(path), "name": path.name, "layout": layout, "appliedVersion": 1,
                "appliedAt": "2026-12-15T09:00:00-03:00"}

    registry = base / "registry.json"
    registry.write_text(json.dumps({"protocolVersion": 1, "projects": [
        entry(w, "wrapper"), entry(n, "local"), entry(inner, "local")]}))
    return {"raw": Path(t), "base": base, "w": w, "n": n, "inner": inner, "registry": registry}


def context(engine: str, stdout: str) -> str:
    lines = stdout.splitlines()
    check(len(lines) == 1, f"{engine}: not one line of JSON: {stdout!r}")
    data = json.loads(lines[0])
    if engine == "codex":
        out = data["hookSpecificOutput"]
        check(out["hookEventName"] == "SessionStart", f"codex: wrong event: {out}")
        return out["additionalContext"]
    return data["additional_context"]


def test_codex_from_team_repo(s: dict[str, Path]) -> None:
    code, out = run("codex", {"cwd": str(s["w"] / "team" / "sub")}, s["registry"])
    check(code == 0, f"codex exited {code}")
    text = context("codex", out)
    check(WRAP_LINE in text and "# ana project" in text and not text.startswith("<!--"), f"codex context: {text[:200]}")


def test_cursor_workspace_roots(s: dict[str, Path]) -> None:
    code, out = run("cursor", {"workspace_roots": [str(s["w"] / "team")]}, s["registry"])
    check(code == 0 and WRAP_LINE in context("cursor", out), f"cursor from workspace_roots: {code} {out!r}")


def test_stray_ana_folder_skipped(s: dict[str, Path]) -> None:
    code, out = run("codex", {"cwd": str(s["w"] / "team" / "stray")}, s["registry"])
    check(code == 0 and WRAP_LINE in context("codex", out), f"a stray .ana stopped the walk: {out!r}")


def test_nearest_registered_wins(s: dict[str, Path]) -> None:
    code, out = run("codex", {"cwd": str(s["inner"])}, s["registry"])
    check(code == 0, f"codex exited {code}")
    text = context("codex", out)
    check("ZN-INNER" in text and "ZN-OUTER" not in text, f"not the nearest project: {text[:300]}")


def test_sibling_does_not_match(s: dict[str, Path]) -> None:
    sibling = str(s["base"] / "w-wt")
    check(run("codex", {"cwd": sibling}, s["registry"]) == (0, ""), "a sibling of a registered path got codex rules")
    check(run("cursor", {"cwd": sibling}, s["registry"]) == (0, "{}\n"), "a sibling of a registered path got cursor rules")


def test_symlinked_start(s: dict[str, Path]) -> None:
    link = s["base"] / "link"
    link.symlink_to(s["w"] / "team")
    code, out = run("codex", {"cwd": str(link)}, s["registry"])
    check(code == 0 and WRAP_LINE in context("codex", out), f"a start through a symlink: {out!r}")
    # macOS temp folders sit behind /var -> /private/var; the registry holds the resolved path.
    code, out = run("codex", {"cwd": str(s["raw"] / "w" / "team")}, s["registry"])
    check(code == 0 and WRAP_LINE in context("codex", out), f"an unresolved start folder: {s['raw']} {out!r}")


def test_run_skips(s: dict[str, Path]) -> None:
    payload = {"cwd": str(s["w"])}
    check(run("codex", payload, s["registry"], {"ANA_RUN_DIR": "/x"}) == (0, ""), "codex printed rules in a run")
    check(run("cursor", payload, s["registry"], {"ANA_RUN_DIR": "/x"}) == (0, "{}\n"), "cursor printed rules in a run")


def test_bad_input(s: dict[str, Path]) -> None:
    for stdin in ("", "not json", "[1, 2]", json.dumps({"cwd": 3})):
        check(run("codex", stdin, s["registry"]) == (0, ""), f"codex on stdin {stdin!r}")
        check(run("cursor", stdin, s["registry"]) == (0, "{}\n"), f"cursor on stdin {stdin!r}")
    missing = s["base"] / "missing.json"
    payload = {"cwd": str(s["w"])}
    check(run("codex", payload, missing) == (0, ""), "codex with a missing registry")
    check(run("cursor", payload, missing) == (0, "{}\n"), "cursor with a missing registry")
    broken = s["base"] / "broken.json"
    broken.write_text("{")
    check(run("codex", payload, broken) == (0, ""), "codex with a broken registry")
    check(run("gemini", payload, s["registry"]) == (0, ""), "an unknown engine")


def test_unreadable_compass(s: dict[str, Path]) -> None:
    """A compass the hook cannot read drops only the Compass section; the rest of the rules still arrive."""
    compass = s["n"] / ".ana" / "compass.md"
    compass.chmod(0)
    try:
        code, out = run("codex", {"cwd": str(s["n"])}, s["registry"])
    finally:
        compass.chmod(0o644)
    text = context("codex", out)
    check(code == 0 and "# ana project" in text and "ZN-OUTER" not in text and "## Compass" not in text,
          f"an unreadable compass: {text[:200]}")


def main() -> None:
    global PYTHON
    for PYTHON in PYTHONS:
        with tempfile.TemporaryDirectory() as t:
            s = scratch(t)
            test_codex_from_team_repo(s)
            test_cursor_workspace_roots(s)
            test_stray_ana_folder_skipped(s)
            test_nearest_registered_wins(s)
            test_sibling_does_not_match(s)
            test_symlinked_start(s)
            test_run_skips(s)
            test_bad_input(s)
            test_unreadable_compass(s)
    print(f"ok: session-rules ({', '.join(PYTHONS)})")


if __name__ == "__main__":
    main()
