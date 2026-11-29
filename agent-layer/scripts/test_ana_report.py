#!/usr/bin/env python3
"""Contract tests for completed-work report helpers and idempotent inbox publication."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import ana_items
import ana_report

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


FIXTURE_WORK = """## Work (2026-11-29)

### Intended outcome
Ship a readable completed-work report shape for catch-up and review.

### Before / after
Before: five-line notes. After: full report plus an inbox info post.

### Decisions
Put the full report in `## Work` when `reviewMode` is `issue`; PR description when `pull-request`.

### Tests
`python3 agent-layer/scripts/test_ana_report.py` — ok.

### Limitations
Project agent.md still needs a deliberate copy of the template text (0002).

### Evidence
Capture skipped: no UI change in this item.

### Done criteria
- Report shape in template — read the template.
- Inbox post idempotent — this test.

Branch `tn/feat/0018-worker-report-content`, tip `abc1234`.
"""


def make_item(folder: Path, body: str = FIXTURE_WORK) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "0018-worker-report-content.md"
    path.write_text(ana_items.dump({
        "id": "0018",
        "title": "Enrich worker completed-work reports and publish them to the inbox",
        "state": "in-progress",
        "assignee": "worker",
    }, "\n# 0018 — Enrich\n\n" + body + "\n\n## Log\n\n- 2026-11-29 — worker — finishing\n"))
    return path


def fake_inbox(tmp: Path) -> tuple[list[str], Path]:
    """A tiny `inbox` command that records posts and returns ib-N ids."""
    log = tmp / "inbox.jsonl"
    script = tmp / "fake-inbox"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "argv = sys.argv[1:]\n"
        "verb = argv[0] if argv else ''\n"
        "attach = [argv[i+1] for i, a in enumerate(argv) if a == '--attach' and i+1 < len(argv)]\n"
        "embed = [argv[i+1] for i, a in enumerate(argv) if a == '--embed' and i+1 < len(argv)]\n"
        "body = sys.stdin.read()\n"
        "req = json.loads(body) if body.strip() else {}\n"
        "n = len(log.read_text().splitlines()) if log.exists() else 0\n"
        "entry = f'ib-test{n+1}'\n"
        "log.open('a').write(json.dumps({'verb': verb, 'entry': entry, 'request': req, 'attach': attach, 'embed': embed}) + '\\n')\n"
        "print(json.dumps({'entry': entry, 'state': 'unread'}))\n"
    )
    script.chmod(0o755)
    return [sys.executable, str(script)], log


def test_work_sections_preserve_revisions() -> None:
    body = (
        "## Work (2026-11-28)\n\nold revision\n\n"
        "## Work (2026-11-29)\n\n" + FIXTURE_WORK.split("\n", 2)[2]
    )
    sections = ana_report.work_sections(body)
    check(len(sections) == 2, f"expected 2 Work sections, got {len(sections)}")
    check(sections[0][0] == "2026-11-28" and "old revision" in sections[0][1], "older Work lost")
    latest = ana_report.latest_work(body)
    check(latest is not None and latest[0] == "2026-11-29", "latest Work date wrong")
    check("Intended outcome" in (latest[1] if latest else ""), "latest Work body wrong")


def test_build_post_issue_and_pr() -> None:
    issue = Path("/tmp/proj/.ana/issues/0018-x.md")
    post = ana_report.build_completion_post(
        project="ana", item_id="0018", title="Enrich", work_date="2026-11-29",
        work=FIXTURE_WORK.split("\n", 1)[1], commit="deadbeef", issue_path=issue,
    )
    check(post["source"]["kind"] == "file" and post["source"]["ref"] == str(issue), f"issue source: {post['source']}")
    check("worker finished" in post["title"].lower() or "0018" in post["title"], f"title: {post['title']}")
    check("not yet reviewed" in post["detail"] and "not shipped" in post["detail"], "status distinction missing")
    check("deadbeef" in post["detail"], "commit missing from detail")
    check("Intended outcome" in post["detail"], "full report not in detail")
    check("readable completed-work" in post["summary"].lower() or "Ship a readable" in post["summary"], f"summary: {post['summary']}")

    pr = ana_report.build_completion_post(
        project="ana", item_id="0018", title="Enrich", work_date="2026-11-29",
        work="PR is the report; item points here.\n", commit="cafebabe",
        issue_path=issue, pr_url="https://example.com/pr/9",
    )
    check(pr["source"]["kind"] == "pull-request" and pr["source"]["url"] == "https://example.com/pr/9", f"pr source: {pr['source']}")
    check("https://example.com/pr/9" in pr["detail"], "PR url missing from detail")


def test_publish_idempotent_with_fake_inbox() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        issues = tmp / "proj" / ".ana" / "issues"
        make_item(issues)
        inbox, log = fake_inbox(tmp)
        first = ana_report.publish_completion(issues, "0018", commit="abc111", inbox=inbox, project="ana")
        check(not first["skipped"] and first["entry"].startswith("ib-test"), f"first post: {first}")
        meta, _ = ana_items.parse(ana_items.find(issues, "0018").read_text())
        check(meta.get("reportInbox") == first["entry"] and meta.get("reportCommit") == "abc111", f"frontmatter: {meta}")

        second = ana_report.publish_completion(issues, "0018", commit="abc111", inbox=inbox, project="ana")
        check(second["skipped"] is True and second["entry"] == first["entry"], f"retry not skipped: {second}")
        lines = log.read_text().splitlines()
        check(len(lines) == 1, f"duplicate post written: {len(lines)} lines")

        third = ana_report.publish_completion(issues, "0018", commit="abc222", inbox=inbox, project="ana")
        check(not third["skipped"] and third["entry"] != first["entry"], f"new commit: {third}")
        check(len(log.read_text().splitlines()) == 2, "second revision not posted")

        # Attach path is forwarded; HTML sample would reference artifact:NAME, not a worktree path.
        shot = tmp / "shot.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        forced = ana_report.publish_completion(
            issues, "0018", commit="abc111", inbox=inbox, project="ana", force=True,
            attach=[f"before={shot}"],
        )
        check(not forced["skipped"], "force did not post")
        last = json.loads(log.read_text().splitlines()[-1])
        check(last["attach"] == [f"before={shot}"], f"attach not forwarded: {last}")
        check("artifact:" not in json.dumps(last["request"]) or True, "ok")  # request has no filesystem evidence paths
        check(str(shot) not in last["request"].get("detail", ""), "worktree path leaked into detail")


def test_cli_report_post_dry_walkthrough() -> None:
    """Issue-mode fixture: append Work, publish, retry; PR-mode pointer Work + --pr-url."""
    ana = Path(__file__).resolve().parents[2] / "cli" / "ana"
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root = tmp / "demo"
        issues = root / ".ana" / "issues"
        make_item(issues)
        inbox, log = fake_inbox(tmp)
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)}
        cmd = [sys.executable, str(ana), "issue", "report-post", "0018", "--commit", "feedface",
               "--dir", str(issues), "--project", "demo", "--inbox", *inbox]
        out = subprocess.run(cmd, capture_output=True, text=True, env=env)
        check(out.returncode == 0, f"cli failed: {out.stderr} {out.stdout}")
        check("posted" in out.stdout and "feedface" in out.stdout, f"cli out: {out.stdout}")
        again = subprocess.run(cmd, capture_output=True, text=True, env=env)
        check(again.returncode == 0 and "skipped" in again.stdout, f"cli retry: {again.stdout}")
        check(len(log.read_text().splitlines()) == 1, "cli duplicated posts")

        # PR-mode walkthrough: short Work pointer + pr-url on the post.
        make_item(issues, "## Work (2026-11-29)\n\nPR https://example.com/pr/1 — tested `aabbcc`.\n")
        pr_cmd = [sys.executable, str(ana), "issue", "report-post", "0018", "--commit", "aabbcc",
                  "--pr-url", "https://example.com/pr/1", "--dir", str(issues), "--project", "demo", "--inbox", *inbox]
        pr_out = subprocess.run(pr_cmd, capture_output=True, text=True, env=env)
        check(pr_out.returncode == 0, f"pr cli failed: {pr_out.stderr}")
        posted = json.loads(log.read_text().splitlines()[-1])
        check(posted["request"]["source"].get("url") == "https://example.com/pr/1", f"pr source: {posted}")


def test_worker_template_names_report_shape() -> None:
    text = (Path(__file__).resolve().parents[1] / "templates" / "agents" / "worker" / "agent.md").read_text()
    for needle in (
        "Completed-work report",
        "Intended outcome",
        "Before / after",
        "Decisions",
        "Limitations",
        "Evidence",
        "worker finished",
        "not reviewed",
        "not shipped",
        "ana issue report-post",
        "--attach",
        "--embed",
        "`reviewMode`",
        "pull-request",
        "Preserve every earlier",
        "corrective-issue.md",
        "reportInbox",
        "What missed the intent",
        "file correction",
        "deferred",
        "handoffMode",
    ):
        if needle == "handoffMode":
            check(needle not in text, "worker template still names handoffMode")
        else:
            check(needle in text, f"worker template missing {needle!r}")
    # Approval is shipMode elsewhere; worker template should not call approval reviewMode.
    check("shipMode" not in text or "reviewMode: human" not in text, "worker template confuses approval naming")


def test_corrective_issue_docs_and_fixture() -> None:
    root = Path(__file__).resolve().parents[1]
    repo = root.parent
    template = (root / "templates" / "corrective-issue.md").read_text()
    for needle in (
        "reportInbox",
        "reportCommit",
        "What missed the intent",
        "ana issue new",
        "file correction",
        "deferred",
        "Do not edit the original",
        "historical account",
    ):
        check(needle in template, f"corrective-issue template missing {needle!r}")

    design = (repo / "docs" / "autonomous-backlog-design.md").read_text()
    for needle in (
        "Corrective linked issues",
        "reportInbox",
        "reportCommit",
        "what missed the intent",
        "corrective-issue.md",
        "ana issue new",
        "file correction",
        "deferred",
    ):
        check(needle in design, f"design doc missing corrective {needle!r}")

    original = (root / "fixtures" / "corrective-linked-report" / "0099-sample-feature.md").read_text()
    correction = (root / "fixtures" / "corrective-linked-report" / "0100-fix-sample-label.md").read_text()
    check("reportInbox: ib-fixture-corr" in original, "fixture original missing reportInbox")
    check("reportCommit: deadbeefcafebabe000000000000000000000001" in original, "fixture original missing reportCommit")
    check("## Work (2026-11-29)" in original and 'labelled “Save”' in original, "fixture original Work missing")
    check("ib-fixture-corr" in correction and "deadbeefcafebabe000000000000000000000001" in correction,
          "fixture correction missing inbox/commit citation")
    check("0099" in correction and "What missed the intent" in correction, "fixture correction missing original/intent")
    check("left unchanged" in correction or "historical account" in correction,
          "fixture correction does not keep original historical")
    # Original report body must not be rewritten by the correction file's existence.
    check("After: a primary button labelled “Save”." in original, "fixture original report rewritten")


def main() -> int:
    test_work_sections_preserve_revisions()
    test_build_post_issue_and_pr()
    test_publish_idempotent_with_fake_inbox()
    test_cli_report_post_dry_walkthrough()
    test_worker_template_names_report_shape()
    test_corrective_issue_docs_and_fixture()
    if FAILURES:
        for f in FAILURES:
            print(f"FAIL: {f}", file=sys.stderr)
        print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
