#!/usr/bin/env python3
"""Contract test for the ana-project todo / done / daily-note protocol."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "ana-project" / "SKILL.md"
README = ROOT / "README.md"
APPLY = ROOT / "scripts" / "apply-ana-project"
PREAMBLES = [ROOT.parent / "autopilot" / "preamble.md", ROOT.parent / "autopilot" / "preamble-chat.md"]
LOGGING_TEMPLATES = [ROOT / "templates" / "agents" / name / "agent.md" for name in ("worker", "reviewer", "shipper")]
# A Log line written by hand, with a date and no time: the docs must point at `ana issue log` instead.
HAND_LOG_LINE = re.compile(r"`- YYYY-MM-DD — |`- \d{4}-\d{2}-\d{2} — ")

SKILL_NEEDLES = [
    "These files are separate from the session-start read.",
    "`.ana/todo.md` is retired",
    ".ana/done.md",
    ".ana/notes/YYYY-MM-DD.md",
    "date +%Y-%m-%d",
    "Put the newest line directly under the heading",
    "Work that finishes with no issue does not get a line.",
    "Open work lives in `.ana/issues/`, and nowhere else.",
    "Suggest a GitHub issue",
    "File it only after a yes",
    ".ana/issues/NNNN-short-kebab.md",
    "closed-",
    "deferred-",
    "- Picked: item",
    "- Done: item",
    "- Deferred: item",
    "Personal notes stay in `.ana/`.",
    "Do not invent keys.",
    "ana issue log <id>",
    "Do not write Log lines by hand.",
]

README_NEEDLES = [
    ".ana/done.md",
    ".ana/notes/YYYY-MM-DD.md",
    ".ana/issues/",
    "created on first use",
]

STUB_NEEDLES = [
    ".ana/done.md",
    ".ana/notes/",
    ".ana/issues/",
    "Created on first use.",
]

FORBIDDEN = [
    "Add one dated line to `todo.md`",
    "Read `todo.md` before changing it",
    "Personal open work is `.ana/todo.md`",
    "`.ana/todo.md` — personal open work",
    "A to-do list and other ana-project behavior will be properties here.",
    "A to-do list and further behavior are future properties, not separate protocols.",
]


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def section(text: str, heading: str) -> str:
    start = text.index(heading)
    rest = text[start + len(heading):]
    nxt = rest.find("\n## ")
    return rest if nxt < 0 else rest[:nxt]


def main() -> None:
    skill = SKILL.read_text()
    readme = README.read_text()
    apply = APPLY.read_text()

    for needle in SKILL_NEEDLES:
        if needle not in skill:
            fail(f"skill missing: {needle}")
    for needle in README_NEEDLES:
        if needle not in readme:
            fail(f"readme missing: {needle}")
    for needle in STUB_NEEDLES:
        if needle not in apply:
            fail(f"apply stub missing: {needle}")
    for needle in FORBIDDEN:
        if needle in skill or needle in readme or needle in apply:
            fail(f"old future-property sentence still present: {needle}")

    start = section(skill, "## On every session")
    for needle in ("settings.json", "learnings.md", "mistakes.json", "MEMORY.md"):
        if needle not in start:
            fail(f"session-start section lost {needle}")
    if "todo.md" in start or "done.md" in start or "notes/" in start:
        fail("session-start section lists a todo, done, or notes file")

    command = section(skill, "## The ana command")
    for needle in (
        "ana issues",
        "--state ready,in-progress",
        "ana issue working",
        "ana issue take",
        "ana issue hand-over",
        "ana runs",
        "--poll",
        "ana status",
        "ana intensity",
        "ana agent add",
        "ana claim",
        "ana service install",
        "ana runs look",
        "needs-a-look",
    ):
        if needle not in command:
            fail(f"ana command section lost {needle}")

    # Log lines are written by `ana issue log`, which stamps the date and time (0084).
    for path in PREAMBLES + LOGGING_TEMPLATES:
        text = path.read_text()
        if "ana issue log <id>" not in text:
            fail(f"{path.relative_to(ROOT.parent)} does not tell agents to use ana issue log")
        if HAND_LOG_LINE.search(text):
            fail(f"{path.relative_to(ROOT.parent)} still spells a date-only Log line by hand")

    review = ROOT / "skills" / "needs-a-look" / "SKILL.md"
    if not review.is_file():
        fail("needs-a-look skill is missing")
    review_text = review.read_text()
    for needle in ("ana runs --json", "needsLook", "ana runs look", "report.md", "before marking"):
        if needle not in review_text:
            fail(f"needs-a-look skill lost {needle}")

    for plugin in ("claude", "codex", "cursor"):
        link = ROOT / "plugins" / plugin / "skills" / "ana-project" / "SKILL.md"
        if link.resolve() != SKILL.resolve():
            fail(f"{plugin} skill path does not resolve to the one skill file")
        review_link = ROOT / "plugins" / plugin / "skills" / "needs-a-look" / "SKILL.md"
        if review_link.resolve() != review.resolve():
            fail(f"{plugin} needs-a-look skill does not resolve to the canon")

    with tempfile.TemporaryDirectory(prefix="ana-protocol-") as tmp:
        proc = subprocess.run(
            [sys.executable, str(APPLY), "--layout", "wrapper", "--root", tmp, "--dry-run"],
            capture_output=True, text=True, timeout=20,
        )
        if proc.returncode != 0:
            fail(f"dry-run exited {proc.returncode}: {proc.stderr}")
        out = proc.stdout
        for banned in (".ana/todo.md", ".ana/done.md", ".ana/notes", ".ana/issues"):
            if banned in out:
                fail(f"dry-run would create {banned}:\n{out}")

    # A wrapper-git project versions its .ana, so its runtime files must be ignored there: the issues
    # lock `ana issue new` leaves behind, and the autopilot's run records. Both showed up in git status
    # (tjdsneto-setup, 2026-12-14).
    with tempfile.TemporaryDirectory(prefix="ana-protocol-git-") as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=20)
        proc = subprocess.run(
            [sys.executable, str(APPLY), "--layout", "wrapper-git", "--root", str(root),
             "--registry", str(Path(tmp) / "registry.json")],
            capture_output=True, text=True, timeout=20,
        )
        if proc.returncode != 0:
            fail(f"wrapper-git apply exited {proc.returncode}: {proc.stderr}")
        lock = root / ".ana" / "issues" / ".lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        run_meta = root / ".ana" / "runs" / "20261214-120000-worker" / "meta.json"
        run_meta.parent.mkdir(parents=True, exist_ok=True)
        run_meta.write_text("{}\n")
        for runtime in (".ana/issues/.lock", ".ana/runs/20261214-120000-worker/meta.json"):
            ignored = subprocess.run(
                ["git", "-C", str(root), "check-ignore", "-q", runtime], timeout=20,
            )
            if ignored.returncode != 0:
                fail(f"wrapper-git layout does not ignore {runtime}")
        kept = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", ".ana/settings.json"], timeout=20,
        )
        if kept.returncode == 0:
            fail("wrapper-git layout ignores .ana/settings.json, which it should version")

    # An anchored line (`/child/`) already keeps the entry out, so apply adds nothing (am-videos,
    # obra-manager and tjdsneto-infra, 2026-12-23). A `.ana/` that is its own repo is not a child
    # repo: ignoring it would stop the wrapper versioning its ana layer.
    with tempfile.TemporaryDirectory(prefix="ana-protocol-anchored-") as tmp:
        root = Path(tmp) / "project"
        (root / "child").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=20)
        subprocess.run(["git", "init", "-q", str(root / "child")], check=True, timeout=20)
        (root / ".ana").mkdir()
        subprocess.run(["git", "init", "-q", str(root / ".ana")], check=True, timeout=20)
        gitignore = root / ".gitignore"
        gitignore.write_text("/child/\n/tmp/\n/.ana/runs/\n/.ana/issues/.lock\n")
        before = gitignore.read_text()
        proc = subprocess.run(
            [sys.executable, str(APPLY), "--layout", "wrapper-git", "--root", str(root),
             "--registry", str(Path(tmp) / "registry.json")],
            capture_output=True, text=True, timeout=20,
        )
        if proc.returncode != 0:
            fail(f"wrapper-git apply exited {proc.returncode}: {proc.stderr}")
        if gitignore.read_text() != before:
            fail(f"apply added lines the anchored .gitignore already covers:\n{gitignore.read_text()}")

    print("ok")


if __name__ == "__main__":
    main()
