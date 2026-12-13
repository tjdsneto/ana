"""The error registry: which errors an agent may resolve on its own, how and how many times, and which ones
stop the run for Tiago.

Two stores share one shape. A project's `.ana/errors.json` holds what is true of that project; the global
`agent-layer/errors.json`, versioned in the ana repo, holds errors that hold in every project (the temporary
blockers: a busy claim, a dirty checkout, a missing worktree). A project entry beats a global one with the
same slug.

An entry is one error class: its `signature` (how to recognize it), `cause`, `class` (`resolve`: an agent may
fix it by following `steps`, at most `attempts` times per item; `stop`: fail the run and hand the item to
Tiago), and `status`. Strictness only goes down: a `stop` entry is `active` the moment it is written, and a
`resolve` entry loosens the rules, so it stays `pending` until Tiago approves it. A pending entry grants
nothing: an agent treats its error as unknown. Changing an approved entry's policy sends it back to pending.

An error no entry names is `unknown`: two attempts per item, reversible and inside the item, then stop.
The count lives on the item (`errorSlug`, `errorAttempts`) and is written before each attempt, so a run
that dies mid-attempt still counted it and the daemon's retry of that run starts where it left off.

Python standard library only, like the rest of the agent layer.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

import ana_items
from ana_items import ItemError

CLASSES = ("resolve", "stop")
STATUSES = ("active", "pending")
UNKNOWN = "unknown"
UNKNOWN_ATTEMPTS = 2
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
POLICY_KEYS = ("class", "signature", "steps", "attempts")
APPROVAL_KEYS = ("approved", "approvedBy", "approvedVia")
ITEM_KEYS = ("errorSlug", "errorAttempts")
ATTEMPT_STATES = ("ready", "in-progress")


class MustStop(ItemError):
    """The registry or the attempt limit says to stop: fail the run and hand the item to Tiago."""

    def __init__(self, message: str, log_line: str):
        super().__init__(message)
        self.log_line = log_line


def empty_store(scope: str, project: str | None = None) -> dict:
    store: dict = {"version": 1, "scope": scope}
    if project:
        store["project"] = project
    store["errors"] = []
    return store


def load(path: Path, scope: str, project: str | None = None) -> dict:
    """The store at `path`, or an empty one when the file is missing. A broken file refuses: fix it first."""
    if not path.is_file():
        return empty_store(scope, project)
    try:
        store = json.loads(path.read_text())
    except json.JSONDecodeError as err:
        raise ItemError(f"{path} is not valid JSON ({err}); fix it before using it")
    if not isinstance(store, dict) or not isinstance(store.get("errors"), list):
        raise ItemError(f"{path} has no errors list; fix it before using it")
    return store


def save(path: Path, store: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(store, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def find(store: dict, slug: str) -> dict | None:
    return next((e for e in store.get("errors", []) if isinstance(e, dict) and e.get("slug") == slug), None)


def problem(entry: dict) -> str | None:
    """Why an entry is unsound, or None."""
    slug = entry.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.match(slug) or slug == UNKNOWN:
        return f"slug {slug!r} is not a kebab-case name (and `{UNKNOWN}` is reserved)"
    if entry.get("class") not in CLASSES:
        return f"{slug}: class {entry.get('class')!r} is not one of {', '.join(CLASSES)}"
    for key in ("signature", "steps"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            return f"{slug}: {key} is empty"
    if entry.get("status") not in STATUSES:
        return f"{slug}: status {entry.get('status')!r} is not one of {', '.join(STATUSES)}"
    if entry["class"] == "resolve":
        attempts = entry.get("attempts")
        if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 1:
            return f"{slug}: a resolve entry needs attempts, a whole number of at least 1"
        if entry["status"] == "active" and entry.get("approvedBy") not in ("human",):
            return f"{slug}: an active resolve entry needs approvedBy: human"
    elif entry["status"] != "active":
        return f"{slug}: a stop entry is always active"
    return None


def add(
    store: dict,
    *,
    slug: str,
    error_class: str,
    signature: str,
    steps: str,
    today: str,
    attempts: int | None = None,
    cause: str | None = None,
    source: str | None = None,
    kind: str | None = None,
) -> dict:
    """Add an entry, or update the one with this slug. A stop is active at once; a resolve is pending unless
    it repeats an approved entry's policy unchanged. Returns the entry."""
    slug = (slug or "").strip()
    signature = " ".join((signature or "").split())
    steps = " ".join((steps or "").split())
    if error_class not in CLASSES:
        raise ItemError(f"class {error_class!r} is not one of {', '.join(CLASSES)}")
    if error_class == "resolve":
        attempts = UNKNOWN_ATTEMPTS if attempts is None else attempts
        if not isinstance(attempts, int) or attempts < 1:
            raise ItemError("--attempts is a whole number of at least 1")
    else:
        attempts = None
    policy = {"class": error_class, "signature": signature, "steps": steps, "attempts": attempts}
    extra = {k: " ".join(v.split()) for k, v in (("cause", cause), ("source", source), ("kind", kind)) if v and v.strip()}
    entry = find(store, slug)
    if entry is None:
        entry: dict = {"slug": slug, "class": error_class}
        if "kind" in extra:
            entry["kind"] = extra["kind"]
        entry["signature"] = signature
        if "cause" in extra:
            entry["cause"] = extra["cause"]
        entry["steps"] = steps
        if attempts is not None:
            entry["attempts"] = attempts
        entry["status"] = "active" if error_class == "stop" else "pending"
        if "source" in extra:
            entry["source"] = extra["source"]
        entry.update(count=1, first_seen=today, last_seen=today)
        reason = problem(entry)
        if reason:
            raise ItemError(reason)
        store.setdefault("errors", []).append(entry)
        return entry
    unchanged = all(entry.get(k) == policy[k] for k in POLICY_KEYS)
    updated = dict(entry)
    for key, value in policy.items():
        if value is None:
            updated.pop(key, None)
        else:
            updated[key] = value
    updated.update(extra)
    if error_class == "stop" or not (unchanged and entry.get("status") == "active"):
        updated["status"] = "active" if error_class == "stop" else "pending"
        for key in APPROVAL_KEYS:
            updated.pop(key, None)
    try:
        updated["count"] = int(entry.get("count") or 1) + 1
    except (TypeError, ValueError):
        updated["count"] = 2
    updated["last_seen"] = today
    reason = problem(updated)
    if reason:
        raise ItemError(reason)
    entry.clear()
    entry.update(updated)
    return entry


def approve(store: dict, slug: str, *, by: str, today: str, via: str | None = None) -> dict:
    """Tiago approves a pending resolve entry: it becomes active and agents may follow its steps."""
    entry = find(store, slug)
    if entry is None:
        raise ItemError(f"no error entry {slug}")
    if entry.get("class") == "stop":
        raise ItemError(f"{slug} is a stop entry; it is active without approval")
    if entry.get("status") == "active":
        raise ItemError(f"{slug} is already active (approved {entry.get('approved', '?')})")
    entry.update(status="active", approved=today, approvedBy=by)
    if via:
        entry["approvedVia"] = via
    reason = problem(entry)
    if reason:
        raise ItemError(reason)
    return entry


def lookup(slug: str, project: dict, world: dict) -> tuple[str, dict] | None:
    """(scope, entry) for `slug`, the project's entry first."""
    for scope, store in (("project", project), ("global", world)):
        entry = find(store, slug)
        if entry is not None:
            return scope, entry
    return None


def listing(project: dict, world: dict, include_pending: bool = False) -> list[dict]:
    """Every entry an agent may act on (active ones, or all with `include_pending`), each with its scope. A
    global entry the project overrides is left out."""
    out: list[dict] = []
    seen: set[str] = set()
    for scope, store in (("project", project), ("global", world)):
        for entry in store.get("errors", []):
            slug = entry.get("slug") if isinstance(entry, dict) else None
            if not isinstance(slug, str) or slug in seen:
                continue
            seen.add(slug)
            if entry.get("status") == "active" or include_pending:
                out.append({"scope": scope, **entry})
    return out


def attempt(
    issues_dir: Path,
    item_id: str,
    *,
    error: str,
    what: str,
    by: str,
    project: dict,
    world: dict,
) -> dict:
    """Count one attempt at resolving `error` on the item, before the attempt is made. Raises MustStop when
    the registry says stop or the item has used its attempts at this error; the caller then fails the run
    and hands the item to Tiago. Returns {count, limit, error, pending}."""
    key = (error or "").strip()
    what = " ".join((what or "").split())
    if not key:
        raise ItemError("name the error with --error <slug>, or --error unknown")
    if not what:
        raise ItemError("say what this attempt does")
    stop: dict | None = None
    pending = False
    limit = UNKNOWN_ATTEMPTS
    if key != UNKNOWN:
        found = lookup(key, project, world)
        if found is None:
            raise ItemError(f"the registry has no entry {key}: name it `{UNKNOWN}`, or record it first with ana error add")
        scope, entry = found
        if entry.get("class") == "stop":
            stop = {"scope": scope, **entry}
        elif entry.get("status") == "active":
            limit = int(entry["attempts"])
        else:
            pending = True
    result: dict = {"error": key, "limit": limit, "pending": pending}

    def change(meta: dict) -> None:
        if meta.get("state") not in ATTEMPT_STATES:
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')}, not {' or '.join(ATTEMPT_STATES)}")
        hand = f"ask Tiago (agt inbox ask --script autopilot), then ana issue hand-over {meta.get('id')} --to human --inbox <entry id>"
        if stop is not None:
            steps = stop["steps"].rstrip()
            steps += "" if steps.endswith((".", "!", "?")) else "."
            raise MustStop(
                f"{key} is a stop in the {stop['scope']} error registry: {steps} "
                f"Fail the run with your diagnosis: {hand}.",
                f"stopped on {key} (the registry says stop): {what}",
            )
        try:
            used = int(meta.get("errorAttempts") or 0) if meta.get("errorSlug") == key else 0
        except ValueError:
            used = 0
        if used >= limit:
            raise MustStop(
                f"item {meta.get('id')} has used its {limit} attempt{'s' if limit != 1 else ''} at {key}. "
                f"Fail the run with your diagnosis (what you saw, what you tried, what you think the cause is): {hand}.",
                f"limit of {limit} reached on {key}: {what}",
            )
        meta.update(errorSlug=key, errorAttempts=str(used + 1))
        result["count"] = used + 1

    try:
        ana_items.update(issues_dir, item_id, change)
    except MustStop as err:
        ana_items.log(issues_dir, item_id, by, err.log_line)
        raise
    pending_note = " (its registry entry is pending approval, so it counts as unknown)" if pending else ""
    ana_items.log(issues_dir, item_id, by, f"attempt {result['count']} of {limit} on {key}{pending_note}: {what}")
    return result


def give_up(
    issues_dir: Path,
    item_id: str,
    *,
    error: str,
    what: str,
    by: str,
    project: dict,
    world: dict,
) -> None:
    """The agent stops on `error` before its attempts are used (the fix would be irreversible, or outside the
    item). Logs `stopped on <error>: <what>`, the line the project manager and Tiago's session look for."""
    key = (error or "").strip()
    what = " ".join((what or "").split())
    if not key:
        raise ItemError("name the error with --error <slug>, or --error unknown")
    if not what:
        raise ItemError("say what you saw: the exact error, in one line")
    if key != UNKNOWN and lookup(key, project, world) is None:
        raise ItemError(f"the registry has no entry {key}: name it `{UNKNOWN}`")
    meta = ana_items.read(ana_items.find(issues_dir, item_id))
    if meta.get("state") not in ATTEMPT_STATES:
        raise ItemError(f"item {meta.get('id')} is {meta.get('state')}, not {' or '.join(ATTEMPT_STATES)}")
    ana_items.log(issues_dir, item_id, by, f"stopped on {key}: {what}")


def resolved(issues_dir: Path, item_id: str, *, by: str) -> dict:
    """The last attempt worked: clear the item's count, so a later error starts its own."""
    done: dict = {}

    def change(meta: dict) -> None:
        if not meta.get("errorSlug"):
            raise ItemError(f"item {meta.get('id')} has no error attempts recorded")
        done.update(error=meta["errorSlug"], count=meta.get("errorAttempts") or "0")
        for key in ITEM_KEYS:
            meta[key] = None

    ana_items.update(issues_dir, item_id, change)
    ana_items.log(issues_dir, item_id, by, f"resolved {done['error']} after {done['count']} attempt(s)")
    return done
