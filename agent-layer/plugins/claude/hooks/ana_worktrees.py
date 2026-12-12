"""Project checkout paths shared by the Claude hook and the daemon's deny rules."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

LEGACY_WORKTREES = "repo-wt"


def project_checkouts(root: Path) -> tuple[Path, ...]:
    """Return the project root, wrapper checkout, and their Git-registered worktrees."""
    root = root.resolve()
    checkouts = (root, root / "repo")
    bases = dict.fromkeys(checkouts)
    env = {key: value for key, value in os.environ.items()
           if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}}
    for checkout in checkouts:
        if not (checkout / ".git").exists():
            continue  # Avoid discovering an enclosing, unrelated repository.
        try:
            out = subprocess.run(
                ["git", "-C", str(checkout), "worktree", "list", "--porcelain", "-z"],
                capture_output=True, check=True, env=env, timeout=2,
            )
        except (OSError, subprocess.SubprocessError):
            continue  # Static layouts still work without Git discovery.
        for field in out.stdout.split(b"\0"):
            if field.startswith(b"worktree "):
                bases[Path(os.fsdecode(field[len(b"worktree "):])).resolve()] = None
    return tuple(bases)
