#!/usr/bin/env python3
"""Contract tests for .ana/issues item files and the issue migration."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "autopilot"))
import ana_items
import ana_progress
import ana_rules
import ana_status
import harnesses

MIGRATE = SCRIPTS / "migrate-issues"
MIGRATE_SHIP_MODE = SCRIPTS / "migrate-ship-mode"
BIN = SCRIPTS.parent / "bin"


def _load_migrate_ship_mode():
    # The script has no .py suffix; load by path without load_module (gone on 3.15).
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("migrate_ship_mode", str(MIGRATE_SHIP_MODE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


# `ana issue new` asks the agent registry about the session it runs in (0119). These tests run inside real
# sessions, so an `agt` that always fails comes first on PATH: no test reads or writes Tiago's registry.
# A test that needs a registry puts its own fake `agt` ahead of this one.
_NO_AGT = Path(tempfile.mkdtemp(prefix="ana-test-no-agt-"))
(_NO_AGT / "agt").write_text("#!/bin/sh\nexit 1\n")
(_NO_AGT / "agt").chmod(0o755)
os.environ["PATH"] = f"{_NO_AGT}{os.pathsep}{os.environ.get('PATH', '')}"
# For the same reason no test inherits the session it runs in: an item filed here would be stamped with it.
# A test that needs a session sets one in its own environment.
for _name in ("CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
              *(e["session_env"] for e in harnesses.engines().values() if e.get("session_env"))):
    os.environ.pop(_name, None)


def _fake_agt(folder: Path, topics: dict | None, log: Path) -> Path:
    """An `agt` that logs every call to `log` and answers `registry topics` with `topics` (None: it fails)."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "agt"
    answer = "None" if topics is None else repr(json.dumps(topics))
    script.write_text(f"""#!{sys.executable}
import json, sys
with open({str(log)!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
answer = {answer}
if sys.argv[1:3] == ["registry", "topics"]:
    if answer is None:
        sys.exit(1)
    print(answer)
""")
    script.chmod(0o755)
    return folder


def test_origin_stamp() -> None:
    """`ana issue new` records the session and intent an item was born in, and tells the session (0119)."""
    session_vars = ["CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
                    *(e["session_env"] for e in harnesses.engines().values() if e.get("session_env"))]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        root = tmp / "proj"
        (root / ".ana" / "issues").mkdir(parents=True)
        log = tmp / "agt.log"
        topics = {"session_id": "s-123", "intent": {"id": "tp-abcd", "title": "Plan the direction layer"},
                  "topic": None,
                  "topics": [{"id": "tp-abcd", "title": "Plan the direction layer", "parent": None, "status": "open",
                              "notes": [{"kind": "discussed", "text": "Talked about names"},
                                        {"kind": "decided", "text": "Milestones are files"},
                                        {"kind": "decided", "text": "No maintenance share"}]}]}
        fake = _fake_agt(tmp / "fake", topics, log)
        base = {k: v for k, v in os.environ.items() if k not in (*session_vars, "ANA_RUN_DIR", "ANA_AGENT")}
        base["PATH"] = f"{fake}{os.pathsep}{base['PATH']}"

        def new(slug: str, env: dict):
            out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "new", slug, f"Title {slug}", "--dir", str(root)],
                                 capture_output=True, text=True, env=env)
            check(out.returncode == 0, f"issue new {slug} failed: {out}")
            path = Path(out.stdout.strip())
            return ana_items.read(path), path.read_text()

        # In a Claude Code session: the session and its intent, a Found via line, and a note on the session.
        meta, text = new("in-session", {**base, "CLAUDE_CODE_SESSION_ID": "s-123"})
        check(meta.get("filedBy") == "claude:s-123", f"session not stamped: {meta}")
        check(meta.get("filedIntent") == "tp-abcd", f"intent not stamped: {meta}")
        found = next((line for line in text.splitlines() if line.startswith("**Found via:**")), "")
        check("Plan the direction layer" in found and "Milestones are files" in found and "No maintenance share" in found
              and "Talked about names" not in found, f"Found via line wrong: {found!r}")
        check(ana_items.invalid_reason(meta) is None, f"stamped item invalid: {ana_items.invalid_reason(meta)}")
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        notes = [c for c in calls if c[:2] == ["registry", "note"]]
        check(len(notes) == 1 and notes[0][2] == "done" and meta["id"] in notes[0][3] and "Title in-session" in notes[0][3]
              and "proj" in notes[0][3] and "s-123" in notes[0], f"session not told: {notes}")

        # Inside an autopilot run: the run, not the engine's session; the session is not told.
        log.write_text("")
        meta, text = new("in-run", {**base, "CLAUDE_CODE_SESSION_ID": "s-run",
                                    "ANA_RUN_DIR": str(tmp / "runs" / "20261213-0101-worker")})
        check(meta.get("filedBy") == "run:20261213-0101-worker" and "filedIntent" not in meta, f"run not stamped: {meta}")
        check("20261213-0101-worker" in text and "**Found via:**" in text, f"run Found via missing: {text}")
        check(not log.read_text(), f"a run asked or told the registry: {log.read_text()}")

        # No session at all: no stamp, no registry call.
        meta, text = new("no-session", base)
        check("filedBy" not in meta and "filedIntent" not in meta and "**Found via:**" not in text, f"stamped with no session: {meta}")
        check(not log.read_text(), f"no session still called the registry: {log.read_text()}")

        # The registry fails (or `agt` is missing): the session is still known, the intent is not, no error.
        failing = _fake_agt(tmp / "failing", None, log)
        meta, text = new("registry-down", {**base, "PATH": f"{failing}{os.pathsep}{base['PATH']}", "CODEX_THREAD_ID": "t-9"})
        check(meta.get("filedBy") == "codex:t-9" and "filedIntent" not in meta, f"registry failure stamp wrong: {meta}")

        # An eval-shaped skeleton keeps its sections, with Found via under the Summary.
        (root / ".ana" / "agents" / "issue-writer").mkdir(parents=True)
        (root / ".ana" / "agents" / "issue-writer" / "agent.md").write_text("---\nname: issue-writer\nenabled: true\n---\n")
        meta, text = new("new-shape", {**base, "CLAUDE_CODE_SESSION_ID": "s-123"})
        check(re.search(r"\*\*Summary:\*\* \n\n\*\*Found via:\*\*.+\n\n## Why", text), f"Found via not under the Summary: {text}")

        listed = subprocess.run([sys.executable, str(BIN / "ana"), "issues", "--dir", str(root)], capture_output=True, text=True, env=base)
        check(listed.returncode == 0 and listed.stdout.count("Title ") == 5, f"ana issues broke on stamped items: {listed}")

    # With a topic open, its decisions and the intent's are both kept, latest three, oldest first.
    import ana_origin
    nested = {"intent": {"id": "tp-i", "title": "Intent"}, "topic": {"id": "tp-t", "title": "Build"},
              "topics": [{"id": "tp-i", "notes": [{"kind": "decided", "text": "first.", "at": "2026-12-13T10:00:00+00:00"},
                                                  {"kind": "decided", "text": "second", "at": "2026-12-13T11:00:00+00:00"}]},
                         {"id": "tp-t", "notes": [{"kind": "decided", "text": "third", "at": "2026-12-13T12:00:00+00:00"},
                                                  {"kind": "decided", "text": "fourth", "at": "2026-12-13T13:00:00+00:00"}]},
                         {"id": "tp-other", "notes": [{"kind": "decided", "text": "elsewhere", "at": "2026-12-13T14:00:00+00:00"}]}]}
    fake_run = lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(nested), "")  # noqa: E731
    context = ana_origin.registry_context("claude", "s", fake_run)
    check(context and context["decided"] == ["second", "third", "fourth"], f"topic and intent decisions not merged: {context}")


def test_ship_mode() -> None:
    check(ana_items.effective_ship_mode(None, None) == "human", "a missing mode was not human")
    check(ana_items.effective_ship_mode("", "ship") == "human", "an item saying ship skipped a human project")
    check(ana_items.effective_ship_mode("human", "ship") == "human", "an item saying ship skipped human")
    check(ana_items.effective_ship_mode("SHIP", None) == "human", "a capitalised ship was accepted")
    check(ana_items.effective_ship_mode("ship", None) == "ship", "a ship project with no item override was human")
    check(ana_items.effective_ship_mode("ship", "ship") == "ship", "a ship item under a ship project was human")
    check(ana_items.effective_ship_mode(" ship ", "other") == "ship", "a padded ship, or an unknown item value, was human")
    check(ana_items.effective_ship_mode("ship", "human") == "human", "an item could not require Tiago under a ship project")
    check(ana_items.effective_ship_mode("ship", " human ") == "human", "a padded human override was ignored")


def test_review_mode() -> None:
    mode, problem = ana_items.effective_review_mode, ana_items.review_mode_problem
    check(mode(None) == "issue" and problem(None) is None, "a missing reviewMode was not a quiet issue")
    check(mode("issue") == "issue" and problem("issue") is None, "issue was not accepted")
    check(mode("pull-request") == "pull-request" and problem("pull-request") is None, "pull-request was not accepted")
    check(mode(" pull-request ") == "pull-request", "a padded pull-request was not accepted")
    for bad in ("Pull-Request", "pr", "pull_request", "github", "ship", "human", "", True, 1, ["pull-request"]):
        check(mode(bad) == "issue", f"{bad!r} moved the project to pull requests")
        check(problem(bad) is not None and "treated as issue" in problem(bad), f"{bad!r} was not reported")


def test_migrate_approval_review_mode() -> None:
    mig = ana_items.migrate_approval_review_mode_settings
    check(mig({"version": 1}) == {"version": 1}, "a settings without reviewMode gained a key")
    check(mig({"reviewMode": "ship"}) == {"shipMode": "ship"}, "ship was not moved to shipMode")
    check(mig({"reviewMode": "human", "version": 1}) == {"version": 1, "shipMode": "human"}, "human was not moved")
    check(mig({"reviewMode": "pull-request"}) == {"reviewMode": "pull-request"}, "a handoff reviewMode was rewritten")
    check(mig({"reviewMode": "issue"}) == {"reviewMode": "issue"}, "an explicit issue reviewMode was rewritten")
    check(mig({"shipMode": "ship", "reviewMode": "human"}) == {"shipMode": "ship"},
          "an old approval key was kept beside shipMode")
    check(mig({"shipMode": "ship", "reviewMode": "pull-request"}) == {"shipMode": "ship", "reviewMode": "pull-request"},
          "shipMode plus handoff reviewMode was damaged")
    item = ana_items.migrate_item_ship_mode
    check(item({"id": "1", "reviewMode": "human"}) == {"id": "1", "shipMode": "human"}, "item human was not moved")
    check(item({"id": "1", "reviewMode": "ship"}) == {"id": "1", "shipMode": "ship"}, "item ship was not moved")
    check(item({"id": "1", "reviewMode": "pull-request"}) == {"id": "1", "reviewMode": "pull-request"},
          "item handoff reviewMode was rewritten")
    check(item({"id": "1", "shipMode": "human", "reviewMode": "ship"}) == {"id": "1", "shipMode": "human"},
          "item kept both approval keys")
    check(item({"id": "1"}) == {"id": "1"}, "item without reviewMode gained a key")


def test_rewrite_approval_text_boundaries() -> None:
    """Live boundaries gate agent approval with phrasing migrate-ship-mode must rewrite."""
    rewrite = _load_migrate_ship_mode().rewrite_approval_text
    stock = (
        "The reviewer may set `approved` to today's date and `approvedBy: agent` on a pass when "
        "`.ana/settings.json` `reviewMode` is `ship` and the item's own `reviewMode` is not `human`. "
        "The shipper never sets either key."
    )
    out = rewrite(stock)
    check("`shipMode` is `ship`" in out, "boundaries 'is ship' was not rewritten to shipMode")
    check("item's own `shipMode` is not `human`" in out, "boundaries 'is not human' was not rewritten")
    check("`reviewMode` is `ship`" not in out, "boundaries still gates on reviewMode is ship")
    check("item's own `reviewMode` is not `human`" not in out, "boundaries still names item reviewMode")
    # Agent stock wording ("exactly ship" / "reviewMode: human") still rewrites.
    agent = (
        "Read `reviewMode` in `.ana/settings.json`. It is `ship` only when that value is exactly `ship`. "
        "The item's own `reviewMode: human` keeps it human. "
        "`.ana/settings.json` `reviewMode` is exactly `ship`."
    )
    agent_out = rewrite(agent)
    check("Read `shipMode`" in agent_out and "`shipMode` is exactly `ship`" in agent_out,
          "agent exactly-ship phrasing was not rewritten")
    check("item's own `shipMode: human`" in agent_out, "agent reviewMode: human was not rewritten")
    # Handoff reviewMode (issue|pull-request) must not become shipMode.
    handoff = "When `reviewMode` is `pull-request`, open a PR."
    check(rewrite(handoff) == handoff, "handoff reviewMode was rewritten to shipMode")


def test_migrate_ship_mode_rule_files_opt_in() -> None:
    """agent.md and boundaries.md are Tiago's: rewritten only behind explicit flags."""
    mod = _load_migrate_ship_mode()
    line = "When `.ana/settings.json` `reviewMode` is `ship` and the item's own `reviewMode` is not `human`.\n"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".ana" / "agents" / "reviewer").mkdir(parents=True)
        agent = root / ".ana" / "agents" / "reviewer" / "agent.md"
        bounds = root / ".ana" / "boundaries.md"
        agent.write_text(line)
        bounds.write_text(line)
        mod.migrate_project(root, apply=True)
        check(agent.read_text() == line, "default run rewrote agent.md")
        check(bounds.read_text() == line, "default run rewrote boundaries.md")
        mod.migrate_project(root, apply=True, boundaries=True)
        check("`shipMode` is `ship`" in bounds.read_text(), "--boundaries did not rewrite boundaries.md")
        check(agent.read_text() == line, "--boundaries alone rewrote agent.md")
        mod.migrate_project(root, apply=True, agents=True)
        check("`shipMode` is `ship`" in agent.read_text(), "--agents did not rewrite agent.md")


def test_round_trip() -> None:
    meta = {"id": "0007", "title": 'Quote "this": and # that', "state": "ready", "extra": "kept"}
    text = ana_items.dump(meta, "\n# 0007 — body\n")
    back, body = ana_items.parse(text)
    check(back == meta, f"round trip changed frontmatter: {back}")
    check(body == "\n# 0007 — body\n", "round trip changed body")
    check(text.index("state:") < text.index("extra:"), "known keys are not written first")
    check('id: "0007"' in text, "digit-only id not quoted")


BACKSLASH_VALUES = [
    "C:\\Users\\x",
    "regex: \\d+",
    'say "hi" \\ there',
    "ends with a backslash: \\",
    'both: \\\\ and \\"',
]


def test_backslash_round_trip() -> None:
    for value in BACKSLASH_VALUES:
        check(ana_items._unquote(ana_items._quote(value)) == value, f"_unquote(_quote(v)) changed {value!r}")
        text = ana_items.dump({"id": "0001", "title": value, "state": "backlog"}, "\nbody\n")
        for _ in range(4):
            back, body = ana_items.parse(text)
            text = ana_items.dump(back, body)
        got = ana_items.parse(text)[0]["title"]
        check(got == value, f"four rewrites changed {value!r} to {got!r}")
    # An old file whose value already holds doubled backslashes is read once, not repaired.
    check(ana_items.parse('---\ntitle: "a\\\\\\\\b: c"\n---\n')[0]["title"] == "a\\\\b: c", "an old doubled value was not read as written")


def test_tag_list() -> None:
    check(ana_items.tag_list(None) == [], "a missing key was not empty")
    check(ana_items.tag_list("") == [], "an empty value was not empty")
    check(ana_items.tag_list(" bug, cli, bug , ,cli ") == ["bug", "cli"], "blanks and duplicates were kept")
    check(ana_items.tag_list("Bug, bug") == ["Bug", "bug"], "case was folded")
    text = ana_items.dump(
        {"id": "0001", "title": "T", "state": "backlog", "severity": "low", "priority": "1", "tags": "bug, cli"},
        "\n",
    )
    check(text.index("severity:") < text.index("tags:") < text.index("priority:"), f"tags not after severity: {text}")
    check('tags: "bug, cli"' in text, f"comma value not quoted: {text}")
    quoted = ana_items.tag_list(ana_items.parse(text)[0]["tags"])
    plain = "---\nid: \"0001\"\ntitle: T\nstate: backlog\nseverity: low\ntags: bug, cli\n---\n"
    unquoted = ana_items.tag_list(ana_items.parse(plain)[0]["tags"])
    check(quoted == ["bug", "cli"] and unquoted == ["bug", "cli"], f"quoted and unquoted differ: {quoted} {unquoted}")


def test_tags_column() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0002-two.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Two", "state": "ready", "tags": "bug, a|b"}, "\n"))
        (d / "0009-nine.md").write_text(ana_items.dump(
            {"id": "0009", "title": "Nine", "state": "backlog"}, "\n"))
        (d / "closed-0001-one.md").write_text(ana_items.dump(
            {"id": "0001", "title": "One", "state": "done", "tags": "bug, bug"}, "\n"))
        ana_items.write_index(d)
        text = (d / "index.md").read_text()
        check("| # | Title | State | Runs | Assignee | Severity | Tags |" in text, f"header missing: {text}")
        check("bug, a\\|b" in text, f"tag cell not escaped: {text}")
        check("| backlog | alongside |  |  |  |" in text, f"empty tags cell missing: {text}")
        open_part, closed_part = text.split("## Closed")
        check(open_part.index("[0009]") < open_part.index("[0002]"), f"open rows not by id: {open_part}")
        check("| done |  |  | bug |" in closed_part, f"duplicate tag kept: {closed_part}")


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
    newline = ana_items.invalid_reason({"id": "0007", "title": "t", "state": "ready", "blockedBy": "one\ntwo"})
    check(newline is not None and "blockedBy" in newline, f"newline blockedBy accepted: {newline}")
    carriage = ana_items.invalid_reason({"id": "0007", "title": "t", "state": "ready", "blockedBy": "one\rtwo"})
    check(carriage is not None and "blockedBy" in carriage, f"carriage-return blockedBy accepted: {carriage}")
    check(ana_items.invalid_reason({"id": "0007", "title": "t", "state": "ready", "blockedBy": "inbox ib-x — wait"}) is None,
          "one-line blockedBy refused")
    newline_hr = ana_items.invalid_reason({"id": "0007", "title": "t", "state": "ready", "humanReason": "one\ntwo"})
    check(newline_hr is not None and "humanReason" in newline_hr, f"newline humanReason accepted: {newline_hr}")
    check(ana_items.invalid_reason({"id": "0007", "title": "t", "state": "ready", "humanReason": "grade the cuts"}) is None,
          "one-line humanReason refused")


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


def test_index_dependency_reasons() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        issues = Path(tmp)
        closed = issues / "closed"
        closed.mkdir()

        def item(item_id: str, state: str, **fields) -> None:
            folder = closed if state == "done" else issues
            meta = {"id": item_id, "title": "Item", "state": state, **fields}
            (folder / f"{item_id}-item.md").write_text(ana_items.dump(meta, "\n"))

        def rows() -> tuple[list[str], str]:
            opened, closed_table = ana_items.write_index(issues).read_text().split("## Closed")
            return opened.splitlines(), closed_table

        def runs(opened: list[str], item_id: str) -> str:
            row = next(line for line in opened if line.startswith(f"| [{item_id}]"))
            return row.split(" | ")[3]

        item("0001", "ready")
        item("0002", "done", closedAs="completed")
        item("0003", "ready", dependsOn="0001, 0002", dependsWhy="0001: needs the parser")
        item("0004", "ready", dependsOn="0002")
        opened, closed_table = rows()
        check("| # | Title | State | Runs | Assignee | Severity | Tags |" in opened, "missing Runs header")
        check("| # | Title | State | Assignee | Severity | Tags |" in closed_table, "Closed changed")
        check(runs(opened, "0003") == "waits for 0001: needs the parser", opened)
        check(runs(opened, "0004") == "alongside", opened)

        item("0001", "ready", reviewVerdict="pass")
        opened, _ = rows()
        check(runs(opened, "0003") == "alongside", opened)

        item("0005", "done", closedAs="discarded", reviewVerdict="pass")
        item("0006", "split")
        item("0003", "ready", dependsOn='["0001", "0002", "0005", "0006", "0099"]',
             dependsWhy="0001: needs the parser; 0006: needs a, b | c")
        item("0007", "ready", dependsOn='["0006"]')
        opened, _ = rows()
        check(runs(opened, "0003") ==
              r"0005 will not ship (closed as discarded); waits for 0006: needs a, b \| c; 0099 has no file", opened)
        check(runs(opened, "0007") == "waits for 0006", opened)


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


def test_take_and_hand_over() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "ready", "priority": "2"}, "\nbody kept\n"))

        def refused(fn, *args) -> str:
            try:
                fn(d, *args)
            except ana_items.ItemError as err:
                return err.message
            fail(f"{fn.__name__}{args} was not refused")

        meta = ana_items.take(d, "1", "worker", "20261126-1200-worker")
        check(meta["state"] == "in-progress" and meta["assignee"] == "worker" and meta["takenBy"] == "20261126-1200-worker",
              f"take wrong: {meta}")
        check("taken by run 20261126-1200-worker" in refused(ana_items.take, "0001", "worker", "other-run"), "a taken item was taken again")
        check("priority: \"2\"" in (d / "0001-x.md").read_text() and "body kept" in (d / "0001-x.md").read_text(), "other keys or the body lost")

        meta = ana_items.hand_over(d, "0001", "worker", "project-manager")
        check((meta["state"], meta["assignee"], meta["handedBy"], meta["handoffs"]) == ("ready", "project-manager", "worker", "1"),
              f"hand-over wrong: {meta}")
        check("takenBy" not in meta, "takenBy left after a hand-over")
        check("assigned to project-manager" in refused(ana_items.take, "0001", "worker", "r2"), "the worker took the manager's item")
        check("itself" in refused(ana_items.hand_over, "0001", "project-manager", "project-manager"), "handed to itself")
        check("blockedBy" in refused(ana_items.hand_over, "0001", "project-manager", "human"), "human without a reason accepted")

        ana_items.take(d, "0001", "project-manager", "r3")
        meta = ana_items.hand_over(d, "0001", "project-manager", "back")
        check((meta["state"], meta["assignee"], meta["handedBy"], meta["handoffs"]) == ("ready", "worker", "project-manager", "2"),
              f"hand back wrong: {meta}")
        meta = ana_items.hand_over(d, "0001", "worker", "human", inbox="ib-abcd",
                                   blocked_by="inbox ib-abcd — which source")
        check((meta["state"], meta["assignee"], meta["inbox"], meta["handoffs"]) == ("ready", "human", "ib-abcd", "3"),
              f"hand to human wrong: {meta}")
        check("resumeState" not in meta, f"resumeState written: {meta}")
        check("assigned to human" in refused(ana_items.take, "0001", "worker", "r4"), "the worker took Tiago's item")

        # Through the command line, as an agent in a run calls it.
        (d / "0002-y.md").write_text(ana_items.dump({"id": "0002", "title": "Y", "state": "ready"}, "\n"))
        env = {**os.environ, "ANA_AGENT": "worker", "ANA_RUN_DIR": "/x/runs/20261126-1300-worker"}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "take", "2", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode == 0 and ana_items.read(d / "0002-y.md")["takenBy"] == "20261126-1300-worker", f"cli take: {out.stderr}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "take", "2", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode == 1 and "not ready" in out.stderr, f"cli take twice not refused: {out}")
        bare = {k: v for k, v in env.items() if k != "ANA_AGENT"}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "hand-over", "2", "--to", "back", "--dir", str(d)], env=bare, capture_output=True, text=True)
        check(out.returncode == 1 and "--as" in out.stderr, f"no actor not refused: {out}")


def test_blocked_by() -> None:
    """blockedBy is one line, written by hand-over to human and by `ana issue blocked-by`, and cleared when work moves."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        path = d / "0001-demo.md"
        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker"}, "\n"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANA_")}
        cli = [sys.executable, str(BIN / "ana")]

        def run(*args: str, extra_env: dict | None = None):
            return subprocess.run([*cli, *args, "--dir", str(d)], env={**env, **(extra_env or {})},
                                  capture_output=True, text=True)

        check(ana_items.default_blocked_by("ib-svug", "  How should   the rates  get in? ")
              == "inbox ib-svug — How should the rates get in?", "title whitespace not collapsed")

        quoted = 'inbox ib-x — say "yes": now'
        ana_items.blocked_by(d, "0001", "worker", quoted)
        check(ana_items.read(path)["blockedBy"] == quoted, f"quoted blockedBy not read back: {ana_items.read(path)}")
        ana_items.blocked_by(d, "0001", "worker", clear=True)

        out = run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        check(out.returncode == 0, f"take failed: {out.stderr}")
        out = run("issue", "blocked-by", "0001", "Cursor usage limit — resets 2026-12-19", "--as", "worker")
        check(out.returncode == 0, f"blocked-by set failed: {out.stderr}")
        meta = ana_items.read(path)
        check(meta["blockedBy"] == "Cursor usage limit — resets 2026-12-19" and meta["state"] == "in-progress",
              f"blocked-by changed more than the line: {meta}")
        out = run("issue", "blocked-by", "0001", "--clear", "--as", "worker")
        check(out.returncode == 0 and "blockedBy" not in ana_items.read(path), f"clear failed: {out.stderr} {ana_items.read(path)}")
        log = path.read_text().split("## Log", 1)[-1]
        check("blocked by: Cursor usage limit — resets 2026-12-19" in log and "blockedBy cleared" in log,
              f"blocked-by log lines missing: {log}")

        before = path.read_bytes()
        for args in (
            ["issue", "blocked-by", "0001", "line one\nline two", "--as", "worker"],
            ["issue", "blocked-by", "0001", "", "--as", "worker"],
        ):
            out = run(*args)
            check(out.returncode != 0, f"{args} was accepted")
            check(path.read_bytes() == before, f"{args} changed the file")

        # Hand-over to human without a readable inbox refuses and leaves the file.
        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "in-progress", "assignee": "worker",
                                        "takenBy": "r1"}, "\n"))
        before = path.read_bytes()
        out = run("issue", "hand-over", "0001", "--to", "human", "--inbox", "ib-zzzz00", "--as", "worker")
        check(out.returncode != 0 and "--blocked-by" in out.stderr, f"unread inbox not refused: {out.stderr}")
        check(path.read_bytes() == before, "unread inbox changed the file")
        out = run("issue", "hand-over", "0001", "--to", "human", "--inbox", "ib-zzzz00",
                  "--blocked-by", "inbox ib-zzzz00 — which source the cost table's prices come from", "--as", "worker")
        check(out.returncode == 0, f"blocked-by flag failed: {out.stderr}")
        meta = ana_items.read(path)
        check(meta.get("blockedBy") == "inbox ib-zzzz00 — which source the cost table's prices come from"
              and meta.get("inbox") == "ib-zzzz00" and meta.get("assignee") == "human",
              f"hand-over with --blocked-by wrong: {meta}")

        fake = Path(tmp) / "fake-inbox"
        fake.mkdir()
        script = fake / "agt"
        script.write_text(f"""#!{sys.executable}
import json, sys
if sys.argv[1:3] == ["inbox", "get"] and sys.argv[3] == "ib-title":
    print(json.dumps({{"id": "ib-title", "title": "  How should   the rates get in? "}}))
    raise SystemExit(0)
raise SystemExit(2)
""")
        script.chmod(0o755)
        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker"}, "\n"))
        out = run("issue", "hand-over", "0001", "--to", "human", "--inbox", "ib-title", "--as", "worker",
                  extra_env={"PATH": f"{fake}{os.pathsep}{env.get('PATH', '')}"})
        check(out.returncode == 0, f"default blockedBy from title failed: {out.stderr}")
        check(ana_items.read(path).get("blockedBy") == "inbox ib-title — How should the rates get in?",
              f"default line wrong: {ana_items.read(path)}")

        movers = (
            (["issue", "take", "0001", "--as", "worker", "--run", "r2"], path),
        )
        for args, item_path in movers:
            path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker",
                                            "blockedBy": "x — y"}, "\n"))
            out = run(*args)
            check(out.returncode == 0 and "blockedBy" not in ana_items.read(item_path), f"{args} left blockedBy: {out.stderr}")

        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker",
                                        "blockedBy": "x — y"}, "\n"))
        out = run("issue", "start", "0001", "--session", "s1")
        check(out.returncode == 0 and "blockedBy" not in ana_items.read(path), f"start left blockedBy: {out.stderr}")

        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "in-progress", "assignee": "worker",
                                        "takenBy": "r1", "blockedBy": "x — y"}, "\n"))
        out = run("issue", "hand-over", "0001", "--to", "reviewer", "--as", "worker")
        check(out.returncode == 0 and "blockedBy" not in ana_items.read(path), f"hand-over to reviewer left blockedBy: {out.stderr}")

        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker",
                                        "blockedBy": "x — y"}, "\n"))
        out = run("issue", "close", "0001")
        closed = d / "closed" / "0001-demo.md"
        check(out.returncode == 0 and closed.is_file() and "blockedBy" not in ana_items.read(closed),
              f"close left blockedBy: {out.stderr}")

        # After close the setter refuses.
        out = run("issue", "blocked-by", "0001", "late", "--as", "worker")
        check(out.returncode != 0, "blocked-by on a closed item was accepted")
        check("blockedBy" not in closed.read_text(), "closed file grew blockedBy")

        closed.unlink()
        path.write_text(ana_items.dump({"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker"}, "\n"))
        out = run("issue", "blocked-by", "0001", "Cursor usage limit — resets 2026-12-19", "--as", "worker")
        check(out.returncode == 0, out.stderr)
        out = run("issue", "index")
        check(out.returncode == 0, out.stderr)
        row = next(line for line in (d / "index.md").read_text().splitlines() if line.startswith("| [0001]"))
        check("waits on: Cursor usage limit — resets 2026-12-19" in row, f"index Runs cell missing waits on: {row}")

        path.write_text(ana_items.dump({
            "id": "0001", "title": "Demo", "state": "in-progress", "assignee": "worker", "takenBy": "r1",
            "blockedBy": "x — y",
        }, "## Changelog\n\nShows what an item waits on.\n"))
        warnings: list[str] = []
        ana_items.to_review(d, "0001", "worker", warnings)
        check("blockedBy" not in ana_items.read(path), f"review left blockedBy: {ana_items.read(path)}")


def test_human_reason() -> None:
    """Handing to human needs a reason; moving away keeps it as humanReason."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        path = d / "0001-demo.md"
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANA_")}
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        cli = [sys.executable, str(BIN / "ana")]

        def run(*args: str):
            return subprocess.run([*cli, *args, "--dir", str(d)], env=env, capture_output=True, text=True)

        def fresh() -> None:
            path.write_text(ana_items.dump(
                {"id": "0001", "title": "Demo", "state": "ready", "assignee": "worker"}, "\n"))

        def last_log() -> str:
            return path.read_text().split("## Log", 1)[-1].strip().splitlines()[-1]

        fresh()
        out = run("issue", "hand-over", "0001", "--to", "human",
                  "--blocked-by", "grade the cuts in Evaluate", "--as", "worker")
        check(out.returncode == 0, f"hand-over with blocked-by and no inbox failed: {out.stderr}")
        meta = ana_items.read(path)
        check(meta.get("state") == "ready" and meta.get("assignee") == "human"
              and meta.get("blockedBy") == "grade the cuts in Evaluate" and "inbox" not in meta,
              f"hand-over to human without inbox wrong: {meta}")

        fresh()
        before = path.read_bytes()
        out = run("issue", "hand-over", "0001", "--to", "human", "--as", "worker")
        check(out.returncode != 0 and "--blocked-by" in out.stderr, f"hand-over without reason not refused: {out.stderr}")
        check(path.read_bytes() == before, "hand-over without reason changed the file")

        fresh()
        out = run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        check(out.returncode == 0, f"take failed: {out.stderr}")
        out = run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "supervised run", "--as", "worker")
        meta = ana_items.read(path)
        check(out.returncode == 0 and meta.get("state") == "ready" and meta.get("assignee") == "human"
              and meta.get("blockedBy") == "supervised run" and "takenBy" not in meta,
              f"hand-over from in-progress wrong: {out.stderr} {meta}")

        fresh()
        out = run("issue", "backlog", "0001")
        check(out.returncode == 0, f"backlog failed: {out.stderr}")
        out = run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "supervised run", "--as", "worker")
        meta = ana_items.read(path)
        check(out.returncode == 0 and meta.get("state") == "ready" and meta.get("assignee") == "human"
              and meta.get("blockedBy") == "supervised run",
              f"hand-over from backlog wrong: {out.stderr} {meta}")

        fresh()
        run("issue", "backlog", "0001")
        before = path.read_bytes()
        out = run("issue", "ready", "0001", "--assignee", "human")
        check(out.returncode != 0 and "--blocked-by" in out.stderr, f"ready human without reason not refused: {out.stderr}")
        check(path.read_bytes() == before, "ready human without reason changed the file")
        out = run("issue", "ready", "0001", "--assignee", "worker", "--blocked-by", "x")
        check(out.returncode != 0, f"ready worker with blocked-by not refused: {out.stderr}")
        check(path.read_bytes() == before, "ready worker with blocked-by changed the file")
        out = run("issue", "ready", "0001", "--assignee", "human", "--blocked-by", "grade the cuts in Evaluate")
        meta = ana_items.read(path)
        check(out.returncode == 0 and meta.get("state") == "ready" and meta.get("assignee") == "human"
              and meta.get("blockedBy") == "grade the cuts in Evaluate",
              f"ready human with reason wrong: {out.stderr} {meta}")

        fresh()
        run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "grade the cuts in Evaluate", "--as", "worker")
        out = run("issue", "hand-over", "0001", "--to", "worker", "--as", "human")
        meta = ana_items.read(path)
        check(out.returncode == 0 and meta.get("assignee") == "worker" and "blockedBy" not in meta
              and meta.get("humanReason") == "grade the cuts in Evaluate",
              f"hand-over away from human did not keep the reason: {out.stderr} {meta}")
        check("kept humanReason: grade the cuts in Evaluate" in last_log() and " — human — " in last_log(),
              f"kept log missing: {last_log()}")

        fresh()
        run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "grade the cuts in Evaluate", "--as", "worker")
        run("issue", "backlog", "0001")
        out = run("issue", "ready", "0001", "--assignee", "worker")
        meta = ana_items.read(path)
        check(out.returncode == 0 and meta.get("assignee") == "worker" and "blockedBy" not in meta
              and meta.get("humanReason") == "grade the cuts in Evaluate",
              f"backlog-then-ready lost humanReason: {out.stderr} {meta}")
        kept = [line for line in path.read_text().splitlines() if "kept humanReason: grade the cuts in Evaluate" in line]
        check(len(kept) == 1 and " — human — " in kept[0], f"kept log on backlog path: {kept}")

        quoted = 'say "yes": now'
        fresh()
        run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", quoted, "--as", "worker")
        run("issue", "hand-over", "0001", "--to", "worker", "--as", "human")
        check(ana_items.read(path).get("humanReason") == quoted, f"quoted humanReason not read back: {ana_items.read(path)}")

        # No blockedBy on the human item: no humanReason, no kept log.
        path.write_text(ana_items.dump(
            {"id": "0001", "title": "Demo", "state": "ready", "assignee": "human", "handedBy": "worker"}, "\n"))
        out = run("issue", "hand-over", "0001", "--to", "worker", "--as", "human")
        meta = ana_items.read(path)
        check(out.returncode == 0 and "humanReason" not in meta and "kept humanReason" not in path.read_text(),
              f"empty blockedBy wrote humanReason: {out.stderr} {meta}")

        # Second move away replaces the older humanReason.
        fresh()
        run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "old reason", "--as", "worker")
        run("issue", "hand-over", "0001", "--to", "worker", "--as", "human")
        run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        run("issue", "hand-over", "0001", "--to", "human", "--blocked-by", "new reason", "--as", "worker")
        run("issue", "hand-over", "0001", "--to", "reviewer", "--as", "human")
        check(ana_items.read(path).get("humanReason") == "new reason",
              f"second move did not replace humanReason: {ana_items.read(path)}")

        def to_e6() -> None:
            fresh()
            run("issue", "hand-over", "0001", "--to", "human",
                "--blocked-by", "grade the cuts in Evaluate", "--as", "worker")
            run("issue", "hand-over", "0001", "--to", "worker", "--as", "human")

        to_e6()
        out = run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        check(out.returncode == 0 and "humanReason" in ana_items.read(path), f"take cleared humanReason: {ana_items.read(path)}")
        out = run("issue", "hand-over", "0001", "--to", "human", "--inbox", "ib-svug",
                  "--blocked-by", "inbox ib-svug — confirm", "--as", "worker")
        check(out.returncode == 0 and ana_items.read(path).get("humanReason") == "grade the cuts in Evaluate",
              f"confirm hand-over dropped humanReason: {out.stderr} {ana_items.read(path)}")

        to_e6()
        run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        out = run("issue", "human-reason", "0001", "--clear", "--as", "worker")
        check(out.returncode == 0 and "humanReason" not in ana_items.read(path), f"clear failed: {out.stderr}")
        check(last_log().endswith("humanReason cleared") and " — worker — " in last_log(), f"clear log: {last_log()}")
        out = run("issue", "human-reason", "0001", "--as", "worker")
        check(out.returncode != 0, "human-reason without --clear was accepted")

        to_e6()
        run("issue", "take", "0001", "--as", "worker", "--run", "r1")
        out = run("issue", "hand-over", "0001", "--to", "human",
                  "--blocked-by", "grade the cuts in Evaluate", "--as", "worker")
        meta = ana_items.read(path)
        check(out.returncode == 0 and "humanReason" not in meta
              and meta.get("blockedBy") == "grade the cuts in Evaluate",
              f"keep hand-over did not restore blockedBy: {out.stderr} {meta}")

        to_e6()
        out = run("issue", "start", "0001", "--session", "s1")
        check(out.returncode == 0 and "humanReason" not in ana_items.read(path), f"start left humanReason: {ana_items.read(path)}")

        to_e6()
        out = run("issue", "close", "0001")
        closed = d / "closed" / "0001-demo.md"
        check(out.returncode == 0 and closed.is_file() and "humanReason" not in ana_items.read(closed),
              f"close left humanReason: {out.stderr}")


def test_log() -> None:
    """`ana issue log` appends a timed line at the end of ## Log, creates the section, and refuses an unknown item."""
    from datetime import datetime
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        at = datetime(2026, 12, 10, 9, 5)

        def refused(*args, **kwargs) -> str:
            try:
                ana_items.log(d, *args, **kwargs)
            except ana_items.ItemError as err:
                return err.message
            fail(f"log{args} was not refused")

        # No ## Log yet: it is created at the end, after the body.
        (d / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "ready"}, "\n# 0001 — X\n\nbody kept\n"))
        line = ana_items.log(d, "1", "worker", "finished the work, in review", now=at)
        check(line == "- 2026-12-10 09:05 — worker — finished the work, in review", f"line wrong: {line!r}")
        text = (d / "0001-x.md").read_text()
        check(text.endswith("body kept\n\n## Log\n\n- 2026-12-10 09:05 — worker — finished the work, in review\n"), f"new section wrong: {text!r}")
        check(ana_items.read(d / "0001-x.md")["state"] == "ready", "frontmatter changed")

        # An existing ## Log, followed by another section: the line goes last in Log, before the next heading;
        # older date-only lines stay as they are.
        body = "\n# 0002 — Y\n\n## Log\n\n- 2026-12-09 — reviewer — pass\n\n## Shipped (2026-12-09)\n\nmerged\n"
        (d / "0002-y.md").write_text(ana_items.dump({"id": "0002", "title": "Y", "state": "ready"}, body))
        ana_items.log(d, "0002", "shipper", "shipped", now=at)
        text = (d / "0002-y.md").read_text()
        check("- 2026-12-09 — reviewer — pass\n- 2026-12-10 09:05 — shipper — shipped\n\n## Shipped (2026-12-09)\n\nmerged\n" in text,
              f"line not at the end of Log: {text!r}")

        # Log last in the file, with trailing blank lines and no final newline variations.
        (d / "0003-z.md").write_text(ana_items.dump({"id": "0003", "title": "Z", "state": "ready"}, "\n## Log\n\n- a\n- b\n\n\n"))
        ana_items.log(d, "3", "reviewer", "fail", now=at)
        text = (d / "0003-z.md").read_text()
        check(text.endswith("- a\n- b\n- 2026-12-10 09:05 — reviewer — fail\n\n\n"), f"trailing blanks wrong: {text!r}")
        (d / "0004-w.md").write_text(ana_items.dump({"id": "0004", "title": "W", "state": "ready"}, "\n## Log\n- a"))
        ana_items.log(d, "4", "reviewer", "pass", now=at)
        check((d / "0004-w.md").read_text().endswith("## Log\n- a\n- 2026-12-10 09:05 — reviewer — pass\n"), "no final newline wrong")
        # An empty ## Log heading gets a blank line, then the line.
        (d / "0005-v.md").write_text(ana_items.dump({"id": "0005", "title": "V", "state": "ready"}, "\n## Log\n"))
        ana_items.log(d, "5", "worker", "took it", now=at)
        check((d / "0005-v.md").read_text().endswith("## Log\n\n- 2026-12-10 09:05 — worker — took it\n"), "empty Log wrong")

        # A closed item is still found, so a line written right after close lands.
        ana_items.close_item(d, "0005")
        ana_items.log(d, "5", "shipper", "closed", now=at)
        check("— shipper — closed" in (d / "closed" / "0005-v.md").read_text(), "closed item not logged")

        check("no open file" in refused("0099", "worker", "x"), "unknown item not refused")
        check("who" in refused("0001", "", "x"), "no actor not refused")
        check("what happened" in refused("0001", "worker", "  "), "empty text not refused")
        check("one line" in refused("0001", "worker", "a\nb"), "multi-line text not refused")

        # Through the command line: the actor from $ANA_AGENT or --as / --by, the time from the clock.
        env = {**os.environ, "ANA_AGENT": "reviewer"}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "log", "2", "pass;", "approved", "--dir", str(d)],
                             env=env, capture_output=True, text=True)
        check(out.returncode == 0 and "— reviewer — pass; approved" in out.stdout, f"cli log: {out}")
        check(re.search(r"- \d{4}-\d{2}-\d{2} \d{2}:\d{2} — reviewer — pass; approved\n\n## Shipped", (d / "0002-y.md").read_text()),
              f"cli line not stamped: {(d / '0002-y.md').read_text()!r}")
        bare = {k: v for k, v in os.environ.items() if k != "ANA_AGENT"}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "log", "2", "x", "--dir", str(d)], env=bare, capture_output=True, text=True)
        check(out.returncode == 1 and "--as" in out.stderr, f"cli with no actor not refused: {out}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "log", "2", "filed", "--by", "interactive session", "--dir", str(d)],
                             env=bare, capture_output=True, text=True)
        check(out.returncode == 0 and "— interactive session — filed" in out.stdout, f"cli --by: {out}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "log", "77", "x", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode == 1 and "no open file" in out.stderr, f"cli unknown item not refused: {out}")


def test_new_shape_skeleton() -> None:
    """`ana issue new` writes the requirement and eval skeleton only where the issue writer is on."""
    plain = "\n# 0001 — T\n\n**Summary:** \n"
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        (project / ".ana" / "issues").mkdir(parents=True)
        agent = project / ".ana" / "agents" / "issue-writer" / "agent.md"

        def new(slug: str) -> str:
            out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "new", slug, "T", "--dir", str(project)],
                                 capture_output=True, text=True)
            check(out.returncode == 0, f"issue new failed: {out.stderr}")
            return ana_items.parse(Path(out.stdout.strip()).read_text())[1]

        check(new("a") == plain, "without an issue writer the body is not today's")
        agent.parent.mkdir(parents=True)
        agent.write_text("---\nname: issue-writer\n---\nWrite issues.\n")
        body = new("b")
        for needle in ("**Summary:** ", "## Why", "## Requirements", "## Out of scope", "## Affected areas", "## Decisions",
                       "**Agreed with Tiago**", "**Decided by the writer — please confirm**", "## Eval", "**Setup:** ", "**Checks**",
                       "**Edge cases:** ", "**Done:** every check passes, and nothing under Out of scope was built.", "**Open questions:** "):
            check(needle in body, f"skeleton lacks {needle!r}")
        check(body.startswith("\n# 0002 — T\n"), f"title line wrong: {body[:30]!r}")
        check(ana_items.is_new_shape(body), "skeleton is not new shape")
        check(ana_items.eval_problems(body) == [], f"skeleton has eval problems: {ana_items.eval_problems(body)}")
        check(not ana_items.writer_decisions_pending(body), "empty skeleton has pending writer decisions")
        agent.write_text("---\nname: issue-writer\nenabled: false\n---\nWrite issues.\n")
        check(new("c") == plain.replace("0001", "0003"), "a disabled issue writer still got the skeleton")
        agent.write_bytes(b"\xff\xfe not text")
        check(new("d") == plain.replace("0001", "0004"), "an unreadable agent file broke issue new")
        agent.write_text("---\nname: x\n")
        check(new("e") == plain.replace("0001", "0005"), "an unclosed agent file broke issue new")


def test_interactive_start() -> None:
    """A session Tiago drives starts on any open item, holds it as interactive-session, and keeps runs off it."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        for n, state in (("1", "backlog"), ("2", "done"), ("3", "split"), ("5", "ready")):
            (d / f"000{n}-x.md").write_text(ana_items.dump({"id": f"000{n}", "title": "X", "state": state}, "\nbody kept\n"))

        def refused(*args) -> str:
            try:
                ana_items.start(d, *args)
            except ana_items.ItemError as err:
                return err.message
            fail(f"start{args} was not refused")

        meta = ana_items.start(d, "1", "sess-a")
        check((meta["state"], meta["assignee"], meta["takenBy"]) == ("in-progress", "interactive-session", "sess-a"),
              f"start from backlog wrong: {meta}")
        check("body kept" in (d / "0001-x.md").read_text(), "body lost")
        check(ana_items.start(d, "1", "sess-a")["takenBy"] == "sess-a", "the same session could not start again")
        check("taken by sess-a" in refused("1", "sess-b"), "a second session took a held item")
        check("is done" in refused("2", "sess-a"), "a done item was started")
        check("is split" in refused("3", "sess-a"), "a split item was started")
        ana_items.start(d, "5", "sess-a")
        try:
            ana_items.take(d, "5", "worker", "run-1")
            fail("the worker took an item a session holds")
        except ana_items.ItemError as err:
            check("not ready" in err.message, f"take refusal wrong: {err.message}")

        (d / "0004-x.md").write_text(ana_items.dump({"id": "0004", "title": "X", "state": "ready", "assignee": "human",
                                                     "inbox": "ib-1", "handedBy": "worker"}, "\n"))
        meta = ana_items.start(d, "4", "sess-a")
        check("inbox" not in meta and meta["assignee"] == "interactive-session", f"open question kept after start: {meta}")

        # Through the command line: refused inside an autopilot run, session from the environment otherwise.
        base = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT", "CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
                                                                 *(e["session_env"] for e in harnesses.engines().values()))}
        (d / "0006-y.md").write_text(ana_items.dump({"id": "0006", "title": "Y", "state": "backlog"}, "\n"))
        run = {**base, "ANA_RUN_DIR": "/x/runs/20261126-1300-worker", "CLAUDE_CODE_SESSION_ID": "s"}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "start", "6", "--dir", str(d)], env=run, capture_output=True, text=True)
        check(out.returncode == 1 and "ana issue take" in out.stderr, f"start inside a run not refused: {out}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "start", "6", "--dir", str(d)], env=base, capture_output=True, text=True)
        check(out.returncode == 1 and "--session" in out.stderr, f"start with no session not refused: {out}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "start", "6", "--dir", str(d)],
                             env={**base, "CLAUDE_CODE_SESSION_ID": "sess-c"}, capture_output=True, text=True)
        check(out.returncode == 0 and ana_items.read(d / "0006-y.md")["takenBy"] == "sess-c", f"cli start: {out}")


def test_interactive_start_resets_handoffs() -> None:
    """Starting an item resets handoffs to 0, logs the reset, and keeps a route-only tick from re-asking."""
    import autopilot_core

    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        root = t / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1, "autopilot": {"enabled": True}}))
        registry = t / "registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{"name": "proj", "path": str(root), "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-14"}],
        }))
        inbox_log = t / "inbox.log"
        inbox = t / "fake-inbox"
        inbox.write_text(f"""#!{sys.executable}
import json, sys
open({str(inbox_log)!r}, "a").write(json.dumps({{"verb": sys.argv[1], **json.loads(sys.stdin.read())}}) + "\\n")
print(json.dumps({{"entry": "ib-limit"}}))
""")
        inbox.chmod(0o755)
        config = {
            "presets": {"off": {"maxAgents": 0}},
            "schedule": [],
            "defaultIntensity": "off",
            "handoffLimit": 3,
            "inbox": [str(inbox)],
            "dispatchLog": str(t / "dispatch.jsonl"),
        }

        (issues / "0001-paused.md").write_text(ana_items.dump(
            {"id": "0001", "title": "Paused", "state": "ready", "assignee": "human",
             "handedBy": "worker", "inbox": "ib-9", "handoffs": "3"},
            "\n# 0001 — Paused\n\n## Changelog\n\nResets the hand-over count when an interactive session starts.\n",
        ))
        (issues / "0002-below.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Below", "state": "ready", "assignee": "worker", "handoffs": "1"},
            "\n# 0002 — Below\n\n## Changelog\n\nResets the hand-over count when an interactive session starts.\n",
        ))
        (issues / "0003-fresh.md").write_text(ana_items.dump(
            {"id": "0003", "title": "Fresh", "state": "backlog"},
            "\n# 0003 — Fresh\n",
        ))
        (issues / "0004-cli.md").write_text(ana_items.dump(
            {"id": "0004", "title": "CLI", "state": "ready", "assignee": "human",
             "handedBy": "worker", "inbox": "ib-10", "handoffs": "3"},
            "\n# 0004 — CLI\n\n## Changelog\n\nResets the hand-over count when an interactive session starts.\n",
        ))

        now = datetime(2026, 12, 14, 22, 0)
        m1 = ana_items.start(issues, "0001", "sess-a", now=now)
        check(m1.get("handoffs") == "0" and "inbox" not in m1, f"start at limit did not reset handoffs: {m1}")
        body1 = (issues / "0001-paused.md").read_text()
        check("- 2026-12-14 22:00 — sess-a — hand-over count reset (3 → 0)" in body1,
              f"reset not logged for 0001: {body1}")
        # Starting again in the same session does not write a second reset line.
        ana_items.start(issues, "0001", "sess-a", now=datetime(2026, 12, 14, 22, 5))
        check((issues / "0001-paused.md").read_text().count("hand-over count reset") == 1,
              "repeat start logged duplicate count reset")

        m2 = ana_items.start(issues, "0002", "sess-a", now=now)
        check(m2.get("handoffs") == "0", f"start below limit did not reset handoffs: {m2}")
        check("- 2026-12-14 22:00 — sess-a — hand-over count reset (1 → 0)" in (issues / "0002-below.md").read_text(),
              "reset not logged for 0002")

        m3 = ana_items.start(issues, "0003", "sess-a", now=now)
        check(m3.get("handoffs") == "0", f"start with no count did not set handoffs=0: {m3}")
        check("hand-over count reset" not in (issues / "0003-fresh.md").read_text(),
              "start with zero count logged spurious reset")

        ana_items.to_review(issues, "0001", ana_items.INTERACTIVE)
        ana_items.to_review(issues, "0002", ana_items.INTERACTIVE)

        base = {k: v for k, v in os.environ.items() if k not in (
            "ANA_RUN_DIR", "ANA_AGENT", "ANA_DISPATCH_LOG", "CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
            *(e["session_env"] for e in harnesses.engines().values()),
        )}
        cli_env = {**base, "CLAUDE_CODE_SESSION_ID": "sess-cli"}
        res = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "start", "0004", "--dir", str(root)],
                             env=cli_env, capture_output=True, text=True)
        check(res.returncode == 0, f"cli start failed: {res.stderr}")
        res = subprocess.run(
            [sys.executable, str(BIN / "ana"), "issue", "review", "0004", "--as", "interactive-session", "--dir", str(root)],
            env=cli_env, capture_output=True, text=True,
        )
        check(res.returncode == 0, f"cli review failed: {res.stderr}")

        autopilot_core.tick(config, {}, registry, datetime(2026, 12, 14, 22, 1), dry_run=False)
        check(not inbox_log.exists(), f"tick posted a limit question after start: {inbox_log.read_text() if inbox_log.exists() else ''}")
        for name in ("0001-paused.md", "0002-below.md", "0004-cli.md"):
            after = ana_items.read(issues / name)
            check((after["state"], after["assignee"], after.get("handoffs")) == ("ready", "reviewer", "0"),
                  f"{name} did not stay ready for reviewer at handoffs=0: {after}")


def test_no_flag_abbreviations() -> None:
    """No `ana` flag matches by prefix: `ready --as`, `new --as` and `new --sev` are refused and change nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        d.mkdir(parents=True)
        (d / "0001-t.md").write_text(ana_items.dump({"id": "0001", "title": "T", "state": "backlog"}, "\n"))
        env = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT")}

        def ana(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(BIN / "ana"), *argv, "--dir", str(root)], env=env, capture_output=True, text=True)

        # `ready` has no --as: argparse used to read it as --assignee and hand the item to the reviewer.
        out = ana("issue", "ready", "0001", "--as", "reviewer")
        check(out.returncode == 2 and "unrecognized arguments" in out.stderr, f"ready --as not refused: {out}")
        meta = ana_items.read(d / "0001-t.md")
        check(meta["state"] == "backlog" and meta.get("assignee") != "reviewer", f"ready --as changed the item: {meta}")

        # `new` has no --as either, and a shortened --severity is no longer --severity.
        for slug, flag in (("as-flag", ["--as", "reviewer"]), ("abbrev", ["--sev", "high"])):
            out = ana("issue", "new", slug, "x", *flag)
            check(out.returncode == 2 and "unrecognized arguments" in out.stderr, f"new {flag[0]} not refused: {out}")
            check(not list(d.glob(f"*-{slug}.md")), f"new {flag[0]} wrote an item: {sorted(p.name for p in d.iterdir())}")

    # Every parser the command builds, at every level, refuses prefixes.
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("ana_cli", str(SCRIPTS.parent.parent / "cli" / "ana"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    cli = importlib.util.module_from_spec(spec)
    loader.exec_module(cli)

    class Built(Exception):
        pass

    def capture(self, *a, **k):
        raise Built(self)

    cli._Parser.parse_args = capture
    try:
        cli.main()
        fail("main() did not reach parse_args")
    except Built as built:
        top = built.args[0]
    seen, stack = 0, [top]
    while stack:
        p = stack.pop()
        seen += 1
        check(p.allow_abbrev is False, f"parser {p.prog!r} allows abbreviations")
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                stack.extend(action.choices.values())
    check(seen > 50, f"walked only {seen} parsers")


def test_validate_accepts_interactive_session() -> None:
    """An item `ana issue start` holds is assigned to interactive-session, which validate must accept."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (issues / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "backlog"}, "\n"))
        ana_items.start(issues, "1", "sess-a")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "validate", "--json", "--dir", str(root)], capture_output=True, text=True)
        problems = json.loads(out.stdout)["problems"]
        check(not [p for p in problems if "assignee" in p["message"]], f"validate refused the interactive-session assignee: {problems}")


def test_validate_names_the_compass() -> None:
    """The rules file goes stale on a compass edit too, so validate's message names both sources (0173)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".ana").mkdir()
        (root / ".ana" / "boundaries.md").write_text("# Boundaries\n\n## Every session\n\n- Never push.\n\n## Unattended runs\n")
        (root / ".ana" / "compass.md").write_text("# Compass\n\nOld focus.\n")
        ana_rules.ensure(root)
        (root / ".ana" / "compass.md").write_text("# Compass\n\nNew focus.\n")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "validate", "--json", "--dir", str(root)], capture_output=True, text=True)
        stale = [p for p in json.loads(out.stdout)["problems"] if p["ref"] == ana_rules.RULES]
        check(stale and ".ana/compass.md" in stale[0]["message"], f"a stale compass copy was not named: {stale}")


def test_coordinate_and_mine() -> None:
    """A session owns an item with coordinate; mine lists the open items it owns."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "ready", "assignee": "worker",
                                                     "handedBy": "coordinator", "handoffs": "1"}, "\n## Log\n\n- 2026-12-01 10:00 — a — made\n"))
        (d / "closed").mkdir()
        (d / "closed" / "0002-y.md").write_text(ana_items.dump({"id": "0002", "title": "Y", "state": "done"}, "\n"))
        now = datetime(2026, 12, 13, 9, 30)
        meta = ana_items.coordinate(d, "1", "s1", now)
        check(meta["coordinatedBy"] == "s1", f"coordinatedBy not set: {meta}")
        check((meta["state"], meta["assignee"], meta["handedBy"], meta["handoffs"]) == ("ready", "worker", "coordinator", "1")
              and "takenBy" not in meta, f"coordinate changed the hand-off: {meta}")
        text = (d / "0001-x.md").read_text()
        check("coordinated by session s1" in text, f"first coordinate not logged: {text}")
        ana_items.coordinate(d, "1", "s1", now)
        check((d / "0001-x.md").read_text() == text, "the same session coordinating again changed the file")
        ana_items.coordinate(d, "1", "s2", now)
        text = (d / "0001-x.md").read_text()
        check("adopted from session s1 by session s2" in text and ana_items.read(d / "0001-x.md")["coordinatedBy"] == "s2",
              f"adoption not recorded: {text}")
        try:
            ana_items.coordinate(d, "2", "s1", now)
            fail("a closed item was coordinated")
        except ana_items.ItemError:
            pass

        env = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT", "CLAUDE_CODE_SESSION_ID", "ANA_SESSION_ID",
                                                             *(e["session_env"] for e in harnesses.engines().values()))}
        ana = [sys.executable, str(BIN / "ana"), "issue"]
        out = subprocess.run([*ana, "mine", "--session", "s2", "--json", "--dir", str(d)], env=env, capture_output=True, text=True)
        rows = json.loads(out.stdout) if out.returncode == 0 else None
        check(rows and [r["id"] for r in rows] == ["0001"] and rows[0]["state"] == "ready" and rows[0]["assignee"] == "worker"
              and "adopted" in rows[0]["lastLog"]
              and set(rows[0]) == {"id", "title", "state", "assignee", "reviewVerdict", "inbox", "lastLog", "progress"},
              f"mine --session s2: {out}")
        out = subprocess.run([*ana, "mine", "--session", "s1", "--json", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode == 0 and json.loads(out.stdout) == [], f"mine --session s1 not empty: {out}")
        # The last log line comes from ## Log, not from a section after it.
        (d / "0003-z.md").write_text(ana_items.dump(
            {"id": "0003", "title": "Z", "state": "ready", "assignee": "worker", "coordinatedBy": "s3"},
            "\n## Log\n\n- 2026-12-01 10:00 — a — made\n\n## Review (2026-12-02)\n\n- E-2 did not pass: exit 1\n",
        ))
        out = subprocess.run([*ana, "mine", "--session", "s3", "--json", "--dir", str(d)], env=env, capture_output=True, text=True)
        rows = json.loads(out.stdout) if out.returncode == 0 else None
        check(rows and rows[0]["lastLog"] == "- 2026-12-01 10:00 — a — made", f"mine lastLog read past ## Log: {out}")
        out = subprocess.run([*ana, "mine", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode != 0 and "--session" in out.stderr, f"mine with no session not refused: {out}")
        out = subprocess.run([*ana, "coordinate", "1", "--dir", str(d)], env=env, capture_output=True, text=True)
        check(out.returncode != 0 and "--session" in out.stderr, f"coordinate with no session not refused: {out}")
        out = subprocess.run([*ana, "coordinate", "1", "--dir", str(d)], env={**env, "CODEX_THREAD_ID": "codex-1"}, capture_output=True, text=True)
        check(out.returncode == 0 and ana_items.read(d / "0001-x.md")["coordinatedBy"] == "codex-1", f"harness session var not used: {out}")


def _run_folder(runs: Path, agent: str, started: datetime, minutes: float | None, items: list[str], exit_code: str | None,
                report: bool = True) -> Path:
    """A run folder as the daemon leaves it: meta.json, and exit_code and report.md once it ended."""
    run_dir = runs / f"{started:%Y%m%d-%H%M%S}-{agent}"
    run_dir.mkdir(parents=True)
    meta = {"agent": agent, "started": started.isoformat(timespec="seconds"), "items": items, "taken": items}
    if minutes is not None:
        meta["ended"] = (started + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    (run_dir / "meta.json").write_text(json.dumps(meta))
    if exit_code is not None:
        (run_dir / "exit_code").write_text(exit_code + "\n")
    if report and exit_code == "0":
        (run_dir / "report.md").write_text("done\n")
    return run_dir


def test_mine_progress() -> None:
    """mine says where each item stands: its step, the run on it against its agent's usual time, what is
    left, and whether it looks stuck (0174)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        d.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1, "shipMode": "human"}))
        runs = root / ".ana" / "runs"
        now = datetime.now().replace(microsecond=0)
        day = now - timedelta(days=1)
        # Usual (median) and longest: worker 8 and 10; reviewer 4 and 4; shipper 6 and 7; builder 100 and 100;
        # fixer has only 2 runs, so neither is known.
        for i, (agent, minutes) in enumerate([("worker", 6), ("worker", 8), ("worker", 10), ("reviewer", 4), ("reviewer", 4),
                                              ("reviewer", 4), ("shipper", 5), ("shipper", 6), ("shipper", 7),
                                              ("fixer", 10), ("fixer", 10), ("builder", 100), ("builder", 100), ("builder", 100)]):
            _run_folder(runs, agent, day + timedelta(minutes=20 * i), minutes, ["0100"], "0")
        _run_folder(runs, "shipper", now - timedelta(hours=2), 1, ["0006"], "1")  # failed: not a usual time
        _run_folder(runs, "worker", now - timedelta(hours=3), 1, ["0009"], "1")
        broken = runs / f"{now - timedelta(hours=4):%Y%m%d-%H%M%S}-worker"
        broken.mkdir()
        (broken / "meta.json").write_text("{not json")
        running = []
        for agent, item, ago in (("worker", "0002", 5), ("reviewer", "0003", 40), ("fixer", "0007", 60), ("builder", "0010", 61)):
            started = now - timedelta(minutes=ago)
            run_dir = _run_folder(runs, agent, started, None, [item], None)
            running.append({"project": "p", "agent": agent, "runDir": str(run_dir), "started": started.isoformat(timespec="seconds"),
                            "items": [item]})
        state = root / "state.json"
        state.write_text(json.dumps({"running": running}))
        logged = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
        log = f"\n## Log\n\n- {logged} — worker — something\n"
        later = (now + timedelta(days=2)).isoformat(timespec="seconds")
        for meta, body in (
            ({"id": "0001", "state": "ready", "assignee": "worker"}, log),
            ({"id": "0002", "state": "in-progress", "assignee": "worker"}, log),
            ({"id": "0003", "state": "ready", "assignee": "reviewer"}, log),
            ({"id": "0004", "state": "ready", "assignee": "human", "reviewVerdict": "pass"}, log),
            ({"id": "0005", "state": "ready", "assignee": "human", "inbox": "ib-1", "handedBy": "worker"}, log),
            ({"id": "0006", "state": "ready", "assignee": "shipper", "reviewVerdict": "pass", "approved": "2026-12-01",
              "approvedBy": "human"}, log),
            ({"id": "0007", "state": "ready", "assignee": "fixer"}, log),
            ({"id": "0008", "state": "backlog"}, "\n"),
            ({"id": "0009", "state": "ready", "assignee": "worker", "dispatchAfter": later}, log),
            ({"id": "0010", "state": "ready", "assignee": "builder"}, log),
        ):
            meta.update(title=f"Item {meta['id']}", coordinatedBy="s1")
            (d / f"{meta['id']}-x.md").write_text(ana_items.dump(meta, body))
        env = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT")}
        ana = [sys.executable, str(BIN / "ana"), "issue", "mine", "--session", "s1", "--dir", str(root), "--state", str(state)]
        out = subprocess.run([*ana, "--json"], env=env, capture_output=True, text=True)
        check(out.returncode == 0, f"mine --json failed: {out}")
        got = {r["id"]: r["progress"] for r in json.loads(out.stdout)}
        p1 = got["0001"]
        check(p1["step"] == "worker" and p1["run"] is None and p1["idleMinutes"] in (30, 31)
              and p1["stepsLeft"] == ["reviewer", "approval", "shipper"] and p1["minutesLeft"] == 8 + 4 + 6
              and not p1["waitsOnYou"] and p1["stuck"] is None, f"ready for the worker: {p1}")
        p2 = got["0002"]
        check(p2["run"] and p2["run"]["agent"] == "worker" and p2["run"]["minutes"] == 5 and p2["run"]["usualMinutes"] == 8
              and p2["run"]["longestMinutes"] == 10 and p2["run"]["stuckAfterMinutes"] == 20
              and p2["idleMinutes"] is None and p2["minutesLeft"] == 3 + 4 + 6 and p2["stuck"] is None, f"worker running: {p2}")
        p3 = got["0003"]
        check(p3["step"] == "reviewer" and p3["stepsLeft"] == ["approval", "shipper"] and p3["run"]["stuckAfterMinutes"] == 14
              and p3["stuck"] == "reviewer running 40m; its longest recent run took 4m", f"overrunning review: {p3}")
        p4 = got["0004"]
        check(p4["step"] == "approval" and p4["waitsOnYou"] and p4["stepsLeft"] == ["shipper"] and p4["minutesLeft"] == 6,
              f"waits for approval: {p4}")
        p5 = got["0005"]
        check(p5["step"] == "question" and p5["waitsOnYou"] and p5["stepsLeft"] == ["worker", "reviewer", "approval", "shipper"]
              and p5["minutesLeft"] == 8 + 4 + 6, f"question from the worker: {p5}")
        p6 = got["0006"]
        check(p6["step"] == "shipper" and p6["stepsLeft"] == [] and p6["stuck"] and "failed" in p6["stuck"],
              f"failed last shipper run: {p6}")
        p7 = got["0007"]
        # With no history only the 60-minute cap holds, and a run at exactly 60 minutes is not past it.
        check(p7["step"] == "fixer" and p7["run"]["minutes"] == 60 and p7["run"]["usualMinutes"] is None
              and p7["run"]["stuckAfterMinutes"] == 60 and p7["stuck"] is None and p7["minutesLeft"] is None,
              f"an agent with no usual time: {p7}")
        # An agent whose recent runs were long is still stuck past the cap.
        p10 = got["0010"]
        check(p10["run"]["longestMinutes"] == 100 and p10["run"]["stuckAfterMinutes"] == 60
              and p10["stuck"] == "builder running 61m, past the 60m limit", f"the cap: {p10}")
        p8 = got["0008"]
        check(p8["step"] == "backlog" and p8["idleMinutes"] is None and p8["stepsLeft"] == ["worker", "reviewer", "approval", "shipper"],
              f"backlog: {p8}")
        p9 = got["0009"]
        check(p9["deferredUntil"] == later[:16] and p9["stuck"] is None, f"a deferred item is not stuck: {p9}")
        out = subprocess.run(ana, env=env, capture_output=True, text=True)
        check(out.returncode == 0 and "STUCK: reviewer running 40m; its longest recent run took 4m" in out.stdout
              and "waits on you: approval" in out.stdout and "worker running 5m, usually 8m" in out.stdout
              and "deferred until" in out.stdout, f"mine text output: {out}")
        lines = out.stdout.splitlines()
        heads = [i for i, line in enumerate(lines) if re.match(r"^\d{4}  ", line)]
        check(len(heads) == 10 and all(lines[i + 1].startswith("      ") and not lines[i + 1].lstrip().startswith("- ") for i in heads),
              f"not every item has a progress line under it: {out.stdout}")
        # A project with no runs folder has no usual times, so no agent time is estimated.
        for path in sorted(runs.iterdir(), reverse=True):
            for f in path.iterdir():
                f.unlink()
            path.rmdir()
        runs.rmdir()
        state.write_text(json.dumps({"running": []}))
        out = subprocess.run([*ana, "--json"], env=env, capture_output=True, text=True)
        check(out.returncode == 0 and all(r["progress"]["minutesLeft"] is None for r in json.loads(out.stdout)),
              f"no runs folder: {out}")


def test_mine_poll() -> None:
    """The poll prints at once, on a change of step, on a heartbeat, never for minutes alone, and stops once
    nothing is with an agent (0174)."""
    def row(step: str, run: str | None, minutes: int) -> list[dict]:
        return [{"id": "0001", "inbox": None, "progress": {"step": step, "stuck": None,
                                                          "run": {"name": run, "minutes": minutes} if run else None}}]
    frames = [row("worker", "r1", 1), row("worker", "r1", 2), row("reviewer", None, 0), row("reviewer", None, 0),
              row("reviewer", None, 0), row("reviewer", None, 0), row("approval", None, 0)]
    clock = [0.0]
    seen: list[str] = []
    calls = [0]

    def snapshot() -> list[dict]:
        calls[0] += 1
        return frames[calls[0] - 1]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    ana_progress.poll(snapshot, lambda reason, rows: seen.append(reason), sleep, lambda: clock[0], interval=10, beat=25)
    check(seen == ["start", "change", "beat", "change"] and calls[0] == len(frames), f"poll emitted {seen} after {calls[0]} checks")
    seen.clear()
    ana_progress.poll(lambda: row("approval", None, 0), lambda reason, rows: seen.append(reason), sleep, lambda: clock[0], 10, 25)
    check(seen == ["start"], f"a poll with nothing in flight did not print once and stop: {seen}")


def test_migrate_states() -> None:
    """Items in a state from before 0052 move to ready + assignee, and deferred ones close as deferred."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        rows = {
            "0001-a.md": {"state": "review", "assignee": "reviewer"},
            "0002-b.md": {"state": "review", "assignee": "human", "reviewVerdict": "pass"},
            "0003-c.md": {"state": "review", "reviewVerdict": "pass", "approved": "2026-12-01", "approvedBy": "human"},
            "0004-d.md": {"state": "blocked", "assignee": "human", "inbox": "ib-1", "handedBy": "worker", "resumeState": "review"},
            "0005-e.md": {"state": "proposed"},
            "deferred-0006-f.md": {"state": "deferred", "assignee": "worker"},
            "0007-g.md": {"state": "backlog"},
            "0008-h.md": {"state": "deferred"},
        }
        for name, meta in rows.items():
            (d / name).write_text(ana_items.dump({"id": name.split("-")[-2] if name.startswith("deferred-") else name[:4],
                                                  "title": "X", **meta}, "\nbody kept\n"))
        (d / "closed").mkdir()
        (d / "closed" / "0009-old.md").write_text(ana_items.dump({"id": "0009", "title": "X", "state": "review"}, "\n"))
        # Outside the migration an old state is invalid, and the message says how to migrate it.
        try:
            ana_items.write_index(d)
            fail("an index was written over items in old states")
        except ana_items.ItemError as err:
            check("update-ana-projects --apply" in err.message, f"no migration pointer: {err.message}")
        (d / "index.md").write_text("# Issues\n")
        check(len(ana_items.legacy_problems(d)) == 8, f"legacy problems: {ana_items.legacy_problems(d)}")
        before = {p.name: p.read_text() for p in d.glob("*.md")}
        preview = ana_items.migrate_states(d, dry=True)
        check(len(preview) == 8 and {p.name: p.read_text() for p in d.glob("*.md")} == before, f"dry run wrote or missed: {preview}")

        ana_items.migrate_states(d)
        got = {m["id"]: m for _, m in ana_items.items(d)}
        check((got["0001"]["state"], got["0001"]["assignee"]) == ("ready", "reviewer"), f"review: {got['0001']}")
        check((got["0002"]["state"], got["0002"]["assignee"]) == ("ready", "human"), f"passed review: {got['0002']}")
        check((got["0003"]["state"], got["0003"]["assignee"]) == ("ready", "shipper"), f"approved review: {got['0003']}")
        check((got["0004"]["state"], got["0004"]["assignee"], got["0004"]["inbox"], got["0004"]["handedBy"])
              == ("ready", "human", "ib-1", "worker") and "resumeState" not in got["0004"], f"blocked: {got['0004']}")
        check((got["0005"]["state"], got["0005"]["assignee"]) == ("ready", "human"), f"proposed: {got['0005']}")
        for iid, name in (("0006", "0006-f.md"), ("0008", "0008-h.md")):
            check((got[iid]["state"], got[iid]["closedAs"]) == ("done", "deferred") and "assignee" not in got[iid], f"deferred: {got[iid]}")
            check((d / "closed" / name).is_file() and "body kept" in (d / "closed" / name).read_text(), f"{name} not in closed/")
        check(not list(d.glob("deferred-*")) and not (d / "0008-h.md").exists(), "a deferred file left open")
        check(got["0007"]["state"] == "backlog", "a current state changed")
        check((got["0009"]["state"], got["0009"]["closedAs"]) == ("done", "completed") and (d / "closed" / "0009-old.md").is_file(),
              f"a closed item reopened: {got['0009']}")
        check(ana_items.legacy_problems(d) == [] and ana_items.migrate_states(d) == [], "a second migration found work")
        check("done (deferred)" in (d / "index.md").read_text(), "index does not say closed as deferred")


def test_review_and_ship_path() -> None:
    """The assignee follows the state from the worker's finish to the shipper's queue."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        d.mkdir(parents=True)
        settings = root / ".ana" / "settings.json"

        def item(number: str, **meta) -> None:
            (d / f"{number}-x.md").write_text(ana_items.dump({"id": number, "title": "X", "state": "ready", **meta}, "\n## Changelog\n\nAdds a clearer review handover.\n"))

        def refused(fn, *args, **kwargs) -> str:
            try:
                fn(d, *args, **kwargs)
            except ana_items.ItemError as err:
                return err.message
            fail(f"{fn.__name__}{args} was not refused")

        # Entering review: the reviewer holds it, with no verdict or approval from an earlier round.
        item("0001", reviewVerdict="fail", approved="2026-11-01", approvedBy="agent")
        check("not in-progress" in refused(ana_items.to_review, "0001", "worker"), "a ready item went to review untaken")
        ana_items.take(d, "0001", "worker", "r1")
        check("held by worker" in refused(ana_items.to_review, "0001", "reviewer"), "another agent sent the worker's item to review")
        meta = ana_items.to_review(d, "0001", "worker")
        check((meta["state"], meta["assignee"], meta["handedBy"]) == ("ready", "reviewer", "worker"), f"to review: {meta}")
        check("assigned to reviewer" in refused(ana_items.take, "0001", "worker", "r1b"), "the worker took the reviewer's item")
        for key in ("takenBy", "reviewVerdict", "approved", "approvedBy"):
            check(key not in meta, f"to review left {key}: {meta}")

        # Fail: back to the worker, approval cleared, counted as a hand-over.
        meta = ana_items.verdict(d, "0001", "reviewer", "fail")
        check((meta["state"], meta["assignee"], meta["reviewVerdict"], meta["handedBy"], meta["handoffs"])
              == ("ready", "worker", "fail", "reviewer", "1"), f"fail: {meta}")
        check("not waiting for review" in refused(ana_items.verdict, "0001", "reviewer", "pass"), "a verdict on the worker's item")

        # Pass, human approval required (no settings, so human): waits on Tiago, still in review.
        ana_items.take(d, "0001", "worker", "r2")
        ana_items.to_review(d, "0001", "worker")
        check("human mode" in refused(ana_items.verdict, "0001", "reviewer", "pass", approve=True), "approved in human mode")
        meta = ana_items.verdict(d, "0001", "reviewer", "pass")
        check((meta["state"], meta["assignee"], meta["reviewVerdict"]) == ("ready", "human", "pass"), f"pass, human: {meta}")
        check("not waiting for review" in refused(ana_items.verdict, "0001", "reviewer", "fail"), "a second verdict on Tiago's item")
        check("approved" not in meta and "approvedBy" not in meta, f"reviewer set approval in human mode: {meta}")
        check(meta["handoffs"] == "1", f"forward moves counted as hand-overs: {meta}")

        # Tiago approves: the same move to the shipper's queue.
        meta = ana_items.approve(d, "0001", today="2026-11-30")
        check((meta["state"], meta["assignee"], meta["approved"], meta["approvedBy"], meta["reviewVerdict"])
              == ("ready", "shipper", "2026-11-30", "human", "pass"), f"approve: {meta}")
        check("- 2026-11-30 — human — approved (ready for shipper)" in (d / "0001-x.md").read_text(),
              "approve did not append a Log line")
        check("[0001](0001-x.md)" in (d / "index.md").read_text(), "approve did not update index.md")
        check("assigned to shipper" in refused(ana_items.take, "0001", "worker", "r3"), "the worker took the shipper's item")
        check("only a passed review" in refused(ana_items.approve, "0001"), "approved twice")
        # A reviewer that took its item still gives the verdict.
        item("0005", assignee="reviewer")
        ana_items.take(d, "0005", "reviewer", "r5")
        check(ana_items.verdict(d, "0005", "reviewer", "fail")["assignee"] == "worker", "verdict on a taken review item")
        # A fail goes back to the maker that sent the item to review, not always to the worker.
        item("0007", assignee="producer")
        ana_items.take(d, "0007", "producer", "r7")
        ana_items.to_review(d, "0007", "producer")
        meta = ana_items.verdict(d, "0007", "reviewer", "fail")
        check((meta["assignee"], meta["handedBy"]) == ("producer", "reviewer"), f"fail to its maker: {meta}")
        # A session Tiago drives sent it: the worker takes the fail, since the session may be gone.
        item("0008", assignee="reviewer", handedBy="interactive-session")
        check(ana_items.verdict(d, "0008", "reviewer", "fail")["assignee"] == "worker", "fail from a session went to it")
        # A ready item for Tiago that did not pass review is a question, not an approval.
        item("0006", assignee="human", inbox="ib-1")
        check("only a passed review" in refused(ana_items.approve, "0006"), "approved a question")

        # Pass in ship mode: agent approval, ready for the shipper.
        settings.write_text('{"shipMode": "ship"}')
        item("0002", assignee="reviewer")
        meta = ana_items.verdict(d, "0002", "reviewer", "pass", approve=True, today="2026-11-30")
        check((meta["state"], meta["assignee"], meta["approved"], meta["approvedBy"], meta["handedBy"])
              == ("ready", "shipper", "2026-11-30", "agent", "reviewer"), f"pass, ship: {meta}")
        # The item itself can keep Tiago in.
        item("0003", assignee="reviewer", shipMode="human")
        check("human mode" in refused(ana_items.verdict, "0003", "reviewer", "pass", approve=True), "item shipMode human ignored")
        item("0004", assignee="reviewer")
        check("only a pass" in refused(ana_items.verdict, "0004", "reviewer", "fail", approve=True), "a fail approved")
        check("pass or fail" in refused(ana_items.verdict, "0004", "reviewer", "maybe"), "an unknown verdict")
        item("0005", assignee="reviewer")
        check("no verdict" in refused(ana_items.approve, "0005"), "an unreviewed item approved")

        # The shipper's queue may be deferred on a soft stop; closing clears the assignee.
        meta = ana_items.defer(d, "0002", minutes=15, reason="dirty master")
        check(meta["state"] == "ready" and meta["dispatchAttempts"] == "1", f"defer on the ship queue: {meta}")
        check("assignee" not in ana_items.read(ana_items.close_item(d, "0002")), "close kept the assignee")

        # Through the command line.
        env = {**os.environ, "ANA_AGENT": "worker", "ANA_RUN_DIR": "/x/runs/20261130-1300-worker"}
        item("0006")
        def cli(*words, who="worker"):
            return subprocess.run([sys.executable, str(BIN / "ana"), "issue", *words, "--dir", str(root)],
                                  env={**env, "ANA_AGENT": who}, capture_output=True, text=True)
        out = cli("take", "6")
        check(out.returncode == 0, f"cli take: {out.stderr}")
        out = cli("review", "6")
        check(out.returncode == 0 and "waiting for reviewer" in out.stdout, f"cli review: {out}")
        out = cli("verdict", "6", "pass", "--approve", who="reviewer")
        check(out.returncode == 0 and "waiting for shipper" in out.stdout, f"cli verdict: {out}")
        item("0007", reviewVerdict="pass", assignee="human")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "approve", "7", "--dir", str(root)],
                             env={k: v for k, v in env.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT")}, capture_output=True, text=True)
        check(out.returncode == 0 and "by human" in out.stdout and "waiting for shipper" in out.stdout, f"cli approve: {out}")
        check("approved (ready for shipper)" in (d / "0007-x.md").read_text(), "cli approve wrote no Log line")
        check("[0007](0007-x.md)" in (d / "index.md").read_text(), "cli approve did not update index.md")


def test_defer_after_offset() -> None:
    """`defer(after=)` converts an offset (or Z) to local time, keeps a naive value as given, and refuses an
    unreadable one (0163)."""
    from datetime import timezone
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "ready", "assignee": "worker"}, "\n"))
        for given in ("2099-01-09T09:00:00-03:00", "2099-01-09T12:00:00Z", "2099-01-09T23:00:00+11:00"):
            meta = ana_items.defer(d, "0001", after=given, reason="test")
            expected = datetime.fromisoformat(given).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
            check(meta["dispatchAfter"] == expected, f"{given} stored as {meta['dispatchAfter']}, not {expected}")
            check(ana_items.dispatch_after_local(meta["dispatchAfter"]) == ana_items.dispatch_after_local(given),
                  f"{given}: the stored value names another instant")
        meta = ana_items.defer(d, "0001", after=" 2099-01-09T09:00 ", reason="test")
        check(meta["dispatchAfter"] == "2099-01-09T09:00", f"a naive value was rewritten: {meta['dispatchAfter']}")
        try:
            ana_items.defer(d, "0001", after="tomorrow", reason="test")
            fail("defer accepted an unreadable --after")
        except ana_items.ItemError as err:
            check("invalid --after" in err.message, f"unreadable --after refused oddly: {err.message}")
        check(ana_items.dispatch_after_local("9999-12-31T23:59:59-12:00") is None, "an out-of-range offset was not dropped")
        check(ana_items.dispatch_after_local(None) is None and ana_items.dispatch_after_local("  ") is None, "empty read as a time")
        utc = datetime(2027, 1, 9, 12, tzinfo=timezone.utc)
        check(ana_items.dispatch_after_local("2027-01-09T12:00:00Z") == utc.astimezone().replace(tzinfo=None), "Z not read as UTC")


def test_approve_refused_in_run() -> None:
    """Approval is Tiago's: `ana issue approve` refuses inside a run, while the reviewer's verdict pass --approve still works."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        d.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"shipMode": "ship"}))
        body = "\n## Changelog\n\nAdds a clearer review handover.\n"
        (d / "0001-x.md").write_text(ana_items.dump({"id": "0001", "title": "X", "state": "ready", "assignee": "human",
                                                     "reviewVerdict": "pass"}, body))
        (d / "0002-y.md").write_text(ana_items.dump({"id": "0002", "title": "Y", "state": "ready", "assignee": "reviewer"}, body))
        base = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT", "ANA_DISPATCH_LOG")}
        in_run = {**base, "ANA_RUN_DIR": str(root / ".ana" / "runs" / "20261215-0900-worker")}

        def ana(env: dict, *words: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(BIN / "ana"), "issue", *words, "--dir", str(d)],
                                  env=env, capture_output=True, text=True)

        # Inside a run: refused before any write, and no option names a way around it.
        before = (d / "0001-x.md").read_bytes()
        out = ana(in_run, "approve", "1")
        check(out.returncode != 0 and "Tiago's approval" in out.stderr and "autopilot run" in out.stderr,
              f"approve inside a run not refused: {out}")
        check((d / "0001-x.md").read_bytes() == before, "a refused approve changed the item file")
        out = ana(in_run, "approve", "1", "--inbox", "ib-1")
        check(out.returncode != 0 and (d / "0001-x.md").read_bytes() == before, f"approve took --inbox: {out}")

        # An empty ANA_RUN_DIR counts as outside a run, as for ana issue start.
        out = ana({**base, "ANA_RUN_DIR": ""}, "approve", "1")
        check(out.returncode == 0, f"approve with an empty ANA_RUN_DIR refused: {out}")
        meta = ana_items.read(d / "0001-x.md")
        check((meta["approvedBy"], meta["assignee"], meta["state"]) == ("human", "shipper", "ready"), f"approve outside a run: {meta}")

        # Inside a run, the reviewer's verdict pass --approve still approves in ship mode.
        out = ana({**in_run, "ANA_AGENT": "reviewer"}, "verdict", "2", "pass", "--approve", "--as", "reviewer")
        check(out.returncode == 0, f"verdict pass --approve inside a run: {out}")
        meta = ana_items.read(d / "0002-y.md")
        check((meta["reviewVerdict"], meta["approved"], meta["approvedBy"], meta["state"], meta["assignee"])
              == ("pass", datetime.now().date().isoformat(), "agent", "ready", "shipper"), f"verdict approve in a run: {meta}")


def test_defer() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-x.md").write_text(ana_items.dump({
            "id": "0001", "title": "X", "state": "ready", "assignee": "shipper",
            "reviewVerdict": "pass", "approved": "2026-11-30", "approvedBy": "human",
        }, "\nbody\n"))

        def refused(fn, *args, **kwargs) -> str:
            try:
                fn(d, *args, **kwargs)
            except ana_items.ItemError as err:
                return err.message
            fail(f"{fn.__name__} was not refused")

        check("not in-progress" in refused(ana_items.defer, "0001", minutes=15, reason="dirty",
                                            allowed_states=("in-progress",)), "wrong state accepted")
        meta = ana_items.defer(d, "0001", minutes=15, reason="dirty master")
        check(meta["dispatchAttempts"] == "1", f"attempts: {meta}")
        check(meta["dispatchDeferReason"] == "dirty master", f"reason: {meta}")
        check(meta.get("dispatchAfter"), "dispatchAfter missing")
        check(meta["state"] == "ready", "state changed on defer")
        check("body" in (d / "0001-x.md").read_text(), "body lost")

        meta = ana_items.defer(d, "0001", minutes=30, reason="dirty master")
        check(meta["dispatchAttempts"] == "2", f"second defer attempts: {meta}")

        meta = ana_items.defer(d, "0001", minutes=15, reason="x", attempts=5)
        check(meta["dispatchAttempts"] == "5", f"--attempts override: {meta}")

        meta["resumeState"] = "ready"
        (d / "0001-x.md").write_text(ana_items.dump(meta, "\nbody\n"))
        path = ana_items.close_item(d, "0001")
        closed_meta = ana_items.read(path)
        for key in ("dispatchAfter", "dispatchAttempts", "dispatchDeferReason", "resumeState"):
            check(key not in closed_meta, f"close left {key}: {closed_meta}")

        env = {**os.environ, "ANA_AGENT": "shipper", "ANA_RUN_DIR": "/x/runs/20261130-1200-shipper"}
        (d / "0002-y.md").write_text(ana_items.dump({
            "id": "0002", "title": "Y", "state": "ready", "assignee": "shipper",
        }, "\n"))
        out = subprocess.run(
            [sys.executable, str(BIN / "ana"), "issue", "defer", "2",
             "--minutes", "15", "--reason", "dirty master", "--dir", str(d)],
            env=env, capture_output=True, text=True,
        )
        check(out.returncode == 0, f"cli defer failed: {out.stderr}")
        meta = ana_items.read(d / "0002-y.md")
        check(meta["dispatchAttempts"] == "1" and meta.get("dispatchAfter"), f"cli defer meta: {meta}")

        # A taken (in-progress) item may be deferred too: an agent takes it, then hits a temporary blocker.
        (d / "0003-z.md").write_text(ana_items.dump({
            "id": "0003", "title": "Z", "state": "ready", "assignee": "worker",
        }, "\n"))
        ana_items.take(d, "0003", "worker", "run-1")
        meta = ana_items.defer(d, "0003", minutes=15, reason="dev slot busy")
        check(meta["state"] == "in-progress" and meta["dispatchAttempts"] == "1" and meta.get("dispatchAfter"),
              f"defer on a taken item: {meta}")
        check(meta["dispatchDeferReason"] == "dev slot busy", f"defer reason: {meta}")


def test_split_and_close() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0001-big.md").write_text(ana_items.dump({"id": "0001", "title": "Big", "state": "in-progress",
                                                         "assignee": "project-manager", "takenBy": "r1"}, "\nthe why\n"))
        a = ana_items.new_item(d, "part-a", "Part A", state="ready", parent="1", assignee="worker")
        meta = ana_items.read(a)
        check(meta["parent"] == "0001" and meta["assignee"] == "worker" and meta["state"] == "ready", f"part wrong: {meta}")
        parent = ana_items.read(d / "0001-big.md")
        check(parent["state"] == "split" and "assignee" not in parent and "takenBy" not in parent, f"parent not split: {parent}")
        check("the why" in (d / "0001-big.md").read_text(), "the parent's body was lost")
        b = ana_items.new_item(d, "part-b", "Part B", parent="0001")
        check(ana_items.finished_splits(d) == [] and ana_items.split_problems(d) == [], "an unfinished split flagged")
        ana_items.close_item(d, "0002")
        check(ana_items.finished_splits(d) == [], "split finished with a part still open")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "close", "3", "--dir", str(d)], capture_output=True, text=True)
        check(out.returncode == 0, f"cli close failed: {out.stderr}")
        check((d / "closed" / "0003-part-b.md").is_file() and (d / "closed" / "0001-big.md").is_file(), "the last part did not close its split")
        check(ana_items.read(d / "closed" / "0001-big.md")["state"] == "done", "the closed split is not done")
        try:
            ana_items.new_item(d, "late", "Late part", parent="0001")
            fail("a part was filed under a closed parent")
        except ana_items.ItemError:
            pass
        # What the index flags: an empty split, a part whose parent is gone, a finished split left open.
        (d / "0010-empty.md").write_text(ana_items.dump({"id": "0010", "title": "Empty", "state": "split"}, "\n"))
        (d / "0011-orphan.md").write_text(ana_items.dump({"id": "0011", "title": "Orphan", "state": "ready", "parent": "0099"}, "\n"))
        (d / "0012-left.md").write_text(ana_items.dump({"id": "0012", "title": "Left", "state": "split"}, "\n"))
        (d / "closed-0013-done-part.md").write_text(ana_items.dump({"id": "0013", "title": "P", "state": "done", "parent": "0012"}, "\n"))
        problems = " | ".join(ana_items.split_problems(d))
        check("split 0010: no item" in problems and "0011: its parent 0099" in problems and "split 0012: all its parts are done" in problems,
              f"index problems wrong: {problems}")
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "index", "--dir", str(d)], capture_output=True, text=True)
        check(out.returncode == 0 and "split 0012" in out.stderr, f"index did not flag the finished split: {out}")


def test_close_moves_into_closed_dir() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0004-thing.md").write_text(ana_items.dump({"id": "0004", "title": "Thing", "state": "ready",
                                                          "assignee": "reviewer", "branch": "b"}, "\nbody kept\n"))
        path = ana_items.close_item(d, "4")
        check(path == d / "closed" / "0004-thing.md", f"closed to the wrong path: {path}")
        check(not (d / "0004-thing.md").exists() and not list(d.glob("closed-*")), "the open file or a closed- file is left")
        meta, body = ana_items.parse(path.read_text())
        check(meta == {"id": "0004", "title": "Thing", "state": "done", "branch": "b", "closedAs": "completed"}
              and body == "\nbody kept\n", f"closed file wrong: {meta}")
        (d / "0003-later.md").write_text(ana_items.dump({"id": "0003", "title": "Later", "state": "backlog"}, "\n"))
        check(ana_items.read(ana_items.close_item(d, "3", "deferred"))["closedAs"] == "deferred", "closed as deferred lost")
        try:
            ana_items.close_item(d, "4", "abandoned")
            fail("an unknown closedAs was accepted")
        except ana_items.ItemError as err:
            check("not one of" in err.message, err.message)
        check(ana_items.new_item(d, "next", "Next").name == "0005-next.md", "a closed/ file's number not counted")
        (d / "closed" / "0005-next.md").write_text(ana_items.dump({"id": "0005", "title": "Same", "state": "done"}, "\n"))
        check(ana_items.duplicate_ids(d) == {"0005": ["0005-next.md", "closed/0005-next.md"]}, f"duplicate in closed/ missed: {ana_items.duplicate_ids(d)}")
        (d / "closed" / "0005-next.md").unlink()
        ana_items.write_index(d)
        closed_part = (d / "index.md").read_text().split("## Closed")[1]
        check("[0004](closed/0004-thing.md)" in closed_part, f"index does not link into closed/: {closed_part}")
        try:
            ana_items.find(d, "0004")
            fail("find returned a closed item")
        except ana_items.ItemError:
            pass


def test_move_closed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        (d / "0003-open.md").write_text(ana_items.dump({"id": "0003", "title": "Open", "state": "ready"}, "\n"))
        (d / "closed-0001-old.md").write_text(ana_items.dump({"id": "0001", "title": "Old", "state": "done"}, "\nold body\n"))
        (d / "closed-0002-clash.md").write_text(ana_items.dump({"id": "0002", "title": "Clash", "state": "done"}, "\n"))
        (d / "deferred-0004-later.md").write_text(ana_items.dump({"id": "0004", "title": "Later", "state": "done",
                                                                "closedAs": "deferred"}, "\n"))
        (d / "closed").mkdir()
        clash = ana_items.dump({"id": "0002", "title": "Already closed", "state": "done"}, "\nsomeone else's\n")
        (d / "closed" / "0002-clash.md").write_text(clash)
        (d / "index.md").write_text("# Issues\n\nHand notes.\n")

        preview = ana_items.move_closed(d, dry=True)
        check(preview == [f"move {d / 'closed-0001-old.md'} -> {d / 'closed' / '0001-old.md'}",
                          f"WARNING: {d / 'closed-0002-clash.md'} not moved; {d / 'closed' / '0002-clash.md'} exists"],
              f"preview wrong: {preview}")
        check((d / "closed-0001-old.md").is_file() and not (d / "closed" / "0001-old.md").exists(), "the preview moved a file")

        check(ana_items.move_closed(d) == preview, "apply did not report what the preview did")
        check(not (d / "closed-0001-old.md").exists(), "the old closed- file is left")
        check(ana_items.parse((d / "closed" / "0001-old.md").read_text())[1] == "\nold body\n", "the moved file changed")
        check((d / "closed-0002-clash.md").is_file() and (d / "closed" / "0002-clash.md").read_text() == clash,
              "a taken destination was overwritten")
        check((d / "deferred-0004-later.md").is_file(), "a deferred file moved")
        index = (d / "index.md").read_text()
        check("Hand notes." in index and "[0001](closed/0001-old.md)" in index, f"index not regenerated: {index}")
        check(ana_items.move_closed(d)[0].startswith("WARNING:") and len(ana_items.move_closed(d)) == 1, "a second run did more")

        # The project update previews it for each project, and applies it.
        root = d / "project"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (issues / "closed-0007-done.md").write_text(ana_items.dump({"id": "0007", "title": "Done", "state": "done"}, "\n"))
        out = subprocess.run([sys.executable, str(SCRIPTS / "apply-ana-project"), "--root", str(root), "--layout", "wrapper", "--dry-run"],
                             capture_output=True, text=True)
        check(out.returncode == 0 and f"WOULD move {issues / 'closed-0007-done.md'} -> {issues / 'closed' / '0007-done.md'}" in out.stdout,
              f"apply-ana-project does not preview the move: {out.stdout}{out.stderr}")
        check((issues / "closed-0007-done.md").is_file(), "the apply preview moved a file")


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
            "0003-open.md": "backlog", "closed-0001-done.md": "done", "deferred-0002-later.md": "done",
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


def test_append_log() -> None:
    created = ana_items.append_log("\n# 0001 — T\n\n**Summary:** s.\n", "human", "marked ready", today="2026-12-10")
    check(created == "\n# 0001 — T\n\n**Summary:** s.\n\n## Log\n\n- 2026-12-10 — human — marked ready\n",
          f"missing Log created wrong: {created!r}")
    appended = ana_items.append_log(created, "worker", "finished", today="2026-12-11")
    check(appended.endswith("- 2026-12-10 — human — marked ready\n- 2026-12-11 — worker — finished\n"),
          f"append to end wrong: {appended!r}")
    empty_section = ana_items.append_log("\n# 0001 — T\n\n## Log\n\n", "human", "first", today="2026-12-10")
    check(empty_section == "\n# 0001 — T\n\n## Log\n\n- 2026-12-10 — human — first\n",
          f"append to empty Log wrong: {empty_section!r}")
    middle = ana_items.append_log(
        "\n# 0001 — T\n\n## Log\n\n- 2026-12-09 — pm — split\n\n## Hand-over to worker (2026-12-09)\n\nDo it.\n",
        "human",
        "marked ready",
        today="2026-12-10",
    )
    expected = (
        "\n# 0001 — T\n\n## Log\n\n- 2026-12-09 — pm — split\n- 2026-12-10 — human — marked ready\n\n"
        "## Hand-over to worker (2026-12-09)\n\nDo it.\n"
    )
    check(middle == expected, f"append to middle Log wrong: {middle!r}")


def test_ready_and_backlog() -> None:
    import json

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        runs = root / ".ana" / "runs"
        d.mkdir(parents=True)
        runs.mkdir(parents=True)

        def write(number: str, state: str, **extra) -> Path:
            p = d / f"{number}-item.md"
            p.write_text(ana_items.dump({"id": number, "title": f"Item {number}", "state": state, **extra}, "\n**Summary:** s.\n"))
            return p

        def refused(fn, *args, **kwargs) -> str:
            try:
                fn(d, *args, **kwargs)
            except ana_items.ItemError as err:
                return err.message
            fail(f"{fn.__name__}{args} was not refused")

        # ready: backlog -> ready (default worker), clears stale fields, writes Log and index.md.
        write(
            "0001", "backlog", priority="2", takenBy="old-run",
            dispatchAfter="2026-12-01T00:00:00", dispatchAttempts="2",
            dispatchDeferReason="busy", resumeState="review",
        )
        meta = ana_items.ready(d, "1", today="2026-12-10")
        check((meta["state"], meta["assignee"], meta["priority"]) == ("ready", "worker", "2"), f"ready wrong: {meta}")
        for key in ("takenBy", "dispatchAfter", "dispatchAttempts", "dispatchDeferReason", "resumeState"):
            check(key not in meta, f"ready kept stale {key}: {meta}")
        text = (d / "0001-item.md").read_text()
        check("- 2026-12-10 — human — marked ready (assignee: worker)" in text, f"ready Log missing: {text}")
        check("| [0001](0001-item.md) | Item 0001 | ready | alongside | worker |" in (d / "index.md").read_text(),
              "ready did not update index.md")

        # ready refusals: ready, in-progress, split, done (open or in closed/), empty assignee.
        check("not backlog" in refused(ana_items.ready, "0001"), "ready accepted already-ready item")
        write("0002", "in-progress", assignee="worker", takenBy="r1")
        check("not backlog" in refused(ana_items.ready, "0002"), "ready accepted in-progress item")
        write("0003", "split")
        check("not backlog" in refused(ana_items.ready, "0003"), "ready accepted split item")
        write("0004", "done")
        check("not backlog" in refused(ana_items.ready, "0004"), "ready accepted done item")
        write("0005", "backlog")
        ana_items.close_item(d, "0005")
        check("no open file" in refused(ana_items.ready, "0005"), "ready accepted closed/ item")
        write("0006", "backlog")
        check("non-empty assignee" in refused(ana_items.ready, "0006", assignee="  "), "ready accepted empty assignee")

        # backlog: ready -> backlog, clears assignee, handedBy, takenBy, defer/resume fields, writes Log and index.md.
        write(
            "0007", "ready", assignee="reviewer", handedBy="worker", takenBy="old-run",
            dispatchAfter="2026-12-01T00:00:00", dispatchAttempts="1",
            dispatchDeferReason="dirty", resumeState="ready", priority="1",
        )
        meta = ana_items.backlog(d, "7", today="2026-12-10")
        check((meta["state"], meta["priority"]) == ("backlog", "1"), f"backlog wrong: {meta}")
        for key in ("assignee", "handedBy", "takenBy", "dispatchAfter", "dispatchAttempts",
                    "dispatchDeferReason", "resumeState"):
            check(key not in meta, f"backlog kept {key}: {meta}")
        check("- 2026-12-10 — human — moved to backlog" in (d / "0007-item.md").read_text(), "backlog Log missing")
        check("| [0007](0007-item.md) | Item 0007 | backlog | alongside |  |" in (d / "index.md").read_text(),
              "backlog did not update index.md")

        # backlog refusals: split, done, backlog, interactive session, live run.
        check("not ready or in-progress" in refused(ana_items.backlog, "0003"), "backlog accepted split")
        check("not ready or in-progress" in refused(ana_items.backlog, "0004"), "backlog accepted done")
        check("no open file" in refused(ana_items.backlog, "0005"), "backlog accepted closed/")
        check("not ready or in-progress" in refused(ana_items.backlog, "0007"), "backlog accepted backlog")

        write("0008", "in-progress", assignee="interactive-session", takenBy="sess-1")
        check("interactive session" in refused(ana_items.backlog, "0008"), "backlog moved interactive-session item")

        live_run = "20261210-0100-worker"
        (runs / live_run).mkdir()
        (runs / live_run / "meta.json").write_text(json.dumps({"pid": os.getpid()}))
        write("0009", "in-progress", assignee="worker", takenBy=live_run)
        check("live run" in refused(ana_items.backlog, "0009"), "backlog moved live-run item")

        # The run that holds the item may move it itself; another run may not; the hand-over count goes.
        check("live run" in refused(ana_items.backlog, "0009", run="other-run"), "backlog moved item for a run that does not hold it")
        check("live run" in refused(ana_items.backlog, "0009", run=""), "backlog treated an empty run as the holder")
        write("0013", "in-progress", assignee="issue-writer", takenBy=live_run, handoffs="2", handedBy="project-manager")
        check("live run" in refused(ana_items.backlog, "0013", run="run-x"), "backlog moved item for run-x")
        meta = ana_items.backlog(d, "0013", by="issue-writer", today="2026-12-10", run=live_run)
        check(meta["state"] == "backlog" and "handoffs" not in meta and "takenBy" not in meta, f"own-run backlog wrong: {meta}")
        check("- 2026-12-10 — issue-writer — moved to backlog" in (d / "0013-item.md").read_text(), "own-run backlog Log missing")
        write("0014", "in-progress", assignee="interactive-session", takenBy=live_run)
        check("interactive session" in refused(ana_items.backlog, "0014", run=live_run), "run moved an interactive-session item")
        write("0015", "ready", assignee="worker", handoffs="3")
        check("handoffs" not in ana_items.backlog(d, "0015", today="2026-12-10"), "backlog kept handoffs on a ready item")

        # backlog allows stale in-progress: run exited (exit_code), ended in meta, dead pid, or missing run dir.
        (runs / live_run / "exit_code").write_text("0\n")
        meta = ana_items.backlog(d, "0009", today="2026-12-10")
        check(meta["state"] == "backlog" and "takenBy" not in meta, f"exited run item stayed in-progress: {meta}")

        ended_run = "20261210-0101-worker"
        (runs / ended_run).mkdir()
        (runs / ended_run / "meta.json").write_text(json.dumps({"pid": os.getpid(), "ended": "2026-12-10T01:02:00"}))
        write("0010", "in-progress", assignee="worker", takenBy=ended_run)
        check(ana_items.backlog(d, "0010", today="2026-12-10")["state"] == "backlog", "ended run item refused")

        dead_run = "20261210-0102-worker"
        (runs / dead_run).mkdir()
        (runs / dead_run / "meta.json").write_text(json.dumps({"pid": 99999999}))
        write("0011", "in-progress", assignee="worker", takenBy=dead_run)
        check(ana_items.backlog(d, "0011", today="2026-12-10")["state"] == "backlog", "dead-pid run item refused")

        write("0012", "in-progress", assignee="worker", takenBy="missing-run")
        check(ana_items.backlog(d, "0012", today="2026-12-10")["state"] == "backlog", "missing-run item refused")

        # Through the command line.
        def cli(*words: str):
            return subprocess.run([sys.executable, str(BIN / "ana"), "issue", *words, "--dir", str(root)],
                                  capture_output=True, text=True)

        out = cli("ready", "6", "--assignee", "reviewer")
        check(out.returncode == 0 and "0006 ready, waiting for reviewer" in out.stdout, f"cli ready failed: {out}")
        check(ana_items.read(d / "0006-item.md")["assignee"] == "reviewer", "cli ready assignee wrong")
        out = cli("ready", "6")
        check(out.returncode == 1 and "not backlog" in out.stderr, f"cli ready twice not refused: {out}")
        out = cli("backlog", "6")
        check(out.returncode == 0 and "0006 moved to backlog" in out.stdout, f"cli backlog failed: {out}")
        check("assignee" not in ana_items.read(d / "0006-item.md"), "cli backlog left assignee")
        out = cli("backlog", "8")
        check(out.returncode == 1 and "interactive session" in out.stderr, f"cli backlog live session not refused: {out}")
        cli_run = "20261210-0103-issue-writer"
        (runs / cli_run).mkdir()
        (runs / cli_run / "meta.json").write_text(json.dumps({"pid": os.getpid()}))
        write("0016", "in-progress", assignee="issue-writer", takenBy=cli_run, handoffs="1")
        env = {**os.environ, "ANA_AGENT": "issue-writer", "ANA_RUN_DIR": str(runs / "other-run")}
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "backlog", "16", "--dir", str(root)],
                             capture_output=True, text=True, env=env)
        check(out.returncode == 1 and "live run" in out.stderr, f"cli backlog from another run not refused: {out}")
        env["ANA_RUN_DIR"] = str(runs / cli_run)
        out = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "backlog", "16", "--dir", str(root)],
                             capture_output=True, text=True, env=env)
        check(out.returncode == 0, f"cli backlog from the holding run failed: {out}")
        check("— issue-writer — moved to backlog" in (d / "0016-item.md").read_text(), "cli backlog did not log the agent")


def test_dependencies() -> None:
    by_id = {
        "0001": {"id": "0001", "state": "in-progress"},
        "0002": {"id": "0002", "state": "ready", "reviewVerdict": "fail"},
        "0003": {"id": "0003", "state": "ready", "reviewVerdict": "pass"},
        "0004": {"id": "0004", "state": "done", "closedAs": "completed"},
        "0005": {"id": "0005", "state": "done", "closedAs": "discarded", "reviewVerdict": "pass"},
    }
    held_ship = ana_items.unshipped_dependencies({"dependsOn": "0001, 0003, 0004"}, by_id)
    check(held_ship == [("0001", "open"), ("0003", "open")], f"ship dep check wrong: {held_ship}")
    check(ana_items.dependency_reason("0010", held_ship) == "0010 waits on 0001, 0003", "ship reason wrong")

    held_work = ana_items.unshipped_dependencies({"dependsOn": "0001, 0002, 0003, 0004"}, by_id, past_review=True)
    check(held_work == [("0001", "unreviewed"), ("0002", "unreviewed")], f"past-review dep check wrong: {held_work}")
    check(ana_items.dependency_reason("0010", held_work) == "0010 waits on 0001, 0002 (not yet past review)",
          f"past-review reason wrong: {ana_items.dependency_reason('0010', held_work)}")

    held_dead = ana_items.unshipped_dependencies({"dependsOn": "0005, 0099"}, by_id, past_review=True)
    check(held_dead == [("0005", "discarded"), ("0099", "missing")], f"dead dep check wrong: {held_dead}")
    reason = ana_items.dependency_reason("0010", held_dead)
    check("0005 (closed as discarded)" in reason and "0099 (has no file)" in reason and "which will not ship" in reason,
          f"dead reason wrong: {reason}")


def test_metadata_cli_and_validation() -> None:
    ana_cli = BIN / "ana"

    def make_project(tmp: Path) -> tuple[Path, Path]:
        root = tmp / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "agents").mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        ana_rules.ensure_boundaries(root)
        ana_rules.ensure(root)
        registry = tmp / "registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{"path": str(root), "name": "proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-10"}],
        }))
        return root, registry

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        root, registry = make_project(tmp)
        issues = root / ".ana" / "issues"

        # Existing issues with omitted type/priority/size still validate.
        (issues / "0001-legacy.md").write_text(ana_items.dump(
            {"id": "0001", "title": "Legacy", "state": "backlog", "severity": "medium", "tags": "cli"},
            "\n# 0001 — Legacy\n",
        ))

        for command in (
            [str(ana_cli), "issue", "new", "empty-severity", "Empty severity", "--dir", str(root)],
            [str(SCRIPTS / "ana_items.py"), "new", str(issues), "empty-direct", "Empty severity"],
        ):
            proc = subprocess.run(
                [sys.executable, *command, "--severity", ""], capture_output=True, text=True,
            )
            check(proc.returncode == 0, f"empty severity failed: {proc.stderr}")
            check("severity" not in ana_items.read(Path(proc.stdout.strip())), "empty severity was stored")

        # Every valid type, priority (0-4), and size (1, 2, 3, 5, 8, 13) creates, reads, and validates.
        for item_type in ("bug", "enhancement", "feature", "task", "epic"):
            proc = subprocess.run(
                [sys.executable, str(ana_cli), "issue", "new", f"t-{item_type}", f"Type {item_type}",
                 "--type", item_type, "--severity", "low", "--dir", str(root)],
                capture_output=True, text=True,
            )
            check(proc.returncode == 0, f"cli new --type {item_type} failed: {proc.stderr}")
            meta = ana_items.read(Path(proc.stdout.strip()))
            check(meta["type"] == item_type and meta["severity"] == "low", f"type round-trip wrong: {meta}")

        for priority in ("0", "1", "2", "3", "4"):
            proc = subprocess.run(
                [sys.executable, str(ana_cli), "issue", "new", f"p-{priority}", f"Priority {priority}",
                 "--priority", priority, "--dir", str(root)],
                capture_output=True, text=True,
            )
            check(proc.returncode == 0, f"cli new --priority {priority} failed: {proc.stderr}")
            meta = ana_items.read(Path(proc.stdout.strip()))
            check(meta.get("priority") == priority, f"priority {priority!r} round-trip wrong: {meta}")

        for size in ("1", "2", "3", "5", "8", "13"):
            proc = subprocess.run(
                [sys.executable, str(ana_cli), "issue", "new", f"s-{size}", f"Size {size}",
                 "--size", size, "--dir", str(root)],
                capture_output=True, text=True,
            )
            check(proc.returncode == 0, f"cli new --size {size} failed: {proc.stderr}")
            meta = ana_items.read(Path(proc.stdout.strip()))
            check(meta.get("size") == size, f"size {size!r} round-trip wrong: {meta}")

        # Also check ana_items.py direct CLI and combined KEY_ORDER.
        direct = subprocess.run(
            [sys.executable, str(SCRIPTS / "ana_items.py"), "new", str(issues), "combo", "Combined",
             "--type", "bug", "--severity", "high", "--priority", "0", "--size", "13"],
            capture_output=True, text=True,
        )
        check(direct.returncode == 0, f"ana_items.py new failed: {direct.stderr}")
        combo_path = Path(direct.stdout.strip())
        combo_text = combo_path.read_text()
        check(
            combo_text.index("type:") < combo_text.index("severity:") < combo_text.index("priority:") < combo_text.index("size:"),
            f"metadata key order wrong: {combo_text}",
        )
        check(ana_items.read(combo_path)["priority"] == "0", "priority 0 lost on read")

        valid = subprocess.run(
            [sys.executable, str(ana_cli), "validate", "--json", "--dir", str(root), "--registry", str(registry)],
            capture_output=True, text=True,
        )
        check(valid.returncode == 0 and json.loads(valid.stdout)["ok"] is True,
              f"validate failed on valid/legacy issues: {valid.stdout}{valid.stderr}")

        dependent = ana_items.new_item(issues, "dependent", "Dependent")
        meta, body = ana_items.parse(dependent.read_text())
        meta.update(dependsOn="0001", dependsWhy="0009: x; oops")
        dependent.write_text(ana_items.dump(meta, body))
        validated = subprocess.run(
            [sys.executable, str(ana_cli), "validate", "--json", "--dir", str(root), "--registry", str(registry)],
            capture_output=True, text=True,
        )
        result = json.loads(validated.stdout)
        check(validated.returncode == 0 and result["ok"] is True and result["problems"] == [],
              f"optional dependency metadata blocked validation: {validated.stdout}{validated.stderr}")
        messages = [warning["message"] for warning in result["warnings"] if warning["ref"] == dependent.name]
        check(len(messages) == 2 and any("0009" in message and "dependsOn" in message for message in messages)
              and any("oops" in message and "NNNN: <reason>" in message for message in messages), messages)

        # Invalid, blank explicit, and out-of-range values are rejected on creation without writing files.
        before_count = len(list(issues.glob("*.md")))
        bad_flags = [
            ("--type", "chore"),
            ("--type", "Bug"),
            ("--type", ""),
            ("--type", "   "),
            ("--priority", "-1"),
            ("--priority", "5"),
            ("--priority", "01"),
            ("--priority", "urgent"),
            ("--priority", ""),
            ("--priority", "  "),
            ("--size", "0"),
            ("--size", "4"),
            ("--size", "21"),
            ("--size", "-1"),
            ("--size", "large"),
            ("--size", ""),
            ("--size", "  "),
        ]
        for flag, val in bad_flags:
            proc = subprocess.run(
                [sys.executable, str(ana_cli), "issue", "new", "bad-item", "Bad item", flag, val, "--dir", str(root)],
                capture_output=True, text=True,
            )
            check(proc.returncode != 0 and proc.stderr.strip(),
                  f"cli issue new accepted {flag} {val!r}: {proc.stdout}{proc.stderr}")
        check(len(list(issues.glob("*.md"))) == before_count, "rejected creation wrote an issue file")

        # Reading and validating reject invalid, blank explicit, and out-of-range frontmatter values.
        bad_meta_cases = [
            ("type", ""),
            ("type", "chore"),
            ("priority", ""),
            ("priority", "-1"),
            ("priority", "5"),
            ("priority", "P0"),
            ("size", ""),
            ("size", "4"),
            ("size", "21"),
            ("size", "medium"),
        ]
        bad_file = issues / "0099-bad.md"
        for field, val in bad_meta_cases:
            bad_file.write_text(f"---\nid: \"0099\"\ntitle: Bad\nstate: backlog\n{field}: \"{val}\"\n---\n\nbody\n")
            try:
                ana_items.read(bad_file)
            except ana_items.ItemError as err:
                check(field in err.message, f"read error omitted {field}: {err.message}")
            else:
                fail(f"ana_items.read accepted {field}={val!r}")
            out = subprocess.run(
                [sys.executable, str(ana_cli), "validate", "--json", "--dir", str(root), "--registry", str(registry)],
                capture_output=True, text=True,
            )
            check(out.returncode == 1, f"validate accepted {field}={val!r}: {out.stdout}")
            problems = json.loads(out.stdout)["problems"]
            check(any(p["ref"] == "0099-bad.md" and field in p["message"] for p in problems),
                  f"validate did not name file and {field}: {problems}")


def test_priority_sorting_and_cli_help() -> None:
    ana_cli = BIN / "ana"
    with tempfile.TemporaryDirectory() as tmp_str:
        root = Path(tmp_str) / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)

        def write(item_id: str, slug: str, state: str, priority: str | None = None) -> None:
            meta = {"id": item_id, "title": f"Item {item_id}", "state": state}
            if state in ("ready", "in-progress"):
                meta["assignee"] = "worker"
            if priority is not None:
                meta["priority"] = priority
            (issues / f"{item_id}-{slug}.md").write_text(ana_items.dump(meta, "\n"))

        # Unset priority gets lowest IDs to verify priority sorts before ID within each group.
        write("0001", "ready-unset", "ready")
        write("0002", "ready-p4", "ready", "4")
        write("0003", "ready-p2", "ready", "2")
        write("0004", "ready-p0", "ready", "0")
        write("0005", "ready-p1", "ready", "1")
        write("0006", "prog-unset", "in-progress")
        write("0007", "prog-p0", "in-progress", "0")
        write("0008", "back-unset", "backlog")
        write("0009", "back-p3", "backlog", "3")
        write("0010", "back-p0", "backlog", "0")

        listed = subprocess.run([sys.executable, str(ana_cli), "issues", "--dir", str(root)],
                                capture_output=True, text=True)
        check(listed.returncode == 0, f"ana issues failed: {listed.stderr}")
        got_ids = [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]
        expected_ids = ["0004", "0005", "0003", "0002", "0001", "0007", "0006", "0010", "0009", "0008"]
        check(got_ids == expected_ids, f"priority sort order wrong: got {got_ids}, expected {expected_ids}")

        report = ana_status.collect_status(root, issues, inbox_lookup=lambda _eid: {"state": "open"})
        worker_ids = [item["id"] for item in report["buckets"]["forWorker"]["items"]]
        check(worker_ids == ["0007", "0006", "0004", "0005", "0003", "0002", "0001"],
              f"status worker bucket sort wrong: {worker_ids}")
        backlog_ids = [item["id"] for item in report["buckets"]["remainder"]["items"]]
        check(backlog_ids == ["0010", "0009", "0008"], f"status backlog sort wrong: {backlog_ids}")

    for cmd in (
        [sys.executable, str(ana_cli), "issue", "new", "--help"],
        [sys.executable, str(SCRIPTS / "ana_items.py"), "new", "--help"],
    ):
        help_proc = subprocess.run(cmd, capture_output=True, text=True)
        check(help_proc.returncode == 0, f"help failed for {cmd}: {help_proc.stderr}")
        help_text = " ".join(help_proc.stdout.lower().split())
        check("impact" in help_text, f"help missing severity impact description: {help_proc.stdout}")
        check("urgency" in help_text and "0 most urgent" in help_text,
              f"help missing priority urgency (0 most urgent) description: {help_proc.stdout}")
        check("effort" in help_text and "13 signals a split" in help_text,
              f"help missing size effort (13 signals a split) description: {help_proc.stdout}")
        for item_type in ("bug", "enhancement", "feature", "task", "epic"):
            check(item_type in help_text, f"help missing type {item_type}: {help_proc.stdout}")

    check(ana_items.priority_sort_key({"priority": "²"}) == (1, 0),
          "priority_sort_key did not treat non-ASCII digit as unset")


def test_migrate_priorities() -> None:
    with tempfile.TemporaryDirectory() as tmp_str:
        root = Path(tmp_str) / "proj"
        issues = root / ".ana" / "issues"
        closed = issues / "closed"
        closed.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))

        open_legacy = issues / "0001-open-legacy.md"
        original = (
            "---\r\ntitle: 'Open legacy'\r\nid: 0001\r\nstate: backlog\r\n"
            "\r\n# Historical priority\r\npriority:  '5'  \r\n"
            "---\r\n\r\n# 0001 — Open legacy\r\npriority: 5\r\n"
        ).encode()
        open_legacy.write_bytes(original)
        (closed / "0002-closed-legacy.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Closed legacy", "state": "done", "priority": "7"},
            "\n# 0002 — Closed legacy\n",
        ))
        (issues / "0003-valid.md").write_text(ana_items.dump(
            {"id": "0003", "title": "Valid", "state": "ready", "assignee": "worker", "priority": "4"},
            "\n# 0003 — Valid\n",
        ))

        preview = ana_items.migrate_priorities(issues, dry=True)
        check(len(preview) == 2 and all("-> '4'" in line for line in preview),
              f"migrate_priorities dry-run unexpected: {preview}")
        check(ana_items.parse((issues / "0001-open-legacy.md").read_text())[0]["priority"] == "5",
              "dry-run modified file")

        registry = Path(tmp_str) / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": []}))
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "apply-ana-project"),
             "--root", str(root), "--layout", "local", "--registry", str(registry)],
            capture_output=True, text=True,
        )
        check(proc.returncode == 0, f"apply-ana-project failed: {proc.stdout}{proc.stderr}")
        check(ana_items.read(issues / "0001-open-legacy.md")["priority"] == "4", "open legacy not clamped")
        check(open_legacy.read_bytes() == original.replace("priority:  '5'  \r\n".encode(), 'priority: "4"\r\n'.encode()),
              f"migration changed text outside the priority line: {open_legacy.read_bytes()!r}")
        check(ana_items.read(closed / "0002-closed-legacy.md")["priority"] == "4", "closed legacy not clamped")
        check(ana_items.read(issues / "0003-valid.md")["priority"] == "4", "valid priority altered")
        check(ana_items.migrate_priorities(issues, dry=True) == [], "migrate_priorities not idempotent")

        # Review of 2026-12-11: padding inside the quotes, and leading zeros, must come out readable.
        for n, (written, want) in enumerate([("' 5 '", "4"), ("\" 3\"", "3"), ("'07'", "4"), ("02", "2"), ("'4 '", "4"),
                                             ("'\u00a03\u00a0'", "3"), ("\t'5'\t", "4"), ("'+3'", "+3"), ("high", "high"),
                                             ("''", ""), ("'3_0'", "3_0"), ("'²'", "²")], start=10):
            path = issues / f"00{n}-padded.md"
            path.write_text(f"---\nid: \"00{n}\"\ntitle: Padded\nstate: backlog\npriority: {written}\nseverity: low\n---\n\n# 00{n} — Padded\n")
        actions = ana_items.migrate_priorities(issues)
        check(not any(a.startswith("WARNING") for a in actions), f"padded migration warned: {actions}")
        for n, (written, want) in enumerate([("' 5 '", "4"), ("\" 3\"", "3"), ("'07'", "4"), ("02", "2"), ("'4 '", "4"),
                                             ("'\u00a03\u00a0'", "3"), ("\t'5'\t", "4"), ("'+3'", "+3"), ("high", "high"),
                                             ("''", ""), ("'3_0'", "3_0"), ("'²'", "²")], start=10):
            path = issues / f"00{n}-padded.md"
            meta = ana_items.read(path)
            if want.isascii() and want.isdigit() and want in ana_items.PRIORITIES:
                check(meta.get("priority") == want, f"{written} did not become readable {want}: {path.read_text()}")
            else:
                check("priority" not in meta and meta.get("legacyPriority") == want,
                      f"{written} not kept as legacyPriority {want!r}: {path.read_text()}")
            check("severity: low\n" in path.read_text(), "migration changed another key")
        check(ana_items.migrate_priorities(issues, dry=True) == [], "padded migration not idempotent")

    # Review of 2026-12-11: one upgrade migrates an item that needs both the priority and the state fixed.
    with tempfile.TemporaryDirectory() as tmp_str:
        root = Path(tmp_str) / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        both = issues / "0001-legacy.md"
        both.write_text("---\nid: \"0001\"\ntitle: Legacy\nstate: proposed\npriority: ' 5 '\n---\n\n# 0001 — Legacy\n")
        # Review of 2026-12-11: with an existing index, in a git project, the one run also advances the registry.
        (issues / "index.md").write_text("# Issues\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        registry = Path(tmp_str) / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": []}))
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "apply-ana-project"),
             "--root", str(root), "--layout", "local", "--registry", str(registry)],
            capture_output=True, text=True,
        )
        check(proc.returncode == 0 and "WARNING" not in proc.stdout, f"combined upgrade failed or warned: {proc.stdout}{proc.stderr}")
        meta = ana_items.read(both)
        check(meta["priority"] == "4" and meta["state"] not in ana_items.OLD_STATES,
              f"combined upgrade left the item half migrated: {both.read_text()}")
        check("0001" in (issues / "index.md").read_text(), "index not regenerated after the migrations")
        entries = json.loads(registry.read_text())["projects"]
        check(entries and entries[0]["appliedVersion"] == 1, f"registry not advanced: {entries}")

    # Review of 2026-12-11: shadowed priority lines, a backslash in an archived value, and an existing
    # legacyPriority, each in an indexed upgrade that must finish in one run and keep the values.
    cases = [
        ("priority: 7\npriority: high\n", {"legacyPriority": "high"}, ("priority",)),
        ("priority: high\npriority: 7\n", {"priority": "4"}, ("legacyPriority",)),
        ("priority: 'P\\1: old'\n", {"legacyPriority": "P\\1: old"}, ("priority",)),
        ("legacyPriority: imported\npriority: high\n", {"legacyPriority": "imported", "legacyPriority2": "high"}, ("priority",)),
    ]
    for front, want, absent in cases:
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str) / "proj"
            issues = root / ".ana" / "issues"
            issues.mkdir(parents=True)
            (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
            (issues / "index.md").write_text("# Issues\n")
            item = issues / "0001-legacy.md"
            item.write_text(f"---\nid: \"0001\"\ntitle: Legacy\nstate: backlog\n{front}---\n\n# 0001 — Legacy\n")
            raw_before = ana_items.parse(item.read_text())[0]
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            registry = Path(tmp_str) / "registry.json"
            registry.write_text(json.dumps({"protocolVersion": 1, "projects": []}))
            proc = subprocess.run([sys.executable, str(SCRIPTS / "apply-ana-project"), "--root", str(root), "--layout", "local",
                                   "--registry", str(registry)], capture_output=True, text=True)
            check(proc.returncode == 0 and "WARNING" not in proc.stdout, f"{front!r}: upgrade failed or warned: {proc.stdout}{proc.stderr}")
            meta = ana_items.read(item)
            for k, v in want.items():
                check(meta.get(k) == v, f"{front!r}: {k} is {meta.get(k)!r}, want {v!r}: {item.read_text()}")
            for k in absent:
                check(k not in meta, f"{front!r}: {k} left behind: {item.read_text()}")
            if "legacyPriority" in want and "legacyPriority2" not in want:
                check(meta["legacyPriority"] == raw_before["priority"], f"{front!r}: archived value changed")
            check(json.loads(registry.read_text())["projects"][0]["appliedVersion"] == 1, f"{front!r}: registry not advanced")
            listing = subprocess.run([sys.executable, str(BIN / "ana"), "issues", "--dir", str(root)], capture_output=True, text=True)
            check(listing.returncode == 0, f"{front!r}: listing failed: {listing.stderr}")

    # Review of 2026-12-11: decimal digits the old sort read (`３`), and a root-level closed- file next to a
    # pre-ready state, all upgrade in one run that advances the registry, and the project lists afterwards.
    with tempfile.TemporaryDirectory() as tmp_str:
        root = Path(tmp_str) / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        (issues / "index.md").write_text("# Issues\n")
        (issues / "0001-wide.md").write_text("---\nid: \"0001\"\ntitle: Wide\nstate: backlog\npriority: '３'\n---\n\n# 0001 — Wide\n")
        (issues / "closed-0002-old.md").write_text("---\nid: \"0002\"\ntitle: Old\nstate: done\npriority: \"5\"\n---\n\n# 0002 — Old\n")
        (issues / "0003-proposed.md").write_text("---\nid: \"0003\"\ntitle: Proposed\nstate: proposed\n---\n\n# 0003 — Proposed\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        registry = Path(tmp_str) / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": []}))
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "apply-ana-project"),
             "--root", str(root), "--layout", "local", "--registry", str(registry)],
            capture_output=True, text=True,
        )
        check(proc.returncode == 0 and "WARNING" not in proc.stdout, f"upgrade failed or warned: {proc.stdout}{proc.stderr}")
        check(ana_items.read(issues / "0001-wide.md")["priority"] == "3", f"decimal priority not normalized: {(issues / '0001-wide.md').read_text()}")
        check(ana_items.read(issues / "closed" / "0002-old.md")["priority"] == "4", "closed- file not moved and clamped")
        check(json.loads(registry.read_text())["projects"][0]["appliedVersion"] == 1, "registry not advanced")
        listing = subprocess.run([sys.executable, str(BIN / "ana"), "issues", "--dir", str(root)], capture_output=True, text=True)
        check(listing.returncode == 0 and "0001" in listing.stdout, f"listing failed after upgrade: {listing.stdout}{listing.stderr}")
        # New input stays strict.
        bad = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "new", "x", "X", "--priority", "３", "--dir", str(root)],
                             capture_output=True, text=True)
        check(bad.returncode != 0, "a non-ASCII priority was accepted on creation")


def test_label_catalog_validation_and_cli() -> None:
    ana_cli = BIN / "ana"

    def make_project(tmp: Path, name: str, settings: dict) -> tuple[Path, Path]:
        root = tmp / name
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "agents").mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps(settings))
        ana_rules.ensure_boundaries(root)
        ana_rules.ensure(root)
        registry = tmp / f"{name}-registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{"path": str(root), "name": name, "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-10"}],
        }))
        return root, registry

    def run_validate(root: Path, registry: Path, *, as_json: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(ana_cli), "validate", "--dir", str(root), "--registry", str(registry)]
        if as_json:
            cmd.append("--json")
        return subprocess.run(cmd, capture_output=True, text=True)

    # Unit checks for ana_items.labels_catalog and ana_items.unknown_tag_warnings.
    catalog, errs = ana_items.labels_catalog({"version": 1})
    check(catalog is None and errs == [], f"missing labels should return no catalog and no errors: {catalog} {errs}")
    catalog, errs = ana_items.labels_catalog({"version": 1, "labels": {"component-web": "Web UI"}})
    check(catalog == {"component-web": "Web UI"} and errs == [], f"valid labels rejected: {catalog} {errs}")
    catalog, errs = ana_items.labels_catalog({"version": 1, "labels": {}})
    check(catalog == {} and errs == [], f"empty labels dict rejected: {catalog} {errs}")
    for bad_labels in (None, ["bug"], "bug", 42, True, {"": "blank"}, {" bug": "space"}, {"a,b": "comma"}, {"bug": 123}, {"bug": ""}):
        catalog, errs = ana_items.labels_catalog({"version": 1, "labels": bad_labels})
        check(catalog is None and errs, f"malformed labels accepted: {bad_labels!r}")

    check(ana_items.unknown_tag_warnings({"id": "0001", "tags": "component-web"}, {"component-web": "Web"}) == [],
          "known tag produced warning")
    warn = ana_items.unknown_tag_warnings({"id": "0002", "tags": "component-web, rogue-tag"}, {"component-web": "Web"},
                                          ref="0002-rogue.md")
    check(len(warn) == 1 and "0002" in warn[0]["message"] and "rogue-tag" in warn[0]["message"] and warn[0]["ref"] == "0002-rogue.md",
          f"unknown tag warning wrong: {warn}")

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)

        # 1. Valid labels map with known tags -> clean validate (exit 0, no warnings).
        root, registry = make_project(tmp, "catalog", {
            "version": 1,
            "labels": {
                "component-web": "Web UI",
                "scope-cli": "CLI behavior",
            },
        })
        issues = root / ".ana" / "issues"
        (issues / "0001-known.md").write_text(ana_items.dump(
            {"id": "0001", "title": "Known tag", "state": "ready", "tags": "component-web, scope-cli"},
            "\n# 0001 — Known tag\n",
        ))
        (issues / "0002-untagged.md").write_text(ana_items.dump(
            {"id": "0002", "title": "No tags", "state": "backlog"},
            "\n# 0002 — No tags\n",
        ))
        res = run_validate(root, registry)
        check(res.returncode == 0, f"valid catalog failed validate: {res.stdout}{res.stderr}")
        payload = json.loads(res.stdout)
        check(payload["ok"] is True and payload["problems"] == [] and payload["warnings"] == [],
              f"known tags produced problem/warning: {payload}")

        # 2. Unknown tag -> names issue and tag, warns without failing exit code.
        (issues / "0003-unknown.md").write_text(ana_items.dump(
            {"id": "0003", "title": "Unknown tag", "state": "backlog", "tags": "component-web, legacy-tag"},
            "\n# 0003 — Unknown tag\n",
        ))
        res_json = run_validate(root, registry, as_json=True)
        check(res_json.returncode == 0, f"unknown tag failed validate exit code: {res_json.stdout}{res_json.stderr}")
        payload = json.loads(res_json.stdout)
        check(payload["ok"] is True and payload["problems"] == [], f"unknown tag recorded as problem: {payload}")
        check(len(payload["warnings"]) == 1, f"expected 1 warning, got: {payload['warnings']}")
        w = payload["warnings"][0]
        check("0003" in w["ref"] and "0003" in w["message"] and "legacy-tag" in w["message"],
              f"warning did not name issue and tag: {w}")

        res_text = run_validate(root, registry, as_json=False)
        check(res_text.returncode == 0, f"plain validate failed on unknown tag: {res_text.stdout}{res_text.stderr}")
        check("warning" in res_text.stdout.lower() and "0003" in res_text.stdout and "legacy-tag" in res_text.stdout,
              f"plain validate output missed warning/issue/tag: {res_text.stdout}")

        # 3. Tag filtering and grouping work for both project labels and legacy tags.
        filtered_label = subprocess.run(
            [sys.executable, str(ana_cli), "issues", "--tag", "component-web", "--dir", str(root)],
            capture_output=True, text=True,
        )
        check(filtered_label.returncode == 0, f"--tag project label failed: {filtered_label.stderr}")
        got_label_ids = [line.split()[0] for line in filtered_label.stdout.splitlines() if line.strip()]
        check(got_label_ids == ["0001", "0003"], f"--tag component-web wrong: {got_label_ids}")

        filtered_legacy = subprocess.run(
            [sys.executable, str(ana_cli), "issues", "--tag", "legacy-tag", "--dir", str(root)],
            capture_output=True, text=True,
        )
        check(filtered_legacy.returncode == 0, f"--tag legacy-tag failed: {filtered_legacy.stderr}")
        got_legacy_ids = [line.split()[0] for line in filtered_legacy.stdout.splitlines() if line.strip()]
        check(got_legacy_ids == ["0003"], f"--tag legacy-tag wrong: {got_legacy_ids}")

        grouped = subprocess.run(
            [sys.executable, str(ana_cli), "issues", "--group", "tag", "--dir", str(root)],
            capture_output=True, text=True,
        )
        check(grouped.returncode == 0, f"--group tag failed: {grouped.stderr}")
        for needle in ("component-web", "legacy-tag", "scope-cli", "untagged", "0001", "0002", "0003"):
            check(needle in grouped.stdout, f"--group tag missing {needle}: {grouped.stdout}")

        # 4. Malformed labels map (without and with autopilot key) fails validate with settings problem.
        for bad_settings in (
            {"version": 1, "labels": ["component-web"]},
            {"version": 1, "labels": {"component-web": 123}},
            {"version": 1, "labels": {"bad,tag": "has comma"}, "autopilot": {"enabled": True}},
        ):
            (root / ".ana" / "settings.json").write_text(json.dumps(bad_settings))
            bad_res = run_validate(root, registry, as_json=True)
            check(bad_res.returncode == 1, f"malformed labels passed validate: {bad_settings} -> {bad_res.stdout}")
            bad_payload = json.loads(bad_res.stdout)
            check(bad_payload["ok"] is False and any(p["area"] == "settings" and "labels" in (p.get("ref") or "") for p in bad_payload["problems"]),
                  f"malformed labels problem missing settings/labels ref: {bad_payload}")

        # 5. Legacy project without a catalog validates cleanly and tag filtering/grouping still work.
        legacy_root, legacy_registry = make_project(tmp, "legacy", {"version": 1})
        legacy_issues = legacy_root / ".ana" / "issues"
        (legacy_issues / "0001-bug.md").write_text(ana_items.dump(
            {"id": "0001", "title": "Legacy bug", "state": "ready", "tags": "bug, cli"},
            "\n# 0001 — Legacy bug\n",
        ))
        (legacy_issues / "0002-plain.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Legacy plain", "state": "backlog"},
            "\n# 0002 — Legacy plain\n",
        ))
        leg_val = run_validate(legacy_root, legacy_registry, as_json=True)
        check(leg_val.returncode == 0, f"legacy project validate failed: {leg_val.stdout}{leg_val.stderr}")
        leg_payload = json.loads(leg_val.stdout)
        check(leg_payload["ok"] is True and leg_payload["problems"] == [] and leg_payload["warnings"] == [],
              f"legacy project had problems or warnings: {leg_payload}")

        leg_filter = subprocess.run(
            [sys.executable, str(ana_cli), "issues", "--tag", "bug", "--dir", str(legacy_root)],
            capture_output=True, text=True,
        )
        check(leg_filter.returncode == 0 and [l.split()[0] for l in leg_filter.stdout.splitlines() if l.strip()] == ["0001"],
              f"legacy --tag bug failed: {leg_filter.stdout}{leg_filter.stderr}")

        leg_group = subprocess.run(
            [sys.executable, str(ana_cli), "issues", "--group", "tag", "--dir", str(legacy_root)],
            capture_output=True, text=True,
        )
        check(leg_group.returncode == 0 and "bug" in leg_group.stdout and "cli" in leg_group.stdout and "untagged" in leg_group.stdout,
              f"legacy --group tag failed: {leg_group.stdout}{leg_group.stderr}")


def test_changelog_review_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        path = issues / "0001-changelog.md"
        meta = {"id": "0001", "title": "Check changelog", "state": "in-progress", "assignee": "worker"}

        def run(action: str, *args: str) -> subprocess.CompletedProcess:
            env = {k: v for k, v in os.environ.items() if k not in ("ANA_ROOT", "ANA_RUN_DIR", "ANA_AGENT")}
            return subprocess.run(
                [sys.executable, str(BIN / "ana"), "issue", action, "0001", "--dir", str(root), *args],
                capture_output=True, text=True, env=env,
            )

        def write(entry: str | None, **fields: str) -> bytes:
            body = f"\n## Changelog\n\n{entry}\n\n## Log\n\nTaken by the worker.\n" if entry is not None else "\n"
            path.write_text(ana_items.dump({**meta, **fields}, body))
            return path.read_bytes()

        # Refusals: review exits 1, names the rule, quotes the token, and leaves the item byte for byte.
        refused = [
            ("E-1", "Adds a linker. It links skills. It keeps a ledger.",
             ["three or more sentences (3): 'Adds a linker.' 'It links skills.' 'It keeps a ledger.'"]),
            ("E-1 punctuation", "Adds a linker! Does it link? It keeps a ledger.", ["three or more sentences (3)"]),
            ("E-1 emphasis", "It shows a clearer label. **It also shows the owner.** It closes after approval.",
             ["three or more sentences (3)"]),
            ("E-2", "Validation now runs in `scripts/manifest`.", ["path in backticks: `scripts/manifest`"]),
            ("E-3 backticked", "`install.sh` now calls the linker.", ["path in backticks: `install.sh`"]),
            ("E-3 bare", "The linker now reads scripts/check.py.", ["path: `scripts/check.py`"]),
            ("E-4", "Shipped as a6cb9d7.", ["commit id: `a6cb9d7`"]),
            ("E-5", "Run pytest to see it.", ["test command: `pytest`"]),
            ("E-6 absent", None, ["missing entry"]),
            ("E-6 empty", "", ["missing entry"]),
            ("E-6 comment only", "<!-- add a changelog -->", ["missing entry"]),
            ("whole token", "The launcher now reads `build+prod.json`.", ["path in backticks: `build+prod.json`"]),
            ("home path", "Skills now live in `~/.cursor/skills`.", ["path in backticks: `~/.cursor/skills`"]),
            ("every test command", "Run python3 tests/check.py or bash tests/check.sh, then `npm test` and go test.",
             ["test command: `python3 tests/check.py`", "test command: `bash tests/check.sh`",
              "test command: `npm test`", "test command: `go test`"]),
            ("refusal with warning", "Shipped as a6cb9d7 for install.sh users.",
             ["commit id: `a6cb9d7`", "warnings, for the reviewer to judge:\n- file name?: `install.sh`"]),
        ]
        for check_id, entry, expected in refused:
            before = write(entry)
            review = run("review", "--as", "worker")
            check(review.returncode == 1 and all(part in review.stderr for part in expected),
                  f"{check_id}: entry not refused or finding missing: {review}")
            check(path.read_bytes() == before, f"{check_id}: a refused review changed the item")
            standalone = run("changelog-check")
            check(standalone.returncode == 1 and standalone.stderr == review.stderr and standalone.stdout == "",
                  f"{check_id} (E-9): standalone findings differ from review: {standalone}")
            check(path.read_bytes() == before, f"{check_id}: the standalone check changed the item")
            print(f"{check_id}: refused, item unchanged: {review.stderr.strip()!r}")

        def handed(review: subprocess.CompletedProcess) -> bool:
            after = ana_items.read(path)
            return (review.returncode == 0 and review.stdout == "0001 in review, waiting for reviewer\n"
                    and (after["state"], after["assignee"]) == ("ready", "reviewer"))

        # Warnings: printed, quoting the whole token, and the hand-over goes ahead.
        warned = [
            ("E-7", "install.sh now calls the linker.", "file name?: `install.sh`"),
            ("E-7", "Node.js projects get the fix.", "file name?: `Node.js`"),
            ("E-7", "Agents get read/write access to the inbox.", "folder or path?: `read/write`"),
            ("whole bare token", "The launcher now reads build+prod.json.", "file name?: `build+prod.json`"),
            ("slash prose", "The /project-manager command can turn agents on/off.", "folder or path?: `on/off`"),
        ]
        for check_id, entry, expected in warned:
            write(entry)
            standalone = run("changelog-check")
            check(standalone.returncode == 0 and standalone.stdout == "" and expected in standalone.stderr,
                  f"{check_id} (E-9): standalone did not exit 0 with the warning: {standalone}")
            review = run("review", "--as", "worker")
            check(handed(review) and review.stderr == standalone.stderr,
                  f"{check_id}: warned entry not handed to the reviewer with the same warning: {review}")
            print(f"{check_id}: warned and handed over: {review.stderr.strip()!r}")

        # Clean: review hands over with only its status line, the standalone check prints nothing.
        clean = [
            ("E-8 published",
             "The harness list and skill roots can now come from a per-user config. "
             "Manifest commands report malformed harness lists and skill-root overrides as config errors, "
             "and extra skill folders resolve beside the config's real file."),
            ("E-8 published",
             "There is now one linker that puts agent-tools' skills and the skill folders you declare into "
             "each harness you enabled, one folder link per skill. It only ever moves or removes links it made "
             "itself, and nothing runs it yet."),
            ("E-8 published",
             "The models list, the agent registry and the inbox now take the harness list from your per-user "
             "config, the same list the manifest commands already use, so all of them agree on one machine. "
             "On this Mac nothing changes yet: there is no user config, so the detected list is the same six "
             "harnesses `[enabled]` lists today."),
            ("E-8 slash command", "The `/caveman` command now asks before it compresses a file."),
            ("E-8 abbreviations", "Readers in the U.K. now see dates day first, e.g. in the status line."),
            ("E-8 version and link",
             "The plugin reports version 1.4.0+build.7 in its status line, and the "
             "[release notes](https://example.com/notes/v1.4.html) link works."),
            ("and/or", "Labels accept a name and/or a colour, i.e. both. See https://example.com/a6cb9d7/reach.py."),
            ("versions", "U.K. readers see 1.2 first. Version 1.2.3-beta.1+build.7 ships, etc. as before."),
            ("URL with brackets", "See https://example.com/releases/(stable)/notes for the guide. Read it."),
            ("backticked and/or", "Choose `and/or` in the filter."),
        ]
        for check_id, entry in clean:
            before = write(entry)
            standalone = run("changelog-check")
            check((standalone.returncode, standalone.stdout, standalone.stderr) == (0, "", ""),
                  f"{check_id} (E-9): standalone was not silent on a clean entry: {standalone}")
            check(path.read_bytes() == before, f"{check_id}: the standalone check changed the item")
            review = run("review", "--as", "worker")
            check(handed(review) and review.stderr == "", f"{check_id}: clean entry not handed over silently: {review}")
            print(f"{check_id}: clean; standalone silent, review handed over.")

        before = write("Run pytest to see it.", assignee="interactive-session")
        interactive = run("review", "--as", "interactive-session")
        check(interactive.returncode == 1 and "test command: `pytest`" in interactive.stderr
              and path.read_bytes() == before, f"interactive review bypassed the changelog gate: {interactive}")
        print("Interactive review: same gate, item unchanged.")


def test_changelog_lists_item_matches_server_whitespace() -> None:
    # The server trims and matches with JavaScript's whitespace set; Python's is wider (U+001C, U+0085)
    # and narrower (no BOM). Each case must agree with the server's reading of the same line.
    base = "## 2026-W50\n- **2026-12-09** — A. (0001)"
    check(ana_items.changelog_lists_item(base, "0001"), "plain entry not recognized")
    for ch in ("\x1c", "\x1f", "\x85"):
        check(not ana_items.changelog_lists_item(base + ch, "0001"),
              f"entry ending in {ch!r} counted as published, but the server rejects it")
        check(not ana_items.changelog_lists_item(base.replace(" — ", " —" + ch, 1), "0001"),
              f"entry with {ch!r} inside its spacing counted as published, but the server rejects it")
    check(ana_items.changelog_lists_item("\ufeff" + base, "0001"),
          "entry under a heading with a byte-order mark not recognized, but the server accepts it")


def test_close_changelog_reminder() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        changelog = root / ".ana" / "changelog.md"

        def close_cli(item_id: str, *extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(BIN / "ana"), "issue", "close", item_id, *extra, "--dir", str(root)],
                capture_output=True, text=True,
            )

        # 1. Completed item with ## Changelog and no changelog.md yet -> prints reminder.
        (issues / "0001-one.md").write_text(ana_items.dump(
            {"id": "0001", "title": "One", "state": "ready"},
            "\n# One\n\n## Changelog\n\nPlain summary for Tiago.\n\n## Log\n\n- 2026-12-09 — x\n",
        ))
        out = close_cli("0001")
        check(out.returncode == 0, f"cli close failed: {out.stderr}")
        check("0001" in out.stderr and "changelog.md" in out.stderr and "Plain summary for Tiago." in out.stderr,
              f"missing changelog reminder on stderr: {out.stderr!r}")

        # 2. Completed item with ## Changelog with a malformed bullet for it -> prints reminder.
        changelog.write_text("## 2026-W50\n\n- **2026-12-09** — Already listed. (0099)\n- Broken entry (0002)\n")
        (issues / "0002-two.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Two", "state": "ready"},
            "\n## Changelog\n\nSecond change.\n",
        ))
        out = close_cli("0002")
        check(out.returncode == 0 and "0002" in out.stderr and "Second change." in out.stderr,
              f"missing reminder when item has only a malformed entry: {out.stderr!r}")

        for item_id, entry in (
            ("0008", "- **2026-12-09** —   (0008)"),
            ("0009", "- **2026-12-09** — First\u2028second. (0009)"),
            ("0010", "- **2026-12-09** — First\u2029second. (0010)"),
            ("0011", "- **2026-12-09** — First\rsecond. (0011)"),
        ):
            changelog.write_text(f"## 2026-W50\r\n{entry}\r\n")
            (issues / f"{item_id}-invalid.md").write_text(ana_items.dump(
                {"id": item_id, "title": "Invalid entry", "state": "ready"},
                "\n## Changelog\n\nValid draft.\n",
            ))
            out = close_cli(item_id)
            check(out.returncode == 0 and f"reminder: {item_id}" in out.stderr,
                  f"missing reminder for {entry!r}: {out.stderr!r}")

        # 3. Completed item already listed in changelog.md -> no reminder.
        changelog.write_text("## 2026-W50\r\n\r\n- **2026-12-09** — Already there. (0003)\r\n")
        (issues / "0003-three.md").write_text(ana_items.dump(
            {"id": "0003", "title": "Three", "state": "ready"},
            "\n## Changelog\n\nAlready there.\n",
        ))
        out = close_cli("0003")
        check(out.returncode == 0 and out.stderr == "", f"unexpected reminder when listed: {out.stderr!r}")

        # 4. Completed item without ## Changelog -> no reminder.
        (issues / "0004-four.md").write_text(ana_items.dump(
            {"id": "0004", "title": "Four", "state": "ready"},
            "\nNo changelog section.\n",
        ))
        out = close_cli("0004")
        check(out.returncode == 0 and out.stderr == "", f"unexpected reminder without section: {out.stderr!r}")

        # 5. Discarded or deferred item with ## Changelog -> no reminder.
        (issues / "0005-five.md").write_text(ana_items.dump(
            {"id": "0005", "title": "Five", "state": "ready"},
            "\n## Changelog\n\nNever shipped.\n",
        ))
        out = close_cli("0005", "--as", "discarded")
        check(out.returncode == 0 and out.stderr == "", f"unexpected reminder on discarded close: {out.stderr!r}")

        # A corrupt changelog must not interrupt closure of the last part or index regeneration.
        changelog.write_bytes(b"\xff")
        (issues / "0006-parent.md").write_text(ana_items.dump(
            {"id": "0006", "title": "Parent", "state": "split"},
            "\n## Changelog\n\nFinished parent.\n",
        ))
        (issues / "0007-part.md").write_text(ana_items.dump(
            {"id": "0007", "title": "Part", "state": "ready", "parent": "0006"},
            "\n## Changelog\n\nFinished part.\n",
        ))
        out = close_cli("0007")
        check(out.returncode == 0 and "could not read changelog.md" in out.stderr,
              f"close did not finish with an advisory warning: {out.stderr!r}")
        for name in ("0006-parent.md", "0007-part.md"):
            check((issues / "closed" / name).is_file(), f"{name} was not closed")
            check(f"(closed/{name})" in (issues / "index.md").read_text(), f"{name} missing from index")


def test_cli_dispatch_log_isolation() -> None:
    """`cli/ana` must not write to an inherited ANA_DISPATCH_LOG for temp dirs or non-matching ANA_RUN_DIR."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = root / "dispatch.jsonl"
        ana_proj = root / "proj"
        issues = ana_proj / ".ana" / "issues"
        issues.mkdir(parents=True)
        bare = root / "bare-dir"
        bare.mkdir()
        (issues / "0001-a.md").write_text(ana_items.dump({"id": "0001", "title": "A", "state": "ready", "assignee": "reviewer"}, "\n"))
        (issues / "0002-b.md").write_text(ana_items.dump({"id": "0002", "title": "B", "state": "ready", "assignee": "worker"}, "\n"))
        (bare / "0003-c.md").write_text(ana_items.dump({"id": "0003", "title": "C", "state": "ready", "assignee": "reviewer"}, "\n"))
        (bare / "0004-d.md").write_text(ana_items.dump({"id": "0004", "title": "D", "state": "ready", "assignee": "worker"}, "\n"))
        (issues / "0005-e.md").write_text(ana_items.dump({"id": "0005", "title": "E", "state": "ready", "assignee": "human", "handoffs": "3"}, "\n"))

        inherited_env = {
            **os.environ,
            "ANA_DISPATCH_LOG": str(log),
            "ANA_RUN_DIR": "/x/runs/20261130-1300-worker",
        }
        for args, actor in (
            (["issue", "verdict", "0001", "fail", "--dir", str(ana_proj)], "reviewer"),
            (["issue", "hand-over", "0002", "--to", "project-manager", "--dir", str(ana_proj)], "worker"),
            (["issue", "verdict", "0003", "fail", "--dir", str(bare)], "reviewer"),
            (["issue", "hand-over", "0004", "--to", "project-manager", "--dir", str(bare)], "worker"),
        ):
            res = subprocess.run(
                [sys.executable, str(BIN / "ana"), *args],
                env={**inherited_env, "ANA_AGENT": actor},
                capture_output=True,
                text=True,
            )
            check(res.returncode == 0, f"cli {args} failed: {res.stderr}")
        res = subprocess.run(
            [sys.executable, str(BIN / "ana"), "issue", "start", "0005", "--session", "sess-iso", "--dir", str(ana_proj)],
            env={k: v for k, v in inherited_env.items() if k != "ANA_RUN_DIR"},
            capture_output=True,
            text=True,
        )
        check(res.returncode == 0, f"cli start failed: {res.stderr}")
        check(not log.exists() or log.read_text() == "", f"temp cli call leaked into inherited ANA_DISPATCH_LOG: {log.read_text() if log.exists() else ''}")


def test_eval_sections() -> None:
    body = (
        "## Requirements\n\n- R-1: first thing\n- R-2: second thing\n\n"
        "## Eval\n\n### Notes\n\nrun in a clean checkout\n\n"
        "- E-1 (covers R-1) · command · `true` · Expected: exit 0\n\n"
        "## Work\n\nnot eval\n\n## Log\n\n- 2026-12-01 — a — b\n"
    )
    sec = ana_items.section(body, "Eval")
    check(sec is not None and "### Notes" in sec and "## Work" not in sec, "section keeps ### and stops at ## ")
    check(ana_items.section(body, "Nope") is None, "missing section is None")
    fp = ana_items.eval_fingerprint(body)
    check(fp is not None and re.fullmatch(r"[0-9a-f]{12}", fp) is not None, "fingerprint is 12 hex")
    noisy = body.replace("## Eval\n\n", "## Eval\n\n\n\n").replace("exit 0\n", "exit 0   \n\n\n")
    noisy = noisy.replace("\n", "\r\n")
    check(ana_items.eval_fingerprint(noisy) == fp, "whitespace and CRLF do not change fingerprint")
    check(ana_items.eval_fingerprint(body.replace("exit 0", "exit 1")) != fp, "content change changes fingerprint")
    check(ana_items.eval_fingerprint(ana_items.append_log(body, "x", "y")) == fp, "log line keeps fingerprint")
    check(ana_items.eval_problems(body) == ["R-2 is covered by no check"], "uncovered requirement")
    bad = body.replace("## Work", "- E-2 (covers R-9) · command · x\n\n## Work")
    check("E-2 covers R-9, which is not a requirement" in ana_items.eval_problems(bad), "unknown requirement")
    nocover = body.replace("## Work", "- E-4 · command · x\n\n## Work")
    check("E-4 names no requirement it covers" in ana_items.eval_problems(nocover), "no covers")
    dec = "## Decisions\n\n**Decided by the writer — please confirm**\n\n- picked X\n\n**Agreed with Tiago**\n\n- Y\n"
    check(ana_items.writer_decisions_pending(dec), "writer decision pending")
    agreed = "## Decisions\n\n**Decided by the writer — please confirm**\n\n**Agreed with Tiago**\n\n- Y\n"
    check(not ana_items.writer_decisions_pending(agreed), "only agreed bullets")
    old = "## Goal\n\nx\n\n**Done criteria:**\n\n- one\n- two\n"
    check(ana_items.eval_fingerprint(old) is None, "old: no fingerprint")
    check(ana_items.eval_problems(old) == [], "old: no problems")
    check(ana_items.is_new_shape(old) is False, "old: not new shape")
    check(ana_items.is_new_shape(body) is True, "new shape")


def test_eval_freeze() -> None:
    new_body = (
        "## Requirements\n\n- R-1: first\n\n"
        "## Eval\n\n### Notes\n\nclean checkout\n\n- E-1 (covers R-1) · command · `true` · Expected: exit 0\n\n"
        "## Work\n\nnot eval\n\n## Log\n\n- 2026-12-01 10:00 — a — made\n"
    )

    def put(d: Path, item_id: str, body: str) -> Path:
        path = d / f"{item_id}-x.md"
        path.write_text(ana_items.dump({"id": item_id, "title": "X", "state": "ready"}, "\n" + body))
        return path

    def state(path: Path) -> tuple[dict, str]:
        return ana_items.parse(path.read_text())

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        path = put(d, "0001", new_body)
        meta = ana_items.take(d, "0001", "worker", "run-1")
        frozen = ana_items.eval_fingerprint(new_body)
        check(meta.get("evalHash") == frozen, f"take did not record evalHash: {meta}")
        meta, body = state(path)
        check(meta["evalHash"] == frozen, "evalHash not written to the file")
        check("eval frozen" in body, "take logged no freeze line")
        # the log line, Work and Review sections sit outside ## Eval: they must not change the fingerprint
        check(ana_items.eval_status(meta, body) == ("unchanged", frozen), f"freeze log line changed the fingerprint: {ana_items.eval_status(meta, body)}")

        ana_items.hand_over(d, "0001", "worker", "project-manager")
        meta, body = state(path)
        path.write_text(ana_items.dump(meta, body.replace("Expected: exit 0", "Expected: anything")))
        ana_items.update(d, "0001", lambda m: m.update(state="ready", assignee=None))
        meta = ana_items.take(d, "0001", "worker", "run-2")
        check(meta["evalHash"] == frozen, "a later take replaced evalHash")
        meta, body = state(path)
        status, detail = ana_items.eval_status(meta, body)
        check(status == "changed" and frozen in detail, f"edited eval not reported changed: {status} {detail}")

        try:
            ana_items.freeze_eval(d, "0001", "worker")
            fail("the worker re-froze the eval")
        except ana_items.ItemError as err:
            check(err.message == "the worker may not re-freeze the eval", f"wrong refusal: {err.message}")
        check(state(path)[0]["evalHash"] == frozen, "refused freeze still changed evalHash")

        from datetime import datetime
        now = datetime(2026, 12, 13, 9, 30)
        meta = ana_items.freeze_eval(d, "0001", "coordinator", now)
        meta2, body = state(path)
        check(meta["evalHash"] == meta2["evalHash"] != frozen, "freeze_eval did not update evalHash")
        check(f"- 2026-12-13 09:30 — coordinator — eval re-frozen ({frozen} → {meta2['evalHash']})" in body, "re-freeze line missing")
        check(ana_items.eval_status(meta2, body) == ("unchanged", meta2["evalHash"]), "not unchanged after re-freeze")

        # start() on a fresh new-shape item
        path3 = put(d, "0003", new_body)
        meta = ana_items.start(d, "0003", "sess-1")
        check(meta.get("evalHash") == frozen, f"start did not record evalHash: {meta}")

        # old shape: no evalHash, status none, freeze refused
        path2 = put(d, "0002", "## Done criteria\n\n- a\n")
        meta = ana_items.take(d, "0002", "worker", "run-3")
        check("evalHash" not in meta, f"old item got evalHash: {meta}")
        meta, body = state(path2)
        check(ana_items.eval_status(meta, body) == ("none", "no ## Eval"), "old item status wrong")
        try:
            ana_items.freeze_eval(d, "0002", "coordinator")
            fail("froze an item without ## Eval")
        except ana_items.ItemError as err:
            check(err.message == "item 0002 has no ## Eval", f"wrong refusal: {err.message}")
        check(ana_items.eval_status({"id": "9"}, new_body) == ("unfrozen", "no fingerprint recorded"), "unfrozen status wrong")

        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(BIN / "ana"), "issue", *args, "--dir", str(d)],
                                  env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
                                  capture_output=True, text=True)

        res = run("eval-check", "0002")
        check(res.returncode == 0 and res.stdout.startswith("none"), f"eval-check old item: {res.returncode} {res.stdout} {res.stderr}")
        res = run("eval-check", "0001")
        check(res.returncode == 0 and res.stdout.startswith("unchanged"), f"eval-check frozen item: {res.returncode} {res.stdout} {res.stderr}")
        meta, body = state(path)
        path.write_text(ana_items.dump(meta, body.replace("clean checkout", "dirty checkout")))
        res = run("eval-check", "0001")
        check(res.returncode == 1 and res.stdout.startswith("changed"), f"eval-check changed item: {res.returncode} {res.stdout} {res.stderr}")
        res = run("eval-freeze", "0001", "--as", "coordinator")
        check(res.returncode == 0, f"eval-freeze: {res.stderr}")
        res = run("eval-check", "0001")
        check(res.returncode == 0 and res.stdout.startswith("unchanged"), f"eval-check after freeze: {res.stdout}")
        # Outside an autopilot run, with no --as and no $ANA_AGENT, the actor is human, and the command prints
        # the wording the Log line uses.
        meta, body = state(path)
        old = meta["evalHash"]
        path.write_text(ana_items.dump(meta, body.replace("dirty checkout", "fresh checkout")))
        res = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "eval-freeze", "0001", "--dir", str(d)],
                             env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG", "ANA_AGENT")},
                             capture_output=True, text=True)
        meta, body = state(path)
        new = meta["evalHash"]
        check(res.returncode == 0 and new != old, f"eval-freeze with no actor: {res.returncode} {res.stderr}")
        check(res.stdout.strip() == f"0001 eval re-frozen ({old} → {new})", f"eval-freeze output differs from the Log: {res.stdout!r}")
        check(f"— human — eval re-frozen ({old} → {new})" in body, f"no-actor re-freeze not logged as human: {body}")
        res = subprocess.run([sys.executable, str(BIN / "ana"), "issue", "eval-freeze", "0001", "--as", "coordinator", "--dir", str(d)],
                             env={**os.environ, "ANA_AGENT": "worker"}, capture_output=True, text=True)
        check(res.returncode != 0 and "the worker may not re-freeze the eval" in res.stderr, f"worker env + --as coordinator: {res.returncode} {res.stderr}")
        # a removed ## Eval after the freeze is a change, not "none"
        meta, body = state(path)
        stripped = body.split("## Eval")[0] + "## Work" + body.split("## Work", 1)[1]
        check(ana_items.eval_status(meta, stripped)[0] == "changed", f"removed eval: {ana_items.eval_status(meta, stripped)}")
        path.write_text(ana_items.dump(meta, stripped))
        res = run("eval-check", "0001")
        check(res.returncode == 1 and res.stdout.startswith("changed"), f"eval-check removed eval: {res.returncode} {res.stdout}")
        res = run("eval-freeze", "0001", "--as", "worker")
        check(res.returncode != 0 and "may not re-freeze" in res.stderr, f"worker freeze via cli: {res.returncode} {res.stderr}")


def test_eval_freeze_seam() -> None:
    """The eval freezes when the worker starts on written checks, not when the project manager or the issue
    writer takes the item while its `## Eval` is still the empty skeleton."""
    checks = "- E-1 (covers R-1) · command · Steps: `true` · Expected: exit 0\n"

    def fill(path: Path) -> None:
        meta, body = ana_items.parse(path.read_text())
        body = body.replace("## Requirements\n", "## Requirements\n\n- R-1: the thing works\n", 1)
        body = body.replace("**Checks**\n", "**Checks**\n\n" + checks, 1)
        path.write_text(ana_items.dump(meta, body))

    def status(path: Path) -> tuple[dict, str, tuple[str, str]]:
        meta, body = ana_items.parse(path.read_text())
        return meta, body, ana_items.eval_status(meta, body)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        d = root / ".ana" / "issues"
        d.mkdir(parents=True)
        run_dir = root / ".ana" / "runs" / "run-w"
        run_dir.mkdir(parents=True)
        (run_dir / "meta.json").write_text(json.dumps({"pid": os.getpid()}))
        now = datetime(2026, 12, 13, 9, 30)

        # The weekly visit: the manager readies a thin item for the writer, the writer takes it in its run,
        # fills the eval and moves it to backlog, Tiago readies it, and the worker takes it.
        path = ana_items.new_item(d, "thin", "Thin", eval_shape=True)
        ana_items.ready(d, "1", assignee="issue-writer")
        meta = ana_items.take(d, "1", "issue-writer", "run-w")
        check("evalHash" not in meta and "eval frozen" not in path.read_text(), f"the writer's take froze the skeleton: {meta}")
        fill(path)
        ana_items.backlog(d, "1", by="issue-writer", run="run-w")
        ana_items.ready(d, "1")
        ana_items.take(d, "1", "worker", "run-1", now=now)
        meta, body, got = status(path)
        check(got == ("unchanged", ana_items.eval_fingerprint(body)), f"weekly-visit seam: {got}")
        check(f"- 2026-12-13 09:30 — worker — eval frozen ({meta.get('evalHash')})" in body, f"worker freeze not logged: {body}")

        # A handed item: the worker hands a thin ready item to the manager without taking it, the manager
        # takes it and hands it to the writer, and the writer fills the eval and moves it to backlog.
        path = ana_items.new_item(d, "handed", "Handed", state="ready", eval_shape=True)
        ana_items.hand_over(d, "2", "worker", "project-manager")
        meta = ana_items.take(d, "2", "project-manager", "run-pm")
        check("evalHash" not in meta, f"the manager's take froze the skeleton: {meta}")
        ana_items.hand_over(d, "2", "project-manager", "issue-writer")
        fill(path)
        ana_items.backlog(d, "2", by="issue-writer")
        ana_items.ready(d, "2")
        ana_items.take(d, "2", "worker", "run-2")
        _, body, got = status(path)
        check(got == ("unchanged", ana_items.eval_fingerprint(body)), f"hand-over seam: {got}")

        # A non-worker take records no evalHash, even with written checks.
        path = ana_items.new_item(d, "written", "Written", state="ready", assignee="project-manager", eval_shape=True)
        fill(path)
        meta = ana_items.take(d, "3", "project-manager", "run-pm2")
        check("evalHash" not in meta and "eval frozen" not in path.read_text(), f"a non-worker take froze the eval: {meta}")

        # A skeleton with no check lines records nothing on a worker take or a start.
        path = ana_items.new_item(d, "bare", "Bare", state="ready", eval_shape=True)
        meta = ana_items.take(d, "4", "worker", "run-3")
        _, _, got = status(path)
        check("evalHash" not in meta and got == ("unfrozen", "no fingerprint recorded"), f"worker take froze an empty eval: {meta} {got}")
        path = ana_items.new_item(d, "solo", "Solo", eval_shape=True)
        meta = ana_items.start(d, "5", "sess-1")
        _, _, got = status(path)
        check("evalHash" not in meta and got == ("unfrozen", "no fingerprint recorded"), f"start froze an empty eval: {meta} {got}")

        # start on an old-shape item: no evalHash, no eval.
        path = d / "0006-old.md"
        path.write_text(ana_items.dump({"id": "0006", "title": "Old", "state": "backlog"}, "\n**Done criteria:**\n- it works\n"))
        meta = ana_items.start(d, "6", "sess-1")
        _, _, got = status(path)
        check("evalHash" not in meta and got == ("none", "no ## Eval"), f"start on an old item: {meta} {got}")

        # start on written checks still freezes.
        path = ana_items.new_item(d, "session", "Session", eval_shape=True)
        fill(path)
        meta = ana_items.start(d, "7", "sess-2", now=now)
        _, body, got = status(path)
        check(meta.get("evalHash") == ana_items.eval_fingerprint(body) and got[0] == "unchanged", f"start did not freeze written checks: {meta} {got}")
        check(f"- 2026-12-13 09:30 — sess-2 — eval frozen ({meta.get('evalHash')})" in body, f"start freeze not logged: {body}")


def test_new_shape_validation() -> None:
    ana_cli = BIN / "ana"
    uncovered = "R-2 is covered by no check"
    pending = "ready with writer decisions to confirm"
    no_eval = "ready with ## Requirements but no ## Eval"
    empty_eval = "ready with an empty ## Eval (no checks)"
    shaped = (
        "\n# 0001 — Shaped\n\n## Requirements\n\n- R-1: one\n- R-2: two\n\n## Decisions\n\n"
        f"**Agreed with Tiago**\n\n{ana_items.WRITER_DECISIONS_LINE}\n\n- picked a name\n\n"
        "## Eval\n\n**Checks**\n\n- E-1 (covers R-1) · run it\n"
    )

    def messages(root: Path, registry: Path) -> tuple[subprocess.CompletedProcess, list[str], dict]:
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "validate", "--json", "--dir", str(root), "--registry", str(registry)],
            capture_output=True, text=True,
        )
        data = json.loads(proc.stdout)
        return proc, [w["message"] for w in data["warnings"] if w["area"] == "issues"], data

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        root = tmp / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "agents").mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        ana_rules.ensure_boundaries(root)
        ana_rules.ensure(root)
        registry = tmp / "registry.json"
        registry.write_text(json.dumps({
            "protocolVersion": 1,
            "projects": [{"path": str(root), "name": "proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-10"}],
        }))
        base = {"id": "0001", "title": "Shaped", "severity": "low"}
        path = issues / "0001-shaped.md"
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": ana_items.HUMAN}, shaped))
        # an old ready item: a done-criteria list, no ## Eval
        (issues / "0002-old.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Old", "state": "ready", "assignee": ana_items.HUMAN, "severity": "low"},
            "\n# 0002 — Old\n\n**Done criteria:**\n- it works\n",
        ))
        proc, got, data = messages(root, registry)
        check(proc.returncode == 0 and data["ok"] is True, f"new-shape warnings blocked: {proc.stdout}")
        check(sorted(got) == sorted([uncovered, pending]), f"ready new-shape warnings: {got}")
        refs = {w["ref"] for w in data["warnings"] if w["area"] == "issues"}
        check(refs == {"0001-shaped.md"}, f"old item or wrong ref warned: {refs}")

        # a backlog item: eval problems warn, the ready-only ones do not
        path.write_text(ana_items.dump({**base, "state": "backlog"}, shaped))
        _, got, _ = messages(root, registry)
        check(got == [uncovered], f"backlog new-shape warnings: {got}")

        # a done item gives no warning
        path.write_text(ana_items.dump({**base, "state": "done"}, shaped))
        _, got, _ = messages(root, registry)
        check(got == [], f"done item warned: {got}")

        # Requirements without an Eval: only the one warning, no per-requirement noise
        reqs_only = "\n# 0001 — Shaped\n\n## Requirements\n\n- R-1: one\n- R-2: two\n"
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": ana_items.HUMAN}, reqs_only))
        _, got, _ = messages(root, registry)
        check(got == [no_eval], f"requirements without eval: {got}")

        # The skeleton with done criteria written instead of checks (a split part): ready warns, backlog does
        # not, and an item waiting for the issue writer, which fills the eval, does not.
        empty = "\n# 0001 — Shaped\n\n" + ana_items.NEW_SHAPE_BODY.replace(
            "**Summary:** \n", "**Summary:** do part one.\n\n**Done criteria:**\n- it works (unit test)\n", 1)
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": ana_items.HUMAN}, empty))
        proc, got, data = messages(root, registry)
        check(proc.returncode == 0 and data["ok"] is True and got == [empty_eval], f"ready empty eval: {got} {proc.stdout}")
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": "issue-writer"}, empty))
        _, got, _ = messages(root, registry)
        check(got == [], f"empty eval waiting for the writer warned: {got}")
        path.write_text(ana_items.dump({**base, "state": "backlog"}, empty))
        _, got, _ = messages(root, registry)
        check(got == [], f"backlog empty eval warned: {got}")
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "ready", "0001", "--dir", str(root)],
            env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
            capture_output=True, text=True,
        )
        check(proc.returncode == 0 and f"ana: warning: {empty_eval}" in proc.stderr, f"ready stderr missed the empty eval: {proc.stderr}")
        path.write_text(ana_items.dump({**base, "state": "backlog"}, empty))
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "ready", "0001", "--assignee", "issue-writer", "--dir", str(root)],
            env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
            capture_output=True, text=True,
        )
        check(proc.returncode == 0 and "warning" not in proc.stderr, f"ready for the writer warned: {proc.stderr}")

        # ana issue ready: warns on stderr, still moves it, exits 0
        path.write_text(ana_items.dump({**base, "state": "backlog"}, shaped))
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "ready", "0001", "--dir", str(root)],
            env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
            capture_output=True, text=True,
        )
        check(proc.returncode == 0, f"ready with warnings failed: {proc.returncode} {proc.stderr}")
        for message in (uncovered, pending):
            check(f"ana: warning: {message}" in proc.stderr, f"ready stderr missed {message!r}: {proc.stderr}")
        check(ana_items.read(path)["state"] == "ready", "ready did not move the item")

        # an old item moves with no warning
        (issues / "0002-old.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Old", "state": "backlog", "severity": "low"},
            "\n# 0002 — Old\n\n**Done criteria:**\n- it works\n",
        ))
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "ready", "0002", "--dir", str(root)],
            env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
            capture_output=True, text=True,
        )
        check(proc.returncode == 0 and "warning" not in proc.stderr, f"old item ready warned: {proc.stderr}")

        # Requirements or checks written in a form the parser does not read warn instead of passing silently
        req_unparsed = '## Requirements names a requirement but has no "- R-n: …" line'
        eval_unparsed = '## Eval names a check but has no "- E-n (covers R-…) · …" line'
        bold = (
            "\n# 0001 — Bold\n\n" + ana_items.NEW_SHAPE_BODY
            .replace("## Requirements\n", "## Requirements\n\n- **R-1:** the thing works.\n", 1)
            .replace("**Checks**\n", "**Checks**\n\n- **E-1:** run it; it prints ok.\n", 1)
        )
        # (a) bold form as backlog and as ready for the issue writer: both new messages
        path.write_text(ana_items.dump({**base, "state": "backlog"}, bold))
        _, got, _ = messages(root, registry)
        check(got == [req_unparsed, eval_unparsed], f"bold-form backlog warnings: {got}")
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": "issue-writer"}, bold))
        _, got, _ = messages(root, registry)
        check(got == [req_unparsed, eval_unparsed], f"bold-form issue-writer warnings: {got}")
        # (b) a done item gives none
        path.write_text(ana_items.dump({**base, "state": "done"}, bold))
        _, got, _ = messages(root, registry)
        check(got == [], f"bold-form done warned: {got}")
        # (c) only the requirement in bold form, with a parsed check
        bold_req = bold.replace(
            "**Checks**\n\n- **E-1:** run it; it prints ok.",
            "**Checks**\n\n- E-1 (covers R-1) · run it",
        )
        path.write_text(ana_items.dump({**base, "state": "backlog"}, bold_req))
        _, got, _ = messages(root, registry)
        check(got == ["E-1 covers R-1, which is not a requirement", req_unparsed], f"bold requirement warnings: {got}")
        # only the check in bold form, with a parsed requirement
        bold_check = bold.replace(
            "## Requirements\n\n- **R-1:** the thing works.",
            "## Requirements\n\n- R-1: the thing works.",
        )
        path.write_text(ana_items.dump({**base, "state": "backlog"}, bold_check))
        _, got, _ = messages(root, registry)
        check(got == ["R-1 is covered by no check", eval_unparsed], f"bold check warnings: {got}")
        # (d) parsed requirements and checks give neither new message
        parsed = bold_req.replace(
            "## Requirements\n\n- **R-1:** the thing works.",
            "## Requirements\n\n- R-1: the thing works.",
        )
        path.write_text(ana_items.dump({**base, "state": "backlog"}, parsed))
        _, got, _ = messages(root, registry)
        check(got == [], f"parsed item warned: {got}")
        # (e) the empty skeleton gives none
        skeleton = "\n# 0001 — Skeleton\n\n" + ana_items.NEW_SHAPE_BODY
        path.write_text(ana_items.dump({**base, "state": "backlog"}, skeleton))
        _, got, _ = messages(root, registry)
        check(got == [], f"empty skeleton warned: {got}")
        # (f) an old-shape item naming R-1 in its done criteria gives none
        old_named = "\n# 0001 — Old\n\n**Done criteria:**\n- R-1: it works\n"
        path.write_text(ana_items.dump({**base, "state": "ready", "assignee": ana_items.HUMAN}, old_named))
        _, got, _ = messages(root, registry)
        check(got == [], f"old item naming R-1 warned: {got}")
        # ana issue ready prints both new warnings on stderr and still moves the item
        path.write_text(ana_items.dump({**base, "state": "backlog"}, bold))
        proc = subprocess.run(
            [sys.executable, str(ana_cli), "issue", "ready", "0001", "--dir", str(root)],
            env={k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_DISPATCH_LOG")},
            capture_output=True, text=True,
        )
        check(proc.returncode == 0, f"ready with unparsed form failed: {proc.returncode} {proc.stderr}")
        for message in (req_unparsed, eval_unparsed):
            check(f"ana: warning: {message}" in proc.stderr, f"ready stderr missed {message!r}: {proc.stderr}")
        check(ana_items.read(path)["state"] == "ready", "ready did not move the unparsed-form item")

        # prose naming R-1 with no `- R-n:` line warns, and an E-n only inside a fenced script warns
        prose_req = "\n# 0001 — Prose\n\n## Requirements\n\nThis covers R-1 above.\n\n## Eval\n\n**Checks**\n\n- E-1 (covers R-1) · run it\n"
        path.write_text(ana_items.dump({**base, "state": "backlog"}, prose_req))
        _, got, _ = messages(root, registry)
        check(got == ["E-1 covers R-1, which is not a requirement", req_unparsed], f"prose requirement warning: {got}")
        fenced_eval = "\n# 0001 — Fenced\n\n## Requirements\n\n- R-1: one\n\n## Eval\n\n**Checks**\n\n```bash\necho E-2\n```\n"
        path.write_text(ana_items.dump({**base, "state": "backlog"}, fenced_eval))
        _, got, _ = messages(root, registry)
        check(got == ["R-1 is covered by no check", eval_unparsed], f"fenced eval warning: {got}")
        # a check line with a fenced script under it still parses
        fenced_check = (
            "\n# 0001 — Fenced check\n\n## Requirements\n\n- R-1: one\n\n## Eval\n\n**Checks**\n\n"
            "- E-1 (covers R-1) · run this:\n\n```bash\necho ok\n```\n"
        )
        path.write_text(ana_items.dump({**base, "state": "backlog"}, fenced_check))
        _, got, _ = messages(root, registry)
        check(got == [], f"fenced check parsed: {got}")


def main() -> None:
    test_ship_mode()
    test_review_mode()
    test_migrate_approval_review_mode()
    test_rewrite_approval_text_boundaries()
    test_migrate_ship_mode_rule_files_opt_in()
    test_round_trip()
    test_backslash_round_trip()
    test_tag_list()
    test_tags_column()
    test_invalid()
    test_index_keeps_hand_text()
    test_index_dependency_reasons()
    test_new_item_and_duplicates()
    test_take_and_hand_over()
    test_blocked_by()
    test_human_reason()
    test_interactive_start()
    test_interactive_start_resets_handoffs()
    test_no_flag_abbreviations()
    test_validate_accepts_interactive_session()
    test_validate_names_the_compass()
    test_new_shape_skeleton()
    test_coordinate_and_mine()
    test_log()
    test_review_and_ship_path()
    test_approve_refused_in_run()
    test_migrate_states()
    test_defer()
    test_defer_after_offset()
    test_append_log()
    test_ready_and_backlog()
    test_split_and_close()
    test_close_moves_into_closed_dir()
    test_move_closed()
    test_migrate_apply()
    test_migrate_in_place_plain_heading()
    test_dependencies()
    test_metadata_cli_and_validation()
    test_priority_sorting_and_cli_help()
    test_migrate_priorities()
    test_label_catalog_validation_and_cli()
    test_changelog_review_gate()
    test_changelog_lists_item_matches_server_whitespace()
    test_close_changelog_reminder()
    test_cli_dispatch_log_isolation()
    test_eval_sections()
    test_eval_freeze()
    test_eval_freeze_seam()
    test_new_shape_validation()
    test_origin_stamp()
    test_mine_progress()
    test_mine_poll()
    print("ok: ana items")


if __name__ == "__main__":
    main()
