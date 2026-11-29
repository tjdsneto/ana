# agent-layer

Owns the ana-project protocol. A `.ana/` directory in some other project marks that project as an ana project. Codex, Cursor, and Claude Code learn how to treat it from the skill in this folder.

The video engine in this repo does not read `.ana`.

| Path | What |
|---|---|
| `install` | enable the learnings plugins |
| `.claude-plugin/marketplace.json` | Claude's marketplace. Lists `plugins/claude` only |
| `.agents/plugins/marketplace.json` | Codex's marketplace. Lists `plugins/codex` only |
| `plugins/claude/` | Claude plugin. Stop hook, plus a link to the skill |
| `plugins/codex/` | Codex plugin. Stop hook, plus a link to the skill |
| `plugins/cursor/` | Cursor plugin. Stop hook, plus a link to the skill |
| `skills/ana-project/SKILL.md` | how to treat an ana project, and the `ana` command. Each plugin's `skills/ana-project` points here |
| `templates/corrective-issue.md` | citation shape for a linked corrective issue when a completed-work report missed intent (v1: chat / `ana issue new`) |
| `fixtures/corrective-linked-report/` | example original + corrective issue pair (report stays historical) |
| `skills/needs-a-look/SKILL.md` | review the failed or lost runs, summarize them, and mark the covered ones looked |
| `scripts/apply-ana-project` | create `.ana/` in a project and point Claude at it |
| `registry.json` | ana projects this protocol has been applied to, and the current protocol version |
| `scripts/update-ana-projects` | preview updates on those projects; `--apply` performs the additions |
| `scripts/inject-mistakes` | session-start reader |
| `scripts/extract-learnings` | the script the three plugins run |
| `scripts/install-plugins` | enable the plugins and remove the old global Stop command |

`install` is the publisher. Run it from this repo.

`.ana/settings.json` holds properties for that project. Learnings and mistakes for the project live beside it. Personal open work is `.ana/todo.md`, finished todos are `.ana/done.md`, the day's record is `.ana/notes/YYYY-MM-DD.md`, and a personal ticket that needs more than a line is `.ana/issues/`. Those files are created on first use.

The naming rule in this repo's `CLAUDE.md` does not apply inside `agent-layer/`. This folder is allowed to say `.ana`.
