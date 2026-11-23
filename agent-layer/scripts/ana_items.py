#!/usr/bin/env python3
"""Read and write .ana/issues item files: flat YAML frontmatter plus a markdown body."""
from __future__ import annotations

import re
from pathlib import Path

STATES = (
    "proposed", "backlog", "ready", "in-progress",
    "review", "blocked", "deferred", "done",
)
# Frontmatter keys in the order they are written. Unknown keys are kept after these.
KEY_ORDER = ("id", "title", "state", "severity", "priority", "permission")
FILE_RE = re.compile(r"^(?:(closed|deferred)-)?(\d{4})-[a-z0-9][a-z0-9-]*\.md$")
GENERATED_START = "<!-- ana:index:start -->"
GENERATED_END = "<!-- ana:index:end -->"


class ItemError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return inner.replace('\\"', '"') if value[0] == '"' else inner.replace("''", "'")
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


def invalid_reason(meta: dict[str, str]) -> str | None:
    for key in ("id", "title", "state"):
        if not meta.get(key):
            return f"missing {key}"
    if not re.fullmatch(r"\d{4}", meta["id"]):
        return "id is not four digits"
    if meta["state"] not in STATES:
        return f"state {meta['state']!r} is not one of {', '.join(STATES)}"
    return None


def read(path: Path) -> dict[str, str]:
    meta, _ = parse(path.read_text())
    reason = invalid_reason(meta)
    if reason:
        raise ItemError(f"{path.name}: {reason}")
    return meta


def items(issues_dir: Path) -> list[tuple[Path, dict[str, str]]]:
    found = []
    for path in sorted(issues_dir.glob("*.md")):
        if FILE_RE.match(path.name):
            found.append((path, read(path)))
    return found


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def index_tables(entries: list[tuple[Path, dict[str, str]]]) -> str:
    groups = (
        ("Open", lambda s: s not in ("deferred", "done")),
        ("Deferred", lambda s: s == "deferred"),
        ("Closed", lambda s: s == "done"),
    )
    out = []
    for heading, belongs in groups:
        rows = [(p, m) for p, m in entries if belongs(m["state"])]
        rows.sort(key=lambda pm: pm[1]["id"], reverse=True)
        out.append(f"## {heading}\n")
        out.append("| # | Title | State | Severity |")
        out.append("|---|---|---|---|")
        for path, meta in rows:
            out.append(
                f"| [{meta['id']}]({path.name}) | {_cell(meta['title'])} "
                f"| {meta['state']} | {_cell(meta.get('severity', ''))} |"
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


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3 or sys.argv[1] != "index":
        print("usage: ana_items.py index <issues-dir>", file=sys.stderr)
        sys.exit(2)
    try:
        print(write_index(Path(sys.argv[2])))
    except ItemError as err:
        print(f"ana_items: {err.message}", file=sys.stderr)
        sys.exit(1)
