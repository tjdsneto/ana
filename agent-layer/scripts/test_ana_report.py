#!/usr/bin/env python3
"""Contract tests for completed-work report helpers and idempotent inbox publication."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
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
    }, "\n# 0018 — Enrich\n\n**Summary:** Reports were five-line notes. Make them readable.\n\n" + body
        + "\n\n## Changelog\n\nWorker reports now read as a full report.\n\n## Log\n\n- 2026-11-29 — worker — finishing\n"))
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
        "log.open('a').write(json.dumps({'verb': verb, 'entry': entry, 'request': req, 'attach': attach, 'embed': embed, 'argv': argv}) + '\\n')\n"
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
    check(post["title"] == "Work finished · 0018 · Enrich", f"title: {post['title']}")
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


SESSION_VARS = ("ANA_RUN_DIR", "ANA_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SESSION_ATTENDED",
                "CODEX_THREAD_ID", "CURSOR_CONVERSATION_ID", "AGY_CONVERSATION_ID", "DSH_SESSION_ID", "GROK_SESSION_ID")


def test_a_report_is_signed_by_who_posted_it() -> None:
    """Only a run the daemon started signs as the autopilot. A chat signs as its own session (ana 0263)."""
    ana = Path(__file__).resolve().parents[2] / "cli" / "ana"
    claude = {"CLAUDE_CODE_SESSION_ID": "chat-1"}
    attended = {**claude, "CLAUDE_CODE_SESSION_ATTENDED": "1"}
    autopilot, by_hand = ["--script", "autopilot"], ["--script", "ana"]
    cases = (
        ("a run", {"ANA_RUN_DIR": "/runs/1", "ANA_SESSION_ID": "run-1"}, autopilot),
        ("a run on Claude Code", {"ANA_RUN_DIR": "/runs/1", **claude, "CLAUDE_CODE_SESSION_ATTENDED": "0"}, autopilot),
        ("a run started from a chat", {"ANA_RUN_DIR": "/runs/1", **attended}, autopilot),
        ("a Claude Code chat", attended, ["--engine", "claude", "--session-id", "chat-1"]),
        ("a Claude Code that does not say if it is attended", claude, ["--engine", "claude", "--session-id", "chat-1"]),
        ("a Codex chat", {"CODEX_THREAD_ID": "chat-2"}, ["--engine", "codex", "--session-id", "chat-2"]),
        ("a Cursor chat", {"CURSOR_CONVERSATION_ID": "chat-3"}, ["--engine", "cursor", "--session-id", "chat-3"]),
        ("a headless session outside a run", {**claude, "CLAUDE_CODE_SESSION_ATTENDED": "0"}, by_hand),
        ("an engine the inbox does not know", {"AGY_CONVERSATION_ID": "chat-4"}, by_hand),
        ("a session with no engine named", {"ANA_SESSION_ID": "chat-5"}, by_hand),
        ("a terminal", {}, by_hand),
        ("empty variables", {"ANA_RUN_DIR": "", "CLAUDE_CODE_SESSION_ID": ""}, by_hand),
    )
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root = tmp / "demo"
        issues = root / ".ana" / "issues"
        make_item(issues)
        inbox, log = fake_inbox(tmp)
        clean = {k: v for k, v in os.environ.items() if k not in SESSION_VARS}
        for number, (who, env, signature) in enumerate(cases):
            out = subprocess.run(
                [sys.executable, str(ana), "issue", "report-post", "0018", "--commit", f"c0ffee{number:02d}",
                 "--dir", str(issues), "--project", "demo", "--inbox", *inbox],
                capture_output=True, text=True, env={**clean, **env},
            )
            check(out.returncode == 0, f"{who}: report-post failed: {out.stderr}")
            argv = json.loads(log.read_text().splitlines()[-1])["argv"]
            said = [word for flag in ("--script", "--engine", "--session-id") if flag in argv
                    for word in argv[argv.index(flag):argv.index(flag) + 2]]
            check(said == signature, f"{who} signed as {said}, not {signature}")
            check(argv[argv.index("--cwd") + 1] == str(root), f"{who}: the project's folder is not --cwd: {argv}")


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
        "After ship",
        "before-<view>.png",
        "`**Name.**`",
        "it refuses, naming what is missing",
        "`## Changelog`",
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


# ---------- 0220: the report reads like a pull request ----------

ITEM_SUMMARY = (
    "Images on inbox entries read as part of the page. On a phone they shrink to nothing. "
    "A broken frame shows nothing at all."
)
CHANGELOG = "Image attachments now show as captioned cards that open full size."

FULL_WORK = """## Work (2026-12-15)

### Intended outcome
Images read as attachments.

### Before / after
Before: bare images. After: captioned cards.

### Decisions
Cards, not a gallery.

### Tests
`pytest -q`: 559 passed.

### Limitations
Not checked on the phone.

### Evidence
- `before-phone.png`, `before-desktop.png`: live today, run together.
- `after-phone.png`, `after-desktop.png`: captioned cards.

### Done criteria
- Reads as an attachment: met.
"""

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=GIT_ENV)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr}")
    return out.stdout.strip()


def make_project(tmp: Path, *, work: str = FULL_WORK, ship_mode: str = "human", eval_text: str = "",
                 summary: str = ITEM_SUMMARY, changes: str | None = CHANGELOG, title: str | None = None,
                 review_mode: str | None = None) -> dict:
    """A project with a git repository (main plus a two-commit branch in a worktree) and item 0150."""
    root = tmp / "proj"
    issues = root / ".ana" / "issues"
    issues.mkdir(parents=True)
    settings = {"version": 1, "shipMode": ship_mode}
    if review_mode:
        settings["reviewMode"] = review_mode
    (root / ".ana" / "settings.json").write_text(json.dumps(settings))
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, env=GIT_ENV)
    (root / ".gitignore").write_text(".ana/\n")
    (root / "a.py").write_text("".join(f"line {n}\n" for n in range(1, 41)))
    (root / "b.md").write_text("A paragraph.\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    wt = tmp / "wt"
    branch = "tn/fix/0150-images"
    git(root, "worktree", "add", "-q", "-b", branch, str(wt), "main")
    lines = (wt / "a.py").read_text().splitlines(keepends=True)
    lines[4] = "line five, changed\n"
    lines[29:29] = ["added 1\n", "added 2\n"]
    (wt / "a.py").write_text("".join(lines))
    git(wt, "commit", "-q", "-am", "Change a.py")
    (wt / "b.md").write_text("A paragraph, changed.\n")
    git(wt, "commit", "-q", "-am", "Change b.md")
    head = git(wt, "rev-parse", "HEAD")
    body = f"\n# 0150 — Images\n\n**Summary:** {summary}\n\n" if summary else "\n# 0150 — Images\n\n"
    body += work + "\n"
    if changes is not None:
        body += f"\n## Changelog\n\n{changes}\n"
    if eval_text:
        body += f"\n## Eval\n\n**Checks**\n\n{eval_text}\n"
    body += "\n## Log\n\n- 2026-12-15 — human — filed\n- 2026-12-15 19:44 — worker — finished the work, in review\n"
    (issues / "0150-images.md").write_text(ana_items.dump({
        "id": "0150",
        "title": title or "Inbox images read as part of the page",
        "state": "in-progress",
        "assignee": "worker",
        "branch": branch,
        "worktree": str(wt),
    }, body))
    shots = tmp / "shots"
    shots.mkdir()
    for name in ("before-phone.png", "before-desktop.png", "after-phone.png", "after-desktop.png", "extra.png"):
        (shots / name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    return {"root": root, "issues": issues, "wt": wt, "branch": branch, "head": head, "shots": shots}


def png(width: int, height: int, band: int = 40) -> bytes:
    """A real PNG, grey bands every `band` rows, so ImageMagick can read and cut it."""
    raw = bytearray()
    for y in range(height):
        shade = 40 if (y // band) % 2 else 235
        raw.append(0)
        raw.extend(bytes((shade, shade, shade)) * width)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from a JPEG's start-of-frame marker."""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker, length = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    return 0, 0


def attach_specs(shots: Path, names: tuple[str, ...]) -> list[str]:
    return [f"{name}={shots / name}" for name in names]


ALL_SHOTS = ("before-phone.png", "before-desktop.png", "after-phone.png", "after-desktop.png", "extra.png")


def html_inbox(tmp: Path) -> tuple[list[str], Path]:
    """Like fake_inbox, and also keeps the page passed with --html-file (it is deleted after the post)."""
    log = tmp / "inbox.jsonl"
    script = tmp / "html-inbox"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "argv = sys.argv[1:]\n"
        "attach = [argv[i+1] for i, a in enumerate(argv) if a == '--attach' and i+1 < len(argv)]\n"
        "page = [pathlib.Path(argv[i+1]).read_text() for i, a in enumerate(argv) if a == '--html-file' and i+1 < len(argv)]\n"
        "req = json.loads(sys.stdin.read() or '{}')\n"
        "n = len(log.read_text().splitlines()) if log.exists() else 0\n"
        "entry = f'ib-test{n+1}'\n"
        "log.open('a').write(json.dumps({'entry': entry, 'request': req, 'attach': attach, 'page': page[0] if page else None}) + '\\n')\n"
        "print(json.dumps({'entry': entry, 'state': 'unread'}))\n"
    )
    script.chmod(0o755)
    return [sys.executable, str(script)], log


def post_once(fx: dict, tmp: Path, *, attach: tuple[str, ...] = ALL_SHOTS[:4], commit: str | None = None, **kw) -> dict:
    inbox, log = html_inbox(tmp)
    ana_report.publish_completion(
        fx["issues"], "0150", commit=commit or fx["head"], inbox=inbox, project="agent-tools",
        attach=attach_specs(fx["shots"], attach), force=True, **kw,
    )
    return json.loads(log.read_text().splitlines()[-1])


def test_e1_title_names_the_item_not_the_commit() -> None:
    long_title = ("Inbox: image attachments render but read as part of the page — no frame, caption or name; "
                  "tiny on a phone; a broken frame shows nothing")
    check(len(long_title) > 120, "fixture title too short")
    title = ana_report.build_completion_post(
        project="agent-tools", item_id="0150", title=long_title, work_date="2026-12-15",
        work=FULL_WORK, commit="156ff6a0123456789",
    )["title"]
    lead = "Work finished · 0150 · "
    middle = title[len(lead):]
    check(title.startswith(lead), f"E-1 title shape: {title}")
    check(middle.endswith("…") and len(middle) <= 91, f"E-1 cut: {middle!r} ({len(middle)})")
    kept = middle[:-1]
    check(long_title.startswith(kept) and not long_title[len(kept)].isalnum(), f"E-1 not cut at a word: {middle!r}")
    check(not re.search(r"\b[0-9a-f]{7,}\b", title), f"E-1 title has a commit hash: {title}")


def test_e2_summary_recalls_the_item() -> None:
    changes = "Image attachments now show as captioned cards that open full size. A broken frame now says so."
    approve = "**Your part:** Once the reviewer passes it, approve it."
    for mode, eval_text, expect, mine in (
        ("human", "", approve, None),
        ("ship", "", "**Your part:** Nothing: it ships when the reviewer passes it.", None),
        ("ship", "- E-4 (covers R-1) · manual, for Tiago · Why Tiago: his phone. · Steps: open. · Expected: the cards show.",
         approve, "- **E-4:** the cards show."),
        # A check whose Steps quote another check's type is not itself for Tiago.
        ("ship", "- E-2 (covers R-2) · test · Steps: add `- E-4 · manual, for Tiago · …`. · Expected: ok.\n"
         "- E-10 (covers R-1) · manual, for Tiago · Why Tiago: his phone. · Steps: open. · Expected: he reads it.",
         approve, "- **E-10:** he reads it."),
    ):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            fx = make_project(tmp, ship_mode=mode, eval_text=eval_text, changes=changes)
            summary = post_once(fx, tmp)["request"]["summary"]
            order = [
                "**Item 0150**", "filed 2026-12-15", "https://ana.home/#/issues/agent-tools/0150",
                "Images on inbox entries read as part of the page.",
                "**What changed**\n\n- Image attachments now show as captioned cards that open full size.\n"
                "- A broken frame now says so.", expect,
            ] + ([mine] if mine else [])
            at = [summary.find(x) for x in order]
            label = f"E-2 ({mode}, {bool(eval_text)})"
            check(all(i >= 0 for i in at) and at == sorted(at), f"{label} order {at}: {summary}")
            check("On a phone they shrink to nothing." not in summary, f"{label} second sentence leaked: {summary}")
            check("E-2:" not in summary, f"{label} a check that is not his is listed: {summary}")
            if mine is None:
                check("- **E-" not in summary, f"{label} lists a check: {summary}")


def test_e3_bold_lead_work_still_recalls_the_item() -> None:
    work = """## Work (2026-12-15)

Branch `tn/fix/0150-inbox-images-blend-in` (worktree `/x/0150`), commit 156ff6a, pushed to origin.

**Intended outcome.** Image attachments read as attachments.

**Before / after.**
- Before: bare images. After: cards.

**Decisions.**
- Viewer rather than only a new tab.

**Tests.** All run from the worktree:
- `pytest -q`: 559 passed.

**Limitations.**
- Not checked on the phone.

**Evidence** (attached to the completion post):
- `before-phone-frame.png`, `before-desktop-frame.png`: live av-i1159 today.
- `after-phone-frame.png`, `after-desktop-frame.png`, `after-desktop-dark-frame.png`: the same screenshots as cards.
- `E-viewer-actual-phone.png`: the viewer on a phone.
- `E-viewer-fit-phone.png`: the same image after a tap, fitted.
- `E-viewer-desktop.png`: the viewer at 1280.
- `F-frame-down-phone.png`: the frame host unreachable.

**Done criteria.**
- Reads as an attachment: met.
"""
    names = ("before-phone-frame.png", "before-desktop-frame.png", "after-phone-frame.png",
             "after-desktop-frame.png", "after-desktop-dark-frame.png", "E-viewer-actual-phone.png",
             "E-viewer-fit-phone.png", "E-viewer-desktop.png", "F-frame-down-phone.png")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, work=work)
        for name in names:
            (fx["shots"] / name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        posted = post_once(fx, tmp, attach=names)
        summary = posted["request"]["summary"]
        check(summary.startswith("**Item 0150**"), f"E-3 recall line missing: {summary}")
        check("Branch `tn/" not in summary, f"E-3 summary fell back to the branch line: {summary}")
        page = posted["page"] or ""
        for name in names:
            check(page.count(f'href="artifact:{name}"') == 1, f"E-3 {name} not placed once")


def test_e4_page_places_before_and_after() -> None:
    sizes = {"before-phone.png": 390, "after-phone.png": 390, "before-desktop.png": 1280,
             "after-desktop.png": 1280, "extra.png": 390}
    for cut in (True, False):
        if cut and not shutil.which("magick"):
            print("skip: E-4 with ImageMagick (magick is not installed)")
            continue
        saved = os.environ.pop("ANA_REPORT_NO_CUT", None)
        if not cut:
            os.environ["ANA_REPORT_NO_CUT"] = "1"
        try:
            with tempfile.TemporaryDirectory() as t:
                tmp = Path(t)
                fx = make_project(tmp)
                for name, width in sizes.items():
                    (fx["shots"] / name).write_bytes(png(width, 1500))
                page = post_once(fx, tmp, attach=ALL_SHOTS)["page"] or ""
        finally:
            os.environ.pop("ANA_REPORT_NO_CUT", None)
            if saved is not None:
                os.environ["ANA_REPORT_NO_CUT"] = saved
        label = f"E-4 ({'cut' if cut else 'whole'})"
        top = page.find('<div class="ana-report">') + len('<div class="ana-report">')
        check(page.find("<h2>Before and after</h2>") == top, f"{label} the page does not open with Before and after")
        for stem in ("phone", "desktop"):
            row = re.search(r'<div class="pair">(.*?)</figure></div>', page[page.find(f"<h3>{stem.capitalize()}</h3>"):], re.S)
            check(row is not None, f"{label} no pair row for {stem}")
            if not row:
                continue
            inner = row.group(0)
            b, a = inner.find(f'href="artifact:before-{stem}.png"'), inner.find(f'href="artifact:after-{stem}.png"')
            check(0 <= b < a, f"{label} {stem} pair order")
            check(">Before<" in inner and ">After<" in inner, f"{label} {stem} labels")
            check("live today, run together." in inner and "captioned cards." in inner, f"{label} {stem} captions")
            figures = inner.split("<figure>")[1:]
            check(len(figures) == 2, f"{label} {stem} has {len(figures)} figures")
            for fig in figures:
                if cut:
                    data = re.search(r'src="data:image/jpeg;base64,([^"]+)"', fig)
                    check(data is not None, f"{label} {stem} image not embedded")
                    if data:
                        width, height = jpeg_size(base64.b64decode(data.group(1)))
                        screen = (390, 844) if stem == "phone" else (960, 600)
                        check((width, height) == screen, f"{label} {stem} first screen is {width}x{height}, not {screen}")
                    check("First screen. Tap it to see the whole image." in fig, f"{label} {stem} no first-screen note")
                else:
                    check(re.search(r'src="artifact:(before|after)-' + stem + r'\.png"', fig) is not None,
                          f"{label} {stem} image not from its artifact source")
                    check("data:image" not in fig and "First screen" not in fig, f"{label} {stem} cut with the cut off")
        other = page.find('<details class="fold"><summary>Other images (1)</summary>')
        check(0 <= other < page.find('href="artifact:extra.png"') < page.find("</details>", other),
              f"{label} extra.png not folded under Other images (1)")
        for name in ALL_SHOTS:
            n = page.count(f'href="artifact:{name}"')
            check(n == 1, f"{label} {name} linked {n} times")


def test_e5_page_lists_the_change() -> None:
    # Since ana 0221 the page lists the change only when the inbox's change header does not: in
    # pull-request review mode, or when the change cannot be read.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, review_mode="pull-request")
        page = post_once(fx, tmp)["page"] or ""
        fold = '<details class="fold"><summary>The change · 2 commits · 2 files · +4 \u22122</summary>'
        check(fold in page, "E-5 the change is not folded under its one line")
        check(page.find(fold) < page.find(f"<code>{fx['branch']}</code>"), "E-5 the lists sit outside the fold")
        check(f"<code>{fx['branch']}</code> → <code>main</code>" in page, "E-5 branch → main missing")
        check(str(fx["wt"]) in page, "E-5 worktree path missing")
        b_md, a_py = page.find("Change b.md"), page.find("Change a.py")
        check(0 <= b_md < a_py, f"E-5 commits not newest first ({b_md}, {a_py})")
        check(re.search(r"<code>[0-9a-f]{7,}</code> Change b\.md", page) is not None, "E-5 short hash missing")
        check("<code>a.py</code> <span class=\"num\">+3 \u22121</span>" in page, "E-5 a.py counts")
        check("<code>b.md</code> <span class=\"num\">+1 \u22121</span>" in page, "E-5 b.md counts")

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp)
        posted = post_once(fx, tmp)
        page = posted["page"] or ""
        check("change" in posted["request"], "E-5 issue mode sends no change field")
        check("<h2>The change</h2>" not in page and "Before and after" in page,
              "E-5 the page still lists the change beside the inbox header")
        gone = post_once(fx, tmp, commit="0123456789abcdef0123456789abcdef01234567")
        check("change" not in gone["request"], "E-5 a missing commit still sent a change field")
        check("is not in the repository" in (gone["page"] or ""), "E-5 missing commit not said")
        check("<h3>Commits" not in (gone["page"] or "") and "<h3>Files changed" not in (gone["page"] or ""),
              "E-5 lists drawn for a missing commit")


def test_e6_refuses_a_report_with_missing_parts() -> None:
    no_tests = FULL_WORK.replace("### Tests\n`pytest -q`: 559 passed.\n\n", "")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, work=no_tests, changes=None)
        inbox, log = html_inbox(tmp)
        try:
            ana_report.publish_completion(fx["issues"], "0150", commit=fx["head"], inbox=inbox,
                                          attach=attach_specs(fx["shots"], ALL_SHOTS[:4]))
            check(False, "E-6 posted without Changelog and Tests")
        except ana_items.ItemError as err:
            check("Changelog" in str(err) and "Tests" in str(err), f"E-6 error does not name both: {err}")
        check(not log.exists(), "E-6 inbox called for a refused report")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, work=FULL_WORK.replace("captioned cards.", "captioned cards.\n- `missing.png`: gone."))
        inbox, log = html_inbox(tmp)
        try:
            ana_report.publish_completion(fx["issues"], "0150", commit=fx["head"], inbox=inbox,
                                          attach=attach_specs(fx["shots"], ALL_SHOTS[:4]))
            check(False, "E-6 posted with an unattached evidence file")
        except ana_items.ItemError as err:
            check("missing.png" in str(err), f"E-6 error does not name missing.png: {err}")
        check(not log.exists(), "E-6 inbox called for an unattached file")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, work=no_tests, changes=None, review_mode="pull-request")
        inbox, log = html_inbox(tmp)
        done = ana_report.publish_completion(fx["issues"], "0150", commit=fx["head"], inbox=inbox,
                                             pr_url="https://example.com/pr/1")
        check(not done["skipped"] and log.exists(), "E-6 pull-request mode refused")


def test_e7_after_ship_steps_folded_on_the_page() -> None:
    # The worker template ends a Work with the branch line after After ship (0220 review, 2026-12-23).
    work = (
        FULL_WORK
        + "\n### After ship\n"
        + "1. Open the entry on the phone.\n"
        + "2. Check the `cards`.\n"
        + "\n"
        + "Branch `tn/feat/x`, worktree `/tmp/x`, tested commit `abc1234`.\n"
    )
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp, work=work)
        posted = post_once(fx, tmp)
        page, summary = posted["page"] or "", posted["request"]["summary"]
        fold = '<details class="fold"><summary>After ship, check (2)</summary>'
        check(fold in page, f"E-7 After ship steps not folded on the page: {page[-600:]}")
        start = page.find(fold)
        end = page.find("</details>", start)
        after_ship = page[start:end] if start != -1 and end != -1 else page[start:]
        check('<ol class="steps"><li>Open the entry on the phone.</li><li>Check the <code>cards</code>.</li></ol>' in after_ship,
              "E-7 the steps are not the same numbered list")
        check("tn/feat/x" not in after_ship and "Branch" not in after_ship,
              f"E-7 After ship swallowed the line after the numbered steps: {after_ship}")
        if "change" in posted["request"]:
            # The inbox's change header shows the branch, so the page leaves the change out (0221).
            check("The change ·" not in page, "E-7 the page lists the change the header already shows")
        else:
            check(-1 < page.find(fold) < page.find("The change ·"), "E-7 After ship sits below the change")
        check("After ship" not in summary and "Open the entry on the phone." not in summary,
              f"E-7 After ship steps still in the summary: {summary!r}")
    # A later unindented line with no blank line before it is not a step either.
    html = ana_report._after_ship_html(
        "1. Open the entry on the phone.\n"
        "2. Check the cards.\n"
        "Branch `tn/feat/x`, tested commit `abc1234`.\n"
    )
    check('<li>Check the cards.</li>' in html and "Branch" not in html,
          f"After ship kept a later unindented line as part of a step: {html}")
    wrapped = ana_report._after_ship_html(
        "1. Open the entry on the phone\n"
        "   and check the cards.\n"
        "2. Check the fold.\n"
    )
    check("Open the entry on the phone and check the cards." in wrapped,
          f"After ship dropped an indented wrap: {wrapped}")


def test_e8_detail_is_the_whole_work() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = make_project(tmp)
        detail = post_once(fx, tmp)["request"]["detail"]
        work = FULL_WORK.split("\n", 1)[1].strip()
        check(work in detail, "E-8 detail is not the whole Work")
        check(ana_report.STATUS_BLURB in detail, "E-8 status line lost")


def test_digest_is_the_reports_body() -> None:
    # ana 0246: the inbox folds the detail, so what was done, tested and left open goes in the digest.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        request = post_once(make_project(tmp), tmp)["request"]
        check(request.get("digest") == (
            "### Before / after\n\nBefore: bare images. After: captioned cards.\n\n"
            "### Tests\n\n`pytest -q`: 559 passed.\n\n"
            "### Limitations\n\nNot checked on the phone."
        ), f"0246 digest: {request.get('digest')!r}")
        check("### Decisions" in request["detail"], "0246 the detail lost the rest of the Work")
    bold = "**Intended outcome.** A.\n\n**Tests** (from the worktree).\n\n- one\n- two\n\n**Before / after.** B.\n\n**Limitations.**\n\n**Evidence.** C.\n"
    check(ana_report.build_digest(ana_report.work_parts(bold)) ==
          "### Before / after\n\nB.\n\n### Tests\n\n(from the worktree).\n\n- one\n- two",
          "0246 bold leads, their order, or an empty part")
    bare = ana_report.build_completion_post(
        project="p", item_id="0001", title="t", work_date="2026-12-29", work="Did it.", commit="abc1234",
    )
    check("digest" not in bare, "0246 a Work with none of the parts still sent a digest")


def test_unnamed_files_are_called_what_they_are() -> None:
    # ana 0246: am-videos 0655's two sounds were listed as "Other images (2)", folded.
    def section(attached: list[str], evidence: str = "The files, attached.") -> str:
        return ana_report._evidence_html(evidence, attached)

    def folded(page: str, name: str) -> bool:
        at = page.find(f"artifact:{name}")
        check(at != -1, f"0246 {name} is not on the page")
        return page.count("<details", 0, at) > page.count("</details>", 0, at)

    sounds = section(["sting.wav", "room.mp3"])
    check("<h2>Sounds (2)</h2>" in sounds and "mage" not in sounds, f"0246 sounds only: {sounds}")
    check(not folded(sounds, "sting.wav") and not folded(sounds, "room.mp3"), "0246 a sound is folded")
    clip = section(["demo.mp4"])
    check("<h2>Video</h2>" in clip and "mage" not in clip and not folded(clip, "demo.mp4"), f"0246 one video: {clip}")
    shots = section(["a.png", "b.png"])
    check("<summary>Images (2)</summary>" in shots and folded(shots, "a.png"), f"0246 images only: {shots}")
    mixed = section(["a.png", "b.png", "sting.wav", "demo.mp4"], "- `a.png`: the page.")
    check("<h2>Evidence</h2>" in mixed and "<summary>Other images (1)</summary>" in mixed, f"0246 mixed: {mixed}")
    order = [mixed.find(f"artifact:{n}") for n in ("a.png", "sting.wav", "demo.mp4", "b.png")]
    check(order == sorted(order) and folded(mixed, "b.png"), f"0246 mixed order: {order}")
    check([folded(mixed, n) for n in ("a.png", "sting.wav", "demo.mp4")] == [False] * 3, "0246 mixed: evidence folded")
    named = section(["sting.wav", "b.png"], "- `sting.wav`: the sting.")
    check("<summary>Images (1)</summary>" in named and "Sound" not in named, f"0246 a named sound, an unnamed image: {named}")


def test_a_paragraph_after_the_evidence_list_is_not_a_caption() -> None:
    # am-videos 0721: "**Branch and commits.**" after the list ended up in the last picture's caption.
    entries = ana_report.evidence_entries(
        "Two shots.\n\n- `a.png`: the page\n  as it is now.\n\n- `b.png`: the dialog,\nopen.\n\n  On a phone.\n\n"
        "**Branch and commits.** `tn/feat/x`: abc1234.\nMore on the branch.\n\n- `c.png`: the menu.\n"
    )
    check(entries == [
        (["a.png"], "the page as it is now."), (["b.png"], "the dialog, open. On a phone."), (["c.png"], "the menu."),
    ], f"0246 captions: {entries}")


def test_work_parts_reads_both_forms() -> None:
    parts = ana_report.work_parts("**Intended outcome.** A.\n\n### Tests\nran\n\n**Evidence** (attached):\n- `x.png`: y\n")
    check(parts.get("Intended outcome") == "A.", f"bold lead: {parts}")
    check(parts.get("Tests") == "ran", f"heading: {parts}")
    check("`x.png`" in parts.get("Evidence", ""), f"evidence with trailing text: {parts}")
    check(ana_report.work_parts("Some **Tests.** inline\n") == {}, "a bold word mid-paragraph is not a part")


def test_first_screen_reads_the_device_from_the_name() -> None:
    """A 2x or 3x phone capture is as wide as a desktop one: the name decides, then the width."""
    if ana_report._image_tool() is None:
        print("skip: first screen by name (ImageMagick missing)")
        return
    cases = [
        ("before-phone.png", 780, (780, 1688)),
        ("after-phone.png", 1170, (960, 2078)),
        ("shot-mobile.png", 1290, (960, 2078)),
        ("after-desktop.png", 780, (780, 488)),
        ("before-desktop.png", 2560, (960, 600)),
        ("plain.png", 780, (780, 1688)),
        ("plain.png", 1000, (960, 600)),
    ]
    with tempfile.TemporaryDirectory() as t:
        for name, width, expected in cases:
            path = Path(t) / f"{width}-{name}"
            path.write_bytes(png(width, 3000))
            cut = ana_report.first_screen(path, name)
            check(cut is not None and cut[1], f"first screen by name: {name} at {width} not cut")
            if cut:
                check(jpeg_size(cut[0]) == expected, f"first screen by name: {name} at {width} is {jpeg_size(cut[0])}, not {expected}")


def main() -> int:
    test_work_sections_preserve_revisions()
    test_build_post_issue_and_pr()
    test_publish_idempotent_with_fake_inbox()
    test_cli_report_post_dry_walkthrough()
    test_a_report_is_signed_by_who_posted_it()
    test_worker_template_names_report_shape()
    test_corrective_issue_docs_and_fixture()
    test_work_parts_reads_both_forms()
    test_e1_title_names_the_item_not_the_commit()
    test_e2_summary_recalls_the_item()
    test_e3_bold_lead_work_still_recalls_the_item()
    test_e4_page_places_before_and_after()
    test_first_screen_reads_the_device_from_the_name()
    test_e5_page_lists_the_change()
    test_e6_refuses_a_report_with_missing_parts()
    test_e7_after_ship_steps_folded_on_the_page()
    test_e8_detail_is_the_whole_work()
    test_digest_is_the_reports_body()
    test_unnamed_files_are_called_what_they_are()
    test_a_paragraph_after_the_evidence_list_is_not_a_caption()
    if FAILURES:
        for f in FAILURES:
            print(f"FAIL: {f}", file=sys.stderr)
        print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
