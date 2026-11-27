# Issue tags implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let an issue carry slug tags, and let `ana issues` filter and group by those tags, with the same tags shown in the generated index.

**Architecture:** One parse, `tag_list`, lives in `agent-layer/scripts/ana_items.py` and is the only reader of the `tags` field. The index calls it when it renders a cell. `cli/ana` calls it when it filters and groups. The daemon and the web app stay as they are. Spec: `docs/superpowers/specs/2026-11-27-issue-tags-design.md`.

**Tech Stack:** Python 3 standard library. Tests are `python3 agent-layer/scripts/test_ana_items.py` and `python3 autopilot/test_autopilot.py`.

The working tree may already hold unrelated edits. Each commit in this plan adds only the files named in that task.

Do not change the daemon's dispatch, and do not change the web app's project page.

---

### Task 1: Parse the tag list

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`KEY_ORDER` near line 14, add `tag_list` after `dump`)
- Test: `agent-layer/scripts/test_ana_items.py` (add `test_tag_list`, call it from `main`)

- [ ] **Step 1: Write the failing test**

Add this function, and call `test_tag_list()` from `main` after `test_round_trip()`.

```python
def test_tag_list() -> None:
    check(ana_items.tag_list(None) == [], "a missing key was not empty")
    check(ana_items.tag_list("") == [], "an empty value was not empty")
    check(ana_items.tag_list(" bug, cli, bug , ,cli ") == ["bug", "cli"], "blanks and duplicates were kept")
    check(ana_items.tag_list("Bug, bug") == ["Bug", "bug"], "case was folded")
    text = ana_items.dump(
        {"id": "0001", "title": "T", "state": "backlog", "severity": "low", "priority": "1", "tags": "bug, cli"},
        "\n",
    )
    check(text.index("severity:") < text.index("tags:") < text.index("priority:"), f"tags not after severity: {text}")
    check('tags: "bug, cli"' in text, f"comma value not quoted: {text}")
    quoted = ana_items.tag_list(ana_items.parse(text)[0]["tags"])
    plain = "---\nid: \"0001\"\ntitle: T\nstate: backlog\nseverity: low\ntags: bug, cli\n---\n"
    unquoted = ana_items.tag_list(ana_items.parse(plain)[0]["tags"])
    check(quoted == ["bug", "cli"] and unquoted == ["bug", "cli"], f"quoted and unquoted differ: {quoted} {unquoted}")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python3 agent-layer/scripts/test_ana_items.py`

Expected: FAIL with `tag_list` missing.

- [ ] **Step 3: Implement**

In `KEY_ORDER`, put `tags` immediately after `severity`:

```python
KEY_ORDER = ("id", "title", "state", "severity", "tags", "priority", "permission")
```

Add after `dump`:

```python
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
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python3 agent-layer/scripts/test_ana_items.py`

Expected: `ok: ana items`

- [ ] **Step 5: Commit**

```bash
git add agent-layer/scripts/ana_items.py agent-layer/scripts/test_ana_items.py
git commit -m "$(cat <<'EOF'
feat(agent-layer): parse issue tags as a list of slugs

The index and the CLI need one reading of the tags field, including blanks, duplicates, and the quoted form the writer emits.

EOF
)"
```

---

### Task 2: Tags column on the index

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`index_tables`, the header and the row)
- Test: `agent-layer/scripts/test_ana_items.py` (add `test_tags_column`, call it from `main`)

- [ ] **Step 1: Write the failing test**

Add this function, and call `test_tags_column()` from `main` after `test_tag_list()`.

```python
def test_tags_column() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "0002-two.md").write_text(ana_items.dump(
            {"id": "0002", "title": "Two", "state": "ready", "tags": "bug, a|b"}, "\n"))
        (d / "0009-nine.md").write_text(ana_items.dump(
            {"id": "0009", "title": "Nine", "state": "backlog"}, "\n"))
        (d / "closed-0001-one.md").write_text(ana_items.dump(
            {"id": "0001", "title": "One", "state": "done", "tags": "bug, bug"}, "\n"))
        ana_items.write_index(d)
        text = (d / "index.md").read_text()
        check("| # | Title | State | Assignee | Severity | Tags |" in text, f"header missing: {text}")
        check("bug, a\\|b" in text, f"tag cell not escaped: {text}")
        check("| backlog |  |  |  |" in text, f"empty tags cell missing: {text}")
        open_part, closed_part = text.split("## Closed")
        check(open_part.index("[0009]") < open_part.index("[0002]"), f"open rows not by id: {open_part}")
        check("| done |  |  | bug |" in closed_part, f"duplicate tag kept: {closed_part}")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python3 agent-layer/scripts/test_ana_items.py`

Expected: FAIL with `header missing`.

- [ ] **Step 3: Implement**

In `index_tables`, replace the header, the separator, and the row so the last cell is the tag list. Leave the sort (`id` descending) as it is.

```python
        out.append("| # | Title | State | Assignee | Severity | Tags |")
        out.append("|---|---|---|---|---|---|")
        for path, meta in rows:
            tags = ", ".join(tag_list(meta.get("tags")))
            out.append(
                f"| [{meta['id']}]({path.name}) | {_cell(meta['title'])} "
                f"| {meta['state']} | {_cell(meta.get('assignee', ''))} | {_cell(meta.get('severity', ''))} "
                f"| {_cell(tags)} |"
            )
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python3 agent-layer/scripts/test_ana_items.py`

Expected: `ok: ana items`

- [ ] **Step 5: Commit**

```bash
git add agent-layer/scripts/ana_items.py agent-layer/scripts/test_ana_items.py
git commit -m "$(cat <<'EOF'
feat(agent-layer): show issue tags in the generated index

The index is the other place a tag is read, so the column has to use the same parse as the field.

EOF
)"
```

---

### Task 3: Filter and group in `ana issues`

**Files:**
- Modify: `cli/ana` (the `ana issues` line in the module docstring, `cmd_issues`, the `issues` parser)
- Test: `autopilot/test_autopilot.py` (add `test_issue_tags`, call it from `main` after `test_issues_command`)

`--group` is a plain string, checked in `cmd_issues`. An argparse `choices` list would emit a different error from the one the spec names.

A `--tag` filter runs first. Grouping then uses every tag still on the remaining issues, so an issue tagged `bug, cli` that matched `--tag bug` is listed under both headings. Issues with no tags are already gone, so there is no `untagged` heading.

- [ ] **Step 1: Write the failing test**

Add this function, and call `test_issue_tags()` from `main` immediately after `test_issues_command()`.

```python
def test_issue_tags() -> None:
    cli = HERE.parent / "cli" / "ana"

    def world(tmp: Path):
        root, _, _ = make_world(tmp, {"worker": {}})
        issues = root / ".ana" / "issues"

        def item(item_id: str, title: str, **meta: str) -> None:
            (issues / f"{item_id}-{title.split()[0].lower()}.md").write_text(
                core.ana_items.dump({"id": item_id, "title": title, **meta}, "\n"))

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(cli), *args], cwd=root, capture_output=True, text=True, timeout=20)

        return item, run

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0002", "Fix the filter", state="ready", assignee="worker", tags="bug, cli")
        item("0004", "Index column", state="backlog", tags="bug")
        item("0003", "Other work", state="in-progress", assignee="worker")
        item("0007", "shipped", state="done", tags="bug")

        listed = run("issues", "--tag", "bug,cli")
        check(listed.returncode == 0 and listed.stdout == (
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
        ), f"comma filter wrong: {listed.stdout}{listed.stderr}")
        repeated = run("issues", "--tag", "bug", "--tag", "cli")
        check(repeated.stdout == listed.stdout, f"repeated flag differed: {repeated.stdout}")
        check("0007" not in listed.stdout, f"a done item matched a tag: {listed.stdout}")
        done = run("issues", "--state", "done", "--tag", "bug")
        check(done.returncode == 0 and done.stdout == "0007  done  shipped\n", f"state plus tag wrong: {done.stdout}{done.stderr}")

        grouped = run("issues", "--group", "tag")
        check(grouped.returncode == 0 and grouped.stdout == (
            "bug\n"
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
            "\n"
            "cli\n"
            "0002  ready  worker  Fix the filter\n"
            "\n"
            "untagged\n"
            "0003  in-progress  worker  Other work\n"
        ), f"grouping wrong: {grouped.stdout!r} {grouped.stderr}")
        filtered = run("issues", "--tag", "bug", "--group", "tag")
        check(filtered.returncode == 0 and filtered.stdout == (
            "bug\n"
            "0002  ready  worker  Fix the filter\n"
            "0004  backlog  Index column\n"
            "\n"
            "cli\n"
            "0002  ready  worker  Fix the filter\n"
        ), f"filter then group dropped a tag or kept untagged: {filtered.stdout!r}")

        empty = run("issues", "--group", "tag", "--tag", "missing")
        check(empty.returncode == 0 and empty.stdout == "none\n", f"empty group was not none: {empty.stdout!r}{empty.stderr}")
        blank = run("issues", "--tag", "bug,")
        check(blank.returncode != 0 and "tag is empty" in blank.stderr, f"empty tag accepted: {blank.stdout}{blank.stderr}")
        bad = run("issues", "--group", "nope")
        check(bad.returncode != 0 and "group 'nope' is not one of tag" in bad.stderr, f"bad group accepted: {bad.stdout}{bad.stderr}")
        missing_cmd = run("issue", "tag")
        check(missing_cmd.returncode != 0, f"a tag-writing command exists: {missing_cmd.stdout}{missing_cmd.stderr}")
        help_out = run("--help")
        check("[--tag bug,cli]" in help_out.stdout and "[--group tag]" in help_out.stdout, f"help line missing flags: {help_out.stdout}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0010", "upper", state="backlog", tags="Bug")
        item("0011", "lower", state="backlog", tags="bug")
        out = run("issues", "--group", "tag")
        check(out.stdout == "Bug\n0010  backlog  upper\n\nbug\n0011  backlog  lower\n", f"uppercase did not sort first: {out.stdout!r}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0005", "named", state="backlog", tags="untagged")
        item("0008", "late", state="backlog", tags="zzz")
        item("0006", "bare", state="ready")
        out = run("issues", "--group", "tag")
        check(out.stdout == (
            "untagged\n"
            "0005  backlog  named\n"
            "\n"
            "zzz\n"
            "0008  backlog  late\n"
            "\n"
            "untagged\n"
            "0006  ready  bare\n"
        ), f"catch-all merged with the tag or did not stay last: {out.stdout!r}")

    with tempfile.TemporaryDirectory() as t:
        item, run = world(Path(t))
        item("0012", "odd", state="backlog", tags="Not A Slug")
        plain = run("issues")
        check(plain.returncode == 0 and "0012  backlog  odd" in plain.stdout, f"an odd tag hid the issue: {plain.stdout}{plain.stderr}")
        matched = run("issues", "--tag", "Not A Slug")
        check(matched.returncode == 0 and matched.stdout == "0012  backlog  odd\n", f"a non-slug tag did not match: {matched.stdout}{matched.stderr}")
```

The filename slug is the first word of the title, lowercased, so the files are `0002-fix.md`, `0010-upper.md`, and so on. `FILE_RE` accepts those names.

- [ ] **Step 2: Run the test to verify it fails**

Run: `python3 autopilot/test_autopilot.py`

Expected: FAIL. The new test is the one that fails, because `--tag` is not a known flag yet. The rest of the file is the existing suite.

- [ ] **Step 3: Implement**

In the module docstring, replace the `ana issues` line with:

```
  ana issues [--state ready,in-progress] [--tag bug,cli] [--group tag]   this project's issues; open ones unless a state is named
```

Replace `cmd_issues` with:

```python
def _flag_pieces(values: list[str] | None) -> list[str]:
    pieces: list[str] = []
    for value in values or []:
        pieces += value.split(",")
    return pieces


def _issue_line(meta: dict) -> str:
    who = f"  {meta['assignee']}" if meta.get("assignee") else ""
    return f"{meta['id']}  {meta['state']}{who}  {meta['title']}"


def cmd_issues(args) -> int:
    """List this project's issues. With no --state, the open ones (not done, not deferred)."""
    states = [part.strip() for part in _flag_pieces(args.state) if part.strip()]
    unknown = [state for state in states if state not in ana_items.STATES]
    if unknown:
        raise ana_items.ItemError(f"state {unknown[0]!r} is not one of {', '.join(ana_items.STATES)}")
    raw_tags = _flag_pieces(args.tag)
    if any(not part.strip() for part in raw_tags):
        raise ana_items.ItemError("tag is empty")
    wanted_tags = [part.strip() for part in raw_tags]
    if args.group is not None and args.group != "tag":
        raise ana_items.ItemError(f"group {args.group!r} is not one of tag")
    folder = project_root(args.dir) / ".ana" / "issues"
    wanted = set(states) or None
    rows = []
    if folder.is_dir():
        for _path, meta in ana_items.items(folder):
            state = meta["state"]
            if wanted is None and state in ("done", "deferred"):
                continue
            if wanted is not None and state not in wanted:
                continue
            if wanted_tags and not any(tag in ana_items.tag_list(meta.get("tags")) for tag in wanted_tags):
                continue
            rows.append(meta)
    order = ("ready", "in-progress", "review", "blocked", "split", "backlog", "proposed")
    rows.sort(key=lambda meta: (
        order.index(meta["state"]) if meta["state"] in order else len(order),
        int(meta["priority"]) if str(meta.get("priority") or "").isdigit() else 99,
        meta["id"],
    ))
    if not rows:
        print("none")
        return 0
    if args.group != "tag":
        for meta in rows:
            print(_issue_line(meta))
        return 0
    grouped: dict[str, list] = {}
    untagged = []
    for meta in rows:
        tags = ana_items.tag_list(meta.get("tags"))
        if not tags:
            untagged.append(meta)
            continue
        for tag in tags:
            grouped.setdefault(tag, []).append(meta)
    blocks = [tag + "\n" + "\n".join(_issue_line(meta) for meta in grouped[tag]) for tag in sorted(grouped)]
    if untagged:
        blocks.append("untagged\n" + "\n".join(_issue_line(meta) for meta in untagged))
    print("\n\n".join(blocks))
    return 0
```

On the `issues` parser, after `--state`:

```python
    p.add_argument("--tag", action="append", help="only issues with any of these tags (repeat, or comma-separated)")
    p.add_argument("--group", help="print a heading per tag; the only name is tag")
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python3 autopilot/test_autopilot.py`

Expected: `ok: autopilot`

Also run: `python3 agent-layer/scripts/test_ana_items.py`

Expected: `ok: ana items`

- [ ] **Step 5: Commit**

```bash
git add cli/ana autopilot/test_autopilot.py
git commit -m "$(cat <<'EOF'
feat(cli): filter and group issues by tag

ana issues could only narrow by state, so a tag on the file had no way to select or gather the list.

EOF
)"
```

---

### Task 4: Document tags in the ana-project skill

**Files:**
- Modify: `agent-layer/skills/ana-project/SKILL.md`
- Modify: `agent-layer/plugins/claude/skills/ana-project/SKILL.md`
- Modify: `agent-layer/plugins/codex/skills/ana-project/SKILL.md`
- Modify: `agent-layer/plugins/cursor/skills/ana-project/SKILL.md`

Apply both replacements to each of the four files. The two anchors are the same in each copy.

- [ ] **Step 1: Write the failing check**

```bash
python3 - <<'PY'
from pathlib import Path
files = [
    "agent-layer/skills/ana-project/SKILL.md",
    "agent-layer/plugins/claude/skills/ana-project/SKILL.md",
    "agent-layer/plugins/codex/skills/ana-project/SKILL.md",
    "agent-layer/plugins/cursor/skills/ana-project/SKILL.md",
]
missing = [f for f in files if "optional comma-separated list of slugs" not in Path(f).read_text() or "--group tag" not in Path(f).read_text()]
if missing:
    raise SystemExit("missing tags docs: " + ", ".join(missing))
print("ok")
PY
```

- [ ] **Step 2: Run the check to verify it fails**

Run the command in Step 1.

Expected: exit 1, `missing tags docs:` and all four paths.

- [ ] **Step 3: Add the two sentences**

In the frontmatter paragraph, replace:

```
`dependsOn: "NNNN"` (comma-separated for several) says the item builds on another item's unshipped work; it is never shipped before them.
```

with:

```
`dependsOn: "NNNN"` (comma-separated for several) says the item builds on another item's unshipped work; it is never shipped before them. `tags` is an optional comma-separated list of slugs on the issue (`bug`, `needs-a-look`). The text is kept as written. Empty pieces are dropped, and the same tag twice is kept once.
```

In the `ana issues` paragraph, replace:

```
Any state is valid, including `done` and `deferred`.
```

with:

```
Any state is valid, including `done` and `deferred`. `--tag` keeps issues that have any of the named tags: repeat the flag, or comma-separate them (`--tag bug,cli`). An empty piece is an error. `--group tag` prints a heading per tag, A to Z, and the same issue lines under it. An issue with two tags is listed under both. Issues with no tags go under a last heading, `untagged`.
```

- [ ] **Step 4: Run the check to verify it passes**

Run the command in Step 1.

Expected: `ok`

- [ ] **Step 5: Commit**

```bash
git add agent-layer/skills/ana-project/SKILL.md agent-layer/plugins/claude/skills/ana-project/SKILL.md agent-layer/plugins/codex/skills/ana-project/SKILL.md agent-layer/plugins/cursor/skills/ana-project/SKILL.md
git commit -m "$(cat <<'EOF'
docs(ana-project): describe issue tags and the list flags

The skill is what a session reads before it edits an issue, so the field and the two flags have to be in each copy.

EOF
)"
```
