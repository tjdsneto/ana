#!/usr/bin/env python3
"""Contract tests for snapshot-ana-layers (0226)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SNAPSHOT = SCRIPTS / "snapshot-ana-layers"


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode != 0:
        fail(f"git {' '.join(args)} in {repo}: {done.stderr.strip()}")
    return done.stdout.strip()


def repo_with(path: Path, files: dict[str, str]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")


def with_remote(repo: Path, bare: Path) -> None:
    git(bare.parent, "init", "-q", "--bare", bare.name)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")


def run(registry: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SNAPSHOT), "--registry", str(registry), *args],
                          capture_output=True, text=True, timeout=60)


def main() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        gitconfig = tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Ana Test\n\temail = ana@example.invalid\n[core]\n\thooksPath = /dev/null\n")
        os.environ.update({"GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1"})

        # local layout: the code repo ignores .ana/, which is a repo of its own with a remote
        local = tmp / "local"
        repo_with(local, {".gitignore": ".ana/\n", "app.txt": "app\n"})
        repo_with(local / ".ana", {".gitignore": "runs/\ntmp/\nissues/.lock\n", "issues/0001-x.md": "item\n"})
        with_remote(local / ".ana", tmp / "local-ana.git")
        # wrapper-git: the wrapper repo tracks .ana/; another change is staged and must stay out
        wrapper = tmp / "wrapper"
        repo_with(wrapper, {".gitignore": "/repo/\n/.ana/runs/\n", ".ana/settings.json": "{}\n", "CLAUDE.md": "x\n"})
        # not versioned: the code repo ignores .ana/ and there is no .ana repo
        plain = tmp / "plain"
        repo_with(plain, {".gitignore": ".ana/\n", "app.txt": "app\n"})
        (plain / ".ana").mkdir()
        (plain / ".ana" / "settings.json").write_text("{}\n")

        registry = tmp / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": [
            {"path": str(p), "name": p.name, "layout": layout, "appliedVersion": 1, "appliedAt": "2026-12-23"}
            for p, layout in ((local, "local"), (wrapper, "wrapper-git"), (plain, "local"))]}))

        (local / ".ana" / "issues" / "0001-x.md").write_text("item, logged\n")
        (local / ".ana" / "issues" / "0002-y.md").write_text("new item\n")
        (local / ".ana" / "runs").mkdir()
        (local / ".ana" / "runs" / "meta.json").write_text("{}\n")
        (local / "app.txt").write_text("app, edited\n")
        (wrapper / ".ana" / "settings.json").write_text('{"version": 1}\n')
        (wrapper / "CLAUDE.md").write_text("staged, not the layer\n")
        git(wrapper, "add", "CLAUDE.md")
        (plain / ".ana" / "settings.json").write_text('{"version": 1}\n')

        heads = {p: git(r, "rev-parse", "HEAD") for p, r in ((local, local / ".ana"), (wrapper, wrapper), (plain, plain))}
        dry = run(registry, "--dry-run")
        if dry.returncode != 0 or "would commit 2 change(s)" not in dry.stdout:
            fail(f"dry run: {dry.returncode} {dry.stdout} {dry.stderr}")
        if any(git(r, "rev-parse", "HEAD") != heads[p] for p, r in ((local, local / ".ana"), (wrapper, wrapper), (plain, plain))):
            fail("dry run committed something")

        done = run(registry)
        if done.returncode != 0:
            fail(f"snapshot exit {done.returncode}: {done.stdout} {done.stderr}")
        lines = dict(line.split(": ", 1) for line in done.stdout.splitlines())

        # local: both item changes committed and pushed; run state and the code repo untouched
        if "committed 2 change(s)" not in lines["local"] or "pushed" not in lines["local"]:
            fail(f"local line: {lines['local']}")
        files = git(local / ".ana", "ls-files").splitlines()
        if sorted(files) != [".gitignore", "issues/0001-x.md", "issues/0002-y.md"]:
            fail(f"local .ana tracks {files}")
        if git(local / ".ana", "rev-parse", "HEAD") != git(tmp / "local-ana.git", "rev-parse", "main"):
            fail("local snapshot not pushed")
        if git(local / ".ana", "log", "-1", "--format=%s") != f"chore(ana): snapshot {__import__('datetime').date.today().isoformat()}":
            fail("wrong commit subject")
        if git(local, "rev-parse", "HEAD") != git(local, "rev-list", "--max-count=1", "main") or \
                git(local, "status", "--porcelain") != "M app.txt":
            fail(f"code repo changed: {git(local, 'status', '--porcelain')}")

        # wrapper-git: only .ana/ in the commit; the staged CLAUDE.md is still staged, not committed
        if "committed 1 change(s)" not in lines["wrapper"] or "pushed" in lines["wrapper"]:
            fail(f"wrapper line: {lines['wrapper']}")
        changed = git(wrapper, "show", "--name-only", "--format=", "HEAD").splitlines()
        if changed != [".ana/settings.json"]:
            fail(f"wrapper commit holds {changed}")
        if git(wrapper, "diff", "--cached", "--name-only") != "CLAUDE.md":
            fail("the staged CLAUDE.md was lost or committed")

        # not versioned: reported, nothing committed
        if not lines["plain"].startswith("not versioned") or git(plain, "rev-parse", "HEAD") != heads[plain]:
            fail(f"plain: {lines['plain']}")

        again = run(registry)
        if again.returncode != 0 or "nothing to commit" not in again.stdout.split("\n")[0]:
            fail(f"second run: {again.stdout}")
    print("ok: snapshot-ana-layers")


if __name__ == "__main__":
    main()
