#!/usr/bin/env python3
"""Contract tests for the error registry (.ana/errors.json and agent-layer/errors.json) and its commands."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
import ana_errors
import ana_items

CLI = ROOT / "cli" / "ana"
GLOBAL = SCRIPTS.parent / "errors.json"


def fail(msg: str) -> NoReturn:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: object, msg: str) -> None:
    if not cond:
        fail(msg)


def refuses(fn, kind=ana_items.ItemError) -> str:
    try:
        fn()
    except kind as err:
        return str(err)
    fail(f"{fn} did not refuse")
    return ""


def make_item(issues: Path, item_id: str = "0001", state: str = "in-progress", **meta: str) -> Path:
    issues.mkdir(parents=True, exist_ok=True)
    path = issues / f"{item_id}-thing.md"
    path.write_text(ana_items.dump({"id": item_id, "title": "thing", "state": state, **meta}, f"\n# {item_id} — thing\n"))
    return path


def test_add_and_status() -> None:
    """A stop entry is active at once; a resolve entry is pending until approved; a repeat updates in place."""
    store = ana_errors.empty_store("project", "proj")
    stop = ana_errors.add(store, slug="secret-read", error_class="stop", signature="op read fails",
                          steps="ask Tiago", today="2031-01-01")
    check(stop["status"] == "active" and "attempts" not in stop, f"stop entry not active: {stop}")
    fix = ana_errors.add(store, slug="port-taken", error_class="resolve", signature="EADDRINUSE on 8796",
                         steps="stop the old server", attempts=1, cause="a stale server", source="0042",
                         today="2031-01-01")
    check(fix["status"] == "pending" and fix["attempts"] == 1, f"resolve entry not pending: {fix}")
    again = ana_errors.add(store, slug="port-taken", error_class="resolve", signature="EADDRINUSE on 8796",
                           steps="stop the old server, then retry", attempts=1, today="2031-01-02")
    check(len(store["errors"]) == 2, f"a repeat slug made a second entry: {store['errors']}")
    check((again["first_seen"], again["last_seen"], again["count"]) == ("2031-01-01", "2031-01-02", 2),
          f"repeat did not keep first_seen and count: {again}")
    check(again["cause"] == "a stale server" and again["source"] == "0042", f"repeat dropped fields it did not set: {again}")
    check(refuses(lambda: ana_errors.add(store, slug="Bad Slug", error_class="stop", signature="x", steps="y",
                                         today="2031-01-01")), "bad slug accepted")
    check(refuses(lambda: ana_errors.add(store, slug="x", error_class="maybe", signature="x", steps="y",
                                         today="2031-01-01")), "unknown class accepted")
    check(refuses(lambda: ana_errors.add(store, slug="x", error_class="resolve", signature="", steps="y",
                                         today="2031-01-01")), "empty signature accepted")
    check(refuses(lambda: ana_errors.add(store, slug="x", error_class="resolve", signature="x", steps="y",
                                         attempts=0, today="2031-01-01")), "zero attempts accepted")


def test_approve_and_loosening() -> None:
    """Approval makes a resolve entry active; changing an approved entry's policy sends it back to pending,
    a repeat that changes nothing keeps it active, and turning it into a stop needs no approval."""
    store = ana_errors.empty_store("project", "proj")
    ana_errors.add(store, slug="port-taken", error_class="resolve", signature="EADDRINUSE", steps="kill it",
                   attempts=1, today="2031-01-01")
    entry = ana_errors.approve(store, "port-taken", by="human", today="2031-01-03", via="ib-abcd")
    check((entry["status"], entry["approvedBy"], entry["approved"], entry["approvedVia"])
          == ("active", "human", "2031-01-03", "ib-abcd"), f"approve did not activate: {entry}")
    check(refuses(lambda: ana_errors.approve(store, "port-taken", by="human", today="2031-01-03")),
          "approving an active entry did not refuse")
    same = ana_errors.add(store, slug="port-taken", error_class="resolve", signature="EADDRINUSE", steps="kill it",
                          attempts=1, source="0050", today="2031-01-04")
    check(same["status"] == "active" and same["approvedBy"] == "human", f"an unchanged repeat lost its approval: {same}")
    looser = ana_errors.add(store, slug="port-taken", error_class="resolve", signature="EADDRINUSE", steps="kill it",
                            attempts=3, today="2031-01-05")
    check(looser["status"] == "pending" and "approvedBy" not in looser and "approved" not in looser,
          f"a changed policy kept its approval: {looser}")
    stricter = ana_errors.add(store, slug="port-taken", error_class="stop", signature="EADDRINUSE",
                              steps="ask Tiago", today="2031-01-06")
    check(stricter["status"] == "active" and "attempts" not in stricter, f"turning it into a stop did not activate: {stricter}")
    check(refuses(lambda: ana_errors.approve(store, "port-taken", by="human", today="2031-01-06")),
          "approving a stop entry did not refuse")
    check(refuses(lambda: ana_errors.approve(store, "missing", by="human", today="2031-01-06")),
          "approving a missing slug did not refuse")


def test_load_and_lookup() -> None:
    """A missing file is an empty store, a broken one refuses, and the project entry beats the global one."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        missing = ana_errors.load(tmp / "errors.json", "project", "proj")
        check(missing["errors"] == [] and missing["scope"] == "project", f"missing file not an empty store: {missing}")
        (tmp / "bad.json").write_text("{")
        check(refuses(lambda: ana_errors.load(tmp / "bad.json", "project", "proj")), "broken JSON did not refuse")
        (tmp / "nolist.json").write_text('{"version": 1}')
        check(refuses(lambda: ana_errors.load(tmp / "nolist.json", "project", "proj")), "a store with no list did not refuse")
        project = ana_errors.empty_store("project", "proj")
        world = ana_errors.empty_store("global")
        ana_errors.add(world, slug="busy", error_class="resolve", signature="g", steps="g", attempts=3, today="2031-01-01")
        ana_errors.approve(world, "busy", by="human", today="2031-01-01")
        found = ana_errors.lookup("busy", project, world)
        check(found is not None and found[0] == "global", f"global entry not found: {found}")
        ana_errors.add(project, slug="busy", error_class="stop", signature="p", steps="p", today="2031-01-01")
        found = ana_errors.lookup("busy", project, world)
        check(found is not None and found[0] == "project" and found[1]["class"] == "stop",
              f"project entry did not beat the global one: {found}")
        check(ana_errors.lookup("nope", project, world) is None, "a missing slug was found")


def _stores() -> tuple[dict, dict]:
    project = ana_errors.empty_store("project", "proj")
    world = ana_errors.empty_store("global")
    ana_errors.add(project, slug="secret-read", error_class="stop", signature="op read fails", steps="ask Tiago",
                   today="2031-01-01")
    ana_errors.add(project, slug="flaky-port", error_class="resolve", signature="EADDRINUSE", steps="kill it",
                   attempts=3, today="2031-01-01")
    ana_errors.approve(project, "flaky-port", by="human", today="2031-01-01")
    ana_errors.add(project, slug="unapproved", error_class="resolve", signature="x", steps="y", attempts=5,
                   today="2031-01-01")
    return project, world


def test_attempt_unknown_counts_per_item() -> None:
    """An unknown error gets two attempts per item. The count is on the item before the attempt, so a run
    that dies after one attempt leaves it counted, and the next run (the daemon's retry) sees it."""
    project, world = _stores()
    with tempfile.TemporaryDirectory() as t:
        issues = Path(t) / ".ana" / "issues"
        path = make_item(issues)
        first = ana_errors.attempt(issues, "0001", error="unknown", what="rerun the build", by="worker",
                                   project=project, world=world)
        check((first["count"], first["limit"]) == (1, 2), f"first attempt wrong: {first}")
        meta = ana_items.read(path)
        check((meta.get("errorSlug"), meta.get("errorAttempts")) == ("unknown", "1"),
              f"the count was not written to the item: {meta}")
        # The run dies here. The retry is a fresh process reading the same file.
        second = ana_errors.attempt(issues, "0001", error="unknown", what="clear the cache", by="worker",
                                    project=project, world=world)
        check(second["count"] == 2, f"the retry did not see the earlier attempt: {second}")
        message = refuses(lambda: ana_errors.attempt(issues, "0001", error="unknown", what="once more", by="worker",
                                                     project=project, world=world), ana_errors.MustStop)
        check("hand" in message and "human" in message, f"the limit does not say to hand to Tiago: {message}")
        check(ana_items.read(path)["errorAttempts"] == "2", "a refused attempt was counted")
        body = path.read_text()
        check("attempt 1 of 2 on unknown: rerun the build" in body and "attempt 2 of 2 on unknown: clear the cache" in body,
              f"attempts not logged: {body}")
        check("limit of 2 reached on unknown" in body, f"the limit was not logged: {body}")


def test_attempt_uses_entry_policy() -> None:
    """A stop entry refuses at once; an approved resolve entry uses its own limit; a pending one is unknown;
    a slug the registry does not have is refused; another error starts its own count; resolved clears it."""
    project, world = _stores()
    with tempfile.TemporaryDirectory() as t:
        issues = Path(t) / ".ana" / "issues"
        path = make_item(issues)
        message = refuses(lambda: ana_errors.attempt(issues, "0001", error="secret-read", what="retry", by="worker",
                                                     project=project, world=world), ana_errors.MustStop)
        check("ask Tiago" in message, f"the stop refusal does not carry the entry's steps: {message}")
        check("stopped on secret-read" in path.read_text(), "a stop was not logged")
        check("errorAttempts" not in ana_items.read(path), "a stop counted an attempt")
        got = ana_errors.attempt(issues, "0001", error="flaky-port", what="kill it", by="worker",
                                 project=project, world=world)
        check(got["limit"] == 3, f"an approved entry did not use its own limit: {got}")
        got = ana_errors.attempt(issues, "0001", error="unapproved", what="try", by="worker",
                                 project=project, world=world)
        check((got["limit"], got["count"]) == (2, 1) and got["pending"], f"a pending entry was not treated as unknown: {got}")
        check(refuses(lambda: ana_errors.attempt(issues, "0001", error="no-such-error", what="x", by="worker",
                                                 project=project, world=world)), "an unknown slug was accepted")
        ana_errors.resolved(issues, "0001", by="worker")
        meta = ana_items.read(path)
        check("errorSlug" not in meta and "errorAttempts" not in meta, f"resolved did not clear the count: {meta}")
        check("resolved unapproved" in path.read_text(), "resolved was not logged")
        closed = make_item(issues, "0002", state="done", closedAs="completed")
        check(refuses(lambda: ana_errors.attempt(issues, "0002", error="unknown", what="x", by="worker",
                                                 project=project, world=world)), f"an attempt on a closed item ({closed.name}) was accepted")


def test_give_up_is_logged() -> None:
    """An agent that stops on an error before its attempts are used records it, so the case can be found later."""
    project, world = _stores()
    with tempfile.TemporaryDirectory() as t:
        issues = Path(t) / ".ana" / "issues"
        path = make_item(issues, errorSlug="unknown", errorAttempts="1")
        ana_errors.give_up(issues, "0001", error="unknown", what="the fix would rewrite a migration", by="worker",
                           project=project, world=world)
        body = path.read_text()
        check("stopped on unknown: the fix would rewrite a migration" in body, f"giving up was not logged: {body}")
        check(ana_items.read(path).get("errorAttempts") == "1", "giving up changed the count")
        check(refuses(lambda: ana_errors.give_up(issues, "0001", error="no-such-error", what="x", by="worker",
                                                 project=project, world=world)), "giving up on an unknown slug was accepted")
        check(refuses(lambda: ana_errors.give_up(issues, "0001", error="unknown", what="", by="worker",
                                                 project=project, world=world)), "giving up without saying what was seen was accepted")


def test_transitions_reset_the_count() -> None:
    """Handing the item to Tiago, an interactive start, and closing all clear the count: his answer starts fresh."""
    with tempfile.TemporaryDirectory() as t:
        issues = Path(t) / ".ana" / "issues"
        path = make_item(issues, errorSlug="unknown", errorAttempts="2", takenBy="run-1", assignee="worker")
        ana_items.hand_over(issues, "0001", by="worker", to="human", inbox="ib-0001",
                            blocked_by="inbox ib-0001 — which source")
        meta = ana_items.read(path)
        check("errorAttempts" not in meta and "errorSlug" not in meta, f"hand-over to human kept the count: {meta}")
        path.write_text(ana_items.dump({**ana_items.read(path), "errorSlug": "unknown", "errorAttempts": "1"}, "\n"))
        ana_items.start(issues, "0001", "session-1")
        meta = ana_items.read(path)
        check("errorAttempts" not in meta, f"an interactive start kept the count: {meta}")
        path.write_text(ana_items.dump({**meta, "errorSlug": "unknown", "errorAttempts": "1"}, "\n"))
        closed = ana_items.close_item(issues, "0001")
        meta = ana_items.read(closed)
        check("errorAttempts" not in meta, f"closing kept the count: {meta}")


def _cli(cwd: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if k not in ("ANA_RUN_DIR", "ANA_AGENT", "ANA_DISPATCH_LOG")}
    return subprocess.run([sys.executable, str(CLI), *args], cwd=cwd, env={**base, **(env or {})},
                          capture_output=True, text=True, timeout=30)


def test_cli() -> None:
    """ana error add / list / approve and ana issue attempt, end to end, with the global store in a temp file."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        root = tmp / "proj"
        issues = root / ".ana" / "issues"
        make_item(issues)
        world = tmp / "global-errors.json"
        env = {"ANA_ERRORS_GLOBAL": str(world)}
        out = _cli(root, "error", "add", "--slug", "secret-read", "--class", "stop", "--signature", "op read fails",
                   "--steps", "ask Tiago", "--source", "0001", env=env)
        check(out.returncode == 0 and "active" in out.stdout, f"add stop failed: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "add", "--slug", "flaky-port", "--class", "resolve", "--signature", "EADDRINUSE",
                   "--steps", "kill the stale server", "--attempts", "1", env=env)
        check(out.returncode == 0 and "pending" in out.stdout, f"add resolve failed: {out.stdout}{out.stderr}")
        store = json.loads((root / ".ana" / "errors.json").read_text())
        check(store["scope"] == "project" and store["project"] == "proj" and len(store["errors"]) == 2,
              f"project store wrong: {store}")
        out = _cli(root, "error", "list", env=env)
        check(out.returncode == 0 and "secret-read" in out.stdout and "flaky-port" not in out.stdout,
              f"list showed a pending entry or missed an active one: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "list", "--all", "--json", env=env)
        listed = json.loads(out.stdout)
        check({e["slug"]: e["scope"] for e in listed} == {"secret-read": "project", "flaky-port": "project"},
              f"list --all --json wrong: {listed}")

        run_env = {**env, "ANA_RUN_DIR": str(tmp / "run-1"), "ANA_AGENT": "project-manager"}
        out = _cli(root, "error", "approve", "flaky-port", env=run_env)
        check(out.returncode != 0 and "--inbox" in out.stderr, f"a run approved without an inbox answer: {out.stdout}{out.stderr}")
        fake = tmp / "fake-inbox"
        fake.write_text("#!/bin/sh\n"
                        "if [ \"$2\" = ib-yes ]; then echo '{\"id\": \"ib-yes\", \"answer\": {\"value\": \"approve\"}}'; "
                        "else echo '{\"id\": \"ib-no\", \"answer\": {\"value\": \"keep\"}}'; fi\n")
        fake.chmod(0o755)
        out = _cli(root, "error", "approve", "flaky-port", "--inbox", "ib-no", "--inbox-command", str(fake), env=run_env)
        check(out.returncode != 0 and "approve" in out.stderr, f"a run approved on a non-approve answer: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "approve", "flaky-port", "--inbox", "ib-yes", "--inbox-command", str(fake), env=run_env)
        check(out.returncode == 0, f"a run could not approve on Tiago's answer: {out.stdout}{out.stderr}")
        entry = next(e for e in json.loads((root / ".ana" / "errors.json").read_text())["errors"] if e["slug"] == "flaky-port")
        check((entry["status"], entry["approvedBy"], entry["approvedVia"]) == ("active", "human", "ib-yes"),
              f"approval through the inbox not recorded: {entry}")

        out = _cli(root, "error", "add", "--global", "--slug", "x", "--class", "stop", "--signature", "x",
                   "--steps", "y", env=run_env)
        check(out.returncode != 0 and not world.exists(), f"a run wrote the global registry: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "add", "--global", "--slug", "busy", "--class", "resolve", "--kind", "temporary-blocker",
                   "--signature", "claim refused", "--steps", "defer", "--attempts", "3", env=env)
        check(out.returncode == 0 and json.loads(world.read_text())["scope"] == "global",
              f"global add failed: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "approve", "busy", "--global", env=env)
        check(out.returncode == 0, f"global approve failed: {out.stdout}{out.stderr}")
        out = _cli(root, "error", "list", "--json", env=env)
        check({e["slug"]: e["scope"] for e in json.loads(out.stdout)} ==
              {"secret-read": "project", "flaky-port": "project", "busy": "global"}, f"merged list wrong: {out.stdout}")

        worker_env = {**env, "ANA_RUN_DIR": str(tmp / "run-2"), "ANA_AGENT": "worker"}
        out = _cli(root, "issue", "attempt", "0001", "--error", "flaky-port", "kill the stale server", env=worker_env)
        check(out.returncode == 0 and "1 of 1" in out.stdout, f"attempt failed: {out.stdout}{out.stderr}")
        out = _cli(root, "issue", "attempt", "0001", "--error", "flaky-port", "again", env=worker_env)
        check(out.returncode == 3 and "human" in out.stdout, f"the limit did not exit 3: {out.returncode} {out.stdout}{out.stderr}")
        out = _cli(root, "issue", "attempt", "0001", "--error", "secret-read", "retry", env=worker_env)
        check(out.returncode == 3 and "ask Tiago" in out.stdout, f"a stop entry did not exit 3: {out.returncode} {out.stdout}{out.stderr}")
        out = _cli(root, "issue", "attempt", "0001", "--resolved", env=worker_env)
        check(out.returncode == 0 and "errorAttempts" not in ana_items.read(issues / "0001-thing.md"),
              f"--resolved did not clear: {out.stdout}{out.stderr}")
        out = _cli(root, "issue", "attempt", "0001", env=worker_env)
        check(out.returncode != 0, "attempt with neither --error nor --resolved was accepted")
        out = _cli(root, "issue", "attempt", "0001", "--error", "unknown", "--stop", "disk full on the build host", env=worker_env)
        check(out.returncode == 3 and "human" in out.stdout and "stopped on unknown: disk full on the build host"
              in (issues / "0001-thing.md").read_text(), f"--stop did not record and exit 3: {out.returncode} {out.stdout}{out.stderr}")


def test_global_registry() -> None:
    """The versioned global registry is a sound store, and its active entries are the temporary blockers
    from 0059, each approved by Tiago."""
    store = ana_errors.load(GLOBAL, "global")
    check(store["scope"] == "global", f"global store scope wrong: {store.get('scope')}")
    by_slug = {e["slug"]: e for e in store["errors"]}
    for slug in ("claim-refused-busy", "checkout-dirty-or-wrong-branch", "worktree-missing"):
        entry = by_slug.get(slug)
        if entry is None:
            fail(f"global registry lacks {slug}")
            return
        check((entry["class"], entry["status"], entry.get("approvedBy"), entry.get("kind"))
              == ("resolve", "active", "human", "temporary-blocker"), f"{slug} is not an approved temporary blocker: {entry}")
        check("ana issue defer" in entry["steps"], f"{slug} steps do not defer: {entry['steps']}")
    for entry in store["errors"]:
        check(ana_errors.problem(entry) is None, f"global entry {entry.get('slug')} is invalid: {ana_errors.problem(entry)}")


def test_instructions() -> None:
    """Every run's preamble, the ana-project skill and the design say how the registry is used."""
    preamble = (ROOT / "autopilot" / "preamble.md").read_text()
    for needle in ("## Unexpected errors", "ana error list", 'ana issue attempt <id> --error unknown "',
                   "exits 3", "ana issue attempt <id> --resolved", "--stop", "two attempts", "reversible",
                   "ana error add --class stop", "fresh peer"):
        check(needle in preamble, f"the preamble lacks {needle!r}")
    check("$" not in preamble.split("## Unexpected errors", 1)[1].split("\n## ", 1)[0],
          "the Unexpected errors section has a $, which the daemon's template fill would eat")
    skill = (SCRIPTS.parent / "skills" / "ana-project" / "SKILL.md").read_text()
    for needle in ("### The error registry", ".ana/errors.json", "agent-layer/errors.json", "ana error add",
                   "ana error approve", "ana issue attempt", "Dissect", "approve it only on the human's yes"):
        check(needle in skill, f"the ana-project skill lacks {needle!r}")
    design = (ROOT / "docs" / "autonomous-backlog-design.md").read_text()
    for needle in ("errors.json", "Unexpected errors", "ana issue attempt", "dissect"):
        check(needle in design, f"the design doc lacks {needle!r}")


def test_validate() -> None:
    """ana validate reports a broken project or global error store, and nothing for a sound one (0141)."""
    import ana_rules

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        root = tmp / "proj"
        (root / ".ana" / "issues").mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        ana_rules.ensure_boundaries(root)
        ana_rules.ensure(root)
        registry = tmp / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": [
            {"path": str(root), "name": "proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-13"}]}))
        world = tmp / "global-errors.json"
        env = {"ANA_ERRORS_GLOBAL": str(world)}
        store = root / ".ana" / "errors.json"

        def validate() -> tuple[int, list[dict]]:
            out = _cli(root, "validate", "--json", "--dir", str(root), "--registry", str(registry), env=env)
            try:
                data = json.loads(out.stdout)
            except ValueError:
                fail(f"validate printed no JSON: {out.stdout}{out.stderr}")
            return out.returncode, [p for p in data["problems"] if p["area"] == "errors"]

        def good(slug: str) -> dict:
            return {"slug": slug, "class": "stop", "status": "active", "signature": "it breaks", "steps": "ask Tiago"}

        # E-4: no project store, no global file, then a sound global store: no errors problem, exit 0.
        code, found = validate()
        check(code == 0 and not found, f"a project with no registry did not validate clean: {code} {found}")
        world.write_text(json.dumps({"scope": "global", "errors": [good("secret-read")]}))
        code, found = validate()
        check(code == 0 and not found, f"a sound global store was reported: {code} {found}")

        # E-1: a project store that is not JSON, then one with no errors list.
        store.write_text("{not json")
        code, found = validate()
        check(code == 1 and len(found) == 1 and found[0]["ref"] == ".ana/errors.json"
              and "JSON" in found[0]["message"], f"broken JSON not reported: {code} {found}")
        store.write_text(json.dumps({"scope": "project", "project": "proj"}))
        code, found = validate()
        check(code == 1 and len(found) == 1 and found[0]["ref"] == ".ana/errors.json"
              and "errors list" in found[0]["message"], f"a store with no errors list not reported: {code} {found}")

        # E-2: an entry with no steps, an active resolve entry with no approval, a duplicate slug, a non-object.
        no_steps = {**good("no-steps"), "steps": ""}
        unapproved = {"slug": "flaky-port", "class": "resolve", "status": "active", "signature": "EADDRINUSE",
                      "steps": "kill the stale server", "attempts": 1}
        store.write_text(json.dumps({"scope": "project", "project": "proj",
                                     "errors": [good("twice"), no_steps, unapproved, good("twice"), "junk"]}))
        code, found = validate()
        messages = [p["message"] for p in found]
        check(code == 1 and all(p["ref"] == ".ana/errors.json" for p in found), f"bad entries not reported: {code} {found}")
        check(any("no-steps" in m and "steps" in m for m in messages), f"an entry with no steps not reported: {messages}")
        check(any("flaky-port" in m and "approvedBy" in m for m in messages),
              f"an unapproved active resolve entry not reported: {messages}")
        check(any("twice" in m and "more than once" in m for m in messages), f"a duplicate slug not reported: {messages}")
        check(any("not an object" in m for m in messages), f"a non-object entry not reported: {messages}")
        check(len(found) == 4, f"expected four problems, got {messages}")

        # E-3: a sound project store and a broken global store: the global file is named.
        store.write_text(json.dumps({"scope": "project", "project": "proj", "errors": [good("twice")]}))
        world.write_text("[]")
        code, found = validate()
        check(code == 1 and len(found) == 1 and found[0]["ref"] == str(world),
              f"a broken global store not reported by its path: {code} {found}")
        world.write_text(json.dumps({"scope": "global", "errors": [{**good("bad-global"), "class": "maybe"}]}))
        code, found = validate()
        check(code == 1 and len(found) == 1 and found[0]["ref"] == str(world) and "bad-global" in found[0]["message"],
              f"a bad global entry not reported: {code} {found}")


def main() -> None:
    test_add_and_status()
    test_approve_and_loosening()
    test_load_and_lookup()
    test_attempt_unknown_counts_per_item()
    test_attempt_uses_entry_policy()
    test_give_up_is_logged()
    test_transitions_reset_the_count()
    test_cli()
    test_global_registry()
    test_instructions()
    test_validate()
    print("ok: ana errors")


if __name__ == "__main__":
    main()
