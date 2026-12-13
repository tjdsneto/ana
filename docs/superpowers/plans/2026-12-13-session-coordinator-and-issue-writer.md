# Session coordinator, requirement and eval sections, and the issue writer — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Interactive sessions can take a `coordinator` role that hands work to ana agents; new items carry numbered requirements and a frozen, runnable eval; an `issue-writer` agent drafts them.

**Architecture:** The item tooling (`agent-layer/scripts/ana_items.py`, `cli/ana`) learns the new sections: parsing, an eval fingerprint recorded when work starts, an ownership key for coordinators, a new-shape skeleton, and validation warnings. Everything else is agent templates (`agent-layer/templates/agents/`) and the `ana-project` skill: two new agents (`coordinator`, `issue-writer`) and changes to worker, reviewer and project manager. The daemon's dispatch does not change.

**Tech Stack:** Python 3 standard library; plain-script tests that exit non-zero on failure; Markdown agent templates.

**Spec:** `docs/superpowers/specs/2026-12-13-session-coordinator-and-issue-writer-design.md`

## Global Constraints

- Python 3 standard library only in `agent-layer/` and `autopilot/` (`CLAUDE.md`).
- Run tests and `ana` with `/opt/homebrew/bin/python3` (the default system Python lacks `tomllib`; recurring mistake).
- Tests: `/opt/homebrew/bin/python3 agent-layer/scripts/test_ana_items.py`, `/opt/homebrew/bin/python3 agent-layer/scripts/test_agent_templates.py`, `/opt/homebrew/bin/python3 autopilot/test_autopilot.py`. All three pass before every commit.
- Follow each file's indentation: `ana_items.py`, `cli/ana`, `test_ana_items.py` use 4 spaces; `test_agent_templates.py` uses tabs.
- Only `ana issue` commands write `state`, `assignee`, `handedBy`, `handoffs`, `takenBy` (design section 4); the new keys `evalHash` and `coordinatedBy` are written only by the commands in this plan.
- New-shape rules apply only to items with a `## Eval` heading; old items with `**Done criteria:**` behave exactly as today.
- Validation of the new shape warns; it never blocks (spec 6.4).
- `.ana/` is gitignored in ana: the pilot (Task 11) is not committed.
- Changing `ana_items.py` changes code the daemon imports: it needs `ana service install` to take effect, and that install waits for Tiago's go-ahead.

## Review Focus

1. A `### ` subheading inside `## Eval`, and sections appended after it later (`## Work`, `## Review`, `## Log`), must not change the fingerprint: the section ends at the next `## ` heading only. Test in Task 1 and Task 2.
2. Whitespace-only edits (trailing spaces, CRLF line endings, extra blank lines at the section's ends) must not change the fingerprint. Test in Task 1.
3. An old item (no `## Eval`) taken, started, checked and validated behaves as today: no `evalHash`, `eval-check` says there is no eval and exits 0, no warnings. Test in Tasks 2 and 6.
4. A session with no session variable (Cursor, Codex, Antigravity) running `coordinate` or `mine` gets an error naming `--session`, not a crash or an empty list. Test in Task 3.
5. `backlog` from a run that does not hold the item is still refused while the holder is alive; only the holding run may move its own item. Test in Task 4.

---

### Task 1: Parse the new sections and fingerprint the eval

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (new block after `append_log`, around line 962)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Produces:
  - `section(body: str, heading: str) -> str | None`: the text under `## <heading>` up to the next line starting with `## ` (not `###`), or None when absent.
  - `eval_fingerprint(body: str) -> str | None`: first 12 hex chars of sha256 over the `## Eval` section after normalizing (`\r\n` → `\n`, trailing whitespace stripped per line, leading and trailing blank lines dropped); None without a `## Eval` heading.
  - `eval_problems(body: str) -> list[str]`: requirement ids come from lines matching `^- (R-\d+):` under `## Requirements`; checks from lines matching `^- (E-\d+) \(covers ([^)]*)\)` under `## Eval`. Messages, exactly: `"R-3 is covered by no check"`, `"E-2 covers R-9, which is not a requirement"`, `"E-4 names no requirement it covers"` (an `E-n` line without `(covers …)`). Empty list for an old item.
  - `writer_decisions_pending(body: str) -> bool`: True when the `## Decisions` section has at least one non-empty `- ` line after the line `**Decided by the writer — please confirm**` and before the next `**…**` line or the section's end.
  - `NEW_SHAPE = "## Eval"`, and `is_new_shape(body: str) -> bool`.

- [ ] **Step 1: Write the failing tests** `test_eval_sections()`: a body with `## Requirements` (R-1, R-2), `## Eval` containing a `### Notes` subheading and checks `- E-1 (covers R-1) · command · …`, then `## Work` and `## Log`. Assert `section(body, "Eval")` contains `### Notes` and not `## Work`; `eval_fingerprint` is 12 hex chars; the same body with CRLF endings, trailing spaces and two extra blank lines around the section gives the same fingerprint; changing one character in E-1's Expected changes it; appending a `## Log` line (`append_log`) does not; `eval_problems` returns `["R-2 is covered by no check"]`; a body with `- E-2 (covers R-9)` adds `"E-2 covers R-9, which is not a requirement"`; `writer_decisions_pending` is True with one bullet under the writer line, False when the bullets sit only under `**Agreed with Tiago**`; an old body (`**Done criteria**` list) gives `eval_fingerprint(...) is None`, `eval_problems(...) == []`, `is_new_shape(...) is False`. Add the call to `main()`.
- [ ] **Step 2: Run** `/opt/homebrew/bin/python3 agent-layer/scripts/test_ana_items.py`. Expected: FAIL, `AttributeError: module 'ana_items' has no attribute 'section'`.
- [ ] **Step 3: Implement** the functions above in `ana_items.py` (`hashlib`, `re`).
- [ ] **Step 4: Run** the test file. Expected: `ok: ana items`.
- [ ] **Step 5: Commit** `feat(items): parse requirement and eval sections and fingerprint the eval`.

### Task 2: Record the fingerprint when work starts; re-freeze and check it

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`take`, `start`, new `freeze_eval`)
- Modify: `cli/ana` (new `issue eval-freeze`, `issue eval-check` parsers and handlers beside `cmd_take`)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Consumes: `eval_fingerprint` (Task 1).
- Produces:
  - `take(...)` and `start(...)` set `evalHash` when the body has `## Eval` and the item has no `evalHash`; later takes keep it. Do it through `update(..., body_change=...)`, whose callback may add `meta` keys because `update` dumps `meta` after calling it; say so in `update`'s docstring.
  - `freeze_eval(issues_dir: Path, item_id: str, by: str, now: datetime | None = None) -> dict[str, str]`: sets `evalHash` to the current fingerprint and logs `eval re-frozen (<old or none> → <new>)` through `with_log_line`. Raises `ItemError("the worker may not re-freeze the eval")` when `by == WORKER`; raises `ItemError("item NNNN has no ## Eval")` without the section.
  - `eval_status(meta: dict[str, str], body: str) -> tuple[str, str]`: `("none", "no ## Eval")`, `("unfrozen", "no fingerprint recorded")`, `("unchanged", "<hash>")` or `("changed", "recorded <old>, now <new>")`.
  - CLI: `ana issue eval-freeze <id> [--as WHO] [--dir]` (who defaults through `_as`); `ana issue eval-check <id> [--dir]` prints the status and its detail, exit 0 for none, unfrozen and unchanged, exit 1 for changed.

- [ ] **Step 1: Write the failing tests** `test_eval_freeze()`: new-shape item made ready, `take(..., "worker", "run-1")` sets `evalHash`; hand it back to ready and take again with `run-2`, `evalHash` unchanged even after the body's Eval was edited in between; `eval_status` reports `changed`; `freeze_eval(..., by="worker")` raises; `freeze_eval(..., by="coordinator")` updates `evalHash`, writes the log line, and `eval_status` is `unchanged`; `start(...)` on a fresh new-shape item sets `evalHash`; an old-shape item taken has no `evalHash` and `eval_status` is `("none", "no ## Eval")`. CLI: `eval-check` exits 1 on the changed item and 0 on the old one (run `cli/ana` with `subprocess`, as `test_cli_dispatch_log_isolation` does).
- [ ] **Step 2: Run** the test file. Expected: FAIL on the missing `evalHash`.
- [ ] **Step 3: Implement** the changes to `take`, `start`, `freeze_eval`, `eval_status`, and the two CLI commands.
- [ ] **Step 4: Run** the test file. Expected: `ok: ana items`.
- [ ] **Step 5: Commit** `feat(items): freeze the eval when work starts; eval-freeze and eval-check`.

### Task 3: Coordinator ownership: `coordinate` and `mine`

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (new `coordinate`)
- Modify: `cli/ana` (new `_session(args) -> str` used by `cmd_start`, `cmd_coordinate`, `cmd_mine`; new parsers)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Produces:
  - `coordinate(issues_dir: Path, item_id: str, session: str, now: datetime | None = None) -> dict[str, str]`: sets `coordinatedBy: <session>`. Logs `coordinated by session <s>` the first time, `adopted from session <old> by session <s>` when another session held it, nothing when it already holds it. Never refuses an open item; raises `ItemError` on a closed one.
  - `_session(args)`: `--session`, else `$CLAUDE_CODE_SESSION_ID`, else `$ANA_SESSION_ID`, else the first set variable among the engines' `session_env` names in `autopilot/harnesses.py` (`harnesses.engines()`). None of them set: `ItemError("name the session with --session <id> (no session variable here)")`.
  - CLI: `ana issue coordinate <id> [--session S] [--dir]`; `ana issue mine [--session S] [--json] [--dir]` lists open items whose `coordinatedBy` is the session: id, title, state, assignee, `reviewVerdict`, `inbox` (the open question's entry id, when handed to human) and the last `## Log` line. `--json` prints a list of those objects with keys `id`, `title`, `state`, `assignee`, `reviewVerdict`, `inbox`, `lastLog`.

- [ ] **Step 1: Write the failing tests** `test_coordinate_and_mine()`: `coordinate` stamps and logs; the same session again adds no log line; a second session adopts it and the log names both; `mine --session s2 --json` lists it and `--session s1` lists nothing; a closed item raises; with every session variable unset and no `--session`, `mine` exits non-zero and stderr contains `--session`.
- [ ] **Step 2: Run** the test file. Expected: FAIL, no `coordinate`.
- [ ] **Step 3: Implement** `coordinate`, `_session`, both commands; switch `cmd_start` to `_session`.
- [ ] **Step 4: Run** all three test files (Global Constraints). Expected: all pass.
- [ ] **Step 5: Commit** `feat(items): coordinator ownership with ana issue coordinate and mine`.

### Task 4: An agent's own run may move its item to backlog

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`backlog`)
- Modify: `cli/ana` (`cmd_backlog`, its parser: `--as`)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Produces: `backlog(issues_dir, item_id, by=HUMAN, today=None, run: str | None = None)`. An `in-progress` item held by a live run is allowed when `meta["takenBy"] == run`. `backlog` also clears `handoffs`, which ends the hand-over chain (spec section 7). The CLI passes `run` from `$ANA_RUN_DIR`'s folder name, and `by` from `--as`, else `$ANA_AGENT`, else `human`.

- [ ] **Step 1: Write the failing tests** in `test_ready_and_backlog()`: an item taken by `run-w` with a live fake run folder (`meta.json` with this test's own pid, as `_live_holder` reads it) and `handoffs: "2"`; `backlog(..., run="run-x")` still raises; `backlog(..., by="issue-writer", run="run-w")` succeeds, the item is `backlog` with no `handoffs`, and its log line names `issue-writer`.
- [ ] **Step 2: Run** the test file. Expected: FAIL, the holder refusal.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** all three test files. Expected: all pass.
- [ ] **Step 5: Commit** `feat(items): let the holding run move its own item to backlog; backlog ends the hand-over count`.

### Task 5: The new-shape skeleton in `ana issue new`

**Files:**
- Modify: `agent-layer/scripts/ana_items.py` (`new_item`, new `NEW_SHAPE_BODY`, new `issue_writer_enabled`)
- Modify: `cli/ana` (`cmd_new`)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Produces:
  - `NEW_SHAPE_BODY: str`: the skeleton of spec 6.1 after the title line, with empty placeholders: `**Summary:** `, `## Why`, `## Requirements`, `## Out of scope`, `## Affected areas`, `## Decisions` with `**Agreed with Tiago**` and `**Decided by the writer — please confirm**`, `## Eval` with `**Setup:** `, `**Checks**`, `**Edge cases:** `, `**Done:** every check passes, and nothing under Out of scope was built.`, then `**Open questions:** `.
  - `new_item(..., eval_shape: bool = False)`: writes `NEW_SHAPE_BODY` after the `# NNNN — <title>` line instead of `**Summary:** ` when True.
  - `issue_writer_enabled(ana_dir: Path) -> bool`: `.ana/agents/issue-writer/agent.md` exists and its frontmatter does not say `enabled: false`.
  - `cmd_new` passes `eval_shape=issue_writer_enabled(<project>/.ana)`.

- [ ] **Step 1: Write the failing tests** `test_new_shape_skeleton()`: in a temp project with no issue-writer, `ana issue new` writes today's body; after writing `.ana/agents/issue-writer/agent.md` (minimal frontmatter, a prompt line), the next item contains every heading above, `is_new_shape` is True, and `eval_problems` is `[]`; with `enabled: false` in that file, the plain body again.
- [ ] **Step 2: Run** the test file. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file. Expected: `ok: ana items`.
- [ ] **Step 5: Commit** `feat(items): ana issue new writes the requirement and eval skeleton where the issue writer is on`.

### Task 6: Validation warnings for new-shape items

**Files:**
- Modify: `cli/ana` (`_validate_issues`, `cmd_ready`)
- Test: `agent-layer/scripts/test_ana_items.py`

**Interfaces:**
- Consumes: `is_new_shape`, `eval_problems`, `writer_decisions_pending`, `section` (Task 1).
- Produces: `_validate_issues` reads each body and appends to `warnings` (`{"area": "issues", "ref": <id>, "message": …}`) for open items only:
  - each `eval_problems` message;
  - `"ready with writer decisions to confirm"` when ready and `writer_decisions_pending`;
  - `"ready with ## Requirements but no ## Eval"` when ready, `section(body, "Requirements")` is set and the item is not new-shape.

  `cmd_ready` prints each of those for the item to stderr as `ana: warning: <message>` and still moves it. Nothing here adds to `problems`.

- [ ] **Step 1: Write the failing tests** `test_new_shape_validation()`: a ready new-shape item with an uncovered R-2 and one writer decision gives exactly those two warnings in `ana validate --json` output, and `"ok": true`; `ana issue ready` on a backlog copy prints both on stderr and exits 0; an old ready item gives no warning.
- [ ] **Step 2: Run** the test file. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** all three test files. Expected: all pass.
- [ ] **Step 5: Commit** `feat(validate): warn on new-shape items that are not ready to be ready`.

### Task 7: The `issue-writer` agent template

**Files:**
- Create: `agent-layer/templates/agents/issue-writer/agent.md`
- Modify: `agent-layer/templates/agents/README.md` (list it)
- Test: `agent-layer/scripts/test_agent_templates.py`

**Interfaces:**
- Consumes: `ana issue new` with the skeleton (Task 5), `ana issue backlog` from its own run (Task 4), `ana issue eval-freeze` (Task 2).
- Produces: frontmatter `name: issue-writer`, a `description`, `enabled: true`, `triggerAssigned: true`, engine and fallbacks copied from the worker template, no `allowedTools`. The prompt covers spec section 7 and must contain these phrases, which the test asserts: `## This project`, `In a session`, `Unattended`, `Decided by the writer — please confirm`, `ana issue backlog <id>`, `ana issue eval-freeze <id>` (the writer re-freezes when it changes the eval of an item already in progress), `one question` (it returns questions to the coordinator, each with options and a recommendation), and a rule that it never writes code or edits files outside `.ana/issues/`.

- [ ] **Step 1: Write the failing test** `test_issue_writer_template()`: the file exists; `frontmatter()` gives `triggerAssigned: true` and no `allowedTools`; every phrase above is present. Add it to `main()`.
- [ ] **Step 2: Run** `/opt/homebrew/bin/python3 agent-layer/scripts/test_agent_templates.py`. Expected: FAIL, missing file.
- [ ] **Step 3: Write the template**, following the worker template's layout (role line, `## This project`, `## Steps`).
- [ ] **Step 4: Run** the templates test and `autopilot/test_autopilot.py`. Expected: both pass.
- [ ] **Step 5: Commit** `feat(templates): add the issue-writer agent`.

### Task 8: The `coordinator` agent template

**Files:**
- Create: `agent-layer/templates/agents/coordinator/agent.md`
- Modify: `agent-layer/templates/agents/README.md`
- Test: `agent-layer/scripts/test_agent_templates.py`, `autopilot/test_autopilot.py`

**Interfaces:**
- Consumes: `ana issue coordinate`, `ana issue mine` (Task 3); `ana issue ready`, `ana run <project> worker --issue <id>`; `agt inbox list --kind ask --state open --project <p> --json` and `agt inbox answer <id> --value <token> --via chat`; `ana runs --poll --json`.
- Produces: frontmatter `name: coordinator`, `description`, `enabled: true`, no `triggerSchedule`, no `triggerAssigned`, no `engine`, no `allowedTools`. The prompt covers spec 5.2–5.5 and must contain, asserted by the test:
  - `never edits project code`;
  - `handful of tool calls`;
  - `ana run <project> worker --issue <id>`;
  - `ana issue coordinate <id>`;
  - `ana issue mine`;
  - `--via chat`;
  - `At the start of each reply`;
  - a background-watch paragraph naming `ana runs --poll`, marked as for harnesses that can wait in the background;
  - `only reads` (outside its own project);
  - `issue-writer`, as the subagent it briefs.

- [ ] **Step 1: Write the failing tests:** `test_coordinator_template()` in the templates test (frontmatter keys absent as listed, phrases present); in `test_autopilot.py`, a test that copies the template into a temp project, `load_agents` gives it no problems, a tick never fires it, and `autopilot subagents sync` writes `.claude/skills/coordinator/SKILL.md`.
- [ ] **Step 2: Run** both test files. Expected: FAIL, missing file.
- [ ] **Step 3: Write the template.**
- [ ] **Step 4: Run** all three test files. Expected: all pass.
- [ ] **Step 5: Commit** `feat(templates): add the session coordinator agent`.

### Task 9: Worker, reviewer and project manager read the new shape

**Files:**
- Modify: `agent-layer/templates/agents/worker/agent.md`, `agent-layer/templates/agents/reviewer/agent.md`, `agent-layer/templates/agents/project-manager/agent.md`
- Test: `agent-layer/scripts/test_agent_templates.py`

**Interfaces:**
- Consumes: `ana issue eval-check <id>` (Task 2); the shape (Task 5).
- Produces, each asserted by `test_new_shape_in_role_templates()`:
  - **Worker:** before `ana issue review`, it runs every `## Eval` check, fixes failures, and reports each check by id in its `## Work` report, with evidence named by check id (`E-3-`). Old items keep their done criteria. Phrases: `## Eval`, `by check id`, `never edit the ## Eval section`.
  - **Reviewer:** it runs `ana issue eval-check <id>` and fails a `changed` result with no logged re-freeze. It grades each check, re-running where it can. It fails anything built from `## Out of scope`. It does not use `--approve` while a `manual` check it could not run remains. For a `test` check it runs the test on the base branch where cheap. Phrases: `ana issue eval-check <id>`, `Out of scope`, `manual`, `base branch`.
  - **Project manager:** when `.ana/agents/issue-writer/agent.md` is enabled, it hands a thin item to it (`ana issue ready <id> --assignee issue-writer`, also on its weekly visit) instead of writing done criteria. It checks new-shape items against the `ana-project` rules. Phrases: `--assignee issue-writer`, `Decided by the writer`.
- [ ] **Step 1: Write the failing test.**
- [ ] **Step 2: Run** the templates test. Expected: FAIL on each missing phrase.
- [ ] **Step 3: Edit the three templates**, keeping every phrase the existing template tests assert.
- [ ] **Step 4: Run** all three test files. Expected: all pass.
- [ ] **Step 5: Commit** `feat(templates): worker runs the eval, reviewer grades against it, manager hands thin items to the writer`.

### Task 10: The rules in the `ana-project` skill and the main design

**Files:**
- Modify: `agent-layer/skills/ana-project/SKILL.md` ("What makes a good issue")
- Modify: `docs/autonomous-backlog-design.md` (section 3 table: the two agents; section 4: a pointer to the spec for the new item shape)

- [ ] **Step 1: Add** spec 6.2's rules under "What makes a good issue", as a new-shape paragraph after rule 3: requirements and checks cover each other; checks give pass or fail without judgment; the eval scales with `size`; writer decisions and open questions keep an item out of `ready`; `manual` checks keep approval with Tiago; old items keep `**Done criteria:**`.
- [ ] **Step 2: Add** the design-doc pointers (one table row for `coordinator` and `issue-writer` under `agents/<name>/agent.md`, one sentence in section 4 naming the spec).
- [ ] **Step 3: Run** `/opt/homebrew/bin/python3 agent-layer/scripts/test_ana_protocol.py`. Expected: pass.
- [ ] **Step 4: Commit** `docs: new item shape rules in the ana-project skill; point the main design at the coordinator spec`.

### Task 11: Pilot in ana (not committed: `.ana/` is gitignored)

- [ ] **Step 1:** `ana agent add coordinator` and `ana agent add issue-writer` in ana. Set `enabled: true` in both copies.
- [ ] **Step 2:** For worker, reviewer and project-manager, run `ana agent drift <name>`. Bring in the Task 9 changes by hand, then `ana agent caught-up <name>`.
- [ ] **Step 3:** `autopilot/autopilot subagents sync`. Check that `.claude/skills/coordinator/SKILL.md` and `.claude/agents/issue-writer.md` exist.
- [ ] **Step 4:** `ana validate`. Expected: no new problems.
- [ ] **Step 5:** Tell Tiago that `ana service install` is waiting, because the daemon imports `ana_items.py`. Run it only on his go-ahead.
- [ ] **Step 6:** First real use, with Tiago: `/coordinator` in a fresh ana session. File one small item through the issue writer, hand it off, and watch it reach review.
