#!/usr/bin/env python3
"""Contract tests for read-only issue status counts, inbox checks, and recent ships."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent-layer" / "scripts"))
import ana_items  # noqa: E402
import ana_status  # noqa: E402

sys.path.insert(0, str(ROOT / "autopilot"))
import autopilot_core  # noqa: E402

BIN = ROOT / "cli" / "ana"
FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


def write_issue(
    folder: Path,
    item_id: str,
    slug: str,
    meta_extra: dict[str, str],
    body: str = "",
    *,
    closed: bool = False,
) -> Path:
    target_dir = folder / ana_items.CLOSED_DIR if closed else folder
    target_dir.mkdir(parents=True, exist_ok=True)
    meta = {"id": item_id, "title": meta_extra.get("title", f"Issue {item_id}"), "state": "done" if closed else "ready"}
    meta.update(meta_extra)
    path = target_dir / f"{item_id}-{slug}.md"
    full_body = body if body.startswith("\n") else ("\n" + body if body else f"\n# {item_id} — {meta['title']}\n\n**Summary:** s.\n")
    path.write_text(ana_items.dump(meta, full_body))
    return path


def make_fake_inbox(tmp: Path, entries: dict[str, dict]) -> list[str]:
    data_path = tmp / "inbox-db.json"
    data_path.write_text(json.dumps(entries))
    script = tmp / "fake-inbox"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"db = json.loads(pathlib.Path({str(data_path)!r}).read_text())\n"
        "args = sys.argv[1:]\n"
        "if len(args) < 2 or args[0] != 'get':\n"
        "    print('usage: fake-inbox get <id>', file=sys.stderr)\n"
        "    sys.exit(2)\n"
        "eid = args[1]\n"
        "if eid not in db:\n"
        "    print(f'agent-inbox: no entry {eid}', file=sys.stderr)\n"
        "    sys.exit(2)\n"
        "item = db[eid]\n"
        "if isinstance(item, dict) and item.get('_exit'):\n"
        "    print(item.get('_stderr', 'error'), file=sys.stderr)\n"
        "    sys.exit(int(item['_exit']))\n"
        "if isinstance(item, dict) and item.get('_raw') is not None:\n"
        "    print(item['_raw'])\n"
        "    sys.exit(0)\n"
        "print(json.dumps(item))\n"
    )
    script.chmod(0o755)
    return [sys.executable, str(script)]


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BIN), *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_precedence_buckets_inbox_and_text_cap() -> None:
    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        root = tmp / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)

        inbox_cmd = make_fake_inbox(
            tmp,
            {
                "ib-open1": {"id": "ib-open1", "state": "open", "answer": None},
                "ib-open2": {"id": "ib-open2", "state": "open", "answer": None},
                "ib-ans1": {"id": "ib-ans1", "state": "delivered", "answer": {"value": "proceed"}},
                "ib-ans2": {"id": "ib-ans2", "state": "answered", "answer": {"value": "yes"}},
                # ib-missing intentionally absent -> exit 2 (unavailable)
                "ib-badjson": {"_raw": "not-json"},
            },
        )

        # 1) blockedShipping: overlaps with inbox/approval/human/shipper/worker.
        write_issue(issues, "0001", "blocked-ship-overlap", {
            "title": "Blocked ship with open inbox and pass verdict",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-open1",
            "reviewVerdict": "pass",
            "approved": "2026-12-09",
            "approvedBy": "agent",
            "shipBlocked": "master already failing test_auth",
            "handedBy": "shipper",
        })
        write_issue(issues, "0002", "deferred-ship", {
            "title": "Approved ship deferred until tomorrow",
            "state": "ready",
            "assignee": "shipper",
            "approved": "2026-12-10",
            "approvedBy": "human",
            "dispatchAfter": "2026-12-11T09:00:00",
            "dispatchDeferReason": "main checkout dirty",
        })
        write_issue(issues, "0003", "handoff-ship-no-reason", {
            "title": "Approved conflict handed back to worker without reason text",
            "state": "ready",
            "assignee": "worker",
            "approved": "2026-12-10",
            "approvedBy": "agent",
            "handedBy": "shipper",
        })

        # 2) waitingInbox: assignee human + open inbox, even if reviewVerdict: pass.
        write_issue(issues, "0004", "inbox-open-overlap", {
            "title": "Open inbox question with pass verdict",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-open2",
            "reviewVerdict": "pass",
            "handedBy": "reviewer",
        })

        # 3) waitingApproval: reviewVerdict: pass, no approved (even with answered inbox or interactive-session).
        write_issue(issues, "0005", "approval-answered-inbox", {
            "title": "Passed review whose inbox question is already answered",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-ans1",
            "reviewVerdict": "pass",
        })
        write_issue(issues, "0006", "approval-interactive", {
            "title": "Passed review held in interactive session",
            "state": "in-progress",
            "assignee": "interactive-session",
            "takenBy": "sess-1",
            "reviewVerdict": "pass",
        })

        # 4) waitingHuman: other assignee human, interactive-session, answered inbox, unavailable inbox.
        write_issue(issues, "0007", "human-plain", {
            "title": "Tiago task to update credentials",
            "state": "ready",
            "assignee": "human",
        })
        write_issue(issues, "0008", "human-answered-inbox", {
            "title": "Answered inbox waiting for daemon hand-back",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-ans2",
            "handedBy": "worker",
        })
        write_issue(issues, "0009", "human-unavailable-missing", {
            "title": "Missing inbox entry should surface without counting open",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-missing",
        })
        write_issue(issues, "0010", "human-unavailable-badjson", {
            "title": "Malformed inbox entry also unavailable",
            "state": "ready",
            "assignee": "human",
            "inbox": "ib-badjson",
        })
        write_issue(issues, "0011", "interactive-work", {
            "title": "Interactive session active task",
            "state": "in-progress",
            "assignee": "interactive-session",
            "takenBy": "sess-2",
        })

        # 5) withShipper: active and queued (past dispatchAfter is queued, not blocked).
        write_issue(issues, "0012", "shipper-active", {
            "title": "Shipper active merge",
            "state": "in-progress",
            "assignee": "shipper",
            "approved": "2026-12-10",
            "approvedBy": "agent",
            "reviewVerdict": "pass",
        })
        write_issue(issues, "0013", "shipper-queued", {
            "title": "Shipper queued past defer",
            "state": "ready",
            "assignee": "shipper",
            "approved": "2026-12-09",
            "approvedBy": "human",
            "reviewVerdict": "pass",
            "dispatchAfter": "2026-12-09T12:00:00",
        })

        # 6) withReviewer: active and queued.
        write_issue(issues, "0014", "reviewer-active", {
            "title": "Reviewer checking diff",
            "state": "in-progress",
            "assignee": "reviewer",
        })
        write_issue(issues, "0015", "reviewer-queued", {
            "title": "Reviewer queued item",
            "state": "ready",
            "assignee": "reviewer",
        })

        # 7) forWorker: active, dispatchable (explicit worker + unassigned + dep past review/completed), dependencyHeld.
        # Add 5 items total so text output is forced to cap at 3 examples!
        write_issue(issues, "0016", "worker-active", {
            "title": "Worker currently coding a very long title that should be shortened cleanly in text output",
            "state": "in-progress",
            "assignee": "worker",
        })
        write_issue(issues, "0017", "worker-dispatchable-dep-passed", {
            "title": "Worker ready whose dependency already passed review",
            "state": "ready",
            "assignee": "worker",
            "dependsOn": "0006",  # 0006 has reviewVerdict: pass -> dispatchable under daemon rule!
        })
        write_issue(issues, "0018", "worker-unassigned-dep-done", {
            "title": "Unassigned ready item depending on completed item",
            "state": "ready",
            "dependsOn": "0090",
        })
        write_issue(issues, "0019", "worker-held-unreviewed", {
            "title": "Worker held by unreviewed dependency",
            "state": "ready",
            "assignee": "worker",
            "dependsOn": "0014",  # 0014 has no reviewVerdict: pass
        })
        write_issue(issues, "0020", "worker-held-discarded", {
            "title": "Worker held by discarded dependency",
            "state": "ready",
            "assignee": "worker",
            "dependsOn": "0091",
        })

        # 8) remainder: backlog, split, other-agent (4 items -> text caps at 3).
        write_issue(issues, "0021", "other-agent-ready", {
            "title": "Project manager queued item",
            "state": "ready",
            "assignee": "project-manager",
        })
        write_issue(issues, "0022", "other-agent-active", {
            "title": "Visual bug finder active crawl",
            "state": "in-progress",
            "assignee": "visual-bug-finder",
        })
        write_issue(issues, "0023", "split-parent", {
            "title": "Split parent holding parts",
            "state": "split",
        })
        write_issue(issues, "0024", "backlog-item", {
            "title": "Backlog idea waiting triage",
            "state": "backlog",
        })

        # Closed dependency fixtures (outside open total; no ship date so also outside recent ships).
        write_issue(issues, "0090", "closed-completed", {"closedAs": "completed"}, closed=True)
        write_issue(issues, "0091", "closed-discarded", {"closedAs": "discarded"}, closed=True)

        before_snapshot = {p.name: p.read_text() for p in ana_items.item_paths(issues)}

        res_json = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10", "--inbox", *inbox_cmd, "--json")
        check(res_json.returncode == 0, f"issue status --json failed: {res_json.stderr}")
        data = json.loads(res_json.stdout)

        # Verify read-only: no files modified or created.
        after_snapshot = {p.name: p.read_text() for p in ana_items.item_paths(issues)}
        check(before_snapshot == after_snapshot, "issue status modified issue files")

        # Verify `ana issues --status --json` matches identically.
        res_alias = run_cli("issues", "--status", "--dir", str(root), "--today", "2026-12-10", "--inbox", *inbox_cmd, "--json")
        check(res_alias.returncode == 0, f"issues --status --json failed: {res_alias.stderr}")
        check(json.loads(res_alias.stdout) == data, "issues --status --json differs from issue status --json")

        buckets = data["buckets"]
        check(data["openTotal"] == 24, f"expected openTotal 24, got {data['openTotal']}")
        check(sum(b["count"] for b in buckets.values()) == data["openTotal"], "bucket counts do not sum to openTotal")
        for bname, bucket in buckets.items():
            check(len(bucket["items"]) == bucket["count"], f"{bname} full membership length mismatch")

        ids_in = lambda name: [x["id"] for x in buckets[name]["items"]]
        check(ids_in("blockedShipping") == ["0001", "0002", "0003"], f"blockedShipping: {ids_in('blockedShipping')}")
        by_blocked = {x["id"]: x for x in buckets["blockedShipping"]["items"]}
        check(by_blocked["0001"]["reason"] == "master already failing test_auth", f"0001 reason: {by_blocked['0001']}")
        check(by_blocked["0002"]["reason"] == "main checkout dirty", f"0002 reason: {by_blocked['0002']}")
        check(by_blocked["0003"]["reason"] is None and "shipperHandOver" in by_blocked["0003"]["reasons"],
              f"0003 hand-over: {by_blocked['0003']}")

        check(ids_in("waitingInbox") == ["0004"], f"waitingInbox: {ids_in('waitingInbox')}")
        check(ids_in("waitingApproval") == ["0005", "0006"], f"waitingApproval: {ids_in('waitingApproval')}")
        check(ids_in("waitingHuman") == ["0007", "0008", "0009", "0010", "0011"], f"waitingHuman: {ids_in('waitingHuman')}")

        check((buckets["withShipper"]["active"], buckets["withShipper"]["queued"], ids_in("withShipper"))
              == (1, 1, ["0012", "0013"]), f"withShipper: {buckets['withShipper']}")
        check((buckets["withReviewer"]["active"], buckets["withReviewer"]["queued"], ids_in("withReviewer"))
              == (1, 1, ["0014", "0015"]), f"withReviewer: {buckets['withReviewer']}")
        check(
            (
                buckets["forWorker"]["active"],
                buckets["forWorker"]["ready"],
                buckets["forWorker"]["dispatchable"],
                buckets["forWorker"]["dependencyHeld"],
                ids_in("forWorker"),
            ) == (1, 4, 2, 2, ["0016", "0017", "0018", "0019", "0020"]),
            f"forWorker: {buckets['forWorker']}",
        )
        check(
            (
                buckets["remainder"]["backlog"],
                buckets["remainder"]["split"],
                buckets["remainder"]["otherAgent"],
                ids_in("remainder"),
            ) == (1, 1, 2, ["0021", "0022", "0023", "0024"]),
            f"remainder: {buckets['remainder']}",
        )

        # Unavailable inbox surfaced without counting as an open answer.
        unavail = data["unavailableInbox"]
        check([u["id"] for u in unavail] == ["0009", "0010"], f"unavailableInbox: {unavail}")
        check("no entry ib-missing" in unavail[0]["reason"], f"unavailable reason: {unavail[0]}")

        # Text output checks: up to 3 examples per bucket, short titles, reasons, unavailable inbox line.
        res_txt = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10", "--inbox", *inbox_cmd)
        check(res_txt.returncode == 0, f"issue status text failed: {res_txt.stderr}")
        txt = res_txt.stdout
        check("24 open issues" in txt, f"open total missing in text:\n{txt}")
        check("master already failing test_auth" in txt and "main checkout dirty" in txt,
              f"blocked reasons missing in text:\n{txt}")
        check("Inbox unavailable (not counted as open): 2" in txt and "ib-missing" in txt,
              f"unavailable inbox not surfaced in text:\n{txt}")

        worker_line = next((line for line in txt.splitlines() if "For the worker:" in line), "")
        worker_ids = re.findall(r"\b00\d{2}\b", worker_line)
        check(len(worker_ids) == 3 and "(+2 more)" in worker_line, f"worker line did not cap at 3:\n{worker_line}")
        check("0016 Worker currently coding a very long title" in worker_line and "…" in worker_line,
              f"worker short title missing:\n{worker_line}")

        human_line = next((line for line in txt.splitlines() if "Waiting on Tiago to do:" in line), "")
        human_ids = re.findall(r"\b00\d{2}\b", human_line)
        check(len(human_ids) == 3 and "(+2 more)" in human_line, f"human line did not cap at 3:\n{human_line}")

        rem_line = next((line for line in txt.splitlines() if "Backlog, split, other agents:" in line), "")
        rem_ids = re.findall(r"\b00\d{2}\b", rem_line)
        check(len(rem_ids) == 3 and "(+1 more)" in rem_line, f"remainder line did not cap at 3:\n{rem_line}")

        # Unavailable inbox binary completely missing -> still succeeds and surfaces unavailable.
        res_missing_bin = run_cli(
            "issue", "status", "--dir", str(root), "--today", "2026-12-10",
            "--inbox", "/nonexistent/inbox-binary", "--json",
        )
        check(res_missing_bin.returncode == 0, f"missing inbox binary crashed: {res_missing_bin.stderr}")
        d_miss = json.loads(res_missing_bin.stdout)
        check(d_miss["buckets"]["waitingInbox"]["count"] == 0, "missing inbox counted as open answer")
        check(len(d_miss["unavailableInbox"]) == 5, f"expected 5 unavailable inbox entries, got {len(d_miss['unavailableInbox'])}")


def test_recent_ships_window_and_dates() -> None:
    with tempfile.TemporaryDirectory() as tmp_str:
        root = Path(tmp_str) / "repo"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)

        # Initialize a real git repo for legacy committer-date fallback tests.
        def git(*args: str, env_extra: dict[str, str] | None = None) -> str:
            env = {**os.environ, **(env_extra or {})}
            proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True, env=env)
            return proc.stdout.strip()

        subprocess.run(["git", "init", str(root)], capture_output=True, text=True, check=True)
        git("config", "user.name", "Test User")
        git("config", "user.email", "test@example.com")
        (root / "file.txt").write_text("v1\n")
        git("add", "file.txt")
        git("commit", "-m", "legacy ship", env_extra={
            "GIT_AUTHOR_DATE": "2026-11-15T10:00:00-03:00",
            "GIT_COMMITTER_DATE": "2026-12-08T16:00:00-03:00",
        })
        legacy_recent_sha = git("rev-parse", "HEAD")

        (root / "file.txt").write_text("v2\n")
        git("add", "file.txt")
        git("commit", "-m", "old ship", env_extra={
            "GIT_AUTHOR_DATE": "2026-12-09T10:00:00-03:00",
            "GIT_COMMITTER_DATE": "2026-11-28T16:00:00-03:00",
        })
        legacy_old_sha = git("rev-parse", "HEAD")

        # One open item so we verify recent ships stay separate from openTotal.
        write_issue(issues, "0001", "open-one", {"state": "backlog", "title": "Open backlog item"})

        # Boundary inside default 7-day window for today=2026-12-10: 2026-12-03.
        write_issue(
            issues, "0010", "boundary-in",
            {"title": "Boundary inside", "shippedAs": "abc1010", "approved": "2026-11-20", "closedAs": "completed"},
            "\n# 0010\n\n## Shipped (2026-12-03)\n\nmerged\n",
            closed=True,
        )
        # Boundary outside default 7-day window: 2026-12-02.
        write_issue(
            issues, "0011", "boundary-out",
            {"title": "Boundary outside", "shippedAs": "abc1011", "approved": "2026-12-09", "closedAs": "completed"},
            "\n# 0011\n\n## Shipped (2026-12-02)\n\nmerged\n",
            closed=True,
        )
        # Ship event in ## Log only (no ## Shipped heading), approval date old -> uses Log ship date 2026-12-09.
        write_issue(
            issues, "0012", "log-ship-event",
            {"title": "Log ship event", "shippedAs": "abc1012", "approved": "2026-11-01", "closedAs": "completed"},
            "\n# 0012\n\n## Log\n\n- 2026-12-01 — shipper — ship blocked: dirty\n- 2026-12-09 12:08 — interactive-session — shipped\n",
            closed=True,
        )
        # Legacy record with no ship event -> falls back to committer date (2026-12-08), ignoring author/approval date.
        write_issue(
            issues, "0013", "legacy-commit-in",
            {"title": "Legacy commit in window", "shippedAs": legacy_recent_sha, "approved": "2026-11-01"},
            "\n# 0013\n\n**Summary:** legacy.\n",
            closed=True,
        )
        # Legacy record with committer date outside window (2026-11-28), even though author/approval date is recent.
        write_issue(
            issues, "0014", "legacy-commit-out",
            {"title": "Legacy commit outside window", "shippedAs": legacy_old_sha, "approved": "2026-12-09"},
            "\n# 0014\n\n**Summary:** legacy.\n",
            closed=True,
        )
        # Legacy record with unresolvable SHA and no ship event -> excluded even with recent approval date.
        write_issue(
            issues, "0015", "legacy-unresolvable",
            {"title": "Legacy unresolvable sha", "shippedAs": "deadbeefdeadbeef", "approved": "2026-12-10"},
            "\n# 0015\n\n**Summary:** legacy.\n",
            closed=True,
        )
        # Closed records with NO shipped commit (completed without shippedAs, discarded, deferred) -> excluded.
        write_issue(
            issues, "0016", "closed-no-sha",
            {"title": "Completed without shippedAs", "closedAs": "completed"},
            "\n# 0016\n\n## Shipped (2026-12-10)\n\n",
            closed=True,
        )
        write_issue(
            issues, "0017", "closed-discarded",
            {"title": "Discarded item", "closedAs": "discarded", "approved": "2026-12-10"},
            "\n# 0017\n\n## Log\n\n- 2026-12-10 — human — discarded\n",
            closed=True,
        )
        # Future ship date relative to --today 2026-12-10 -> excluded.
        write_issue(
            issues, "0018", "future-ship",
            {"title": "Future ship", "shippedAs": "abc1018", "closedAs": "completed"},
            "\n# 0018\n\n## Shipped (2026-12-11)\n\n",
            closed=True,
        )

        # Default 7-day window ending 2026-12-10.
        res7 = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10", "--json")
        check(res7.returncode == 0, f"recent ships default failed: {res7.stderr}")
        d7 = json.loads(res7.stdout)
        check(d7["openTotal"] == 1, f"recent ships polluted openTotal: {d7['openTotal']}")
        recent7 = [(x["id"], x["shippedDate"], x["dateSource"]) for x in d7["shippedRecently"]["items"]]
        check(
            recent7 == [
                ("0012", "2026-12-09", "shipEvent"),
                ("0013", "2026-12-08", "commitDate"),
                ("0010", "2026-12-03", "shipEvent"),
            ],
            f"default 7-day recent ships wrong: {recent7}",
        )

        # --since override: 1 day (2026-12-09..2026-12-10).
        res1 = run_cli("issues", "--status", "--dir", str(root), "--today", "2026-12-10", "--since", "1", "--json")
        check(res1.returncode == 0, f"--since 1 failed: {res1.stderr}")
        d1 = json.loads(res1.stdout)
        check([x["id"] for x in d1["shippedRecently"]["items"]] == ["0012"], f"--since 1 wrong: {d1['shippedRecently']}")

        # --since override: ISO date 2026-12-02 (includes 0011).
        res_date = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10", "--since", "2026-12-02", "--json")
        check(res_date.returncode == 0, f"--since date failed: {res_date.stderr}")
        dd = json.loads(res_date.stdout)
        check(
            [x["id"] for x in dd["shippedRecently"]["items"]] == ["0012", "0013", "0010", "0011"],
            f"--since 2026-12-02 wrong: {dd['shippedRecently']}",
        )

        # Invalid flag combinations fail cleanly.
        bad1 = run_cli("issues", "--status", "--state", "ready", "--dir", str(root))
        check(bad1.returncode == 1, "expected --status + --state to fail")
        bad2 = run_cli("issues", "--since", "7", "--dir", str(root))
        check(bad2.returncode == 1, "expected --since without --status to fail")


def test_dispatch_after_offset_agrees_with_daemon() -> None:
    """`defer --after` with an offset stores a time both this module and the daemon read the same way, and an
    offset value is converted, not stripped (0163)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        write_issue(issues, "0001", "x", {"assignee": "worker"})
        env = {k: v for k, v in os.environ.items() if k not in ("ANA_ROOT", "ANA_RUN_DIR")}
        out = subprocess.run(
            [sys.executable, str(BIN), "issue", "defer", "0001", "--after", "2099-01-09T09:00:00-03:00",
             "--reason", "test", "--dir", str(root)],
            capture_output=True, text=True, timeout=20, env=env,
        )
        check(out.returncode == 0, f"defer --after with an offset failed: {out.stderr}")
        meta = ana_items.read(issues / "0001-x.md")
        now = datetime.now()
        check(ana_status.dispatch_deferred(meta, now), f"ana_status does not see the 2099 defer: {meta}")
        check(autopilot_core.dispatch_deferred(meta, now), f"the daemon does not see the 2099 defer: {meta}")
        stored = datetime.fromisoformat(meta["dispatchAfter"])
        expected = datetime.fromisoformat("2099-01-09T09:00:00-03:00").astimezone().replace(tzinfo=None)
        check(stored.tzinfo is None and stored == expected, f"defer did not store local time: {meta['dispatchAfter']}")

        ago = (now.astimezone() - timedelta(hours=1)).astimezone(timezone(timedelta(hours=14))).isoformat()
        past = {"dispatchAfter": ago}
        check(not ana_status.dispatch_deferred(past, now), f"ana_status reads {ago} (an hour ago) as future")
        check(not autopilot_core.dispatch_deferred(past, now), f"the daemon reads {ago} (an hour ago) as future")
        ahead = (now.astimezone() + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-12))).isoformat()
        check(ana_status.dispatch_deferred({"dispatchAfter": ahead}, now), f"ana_status reads {ahead} as past")
        check(ana_status.dispatch_deferred({"dispatchAfter": ahead}, now.astimezone()), "an aware now broke ana_status")

        bad = subprocess.run(
            [sys.executable, str(BIN), "issue", "defer", "0001", "--after", "next tuesday",
             "--reason", "test", "--dir", str(root)],
            capture_output=True, text=True, timeout=20, env=env,
        )
        check(bad.returncode != 0 and "invalid --after" in bad.stderr, f"defer accepted an unreadable --after: {bad}")


def test_worker_items_deferred_by_dispatch_after() -> None:
    """A ready worker item whose `dispatchAfter` is still ahead is deferred, not dispatchable: the daemon skips it
    until then. A past `dispatchAfter` is dispatchable again, and an unshipped dependency still wins."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        write_issue(issues, "0001", "deferred", {
            "title": "Waits for the Cursor limit", "state": "ready", "assignee": "worker",
            "dispatchAfter": "2026-12-11T09:00:00", "dispatchDeferReason": "Cursor limit resets 12/11",
        })
        write_issue(issues, "0002", "defer-passed", {
            "title": "Its deferral has passed", "state": "ready",
            "dispatchAfter": "2026-12-09T09:00:00",
        })
        write_issue(issues, "0003", "dep-and-deferred", {
            "title": "Held and deferred", "state": "ready", "assignee": "worker",
            "dependsOn": "0004", "dispatchAfter": "2026-12-11T09:00:00",
        })
        write_issue(issues, "0004", "dep", {"title": "Not yet reviewed", "state": "ready", "assignee": "reviewer"})

        res = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10", "--json")
        check(res.returncode == 0, f"issue status --json failed: {res.stderr}")
        worker = json.loads(res.stdout)["buckets"]["forWorker"]
        by_id = {item["id"]: item for item in worker["items"]}
        check({k: by_id[k]["status"] for k in by_id} == {"0001": "deferred", "0002": "dispatchable", "0003": "dependencyHeld"},
              f"worker statuses: {by_id}")
        check((worker["ready"], worker["dispatchable"], worker["dependencyHeld"], worker.get("deferred"))
              == (3, 1, 1, 1), f"worker counts: {worker}")
        check([item["id"] for item in worker["items"]] == ["0002", "0003", "0001"], f"worker order: {worker['items']}")
        check(by_id["0001"].get("dispatchAfter") == "2026-12-11T09:00:00"
              and by_id["0001"].get("reason") == "Cursor limit resets 12/11", f"deferred item: {by_id['0001']}")

        txt = run_cli("issue", "status", "--dir", str(root), "--today", "2026-12-10").stdout
        line = next((row for row in txt.splitlines() if "For the worker:" in row), "")
        check("3 ready: 1 dispatchable, 1 dependency-held, 1 deferred)" in line, f"worker line counts:\n{line}")
        check("0001 Waits for the Cursor limit (deferred until 2026-12-11T09:00:00)" in line, f"worker line deferral:\n{line}")


def main() -> None:
    test_precedence_buckets_inbox_and_text_cap()
    test_recent_ships_window_and_dates()
    test_dispatch_after_offset_agrees_with_daemon()
    test_worker_items_deferred_by_dispatch_after()
    if FAILURES:
        for msg in FAILURES:
            print(f"FAIL: {msg}", file=sys.stderr)
        sys.exit(1)
    print("ok: ana status")


if __name__ == "__main__":
    main()
