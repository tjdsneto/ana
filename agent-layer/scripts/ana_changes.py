#!/usr/bin/env python3
"""Change files: what one item branch changes, kept in `.ana/changes/<name>.md` beside `issues/`.

A change file is written by `ana issue report-post`, carries the inbox's change-review question when
the reviewer passes the item, and keeps Tiago's line comments once the daemon applies his answer.
Like the rest of `.ana`, it is not committed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path

import ana_items
import ana_report

CHANGES_DIR = "changes"
STATES = ("open", "changes-requested", "approved", "merged", "closed")
FINAL_STATES = ("merged", "closed")
LIST_KEYS = ("items", "commits", "files", "labels")
KEY_ORDER = (
    "id", "title", "items", "state", "repo", "branch", "base", "worktree", "head", "commits", "files",
    "summary", "labels", "reportInbox", "approvalInbox", "mergedAs", "created", "updated",
)

# Item front matter: the approval question asked for the item, the tested commit it asked about, and
# the question whose approval was refused for an older commit (so that is logged once).
APPROVAL_INBOX_KEY = "approvalInbox"
APPROVAL_COMMIT_KEY = "approvalCommit"
APPROVAL_STALE_KEY = "approvalStale"

APPROVAL_EXPECTED = "Approve it, or ask for changes on the lines you comment."
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# ---------- the file ----------


def changes_dir(issues_dir: Path) -> Path:
    return issues_dir.parent / CHANGES_DIR


def _scalar(value: str) -> str:
    return ana_items._quote(str(value))


def parse(text: str) -> tuple[dict, str]:
    """Split a change file into (front matter, body). Scalars are `key: value`; a list is `key:` with
    one `  - <JSON>` line per element, or `key: []` when it is empty."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ana_items.ItemError("change file front matter has no closing ---")
    meta: dict = {}
    current: str | None = None
    for number, line in enumerate(text[4:end].splitlines(), start=2):
        if not line.strip():
            continue
        if line.startswith("  - ") and current is not None:
            try:
                meta[current].append(json.loads(line[4:]))
            except ValueError as err:
                raise ana_items.ItemError(f"change file line {number}: {err}") from err
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", key):
            raise ana_items.ItemError(f"change file line {number} is not `key: value`")
        value = value.strip()
        if key in LIST_KEYS:
            meta[key] = [] if value in ("", "[]") else json.loads(value)
            current = key
        else:
            meta[key] = ana_items._unquote(value)
            current = None
    return meta, text[end + 5:]


def dump(meta: dict, body: str) -> str:
    keys = [k for k in KEY_ORDER if k in meta] + [k for k in meta if k not in KEY_ORDER]
    lines: list[str] = []
    for key in keys:
        value = meta[key]
        if key in LIST_KEYS:
            values = list(value or [])
            if not values:
                lines.append(f"{key}: []")
                continue
            lines.append(f"{key}:")
            lines.extend(f"  - {json.dumps(v, ensure_ascii=False)}" for v in values)
        elif value is not None:
            lines.append(f"{key}: {_scalar(value)}")
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def read(path: Path) -> tuple[dict, str]:
    return parse(path.read_text())


def write(path: Path, meta: dict, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(meta, body))


def all_changes(issues_dir: Path) -> list[tuple[Path, dict]]:
    """Every readable change file, by name."""
    folder = changes_dir(issues_dir)
    out: list[tuple[Path, dict]] = []
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        try:
            out.append((path, read(path)[0]))
        except (OSError, ValueError, ana_items.ItemError):
            continue
    return out


def for_item(issues_dir: Path, item_id: str) -> list[tuple[Path, dict]]:
    """The change files that serve the item, newest first."""
    item_id = item_id.zfill(4)
    found = [(p, m) for p, m in all_changes(issues_dir) if item_id in [str(i) for i in m.get("items") or []]]
    return sorted(found, key=lambda pm: pm[1].get("updated") or "", reverse=True)


def name_for(item_path: Path, meta: dict) -> str:
    """The worktree's folder name, or `<id>-<slug>` from the item file's name when there is none."""
    worktree = (meta.get("worktree") or "").rstrip("/")
    name = Path(worktree).name if worktree else ana_items.FILE_PREFIX_RE.sub("", item_path.name).removesuffix(".md")
    if not _NAME.match(name):
        name = ana_items.FILE_PREFIX_RE.sub("", item_path.name).removesuffix(".md")
    return name


def find(issues_dir: Path, ref: str) -> Path:
    """A change file by its name, or by an item id it serves."""
    folder = changes_dir(issues_dir)
    direct = folder / f"{ref}.md"
    if _NAME.match(ref) and direct.is_file():
        return direct
    if ref.isdigit():
        found = for_item(issues_dir, ref)
        if found:
            return found[0][0]
    raise ana_items.ItemError(f"no change file named {ref} or serving item {ref} in {folder}")


def _now() -> str:
    """A Log line's time, as item Logs write it."""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _stamp() -> str:
    """`created` and `updated`: local time to the second."""
    return datetime.now().isoformat(timespec="seconds")


def _log(body: str, by: str, text: str) -> str:
    return ana_items.with_log_line(body, f"- {_now()} — {by} — {text}")


def _before_log(body: str, section: str) -> str:
    """The body with `section` placed just above `## Log`, or at the end when there is no Log."""
    match = re.search(r"^## Log[ \t]*$", body, re.MULTILINE)
    block = section.strip("\n") + "\n\n"
    if not match:
        return body.rstrip("\n") + "\n\n" + block
    head = body[:match.start()].rstrip("\n")
    return head + "\n\n" + block + body[match.start():]


def _description(item_body: str) -> str:
    summary = ana_report.item_summary(item_body)
    log = ana_report.changelog(item_body)
    parts = [p for p in (summary, log) if p]
    return "\n\n".join(parts) or "(The item has no Summary line or Changelog.)"


def _with_description(body: str, text: str) -> str:
    section = f"## Description\n\n{text.strip()}\n"
    match = re.search(r"^## Description[ \t]*$", body, re.MULTILINE)
    if not match:
        return _before_log(body, section)
    rest = body[match.end():]
    end = re.search(r"^## ", rest, re.MULTILINE)
    after = rest[end.start():] if end else ""
    return body[:match.start()] + section + "\n" + after


# ---------- written by report-post ----------


def _short(sha: str) -> str:
    return (sha or "")[:7]


def _commits(change: dict) -> list[dict]:
    return [{"short": c["short"], "subject": c["subject"]} for c in change.get("commits") or []]


def _files(change: dict) -> list[dict]:
    out = []
    for f in change.get("files") or []:
        binary = f.get("added") == "-"
        out.append({
            "path": f["path"],
            "added": None if binary else int(f.get("added") or 0),
            "removed": None if binary else int(f.get("removed") or 0),
        })
    return out


def attach_pairs(attach: list[str] | None) -> list[tuple[str, Path]]:
    """(artifact name, file) for each `--attach [NAME=]PATH`, named as the inbox names them."""
    pairs: list[tuple[str, Path]] = []
    for spec in attach or []:
        head, sep, tail = spec.partition("=")
        if sep and head and "/" not in head and re.fullmatch(r"[A-Za-z0-9._-]+", head):
            pairs.append((head, Path(tail)))
        else:
            pairs.append((Path(spec).name, Path(spec)))
    return pairs


def _copy_evidence(folder: Path, attach: list[str] | None) -> list[str]:
    """Copy each attached file into the change's evidence folder under its artifact name, replacing
    what an earlier report left. Returns the names copied."""
    evidence = folder / "evidence"
    if evidence.is_dir():
        shutil.rmtree(evidence)
    copied: list[str] = []
    for name, source in attach_pairs(attach):
        if not source.is_file():
            continue
        evidence.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, evidence / Path(name).name)
        copied.append(Path(name).name)
    return copied


def evidence_specs(change_path: Path) -> list[str]:
    """`NAME=PATH` for each file in the change's evidence folder, as `--attach` takes them."""
    folder = change_path.with_suffix("") / "evidence"
    return [f"{p.name}={p}" for p in sorted(folder.iterdir()) if p.is_file()] if folder.is_dir() else []


def path_for(issues_dir: Path, item_path: Path, item_meta: dict) -> Path:
    """The item's change file: the one that already serves it, else a new one named for its worktree."""
    found = for_item(issues_dir, item_meta["id"])
    return found[0][0] if found else changes_dir(issues_dir) / f"{name_for(item_path, item_meta)}.md"


def record_report(
    issues_dir: Path,
    item_path: Path,
    item_meta: dict,
    item_body: str,
    *,
    repo: Path,
    change: dict,
    head: str,
    entry_id: str,
    attach: list[str] | None,
    by: str,
) -> Path:
    """Create the item's change file on its first report, or update it on a later one. A report on a
    change that has changes requested opens it again."""
    path = path_for(issues_dir, item_path, item_meta)
    now = _stamp()
    if path.is_file():
        meta, body = read(path)
        first = False
    else:
        meta, body = {}, ""
        first = True
    items = [str(i) for i in meta.get("items") or []]
    if item_meta["id"] not in items:
        items.append(item_meta["id"])
    meta.update(
        id=path.stem,
        title=item_meta.get("title") or "",
        items=items,
        state=meta.get("state") or "open",
        repo=str(repo),
        branch=change.get("branch") or item_meta.get("branch") or "",
        base=change.get("base") or "",
        worktree=str(ana_report.worktree_path(item_meta, issues_dir.parent.parent) or ""),
        head=head,
        commits=_commits(change),
        files=_files(change),
        summary=ana_report.first_sentences(ana_report.item_summary(item_body)),
        labels=ana_items.tag_list(item_meta.get("tags")),
        reportInbox=entry_id,
        updated=now,
    )
    meta.setdefault("approvalInbox", "")
    meta.setdefault("mergedAs", "")
    meta.setdefault("created", now)
    reopened = meta["state"] == "changes-requested"
    if reopened:
        meta["state"] = "open"
    if first:
        body = f"\n# {path.stem} — {meta['title']}\n\n## Log\n"
    body = _with_description(body, _description(item_body))
    copied = _copy_evidence(path.with_suffix(""), attach)
    line = f"report {entry_id} posted for {_short(head)}" + (f", {len(copied)} evidence file(s)" if copied else "")
    if first:
        line = f"created from item {item_meta['id']}; " + line
    if reopened:
        line += "; open again after the changes Tiago asked for"
    write(path, meta, _log(body, by, line))
    return path


def change_field(meta: dict, *, project: str, item_meta: dict, item_body: str, change_path: Path) -> dict:
    """The inbox's `change` field (agent-tools 0177) for a change file."""
    item = {
        "project": project,
        "id": item_meta["id"],
        "title": item_meta.get("title") or meta.get("title") or "",
        "url": ana_report.item_url(project, item_meta["id"]),
    }
    filed = ana_report.filed_date(item_body)
    if filed:
        item["filed"] = filed
    out = {
        "repo": meta["repo"], "branch": meta["branch"], "base": meta["base"], "head": meta["head"],
        "item": item, "file": str(change_path),
    }
    if meta.get("worktree"):
        out["worktree"] = meta["worktree"]
    return out


# ---------- the inbox ----------


def inbox_call(inbox: list[str], root: Path, verb: str, *args: str, entry: dict | None = None,
               attach: list[str] | None = None, html_file: Path | None = None) -> dict:
    """Run one inbox verb and return its JSON, or raise ItemError with the reason."""
    cmd = [*inbox, verb, *args]
    if verb in ("post", "ask"):
        # Whoever runs this, the daemon is what reads the answer.
        cmd += ["--script", "autopilot", "--cwd", str(root)]
        for spec in attach or []:
            cmd += ["--attach", spec]
        if html_file is not None:
            cmd += ["--html-file", str(html_file)]
    try:
        out = subprocess.run(cmd, input=json.dumps(entry) if entry is not None else None,
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ana_items.ItemError(f"inbox {verb} failed: {err}") from err
    if out.returncode != 0:
        raise ana_items.ItemError(f"inbox {verb} exit {out.returncode}: {(out.stderr or out.stdout).strip()[:400]}")
    try:
        result = json.loads(out.stdout or "{}")
    except ValueError as err:
        raise ana_items.ItemError(f"inbox {verb} unexpected output: {out.stdout.strip()[:300]}") from err
    return result if isinstance(result, dict) else {}


def withdraw(inbox: list[str], root: Path, entry_id: str) -> str | None:
    """Withdraw an open question. Returns None when it was withdrawn, else why it was not."""
    try:
        inbox_call(inbox, root, "withdraw", entry_id)
    except ana_items.ItemError as err:
        return err.message
    return None


def _set_item(issues_dir: Path, item_id: str, **values) -> None:
    def change(m: dict) -> None:
        m.update(values)
    ana_items.update(issues_dir, item_id, change)


def _note_change(path: Path, by: str, text: str, **values) -> None:
    meta, body = read(path)
    meta.update({k: v for k, v in values.items()})
    meta["updated"] = _stamp()
    write(path, meta, _log(body, by, text))


def withdraw_stale_question(issues_dir: Path, item_id: str, commit: str, *, inbox: list[str], root: Path,
                            by: str) -> str | None:
    """A report for a new tested commit withdraws the item's open approval question: it asked about
    the commit before. Returns the line logged, or None when there was nothing to withdraw."""
    meta = ana_items.read(ana_items.find(issues_dir, item_id))
    entry = meta.get(APPROVAL_INBOX_KEY)
    asked_for = meta.get(APPROVAL_COMMIT_KEY) or ""
    if not entry or not commit or _same_commit(asked_for, commit):
        return None
    problem = withdraw(inbox, root, entry)
    if problem is None:
        line = f"withdrew approval question {entry}: it asked about {_short(asked_for)}, and {_short(commit)} is the new tested commit"
        _set_item(issues_dir, item_id, **{APPROVAL_INBOX_KEY: None, APPROVAL_COMMIT_KEY: None, APPROVAL_STALE_KEY: None})
    else:
        line = f"could not withdraw approval question {entry} for {_short(asked_for)}: {problem}"
    for path, _ in for_item(issues_dir, item_id):
        _note_change(path, by, line, **({"approvalInbox": ""} if problem is None else {}))
    ana_items.log(issues_dir, item_id, by, line)
    return line


def _same_commit(a: str, b: str) -> bool:
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


# ---------- the approval question ----------


def approval_title(item_id: str, title: str) -> str:
    return f"{item_id} · {ana_report.short_title(title)} · passed review, approve it?"


def post_approval(issues_dir: Path, item_id: str, *, inbox: list[str], project: str, by: str) -> dict:
    """After a pass that leaves the item for Tiago, ask him to approve its change. Posts nothing when
    the project hands work in by pull request, when the item has no change file, or when a question
    for the same tested commit is already out. An inbox that cannot be reached leaves the verdict as
    it is and says so in the item's Log."""
    root = issues_dir.parent.parent
    settings = ana_report._settings(issues_dir)
    if ana_items.effective_review_mode(settings.get("reviewMode")) != "issue":
        return {"posted": False, "reason": "the pull request is the change"}
    item_path = ana_items.find(issues_dir, item_id)
    item_meta, item_body = ana_items.parse(item_path.read_text())
    if not ana_items.waits_for_approval(item_meta):
        return {"posted": False, "reason": "the item does not wait for Tiago's approval"}
    found = for_item(issues_dir, item_meta["id"])
    if not found:
        line = "no approval question posted: the item has no change file (post its report with ana issue report-post first)"
        ana_items.log(issues_dir, item_id, by, line)
        return {"posted": False, "reason": line}
    path, meta = found[0]
    head = meta.get("head") or ""
    # A change file from before these were stored absolute names a place the inbox refuses.
    meta["repo"] = str(ana_report.change_repo(meta, root, head))
    meta["worktree"] = str(ana_report.worktree_path(meta, root) or "")
    if item_meta.get(APPROVAL_INBOX_KEY) and _same_commit(item_meta.get(APPROVAL_COMMIT_KEY) or "", head):
        return {"posted": False, "entry": item_meta[APPROVAL_INBOX_KEY], "reason": "already asked for this tested commit"}

    latest = ana_report.latest_work(item_body)
    work = latest[1] if latest else ""
    parts = ana_report.work_parts(work)
    ship_mode = ana_items.effective_ship_mode(settings.get("shipMode"), item_meta.get("shipMode"))
    checks = ana_report.tiago_checks(item_body)
    expected = APPROVAL_EXPECTED
    if checks:
        expected += f" {', '.join(checks)} {'is' if len(checks) == 1 else 'are'} yours to check first."
    summary = ana_report.build_summary(
        project=project,
        item_id=item_meta["id"],
        summary=ana_report.first_sentences(ana_report.item_summary(item_body), 1),
        changes=ana_report.changelog(item_body),
        filed=ana_report.filed_date(item_body),
        expected=expected,
        checks=ana_report.tiago_check_details(item_body),
    )
    who = "The reviewer" if by == ana_items.REVIEWER else f"The reviewer ({by})"
    detail = (
        f"{who} passed this item on tested commit `{head}`; it waits for your approval "
        f"(ship mode: {ship_mode}). Approve ships it. Request changes sends it back to the worker with "
        f"your line comments, saved in `{path}`.\n\n" + (work.strip() or "(The item has no Work section.)") + "\n"
    )
    specs = evidence_specs(path)
    names = [spec.partition("=")[0] for spec in specs]
    question = {
        "title": approval_title(item_meta["id"], item_meta.get("title") or ""),
        "summary": summary,
        "detail": detail,
        "priority": "normal",
        "control": {"type": "approve"},
        "change": change_field(meta, project=project, item_meta=item_meta, item_body=item_body, change_path=path),
        "source": {"kind": "file", "ref": str(item_path)},
    }
    page = ana_report.build_page(
        evidence=parts.get("Evidence", ""), attached=names, change=None, worktree=None,
        paths=dict(ana_report.attached_files(specs)), after_ship=parts.get("After ship", ""),
    )
    with tempfile.TemporaryDirectory(prefix="ana-approval-") as tmp:
        html_file = None
        if page:
            html_file = Path(tmp) / "approval.html"
            html_file.write_text(page)
        try:
            entry = inbox_call(inbox, root, "ask", entry=question, attach=specs, html_file=html_file).get("entry")
        except ana_items.ItemError as err:
            line = f"approval question not posted, the verdict stands: {err.message}"
            ana_items.log(issues_dir, item_id, by, line)
            return {"posted": False, "reason": line}
    if not entry:
        line = "approval question not posted, the verdict stands: the inbox returned no entry id"
        ana_items.log(issues_dir, item_id, by, line)
        return {"posted": False, "reason": line}
    _set_item(issues_dir, item_id, **{APPROVAL_INBOX_KEY: entry, APPROVAL_COMMIT_KEY: head, APPROVAL_STALE_KEY: None})
    _note_change(path, by, f"approval question {entry} posted for {_short(head)}", approvalInbox=entry)
    ana_items.log(issues_dir, item_id, by, f"approval question {entry} posted for {_short(head)}")
    return {"posted": True, "entry": entry, "file": str(path)}


# ---------- applying Tiago's answer ----------


def comments_section(answer: dict, *, entry_id: str, head: str, today: str) -> str:
    """`## Review comments (YYYY-MM-DD)`: his note and each line comment where it was made."""
    verb = "Approve" if answer.get("value") == "approve" else "Request changes"
    lines = [f"## Review comments ({today})", "", f"From the inbox question {entry_id} ({verb}), on {_short(head)}."]
    note = (answer.get("comment") or "").strip()
    if note:
        lines += ["", f"**Note:** {note}"]
    comments = [c for c in answer.get("comments") or [] if isinstance(c, dict)]
    if comments:
        lines.append("")
        for c in comments:
            text = " ".join(str(c.get("text") or "").split())
            lines.append(
                f"- `{c.get('path')}:{c.get('start')}-{c.get('end')}` "
                f"({c.get('side') or 'new'} side, at {_short(str(c.get('commit') or head))}): {text}"
            )
    return "\n".join(lines) + "\n"


def _has_comments(answer: dict) -> bool:
    return bool((answer.get("comment") or "").strip() or answer.get("comments"))


def apply_answer(issues_dir: Path, item_id: str, entry: dict, *, by: str = ana_items.HUMAN,
                 today: str | None = None) -> str:
    """Apply Tiago's answer to the item's approval question. Returns what was done, for the event log:
    `approved`, `changes-requested`, `stale` (an approval for an older commit, logged once), or
    `waiting` (nothing to apply)."""
    today = today or date.today().isoformat()
    item_path = ana_items.find(issues_dir, item_id)
    meta, _ = ana_items.parse(item_path.read_text())
    entry_id = meta.get(APPROVAL_INBOX_KEY) or entry.get("id") or ""
    raw = entry.get("answer")
    answer: dict = raw if isinstance(raw, dict) else {}
    value = answer.get("value")
    if value not in ("approve", "revise") or not ana_items.waits_for_approval(meta):
        return "waiting"
    asked_change = entry.get("change")
    asked = (asked_change.get("head") if isinstance(asked_change, dict) else None) or meta.get(APPROVAL_COMMIT_KEY) or ""
    tested = meta.get(ana_report.REPORT_COMMIT_KEY) or meta.get(APPROVAL_COMMIT_KEY) or ""
    changes = for_item(issues_dir, item_id)
    head = changes[0][1].get("head") if changes else tested

    if value == "approve" and not _same_commit(asked, tested):
        if meta.get(APPROVAL_STALE_KEY) == entry_id:
            return "stale"
        line = (f"Tiago's approval in {entry_id} was for {_short(asked)}, not the tested commit "
                f"{_short(tested)}; not applied, the item still waits for him")
        _set_item(issues_dir, item_id, **{APPROVAL_STALE_KEY: entry_id})
        ana_items.log(issues_dir, item_id, by, line)
        for path, _ in changes:
            _note_change(path, by, line)
        return "stale"

    section = comments_section(answer, entry_id=entry_id, head=head or asked, today=today)
    if value == "approve":
        ana_items.approve(issues_dir, item_id, by=by, today=today)
        _set_item(issues_dir, item_id, **{APPROVAL_STALE_KEY: None})
        for path, _ in changes:
            cmeta, cbody = read(path)
            if _has_comments(answer):
                cbody = _before_log(cbody, section)
            cmeta.update(state="approved", updated=_stamp())
            write(path, cmeta, _log(cbody, by, f"approved in {entry_id} for {_short(asked)}"))
        return "approved"

    count = len([c for c in answer.get("comments") or [] if isinstance(c, dict)])
    pointer = ", ".join(str(p) for p, _ in changes) or "(no change file)"
    note = (answer.get("comment") or "").strip()
    handback = [f"## Hand-back from Tiago ({today})", ""]
    handback.append(f"Tiago asked for changes in the inbox question {entry_id}"
                    + (f", with {count} line comment{'s' if count != 1 else ''}" if count else "") + ".")
    if note:
        handback += ["", f"**Note:** {note}"]
    handback += ["", f"Address his note and each comment in the `## Review comments ({today})` section of {pointer}, "
                     "and answer each comment by its `path:line` in the next Work."]

    def change(m: dict) -> None:
        if not ana_items.waits_for_approval(m) or m.get(APPROVAL_INBOX_KEY) != entry_id:
            raise ana_items.ItemError("the item no longer waits on this approval question")
        m.update(state="ready", assignee=ana_items.WORKER, handedBy=ana_items.HUMAN, reviewVerdict=None,
                 takenBy=None, blockedBy=None, answered=entry_id,
                 **{key: None for key in ana_items.APPROVAL_KEYS},
                 **{APPROVAL_INBOX_KEY: None, APPROVAL_COMMIT_KEY: None, APPROVAL_STALE_KEY: None})

    def body_change(body: str, _m: dict) -> str:
        body = _before_log(body, "\n".join(handback) + "\n")
        return ana_items.with_log_line(
            body, f"- {_now()} — {by} — requested changes in {entry_id}"
            + (f" ({count} line comment{'s' if count != 1 else ''})" if count else "") + "; ready for the worker")

    ana_items.update(issues_dir, item_id, change, body_change=body_change, reindex=True)
    for path, _ in changes:
        cmeta, cbody = read(path)
        cbody = _before_log(cbody, section)
        cmeta.update(state="changes-requested", updated=_stamp())
        write(path, cmeta, _log(cbody, by, f"changes requested in {entry_id}"
                                + (f", {count} line comment{'s' if count != 1 else ''}" if count else "")))
    return "changes-requested"


# ---------- approve and close ----------


def after_approve(issues_dir: Path, item_id: str, entry_id: str | None, *, inbox: list[str] | None, by: str) -> str | None:
    """`ana issue approve` ran: withdraw the item's open approval question and mark its change
    approved. Returns the line logged, or None when the item had no question."""
    root = issues_dir.parent.parent
    line = None
    if entry_id:
        problem = withdraw(inbox, root, entry_id) if inbox else "no inbox command"
        line = (f"withdrew approval question {entry_id}: approved with ana issue approve" if problem is None
                else f"approved with ana issue approve; approval question {entry_id} left as it is: {problem}")
        ana_items.log(issues_dir, item_id, by, line)
    for path, cmeta in for_item(issues_dir, item_id):
        if cmeta.get("state") in FINAL_STATES:
            continue
        _note_change(path, by, line or "approved with ana issue approve", state="approved")
    return line


def on_close(issues_dir: Path, item_meta: dict, *, by: str) -> list[Path]:
    """An item closed: each of its change files not yet merged or closed becomes `merged` (with
    `mergedAs`) when the item shipped, else `closed`. Returns the files changed."""
    shipped = (item_meta.get("shippedAs") or "").strip()
    done: list[Path] = []
    for path, cmeta in for_item(issues_dir, item_meta["id"]):
        if cmeta.get("state") in FINAL_STATES:
            continue
        if shipped:
            _note_change(path, by, f"merged as {shipped}; item {item_meta['id']} closed", state="merged", mergedAs=shipped)
        else:
            _note_change(path, by, f"closed with item {item_meta['id']}, which did not ship", state="closed")
        done.append(path)
    return done


def move_base(issues_dir: Path, item_meta: dict, *, by: str) -> list[str]:
    """An item shipped, so its branch is in the default branch and is deleted. Every open item built on
    that branch (`baseBranch`), and every change file still open that names it as its target, moves to
    the default branch: a deleted target has no diff to show. Returns one line per item or change moved."""
    shipped, branch = (item_meta.get("shippedAs") or "").strip(), (item_meta.get("branch") or "").strip()
    if not shipped or not branch:
        return []
    root = issues_dir.parent.parent
    why = f"{item_meta['id']} shipped, and this was built on its branch {branch}"
    moved: list[str] = []
    for path in ana_items.item_paths(issues_dir):
        if path.parent != issues_dir:
            continue
        try:
            meta = ana_items.read(path)
        except ana_items.ItemError:
            continue  # one broken file does not keep the others on a deleted branch; the index names it
        if meta.get("baseBranch") != branch or meta["state"] == "done":
            continue
        base = ana_report.default_branch(ana_report.item_repo(meta, root))
        if not base or base == branch:
            continue
        _set_item(issues_dir, meta["id"], baseBranch=base)
        ana_items.log(issues_dir, meta["id"], by, f"baseBranch is {base} now: {why}")
        moved.append(f"{meta['id']} is built on {base} now")
    for path, cmeta in all_changes(issues_dir):
        if cmeta.get("base") != branch or cmeta.get("state") in FINAL_STATES:
            continue
        base = ana_report.default_branch(ana_report.item_repo(cmeta, root))
        if not base or base == branch:
            continue
        _note_change(path, by, f"target is {base} now: {why}", base=base)
        moved.append(f"change {path.stem} has {base} as its target now")
    return moved


# ---------- listing ----------


def listing(issues_dir: Path, *, include_all: bool = False) -> list[dict]:
    rows = []
    for path, meta in all_changes(issues_dir):
        if not include_all and meta.get("state") in FINAL_STATES:
            continue
        rows.append({
            "name": path.stem, "state": meta.get("state") or "", "items": [str(i) for i in meta.get("items") or []],
            "branch": meta.get("branch") or "", "updated": meta.get("updated") or "",
        })
    return sorted(rows, key=lambda r: r["updated"], reverse=True)
