#!/usr/bin/env python3
"""Contract tests for .ana/issues item files and the issue migration."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import ana_items

MIGRATE = SCRIPTS / "migrate-issues"


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


def test_round_trip() -> None:
    meta = {"id": "0007", "title": 'Quote "this": and # that', "state": "ready", "extra": "kept"}
    text = ana_items.dump(meta, "\n# 0007 — body\n")
    back, body = ana_items.parse(text)
    check(back == meta, f"round trip changed frontmatter: {back}")
    check(body == "\n# 0007 — body\n", "round trip changed body")
    check(text.index("state:") < text.index("extra:"), "known keys are not written first")
    check('id: "0007"' in text, "digit-only id not quoted")


def test_invalid() -> None:
    check(ana_items.invalid_reason({"id": "7", "title": "t", "state": "ready"}) is not None, "short id accepted")
    check(ana_items.invalid_reason({"id": "0007", "title": "t", "state": "open"}) is not None, "unknown state accepted")
    check(ana_items.parse("no frontmatter\n") == ({}, "no frontmatter\n"), "plain text not passed through")
    try:
        ana_items.parse("---\nnot a pair\n---\n")
    except ana_items.ItemError:
        pass
    else:
        fail("malformed frontmatter accepted")


def test_index_keeps_hand_text() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0002-two.md").write_text(ana_items.dump({"id": "0002", "title": "Two | pipe", "state": "ready"}, "\n"))
        (d / "closed-0001-one.md").write_text(ana_items.dump({"id": "0001", "title": "One", "state": "done"}, "\n"))
        (d / "index.md").write_text("# Log\n\nHand notes.\n")
        ana_items.write_index(d)
        first = (d / "index.md").read_text()
        check("Hand notes." in first, "hand text lost on first write")
        check("Two \\| pipe" in first, "pipe in title not escaped")
        check(first.index("[0002]") < first.index("## Closed") < first.index("[0001]"), "rows in wrong groups")
        ana_items.write_index(d)
        check((d / "index.md").read_text() == first, "index is not stable across rewrites")
        cli = subprocess.run([sys.executable, str(SCRIPTS / "ana_items.py"), "index", str(d)], capture_output=True, text=True)
        check(cli.returncode == 0 and (d / "index.md").read_text() == first, f"index command failed: {cli.stderr}")


def test_new_item_and_duplicates() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "closed-0007-old.md").write_text(ana_items.dump({"id": "0007", "title": "Old", "state": "done"}, "\n"))
        path = ana_items.new_item(d, "next-one", "Next: one", severity="low")
        meta, body = ana_items.parse(path.read_text())
        check(path.name == "0008-next-one.md" and meta["id"] == "0008", f"closed file's number not counted: {path.name}")
        check(meta == {"id": "0008", "title": "Next: one", "state": "backlog", "severity": "low"}, f"frontmatter wrong: {meta}")
        check(body.startswith("\n# 0008 — Next: one\n"), f"heading wrong: {body!r}")
        for bad in (("Bad Slug", "t"), ("ok", "")):
            try:
                ana_items.new_item(d, *bad)
            except ana_items.ItemError:
                continue
            fail(f"new_item accepted {bad}")

        # Many sessions filing at once each get their own number.
        cli = [sys.executable, str(SCRIPTS / "ana_items.py"), "new", str(d)]
        procs = [subprocess.Popen([*cli, f"race-{n}", f"Race {n}"], stdout=subprocess.PIPE, text=True) for n in range(12)]
        outs = [p.communicate()[0].strip() for p in procs]
        check(all(p.returncode == 0 for p in procs), "a concurrent new failed")
        numbers = sorted(Path(o).name[:4] for o in outs)
        check(numbers == [f"{n:04d}" for n in range(9, 21)], f"concurrent news collided: {numbers}")
        check(ana_items.duplicate_ids(d) == {}, "duplicates reported where there are none")

        # The index still writes, but names the duplicate and fails.
        (d / "0009-same-number.md").write_text(ana_items.dump({"id": "0009", "title": "Same", "state": "backlog"}, "\n"))
        check(list(ana_items.duplicate_ids(d)) == ["0009"], f"duplicate not found: {ana_items.duplicate_ids(d)}")
        out = subprocess.run([sys.executable, str(SCRIPTS / "ana_items.py"), "index", str(d)], capture_output=True, text=True)
        check(out.returncode == 1 and "id 0009" in out.stderr and (d / "index.md").is_file(), f"index did not flag it: {out.stderr}")


def write_issue(d: Path, name: str, number: str, status: str | None, severity: str = "medium — why") -> str:
    lines = [f"# {number} — Title {number}", "", "**Summary:** s.", "", f"**Severity:** {severity}", ""]
    if status is not None:
        lines += [f"**Status:** {status}", ""]
    text = "\n".join(lines)
    (d / name).write_text(text)
    return text


def test_migrate_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".ana").mkdir()
        src = root / "issues"
        src.mkdir()
        originals = {
            "0003-open.md": write_issue(src, "0003-open.md", "0003", "open"),
            "closed-0001-done.md": write_issue(src, "closed-0001-done.md", "0001", "closed (fixed in abc)", "high"),
            "deferred-0002-later.md": write_issue(src, "deferred-0002-later.md", "0002", None, "— (enhancement)"),
            "0004-wip.md": write_issue(src, "0004-wip.md", "0004", "in-progress (branch x)"),
            "0005-fixed.md": write_issue(src, "0005-fixed.md", "0005", "fixed on master", "low"),
            "0006-closed.md": write_issue(src, "0006-closed.md", "0006", "closed — abc123", "low"),
        }
        (src / "index.md").write_text("# Log\n\n## Convention\n\nRules.\n\n## Open\n\n| old |\n\n## Closed\n\n| old |\n")

        preview = subprocess.run([sys.executable, str(MIGRATE), "--root", str(root)], capture_output=True, text=True)
        check(preview.returncode == 0, f"preview failed: {preview.stdout}{preview.stderr}")
        check(src.is_dir() and not (root / ".ana" / "issues").exists(), "preview wrote files")
        check("WARN 0005-fixed.md" in preview.stdout, "closed status without closed- prefix not warned")
        check("WARN 0003-open.md" not in preview.stdout, "clean file warned")

        run = subprocess.run([sys.executable, str(MIGRATE), "--root", str(root), "--apply"], capture_output=True, text=True)
        check(run.returncode == 0, f"apply failed: {run.stdout}{run.stderr}")
        dest = root / ".ana" / "issues"
        check(not src.exists(), "source folder not removed")
        backups = list((root / "tmp").glob("issues-backup-*"))
        check(len(backups) == 1 and (backups[0] / "0003-open.md").read_text() == originals["0003-open.md"], "backup missing or altered")

        states = {p.name: m["state"] for p, m in ana_items.items(dest)}
        check(states == {
            "0003-open.md": "backlog", "closed-0001-done.md": "done", "deferred-0002-later.md": "deferred",
            "0004-wip.md": "in-progress", "0005-fixed.md": "done", "0006-closed.md": "done",
        }, f"states wrong: {states}")
        sev = {p.name: m.get("severity", "") for p, m in ana_items.items(dest)}
        check(sev == {
            "0003-open.md": "medium", "closed-0001-done.md": "high", "deferred-0002-later.md": "",
            "0004-wip.md": "medium", "0005-fixed.md": "low", "0006-closed.md": "low",
        }, f"severity wrong: {sev}")

        for name, original in originals.items():
            _, body = ana_items.parse((dest / name).read_text())
            expected = original.replace("**Status:**", "**Status history:**", 1)
            check(body.lstrip("\n") == expected, f"{name}: body changed beyond the Status relabel")

        index = (dest / "index.md").read_text()
        check("Rules." in index and "| old |" not in index, "index did not keep hand text and drop old tables")

        again = subprocess.run([sys.executable, str(MIGRATE), "--root", str(root)], capture_output=True, text=True)
        check(again.returncode != 0, "re-running on a migrated project did not refuse")


def test_migrate_in_place_plain_heading() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        original = "# Plain title\n\n**Summary:** s.\n**Status:** open\n"
        (issues / "0001-plain.md").write_text(original)
        (issues / "index.md").write_text("# Issues\n\n## Open\n\n| old |\n")
        run = subprocess.run([sys.executable, str(MIGRATE), "--root", str(root), "--source", ".ana/issues", "--apply"],
                             capture_output=True, text=True)
        check(run.returncode == 0, f"in-place apply failed: {run.stdout}{run.stderr}")
        check(issues.is_dir(), "in-place run removed the folder")
        meta, body = ana_items.parse((issues / "0001-plain.md").read_text())
        check(meta == {"id": "0001", "title": "Plain title", "state": "backlog"}, f"plain heading frontmatter wrong: {meta}")
        check(body.lstrip("\n") == original.replace("**Status:**", "**Status history:**"), "in-place body changed")
        index = (issues / "index.md").read_text()
        check("[0001]" in index and "| old |" not in index, "in-place index not regenerated")
        check(len(list((root / "tmp").glob("issues-backup-*"))) == 1, "in-place run made no backup")


def main() -> None:
    test_round_trip()
    test_invalid()
    test_index_keeps_hand_text()
    test_new_item_and_duplicates()
    test_migrate_apply()
    test_migrate_in_place_plain_heading()
    print("ok: ana items")


if __name__ == "__main__":
    main()
