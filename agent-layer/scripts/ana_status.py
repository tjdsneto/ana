#!/usr/bin/env python3
"""Read-only, project-local issue status counts, inbox checks, and recent ships."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import ana_items
import ana_roadmap

SHIPPED_HEADING_RE = re.compile(r"^## Shipped \((\d{4}-\d{2}-\d{2})\)[ \t]*$", re.MULTILINE)
LOG_SECTION_RE = re.compile(r"^## Log[ \t]*$", re.MULTILINE)
SHIP_LOG_RE = re.compile(
    r"^- (\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2})? — [^—\n]+ — shipped(?:\b|[:;,. ]|$)",
    re.MULTILINE | re.IGNORECASE,
)


def short_title(title: str, limit: int = 48) -> str:
    """Collapse whitespace and trim long titles cleanly for summary lines."""
    clean = " ".join((title or "").split())
    if len(clean) <= limit:
        return clean
    cut = clean[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def parse_today(raw: str | None) -> tuple[date, datetime]:
    """Return `(today_date, reference_now)` from an optional `YYYY-MM-DD` override."""
    if raw is None:
        now = datetime.now()
        return now.date(), now
    try:
        day = date.fromisoformat(raw.strip())
    except ValueError as err:
        raise ana_items.ItemError(f"invalid --today date {raw!r}; expected YYYY-MM-DD") from err
    return day, datetime.combine(day, datetime.min.time())


def parse_since(spec: str | int | None, today: date) -> tuple[date, int]:
    """Parse `--since` as non-negative days (`7`, `7d`) or `YYYY-MM-DD`; return `(cutoff, days)`."""
    if spec is None:
        return today - timedelta(days=7), 7
    if isinstance(spec, int) and not isinstance(spec, bool):
        if spec < 0:
            raise ana_items.ItemError(f"invalid --since days {spec!r}; must be non-negative")
        return today - timedelta(days=spec), spec
    raw = str(spec).strip()
    if re.fullmatch(r"\d+d?", raw, re.I):
        days = int(raw.rstrip("dD"))
        return today - timedelta(days=days), days
    try:
        cutoff = date.fromisoformat(raw)
    except ValueError as err:
        raise ana_items.ItemError(
            f"invalid --since value {spec!r}; use non-negative days (e.g. 7, 14d) or YYYY-MM-DD"
        ) from err
    if cutoff > today:
        raise ana_items.ItemError(f"--since date {cutoff.isoformat()} is after {today.isoformat()}")
    return cutoff, (today - cutoff).days


def dispatch_deferred(meta: dict[str, str], now: datetime) -> bool:
    """True when `dispatchAfter` is an ISO datetime after `now`."""
    raw = (meta.get("dispatchAfter") or "").strip()
    if not raw:
        return False
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if (when.tzinfo is None) != (now.tzinfo is None):
        when = when.replace(tzinfo=None)
        now = now.replace(tzinfo=None)
    return when > now


def is_approved(meta: dict[str, str]) -> bool:
    return bool((meta.get("approved") or "").strip() or (meta.get("approvedBy") or "").strip())


def shipping_blocker(meta: dict[str, str], now: datetime) -> dict | None:
    """Why an approved open item is parked from shipping, or None."""
    if not is_approved(meta):
        return None
    ship_blocked = (meta.get("shipBlocked") or "").strip()
    is_deferred = dispatch_deferred(meta, now)
    handed_by = (meta.get("handedBy") or "").strip()
    assignee = (meta.get("assignee") or "").strip() or None
    shipper_handoff = handed_by == ana_items.SHIPPER and assignee != ana_items.SHIPPER
    if not (ship_blocked or is_deferred or shipper_handoff):
        return None
    reasons: list[str] = []
    if ship_blocked:
        reasons.append("shipBlocked")
    if is_deferred:
        reasons.append("dispatchAfter")
    if shipper_handoff:
        reasons.append("shipperHandOver")
    defer_reason = (meta.get("dispatchDeferReason") or "").strip()
    return {
        "reasons": reasons,
        "reason": ship_blocked or defer_reason or None,
        "shipBlocked": ship_blocked or None,
        "dispatchAfter": (meta.get("dispatchAfter") or "").strip() if is_deferred else None,
        "handedBy": handed_by or None,
    }


def check_inbox(inbox_cmd: list[str], entry_id: str) -> dict[str, str | None]:
    """Query `inbox_cmd get <entry_id>`; return `{'state': ..., 'reason': ...}`."""
    try:
        proc = subprocess.run([*inbox_cmd, "get", entry_id], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as err:
        return {"state": "unavailable", "reason": str(err)}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return {"state": "unavailable", "reason": detail}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"state": "unavailable", "reason": "invalid JSON from inbox get"}
    if not isinstance(data, dict):
        return {"state": "unavailable", "reason": "unexpected response from inbox get"}
    answer = data.get("answer")
    if isinstance(answer, dict) and answer.get("value") not in (None, ""):
        return {"state": "answered", "reason": None}
    state = data.get("state")
    if state in ("answered", "delivered"):
        return {"state": "answered", "reason": None}
    if state in (None, "", "open", "pending", "waiting"):
        return {"state": "open", "reason": None}
    return {"state": str(state), "reason": f"inbox entry state is {state}"}


def _log_section(body: str) -> str:
    match = LOG_SECTION_RE.search(body or "")
    if match is None:
        return ""
    rest = body[match.end():]
    nxt = re.search(r"^## ", rest, re.MULTILINE)
    return rest if nxt is None else rest[:nxt.start()]


def recorded_ship_date(body: str) -> date | None:
    """Latest valid `YYYY-MM-DD` from `## Shipped (YYYY-MM-DD)` or a `## Log` shipped line."""
    heading_dates: list[date] = []
    for match in SHIPPED_HEADING_RE.finditer(body or ""):
        try:
            heading_dates.append(date.fromisoformat(match.group(1)))
        except ValueError:
            continue
    if heading_dates:
        return max(heading_dates)

    log_dates: list[date] = []
    log_text = _log_section(body)
    for match in SHIP_LOG_RE.finditer(log_text):
        try:
            log_dates.append(date.fromisoformat(match.group(1)))
        except ValueError:
            continue
    return max(log_dates) if log_dates else None


def commit_committer_date(root: Path, rev: str) -> date | None:
    """Resolve `rev` committer date (`%cs`) in `root`, or None when unresolvable."""
    rev = (rev or "").strip()
    if not rev or rev.startswith("-"):
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "show", "-s", "--format=%cs", f"{rev}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return date.fromisoformat(proc.stdout.strip())
    except ValueError:
        return None


def _priority_key(meta: dict[str, str]) -> tuple[int, int]:
    return ana_items.priority_sort_key(meta)


def _base_entry(meta: dict[str, str]) -> dict:
    return {
        "id": meta["id"],
        "title": meta["title"],
        "shortTitle": short_title(meta["title"]),
        "state": meta["state"],
        "assignee": (meta.get("assignee") or "").strip() or None,
        "_priority": _priority_key(meta),
    }


def _strip_sort_keys(items: list[dict]) -> list[dict]:
    for item in items:
        item.pop("_priority", None)
    return items


def collect_status(
    root: Path,
    issues_folder: Path,
    *,
    since: str | int | None = None,
    today: str | None = None,
    inbox_cmd: list[str] | None = None,
    inbox_lookup: Callable[[str], dict[str, str | None]] | None = None,
) -> dict:
    """Classify every open issue into one bucket and gather recent ships within the window."""
    today_date, now = parse_today(today)
    cutoff_date, since_days = parse_since(since, today_date)
    cmd = list(inbox_cmd or ["agt", "inbox"])
    inbox_cache: dict[str, dict[str, str | None]] = {}

    def get_inbox(entry_id: str) -> dict[str, str | None]:
        if entry_id not in inbox_cache:
            inbox_cache[entry_id] = inbox_lookup(entry_id) if inbox_lookup else check_inbox(cmd, entry_id)
        return inbox_cache[entry_id]

    parsed_items: list[tuple[Path, dict[str, str], str]] = []
    if issues_folder.is_dir():
        for path in ana_items.item_paths(issues_folder):
            meta, body = ana_items.parse(path.read_text())
            reason = ana_items.invalid_reason(meta)
            if reason:
                raise ana_items.ItemError(f"{path.name}: {reason}")
            parsed_items.append((path, meta, body))

    by_id = {meta["id"]: meta for _, meta, _ in parsed_items}
    roadmap = ana_roadmap.load(root) if ana_roadmap.gate_on(root) else None  # the daemon's plan hold (0126)

    blocked_shipping: list[dict] = []
    waiting_inbox: list[dict] = []
    waiting_approval: list[dict] = []
    waiting_human: list[dict] = []
    with_shipper: list[dict] = []
    with_reviewer: list[dict] = []
    for_worker: list[dict] = []
    remainder: list[dict] = []
    unavailable_inbox: list[dict] = []
    shipped_recently: list[dict] = []

    open_total = 0

    for _path, meta, body in parsed_items:
        state = meta["state"]
        if state == "done":
            closed_as = (meta.get("closedAs") or "completed").strip()
            shipped_as = (meta.get("shippedAs") or "").strip()
            if closed_as != "completed" or not shipped_as:
                continue
            ship_date = recorded_ship_date(body)
            date_source = "shipEvent"
            if ship_date is None:
                ship_date = commit_committer_date(root, shipped_as)
                date_source = "commitDate"
            if ship_date is None:
                continue
            if cutoff_date <= ship_date <= today_date:
                shipped_recently.append({
                    "id": meta["id"],
                    "title": meta["title"],
                    "shortTitle": short_title(meta["title"]),
                    "shippedAs": shipped_as,
                    "shippedDate": ship_date.isoformat(),
                    "dateSource": date_source,
                })
            continue

        open_total += 1
        entry = _base_entry(meta)
        assignee = entry["assignee"]

        if state not in ("ready", "in-progress"):
            entry["kind"] = state
            remainder.append(entry)
            continue

        blocker = shipping_blocker(meta, now)
        if blocker is not None:
            entry.update(blocker)
            blocked_shipping.append(entry)
            continue

        inbox_id = (meta.get("inbox") or "").strip()
        if assignee == ana_items.HUMAN and inbox_id:
            info = get_inbox(inbox_id)
            inbox_state = info["state"] or "unavailable"
            entry["inbox"] = inbox_id
            entry["inboxState"] = inbox_state
            if inbox_state == "open":
                waiting_inbox.append(entry)
                continue
            if inbox_state == "unavailable":
                err_reason = info.get("reason") or "unavailable"
                entry["inboxError"] = err_reason
                unavailable_inbox.append({
                    "id": meta["id"],
                    "title": meta["title"],
                    "shortTitle": entry["shortTitle"],
                    "inbox": inbox_id,
                    "reason": err_reason,
                })

        if meta.get("reviewVerdict") == "pass" and not is_approved(meta):
            waiting_approval.append(entry)
            continue

        if assignee == ana_items.HUMAN or (state == "in-progress" and assignee == ana_items.INTERACTIVE):
            waiting_human.append(entry)
            continue

        if assignee == ana_items.SHIPPER:
            entry["status"] = "active" if state == "in-progress" else "queued"
            with_shipper.append(entry)
            continue

        if assignee == ana_items.REVIEWER:
            entry["status"] = "active" if state == "in-progress" else "queued"
            with_reviewer.append(entry)
            continue

        if (state == "in-progress" and assignee == ana_items.WORKER) or (
            state == "ready" and assignee in (None, ana_items.WORKER)
        ):
            if state == "in-progress":
                entry["status"] = "active"
            else:
                deps = ana_items.unshipped_dependencies(meta, by_id, past_review=True)
                off_plan = None
                if roadmap is not None and not ana_roadmap.under_way(meta):
                    off_plan = ana_roadmap.off_plan_reason(meta, roadmap, today_date)
                if deps:
                    entry["status"] = "dependencyHeld"
                    entry["blockedBy"] = [dep for dep, _ in deps]
                    entry["reason"] = ana_items.dependency_reason(meta["id"], deps)
                elif off_plan:
                    entry["status"] = "planHeld"
                    entry["reason"] = f"off the plan: {off_plan}"
                else:
                    entry["status"] = "dispatchable"
            for_worker.append(entry)
            continue

        entry["kind"] = "otherAgent"
        remainder.append(entry)

    blocked_shipping.sort(key=lambda item: (item["_priority"], item["id"]))
    waiting_inbox.sort(key=lambda item: (item["_priority"], item["id"]))
    waiting_approval.sort(key=lambda item: (item["_priority"], item["id"]))
    waiting_human.sort(key=lambda item: (item["_priority"], item["id"]))
    with_shipper.sort(key=lambda item: (0 if item["status"] == "active" else 1, item["_priority"], item["id"]))
    with_reviewer.sort(key=lambda item: (0 if item["status"] == "active" else 1, item["_priority"], item["id"]))
    worker_rank = {"active": 0, "dispatchable": 1, "dependencyHeld": 2, "planHeld": 3}
    for_worker.sort(key=lambda item: (worker_rank[item["status"]], item["_priority"], item["id"]))
    rem_rank = {"otherAgent": 0, "split": 1, "backlog": 2}
    remainder.sort(key=lambda item: (rem_rank.get(item["kind"], 3), item["_priority"], item["id"]))
    shipped_recently.sort(key=lambda item: (item["shippedDate"], item["id"]), reverse=True)
    unavailable_inbox.sort(key=lambda item: item["id"])

    for group in (
        blocked_shipping,
        waiting_inbox,
        waiting_approval,
        waiting_human,
        with_shipper,
        with_reviewer,
        for_worker,
        remainder,
    ):
        _strip_sort_keys(group)

    shipper_active = sum(1 for item in with_shipper if item["status"] == "active")
    shipper_queued = len(with_shipper) - shipper_active
    reviewer_active = sum(1 for item in with_reviewer if item["status"] == "active")
    reviewer_queued = len(with_reviewer) - reviewer_active
    worker_active = sum(1 for item in for_worker if item["status"] == "active")
    worker_dispatchable = sum(1 for item in for_worker if item["status"] == "dispatchable")
    worker_held = sum(1 for item in for_worker if item["status"] == "dependencyHeld")
    worker_plan_held = sum(1 for item in for_worker if item["status"] == "planHeld")
    worker_ready = worker_dispatchable + worker_held + worker_plan_held
    rem_backlog = sum(1 for item in remainder if item["kind"] == "backlog")
    rem_split = sum(1 for item in remainder if item["kind"] == "split")
    rem_other = sum(1 for item in remainder if item["kind"] == "otherAgent")

    return {
        "project": root.name,
        "root": str(root),
        "today": today_date.isoformat(),
        "since": {
            "days": since_days,
            "from": cutoff_date.isoformat(),
            "to": today_date.isoformat(),
        },
        "openTotal": open_total,
        "buckets": {
            "blockedShipping": {
                "label": "Blocked from shipping",
                "count": len(blocked_shipping),
                "items": blocked_shipping,
            },
            "waitingInbox": {
                "label": "Waiting on inbox answer",
                "count": len(waiting_inbox),
                "items": waiting_inbox,
            },
            "waitingApproval": {
                "label": "Waiting on review or approval",
                "count": len(waiting_approval),
                "items": waiting_approval,
            },
            "waitingHuman": {
                "label": "Waiting on Tiago to do",
                "count": len(waiting_human),
                "items": waiting_human,
            },
            "withShipper": {
                "label": "With the shipper",
                "count": len(with_shipper),
                "active": shipper_active,
                "queued": shipper_queued,
                "items": with_shipper,
            },
            "withReviewer": {
                "label": "With the reviewer",
                "count": len(with_reviewer),
                "active": reviewer_active,
                "queued": reviewer_queued,
                "items": with_reviewer,
            },
            "forWorker": {
                "label": "For the worker",
                "count": len(for_worker),
                "active": worker_active,
                "ready": worker_ready,
                "dispatchable": worker_dispatchable,
                "dependencyHeld": worker_held,
                "planHeld": worker_plan_held,
                "items": for_worker,
            },
            "remainder": {
                "label": "Backlog, split, other agents",
                "count": len(remainder),
                "backlog": rem_backlog,
                "split": rem_split,
                "otherAgent": rem_other,
                "items": remainder,
            },
        },
        "unavailableInbox": unavailable_inbox,
        "shippedRecently": {
            "label": "Shipped recently",
            "count": len(shipped_recently),
            "items": shipped_recently,
        },
    }


def _examples(items: list[dict], formatter: Callable[[dict], str]) -> str:
    if not items:
        return ""
    shown = [formatter(item) for item in items[:3]]
    extra = f" (+{len(items) - 3} more)" if len(items) > 3 else ""
    return " — " + "; ".join(shown) + extra


def _fmt_blocked(item: dict) -> str:
    base = f"{item['id']} {item['shortTitle']}"
    if item.get("reason"):
        return f"{base} ({item['reason']})"
    if "shipperHandOver" in item.get("reasons", []):
        target = item.get("assignee") or "unassigned"
        return f"{base} (shipper hand-over to {target})"
    if item.get("dispatchAfter"):
        return f"{base} (deferred until {item['dispatchAfter']})"
    return base


def _fmt_inbox(item: dict) -> str:
    return f"{item['id']} {item['shortTitle']} ({item['inbox']})"


def _fmt_human(item: dict) -> str:
    base = f"{item['id']} {item['shortTitle']}"
    inbox_state = item.get("inboxState")
    if inbox_state in ("answered", "unavailable"):
        return f"{base} ({item['inbox']} {inbox_state})"
    return base


def _fmt_worker(item: dict) -> str:
    base = f"{item['id']} {item['shortTitle']}"
    if item.get("status") == "dependencyHeld" and item.get("blockedBy"):
        return f"{base} (waits on {', '.join(item['blockedBy'])})"
    if item.get("status") == "planHeld":
        return f"{base} (off the plan)"
    return base


def _fmt_plain(item: dict) -> str:
    return f"{item['id']} {item['shortTitle']}"


def _fmt_unavailable(item: dict) -> str:
    return f"{item['id']} {item['shortTitle']} ({item['inbox']}: {item['reason']})"


def format_status(report: dict) -> str:
    """Human-readable status summary capped at 3 example items per bucket."""
    buckets = report["buckets"]
    b_ship = buckets["blockedShipping"]
    b_inbox = buckets["waitingInbox"]
    b_app = buckets["waitingApproval"]
    b_human = buckets["waitingHuman"]
    b_shipper = buckets["withShipper"]
    b_reviewer = buckets["withReviewer"]
    b_worker = buckets["forWorker"]
    b_rem = buckets["remainder"]
    recent = report["shippedRecently"]
    unavail = report["unavailableInbox"]
    since = report["since"]

    lines = [
        f"{report['project']}: {report['openTotal']} open issues (as of {report['today']})",
        "",
        "Waiting on Tiago:",
        f"  {b_ship['label']}: {b_ship['count']}{_examples(b_ship['items'], _fmt_blocked)}",
        f"  {b_inbox['label']}: {b_inbox['count']}{_examples(b_inbox['items'], _fmt_inbox)}",
        f"  {b_app['label']}: {b_app['count']}{_examples(b_app['items'], _fmt_human)}",
        f"  {b_human['label']}: {b_human['count']}{_examples(b_human['items'], _fmt_human)}",
        "",
        "With agents:",
        (
            f"  {b_shipper['label']}: {b_shipper['count']} "
            f"({b_shipper['active']} active, {b_shipper['queued']} queued)"
            f"{_examples(b_shipper['items'], _fmt_plain)}"
        ),
        (
            f"  {b_reviewer['label']}: {b_reviewer['count']} "
            f"({b_reviewer['active']} active, {b_reviewer['queued']} queued)"
            f"{_examples(b_reviewer['items'], _fmt_plain)}"
        ),
        (
            f"  {b_worker['label']}: {b_worker['count']} "
            f"({b_worker['active']} active, {b_worker['ready']} ready: "
            f"{b_worker['dispatchable']} dispatchable, {b_worker['dependencyHeld']} dependency-held"
            f"{', ' + str(b_worker['planHeld']) + ' plan-held' if b_worker.get('planHeld') else ''})"
            f"{_examples(b_worker['items'], _fmt_worker)}"
        ),
        "",
        "Other open:",
        (
            f"  {b_rem['label']}: {b_rem['count']} "
            f"({b_rem['backlog']} backlog, {b_rem['split']} split, {b_rem['otherAgent']} other-agent)"
            f"{_examples(b_rem['items'], _fmt_plain)}"
        ),
        "",
        (
            f"{recent['label']} ({since['from']}..{since['to']}; separate from open): "
            f"{recent['count']}{_examples(recent['items'], _fmt_plain)}"
        ),
    ]

    if unavail:
        lines.append(
            "Inbox unavailable (not counted as open): "
            f"{len(unavail)}"
            f"{_examples(unavail, _fmt_unavailable)}"
        )

    return "\n".join(lines)
