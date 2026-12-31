#!/usr/bin/env python3
"""Completed-work reports: shape helpers and idempotent inbox publication for the worker."""
from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

import ana_items

WORK_HEADING = re.compile(r"^## Work \(([^)\n]+)\)\s*$", re.MULTILINE)
SECTION = re.compile(r"^### ([^\n]+)\s*$", re.MULTILINE)

# Frontmatter keys that record the last completion post for this item's tested revision.
REPORT_INBOX_KEY = "reportInbox"
REPORT_COMMIT_KEY = "reportCommit"

# The engines whose sessions the inbox can sign a post with, and the variable each keeps its session in.
INBOX_SESSIONS = (
    ("claude", "CLAUDE_CODE_SESSION_ID"),
    ("codex", "CODEX_THREAD_ID"),
    ("cursor", "CURSOR_CONVERSATION_ID"),
)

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
# What the report shows open as its body: what was done, how it was checked and what is left open. The
# inbox folds the detail, which holds the whole Work (ana 0246).
DIGEST_PARTS = ("Before / after", "Tests", "Limitations")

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
_CHECK_EXPECTED = re.compile(r"·\s*Expected:\s*(.+?)\s*$")

# An image shows its first screen: the top of it, one screen tall at its width. A phone screenshot is
# 390 × 844, a desktop one 1280 × 800. The file name says which when it holds "phone" or "desktop",
# because a phone capture at 2× or 3× is as wide as a desktop one; otherwise an image under 900 px
# wide counts as a phone one (a 2× phone capture is 780 px wide).
PHONE_SCREEN = (390, 844)
DESKTOP_SCREEN = (1280, 800)
PHONE_WIDTH_LIMIT = 900
_PHONE_WORDS = frozenset({"phone", "mobile"})
_DESKTOP_WORDS = frozenset({"desktop", "laptop"})
CUT_EXT = frozenset({"png", "jpg", "jpeg", "webp"})
# Embedded first screens, as base64 text, stay under this so the page stays under the inbox's 2 MB.
EMBED_BUDGET = 1_200_000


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


def tiago_check_details(body: str) -> list[tuple[str, str]]:
    """(id, Expected text) for each Eval check marked `manual, for Tiago`: what he looks for."""
    out: list[tuple[str, str]] = []
    for line in _h2_section(body, "Eval").splitlines():
        match = _TIAGO_CHECK.match(line)
        if match:
            expected = _CHECK_EXPECTED.search(line)
            out.append((match.group(1), expected.group(1) if expected else ""))
    return out


def sentences(text: str) -> list[str]:
    """The text's sentences, with its line breaks folded."""
    return [s for s in _SENTENCE_END.split(" ".join((text or "").split())) if s]


def item_url(project: str, item_id: str) -> str:
    return f"{PANEL_ORIGIN}/#/issues/{project}/{item_id}"


def short_title(title: str, limit: int = TITLE_LIMIT) -> str:
    title = " ".join((title or "").split())
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return (cut or title[:limit]) + "…"


def post_title(item_id: str, title: str) -> str:
    """Opens with what happened, because a list row cuts a long title at its end."""
    return f"Work finished · {item_id} · {short_title(title)}"


def expected_line(ship_mode: str, checks: list[str]) -> str:
    """What the report asks of Tiago, by where the review will leave the item."""
    if ship_mode == "human" or checks:
        return "Once the reviewer passes it, approve it."
    return "Nothing: it ships when the reviewer passes it."


def build_summary(
    *,
    project: str,
    item_id: str,
    summary: str,
    changes: str,
    filed: str | None,
    expected: str,
    after_ship: str = "",
    checks: list[tuple[str, str]] | None = None,
) -> str:
    """The panel that shows without opening anything, short enough to take in at a glance: which item,
    what changed, what is his to do and the checks that are his."""
    filed_part = f" · filed {filed}" if filed else ""
    parts = [f"**Item {item_id}**{filed_part} · [open the item]({item_url(project, item_id)})"]
    if summary:
        parts.append(summary)
    if changes:
        parts.append("**What changed**\n\n" + "\n".join(f"- {line}" for line in sentences(changes)))
    yours = f"**Your part:** {expected}"
    if checks:
        yours += "\n\n" + "\n".join(f"- **{cid}:** {text}" if text else f"- **{cid}**" for cid, text in checks)
    parts.append(yours)
    if after_ship:
        parts.append(f"**After ship, check:**\n\n{after_ship}")
    return "\n\n".join(parts)


def build_digest(parts: dict[str, str]) -> str:
    """The report's body, open on the inbox page: DIGEST_PARTS, each under its heading. Empty when the
    Work has none of them."""
    return "\n\n".join(f"### {name}\n\n{parts[name]}" for name in DIGEST_PARTS if parts.get(name))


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
    bullet's text after the last name, without its leading colon. As in Markdown, a bullet ends at a
    blank line followed by text that is not indented."""
    bullets: list[str] = []
    in_bullet = previous_blank = False
    for line in (evidence or "").splitlines():
        if re.match(r"^\s*[-*]\s+", line):
            bullets.append(re.sub(r"^\s*[-*]\s+", "", line))
            in_bullet = True
        elif line.strip():
            if previous_blank and not line[0].isspace():
                in_bullet = False
            if in_bullet:
                bullets[-1] += " " + line.strip()
        previous_blank = not line.strip()
    entries: list[tuple[list[str], str]] = []
    for bullet in bullets:
        matches = list(_MEDIA_NAME.finditer(bullet))
        if not matches:
            continue
        caption = bullet[matches[-1].end():].lstrip(" ,;:—-").strip()
        entries.append(([m.group(1) for m in matches], caption))
    return entries


def attached_files(attach: list[str] | None) -> list[tuple[str, Path]]:
    """(artifact name, file) for each `--attach [NAME=]PATH`, named as the inbox names it."""
    out: list[tuple[str, Path]] = []
    for spec in attach or []:
        head, sep, tail = spec.partition("=")
        if sep and head and "/" not in head and re.fullmatch(r"[A-Za-z0-9._-]+", head):
            out.append((head, Path(tail)))
        else:
            out.append((Path(spec).name, Path(spec)))
    return out


def attached_names(attach: list[str] | None) -> list[str]:
    """The artifact names `--attach [NAME=]PATH` gives, as the inbox names them."""
    return [name for name, _path in attached_files(attach)]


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


def worktree_path(meta: dict, root: Path) -> Path | None:
    """The item's worktree as an absolute path. Items record it absolute or relative to the project folder."""
    worktree = (meta.get("worktree") or "").strip()
    return Path(os.path.abspath(root / Path(worktree).expanduser())) if worktree else None


def item_repo(meta: dict, root: Path) -> Path:
    """Where an item's branches are read: its worktree while that exists, else the project folder."""
    worktree = worktree_path(meta, root)
    return worktree if worktree is not None and worktree.is_dir() else root


def _has_commit(repo: Path, commit: str) -> bool:
    return bool(commit) and _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}") is not None


def change_repo(meta: dict, root: Path, commit: str) -> Path:
    """The repository that holds the tested commit, as a folder that outlives the item's worktree: the
    project folder, else the main checkout the worktree belongs to, else a repository directly inside
    the project folder (am-videos keeps its code in `repo/`). The project folder when none holds it."""
    if _has_commit(root, commit):
        return root
    worktree = worktree_path(meta, root)
    if worktree is not None and worktree.is_dir() and _has_commit(worktree, commit):
        # `git worktree list` names the main checkout first.
        first = (_git(worktree, "worktree", "list", "--porcelain") or "").partition("\n")[0]
        main = Path(first.removeprefix("worktree "))
        return main if first.startswith("worktree ") and main.is_dir() else worktree
    for git_dir in sorted(root.glob("*/.git")):
        if _has_commit(git_dir.parent, commit):
            return git_dir.parent
    return root


def keep_commit(repo: Path, item_id: str, commit: str) -> str | None:
    """Keep the tested commit, and with it the commit its branch began from, once the branch is rewritten
    or deleted: git removes a commit no ref reaches, and the report's diff goes with it. The ref is
    `refs/ana/reports/<item>/<commit>`, which a plain push does not send. Returns why it could not, or None."""
    full = (_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}") or "").strip()
    if full and _git(repo, "update-ref", f"refs/ana/reports/{item_id}/{full[:12]}", full) is not None:
        return None
    return f"the tested commit {commit[:7]} could not be kept in {repo}: its diff is lost if the branch is deleted unmerged"


def base_branch(repo: Path, named: str | None) -> str | None:
    """The branch a change is compared with: the item's `baseBranch`, or the default branch when it
    names none, or one that shipped and was deleted."""
    if named and _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{named}^{{commit}}") is not None:
        return named
    return default_branch(repo) or named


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
.ana-report h2 { font-size: 17px; font-weight: 650; margin: 4px 0 8px; }
.ana-report h3 { font-size: 15px; font-weight: 600; margin: 16px 0 8px; }
.ana-report .pair { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
.ana-report figure { margin: 0 0 16px; min-width: 0; }
.ana-report .pair figure { margin: 0; }
.ana-report a.shot { display: block; }
.ana-report img, .ana-report video { display: block; max-width: 100%; height: auto; border: 1px solid #e5e7eb; border-radius: 12px; }
.ana-report audio { width: 100%; }
.ana-report .label { font-size: 13px; font-weight: 600; color: #4b5563; margin-bottom: 6px; }
.ana-report figcaption { font-size: 14px; color: #6b7280; margin-top: 6px; }
.ana-report .more { display: block; font-size: 13px; color: #6b7280; margin-top: 2px; }
.ana-report code { font: 13px ui-monospace, SFMono-Regular, Menlo, monospace; overflow-wrap: anywhere; }
.ana-report details.fold { border: 1px solid #e5e7eb; border-radius: 10px; margin: 16px 0 0; }
.ana-report details.fold > summary { padding: 12px 14px; min-height: 44px; box-sizing: border-box; cursor: pointer; font-weight: 600; }
.ana-report details.fold > .inner { padding: 0 14px 12px; }
.ana-report ul { list-style: none; padding: 0; margin: 0; }
.ana-report ol.steps { margin: 0; padding-left: 22px; }
.ana-report ol.steps li { border: 0; padding: 4px 0; }
.ana-report li { padding: 6px 0; border-bottom: 1px solid #e5e7eb; }
.ana-report li:last-child { border-bottom: 0; }
.ana-report .num, .ana-report .when { color: #6b7280; font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.ana-report .note { color: #6b7280; }
@media (max-width: 560px) { .ana-report .pair { grid-template-columns: 1fr; } }
@media (prefers-color-scheme: dark) {
  .ana-report { color: #e5e7eb; }
  .ana-report .label { color: #c3c8cf; }
  .ana-report figcaption, .ana-report .num, .ana-report .when, .ana-report .note, .ana-report .more { color: #9ca3af; }
  .ana-report img, .ana-report video { border-color: #2a2f37; }
  .ana-report li, .ana-report details.fold { border-color: #2a2f37; }
}
</style>
"""


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _image_tool() -> str | None:
    """ImageMagick's `magick`, which cuts an image's first screen; None when it is missing or
    `ANA_REPORT_NO_CUT` is set (the images then show whole from their `artifact:` sources)."""
    if os.environ.get("ANA_REPORT_NO_CUT"):
        return None
    return shutil.which("magick")


def screen_height(width: int, name: str = "") -> int:
    """One screen's height at this width: a phone's when the name says phone, a desktop's when it says
    desktop, else a phone's under PHONE_WIDTH_LIMIT and a desktop's from there up."""
    words = set(re.split(r"[^a-z0-9]+", name.lower()))
    if words & _PHONE_WORDS:
        phone = True
    elif words & _DESKTOP_WORDS:
        phone = False
    else:
        phone = width < PHONE_WIDTH_LIMIT
    w, h = PHONE_SCREEN if phone else DESKTOP_SCREEN
    return round(width * h / w)


def first_screen(path: Path | None, name: str = "") -> tuple[bytes, bool] | None:
    """The top of the image, one screen tall at its width, as a JPEG, and whether anything was cut
    off below it. `name` is the attached name, which can say phone or desktop. None when the image
    can't be cut: no ImageMagick, another format, or a bad file."""
    tool = _image_tool()
    if tool is None or path is None or path.suffix.lower().lstrip(".") not in CUT_EXT or not path.is_file():
        return None
    try:
        size = subprocess.run(
            [tool, "identify", "-format", "%w %h", f"{path}[0]"], capture_output=True, text=True, timeout=30,
        )
        width, height = (int(n) for n in size.stdout.split()[:2])
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if size.returncode != 0 or width <= 0 or height <= 0:
        return None
    tall = min(height, screen_height(width, name or path.name))
    try:
        out = subprocess.run(
            [tool, f"{path}[0]", "-crop", f"{width}x{tall}+0+0", "+repage", "-background", "white",
             "-flatten", "-strip", "-resize", "960x>", "-quality", "82", "jpg:-"],
            capture_output=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0 or not out.stdout:
        return None
    return out.stdout, height > tall


class _Shots:
    """Places media on the page. An image shows its first screen embedded in the page, which a browser
    that refuses the frame's own requests still draws, until the embedded images reach EMBED_BUDGET;
    a tap opens the whole image."""

    def __init__(self, paths: dict[str, Path]):
        self.paths = paths
        self.left = EMBED_BUDGET

    def media(self, name: str, caption: str) -> tuple[str, bool]:
        """The element for one file and whether it shows only its first screen."""
        kind = media_kind(name)
        ref = _esc(f"artifact:{name}")
        if kind == "video":
            return f'<video src="{ref}" controls playsinline preload="metadata"></video>', False
        if kind == "audio":
            return f'<audio src="{ref}" controls preload="metadata"></audio>', False
        alt = _esc(caption or name)
        link = f'<a class="shot" href="{ref}" target="_blank" rel="noopener">'
        cut = first_screen(self.paths.get(name), name)
        if cut is not None:
            data = base64.b64encode(cut[0]).decode("ascii")
            if len(data) <= self.left:
                self.left -= len(data)
                return f'{link}<img src="data:image/jpeg;base64,{data}" alt="{alt}"></a>', cut[1]
        # Not lazy: the frame measures its height once the page has loaded, and a lazy image has none yet.
        return f'{link}<img src="{ref}" alt="{alt}"></a>', False

    def figure(self, name: str, caption: str, label: str | None = None) -> str:
        head = f'<div class="label">{_esc(label)}</div>' if label else ""
        text = f" {_esc(caption)}" if caption else ""
        element, cut = self.media(name, caption)
        more = '<span class="more">First screen. Tap it to see the whole image.</span>' if cut else ""
        return f"<figure>{head}{element}<figcaption><code>{_esc(name)}</code>{text}{more}</figcaption></figure>"


def _pair_stem(name: str) -> tuple[str, str] | None:
    """(`before` or `after`, the rest of the name) for a before-/after- file."""
    match = re.match(r"^(before|after)-(.+)$", name, re.IGNORECASE)
    return (match.group(1).lower(), match.group(2)) if match else None


def _fold(summary: str, inner: str) -> str:
    return f'<details class="fold"><summary>{summary}</summary><div class="inner">{inner}</div></details>'


def _evidence_html(evidence: str, attached: list[str], paths: dict[str, Path] | None = None) -> str:
    media = [name for name in attached if media_kind(name)]
    if not media:
        return ""
    shots = _Shots(paths or {})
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
                f"{shots.figure(before, captions.get(before, ''), 'Before')}"
                f"{shots.figure(after, captions.get(after, ''), 'After')}</div>"
            )
        else:
            placed.add(name)
            label = stem[0].capitalize() if stem else None
            blocks.append(shots.figure(name, captions.get(name, ""), label))
    others = [name for name in media if name not in placed]
    has_pair = any('class="pair"' in block for block in blocks)
    out = f"<h2>{'Before and after' if has_pair else 'Evidence'}</h2>" + "".join(blocks) if blocks else ""
    for kind, word in (("audio", "Sound"), ("video", "Video")):
        # A sound or a clip is evidence that says nothing until it is played, so it is never folded.
        files = [name for name in others if media_kind(name) == kind]
        if files:
            head = word if len(files) == 1 else f"{word}s ({len(files)})"
            out += f"<h2>{head}</h2>" + "".join(shots.figure(name, "") for name in files)
    images = [name for name in others if media_kind(name) == "image"]
    if images:
        label = "Other images" if any(media_kind(name) == "image" for name in placed) else "Images"
        out += _fold(f"{label} ({len(images)})", "".join(shots.figure(name, "") for name in images))
    return out


def _inline(text: str) -> str:
    """Escaped text with `code` spans kept."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", _esc(text))


def _after_ship_html(steps: str) -> str:
    """The Work's After ship steps, folded: Tiago checks them once the change is live, not to review it.

    Only the numbered list is kept. A blank line between steps is skipped. An indented wrap belongs
    to the last step. A later unindented line, such as the branch and commit, ends the list: the
    worker template puts that line after `### After ship`.
    """
    items: list[str] = []
    for line in (steps or "").splitlines():
        numbered = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if numbered:
            items.append(numbered.group(1).strip())
            continue
        if not items or not line.strip():
            continue
        if line[:1] in (" ", "\t"):
            items[-1] += " " + line.strip()
            continue
        break
    if not items:
        return ""
    rows = "".join(f"<li>{_inline(item)}</li>" for item in items)
    return _fold(f"After ship, check ({len(items)})", f'<ol class="steps">{rows}</ol>')


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _change_html(change: dict, worktree: str | None) -> str:
    rows: list[str] = []
    branch, base = change.get("branch"), change.get("base")
    if branch:
        rows.append(f"<p><code>{_esc(branch)}</code> → <code>{_esc(base or '(unknown target)')}</code></p>")
    else:
        rows.append('<p class="note">The item records no branch.</p>')
    if worktree:
        rows.append(f"<p>Worktree <code>{_esc(worktree)}</code></p>")
    if change.get("problem"):
        rows.append(f'<p class="note">{_esc(change["problem"])}</p>')
        return _fold("The change · the commits and files can't be listed", "".join(rows))
    commits, files = change.get("commits") or [], change.get("files") or []
    rows.append(f"<h3>Commits ({len(commits)})</h3><ul>")
    rows.extend(
        f'<li><code>{_esc(c["short"])}</code> {_esc(c["subject"])} <span class="when">{_esc(c["date"])}</span></li>'
        for c in commits
    )
    rows.append("</ul>")
    rows.append(f"<h3>Files changed ({len(files)})</h3><ul>")
    added = removed = 0
    for f in files:
        if f["added"] == "-":
            counts = "binary"
        else:
            counts = f"+{f['added']} \u2212{f['removed']}"
            added += int(f["added"] or 0)
            removed += int(f["removed"] or 0)
        rows.append(f'<li><code>{_esc(f["path"])}</code> <span class="num">{_esc(counts)}</span></li>')
    rows.append("</ul>")
    line = f"The change · {_count(len(commits), 'commit')} · {_count(len(files), 'file')} · +{added} \u2212{removed}"
    return _fold(_esc(line), "".join(rows))


def build_page(
    *, evidence: str, attached: list[str], change: dict | None, worktree: str | None,
    paths: dict[str, Path] | None = None, after_ship: str = "",
) -> str:
    """The report's picture: it opens with the before and after images, each its first screen beside
    its caption, then every sound and video, and folds the rest (other images, the After ship steps, the
    change) under one line each. `paths` maps an attached name to its file, so its first screen can be
    cut and embedded. With no `change` the page leaves the branch, commits and files out: the inbox's change header
    shows them. Empty when there is nothing to show."""
    images = _evidence_html(evidence, attached, paths)
    steps = _after_ship_html(after_ship)
    lists = _change_html(change, worktree) if change is not None else ""
    if not images and not steps and not lists:
        return ""
    return _PAGE_STYLE + '<div class="ana-report">' + images + steps + lists + "</div>\n"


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

    post = {
        "title": post_title(item_id, title),
        "summary": summary or summary_from_work(work),
        "detail": "\n".join(detail_parts).strip() + "\n",
        "priority": "low",
        "source": source,
    }
    digest = build_digest(work_parts(work))
    if digest:
        post["digest"] = digest
    return post


def signature(environ: Mapping[str, str]) -> list[str]:
    """The `inbox post` words that say who is posting. A run the daemon started is the autopilot. A chat is
    its own session, so the post opens it and a follow-up reaches it. Anything else signs as this command:
    it is not the autopilot, and a session nobody is chatting in must not be named, or a follow-up wakes it."""
    if environ.get("ANA_RUN_DIR"):
        return ["--script", "autopilot"]
    if environ.get("CLAUDE_CODE_SESSION_ATTENDED") != "0":
        for engine, variable in INBOX_SESSIONS:
            if environ.get(variable):
                return ["--engine", engine, "--session-id", environ[variable]]
    return ["--script", "ana"]


def _run_inbox_post(
    inbox: list[str],
    root: Path,
    entry: dict,
    *,
    attach: list[str] | None = None,
    embed: list[str] | None = None,
    html_file: Path | None = None,
) -> str:
    """Post one entry; return the entry id or raise ana_items.ItemError."""
    cmd = [*inbox, "post", *signature(os.environ), "--cwd", str(root)]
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
        summary=first_sentences(item_summary(body), 1) or first_sentences(summary_from_work(work), 1),
        changes=changelog(body),
        filed=filed_date(body),
        expected=expected_line(ship_mode, tiago_checks(body)),
        checks=tiago_check_details(body),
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
    worktree = str(worktree_path(meta, root) or "") or None
    repo = change_repo(meta, root, commit)
    base = base_branch(repo, meta.get("baseBranch"))
    change = git_change(repo, meta.get("branch") or None, base, commit)
    # The change file and the inbox's change review are this project's own review; a pull request is
    # the change when the project hands work in that way.
    change_path = None
    if review_mode == "issue" and change["branch"] and not change["problem"]:
        import ana_changes
        change_path = ana_changes.path_for(issues_dir, path, meta)
        full = (_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}") or commit).strip()
        entry["change"] = ana_changes.change_field(
            {"repo": str(repo), "branch": change["branch"], "base": change["base"], "head": full,
             "worktree": worktree or ""},
            project=project_name, item_meta=meta, item_body=body, change_path=change_path,
        )
    warnings: list[str] = []
    if change["branch"] and not change["problem"]:
        lost = keep_commit(repo, meta["id"], commit)
        if lost:
            warnings.append(lost)

    def post(with_change: bool) -> str:
        request = entry if with_change else {k: v for k, v in entry.items() if k != "change"}
        page_file, page_dir = html_file, None
        if page_file is None:
            page = build_page(
                evidence=parts.get("Evidence", ""), attached=attached,
                change=None if with_change and "change" in entry else change, worktree=worktree,
                paths=dict(attached_files(attach)), after_ship=parts.get("After ship", ""),
            )
            if page:
                page_dir = tempfile.TemporaryDirectory(prefix="ana-report-")
                page_file = Path(page_dir.name) / "report.html"
                page_file.write_text(page)
        try:
            return _run_inbox_post(inbox, root, request, attach=attach, embed=embed, html_file=page_file)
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
            issues_dir, path, fresh_meta, fresh_body, repo=repo, change=change, head=head,
            entry_id=entry_id, attach=attach, by=by,
        )
        result["changeFile"] = str(written)
        withdrawn = ana_changes.withdraw_stale_question(issues_dir, item_id, commit, inbox=inbox, root=root, by=by)
        if withdrawn:
            result["withdrawn"] = withdrawn
    return result
