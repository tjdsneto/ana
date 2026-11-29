# Agent templates

Starting points for a project's standing agents: `worker`, `reviewer`, `shipper` and `project-manager`. `ana agent add <name>` copies one into the project's `.ana/agents/<name>/agent.md` with the project's name filled in, `enabled: false`, and records where it came from in `.ana/agents/<name>/template.json`.

From then on the copy is the project's own. Fill in its "This project" section, adjust its tools, and turn it on (`enabled: true`, or remove the line) when it fits. A later change to a template never reaches a copy by itself; bringing it over deliberately is ana issue 0002. `ana agent drift <name>` shows, without writing anything, what changed in the template since the copy and what the project changed in it: it finds the original by the hash in `template.json` (the current file, else the template's git history) and renders it with the project's name (`--project` when the copy used another), so the filled-in name is not counted as a local edit. A copy without `template.json`, or whose hash matches no version, gets an explanation and no diff.

The templates hold what is the same in every project: the item lifecycle, taking and handing over items, the review and ship gates. What differs (paths, test commands, how shipping works, testing levels) is left to each project's "This project" section and its `CLAUDE.md` and `.ana/boundaries.md`, which the agents read.

When a completed-work report missed intent, file a linked corrective issue — do not rewrite the original report. The citation shape and v1 path (`ana issue new` / chat; inbox UI action deferred) are in `../corrective-issue.md`. A read-only example pair lives in `../../fixtures/corrective-linked-report/`.
