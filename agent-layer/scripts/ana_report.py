#!/usr/bin/env python3
"""Completed-work reports: shape helpers and idempotent inbox publication for the worker."""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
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

# The ana panel's tailnet hostname, so an item link opens on the phone as well as on the Mac.
PANEL_ORIGIN = os.environ.get("ANA_PANEL_ORIGIN", "https://ana.home").rstrip("/")
TITLE_LIMIT = 90

# The parts a completed-work report has, in the worker template's order. A part is either a `### Name`
# heading or a paragraph that opens with `**Name.**` in bold.
KNOWN_PARTS = (
    "Intended outcome", "Before / after", "Decisions", "Tests", "Limitations", "Evidence",
    "Done criteria", "After ship",
)
REQUIRED_PARTS = ("Intended outcome", "Before / after", "Tests", "Evidence")

IMAGE_EXT = frozenset({"png", "jpg", "jpeg", "gif", "webp", "svg"})
VIDEO_EXT = frozenset({"mp4", "webm", "mov"})
AUDIO_EXT = frozenset({"mp3", "wav", "m4a"})
MEDIA_EXT = IMAGE_EXT | VIDEO_EXT | AUDIO_EXT
_MEDIA_NAME = re.compile(r"`([^`\s]+\.(?:" + "|".join(sorted(MEDIA_EXT)) + r"))`", re.IGNORECASE)
_HEADING = re.compile(r"^###\s+(.+?)\s*$")
_BOLD_LEAD = re.compile(r"^\*\*([^*\n]+?)[.:]?\*\*[.:]?\s*(.*)$")
# The type is the field right after the id and its optional `(covers …)`; a check's Steps may
# quote another check's type, so the match must not run on into the rest of the line.
_TIAGO_CHECK = re.compile(r"^- (E-\d+)\b(?:\s*\([^)\n]*\))?\s*·\s*manual, for Tiago", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`*\"(\[])")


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


def _norm_part(name: str) -> str:
    return re.sub(r"\s*/\s*", "/", re.sub(r"\s+", " ", name.strip().rstrip(".:").lower()))


_KNOWN_BY_NORM = {_norm_part(name): name for name in KNOWN_PARTS}


def work_parts(work: str) -> dict[str, str]:
    """Each part of a Work section by its canonical name, from `### Name` headings and from paragraphs
    that open with a known part's name in bold (`**Intended outcome.**`). The first one of a name wins."""
    parts: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    previous_blank = True

    def close() -> None:
        if current is not None and current not in parts:
            parts[current] = "\n".join(buf).strip()

    for line in (work or "").splitlines():
        name: str | None = None
        rest = ""
        heading = _HEADING.match(line)
        if heading:
            name = heading.group(1)
        elif previous_blank:
            bold = _BOLD_LEAD.match(line.strip())
            if bold and _norm_part(bold.group(1)) in _KNOWN_BY_NORM:
                name, rest = bold.group(1), bold.group(2)
        if name is not None:
            close()
            current = _KNOWN_BY_NORM.get(_norm_part(name), name.strip())
            buf = [rest] if rest else []
        elif current is not None:
            buf.append(line)
        previous_blank = not line.strip()
    close()
    return parts


def _h2_section(body: str, name: str) -> str:
    match = re.search(rf"^## {re.escape(name)}\s*$", body or "", re.MULTILINE)
    if not match:
        return ""
    rest = body[match.end():]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return (rest[: end.start()] if end else rest).strip()


def item_summary(body: str) -> str:
    """The text of the item's `**Summary:**` line, or empty."""
    match = re.search(r"^\*\*Summary:\*\*[ \t]*(.+)$", body or "", re.MULTILINE)
    return match.group(1).strip() if match else ""


def first_sentences(text: str, count: int = 2) -> str:
    sentences = [s for s in _SENTENCE_END.split((text or "").strip()) if s]
    return " ".join(sentences[:count])


def changelog(body: str) -> str:
    return _h2_section(body, "Changelog")


def filed_date(body: str) -> str | None:
    """The date on the item's first `## Log` line: when it was filed."""
    match = re.search(r"^- (\d{4}-\d{2}-\d{2})\b", _h2_section(body, "Log"), re.MULTILINE)
    return match.group(1) if match else None


def tiago_checks(body: str) -> list[str]:
    """Eval check ids marked `manual, for Tiago`: they keep an approval for him even in ship mode."""
    return _TIAGO_CHECK.findall(_h2_section(body, "Eval"))


def item_url(project: str, item_id: str) -> str:
    return f"{PANEL_ORIGIN}/#/issues/{project}/{item_id}"


def short_title(title: str, limit: int = TITLE_LIMIT) -> str:
    title = " ".join((title or "").split())
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return (cut or title[:limit]) + "…"


def post_title(item_id: str, title: str) -> str:
    return f"{item_id} · {short_title(title)} · finished, in review"


def expected_line(ship_mode: str, checks: list[str]) -> str:
    """What the report asks of Tiago, by where the review will leave the item."""
    if ship_mode == "human" or checks:
        line = "Nothing yet. The reviewer checks it next; when it passes, it waits for your approval."
        if checks:
            names = ", ".join(checks)
            line += f" {names} {'is' if len(checks) == 1 else 'are'} yours to check."
        return line
    return "Nothing. The reviewer checks it next; when it passes, it ships on the reviewer's approval."


def build_summary(
    *,
    project: str,
    item_id: str,
    summary: str,
    changes: str,
    filed: str | None,
    expected: str,
    after_ship: str = "",
) -> str:
    """The panel that shows without opening anything: which item, what changed, what is asked of Tiago."""
    filed_part = f", filed {filed}" if filed else ""
    recall = f"**Item {item_id}**{filed_part} ([open the item]({item_url(project, item_id)}))"
    if summary:
        recall += f": {summary}"
    parts = [recall]
    if changes:
        parts.append(f"**What changed:** {changes}")
    parts.append(f"**What is expected of you:** {expected}")
    if after_ship:
        parts.append(f"**After ship, check:**\n\n{after_ship}")
    return "\n\n".join(parts)


def media_kind(name: str) -> str | None:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    return None


def evidence_entries(evidence: str) -> list[tuple[list[str], str]]:
    """Each Evidence bullet that names media files in backticks: (names, caption). The caption is the
    bullet's text after the last name, without its leading colon."""
    bullets: list[str] = []
    for line in (evidence or "").splitlines():
        if re.match(r"^\s*[-*]\s+", line):
            bullets.append(re.sub(r"^\s*[-*]\s+", "", line))
        elif bullets and line.strip():
            bullets[-1] += " " + line.strip()
    entries: list[tuple[list[str], str]] = []
    for bullet in bullets:
        matches = list(_MEDIA_NAME.finditer(bullet))
        if not matches:
            continue
        caption = bullet[matches[-1].end():].lstrip(" ,;:—-").strip()
        entries.append(([m.group(1) for m in matches], caption))
    return entries


def attached_names(attach: list[str] | None) -> list[str]:
    """The artifact names `--attach [NAME=]PATH` gives, as the inbox names them."""
    names: list[str] = []
    for spec in attach or []:
        head, sep, tail = spec.partition("=")
        if sep and head and "/" not in head and re.fullmatch(r"[A-Za-z0-9._-]+", head):
            names.append(head)
        else:
            names.append(Path(spec).name)
    return names


def report_problems(meta: dict, body: str, work: str, attached: list[str]) -> list[str]:
    """Why a completed-work report is not ready to post; empty when every part is there."""
    problems: list[str] = []
    if not item_summary(body):
        problems.append("the item has no `**Summary:**` line")
    if not changelog(body):
        problems.append("the item has no `## Changelog` section (what changed, for Tiago)")
    parts = work_parts(work)
    for name in REQUIRED_PARTS:
        if not parts.get(name) and name not in parts:
            problems.append(f"the Work has no {name} part (a `### {name}` heading or a paragraph that opens with `**{name}.**`)")
    have = set(attached)
    for names, _caption in evidence_entries(parts.get("Evidence", "")):
        for name in names:
            if name not in have and Path(name).name not in have:
                problems.append(f"Evidence names `{name}`, which is not attached (`--attach {name}=<path>`)")
    return problems


def _git(repo: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def default_branch(repo: Path) -> str | None:
    """The repository's default branch: origin's HEAD, else `main` or `master` when it exists."""
    head = (_git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD") or "").strip()
    if head:
        return head.split("/", 1)[1] if "/" in head else head
    for name in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}") is not None:
            return name
    return None


def git_change(repo: Path | None, branch: str | None, base: str | None, head: str) -> dict:
    """The branch's commits and changed files from `base` to the tested commit, read from git.
    `problem` says in one line why they could not be read."""
    change: dict = {"branch": branch, "base": base, "commits": [], "files": [], "problem": None}
    if repo is None or _git(repo, "rev-parse", "--git-dir") is None:
        change["problem"] = "The project folder is not a git repository, so the commits and files can't be listed."
        return change
    full = (_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{head}^{{commit}}") or "").strip()
    if not full:
        change["problem"] = f"The tested commit {head[:7]} is not in the repository, so the commits and files can't be listed."
        return change
    if not base or _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}") is None:
        change["problem"] = f"The target branch {base or '(unknown)'} is not in the repository, so the commits and files can't be listed."
        return change
    log = _git(repo, "log", "--format=%h%x1f%s%x1f%cs", f"{base}..{full}", "--") or ""
    for line in log.splitlines():
        short, _, rest = line.partition("\x1f")
        subject, _, date = rest.partition("\x1f")
        change["commits"].append({"short": short, "subject": subject, "date": date})
    numstat = _git(repo, "diff", "--numstat", f"{base}...{full}", "--") or ""
    for line in numstat.splitlines():
        added, _, rest = line.partition("\t")
        removed, _, path = rest.partition("\t")
        change["files"].append({"path": path, "added": added, "removed": removed})
    return change


_PAGE_STYLE = """<style>
.ana-report { font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #111827; }
.ana-report h2 { font-size: 17px; font-weight: 650; margin: 20px 0 8px; }
.ana-report h3 { font-size: 15px; font-weight: 600; margin: 16px 0 8px; }
.ana-report .pair { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
.ana-report figure { margin: 0 0 16px; min-width: 0; }
.ana-report .pair figure { margin: 0; }
.ana-report img, .ana-report video { display: block; max-width: 100%; height: auto; border: 1px solid #e5e7eb; border-radius: 12px; }
.ana-report audio { width: 100%; }
.ana-report .label { font-size: 13px; font-weight: 600; color: #4b5563; margin-bottom: 6px; }
.ana-report figcaption { font-size: 14px; color: #6b7280; margin-top: 6px; }
.ana-report code { font: 13px ui-monospace, SFMono-Regular, Menlo, monospace; overflow-wrap: anywhere; }
.ana-report ul { list-style: none; padding: 0; margin: 0; }
.ana-report li { padding: 6px 0; border-bottom: 1px solid #e5e7eb; }
.ana-report li:last-child { border-bottom: 0; }
.ana-report .num, .ana-report .when { color: #6b7280; font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.ana-report .note { color: #6b7280; }
@media (max-width: 560px) { .ana-report .pair { grid-template-columns: 1fr; } }
@media (prefers-color-scheme: dark) {
  .ana-report { color: #e5e7eb; }
  .ana-report .label { color: #c3c8cf; }
  .ana-report figcaption, .ana-report .num, .ana-report .when, .ana-report .note { color: #9ca3af; }
  .ana-report img, .ana-report video { border-color: #2a2f37; }
  .ana-report li { border-color: #2a2f37; }
}
</style>
"""


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _media(name: str, caption: str) -> str:
    kind = media_kind(name)
    src = _esc(f"artifact:{name}")
    if kind == "video":
        return f'<video src="{src}" controls playsinline preload="metadata"></video>'
    if kind == "audio":
        return f'<audio src="{src}" controls preload="metadata"></audio>'
    # Not lazy: the frame measures its height once the page has loaded, and a lazy image has none yet.
    return f'<a href="{src}"><img src="{src}" alt="{_esc(caption or name)}"></a>'


def _figure(name: str, caption: str, label: str | None = None) -> str:
    head = f'<div class="label">{_esc(label)}</div>' if label else ""
    text = f" {_esc(caption)}" if caption else ""
    return f"<figure>{head}{_media(name, caption)}<figcaption><code>{_esc(name)}</code>{text}</figcaption></figure>"


def _pair_stem(name: str) -> tuple[str, str] | None:
    """(`before` or `after`, the rest of the name) for a before-/after- file."""
    match = re.match(r"^(before|after)-(.+)$", name, re.IGNORECASE)
    return (match.group(1).lower(), match.group(2)) if match else None


def _evidence_html(evidence: str, attached: list[str]) -> str:
    media = [name for name in attached if media_kind(name)]
    if not media:
        return ""
    have = set(media)
    captions: dict[str, str] = {}
    order: list[str] = []
    for names, caption in evidence_entries(evidence):
        for name in names:
            name = name if name in have else Path(name).name
            if name in have and name not in captions:
                captions[name] = caption
                order.append(name)
    blocks: list[str] = []
    placed: set[str] = set()
    for name in order:
        if name in placed:
            continue
        stem = _pair_stem(name)
        other = None
        if stem:
            other_name = f"{'after' if stem[0] == 'before' else 'before'}-{stem[1]}"
            other = next((n for n in media if n.lower() == other_name.lower() and n not in placed), None)
        if stem and other:
            before, after = (name, other) if stem[0] == "before" else (other, name)
            placed.update((before, after))
            title = re.sub(r"[-_]+", " ", stem[1].rsplit(".", 1)[0]).strip()
            title = title[:1].upper() + title[1:]
            blocks.append(
                f"<h3>{_esc(title)}</h3><div class=\"pair\">"
                f"{_figure(before, captions.get(before, ''), 'Before')}"
                f"{_figure(after, captions.get(after, ''), 'After')}</div>"
            )
        else:
            placed.add(name)
            label = stem[0].capitalize() if stem else None
            blocks.append(_figure(name, captions.get(name, ""), label))
    others = [name for name in media if name not in placed]
    has_pair = any('class="pair"' in block for block in blocks)
    out = f"<h2>{'Before and after' if has_pair else 'Evidence'}</h2>" + "".join(blocks) if blocks else ""
    if others:
        out += "<h3>Other images</h3>" + "".join(_figure(name, "") for name in others)
    return out


def _change_html(change: dict, worktree: str | None) -> str:
    rows = ["<h2>The change</h2>"]
    branch, base = change.get("branch"), change.get("base")
    if branch:
        rows.append(f"<p><code>{_esc(branch)}</code> → <code>{_esc(base or '(unknown target)')}</code></p>")
    else:
        rows.append('<p class="note">The item records no branch.</p>')
    if worktree:
        rows.append(f"<p>Worktree <code>{_esc(worktree)}</code></p>")
    if change.get("problem"):
        rows.append(f'<p class="note">{_esc(change["problem"])}</p>')
        return "".join(rows)
    commits, files = change.get("commits") or [], change.get("files") or []
    rows.append(f"<h3>Commits ({len(commits)})</h3><ul>")
    rows.extend(
        f'<li><code>{_esc(c["short"])}</code> {_esc(c["subject"])} <span class="when">{_esc(c["date"])}</span></li>'
        for c in commits
    )
    rows.append("</ul>")
    rows.append(f"<h3>Files changed ({len(files)})</h3><ul>")
    for f in files:
        counts = "binary" if f["added"] == "-" else f"+{f['added']} \u2212{f['removed']}"
        rows.append(f'<li><code>{_esc(f["path"])}</code> <span class="num">{_esc(counts)}</span></li>')
    rows.append("</ul>")
    return "".join(rows)


def build_page(*, evidence: str, attached: list[str], change: dict | None, worktree: str | None) -> str:
    """The report's picture: the before and after images beside their captions, then the change. With
    no `change` the page leaves the branch, commits and files out: the inbox's change header shows them.
    Empty when there is nothing to show."""
    images = _evidence_html(evidence, attached)
    lists = _change_html(change, worktree) if change is not None else ""
    if not images and not lists:
        return ""
    return _PAGE_STYLE + '<div class="ana-report">' + images + lists + "</div>\n"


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
    summary: str | None = None,
) -> dict:
    """Inbox info-post body for one completed-work revision. `summary` is the recall panel
    (`build_summary`); without it, the work's intended outcome stands in."""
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

    return {
        "title": post_title(item_id, title),
        "summary": summary or summary_from_work(work),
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


def _settings(issues_dir: Path) -> dict:
    """The project's `.ana/settings.json`, or an empty dict when it is missing or not an object."""
    try:
        settings = json.loads((issues_dir.parent / "settings.json").read_text())
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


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
    by: str = "worker",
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
    settings = _settings(issues_dir)
    # A pull request holds the report when the project hands work in that way, or when one is named.
    review_mode = "pull-request" if pr_url else ana_items.effective_review_mode(settings.get("reviewMode"))
    attached = attached_names(attach)
    if review_mode == "issue":
        problems = report_problems(meta, body, work, attached)
        if problems:
            raise ana_items.ItemError(
                f"item {meta.get('id')}: the report is not ready to post:\n- " + "\n- ".join(problems)
            )
    ship_mode = ana_items.effective_ship_mode(settings.get("shipMode"), meta.get("shipMode"))
    parts = work_parts(work)
    summary = build_summary(
        project=project_name,
        item_id=meta["id"],
        summary=first_sentences(item_summary(body)) or first_sentences(summary_from_work(work)),
        changes=changelog(body),
        filed=filed_date(body),
        expected=expected_line(ship_mode, tiago_checks(body)),
        after_ship=parts.get("After ship", ""),
    )
    entry = build_completion_post(
        project=project_name,
        item_id=meta["id"],
        title=meta.get("title") or "",
        work_date=work_date,
        work=work,
        commit=commit,
        issue_path=path,
        pr_url=pr_url,
        summary=summary,
    )
    worktree = meta.get("worktree") or None
    repo = Path(worktree) if worktree and Path(worktree).is_dir() else root
    base = meta.get("baseBranch") or default_branch(repo)
    change = git_change(repo, meta.get("branch") or None, base, commit)
    # The change file and the inbox's change review are this project's own review; a pull request is
    # the change when the project hands work in that way.
    change_path = None
    if review_mode == "issue" and change["branch"] and not change["problem"]:
        import ana_changes
        change_path = ana_changes.path_for(issues_dir, path, meta)
        full = (_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}") or commit).strip()
        entry["change"] = ana_changes.change_field(
            {"repo": str(root), "branch": change["branch"], "base": change["base"], "head": full,
             "worktree": worktree or ""},
            project=project_name, item_meta=meta, item_body=body, change_path=change_path,
        )
    warnings: list[str] = []

    def post(with_change: bool) -> str:
        request = entry if with_change else {k: v for k, v in entry.items() if k != "change"}
        page_file, page_dir = html_file, None
        if page_file is None:
            page = build_page(
                evidence=parts.get("Evidence", ""), attached=attached,
                change=None if with_change and "change" in entry else change, worktree=worktree,
            )
            if page:
                page_dir = tempfile.TemporaryDirectory(prefix="ana-report-")
                page_file = Path(page_dir.name) / "report.html"
                page_file.write_text(page)
        try:
            return _run_inbox_post(inbox, root, request, script=script, attach=attach, embed=embed, html_file=page_file)
        finally:
            if page_dir is not None:
                page_dir.cleanup()

    try:
        entry_id = post(True)
    except ana_items.ItemError as err:
        if "change" not in entry or "change" not in err.message:
            raise
        # An inbox that refuses the change review still takes the report, with the lists on its page.
        warnings.append(f"the inbox refused the change review, so the report lists the change itself: {err.message}")
        head = entry.pop("change")["head"]
        entry_id = post(False)
    else:
        head = entry["change"]["head"] if "change" in entry else commit

    def stamp(m: dict) -> None:
        m[REPORT_INBOX_KEY] = entry_id
        m[REPORT_COMMIT_KEY] = commit

    ana_items.update(issues_dir, item_id, stamp)
    result = {"entry": entry_id, "commit": commit, "skipped": False, "title": entry["title"], "warnings": warnings}
    if change_path is not None:
        import ana_changes
        fresh_meta, fresh_body = ana_items.parse(path.read_text())
        written = ana_changes.record_report(
            issues_dir, path, fresh_meta, fresh_body, repo=root, change=change, head=head,
            entry_id=entry_id, attach=attach, by=by,
        )
        result["changeFile"] = str(written)
        withdrawn = ana_changes.withdraw_stale_question(issues_dir, item_id, commit, inbox=inbox, root=root, by=by)
        if withdrawn:
            result["withdrawn"] = withdrawn
    return result
