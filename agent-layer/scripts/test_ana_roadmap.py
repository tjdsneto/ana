#!/usr/bin/env python3
"""Contract tests for the roadmap: milestone files under .ana/roadmap/, which are active on a date,
`ana roadmap` and its check, and the issue's `milestone` key (ana 0122)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "autopilot"))
import ana_items
import ana_roadmap
import harnesses

BIN = SCRIPTS.parent / "bin"
TODAY = date(2026, 12, 13)


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


# `ana issue new` asks the agent registry about the session it runs in (0119): an `agt` that always fails
# comes first on PATH, and no test inherits the session it runs in, so nothing here touches Tiago's registry.
_NO_AGT = Path(tempfile.mkdtemp(prefix="ana-test-no-agt-"))
(_NO_AGT / "agt").write_text("#!/bin/sh\nexit 1\n")
(_NO_AGT / "agt").chmod(0o755)
os.environ["PATH"] = f"{_NO_AGT}{os.pathsep}{os.environ.get('PATH', '')}"
for _name in ("CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
              *(e["session_env"] for e in harnesses.engines().values() if e.get("session_env"))):
    os.environ.pop(_name, None)


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def milestone(folder: Path, mid: str, kind: str = "date", status: str = "open", locked: bool = True,
              starts: str | None = None, ends: str | None = None, review_by: str = "", parent: str = "") -> None:
    lines = [
        "---",
        f"id: {mid}",
        f"title: Milestone {mid}",
        f"kind: {kind}",
        f'parent: "{parent}"',
        f"starts: {starts if starts is not None else day(-10)}",
        f"ends: {ends if ends is not None else (day(10) if kind == 'date' else '')}",
        f'goal: "{"An outcome" if kind == "goal" else ""}"',
        f'reviewBy: "{review_by}"',
        f"status: {status}",
        f'lockedAt: "{day(-20) if locked else ""}"',
        f'lockedBy: "{"claude:s-1" if locked else ""}"',
        "---",
        "",
        "## Why",
        "",
        "## Done when",
        "",
        "## Changes since the lock",
        "",
    ]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{mid}.md").write_text("\n".join(lines))


def issue(folder: Path, item_id: str, title: str, item_type: str, milestone_id: str, state: str = "backlog") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"id": item_id, "title": title, "state": state, "type": item_type, "milestone": milestone_id}
    (folder / f"{item_id}-{title.lower().replace(' ', '-')}.md").write_text(ana_items.dump(meta, f"\n# {item_id} — {title}\n\n**Summary:** \n"))


def scratch(root: Path) -> None:
    """The eval's setup: every kind of milestone file, deviations.md, and three issues."""
    roadmap = root / ".ana" / "roadmap"
    milestone(roadmap, "q-now")  # locked, open, spans today
    milestone(roadmap, "q-ended", starts=day(-40), ends=day(-1))
    milestone(roadmap, "q-draft", locked=False)
    milestone(roadmap, "g-late", kind="goal", starts=day(-30), review_by=day(-2))
    milestone(roadmap, "q-dropped", status="dropped")
    milestone(roadmap, "w-orphan", locked=False, parent="q-dropped")
    (roadmap / "broken.md").write_text("---\nid: broken\ntitle: never closed\n")
    (roadmap / "deviations.md").write_text("# Deviations\n\n- 2026-12-01 — 0042 taken off-plan: a reason\n")
    issues = root / ".ana" / "issues"
    issue(issues, "0001", "On plan", "feature", "q-now")
    issue(issues, "0002", "Unknown milestone", "feature", "nope")
    issue(issues, "0003", "Not a bug", "feature", "maintenance")


def ana(*words: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(BIN / "ana"), *words], capture_output=True, text=True)


def test_reading_and_active_set() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scratch(root)
        roadmap = ana_roadmap.load(root)
        check(roadmap.exists, "a project with .ana/roadmap/ has a roadmap")
        check(set(roadmap.milestones) == {"q-now", "q-ended", "q-draft", "g-late", "q-dropped", "w-orphan"},
              f"milestones are the parsed files, not deviations.md or the broken one: {sorted(roadmap.milestones)}")
        check(set(roadmap.broken) == {"broken.md"}, f"the broken file is reported, not raised: {roadmap.broken}")
        check("deviations.md" not in roadmap.broken, "deviations.md is not read as a milestone")
        active = {m["id"] for m in ana_roadmap.active(roadmap, TODAY)}
        check(active == {"q-now", "g-late"}, f"active is the date milestone spanning today and the goal past reviewBy: {sorted(active)}")
    with tempfile.TemporaryDirectory() as tmp:
        roadmap = ana_roadmap.load(Path(tmp))
        check(not roadmap.exists and not roadmap.milestones and not roadmap.broken, "no folder: no roadmap, no error")


def test_is_active_edges() -> None:
    base = {"id": "m", "kind": "date", "status": "open", "lockedAt": day(-5), "starts": day(-3), "ends": day(3)}
    check(ana_roadmap.is_active(base, TODAY), "locked, open, spanning today")
    check(ana_roadmap.is_active({**base, "ends": day(0)}, TODAY), "ends today: still active")
    check(ana_roadmap.is_active({**base, "starts": day(0)}, TODAY), "starts today: active")
    check(not ana_roadmap.is_active({**base, "starts": day(1)}, TODAY), "starts tomorrow: not active")
    check(not ana_roadmap.is_active({**base, "ends": day(-1)}, TODAY), "ended yesterday: not active")
    check(not ana_roadmap.is_active({**base, "lockedAt": ""}, TODAY), "a draft is never active")
    check(not ana_roadmap.is_active({**base, "status": "done"}, TODAY), "done is not active")
    check(not ana_roadmap.is_active({**base, "status": "dropped"}, TODAY), "dropped is not active")
    check(not ana_roadmap.is_active({**base, "starts": ""}, TODAY), "no starts: not active")
    goal = {"id": "g", "kind": "goal", "status": "open", "lockedAt": day(-5), "starts": day(-3), "ends": "", "reviewBy": day(-1)}
    check(ana_roadmap.is_active(goal, TODAY), "a goal past reviewBy stays active")
    check(ana_roadmap.is_active({**goal, "parent": "gone"}, TODAY), "the answer depends only on the milestone's own file")


def test_broken_files() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / ".ana" / "roadmap"
        folder.mkdir(parents=True)
        (folder / "no-front.md").write_text("# just a heading\n")
        milestone(folder, "renamed")
        (folder / "renamed.md").rename(folder / "other-name.md")
        milestone(folder, "weekly", kind="weekly")
        milestone(folder, "paused", status="paused")
        milestone(folder, "bad-date", starts="2026-13-40")
        milestone(folder, "fine")
        roadmap = ana_roadmap.load(Path(tmp))
        check(set(roadmap.milestones) == {"fine"}, f"only the sound file is a milestone: {sorted(roadmap.milestones)}")
        check(set(roadmap.broken) == {"no-front.md", "other-name.md", "weekly.md", "paused.md", "bad-date.md"},
              f"each unsound file is reported by name: {sorted(roadmap.broken)}")
        check("id" in roadmap.broken["other-name.md"], f"a file whose id is not its name says so: {roadmap.broken['other-name.md']}")
        check("kind" in roadmap.broken["weekly.md"], f"an unknown kind says so: {roadmap.broken['weekly.md']}")
        check("status" in roadmap.broken["paused.md"], f"an unknown status says so: {roadmap.broken['paused.md']}")
        check("starts" in roadmap.broken["bad-date.md"], f"a bad date names its key: {roadmap.broken['bad-date.md']}")


def test_roadmap_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scratch(root)
        out = ana("roadmap", "--dir", str(root), "--today", TODAY.isoformat())
        check(out.returncode == 0, f"ana roadmap exits 0: {out.stderr}")
        lines = [line for line in out.stdout.splitlines() if line.strip()]
        first_two = {line.split()[0] for line in lines[:2]}
        check(first_two == {"q-now", "g-late"}, f"the list starts with the two active milestones: {lines[:3]}")
        check(all("active" in line for line in lines[:2]), f"the active ones say so: {lines[:2]}")
        check(not any("active" in line.split()[:2] for line in lines[2:]), f"no other line is active: {lines[2:]}")
        check(not any(line.startswith("deviations") for line in lines), "deviations.md is not listed as a milestone")
        check(any("broken.md" in line for line in lines), f"the broken file is named: {out.stdout}")
        out = ana("roadmap", "check", "--dir", str(root), "--today", TODAY.isoformat())
        check(out.returncode != 0, f"check exits non-zero when it reports: {out.stdout}")
        reports = [line for line in out.stdout.splitlines() if line.startswith("  ")]
        check(len(reports) == 2, f"check reports exactly the broken file and the open child under the dropped parent: {out.stdout}")
        check(any("broken.md" in line for line in reports), f"check names the broken file: {out.stdout}")
        check(any("w-orphan" in line and "q-dropped" in line for line in reports), f"check names the open child under the dropped parent: {out.stdout}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        milestone(root / ".ana" / "roadmap", "q-now")
        out = ana("roadmap", "check", "--dir", str(root))
        check(out.returncode == 0, f"a clean roadmap passes: {out.stdout}{out.stderr}")
        check(not [line for line in out.stdout.splitlines() if line.startswith("  ")], f"a clean roadmap reports nothing: {out.stdout}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / ".ana" / "roadmap"
        milestone(folder, "g-open", kind="goal")  # no reviewBy
        milestone(folder, "q-open", ends="")  # a date milestone with no end
        milestone(folder, "w-lost", parent="q-missing")
        out = ana("roadmap", "check", "--dir", str(root))
        check(out.returncode != 0, "check fails on the remaining problems")
        check("g-open" in out.stdout and "reviewBy" in out.stdout, f"a goal without reviewBy: {out.stdout}")
        check("q-open" in out.stdout and "ends" in out.stdout, f"a date milestone without ends: {out.stdout}")
        check("w-lost" in out.stdout and "q-missing" in out.stdout, f"a parent that does not exist: {out.stdout}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".ana").mkdir()
        out = ana("roadmap", "--dir", str(root))
        check(out.returncode == 0 and "no roadmap" in out.stdout, f"no roadmap folder: says so, exits 0: {out.stdout}{out.stderr}")
        out = ana("roadmap", "check", "--dir", str(root))
        check(out.returncode == 0, f"no roadmap folder: check exits 0: {out.stdout}{out.stderr}")


def test_issue_milestone_key() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scratch(root)
        out = ana("issue", "new", "planned", "Planned work", "--milestone", "q-now", "--dir", str(root))
        check(out.returncode == 0, f"issue new --milestone works: {out.stderr}")
        filed = ana_items.read(Path(out.stdout.strip()))
        check(filed.get("milestone") == "q-now", f"the new issue carries its milestone: {filed}")
        check(not out.stderr.strip(), f"a known milestone gives no warning: {out.stderr}")
        parts = []
        for slug in ("part-a", "part-b"):
            out = ana("issue", "new", slug, f"Part {slug}", "--parent", filed["id"], "--dir", str(root))
            check(out.returncode == 0, f"a part is filed: {out.stderr}")
            parts.append(ana_items.read(Path(out.stdout.strip())))
        check(all(p.get("milestone") == "q-now" for p in parts), f"both parts inherit the parent's milestone: {parts}")
        out = ana("issue", "new", "part-c", "Part C", "--parent", filed["id"], "--milestone", "g-late", "--dir", str(root))
        check(ana_items.read(Path(out.stdout.strip())).get("milestone") == "g-late", "an explicit --milestone wins over the parent's")
        out = ana("issue", "new", "astray", "Astray", "--milestone", "nope", "--dir", str(root))
        check(out.returncode == 0, f"an unknown milestone is not an error: {out.stderr}")
        check("nope" in out.stderr and "warning" in out.stderr, f"an unknown milestone is warned about: {out.stderr}")
        check(ana_items.read(Path(out.stdout.strip())).get("milestone") == "nope", "the key is kept as given")

        roadmap = ana_roadmap.load(root)
        check(ana_roadmap.issue_warnings({"id": "9", "type": "bug", "milestone": "maintenance"}, roadmap) == [], "a bug in the maintenance lane is fine")
        check(ana_roadmap.issue_warnings({"id": "9", "type": "feature"}, roadmap) == [], "no milestone key: unplanned, valid")
        check(ana_roadmap.issue_warnings({"id": "9", "type": "feature", "state": "done", "milestone": "nope"}, roadmap) == [], "a done issue gives no warning")
        check(ana_roadmap.issue_warnings({"id": "9", "type": "feature", "milestone": "broken"}, roadmap) != [], "a milestone whose file does not parse is warned about")

        out = ana("validate", "--dir", str(root), "--json")
        report = json.loads(out.stdout)
        milestone_warnings = [w for w in report["warnings"] if "milestone" in w["message"] or "maintenance" in w["message"]]
        refs = sorted(w["ref"] for w in milestone_warnings)
        check(any(w["ref"].startswith("0002") and "nope" in w["message"] for w in milestone_warnings), f"unknown id warned: {milestone_warnings}")
        check(any(w["ref"].startswith("0003") and "bug" in w["message"] for w in milestone_warnings), f"non-bug maintenance warned: {milestone_warnings}")
        check(not any(w["ref"].startswith("0001") for w in milestone_warnings), f"the linked issue gives no warning: {milestone_warnings}")
        check(not any("milestone" in p["message"] for p in report["problems"]), f"milestone links are never problems: {report['problems']}")
        check(len([r for r in refs if r.startswith(("0002", "0003"))]) == 2, f"one warning each for 0002 and 0003: {refs}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scratch(root)
        out = ana("issues", "--dir", str(root))
        check(out.returncode == 0, f"ana issues keeps working: {out.stderr}")
        listed = {line.split()[0] for line in out.stdout.splitlines() if line.strip()}
        check(listed == {"0001", "0002", "0003"}, f"ana issues lists all three: {out.stdout}")


def main() -> None:
    test_reading_and_active_set()
    test_is_active_edges()
    test_broken_files()
    test_roadmap_command()
    test_issue_milestone_key()
    print("ok: ana roadmap")


if __name__ == "__main__":
    main()
