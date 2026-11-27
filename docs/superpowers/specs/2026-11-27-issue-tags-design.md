# Issue tags — design

Approved by Tiago on 2026-11-27. Tags are slug strings on the issue file. There is no tag record outside the issue. This spec is the source for that behavior.

## What it does

An issue may carry tags. `ana issues` can keep only the issues that have a named tag, and it can print the list under a heading per tag. The generated issue index shows the same tags in a column.

## The field

The key is `tags`, one flat line, the same shape as `dependsOn`:

```
tags: bug, cli
```

The value is split on commas after it is unquoted. Each piece is trimmed. Empty pieces are dropped. The same tag twice is kept once, at its first position. A missing key and an empty value are the same: the issue has no tags.

The text is kept as written, so `bug` and `Bug` are two tags. A tag is a slug: lowercase letters, digits, and hyphens (`bug`, `needs-a-look`). A tag that is not a slug still matches a filter typed the same way. It does not make the issue invalid. An invalid issue is skipped by the tools that list work, and an odd tag must not hide the issue.

A tag cannot contain a comma, because the comma is the separator. The existing writer quotes a value that contains a comma, so a rewritten file may read:

```
tags: "bug, cli"
```

Both lines are the same two tags, `bug` then `cli`. When a file is rewritten, `tags` is placed immediately after `severity`.

The index and the CLI read the tag list through one parse in `agent-layer/scripts/ana_items.py`.

## The list command

```
ana issues [--state ready,in-progress] [--tag bug,cli] [--group tag]
```

`--tag` works like `--state`: repeat the flag, or comma-separate. An issue matches when it has any of the named tags. `--state` and `--tag` both apply. With no `--state`, the command still lists the open issues and leaves out `done` and `deferred`.

After the flag values are split on commas and trimmed, an empty piece is an error, including when another piece is a real tag (`--tag bug,` fails). The command exits non-zero and says `tag is empty`. A successful listing, including one that prints `none`, exits 0.

`--group tag` prints a heading for each tag, sorted A to Z by the tag text. Uppercase letters sort before lowercase ones. Under each heading are that tag's issues, in the order `ana issues` already uses. The lines are the same lines as today: `id  state  assignee  title`. An issue with two tags is listed under both, once under each. The heading is the tag alone. The issue lines follow it with no blank line between the heading and the first issue. One blank line separates groups. The output does not start or end with a blank line. This usage line replaces the `ana issues` line in the command's help.

Issues with no tags go under a last heading, `untagged`, and only when the list contains at least one such issue. That heading stays last even when a tag would sort after it. A real tag whose text is `untagged` keeps its own heading in the alphabetical run. The catch-all is still the last heading, so the two headings can share a name.

With both flags, the tag filter runs first and the remaining issues are grouped. A filter for `bug` therefore has no `untagged` heading, because issues with no tags were already left out.

`--group` with any other name fails, exits non-zero, and names that name: `group 'nope' is not one of tag`. A list with no issues prints `none` and no headings, whether or not `--group` was set.

The ordinary line, with no `--group`, stays `id`, state, assignee, title. There is no command that writes a tag. The tag is written on the issue file.

A project whose open issues are 0002 "Fix the filter" (`ready`, assignee `worker`, tags `bug` and `cli`), 0004 "Index column" (`backlog`, tags `bug`), and 0003 "Other work" (`in-progress`, assignee `worker`, no tags) prints:

```
$ ana issues --group tag
bug
0002  ready  worker  Fix the filter
0004  backlog  Index column

cli
0002  ready  worker  Fix the filter

untagged
0003  in-progress  worker  Other work
```

```
$ ana issues --tag bug,cli
0002  ready  worker  Fix the filter
0004  backlog  Index column
```

```
$ ana issues --tag missing
none
```

## The index

`ana issue index` adds a Tags column after Severity in each generated table (Open, Deferred, Closed). The cell is the tags joined with a comma and a space, in file order after the parse above. An issue with no tags has an empty cell. A cell is escaped the same way the title cell is. Row order is unchanged.

## Unchanged

The daemon does not read tags. Dispatch is unchanged. The project page in the web app keeps the columns it has.

## Tests

`agent-layer/scripts/test_ana_items.py` covers the parse: trimming, dropping empty pieces, keeping the first of a duplicate, a missing key and an empty value both meaning no tags, the quoted and unquoted forms reading the same, the Tags column and an empty cell, and `tags` being written immediately after `severity`.

`autopilot/test_autopilot.py` covers the command: a `--tag` filter, the same filter written as a repeated flag and as a comma-separated flag, `--group tag` with one issue under two headings and the `untagged` heading last, a real tag named `untagged` keeping its own heading ahead of that catch-all, a tag filter combined with `--state`, `--tag bug,` failing with `tag is empty`, `--group nope` failing with the group name in the error, an empty result printing `none` with no headings, and the help line including `--tag` and `--group`.

## Docs

The ana-project skill names `tags` in the frontmatter section as an optional comma-separated list of slugs on the issue, and its `ana issues` description names `--tag` and `--group tag` with the match rule (any of the named tags) and the heading behavior. The same text goes in each copy of the skill that ships in this repo:

- `agent-layer/skills/ana-project/SKILL.md`
- `agent-layer/plugins/claude/skills/ana-project/SKILL.md`
- `agent-layer/plugins/codex/skills/ana-project/SKILL.md`
- `agent-layer/plugins/cursor/skills/ana-project/SKILL.md`
