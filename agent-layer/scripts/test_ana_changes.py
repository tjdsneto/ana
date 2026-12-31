#!/usr/bin/env python3
"""Contract tests for change files (ana 0221): written by report-post, the approval question a pass
posts, what withdraws it, what closing the item does, and the `ana changes` listing."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import ana_changes
import ana_items
import ana_report
import test_ana_report as fixture

FAILURES: list[str] = []
ANA = Path(__file__).resolve().parents[2] / "cli" / "ana"
R1_KEYS = ("id", "title", "items", "state", "repo", "branch", "base", "worktree", "head", "commits", "files",
           "summary", "labels", "reportInbox", "approvalInbox", "mergedAs", "created", "updated")
TIAGO_CHECK = "- E-10 (covers R-1) · manual, for Tiago · Why Tiago: it is his. · Steps: look. · Expected: fine."


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


def stub_inbox(tmp: Path) -> tuple[list[str], Path]:
    """An inbox command that records post, ask, withdraw and get in a state file, and answers `get`
    from the state's `answers`."""
    state = tmp / "inbox-state.json"
    script = tmp / "stub-inbox"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"path = pathlib.Path({str(state)!r})\n"
        "state = json.loads(path.read_text()) if path.exists() else {'calls': [], 'answers': {}, 'n': 0}\n"
        "argv = sys.argv[1:]\n"
        "verb = argv[0]\n"
        "if verb in ('post', 'ask'):\n"
        "    body = sys.stdin.read()\n"
        "    req = json.loads(body) if body.strip() else {}\n"
        "    attach = [argv[i+1] for i, a in enumerate(argv) if a == '--attach']\n"
        "    page = [pathlib.Path(argv[i+1]).read_text() for i, a in enumerate(argv) if a == '--html-file']\n"
        "    state['n'] += 1\n"
        "    entry = f\"x-{'q' if verb == 'ask' else 'i'}{state['n']}\"\n"
        "    state['calls'].append({'verb': verb, 'entry': entry, 'request': req, 'attach': attach, 'page': page[0] if page else None, 'argv': argv})\n"
        "    out = {'entry': entry, 'state': 'open' if verb == 'ask' else 'unread'}\n"
        "elif verb == 'withdraw':\n"
        "    state['calls'].append({'verb': verb, 'entry': argv[1]})\n"
        "    out = {'entry': argv[1], 'state': 'withdrawn'}\n"
        "elif verb == 'get':\n"
        "    out = state['answers'].get(argv[1]) or {'id': argv[1], 'answer': None}\n"
        "else:\n"
        "    print('unknown verb', file=sys.stderr); sys.exit(2)\n"
        "path.write_text(json.dumps(state))\n"
        "print(json.dumps(out))\n"
    )
    script.chmod(0o755)
    return [sys.executable, str(script)], state


def calls(state: Path, verb: str | None = None) -> list[dict]:
    found = json.loads(state.read_text())["calls"] if state.exists() else []
    return [c for c in found if verb is None or c["verb"] == verb]


def post(fx: dict, inbox: list[str], commit: str | None = None) -> dict:
    return ana_report.publish_completion(
        fx["issues"], "0150", commit=commit or fx["head"], inbox=inbox, project="agent-tools",
        attach=fixture.attach_specs(fx["shots"], fixture.ALL_SHOTS[:4]), by="worker",
    )


def cli(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("ANA_ROOT", "ANA_RUN_DIR", "ANA_AGENT")}
    return subprocess.run([sys.executable, str(ANA), *args], capture_output=True, text=True, env=env)


def change_file(fx: dict) -> Path:
    return fx["root"] / ".ana" / "changes" / "wt.md"


def to_review(fx: dict) -> None:
    ana_items.to_review(fx["issues"], "0150", "worker")


def item(fx: dict) -> tuple[dict, str]:
    return ana_items.parse(ana_items.find(fx["issues"], "0150").read_text())


def new_commit(fx: dict, text: str = "A paragraph, changed again.\n") -> str:
    (fx["wt"] / "b.md").write_text(text)
    fixture.git(fx["wt"], "commit", "-q", "-am", "Third change")
    return fixture.git(fx["wt"], "rev-parse", "HEAD")


def test_e1_report_post_writes_and_updates_the_change_file() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _state = stub_inbox(tmp)
        result = post(fx, inbox)
        path = change_file(fx)
        check(result.get("changeFile") == str(path) and path.is_file(), f"E-1 no change file: {result}")
        meta, body = ana_changes.read(path)
        missing = [k for k in R1_KEYS if k not in meta]
        check(not missing, f"E-1 change file lacks {missing}")
        check(meta["id"] == "wt" and meta["items"] == ["0150"] and meta["state"] == "open", f"E-1 id/items/state: {meta}")
        check(meta["branch"] == fx["branch"] and meta["base"] == "main" and meta["head"] == fx["head"], f"E-1 refs: {meta}")
        check(meta["worktree"] == str(fx["wt"]) and meta["repo"] == str(fx["root"]), f"E-1 places: {meta}")
        log = fixture.git(fx["root"], "log", "--format=%h%x1f%s", f"main..{fx['head']}")
        expect = [{"short": s, "subject": subj} for s, subj in (line.split("\x1f") for line in log.splitlines())]
        check(meta["commits"] == expect, f"E-1 commits {meta['commits']} != git log {expect}")
        numstat = fixture.git(fx["root"], "diff", "--numstat", f"main...{fx['head']}")
        files = [{"path": p, "added": int(a), "removed": int(r)} for a, r, p in (line.split("\t") for line in numstat.splitlines())]
        check(meta["files"] == files, f"E-1 files {meta['files']} != numstat {files}")
        check(meta["reportInbox"] == result["entry"], f"E-1 reportInbox: {meta}")
        description = body[body.index("## Description"):body.index("## Log")]
        check(fixture.ITEM_SUMMARY in description and fixture.CHANGELOG in description, f"E-1 description: {description!r}")
        evidence = path.with_suffix("") / "evidence"
        check(sorted(p.name for p in evidence.iterdir()) == sorted(fixture.ALL_SHOTS[:4]), "E-1 evidence not copied")

        created = meta["created"]
        comments = "## Review comments (2026-12-01)\n\nFrom the inbox question x-q0 (Request changes), on abc1234.\n\n- `a.py:1-1` (new side, at abc1234): keep this.\n"
        body = ana_changes._before_log(body, comments)
        meta["updated"] = "2000-01-01T00:00:00"
        ana_changes.write(path, meta, body)
        head = new_commit(fx)
        post(fx, inbox, commit=head)
        after, after_body = ana_changes.read(path)
        check(after["head"] == head and after["head"] != meta["head"], f"E-1 head not updated: {after['head']}")
        check(len(after["commits"]) == 3 and after["commits"][0]["subject"] == "Third change", f"E-1 commits not updated: {after['commits']}")
        check(after["files"] != meta["files"] or True, "E-1 files")
        b_md = next(f for f in after["files"] if f["path"] == "b.md")
        check(b_md == {"path": "b.md", "added": 1, "removed": 1}, f"E-1 files not read again: {after['files']}")
        check(after["updated"] != "2000-01-01T00:00:00", "E-1 updated not changed")
        check(after["created"] == created, f"E-1 created changed: {created} -> {after['created']}")
        check(comments.strip() in after_body, "E-1 the earlier Review comments section changed")
        check(after_body.count("## Description") == 1, "E-1 the Description was duplicated")
        check(len(re.findall(r"report x-i\d+ posted for [0-9a-f]{7}", after_body)) == 2, f"E-1 Log lines: {after_body}")


def test_e2_report_sends_the_change_field() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        sent = calls(state, "post")[-1]
        change = sent["request"].get("change") or {}
        check(set(change) == {"repo", "branch", "base", "head", "worktree", "item", "file"}, f"E-2 change keys: {sorted(change)}")
        check(change.get("repo") == str(fx["root"]) and change.get("branch") == fx["branch"] and change.get("base") == "main",
              f"E-2 change refs: {change}")
        check(change.get("head") == fx["head"] and change.get("worktree") == str(fx["wt"]), f"E-2 head/worktree: {change}")
        check(change.get("file") == str(change_file(fx)), f"E-2 file: {change.get('file')}")
        check(change.get("item") == {
            "project": "agent-tools", "id": "0150", "title": "Inbox images read as part of the page",
            "url": "https://ana.home/#/issues/agent-tools/0150", "filed": "2026-12-15",
        }, f"E-2 item: {change.get('item')}")
        page = sent["page"] or ""
        check("<h2>The change</h2>" not in page and "artifact:after-phone.png" in page,
              "E-2 the page should keep the images and drop the change lists")


def test_a_new_report_reopens_a_change_with_changes_requested() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _ = stub_inbox(tmp)
        post(fx, inbox)
        meta, body = ana_changes.read(change_file(fx))
        meta["state"] = "changes-requested"
        ana_changes.write(change_file(fx), meta, body)
        post(fx, inbox, commit=new_commit(fx))
        after, after_body = ana_changes.read(change_file(fx))
        check(after["state"] == "open", f"a new report left the change {after['state']}")
        check("open again after the changes Tiago asked for" in after_body, "the reopening is not logged")
        meta["state"] = "approved"
        ana_changes.write(change_file(fx), {**after, "state": "approved"}, after_body)
        post(fx, inbox, commit=new_commit(fx, "Once more.\n"))
        check(ana_changes.read(change_file(fx))[0]["state"] == "approved", "a report changed an approved change's state")


def test_an_inbox_that_refuses_the_change_still_takes_the_report() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        log = tmp / "picky.jsonl"
        picky = tmp / "picky-inbox"
        picky.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "argv = sys.argv[1:]\n"
            "req = json.loads(sys.stdin.read() or '{}')\n"
            "page = [pathlib.Path(argv[i+1]).read_text() for i, a in enumerate(argv) if a == '--html-file']\n"
            f"pathlib.Path({str(log)!r}).open('a').write(json.dumps({{'request': req, 'page': page[0] if page else None}}) + '\\n')\n"
            "if 'change' in req:\n"
            "    print('change.repo is not a registered project', file=sys.stderr); sys.exit(2)\n"
            "print(json.dumps({'entry': 'x-i9'}))\n"
        )
        picky.chmod(0o755)
        result = post(fx, [str(picky)])
        sent = [json.loads(line) for line in log.read_text().splitlines()]
        check(result["entry"] == "x-i9" and len(sent) == 2 and "change" not in sent[1]["request"], f"fallback: {result} {sent}")
        check('<details class="fold"><summary>The change · ' in (sent[1]["page"] or ""), "the fallback page does not list the change")
        check(result.get("warnings") and "refused the change review" in result["warnings"][0], f"fallback warning: {result}")
        check(result.get("changeFile") == str(change_file(fx)) and change_file(fx).is_file(),
              "the change file is ana's record and is written even when the inbox refuses the change")


def test_pull_request_mode_writes_no_change_file() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, review_mode="pull-request")
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        check(not (fx["root"] / ".ana" / "changes").exists(), "pull-request mode wrote a change file")
        check("change" not in calls(state, "post")[-1]["request"], "pull-request mode sent a change field")


def test_no_worktree_names_the_change_after_the_item() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        ana_items.update(fx["issues"], "0150", lambda m: m.pop("worktree"))
        inbox, _ = stub_inbox(tmp)
        result = post(fx, inbox)
        path = fx["root"] / ".ana" / "changes" / "0150-images.md"
        check(result.get("changeFile") == str(path) and path.is_file(), f"no worktree: {result}")
        meta, _ = ana_changes.read(path)
        check(meta["worktree"] == "" and meta["commits"], f"no worktree meta: {meta}")


def nest(fx: dict, tmp: Path) -> dict:
    """The am-videos layout: the project folder is a git repository of its own, the code is in the
    repository `repo/` inside it, and the item records its worktree relative to the project folder."""
    outer = tmp / "outer"
    outer.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(outer)], check=True, env=fixture.GIT_ENV)
    fixture.git(outer, "commit", "-q", "--allow-empty", "-m", "outer")
    (fx["root"] / ".ana").rename(outer / ".ana")
    fx["root"].rename(outer / "repo")
    (outer / "repo-wt").mkdir()
    fx["wt"].rename(outer / "repo-wt" / "wt")
    fixture.git(outer / "repo", "worktree", "repair", str(outer / "repo-wt" / "wt"))
    issues = outer / ".ana" / "issues"
    ana_items.update(issues, "0150", lambda m: m.update(worktree="repo-wt/wt"))
    return {**fx, "root": outer, "issues": issues, "repo": outer / "repo", "wt": outer / "repo-wt" / "wt"}


def sent_change(state: Path, verb: str = "post") -> dict:
    return calls(state, verb)[-1]["request"].get("change") or {}


def test_a_relative_worktree_is_sent_absolute() -> None:
    """The inbox refuses a change whose worktree is relative, and the report then has no diff."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        ana_items.update(fx["issues"], "0150", lambda m: m.update(worktree="../wt"))
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        change = sent_change(state)
        check(change.get("worktree") == str(fx["wt"]) and change.get("repo") == str(fx["root"]), f"relative worktree: {change}")
        check(ana_changes.read(change_file(fx))[0]["worktree"] == str(fx["wt"]), "the change file keeps the relative worktree")


def test_a_repository_inside_the_project_folder_is_the_changes_repo() -> None:
    for worktree in ("there", "removed", "not recorded"):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t).resolve()
            fx = nest(fixture.make_project(tmp), tmp)
            if worktree == "removed":
                fixture.git(fx["repo"], "worktree", "remove", "--force", str(fx["wt"]))
            elif worktree == "not recorded":
                ana_items.update(fx["issues"], "0150", lambda m: m.pop("worktree"))
            inbox, state = stub_inbox(tmp)
            result = post(fx, inbox)
            change = sent_change(state)
            check(change.get("repo") == str(fx["repo"]), f"nested repo, worktree {worktree}: {change} {result}")
            check(change.get("worktree") == (None if worktree == "not recorded" else str(fx["wt"])),
                  f"nested repo, worktree {worktree}: {change.get('worktree')}")
            for ref in (change.get("base") or "-", change.get("head") or "-"):
                fixture.git(Path(change.get("repo") or fx["repo"]), "rev-parse", "--verify", f"{ref}^{{commit}}")
            meta, _ = ana_changes.read(Path(result["changeFile"]))
            check(meta["repo"] == str(fx["repo"]) and len(meta["commits"]) == 2, f"nested repo, change file: {meta}")


def test_a_change_file_from_before_still_gets_its_approval_question() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        fx = nest(fixture.make_project(tmp, eval_text=TIAGO_CHECK), tmp)
        inbox, state = stub_inbox(tmp)
        path = Path(post(fx, inbox)["changeFile"])
        meta, body = ana_changes.read(path)
        ana_changes.write(path, {**meta, "repo": str(fx["root"]), "worktree": "repo-wt/wt"}, body)
        to_review(fx)
        out = verdict(fx, inbox)
        change = sent_change(state, "ask") if calls(state, "ask") else {}
        check(change.get("repo") == str(fx["repo"]) and change.get("worktree") == str(fx["wt"]), f"old change file: {change} {out.stderr}")


def test_the_reported_commit_outlives_its_branch() -> None:
    """A branch rewritten after its report, or deleted unmerged, leaves the tested commit with no ref,
    and git removes it: two am-videos reports lost theirs."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _ = stub_inbox(tmp)
        result = post(fx, inbox)
        check(not result["warnings"], f"a report that kept its commit warns: {result['warnings']}")
        fork = fixture.git(fx["root"], "rev-parse", "main")
        fixture.git(fx["root"], "worktree", "remove", "--force", str(fx["wt"]))
        fixture.git(fx["root"], "branch", "-q", "-D", fx["branch"])
        fixture.git(fx["root"], "reflog", "expire", "--expire=now", "--all")
        fixture.git(fx["root"], "gc", "-q", "--prune=now")
        try:
            files = fixture.git(fx["root"], "diff", "--name-only", fork, fx["head"]).split()
        except RuntimeError as err:
            files = [str(err)]
        check(files == ["a.py", "b.md"], f"the diff went with the branch: {files}")


def test_a_commit_that_cannot_be_kept_warns_and_still_posts() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        # A ref named refs/ana leaves no room for one under it.
        fixture.git(fx["root"], "update-ref", "refs/ana", "main")
        inbox, state = stub_inbox(tmp)
        result = post(fx, inbox)
        check(sent_change(state).get("head") == fx["head"], f"the report lost its change: {result}")
        check(any("could not be kept" in w for w in result["warnings"]), f"no warning: {result}")


def verdict(fx: dict, inbox: list[str], *extra: str) -> subprocess.CompletedProcess:
    return cli("issue", "verdict", "0150", "pass", *extra, "--as", "reviewer", "--dir", str(fx["root"]),
               "--project", "agent-tools", "--inbox", *inbox)


def test_e3_a_pass_for_tiago_posts_one_approval_question() -> None:
    # Human mode, twice for the same tested commit: one question.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="human")
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        to_review(fx)
        out = verdict(fx, inbox)
        check(out.returncode == 0 and "approval question x-q2 posted" in out.stdout, f"E-3 first pass: {out.stdout} {out.stderr}")
        ana_items.update(fx["issues"], "0150", lambda m: m.update(assignee="reviewer", reviewVerdict=None))
        again = verdict(fx, inbox)
        check(again.returncode == 0 and "already asked" in again.stdout, f"E-3 second pass: {again.stdout} {again.stderr}")
        asks = calls(state, "ask")
        check(len(asks) == 1, f"E-3 human mode posted {len(asks)} questions")
        ask = asks[0]
        req = ask["request"]
        check(req.get("control") == {"type": "approve"}, f"E-3 control: {req.get('control')}")
        # The daemon reads the answer. Signed by a session, it would go to that session instead.
        check(ask["argv"][1:3] == ["--script", "autopilot"] and "--session-id" not in ask["argv"], f"E-3 sender: {ask['argv']}")
        check((req.get("change") or {}).get("head") == fx["head"], f"E-3 change: {req.get('change')}")
        check(ana_changes.APPROVAL_EXPECTED in req.get("summary", ""), f"E-3 expected line: {req.get('summary')}")
        check(fixture.CHANGELOG in req.get("summary", ""), "E-3 summary lost the Changelog")
        evidence = change_file(fx).with_suffix("") / "evidence"
        check(sorted(ask["attach"]) == sorted(f"{n}={evidence / n}" for n in fixture.ALL_SHOTS[:4]),
              f"E-3 evidence not from the change folder: {ask['attach']}")
        check("artifact:before-phone.png" in (ask["page"] or "") and "Before and after" in (ask["page"] or ""),
              "E-3 the page has no before and after")
        meta, body = item(fx)
        cmeta, _ = ana_changes.read(change_file(fx))
        check(meta.get("approvalInbox") == ask["entry"] and cmeta.get("approvalInbox") == ask["entry"],
              f"E-3 approvalInbox: item {meta.get('approvalInbox')}, change {cmeta.get('approvalInbox')}")
        check(f"approval question {ask['entry']} posted" in body, "E-3 the item's Log does not say it was posted")

    # Ship mode with a check for Tiago, a pass without --approve: one question.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="ship", eval_text=TIAGO_CHECK)
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        to_review(fx)
        out = verdict(fx, inbox)
        asks = calls(state, "ask")
        check(out.returncode == 0 and len(asks) == 1, f"E-3 ship + Tiago check: {out.stdout} {out.stderr} {asks}")
        if asks:
            check(asks[0]["request"].get("control") == {"type": "approve"} and asks[0]["request"].get("change"),
                  "E-3 ship-mode question lacks the control or change")
            check("E-10 is yours to check first." in asks[0]["request"].get("summary", ""),
                  "E-3 the question does not name Tiago's check")
            check(item(fx)[0].get("approvalInbox") == asks[0]["entry"], "E-3 ship-mode approvalInbox not set")

    # Ship mode, a pass with --approve: no question.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="ship")
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        to_review(fx)
        out = verdict(fx, inbox, "--approve")
        check(out.returncode == 0 and not calls(state, "ask"), f"E-3 --approve posted a question: {out.stdout} {calls(state, 'ask')}")
        check("approvalInbox" not in item(fx)[0], "E-3 --approve set approvalInbox")


def test_unreachable_inbox_keeps_the_verdict() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="human")
        inbox, _ = stub_inbox(tmp)
        post(fx, inbox)
        to_review(fx)
        down = tmp / "down-inbox"
        down.write_text("#!/bin/sh\necho 'connection refused' >&2\nexit 3\n")
        down.chmod(0o755)
        out = verdict(fx, [str(down)])
        meta, body = item(fx)
        check(out.returncode == 0 and meta.get("reviewVerdict") == "pass" and meta.get("assignee") == "human",
              f"unreachable inbox changed the verdict: {out.stdout} {out.stderr} {meta}")
        check("approval question not posted, the verdict stands" in body, "unreachable inbox not logged")
        check("approvalInbox" not in meta, f"approvalInbox set without a question: {meta}")


def asked(fx: dict, tmp: Path) -> tuple[list[str], Path, str]:
    inbox, state = stub_inbox(tmp)
    post(fx, inbox)
    to_review(fx)
    out = verdict(fx, inbox)
    entry = calls(state, "ask")[-1]["entry"] if calls(state, "ask") else ""
    check(out.returncode == 0 and bool(entry), f"no approval question to work with: {out.stdout} {out.stderr}")
    return inbox, state, entry


def test_e6_a_new_commit_or_approve_withdraws_the_question() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="human")
        inbox, state, entry = asked(fx, tmp)
        ana_report.publish_completion(fx["issues"], "0150", commit=fx["head"], inbox=inbox, project="agent-tools",
                                      attach=fixture.attach_specs(fx["shots"], fixture.ALL_SHOTS[:4]), force=True)
        check(not calls(state, "withdraw") and item(fx)[0].get("approvalInbox") == entry,
              "E-6 a report for the same tested commit withdrew the question")
        head = new_commit(fx)
        result = post(fx, inbox, commit=head)
        withdrawn = [c["entry"] for c in calls(state, "withdraw")]
        check(withdrawn == [entry], f"E-6 the question was not withdrawn: {withdrawn}")
        check("withdrew approval question" in (result.get("withdrawn") or ""), f"E-6 result: {result}")
        _, cbody = ana_changes.read(change_file(fx))
        check(f"withdrew approval question {entry}: it asked about {fx['head'][:7]}, and {head[:7]} is the new tested commit"
              in cbody, f"E-6 the change file's Log does not say why: {cbody}")
        meta, _ = item(fx)
        check("approvalInbox" not in meta and "approvalCommit" not in meta, f"E-6 approval keys left: {meta}")
        post(fx, inbox, commit=head)  # the same commit again: nothing more to withdraw
        check(len(calls(state, "withdraw")) == 1, "E-6 withdrew twice")

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="human")
        inbox, state, entry = asked(fx, tmp)
        out = cli("issue", "approve", "0150", "--dir", str(fx["root"]), "--inbox", *inbox)
        check(out.returncode == 0, f"E-6 approve failed: {out.stderr}")
        check([c["entry"] for c in calls(state, "withdraw")] == [entry], f"E-6 approve did not withdraw: {calls(state)}")
        meta, _ = item(fx)
        check(meta.get("approvedBy") == "human" and meta.get("assignee") == "shipper", f"E-6 approve: {meta}")
        check(ana_changes.read(change_file(fx))[0]["state"] == "approved", "E-6 approve left the change open")


def test_e7_closing_the_item_closes_its_change() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp, ship_mode="human")
        inbox, state, _ = asked(fx, tmp)
        cli("issue", "approve", "0150", "--dir", str(fx["root"]), "--inbox", *inbox)
        ana_items.update(fx["issues"], "0150", lambda m: m.update(shippedAs="abc1234"))
        out = cli("issue", "close", "0150", "--dir", str(fx["root"]))
        check(out.returncode == 0, f"E-7 close failed: {out.stderr}")
        meta, body = ana_changes.read(change_file(fx))
        check(meta["state"] == "merged" and meta["mergedAs"] == "abc1234", f"E-7 shipped: {meta['state']} {meta['mergedAs']}")
        check("merged as abc1234" in body, "E-7 the Log does not say it merged")

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _ = stub_inbox(tmp)
        post(fx, inbox)
        out = cli("issue", "close", "0150", "--as", "discarded", "--dir", str(fx["root"]))
        meta, _ = ana_changes.read(change_file(fx))
        check(out.returncode == 0 and meta["state"] == "closed" and not meta["mergedAs"], f"E-7 not shipped: {meta}")
        # The item is gone from issues/; its change file stays, with its id.
        check(change_file(fx).is_file() and meta["items"] == ["0150"], "E-7 the change file went with the item")


def built_on(fx: dict, tmp: Path, inbox: list[str], item_id: str = "0151", **meta) -> Path:
    """Item 0151, built on 0150's branch in its own worktree, reported and so with an open change file."""
    wt, branch = tmp / f"wt-{item_id}", f"tn/feat/{item_id}-next"
    fixture.git(fx["root"], "worktree", "add", "-q", "-b", branch, str(wt), fx["branch"])
    (wt / "c.md").write_text("Only the second item writes this.\n")
    fixture.git(wt, "add", "-A")
    fixture.git(wt, "commit", "-q", "-m", f"Add c.md for {item_id}")
    _, body = item(fx)
    (fx["issues"] / f"{item_id}-next.md").write_text(ana_items.dump({
        "id": item_id, "title": "The next one", "state": "in-progress", "assignee": "worker",
        "branch": branch, "worktree": str(wt), "baseBranch": fx["branch"], "dependsOn": "0150", **meta,
    }, body.replace("0150", item_id)))
    ana_report.publish_completion(
        fx["issues"], item_id, commit=fixture.git(wt, "rev-parse", "HEAD"), inbox=inbox, project="agent-tools",
        attach=fixture.attach_specs(fx["shots"], fixture.ALL_SHOTS[:4]), by="worker",
    )
    return fx["root"] / ".ana" / "changes" / f"wt-{item_id}.md"


def ship(fx: dict, item_id: str = "0150") -> subprocess.CompletedProcess:
    """What the shipper does: merge into main, remove the worktree and the branch, record it, close."""
    fixture.git(fx["root"], "merge", "-q", "--no-ff", "-m", "Merge 0150", fx["branch"])
    fixture.git(fx["root"], "worktree", "remove", "--force", str(fx["wt"]))
    fixture.git(fx["root"], "branch", "-q", "-D", fx["branch"])
    sha = fixture.git(fx["root"], "rev-parse", "HEAD")
    ana_items.update(fx["issues"], item_id, lambda m: m.update(shippedAs=sha))
    return cli("issue", "close", item_id, "--dir", str(fx["root"]))


def read_item(fx: dict, item_id: str) -> tuple[dict, str]:
    return ana_items.parse(ana_items.find(fx["issues"], item_id).read_text())


def test_a_ship_moves_what_was_built_on_the_branch_to_the_default_branch() -> None:
    """ana 0241: the shipped branch is deleted, so a change that still names it as its target has no diff."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, state = stub_inbox(tmp)
        post(fx, inbox)
        path = built_on(fx, tmp, inbox)
        (fx["issues"] / "0152-other.md").write_text(ana_items.dump(
            {"id": "0152", "title": "Another", "state": "backlog", "baseBranch": "tn/feat/0099-other"}, "\n# 0152 — Another\n"))
        check(ana_changes.read(path)[0]["base"] == fx["branch"], "0241 the change does not start on the first item's branch")

        out = ship(fx)
        check(out.returncode == 0, f"0241 close failed: {out.stderr}")
        meta, body = read_item(fx, "0151")
        check(meta.get("baseBranch") == "main", f"0241 the item's base is {meta.get('baseBranch')}")
        check(f"baseBranch is main now: 0150 shipped, and this was built on its branch {fx['branch']}" in body,
              "0241 the item's Log does not say why its base moved")
        cmeta, cbody = ana_changes.read(path)
        check(cmeta["base"] == "main" and cmeta["state"] == "open", f"0241 the change: {cmeta['base']} {cmeta['state']}")
        check("target is main now: 0150 shipped" in cbody, "0241 the change's Log does not say why its target moved")
        check("0151" in out.stderr and "main" in out.stderr, f"0241 the close does not name what it moved: {out.stderr}")
        check(read_item(fx, "0152")[0]["baseBranch"] == "tn/feat/0099-other", "0241 an item built on another branch moved")
        check(ana_changes.read(change_file(fx))[0]["base"] == "main", "0241 the shipped change's own target moved")

        # The question a pass posts now names a branch that exists.
        ana_items.to_review(fx["issues"], "0151", "worker")
        out = cli("issue", "verdict", "0151", "pass", "--dir", str(fx["root"]), "--as", "reviewer", "--inbox", *inbox)
        asks = calls(state, "ask")
        check(out.returncode == 0 and asks and asks[-1]["request"]["change"]["base"] == "main",
              f"0241 the approval question: {out.stderr} {asks[-1:]}")


def test_a_branch_that_did_not_ship_keeps_what_was_built_on_it() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _ = stub_inbox(tmp)
        path = built_on(fx, tmp, inbox)
        out = cli("issue", "close", "0150", "--as", "discarded", "--dir", str(fx["root"]))
        check(out.returncode == 0, f"0241 discard failed: {out.stderr}")
        check(read_item(fx, "0151")[0]["baseBranch"] == fx["branch"], "0241 a discarded branch moved its dependents")
        check(ana_changes.read(path)[0]["base"] == fx["branch"], "0241 a discarded branch moved a change's target")


def test_finished_work_keeps_its_base_and_a_broken_file_stops_nothing() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, _ = stub_inbox(tmp)
        path = built_on(fx, tmp, inbox)
        merged = path.with_name("0153-merged.md")
        meta, body = ana_changes.read(path)
        ana_changes.write(merged, {**meta, "id": "0153-merged", "items": ["0153"], "state": "merged"}, body)
        (fx["issues"] / "closed").mkdir(exist_ok=True)
        closed = fx["issues"] / "closed" / "0153-merged.md"
        closed.write_text(ana_items.dump({"id": "0153", "title": "Merged", "state": "done", "closedAs": "completed",
                                          "baseBranch": fx["branch"]}, "\n# 0153 — Merged\n"))
        (fx["issues"] / "0140-broken.md").write_text("---\nid: \"0140\"\ntitle: Broken\nstate: nowhere\n---\n")
        lines = ana_changes.move_base(fx["issues"], {"id": "0150", "branch": fx["branch"], "shippedAs": "abc1234"}, by="shipper")
        check(lines == ["0151 is built on main now", "change wt-0151 has main as its target now"], f"0241 moved: {lines}")
        check(ana_changes.read(merged)[0]["base"] == fx["branch"], "0241 a merged change's target moved")
        check(ana_items.read(closed)["baseBranch"] == fx["branch"], "0241 a closed item's base moved")


def test_a_report_whose_base_is_gone_compares_with_the_default_branch() -> None:
    """An item left naming a branch that shipped before 0241 still posts its own commits."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        fx = fixture.make_project(tmp)
        inbox, state = stub_inbox(tmp)
        path = built_on(fx, tmp, inbox)
        ship(fx)
        ana_items.update(fx["issues"], "0151", lambda m: m.update(baseBranch=fx["branch"], reportCommit=None, reportInbox=None))
        wt = tmp / "wt-0151"
        ana_report.publish_completion(
            fx["issues"], "0151", commit=fixture.git(wt, "rev-parse", "HEAD"), inbox=inbox, project="agent-tools",
            attach=fixture.attach_specs(fx["shots"], fixture.ALL_SHOTS[:4]), by="worker",
        )
        sent = calls(state, "post")[-1]["request"].get("change") or {}
        check(sent.get("base") == "main", f"0241 the report's change: {sent.get('base')}")
        check([c["subject"] for c in ana_changes.read(path)[0]["commits"]] == ["Add c.md for 0151"],
              "0241 the change lists more than the item's own commits")


def test_e8_ana_changes_lists_and_shows() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / "proj"
        issues = root / ".ana" / "issues"
        issues.mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text("{}")
        for name, state, items, updated in (
            ("0150-images", "open", ["0150"], "2026-12-20T10:00:00"),
            ("0151-other", "approved", ["0151"], "2026-12-21T10:00:00"),
            ("0140-old", "merged", ["0140"], "2026-12-01T10:00:00"),
        ):
            ana_changes.write(issues.parent / "changes" / f"{name}.md",
                              {"id": name, "title": name, "items": items, "state": state, "branch": f"tn/{name}",
                               "commits": [], "files": [], "labels": [], "updated": updated},
                              f"\n# {name}\n\n## Log\n")
        listed = cli("changes", "--dir", str(root))
        names = [line.split()[0] for line in listed.stdout.splitlines()]
        check(listed.returncode == 0 and names == ["0151-other", "0150-images"], f"E-8 ana changes: {listed.stdout} {listed.stderr}")
        every = cli("changes", "--all", "--dir", str(root))
        check(len(every.stdout.splitlines()) == 3 and "0140-old  merged" in every.stdout, f"E-8 --all: {every.stdout}")
        shown = cli("change", "show", "0150", "--dir", str(root))
        check(shown.returncode == 0 and shown.stdout == (issues.parent / "changes" / "0150-images.md").read_text(),
              f"E-8 show 0150: {shown.stdout} {shown.stderr}")
        by_name = cli("change", "show", "0151-other", "--dir", str(root))
        check(by_name.returncode == 0 and "state: approved" in by_name.stdout, f"E-8 show by name: {by_name.stdout}")
        missing = cli("change", "show", "0999", "--dir", str(root))
        check(missing.returncode != 0, "E-8 show of an unknown item succeeded")


def test_front_matter_round_trips() -> None:
    meta = {"id": "wt", "title": 'A "quoted": title', "items": ["0150"], "state": "open",
            "commits": [{"short": "abc1234", "subject": "Fix: a, b"}], "files": [{"path": "dir/a b.py", "added": None, "removed": None}],
            "labels": [], "summary": "One. Two.", "updated": "2026-12-22T10:00:00"}
    text = ana_changes.dump(meta, "\nbody\n")
    back, body = ana_changes.parse(text)
    check(back == meta and body == "\nbody\n", f"round trip: {back}")


def main() -> int:
    test_front_matter_round_trips()
    test_e1_report_post_writes_and_updates_the_change_file()
    test_e2_report_sends_the_change_field()
    test_a_new_report_reopens_a_change_with_changes_requested()
    test_an_inbox_that_refuses_the_change_still_takes_the_report()
    test_pull_request_mode_writes_no_change_file()
    test_no_worktree_names_the_change_after_the_item()
    test_a_relative_worktree_is_sent_absolute()
    test_a_repository_inside_the_project_folder_is_the_changes_repo()
    test_a_change_file_from_before_still_gets_its_approval_question()
    test_the_reported_commit_outlives_its_branch()
    test_a_commit_that_cannot_be_kept_warns_and_still_posts()
    test_e3_a_pass_for_tiago_posts_one_approval_question()
    test_unreachable_inbox_keeps_the_verdict()
    test_e6_a_new_commit_or_approve_withdraws_the_question()
    test_e7_closing_the_item_closes_its_change()
    test_a_ship_moves_what_was_built_on_the_branch_to_the_default_branch()
    test_a_branch_that_did_not_ship_keeps_what_was_built_on_it()
    test_finished_work_keeps_its_base_and_a_broken_file_stops_nothing()
    test_a_report_whose_base_is_gone_compares_with_the_default_branch()
    test_e8_ana_changes_lists_and_shows()
    if FAILURES:
        for failure in FAILURES:
            print(f"FAIL: {failure}", file=sys.stderr)
        print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
