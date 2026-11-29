#!/usr/bin/env python3
"""Completed-work reports: shape helpers and idempotent inbox publication for the worker."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import ana_items

WORK_HEADING = re.compile(r"^## Work \(([^)\n]+)\)\s*$", re.MULTILINE)
SECTION = re.compile(r"^### ([^\n]+)\s*$", re.MULTILINE)

# Frontmatter keys that record the last completion post for this item's tested revision.
REPORT_INBOX_KEY = "reportInbox"
REPORT_COMMIT_KEY = "reportCommit"

STATUS_BLURB = (
    "This is a **worker finished** report: not yet reviewed and not shipped. "
    "Reviewer acceptance and shipping are separate steps."
)


def work_sections(body: str) -> list[tuple[str, str]]:
    """Every `## Work (…)` section in the body, oldest first, as (heading-date, section text)."""
    matches = list(WORK_HEADING.finditer(body or ""))
    out: list[tuple[str, str]] = []
    for i, match in enumerate(matches):
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        # Stop before a later top-level ## that is not another Work section? Keep until next Work;
        # workers append Work at the end, so the next Work heading is the right boundary.
        text = body[start:end].strip()
        # If another ## section follows inside this slice (Log, Review), cut at the first such heading
        # that is not a ### subheading — but Log often comes after Work; allow content until next ##.
        cut = re.search(r"^## (?!Work \()", text, re.MULTILINE)
        if cut:
            text = text[: cut.start()].strip()
        out.append((match.group(1).strip(), text))
    return out


def latest_work(body: str) -> tuple[str, str] | None:
    """The newest `## Work` section, or None when the body has none."""
    sections = work_sections(body)
    return sections[-1] if sections else None


def _subsection(work: str, name: str) -> str:
    matches = list(SECTION.finditer(work or ""))
    for i, match in enumerate(matches):
        if match.group(1).strip().lower() != name.lower():
            continue
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(work)
        return work[start:end].strip()
    return ""


def _first_paragraph(text: str, limit: int = 400) -> str:
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        block = block.strip()
        if not block or block.startswith("#") or block.startswith("```"):
            continue
        block = re.sub(r"^[-*]\s+", "", block)
        return block if len(block) <= limit else block[:limit].rstrip() + "…"
    return ""


def summary_from_work(work: str) -> str:
    """Two-to-three sentence skim: intended outcome, else the first usable paragraph."""
    intended = _subsection(work, "Intended outcome")
    bit = _first_paragraph(intended) or _first_paragraph(work)
    if not bit:
        return "Worker finished; see detail for the completed-work report."
    if STATUS_BLURB.split(":")[0] in bit:
        return bit
    return f"{bit} ({STATUS_BLURB.split(':')[0].replace('**', '')}: not reviewed, not shipped.)"


def build_completion_post(
    *,
    project: str,
    item_id: str,
    title: str,
    work_date: str,
    work: str,
    commit: str,
    issue_path: Path | None = None,
    pr_url: str | None = None,
) -> dict:
    """Inbox info-post body for one completed-work revision."""
    source: dict[str, str] = {"kind": "pull-request" if pr_url else "file", "ref": pr_url or (str(issue_path) if issue_path else item_id)}
    if pr_url:
        source["url"] = pr_url
    elif issue_path is not None:
        source["ref"] = str(issue_path)

    detail_parts = [
        STATUS_BLURB,
        "",
        f"**Project:** `{project}` · **Item:** `{item_id}` — {title}",
        f"**Work section:** `{work_date}` · **Tested commit:** `{commit}`",
    ]
    if pr_url:
        detail_parts.append(f"**Pull request:** {pr_url}")
    detail_parts.extend(["", work.strip() or "(empty Work section)"])

    post_title = f"{project}/{item_id} worker finished ({commit[:7]})"
    return {
        "title": post_title,
        "summary": summary_from_work(work),
        "detail": "\n".join(detail_parts).strip() + "\n",
        "priority": "low",
        "source": source,
    }


def _run_inbox_post(
    inbox: list[str],
    root: Path,
    entry: dict,
    *,
    script: str = "autopilot",
    attach: list[str] | None = None,
    embed: list[str] | None = None,
    html_file: Path | None = None,
) -> str:
    """Post one entry; return the entry id or raise ana_items.ItemError."""
    cmd = [*inbox, "post", "--script", script, "--cwd", str(root)]
    for path in attach or []:
        cmd += ["--attach", path]
    for spec in embed or []:
        cmd += ["--embed", spec]
    if html_file is not None:
        cmd += ["--html-file", str(html_file)]
    try:
        out = subprocess.run(cmd, input=json.dumps(entry), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ana_items.ItemError(f"inbox post failed: {err}") from err
    if out.returncode != 0:
        raise ana_items.ItemError(f"inbox post exit {out.returncode}: {(out.stderr or out.stdout).strip()[:400]}")
    try:
        return json.loads(out.stdout)["entry"]
    except (json.JSONDecodeError, KeyError, TypeError) as err:
        raise ana_items.ItemError(f"inbox post unexpected output: {out.stdout.strip()[:300]}") from err


def publish_completion(
    issues_dir: Path,
    item_id: str,
    *,
    commit: str,
    inbox: list[str],
    project: str | None = None,
    pr_url: str | None = None,
    attach: list[str] | None = None,
    embed: list[str] | None = None,
    html_file: Path | None = None,
    script: str = "autopilot",
    force: bool = False,
) -> dict:
    """Publish the latest `## Work` as an inbox info post for this tested commit.

    Idempotent for the same `commit`: when the item already has `reportCommit` equal to `commit` and
    a `reportInbox` id, returns that entry without posting again (unless `force`). A new commit posts
    a new entry and updates those keys. Prior Work sections on the item are left intact.
    """
    commit = (commit or "").strip()
    if not commit:
        raise ana_items.ItemError("report-post needs the tested commit (--commit)")
    path = ana_items.find(issues_dir, item_id)
    meta, body = ana_items.parse(path.read_text())
    if not force and meta.get(REPORT_COMMIT_KEY) == commit and meta.get(REPORT_INBOX_KEY):
        return {
            "entry": meta[REPORT_INBOX_KEY],
            "commit": commit,
            "skipped": True,
            "reason": "already posted for this commit",
        }

    latest = latest_work(body)
    if latest is None:
        raise ana_items.ItemError(f"item {meta.get('id')} has no ## Work section to publish")
    work_date, work = latest
    root = issues_dir.parent.parent if issues_dir.name == "issues" else issues_dir.parent
    project_name = project or root.name
    entry = build_completion_post(
        project=project_name,
        item_id=meta["id"],
        title=meta.get("title") or "",
        work_date=work_date,
        work=work,
        commit=commit,
        issue_path=path,
        pr_url=pr_url,
    )
    entry_id = _run_inbox_post(
        inbox, root, entry, script=script, attach=attach, embed=embed, html_file=html_file,
    )

    def change(m: dict) -> None:
        m[REPORT_INBOX_KEY] = entry_id
        m[REPORT_COMMIT_KEY] = commit

    ana_items.update(issues_dir, item_id, change)
    return {"entry": entry_id, "commit": commit, "skipped": False, "title": entry["title"]}
