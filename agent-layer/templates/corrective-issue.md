# Corrective issue (from a completed-work report)

Use this when a worker's completed-work report shipped the wrong outcome relative to Tiago's intent. File a **new** ana issue. Do not edit the original item's `## Work` sections, its inbox completion post, or its `reportInbox` / `reportCommit` — those stay the historical account of what was delivered. Review and ship for the fix live only on this new issue.

## v1 filing path

Chat or CLI: `ana issue new <slug> "<title>" --state ready --assignee worker --type bug` (`--type enhancement` when the delivery was right but not what was meant; leave `priority` and `size` to the project manager), then fill the body from the shape below. Add `tags:` from the project's `labels` in `.ana/settings.json` when it has them. An inbox UI “file correction” action (agent-tools) is **deferred**; reconstructing the citation from the report's `reportInbox`, source issue/PR, and `reportCommit` in chat is enough for v1.

## Required citation (put near the top of the body)

| Field | Where it comes from | Example |
|---|---|---|
| Inbox entry id | Original item frontmatter `reportInbox`, or the completion post id | `ib-pjeq` |
| Original issue (and PR when `reviewMode: pull-request`) | The item (and PR URL) the report was for | issue `0018`; optional PR URL |
| Tested commit | Original item frontmatter `reportCommit` (the revision the report covered) | `db741f2…` |
| What missed the intent | Tiago's correction in one short paragraph | “Wanted X; report delivered Y” |

Also set frontmatter when it helps routing: `parent: "<original-id>"` only if this is a true split part; otherwise keep a prose **Found via** / **Corrects** line that names the original id and inbox entry. Prefer `dependsOn` only when the fix must branch from unshipped work on the original.

## Body skeleton

```markdown
**Summary:** <one line: the fix that restores intent>

**Corrects:** issue <NNNN> (inbox <ib-….>, tested commit <sha>[, PR <url>])

**What missed the intent:** <short paragraph>

**Done criteria:**
- …

**Found via:** completed-work report <ib-….> on <NNNN>.
```

## What stays on the original

- Every dated `## Work` (and the PR description when that was the report)
- The inbox info post for that commit
- `reportInbox` / `reportCommit`
- Its own `## Review` / `## Log` / ship record for the work that already happened

The corrective issue gets its own Work, Review, Log, and ship trail.
