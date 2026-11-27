"""Run the autopilot daemon at login as a macOS LaunchAgent."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "com.tjdsneto.autopilot"
HERE = Path(__file__).resolve().parent
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = HERE / "state" / "daemon.log"
SYSTEM_PATH = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]


def plist_data(interval: int) -> dict:
    """launchd starts jobs with a minimal PATH, so carry the engine's directory explicitly."""
    import autopilot_core as core

    path = []
    for tool in ("claude", "codex", "git", "docker", "agt", "dev-env"):
        found = core.resolve_tool(tool)
        if os.sep in found and str(Path(found).parent) not in path:
            path.append(str(Path(found).parent))
    path += [p for p in SYSTEM_PATH if p not in path]
    return {
        "Label": LABEL,
        # The unversioned python3 survives a Homebrew Python upgrade; sys.executable may not.
        "ProgramArguments": [shutil.which("python3") or sys.executable, str(HERE / "autopilot"), "daemon", "--interval", str(interval)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "WorkingDirectory": str(HERE),
        "EnvironmentVariables": {"PATH": ":".join(path), "HOME": str(Path.home())},
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain() -> str:
    return f"gui/{os.getuid()}"


def loaded() -> bool:
    return _launchctl("print", f"{domain()}/{LABEL}").returncode == 0


def install(interval: int) -> str:
    import autopilot_core as core

    if os.sep not in core.resolve_tool("claude"):
        raise RuntimeError("claude is not on PATH; the daemon could not launch agents")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if loaded():
        _launchctl("bootout", f"{domain()}/{LABEL}")
    PLIST.write_bytes(plistlib.dumps(plist_data(interval)))
    result = _launchctl("bootstrap", domain(), str(PLIST))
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
