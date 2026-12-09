"""Run the autopilot daemon at login as a macOS LaunchAgent."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

LABEL = "com.tjdsneto.autopilot"
HERE = Path(__file__).resolve().parent
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = HERE / "state" / "daemon.log"
SYSTEM_PATH = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
# The daemon and ana import tomllib, which is in the standard library from 3.11.
MIN_PYTHON = (3, 11)
# Stable unversioned paths first: they survive a Homebrew Python upgrade, where sys.executable may not.
PREFERRED_PYTHONS = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3"]
PYTHON_CHECK = f"import sys, tomllib; sys.exit(0 if sys.version_info >= {MIN_PYTHON!r} else 1)"


def python_ok(python: str) -> bool:
    """True when this interpreter is MIN_PYTHON or later and can import tomllib."""
    try:
        return subprocess.run([python, "-c", PYTHON_CHECK], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def python_candidates(path: str | None = None) -> list[str]:
    """The preferred paths, then every python3 on PATH in order, then the interpreter running this."""
    found = list(PREFERRED_PYTHONS)
    for folder in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        if folder:
            found.append(str(Path(folder) / "python3"))
    found.append(sys.executable)
    unique = []
    for python in found:
        if python and python not in unique:
            unique.append(python)
    return unique


def choose_python(path: str | None = None, check=python_ok) -> str:
    """The Python the login service runs the daemon with. Raises when no candidate is new enough, rather
    than write one the daemon would crash-loop on (2026-12-09: a 3.9 on PATH took it down overnight)."""
    tried = []
    for python in python_candidates(path):
        if not os.access(python, os.X_OK):
            continue
        if check(python):
            return python
        tried.append(python)
    need = ".".join(map(str, MIN_PYTHON))
    raise RuntimeError(f"no Python {need} or later found (the daemon imports tomllib); "
                       f"too old: {', '.join(tried) or 'none on PATH'}. Install one with `brew install python`")


def plist_data(interval: int, python: str | None = None) -> dict:
    """launchd starts jobs with a minimal PATH, so carry the engine's directory explicitly. The chosen
    Python's folder comes first, so a run's `python3` (and the `#!/usr/bin/env python3` of ana and
    autopilot) resolves to it and not to an older one in /usr/bin."""
    import autopilot_core as core

    python = python or choose_python()
    path = [str(Path(python).parent)]
    for tool in ("claude", "codex", "git", "docker", "agt", "dev-env"):
        found = core.resolve_tool(tool)
        if os.sep in found and str(Path(found).parent) not in path:
            path.append(str(Path(found).parent))
    path += [p for p in SYSTEM_PATH if p not in path]
    return {
        "Label": LABEL,
        "ProgramArguments": [python, str(HERE / "autopilot"), "daemon", "--interval", str(interval)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        # On a stop the daemon finishes its tick before exiting (inbox posts can take 30s each); launchd's
        # default 20s would SIGKILL it mid-tick, the very cut the signal handling avoids.
        "ExitTimeOut": 120,
        "WorkingDirectory": str(HERE),
        "EnvironmentVariables": {"PATH": ":".join(path), "HOME": str(Path.home())},
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }


def check_start(data: dict) -> None:
    """Start the daemon's program as launchd would (its interpreter, its PATH) far enough to import
    autopilot_core, so a broken install fails here and not silently overnight."""
    python, program = data["ProgramArguments"][:2]
    env = {**os.environ, **data["EnvironmentVariables"]}
    try:
        result = subprocess.run([python, program, "--help"], capture_output=True, text=True, env=env,
                                cwd=data["WorkingDirectory"], timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"the daemon would not start on {python}: {error}") from error
    if result.returncode != 0:
        last = (result.stderr.strip() or result.stdout.strip()).splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"the daemon would not start on {python}: {last[0]}; the service was left as it was")


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain() -> str:
    return f"gui/{os.getuid()}"


def loaded() -> bool:
    return _launchctl("print", f"{domain()}/{LABEL}").returncode == 0


def bootstrap(attempts: int = 10, pause: float = 1.0) -> subprocess.CompletedProcess[str]:
    """launchctl bootout returns before launchd has let the job go, and a bootstrap in that window
    fails with "5: Input/output error", leaving no daemon at all (2026-12-09). Wait for the old job
    to be gone, and retry the bootstrap while it fails."""
    for _ in range(attempts):
        if not loaded():
            break
        time.sleep(pause)
    result = _launchctl("bootstrap", domain(), str(PLIST))
    for _ in range(attempts - 1):
        if result.returncode == 0 or loaded():
            break
        time.sleep(pause)
        result = _launchctl("bootstrap", domain(), str(PLIST))
    return result


def install(interval: int) -> str:
    import autopilot_core as core

    if os.sep not in core.resolve_tool("claude"):
        raise RuntimeError("claude is not on PATH; the daemon could not launch agents")
    data = plist_data(interval)
    # Before the running service is touched: the daemon must start on this interpreter and PATH.
    check_start(data)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if loaded():
        _launchctl("bootout", f"{domain()}/{LABEL}")
    PLIST.write_bytes(plistlib.dumps(data))
    result = bootstrap()
    if result.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {result.stderr.strip() or result.stdout.strip()}")
    return f"installed {PLIST}; log {LOG}"


def uninstall() -> str:
    if loaded():
        _launchctl("bootout", f"{domain()}/{LABEL}")
    if PLIST.exists():
        PLIST.unlink()
    return f"removed {LABEL}"


def describe() -> str:
    return plistlib.dumps(plist_data(60)).decode()
