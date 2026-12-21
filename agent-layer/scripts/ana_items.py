#!/usr/bin/env python3
"""Read and write .ana/issues item files: flat YAML frontmatter plus a markdown body."""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

# An open item is in backlog (waiting for prioritization), ready (its assignee's turn: an agent, `human` for
# Tiago, none for the worker) or in-progress (its assignee is on it), or is a split parent; a closed one is
# done, in closed/, with `closedAs` saying how.
STATES = ("backlog", "ready", "in-progress", "split", "done")
# The states before 0052. Only the migration reads them (`migrate_states`, run by apply-ana-project):
# anywhere else an item in one is invalid, with a message that says to run the migration.
OLD_STATES = ("proposed", "review", "blocked", "deferred")
CLOSED_AS = ("completed", "discarded", "deferred")
TYPES = ("bug", "enhancement", "feature", "task", "epic")
PRIORITIES = ("0", "1", "2", "3", "4")
SIZES = ("1", "2", "3", "5", "8", "13")
# Frontmatter keys in the order they are written. Unknown keys are kept after these.
KEY_ORDER = ("id", "title", "state", "type", "severity", "tags", "priority", "size", "milestone", "permission")
FILE_RE = re.compile(r"^(?:(closed|deferred)-)?(\d{4})-[a-z0-9][a-z0-9-]*\.md$")
FILE_PREFIX_RE = re.compile(r"^(?:closed|deferred)-")
# Closed items live in this subfolder of the issues folder, under their open name.
CLOSED_DIR = "closed"
GENERATED_START = "<!-- ana:index:start -->"
GENERATED_END = "<!-- ana:index:end -->"


class ItemError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        # One pass undoes both escapes `_quote` writes (`\\` and `\"`); server/src/files.ts unquotes the same way.
        return re.sub(r'\\(["\\])', r"\1", inner) if value[0] == '"' else inner.replace("''", "'")
    return value


def _quote(value: str) -> str:
    # Digit-only values (ids like 0105) are quoted so YAML readers keep them as text.
    if value == "" or value != value.strip() or value.isdigit() or re.search(r"[:#\[\]{}&*!|>'\"%@`,]", value) or value[0] in "-?":
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def parse(text: str) -> tuple[dict[str, str], str]:
    """Split text into (frontmatter, body). Only flat `key: value` lines are supported."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ItemError("frontmatter has no closing ---")
    meta: dict[str, str] = {}
    for number, line in enumerate(text[4:end].splitlines(), start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", key):
            raise ItemError(f"frontmatter line {number} is not `key: value`")
        meta[key] = _unquote(value.strip())
    return meta, text[end + 5:]


def dump(meta: dict[str, str], body: str) -> str:
    keys = [k for k in KEY_ORDER if k in meta] + [k for k in meta if k not in KEY_ORDER]
    lines = [f"{k}: {_quote(str(meta[k]))}" for k in keys]
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def tag_list(value: str | None) -> list[str]:
    """Comma-separated tags. Trim, drop empties, keep the first of a duplicate, keep the text as written."""
    found: list[str] = []
    seen: set[str] = set()
    for piece in (value or "").split(","):
        tag = piece.strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        found.append(tag)
    return found


def labels_catalog(settings: dict) -> tuple[dict[str, str] | None, list[tuple[str, str]]]:
    """Validate an optional `labels` map (`tag -> description`) in `.ana/settings.json`.

    Returns `(catalog, problems)`. `catalog` is None when `labels` is absent or malformed.
    """
    if "labels" not in settings:
        return None, []
    raw = settings["labels"]
    if not isinstance(raw, dict):
        return None, [("labels", "labels is not an object")]
    problems: list[tuple[str, str]] = []
    catalog: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip() or key != key.strip() or "," in key:
            ref = f"labels.{key}" if isinstance(key, str) and key.strip() else "labels"
            problems.append((ref, f"label name {key!r} must be non-empty, trimmed, and contain no commas"))
            continue
        if not isinstance(value, str) or not value.strip():
            problems.append((f"labels.{key}", f"label {key!r} description must be a non-empty string"))
            continue
        catalog[key] = value
    if problems:
        return None, problems
    return catalog, []


def unknown_tag_warnings(
    meta: dict[str, str],
    catalog: dict[str, str] | None,
    *,
    ref: str | None = None,
) -> list[dict[str, str]]:
    """Return validation warnings for any tag on `meta` that is outside `catalog`."""
    if catalog is None:
        return []
    issue_id = meta.get("id") or ref or "?"
    target_ref = ref or issue_id
    return [
        {
            "area": "issues",
            "ref": target_ref,
            "message": f"issue {issue_id} has unknown tag {tag!r} (not in settings.labels)",
        }
        for tag in tag_list(meta.get("tags"))
        if tag not in catalog
    ]


def effective_ship_mode(project_mode: str | None, item_mode: str | None) -> str:
    """`ship` only when the project says ship and the item does not require a human.

    Reads `shipMode` (project settings and optional per-item override). A missing mode, an unknown
    value, or an item that says `ship` under a human project is `human`: an item can pull Tiago in,
    and cannot skip him when the project requires him.
    """
    if (project_mode or "").strip() != "ship":
        return "human"
    if (item_mode or "").strip() == "human":
        return "human"
    return "ship"


REVIEW_MODES = ("issue", "pull-request")


def effective_review_mode(project_mode: object) -> str:
    """How the worker hands work to the reviewer: `pull-request` only when the project says exactly that.

    Reads `reviewMode` in `.ana/settings.json`. A missing key, an unknown value, or a value of the
    wrong type is `issue`, so a project is never moved to pull requests by accident, and a GitHub
    remote alone never means one.
    """
    if isinstance(project_mode, str) and project_mode.strip() == "pull-request":
        return "pull-request"
    return "issue"


def review_mode_problem(project_mode: object) -> str | None:
    """Why a project's `reviewMode` is not one of the accepted values; None when it is, or is missing."""
    if project_mode is None:
        return None
    if isinstance(project_mode, str) and project_mode.strip() in REVIEW_MODES:
        return None
    return f"reviewMode {project_mode!r} is not one of {', '.join(REVIEW_MODES)}; treated as issue"


APPROVAL_VALUES = frozenset({"ship", "human"})


def migrate_approval_review_mode_settings(settings: dict) -> dict:
    """Rewrite approval `reviewMode` to `shipMode` in a settings dict; leave handoff `reviewMode` alone.

    When `reviewMode` holds `ship` or `human` (the old approval key), move it to `shipMode` and drop
    `reviewMode` so the project does not silently gain issue/PR semantics. When `reviewMode` is
    already `issue` or `pull-request`, or `shipMode` is already set, leave both keys as they are
    (except: if both approval-shaped `reviewMode` and `shipMode` exist, drop the old key).
    Does not invent either key. Returns a new dict; the input is not mutated.
    """
    out = dict(settings)
    old = out.get("reviewMode")
    if "shipMode" in out:
        if isinstance(old, str) and old.strip() in APPROVAL_VALUES:
            del out["reviewMode"]
        return out
    if isinstance(old, str) and old.strip() in APPROVAL_VALUES:
        out["shipMode"] = old.strip()
        del out["reviewMode"]
    return out


def migrate_item_ship_mode(meta: dict[str, str]) -> dict[str, str]:
    """Rewrite a per-item approval `reviewMode` override to `shipMode`.

    Only when the value is `ship` or `human` (with surrounding space ignored). Leaves
    `issue` / `pull-request` alone so a future item-level reviewMode is not stolen. Returns a
    new dict; the input is not mutated.
    """
    out = dict(meta)
    if "shipMode" in out:
        old = out.get("reviewMode")
        if old is not None and old.strip() in APPROVAL_VALUES:
            del out["reviewMode"]
        return out
    old = out.get("reviewMode")
    if old is not None and old.strip() in APPROVAL_VALUES:
        out["shipMode"] = old.strip()
        del out["reviewMode"]
    return out


_OPTIONAL_ENUMS = (
    ("type", TYPES, False),
    ("priority", PRIORITIES, True),
    ("size", SIZES, True),
)


def _optional_enum_problem(key: str, value: object, allowed: tuple[str, ...], allow_int: bool) -> str | None:
    if isinstance(value, bool):
        return f"{key} {value!r} is not one of {', '.join(allowed)}"
    text = str(value) if allow_int and isinstance(value, int) else value
    if not isinstance(text, str):
        return f"{key} {value!r} is not one of {', '.join(allowed)}"
    if not text.strip():
        return f"{key} must not be blank (one of {', '.join(allowed)})"
    if text not in allowed:
        return f"{key} {value!r} is not one of {', '.join(allowed)}"
    return None


def priority_sort_key(meta: dict[str, str]) -> tuple[int, int]:
    """Sort lower numeric priority first, and unset (or non-numeric) priority last."""
    raw = meta.get("priority")
    text = str(raw).strip() if raw is not None else ""
    if text.isascii() and text.isdigit():
        return (0, int(text))
    return (1, 0)


def invalid_reason(meta: dict[str, str], old_ok: bool = False) -> str | None:
    """Why the frontmatter is not a valid item, or None. With `old_ok` (the migration only) a state from
    before 0052 is accepted."""
    for key in ("id", "title", "state"):
        if not meta.get(key):
            return f"missing {key}"
    if not re.fullmatch(r"\d{4}", meta["id"]):
        return "id is not four digits"
    if meta["state"] in OLD_STATES and not old_ok:
        return (f"state {meta['state']!r} is from before the ready + assignee model; "
                "run update-ana-projects --apply to migrate it")
    if meta["state"] not in STATES + (OLD_STATES if old_ok else ()):
        return f"state {meta['state']!r} is not one of {', '.join(STATES)}"
    if "blockedBy" in meta:
        value = meta["blockedBy"]
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            return "blockedBy is not one line"
    if "humanReason" in meta:
        value = meta["humanReason"]
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            return "humanReason is not one line"
    for key, allowed, allow_int in _OPTIONAL_ENUMS:
        if key in meta:
            if old_ok and key == "priority":
                raw = meta[key]
                if not isinstance(raw, bool):
                    continue  # any legacy value: the priority migration rewrites it
            problem = _optional_enum_problem(key, meta[key], allowed, allow_int)
            if problem:
                return problem
    return None


def read(path: Path, old_ok: bool = False) -> dict[str, str]:
    meta, _ = parse(path.read_text())
    reason = invalid_reason(meta, old_ok)
    if reason:
        raise ItemError(f"{path.name}: {reason}")
    return meta


def item_paths(issues_dir: Path) -> list[Path]:
    """Every item file: open and deferred ones in the folder, closed ones in `closed/`, and any older
    `closed-` file still in the folder."""
    paths = [*issues_dir.glob("*.md"), *(issues_dir / CLOSED_DIR).glob("*.md")]
    return sorted(p for p in paths if FILE_RE.match(p.name))


def items(issues_dir: Path, old_ok: bool = False) -> list[tuple[Path, dict[str, str]]]:
    return [(path, read(path, old_ok)) for path in item_paths(issues_dir)]


def id_list(value: str | None) -> list[str]:
    """The ids a reference field names, whether comma-separated or a JSON array (`["0207", "0211"]`)."""
    raw = (value or "").strip()
    if not raw:
        return []
    if raw.startswith("[") and raw.endswith("]"):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, list):
            return [str(item).strip() for item in data if str(item).strip()]
    return [part.strip().strip("\"'") for part in raw.split(",") if part.strip().strip("\"'")]


def parse_dependency_reasons(value: str | None) -> tuple[dict[str, str], list[str]]:
    """Read optional dependency reasons and return any malformed pieces for validation."""
    reasons: dict[str, str] = {}
    malformed: list[str] = []
    if value:
        for piece in value.split("; "):
            match = re.fullmatch(r"([0-9]{4}): (.+)", piece.strip())
            if match:
                dep, reason = match.groups()
                reasons[dep] = reason.strip()
            else:
                malformed.append(piece)
    return reasons, malformed


def unshipped_dependencies(meta: dict[str, str], by_id: dict[str, dict[str, str]], *,
                           past_review: bool = False) -> list[tuple[str, str]]:
    """The items named in `dependsOn` that are not complete yet, each with why: `open` (not shipped yet;
    when `past_review` is False), `unreviewed` (open and not yet `reviewVerdict: pass`; when `past_review`
    is True), `missing` (no such item), or how it closed when that was not as completed (it never will).
    `by_id` holds every item, closed ones included."""
    held = []
    for dep in id_list(meta.get("dependsOn")):
        other = by_id.get(dep)
        if other is None:
            held.append((dep, "missing"))
        elif other.get("state") == "done":
            if (other.get("closedAs") or "completed") != "completed":
                held.append((dep, other["closedAs"]))
        elif past_review:
            if other.get("reviewVerdict") != "pass":
                held.append((dep, "unreviewed"))
        else:
            held.append((dep, "open"))
    return held


def dependency_reason(item: str, held: list[tuple[str, str]]) -> str:
    """One line for the log or a problem list: what an item waits on, and what will never ship."""
    waits = [dep for dep, why in held if why == "open"]
    unreviewed = [dep for dep, why in held if why == "unreviewed"]
    never = [f"{dep} ({'has no file' if why == 'missing' else 'closed as ' + why})"
             for dep, why in held if why not in ("open", "unreviewed")]
    parts = []
    if waits:
        parts.append(f"{item} waits on {', '.join(waits)}")
    if unreviewed:
        parts.append(f"{item} waits on {', '.join(unreviewed)} (not yet past review)")
    if never:
        parts.append(f"{item} depends on {', '.join(never)}, which will not ship")
    return "; ".join(parts)


def readable_items(issues_dir: Path, old_ok: bool = False) -> tuple[list[tuple[Path, dict[str, str]]], list[tuple[Path, str]]]:
    """Like `items`, but one file that cannot be read does not stop the rest: it is returned with the
    reason in the second list. The daemon routes the readable ones and reports the others."""
    good: list[tuple[Path, dict[str, str]]] = []
    bad: list[tuple[Path, str]] = []
    for path in item_paths(issues_dir):
        try:
            good.append((path, read(path, old_ok)))
        except ItemError as err:
            bad.append((path, err.message))
        except (OSError, UnicodeDecodeError) as err:
            bad.append((path, f"{path.name}: {err}"))
    return good, bad


def _link(path: Path) -> str:
    """The item's path as index.md links it."""
    return f"{CLOSED_DIR}/{path.name}" if path.parent.name == CLOSED_DIR else path.name


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _state_cell(meta: dict[str, str]) -> str:
    """`done` names how it closed when that is not the default."""
    closed_as = meta.get("closedAs")
    if meta["state"] == "done" and closed_as and closed_as != "completed":
        return f"done ({_cell(closed_as)})"
    return meta["state"]


def _runs_cell(meta: dict[str, str], by_id: dict[str, dict[str, str]]) -> str:
    reasons, _ = parse_dependency_reasons(meta.get("dependsWhy"))
    waits = []
    for dep, status in unshipped_dependencies(meta, by_id, past_review=True):
        if status == "unreviewed":
            suffix = f": {reasons[dep]}" if dep in reasons else ""
            waits.append(f"waits for {dep}{suffix}")
        elif status == "missing":
            waits.append(f"{dep} has no file")
        else:
            waits.append(f"{dep} will not ship (closed as {status})")
    blocked = (meta.get("blockedBy") or "").strip()
    if blocked:
        waits.append(f"waits on: {blocked}")
    return _cell("; ".join(waits)) if waits else "alongside"


def index_tables(entries: list[tuple[Path, dict[str, str]]]) -> str:
    by_id = {meta["id"]: meta for _, meta in entries}
    groups = (("Open", False), ("Closed", True))
    out = []
    for heading, closed in groups:
        rows = [(p, m) for p, m in entries if (m["state"] == "done") == closed]
        rows.sort(key=lambda pm: pm[1]["id"], reverse=True)
        out.append(f"## {heading}\n")
        runs_heading = "" if closed else " Runs |"
        out.append(f"| # | Title | State |{runs_heading} Assignee | Severity | Tags |")
        out.append("|" + "---|" * (6 if closed else 7))
        for path, meta in rows:
            tags = ", ".join(tag_list(meta.get("tags")))
            runs = "" if closed else f" {_runs_cell(meta, by_id)} |"
            out.append(
                f"| [{meta['id']}]({_link(path)}) | {_cell(meta['title'])} "
                f"| {_state_cell(meta)} |{runs} {_cell(meta.get('assignee', ''))} | {_cell(meta.get('severity', ''))} "
                f"| {_cell(tags)} |"
            )
        out.append("")
    return "\n".join(out)


def render_index(existing: str, entries: list[tuple[Path, dict[str, str]]]) -> str:
    """Replace only the generated block. Hand-written text around it is kept."""
    block = f"{GENERATED_START}\n{index_tables(entries)}{GENERATED_END}\n"
    start = existing.find(GENERATED_START)
    end = existing.find(GENERATED_END)
    if start == -1 or end == -1:
        head = existing.rstrip("\n") + "\n\n" if existing.strip() else "# Issues\n\n"
        return head + block
    return existing[:start] + block + existing[end + len(GENERATED_END):].lstrip("\n")


def write_index(issues_dir: Path) -> Path:
    index = issues_dir / "index.md"
    existing = index.read_text() if index.is_file() else ""
    index.write_text(render_index(existing, items(issues_dir)))
    return index


def duplicate_ids(issues_dir: Path) -> dict[str, list[str]]:
    """Ids two or more item files share (closed and deferred files included)."""
    by_id: dict[str, list[str]] = {}
    for path in item_paths(issues_dir):
        by_id.setdefault(FILE_RE.match(path.name).group(2), []).append(_link(path))
    return {i: names for i, names in by_id.items() if len(names) > 1}


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@contextmanager
def _locked(issues_dir: Path):
    """The issues folder's lock: one writer at a time, across sessions and runs."""
    import fcntl

    issues_dir.mkdir(parents=True, exist_ok=True)
    with (issues_dir / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def new_item(
    issues_dir: Path,
    slug: str,
    title: str,
    state: str = "backlog",
    severity: str | None = None,
    parent: str | None = None,
    assignee: str | None = None,
    item_type: str | None = None,
    priority: str | int | None = None,
    size: str | int | None = None,
    eval_shape: bool = False,
    stamp: dict[str, str] | None = None,
    found_via: str | None = None,
    milestone: str | None = None,
) -> Path:
    """Create the next item file and return its path. Two sessions filing at once took the same number when
    each picked max + 1 and wrote the file later; here the number is picked and the file created under one
    lock, so the next caller sees it.

    With `parent`, the new item is a part of that open item, which becomes `split` (if it is not already):
    it keeps the why and waits for its parts, and nobody holds it any more.

    With `eval_shape`, the body is the empty requirement and eval skeleton (`NEW_SHAPE_BODY`) instead of a
    bare summary line.

    `stamp` adds frontmatter keys naming where the item was born, and `found_via` a `**Found via:**` line
    under the Summary (ana 0119; `ana_origin` composes both).

    `milestone` names the roadmap milestone the item serves, or `maintenance`; a part with none inherits its
    parent's (ana 0122). Whether the milestone exists is a validation warning (`ana_roadmap`), never checked here."""
    if not SLUG_RE.match(slug):
        raise ItemError(f"slug {slug!r} must be lowercase letters, digits and dashes")
    if state not in STATES or state == "done":
        raise ItemError(f"state {state!r} is not one of {', '.join(s for s in STATES if s != 'done')}")
    meta = {"id": "0000", "title": title, "state": state}
    if severity:
        meta["severity"] = severity
    if item_type is not None:
        meta["type"] = item_type
    if priority is not None:
        if isinstance(priority, bool):
            raise ItemError(f"priority {priority!r} is not one of {', '.join(PRIORITIES)}")
        meta["priority"] = str(priority)
    if size is not None:
        if isinstance(size, bool):
            raise ItemError(f"size {size!r} is not one of {', '.join(SIZES)}")
        meta["size"] = str(size)
    if assignee:
        meta["assignee"] = assignee
    if milestone:
        meta["milestone"] = milestone
    meta.update(stamp or {})
    reason = invalid_reason(meta)
    if reason:
        raise ItemError(reason)
    with _locked(issues_dir):
        if parent:
            parent_path = find(issues_dir, parent)
            parent_meta, parent_body = parse(parent_path.read_text())
            if parent_meta.get("state") == "done":
                raise ItemError(f"item {parent_meta.get('id')} is {parent_meta.get('state')}; a part needs an open parent")
            meta["parent"] = parent_meta["id"]
            if not milestone and parent_meta.get("milestone"):
                meta["milestone"] = parent_meta["milestone"]
        taken = [int(FILE_RE.match(p.name).group(2)) for p in item_paths(issues_dir)]
        meta["id"] = f"{max(taken, default=0) + 1:04d}"
        path = issues_dir / f"{meta['id']}-{slug}.md"
        body = NEW_SHAPE_BODY if eval_shape else "**Summary:** \n"
        if found_via:
            body = body.replace("**Summary:** \n", f"**Summary:** \n\n**Found via:** {found_via}\n", 1)
        path.write_text(dump(meta, f"\n# {meta['id']} — {title}\n\n" + body))
        if parent and parent_meta["state"] != "split":
            parent_meta.update(state="split")
            for key in ("assignee", "takenBy"):
                parent_meta.pop(key, None)
            parent_path.write_text(dump(parent_meta, parent_body))
    return path


def close_item(issues_dir: Path, item_id: str, closed_as: str = "completed") -> Path:
    """Close an item: `state: done`, `closedAs` (completed, discarded or deferred), and the move into
    `closed/`. Returns the new path."""
    if closed_as not in CLOSED_AS:
        raise ItemError(f"closed as {closed_as!r} is not one of {', '.join(CLOSED_AS)}")
    with _locked(issues_dir):
        path = find(issues_dir, item_id)
        meta, body = parse(path.read_text())
        meta.update(state="done", closedAs=closed_as)
        for key in ("assignee", "takenBy", "dispatchAfter", "dispatchAttempts",
                    "dispatchDeferReason", "resumeState", "errorSlug", "errorAttempts", "blockedBy",
                    "humanReason"):
            meta.pop(key, None)
        closed = issues_dir / CLOSED_DIR / FILE_PREFIX_RE.sub("", path.name)
        if closed.exists():
            raise ItemError(f"{_link(closed)} already exists")
        closed.parent.mkdir(exist_ok=True)
        closed.write_text(dump(meta, body))
        path.unlink()
    return closed


CHANGELOG_HEADING_RE = re.compile(r"^##\s+Changelog\s*$", re.MULTILINE)


def changelog_entry(body: str) -> str | None:
    """The item's `## Changelog` text as a single line, or None when absent or empty."""
    match = CHANGELOG_HEADING_RE.search(body or "")
    if not match:
        return None
    rest = (body or "")[match.end():]
    cut = re.search(r"^##\s+(?!#)", rest, re.MULTILINE)
    section = rest[:cut.start()] if cut else rest
    section = re.sub(r"<!--.*?-->", "", section, flags=re.DOTALL)
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    return " ".join(lines) if lines else None


# The changelog format check. It refuses only on signals a valid entry never has and warns on the rest,
# which the reviewer judges. Spans are masked with NUL so offsets still index the original entry.
_CL_MASK = "\0"
_CL_CODE = re.compile(r"(`+)(.+?)\1")
_CL_LINK_TARGET = re.compile(r"\]\((?:[^()\s]|\((?:[^()\s]|\([^()\s]*\))*\))*\)")
_CL_URL = re.compile(r"(?<![\w@])(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>`\0]+", re.I)
_CL_COMMIT = re.compile(r"(?<![\w.+/-])(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w+/-])(?!\.\w)", re.I)
_CL_TEST_COMMAND = re.compile(r"(?<![\w/.-])(?:(?:pytest|npm\s+test|go\s+test)(?![\w-])|(?:python3|bash)\s+tests/[^\s`\0]*)")
_CL_SENTENCE_END = re.compile(r"""[.!?][)\]"'”’*_~]*\s+(?=[(\["'“‘*_~]*[A-Z])""")
_CL_ABBREVIATIONS = frozenset({"e.g.", "i.e.", "etc.", "vs."})
_CL_INITIALISM = re.compile(r"(?:[A-Za-z]{1,2}\.){2,}")
_CL_LEAD = "([{\"'“‘*_~<"
_CL_TRAIL = ")]}\"'”’*_~>,;:!?."
_CL_BETWEEN_NAMES = re.compile(r"[^/\s]/[^/\s]")
_CL_EXTENSION = re.compile(r"(?:^|[^./])\.[A-Za-z][A-Za-z0-9]*$")
_CL_NEVER_A_PATH = frozenset({"and/or"})


def _cl_mask(text: str, spans) -> str:
    chars = list(text)
    for start, end in spans:
        chars[start:end] = _CL_MASK * (end - start)
    return "".join(chars)


def _cl_url_end(url: str) -> int:
    """Where a bare URL ends: before an unmatched closing bracket and before trailing prose punctuation."""
    end, closing = len(url), []
    for index, char in enumerate(url):
        if char in "([":
            closing.append(")" if char == "(" else "]")
        elif char in ")]":
            if not closing or char != closing[-1]:
                end = index
                break
            closing.pop()
    return len(url[:end].rstrip(".,;:!?'\"*_~”’"))


def changelog_findings(body: str) -> tuple[list[str], list[str]]:
    """The `## Changelog` entry's format findings: (refusals, warnings). Each names its rule and quotes the
    whole token or sentence. Whether the entry matches the diff is the reviewer's to judge."""
    entry = changelog_entry(body)
    if entry is None:
        return ["missing entry: ## Changelog is missing or empty; add one or two sentences"], []
    refusals: list[str] = []
    warnings: list[str] = []

    code = [match for match in _CL_CODE.finditer(entry)]
    no_code = _cl_mask(entry, [match.span() for match in code])
    links = [match.span() for match in _CL_LINK_TARGET.finditer(no_code)]
    no_links = _cl_mask(no_code, links)
    urls = [(match.start(), match.start() + _cl_url_end(match[0])) for match in _CL_URL.finditer(no_links)]
    literal = _cl_mask(entry, links + urls)  # code spans kept: a backticked commit id or command still counts
    prose = _cl_mask(no_links, urls)

    for match in _CL_COMMIT.finditer(literal):
        refusals.append(f"commit id: `{match[0]}`")
    for match in _CL_TEST_COMMAND.finditer(literal):
        refusals.append(f"test command: `{match[0].rstrip(_CL_TRAIL)}`")

    for match in code:
        for token in match[2].split():
            if token.casefold() in _CL_NEVER_A_PATH:
                continue
            if _CL_BETWEEN_NAMES.search(token) or _CL_EXTENSION.search(token):
                refusals.append(f"path in backticks: `{token}`")

    for raw in re.split(r"[\s\0]+", prose):
        token = raw.lstrip(_CL_LEAD)
        if _CL_INITIALISM.fullmatch(token.rstrip(_CL_TRAIL.replace(".", ""))):
            continue  # e.g., i.e., U.K.
        token = token.rstrip(_CL_TRAIL)
        if not token or token.casefold() in _CL_NEVER_A_PATH or re.fullmatch(r"[0-9/]+", token):
            continue  # a ratio or a date such as 24/7 is not a path
        between, extension = _CL_BETWEEN_NAMES.search(token), _CL_EXTENSION.search(token)
        if between and extension:
            refusals.append(f"path: `{token}`")
        elif extension:
            warnings.append(f"file name?: `{token}`")
        elif between:
            warnings.append(f"folder or path?: `{token}`")

    starts = [0]
    for match in _CL_SENTENCE_END.finditer(prose):
        if prose[match.start()] == ".":
            word = prose[:match.start() + 1].rsplit(None, 1)[-1].lstrip(_CL_LEAD)
            if word.casefold() in _CL_ABBREVIATIONS or _CL_INITIALISM.fullmatch(word):
                continue
        starts.append(match.end())
    if len(starts) >= 3:
        sentences = [entry[start:end].strip() for start, end in zip(starts, starts[1:] + [len(entry)])]
        refusals.append(f"three or more sentences ({len(sentences)}): " + " ".join(repr(s) for s in sentences))

    return list(dict.fromkeys(refusals)), list(dict.fromkeys(warnings))


def _cl_lines(title: str, findings: list[str]) -> str:
    return title + "".join(f"\n- {finding}" for finding in findings)


def changelog_warning_text(warnings: list[str]) -> str:
    return _cl_lines("## Changelog warnings, for the reviewer to judge:", warnings)


def check_changelog(body: str) -> list[str]:
    """Refuse (ItemError) an entry with any refusal finding, listing every finding; otherwise return the
    warnings for the caller to print."""
    refusals, warnings = changelog_findings(body)
    if refusals:
        message = _cl_lines("## Changelog breaks a format rule; fix it and try again:", refusals)
        if warnings:
            message += "\n" + changelog_warning_text(warnings)
        raise ItemError(message)
    return warnings


# The server reads the changelog with JavaScript's `trim()` and `\s`, whose whitespace set differs from
# Python's (Python adds U+001C–U+001F and U+0085; JavaScript adds the byte-order mark). Use the server's set
# so the close reminder and the page agree on every line.
JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_JS_WS = "[" + re.escape(JS_WHITESPACE) + "]"
CHANGELOG_WEEK_RE = re.compile(rf"##{_JS_WS}+[0-9]{{4}}-W(0[1-9]|[1-4][0-9]|5[0-3]){_JS_WS}*")
CHANGELOG_ENTRY_RE = re.compile(
    rf"-{_JS_WS}+\*\*([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\*\*{_JS_WS}+—{_JS_WS}+(.+){_JS_WS}+\(([0-9]{{4}})\){_JS_WS}*"
)


def changelog_lists_item(changelog_text: str, item_id: str) -> bool:
    """Recognize published entries using the web changelog's week and entry format."""
    in_week = False
    for raw in changelog_text.split("\n"):
        line = raw.removesuffix("\r")
        single_line = not re.search(r"[\r\u2028\u2029]", line)
        line = line.strip(JS_WHITESPACE)
        if line.startswith("##"):
            in_week = single_line and bool(CHANGELOG_WEEK_RE.fullmatch(line))
        if not in_week or not single_line:
            continue
        match = CHANGELOG_ENTRY_RE.fullmatch(line)
        if not match or not match[2].strip(JS_WHITESPACE) or match[3] != item_id:
            continue
        try:
            # The server uses Date.UTC, which treats years below 100 as 1900–1999.
            if date.fromisoformat(match[1]).year >= 100:
                return True
        except ValueError:
            continue
    return False


def changelog_reminder(issues_dir: Path, closed_path: Path, closed_as: str = "completed") -> str | None:
    """Reminder when a completed item carries `## Changelog` that `.ana/changelog.md` does not list yet."""
    if closed_as != "completed":
        return None
    meta, body = parse(closed_path.read_text())
    entry = changelog_entry(body)
    if not entry:
        return None
    item_id = meta.get("id") or FILE_PREFIX_RE.sub("", closed_path.name)[:4]
    changelog_path = issues_dir.parent / "changelog.md"
    try:
        changelog_text = changelog_path.read_bytes().decode("utf-8") if changelog_path.is_file() else ""
    except (OSError, UnicodeError) as error:
        return f"warning: could not read {changelog_path.name} to check the entry for {item_id}: {error}"
    if changelog_lists_item(changelog_text, item_id):
        return None
    return (
        f"reminder: {item_id} has a ## Changelog section not yet in {changelog_path.name}; "
        f"append `- **YYYY-MM-DD** — {entry} ({item_id})` under its ISO week (## YYYY-Www)"
    )


def move_closed(issues_dir: Path, dry: bool = False, reindex: bool = True) -> list[str]:
    """Move each `closed-NNNN-….md` left in the issues folder to `closed/NNNN-….md`, then regenerate an
    existing index so its links follow. Returns what it did, or with `dry` what it would do. A file whose
    destination is taken stays, with a WARNING."""
    old = sorted(p for p in issues_dir.glob("closed-*.md") if FILE_RE.match(p.name)) if issues_dir.is_dir() else []
    if not old:
        return []
    actions = []
    moves = []
    for path in old:
        target = issues_dir / CLOSED_DIR / path.name[len("closed-"):]
        if target.exists():
            actions.append(f"WARNING: {path} not moved; {target} exists")
        else:
            actions.append(f"move {path} -> {target}")
            moves.append((path, target))
    if dry or not moves:
        return actions
    with _locked(issues_dir):
        (issues_dir / CLOSED_DIR).mkdir(exist_ok=True)
        for path, target in moves:
            if path.exists() and not target.exists():
                path.rename(target)
    if reindex:
        actions += regenerate_index(issues_dir)
    return actions


def _priority_fix(raw: object) -> tuple[str, str, str] | None:
    """How to make a legacy `priority` valid under 0-4 validation, or None when it already is: a value in
    decimal digits (padded, zero-led, `３`, above 4) becomes `("clamp" | "normalize", "priority", "<0-4>")`;
    anything else the old sort put last (`high`, `P1`, a blank) moves to `("keep", "legacyPriority", raw)`,
    so nothing is lost and the item reads."""
    if raw is None:
        return None
    if isinstance(raw, str) and not _optional_enum_problem("priority", raw, PRIORITIES, True):
        return None
    text = str(raw).strip()
    if text.isdecimal():
        number = int(text)
        canonical = str(min(number, 4))
        return ("clamp" if number > 4 else "normalize", "priority", canonical)
    return ("keep", "legacyPriority", str(raw))


def migrate_priorities(issues_dir: Path, dry: bool = False, reindex: bool = True) -> list[str]:
    """Make every legacy `priority` valid under 0-4 validation, across open and closed items (`_priority_fix`).
    Only the `priority:` line changes, rewritten as `dump` writes it; the rest of the file stays as written.
    With `reindex=False` an existing index is left for the caller to regenerate once its other migrations are
    done (`regenerate_index`)."""
    if not issues_dir.is_dir():
        return []
    actions: list[str] = []
    targets: list[Path] = []
    for path in item_paths(issues_dir):
        try:
            meta, _ = parse(path.read_text())
        except (OSError, ItemError) as err:
            actions.append(f"WARNING: {path} not migrated: {err}")
            continue
        fix = _priority_fix(meta.get("priority"))
        if fix is None:
            continue
        verb, key, value = fix
        if key == "priority":
            actions.append(f"{verb} {path} priority {meta['priority']!r} -> {value!r}")
        else:
            actions.append(f"move {path} priority {meta['priority']!r} to legacyPriority (not a 0-4 urgency)")
        targets.append(path)
    if dry or not targets:
        return actions
    with _locked(issues_dir):
        for path in targets:
            if not path.is_file():
                continue
            with path.open(newline="") as source:
                lines = source.readlines()
            meta, _ = parse("".join(lines).replace("\r\n", "\n").replace("\r", "\n"))
            fix = _priority_fix(meta.get("priority"))
            if fix is None:
                continue
            _, key, value = fix
            end = next(i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") == "---")
            found = [i for i in range(1, end) if lines[i].startswith("priority:")]
            # The parser uses the last occurrence of a key, so earlier `priority:` lines were never read: they go.
            index = found[-1]
            ending = lines[index][len(lines[index].rstrip("\r\n")):]
            if key == "priority":
                # The whole line is rewritten, so no padding of the old value (spaces, tabs, U+00A0) survives.
                lines[index] = f"priority: {_quote(value)}{ending}"
            else:
                # Archived as written: only the key changes, so the parsed value stays the same. A key name an
                # earlier archive took gets a number.
                key = next(k for k in ("legacyPriority", *(f"legacyPriority{n}" for n in range(2, 100))) if k not in meta)
                lines[index] = key + lines[index][len("priority"):]
            for i in reversed(found[:-1]):
                del lines[i]
            with path.open("w", newline="") as destination:
                destination.writelines(lines)
            # Read back the priority alone: the state migration runs after this one, so an older state
            # must not fail the check. Any other problem with the item is not this migration's to report.
            try:
                after = parse(path.read_text())[0]
            except (OSError, ItemError) as err:
                actions.append(f"WARNING: {path} unreadable after the priority migration: {err}")
                continue
            if after.get(key) != value or ("priority" in after and _optional_enum_problem("priority", after["priority"], PRIORITIES, True)):
                actions.append(f"WARNING: {path} priority still unreadable after migration")
    if reindex:
        actions += regenerate_index(issues_dir)
    return actions


def regenerate_index(issues_dir: Path) -> list[str]:
    """Rewrite an existing `index.md`; [] when there is none or it was rewritten, else one WARNING."""
    if not (issues_dir / "index.md").is_file():
        return []
    try:
        write_index(issues_dir)
    except ItemError as err:
        return [f"WARNING: {issues_dir / 'index.md'} not regenerated: {err.message}"]
    return []


def migrated_state(meta: dict[str, str]) -> dict[str, str | None] | None:
    """The change that moves an item in a legacy state to the 0052 model, or None when it needs none.
    `review` becomes ready for the reviewer, or for Tiago when it passed and waits for his approval, or for
    the shipper when it was approved; `blocked` and `proposed` become ready for Tiago; `deferred` closes as
    deferred."""
    state = meta.get("state")
    if state == "review":
        if meta.get("reviewVerdict") == "pass" and meta.get("approvedBy"):
            return {"state": "ready", "assignee": SHIPPER}
        if meta.get("reviewVerdict") == "pass":
            return {"state": "ready", "assignee": HUMAN}
        return {"state": "ready", "assignee": REVIEWER}
    if state in ("blocked", "proposed"):
        return {"state": "ready", "assignee": HUMAN, "resumeState": None}
    if state == "deferred":
        return {"state": "done", "closedAs": "deferred", "assignee": None, "takenBy": None,
                "dispatchAfter": None, "dispatchAttempts": None, "dispatchDeferReason": None, "resumeState": None}
    return None


def legacy_problems(issues_dir: Path) -> list[str]:
    """What the index flags: an item still in a state from before 0052, or a deferred- file still open."""
    problems = []
    for path, meta in items(issues_dir, old_ok=True):
        if meta["state"] in OLD_STATES:
            problems.append(f"{meta['id']}: state {meta['state']} is from before the ready + assignee model; "
                            "run update-ana-projects --apply")
        elif path.parent != issues_dir / CLOSED_DIR and path.name.startswith("deferred-"):
            problems.append(f"{path.name}: a deferred file outside closed/; run update-ana-projects --apply")
    return problems


def migrate_states(issues_dir: Path, dry: bool = False) -> list[str]:
    """Move every item in a legacy state to the 0052 model (`migrated_state`); a deferred item, and any
    `deferred-` file, goes into `closed/` under its plain name. Then regenerate an existing index. Returns
    what it did, or with `dry` what it would do. A file whose destination is taken stays, with a WARNING."""
    if not issues_dir.is_dir():
        return []
    try:
        entries = items(issues_dir, old_ok=True)
    except ItemError as err:
        return [f"WARNING: {issues_dir} not migrated: {err.message}"]
    planned = []
    for path, meta in entries:
        change = migrated_state(meta)
        if change and path.parent == issues_dir / CLOSED_DIR:
            # Already closed: it stays closed, whatever open state it still names.
            change = {"state": "done", "closedAs": "deferred" if meta["state"] == "deferred" else "completed"}
        closing = (change or {}).get("state") == "done" or (
            path.name.startswith("deferred-") and path.parent == issues_dir)
        if change is None and not closing:
            continue
        target = issues_dir / CLOSED_DIR / FILE_PREFIX_RE.sub("", path.name) if closing else path
        if closing and change is None:
            change = {"state": "done", "closedAs": meta.get("closedAs") or "deferred"}
        if target != path and target.exists():
            planned.append((f"WARNING: {path} not migrated; {target} exists", None))
            continue
        moved = f" -> {target}" if target != path else ""
        summary = ", ".join(f"{k}: {v}" for k, v in change.items() if v is not None)
        planned.append((f"migrate {path}{moved} ({meta['state']} -> {summary})", (path, target, change)))
    actions = [text for text, _ in planned]
    work = [job for _, job in planned if job]
    if dry or not work:
        return actions
    with _locked(issues_dir):
        for path, target, change in work:
            if not path.exists() or (target != path and target.exists()):
                continue
            meta, body = parse(path.read_text())
            meta.update(change)
            meta = {k: v for k, v in meta.items() if v is not None}
            target.parent.mkdir(exist_ok=True)
            target.write_text(dump(meta, body))
            if target != path:
                path.unlink()
    if (issues_dir / "index.md").is_file():
        try:
            write_index(issues_dir)
        except ItemError as err:
            actions.append(f"WARNING: {issues_dir / 'index.md'} not regenerated: {err.message}")
    return actions


def parts(entries: list[tuple[Path, dict[str, str]]], item_id: str) -> list[dict[str, str]]:
    return [m for _, m in entries if m.get("parent") == item_id]


def finished_splits(issues_dir: Path) -> list[str]:
    """Open `split` items whose parts are all done: each is finished and should be closed."""
    entries = items(issues_dir)
    found = []
    for _, meta in entries:
        if meta["state"] == "split":
            children = parts(entries, meta["id"])
            if children and all(c["state"] == "done" for c in children):
                found.append(meta["id"])
    return found


def split_problems(issues_dir: Path) -> list[str]:
    """What the index flags about splits: a finished split left open, a split with no parts, a part whose
    parent is missing."""
    entries = items(issues_dir)
    ids = {m["id"] for _, m in entries}
    problems = [f"split {i}: all its parts are done; close it (`ana issue close {i}`)" for i in finished_splits(issues_dir)]
    problems += [f"split {m['id']}: no item names it as `parent`" for _, m in entries
                 if m["state"] == "split" and not parts(entries, m["id"])]
    problems += [f"{m['id']}: its parent {m['parent']} has no file" for _, m in entries if m.get("parent") and m["parent"] not in ids]
    return problems


# ---------- routing: who an item is waiting for ----------
#
# `assignee` names who a ready item waits for: an agent, or `human` (Tiago) for a blocked one. An agent
# starting on it takes it (`in-progress`, `takenBy` its run), so no second run is sent. An agent that needs
# another one first hands it over (`handedBy` says where it goes back, `handoffs` counts the moves); one that
# needs Tiago asks the inbox and hands it to `human` with the entry id in `inbox`, and the daemon hands it
# back when he answers (`answered`). These fields change only through the functions below, under the lock.

HUMAN = "human"
BACK = "back"


def handoffs(meta: dict) -> int:
    """How many times the item was handed over; a hand-edited value that is not a number counts as 0."""
    value = str(meta.get("handoffs") or "0").strip()
    return int(value) if value.isdigit() else 0


def find(issues_dir: Path, item_id: str) -> Path:
    item_id = item_id.zfill(4)
    found = [p for p in issues_dir.glob(f"{item_id}-*.md") if FILE_RE.match(p.name)]
    if len(found) != 1:
        raise ItemError(f"item {item_id}: {'no open file' if not found else 'several files'} in {issues_dir}")
    return found[0]


LOG_HEADING = "## Log"


def with_log_line(body: str, line: str) -> str:
    """The body with `line` added as the newest line of `## Log`: after the section's last line, before the
    next `##` heading. A body with no `## Log` gets one at the end."""
    lines = body.split("\n")
    start = next((i for i, text in enumerate(lines) if text.rstrip() == LOG_HEADING), None)
    if start is None:
        kept = body.rstrip("\n")
        return f"{kept}\n\n{LOG_HEADING}\n\n{line}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    last = end - 1
    while last > start and not lines[last].strip():
        last -= 1
    lines[last + 1:last + 1] = [line] if last > start else ["", line]
    if lines[-1] != "":
        lines.append("")  # the file ends with a newline
    return "\n".join(lines)


def log(issues_dir: Path, item_id: str, by: str, text: str, now: datetime | None = None) -> str:
    """Append `- YYYY-MM-DD HH:MM — <by> — <text>` (local time, 24-hour) at the end of the item's `## Log`,
    under the lock, creating the section when it is missing. A closed item (in `closed/`) is found too, so a
    line written right after `ana issue close` still lands. Returns the line."""
    by, text = (by or "").strip(), (text or "").strip()
    if not by:
        raise ItemError("say who is logging with --as <who>")
    if not text:
        raise ItemError("say what happened")
    if "\n" in text or "\n" in by:
        raise ItemError("a Log line is one line; leave newlines out")
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    line = f"- {stamp} — {by} — {text}"
    with _locked(issues_dir):
        try:
            path = find(issues_dir, item_id)
        except ItemError:
            closed = sorted((issues_dir / CLOSED_DIR).glob(f"{item_id.zfill(4)}-*.md")) if (issues_dir / CLOSED_DIR).is_dir() else []
            if len(closed) != 1:
                raise
            path = closed[0]
        meta, body = parse(path.read_text())
        path.write_text(dump(meta, with_log_line(body, line)))
    return line


def update(
    issues_dir: Path,
    item_id: str,
    change,
    *,
    body_change=None,
    reindex: bool = False,
) -> dict[str, str]:
    """Apply `change(meta)` to one item under the lock and write it back. `change` edits `meta` in place and
    may raise ItemError to refuse; a key set to None is removed. Optionally transform the body and regenerate
    index.md under the same lock. `body_change(body, meta)` may also add or change `meta` keys: `meta` is
    dumped after it runs. Returns the new frontmatter."""
    with _locked(issues_dir):
        path = find(issues_dir, item_id)
        meta, body = parse(path.read_text())
        change(meta)
        meta = {k: v for k, v in meta.items() if v is not None}
        reason = invalid_reason(meta)
        if reason:
            raise ItemError(f"{path.name}: {reason}")
        if body_change is not None:
            body = body_change(body, meta)
        path.write_text(dump(meta, body))
        if reindex:
            write_index(issues_dir)
    return meta


LOG_HEADING_RE = re.compile(r"^## Log[ \t]*$", re.MULTILINE)
STALE_TRANSITION_KEYS = (
    "takenBy",
    "dispatchAfter",
    "dispatchAttempts",
    "dispatchDeferReason",
    "resumeState",
    "errorSlug",
    "errorAttempts",
)


def append_log(body: str, who: str, what: str, today: str | None = None) -> str:
    """Append `- YYYY-MM-DD — <who> — <what>` to `## Log` (creating it if missing, newest line last)."""
    today = today or date.today().isoformat()
    entry = f"- {today} — {who} — {what}"
    match = LOG_HEADING_RE.search(body or "")
    if match is None:
        base = (body or "").rstrip("\n")
        return (base + f"\n\n## Log\n\n{entry}\n") if base else f"\n## Log\n\n{entry}\n"
    next_heading = re.search(r"^## ", body[match.end():], re.MULTILINE)
    if next_heading is None:
        base = body.rstrip("\n")
        header_only = body[:match.end()].rstrip("\n")
        sep = "\n\n" if base == header_only else "\n"
        return base + sep + entry + "\n"
    section_end = match.end() + next_heading.start()
    before = body[:section_end].rstrip("\n")
    after = body[section_end:].lstrip("\n")
    header_only = body[:match.end()].rstrip("\n")
    sep = "\n\n" if before == header_only else "\n"
    return before + sep + entry + "\n\n" + after


NEW_SHAPE = "## Eval"
WRITER_DECISIONS_LINE = "**Decided by the writer — please confirm**"

NEW_SHAPE_BODY = f"""**Summary:** 

## Why

## Requirements

## Out of scope

## Affected areas

## Decisions

**Agreed with Tiago**

{WRITER_DECISIONS_LINE}

## Eval

**Setup:** 

**Checks**

**Edge cases:** 

**Done:** every check passes, and nothing under Out of scope was built.

**Open questions:** 
"""


def issue_writer_enabled(ana_dir: Path) -> bool:
    """True when `.ana/agents/issue-writer/agent.md` exists and does not say `enabled: false`."""
    try:
        meta, _ = parse((ana_dir / "agents" / "issue-writer" / "agent.md").read_text())
    except (OSError, ValueError, ItemError):
        return False
    return str(meta.get("enabled", "")).strip().lower() != "false"


def section(body: str, heading: str) -> str | None:
    """Text under `## <heading>` up to the next `## ` line (a `###` does not end it), or None."""
    match = re.search(r"^## " + re.escape(heading) + r"[ \t]*\r?$", body or "", re.MULTILINE)
    if match is None:
        return None
    rest = body[match.end():]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest if end is None else rest[:end.start()]


def is_new_shape(body: str) -> bool:
    return section(body, NEW_SHAPE[3:]) is not None


def eval_fingerprint(body: str) -> str | None:
    """First 12 hex of sha256 over the normalized `## Eval` section, or None without one."""
    text = section(body, "Eval")
    if text is None:
        return None
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:12]


CHECK_RE = re.compile(r"^- (E-\d+)\b([^\n]*)", re.MULTILINE)


def has_eval_checks(body: str) -> bool:
    """True when `## Eval` has at least one check line (`- E-n …`); the empty skeleton has none."""
    return CHECK_RE.search(section(body, "Eval") or "") is not None


def requirements_unparsed(body: str) -> bool:
    """True when `## Requirements` names an `R-n` token but has no `- R-n:` line the parser reads."""
    text = section(body, "Requirements") or ""
    return re.search(r"\bR-\d+\b", text) is not None and re.search(r"^- (R-\d+):", text, re.MULTILINE) is None


def checks_unparsed(body: str) -> bool:
    """True when `## Eval` names an `E-n` token but has no check line the parser reads."""
    text = section(body, "Eval") or ""
    return re.search(r"\bE-\d+\b", text) is not None and CHECK_RE.search(text) is None


def eval_problems(body: str) -> list[str]:
    """Requirements no check covers, checks that cover a missing requirement or none."""
    reqs_text = section(body, "Requirements")
    eval_text = section(body, "Eval")
    problems: list[str] = []
    reqs = re.findall(r"^- (R-\d+):", reqs_text or "", re.MULTILINE)
    covered: set[str] = set()
    for check_id, covers in CHECK_RE.findall(eval_text or ""):
        match = re.match(r"\s*\(covers ([^)]*)\)", covers)
        if match is None:
            problems.append(f"{check_id} names no requirement it covers")
            continue
        for rid in re.findall(r"R-\d+", match.group(1)):
            covered.add(rid)
            if rid not in reqs:
                problems.append(f"{check_id} covers {rid}, which is not a requirement")
    uncovered = [f"{rid} is covered by no check" for rid in reqs if rid not in covered]
    return uncovered + problems


def writer_decisions_pending(body: str) -> bool:
    """True when `## Decisions` has a non-empty bullet under the writer line."""
    text = section(body, "Decisions")
    if text is None:
        return False
    on = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == WRITER_DECISIONS_LINE:
            on = True
        elif on and re.fullmatch(r"\*\*.*\*\*", stripped):
            return False
        elif on and stripped.startswith("- ") and stripped[2:].strip():
            return True
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _live_holder(issues_dir: Path, meta: dict[str, str]) -> str | None:
    """Why an `in-progress` item is still held by a live run or interactive session, or None when stale."""
    taken_by = (meta.get("takenBy") or "").strip()
    if meta.get("assignee") == INTERACTIVE:
        return f"interactive session ({taken_by})" if taken_by else "interactive session"
    if not taken_by or "/" in taken_by or "\\" in taken_by or taken_by in (".", ".."):
        return None
    run_dir = issues_dir.parent / "runs" / taken_by
    if not run_dir.is_dir() or (run_dir / "exit_code").is_file():
        return None
    meta_path = run_dir / "meta.json"
    try:
        run_meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(run_meta, dict) or "ended" in run_meta or run_meta.get("exitCode") is not None:
        return None
    pid = run_meta.get("pid")
    if isinstance(pid, bool):
        return None
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_int <= 0 or not _pid_alive(pid_int):
        return None
    return f"live run {taken_by} (pid {pid_int})"


def _freeze_on_start(by: str, now: datetime | None = None):
    """A `body_change` for the worker's take and a session's start: the first time work starts on an item
    whose `## Eval` has a check line, record the eval's fingerprint as `evalHash` and log it. An eval with no
    check yet (the empty skeleton, before the issue writer fills it) records nothing, so the writer's edit is
    not a change. Later starts keep the recorded one, so an edit the worker made in between stays visible to
    `eval_status`."""
    def body_change(body: str, meta: dict) -> str:
        if meta.get("evalHash") or not has_eval_checks(body):
            return body
        current = eval_fingerprint(body)
        meta["evalHash"] = current
        stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
        return with_log_line(body, f"- {stamp} — {by} — eval frozen ({current})")
    return body_change


def freeze_eval(issues_dir: Path, item_id: str, by: str, now: datetime | None = None) -> dict[str, str]:
    """Record the current eval fingerprint as `evalHash` and log the change. Anyone but the worker may do it:
    the worker is the one the freeze guards against."""
    if by == WORKER:
        raise ItemError("the worker may not re-freeze the eval")
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")

    def body_change(body: str, meta: dict) -> str:
        current = eval_fingerprint(body)
        if current is None:
            raise ItemError(f"item {meta.get('id')} has no {NEW_SHAPE}")
        old = meta.get("evalHash") or "none"
        meta["evalHash"] = current
        return with_log_line(body, f"- {stamp} — {by} — eval re-frozen ({old} → {current})")
    return update(issues_dir, item_id, lambda meta: None, body_change=body_change)


def coordinate(issues_dir: Path, item_id: str, session: str, now: datetime | None = None) -> dict[str, str]:
    """`session` coordinates the item: `coordinatedBy` names it, and the Log says so the first time, or says
    which session it was adopted from. A session that already holds it changes nothing. It never refuses an
    open item and touches nothing else (state, assignee and the hand-off stay as they are); a closed one is
    refused."""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    old: list[str | None] = []

    def change(meta: dict) -> None:
        if meta.get("state") == "done":
            raise ItemError(f"item {meta.get('id')} is closed; a closed item has no coordinator")
        old.append(meta.get("coordinatedBy"))
        meta["coordinatedBy"] = session

    def body_change(body: str, meta: dict) -> str:
        if old[0] == session:
            return body
        what = f"adopted from session {old[0]} by session {session}" if old[0] else f"coordinated by session {session}"
        return with_log_line(body, f"- {stamp} — coordinator — {what}")
    try:
        return update(issues_dir, item_id, change, body_change=body_change)
    except ItemError as err:
        if "no open file" in err.message and list((issues_dir / CLOSED_DIR).glob(f"{item_id.zfill(4)}-*.md")):
            raise ItemError(f"item {item_id.zfill(4)} is closed; a closed item has no coordinator")
        raise


def eval_status(meta: dict[str, str], body: str) -> tuple[str, str]:
    """(status, detail): none (no `## Eval`), unfrozen (no fingerprint recorded), unchanged or changed."""
    current = eval_fingerprint(body)
    recorded = meta.get("evalHash")
    if current is None:
        if recorded:
            return "changed", f"recorded {recorded}, {NEW_SHAPE} removed"
        return "none", f"no {NEW_SHAPE}"
    if not recorded:
        return "unfrozen", "no fingerprint recorded"
    if recorded == current:
        return "unchanged", current
    return "changed", f"recorded {recorded}, now {current}"


def take(issues_dir: Path, item_id: str, agent: str, run: str, now: datetime | None = None) -> dict[str, str]:
    """`agent` starts on a ready item in run `run`: it becomes in-progress and theirs. Only the worker's take
    freezes the eval: the project manager and the issue writer take an item to shape it, not to build it."""
    def change(meta: dict) -> None:
        if meta.get("state") != "ready":
            by = f", taken by run {meta['takenBy']}" if meta.get("takenBy") else ""
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')}{by}, not ready")
        if meta.get("assignee") not in (None, "", agent):
            raise ItemError(f"item {meta['id']} is assigned to {meta['assignee']}, not {agent}")
        meta.update(state="in-progress", assignee=agent, takenBy=run, blockedBy=None)
    freeze = _freeze_on_start(agent, now) if agent == WORKER else None
    return update(issues_dir, item_id, change, body_change=freeze)


# A session Tiago drives is not an agent the autopilot dispatches: it works on whatever item he names, in
# any open state, and holds it as `interactive-session` until it finishes, so no run picks it up meanwhile.
INTERACTIVE = "interactive-session"


def start(issues_dir: Path, item_id: str, session: str, now: datetime | None = None) -> dict[str, str]:
    """An interactive session starts on an item now: in-progress, assigned to `interactive-session`, taken by
    `session`. Unlike `take`, the item need not be ready, since Tiago picked it. It refuses a closed or split
    item, and one another run or session is working on. An open question to Tiago is dropped and the hand-over
    count resets to 0: he is now working on it himself."""
    prev_handoffs: list[int] = []

    def change(meta: dict) -> None:
        state, taken_by = meta.get("state"), meta.get("takenBy")
        if state in ("done", "split"):
            raise ItemError(f"item {meta.get('id')} is {state}; reopen it (or work on its parts) first")
        if state == "in-progress" and taken_by not in (None, "", session):
            raise ItemError(f"item {meta.get('id')} is in progress, taken by {taken_by}")
        prev_handoffs.append(handoffs(meta))
        meta.update(state="in-progress", assignee=INTERACTIVE, takenBy=session, handoffs="0", inbox=None,
                    answered=None, resumeState=None, dispatchAfter=None, dispatchAttempts=None,
                    dispatchDeferReason=None, errorSlug=None, errorAttempts=None, blockedBy=None,
                    humanReason=None)

    freeze = _freeze_on_start(session, now)

    def body_change(body: str, meta: dict) -> str:
        if prev_handoffs and prev_handoffs[0] > 0:
            stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
            body = with_log_line(body, f"- {stamp} — {session} — hand-over count reset ({prev_handoffs[0]} → 0)")
        return freeze(body, meta)

    return update(issues_dir, item_id, change, body_change=body_change)


def collapse_ws(text: str | None) -> str:
    """One line: every run of whitespace becomes a single space, ends trimmed."""
    return " ".join((text or "").split())


def checked_blocked_by(line: str | None) -> str:
    """A `blockedBy` value, or ItemError when it is empty or not one line."""
    if line is None:
        raise ItemError("blockedBy is empty; pass a line, or --clear to remove it")
    text = str(line)
    if "\n" in text or "\r" in text:
        raise ItemError("blockedBy is one line; leave newlines out")
    if not text.strip():
        raise ItemError("blockedBy is empty; pass a line, or --clear to remove it")
    return text


def default_blocked_by(entry_id: str, title: str | None) -> str | None:
    """`inbox <entry> — <title>` with the title's whitespace collapsed, or None when the title is empty."""
    collapsed = collapse_ws(title)
    if not collapsed:
        return None
    return f"inbox {entry_id} — {collapsed}"


def _kept_human_reason(meta: dict) -> str | None:
    """The `blockedBy` line to keep as `humanReason` when an item leaves `human`, or None."""
    if meta.get("assignee") != HUMAN:
        return None
    line = (meta.get("blockedBy") or "").strip()
    return line or None


def hand_over(issues_dir: Path, item_id: str, by: str, to: str, inbox: str | None = None,
              blocked_by: str | None = None) -> dict[str, str]:
    """`by` hands the item to agent `to`, to `back` (whoever handed it to `by`), or to `human` with a
    reason (`blockedBy`) and, optionally, the inbox entry that asks him. The item becomes ready, for
    whoever it went to."""
    kept: list[str] = []

    def change(meta: dict) -> None:
        target = meta.get("handedBy") if to == BACK else to
        if not target:
            raise ItemError(f"item {meta.get('id')} has no handedBy to go back to")
        if target == by:
            raise ItemError(f"item {meta.get('id')}: {by} cannot hand an item to itself")
        if target == HUMAN:
            line = checked_blocked_by(blocked_by)
            update_human = dict(
                assignee=target, handedBy=by, handoffs=str(handoffs(meta) + 1),
                state="ready", takenBy=None, answered=None, inbox=inbox or None,
                inboxFollowup=meta.get("inboxFollowup") if inbox and meta.get("inbox") == inbox else None,
                resumeState=None, dispatchAfter=None, blockedBy=line,
                # The error-registry attempt count served its purpose: it brought Tiago in. His answer
                # starts a fresh count (ana_errors).
                errorSlug=None, errorAttempts=None,
            )
            # A hand-over to human with no inbox is "keep it his": the kept reason becomes blockedBy again.
            if not inbox:
                update_human["humanReason"] = None
            meta.update(update_human)
        else:
            reason = _kept_human_reason(meta)
            if reason:
                kept.append(reason)
            meta.update(
                assignee=target, handedBy=by, handoffs=str(handoffs(meta) + 1),
                state="ready", takenBy=None, answered=None, inbox=None, blockedBy=None,
                **({"humanReason": reason} if reason else {}),
            )

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")

    def body_change(body: str, _meta: dict) -> str:
        if not kept:
            return body
        return with_log_line(body, f"- {stamp} — {by} — kept humanReason: {kept[0]}")

    return update(issues_dir, item_id, change, body_change=body_change)


def blocked_by(issues_dir: Path, item_id: str, by: str, line: str | None = None, *,
               clear: bool = False, now: datetime | None = None) -> dict[str, str]:
    """Set or clear `blockedBy` on an open item in any state. Logs `blocked by: <line>` or `blockedBy cleared`."""
    by = (by or "").strip()
    if not by:
        raise ItemError("say who is acting with --as <who>")
    if clear and line:
        raise ItemError("pass a line or --clear, not both")
    if not clear:
        line = checked_blocked_by(line)

    def change(meta: dict) -> None:
        if meta.get("state") in ("done", "split"):
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')}; blockedBy is for an open item")
        meta["blockedBy"] = None if clear else line

    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    text = "blockedBy cleared" if clear else f"blocked by: {line}"
    log_line = f"- {stamp} — {by} — {text}"

    def body_change(body: str, _meta: dict) -> str:
        return with_log_line(body, log_line)

    return update(issues_dir, item_id, change, body_change=body_change, reindex=True)


def human_reason(issues_dir: Path, item_id: str, by: str, *,
                 clear: bool = False, now: datetime | None = None) -> dict[str, str]:
    """Clear the kept `humanReason` line. There is no setter: only a move away from `human` writes it."""
    by = (by or "").strip()
    if not by:
        raise ItemError("say who is acting with --as <who>")
    if not clear:
        raise ItemError("humanReason is cleared with --clear; there is no command to set it")

    def change(meta: dict) -> None:
        if meta.get("state") in ("done", "split"):
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')}; humanReason is for an open item")
        meta["humanReason"] = None

    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    log_line = f"- {stamp} — {by} — humanReason cleared"

    def body_change(body: str, _meta: dict) -> str:
        return with_log_line(body, log_line)

    return update(issues_dir, item_id, change, body_change=body_change, reindex=True)


# ---------- the review and ship path ----------
#
# The forward path moves `assignee` with the state, so the list says who acts next: the worker sends a
# finished item to review (`reviewer`); a fail goes back to the agent that sent it (the worker unless
# another maker did, `fail_returns_to`); a pass waits in review on Tiago
# (`human`) when the effective ship mode needs his approval, and otherwise, approved, becomes `ready` for
# the shipper. Tiago's approval sends a waiting item the same way. The forward moves do not count as
# hand-overs: the limit is for items that bounce, and a pass ends a bounce.

WORKER = "worker"
REVIEWER = "reviewer"
SHIPPER = "shipper"
APPROVAL_KEYS = ("approved", "approvedBy")


def project_ship_mode(issues_dir: Path) -> str | None:
    """`shipMode` from the project's `.ana/settings.json` (the folder above the issues folder)."""
    path = issues_dir.parent / "settings.json"
    try:
        settings = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    mode = settings.get("shipMode") if isinstance(settings, dict) else None
    return mode if isinstance(mode, str) else None


def to_review(issues_dir: Path, item_id: str, by: str, warnings: list[str] | None = None) -> dict[str, str]:
    """`by` finished an item it holds: it goes to review, `ready` for the reviewer, with no verdict and no
    approval left from an earlier round. A Changelog that breaks a format rule refuses the hand-over and
    leaves the item as it was; the format warnings are added to `warnings` for the caller to print."""
    def change(meta: dict) -> None:
        if meta.get("state") != "in-progress":
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')}, not in-progress; take it first")
        if meta.get("assignee") not in (None, "", by):
            raise ItemError(f"item {meta['id']} is held by {meta['assignee']}, not {by}")
        meta.update(state="ready", assignee=REVIEWER, handedBy=by, takenBy=None, reviewVerdict=None,
                    blockedBy=None, **{key: None for key in APPROVAL_KEYS})

    def validate_changelog(body: str, _meta: dict) -> str:
        found = check_changelog(body)
        if warnings is not None:
            warnings.extend(found)
        return body

    return update(issues_dir, item_id, change, body_change=validate_changelog)


def in_review(meta: dict) -> bool:
    """The item waits for a verdict: ready for (or taken by) the reviewer."""
    return meta.get("state") in ("ready", "in-progress") and meta.get("assignee") == REVIEWER


def waits_for_approval(meta: dict) -> bool:
    """The item passed review and waits for Tiago to approve it."""
    if meta.get("reviewVerdict") != "pass" or meta.get("approvedBy"):
        return False
    return meta.get("state") == "ready" and meta.get("assignee") == HUMAN


def _to_shipper(meta: dict, by: str, approved_by: str, today: str) -> None:
    meta.update(state="ready", assignee=SHIPPER, handedBy=by, approved=today, approvedBy=approved_by,
                takenBy=None, answered=None, inbox=None)


def fail_returns_to(meta: dict) -> str:
    """Who a failed review goes back to: the agent that sent the item to review (`handedBy`), so a project
    with more than one maker (a worker and a producer) gets its own work back. The worker when no agent
    sent it: no `handedBy`, or one that does not make the work (the reviewer, the shipper, Tiago, or a
    session he drives, which may be gone by the time the verdict lands)."""
    sender = (meta.get("handedBy") or "").strip()
    if not sender or sender in (REVIEWER, SHIPPER, HUMAN, INTERACTIVE):
        return WORKER
    return sender


def verdict(issues_dir: Path, item_id: str, by: str, value: str, approve: bool = False,
            today: str | None = None) -> dict[str, str]:
    """`by` records a review verdict on an item in review.

    `fail` clears any approval and hands the item back to the agent that sent it to review
    (`fail_returns_to`: the worker unless another agent did). `pass` without `approve` makes it ready
    for Tiago (`assignee: human`), to approve. `pass` with `approve` stamps the agent approval and makes
    it ready for the shipper; it is refused when the effective ship mode is `human`. Whether the project's
    boundaries let the reviewer approve is the reviewer's to read."""
    if value not in ("pass", "fail"):
        raise ItemError(f"verdict {value!r} is not pass or fail")
    if approve and value != "pass":
        raise ItemError("only a pass can be approved")
    today = today or date.today().isoformat()
    project_mode = project_ship_mode(issues_dir)

    def change(meta: dict) -> None:
        if not in_review(meta):
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')} for {meta.get('assignee') or 'the worker'}, "
                            f"not waiting for review")
        meta["reviewVerdict"] = value
        if value == "fail":
            meta.update(state="ready", assignee=fail_returns_to(meta), handedBy=by, handoffs=str(handoffs(meta) + 1),
                        takenBy=None, blockedBy=None, **{key: None for key in APPROVAL_KEYS})
        elif approve:
            if effective_ship_mode(project_mode, meta.get("shipMode")) != "ship":
                raise ItemError(f"item {meta['id']} ships in human mode; Tiago approves it (`ana issue approve`)")
            _to_shipper(meta, by, "agent", today)
            meta["blockedBy"] = None
        else:
            meta.update(state="ready", assignee=HUMAN, handedBy=by, takenBy=None, blockedBy=None,
                        **{key: None for key in APPROVAL_KEYS})
    return update(issues_dir, item_id, change)


def ready(
    issues_dir: Path,
    item_id: str,
    assignee: str = WORKER,
    by: str = HUMAN,
    today: str | None = None,
    blocked_by: str | None = None,
) -> dict[str, str]:
    """Move a `backlog` item to `ready` for `assignee`, clear stale run/defer fields, log, and reindex.
    Assigning to `human` needs `--blocked-by`; that flag is refused for anyone else."""
    target = (assignee or "").strip()
    if not target:
        raise ItemError("ready needs a non-empty assignee")
    if blocked_by is not None and target != HUMAN:
        raise ItemError("ana issue ready --blocked-by is only for --assignee human")
    if target == HUMAN:
        if blocked_by is None:
            raise ItemError("assigning to human needs a reason; pass --blocked-by \"<line>\"")
        line = checked_blocked_by(blocked_by)
    else:
        line = None
    today = today or date.today().isoformat()

    def change(meta: dict) -> None:
        state = meta.get("state")
        if state != "backlog":
            raise ItemError(f"item {meta.get('id')} is {state}, not backlog")
        meta.update(state="ready", assignee=target, **{key: None for key in STALE_TRANSITION_KEYS})
        if target == HUMAN:
            meta["blockedBy"] = line
            meta["humanReason"] = None
        else:
            meta["blockedBy"] = None

    return update(
        issues_dir,
        item_id,
        change,
        body_change=lambda body, _meta: append_log(body, by, f"marked ready (assignee: {target})", today=today),
        reindex=True,
    )


def backlog(
    issues_dir: Path,
    item_id: str,
    by: str = HUMAN,
    today: str | None = None,
    run: str | None = None,
) -> dict[str, str]:
    """Move a `ready` (or stale `in-progress`) item to `backlog`, clear assignment/run fields and the hand-over
    count, log, and reindex. The live run that holds the item (`run` equals `takenBy`) may move it itself."""
    today = today or date.today().isoformat()
    kept: list[str] = []

    def change(meta: dict) -> None:
        state = meta.get("state")
        if state not in ("ready", "in-progress"):
            raise ItemError(f"item {meta.get('id')} is {state}, not ready or in-progress")
        if state == "in-progress":
            holder = _live_holder(issues_dir, meta)
            own_run = bool(run) and meta.get("assignee") != INTERACTIVE and (meta.get("takenBy") or "").strip() == run
            if holder and not own_run:
                raise ItemError(f"item {meta.get('id')} is in-progress, held by {holder}")
        reason = _kept_human_reason(meta)
        if reason:
            kept.append(reason)
        meta.update(
            state="backlog",
            assignee=None,
            handedBy=None,
            handoffs=None,
            blockedBy=None,
            **{key: None for key in STALE_TRANSITION_KEYS},
            **({"humanReason": reason} if reason else {}),
        )

    def body_change(body: str, _meta: dict) -> str:
        body = append_log(body, by, "moved to backlog", today=today)
        if kept:
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            body = with_log_line(body, f"- {stamp} — {by} — kept humanReason: {kept[0]}")
        return body

    return update(
        issues_dir,
        item_id,
        change,
        body_change=body_change,
        reindex=True,
    )


def approve(issues_dir: Path, item_id: str, by: str = HUMAN, today: str | None = None) -> dict[str, str]:
    """Tiago approves an item that passed review: `approved` today, `approvedBy: human`, ready for the
    shipper, with a Log entry and regenerated index under the lock."""
    today = today or date.today().isoformat()

    def change(meta: dict) -> None:
        if not waits_for_approval(meta):
            verdict_text = meta.get("reviewVerdict") or "no verdict"
            raise ItemError(f"item {meta.get('id')} is {meta.get('state')} for {meta.get('assignee') or 'the worker'} "
                            f"with {verdict_text}; only a passed review waiting for Tiago is approved")
        _to_shipper(meta, by, HUMAN, today)
        meta["blockedBy"] = None
    return update(
        issues_dir,
        item_id,
        change,
        body_change=lambda body, _meta: append_log(body, by, "approved (ready for shipper)", today=today),
        reindex=True,
    )


def dispatch_after_local(raw) -> datetime | None:
    """A `dispatchAfter` value as the naive local time the daemon compares, or None when absent or unreadable.

    A value with a UTC offset (or `Z`) is converted to local time, so it keeps naming the instant it was
    written for; a naive value is read as local time, as before. Anything unparseable, or out of range
    once converted, counts as no defer rather than an error, so one bad value cannot stop the daemon.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text)
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        return None
    return when


def defer(
    issues_dir: Path,
    item_id: str,
    *,
    reason: str,
    minutes: int | None = None,
    after: str | None = None,
    attempts: int | None = None,
    allowed_states: tuple[str, ...] = ("ready", "in-progress"),
) -> dict[str, str]:
    """Arm a later re-dispatch: set dispatchAfter, bump dispatchAttempts, set dispatchDeferReason.

    Exactly one of `minutes` or `after` (ISO datetime string) is required. `attempts` overrides the bump
    (for tests). Only `allowed_states` (default ready or in-progress) may be deferred: an agent that takes
    an item and then stops on a temporary blocker defers while it is in-progress, and the run end releases
    it without counting a hand-over.
    """
    if (minutes is None) == (after is None):
        raise ItemError("defer needs exactly one of minutes= or after=")
    if not reason or not str(reason).strip():
        raise ItemError("defer needs a reason")

    def change(meta: dict) -> None:
        if meta.get("state") not in allowed_states:
            raise ItemError(
                f"item {meta.get('id')} is {meta.get('state')}, not {'/'.join(allowed_states)}"
            )
        if after is not None:
            when = after.strip()
            local = dispatch_after_local(when)
            if local is None:
                raise ItemError(f"invalid --after value {after!r}; use an ISO datetime such as 2027-01-09T09:00:00")
            if datetime.fromisoformat(when).tzinfo is not None:
                # An offset (or Z) is converted to the local time the daemon compares, not kept or dropped.
                when = local.isoformat(timespec="seconds")
        else:
            when = (datetime.now() + timedelta(minutes=int(minutes))).isoformat(timespec="seconds")
        if attempts is not None:
            n = int(attempts)
        else:
            try:
                n = int(meta.get("dispatchAttempts") or "0") + 1
            except ValueError:
                n = 1
        meta.update(
            dispatchAfter=when,
            dispatchAttempts=str(n),
            dispatchDeferReason=str(reason).strip(),
        )

    return update(issues_dir, item_id, change)


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="ana_items.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("index", help="regenerate index.md; fails when two files share an id")
    p.add_argument("issues_dir", type=Path)
    p = sub.add_parser("new", help="create the next item file under a lock and print its path")
    p.add_argument("issues_dir", type=Path)
    p.add_argument("slug")
    p.add_argument("title")
    p.add_argument("--state", default="backlog")
    p.add_argument("--type", help=f"optional item type ({', '.join(TYPES)})")
    p.add_argument("--severity", help="impact of the problem (low, medium, high, critical)")
    p.add_argument("--priority", help="urgency, 0-4 (0 most urgent)")
    p.add_argument("--size", help=f"effort in story points: {', '.join(SIZES)} (13 signals a split)")
    args = parser.parse_args()
    try:
        if args.command == "new":
            print(new_item(
                args.issues_dir,
                args.slug,
                args.title,
                args.state,
                args.severity,
                item_type=args.type,
                priority=args.priority,
                size=args.size,
            ))
            sys.exit(0)
        print(write_index(args.issues_dir))
        dupes = duplicate_ids(args.issues_dir)
        for item_id, names in dupes.items():
            print(f"ana_items: id {item_id} is used by {', '.join(names)}; give the newer one "
                  f"the next free id (`ana_items.py new`), and fix references to it", file=sys.stderr)
        sys.exit(1 if dupes else 0)
    except ItemError as err:
        print(f"ana_items: {err.message}", file=sys.stderr)
        sys.exit(1)
