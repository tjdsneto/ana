# Session coordinator, requirement and eval sections, and the issue writer — design

*From the brainstorm on 2026-12-13, drawing on DeepSeek's Super-agent prototype and the AI LABS video that adapted it to Claude Code (research notes: `tmp/deepseek-super-agent-vs-ana.md`, `tmp/video-agent-team-dissection.md`, gitignored). Decisions marked "Tiago" were his in that session; everything else is the brainstorm's proposal, marked as such, and open to his correction. Nothing is built.*

## 1. Why

Tiago works in several interactive sessions at once. Each one both talks with him and does the work: it reads files, runs tests and edits code in the same context it uses to discuss and decide. That spends the session's tokens and context on work, and leaves him juggling sessions that are each half conversation, half build. DeepSeek's Super-agent makes the same diagnosis (a person can follow three to five active sessions) and answers it by splitting the two jobs: one agent talks, others work.

For ana that split belongs in Tiago's interactive sessions, not in the autopilot. The daemon already routes without a model, and its agents already work on items in isolated worktrees and report through items and the inbox. What is missing is a way for a session he talks in to hand work to those agents and follow it, instead of doing it.

Handing work off only works when the work is written down well enough that the agent doing it never has to come back and ask. Today items are often filed thin (0115, the run-notices item, has an empty Summary), the project manager fills gaps days later, and the reviewer works out how to check each done criterion on every review. The video's ticket format (a requirements file and an eval file per ticket, written through an interview) is a stronger version of ana's done criteria. This design brings it into the item file and gives the writing to an agent.

## 2. Goals, non-goals, anti-goals

**Goals**

1. A session Tiago talks in can take the role of coordinator: it talks and decides with him, turns decisions into items, hands the work to ana agents, follows it, and brings questions and results back to him. It does not do the work itself.
2. An item carries numbered requirements and an eval: a procedure anyone can run to get a pass or fail on each requirement without judging for themselves.
3. An issue-writer agent drafts those sections, both for a coordinator (which interviews Tiago) and unattended (for thin items other agents filed).
4. The worker runs the eval before handing to review; the reviewer grades against it.
5. All of it works on every harness ana drives, with any model, as far as each harness allows (section 9 says where it does not yet).

**Non-goals**

- No change to how the daemon dispatches or routes. (Tiago: "for ana agents being dispatched by the ana daemon, what we have now is probably good enough.")
- No long-lived or cloud router, no router polling, no intake of GitHub or chat events, no steering of a running worker mid-run. Those were the rest of DeepSeek's design; Tiago scoped this to interactive sessions.
- No single coordinator across all projects by default (Tiago: per session).
- No per-item folders (Tiago: sections in the single item file).
- No agent teams (agents talking to each other while they work): Claude Code only, so not harness-agnostic.
- No mid-run watchdog (the video's quiet / running long / off track checks).

**Anti-goals** (failure even if it technically works)

- The coordinator ends up doing the work anyway, a little at a time, so the session is as heavy as before.
- A one-line fix needs a page of eval. Ceremony that scales with nothing makes people skip it.
- Tiago is asked more questions than before. The interview replaces later questions; it must not add to them.
- The worker can pass review by changing what the eval asks.

## 3. Constraints

- The daemon and the agent layer are Python 3 standard library only; tests are plain scripts that exit non-zero on failure (`CLAUDE.md`).
- The daemon never judges (design section 10a). Every judgment here happens in an agent.
- Agents the autopilot dispatches may not change ana agents or skills (agent-guard). Tiago's own sessions may.
- A later change to an agent template never reaches a project's copy by itself (`agent-layer/templates/agents/README.md`); rollout goes through `ana agent drift` / `caught-up`.
- `.ana/` is gitignored in ana, so nothing here may rely on git history of item files.
- Any file edit counts (design section 10a): an item can become `ready` by hand, not only through `ana issue ready`.
- Boundaries: a coordinator session is attended; a run it starts with `ana run` is unattended (`ANA_RUN_DIR` is set) and follows both boundary sections.

## 4. Approaches considered

| Decision | Options | Picked | Why |
|---|---|---|---|
| Where the "talk vs work" split lives | (a) the autopilot gets an LLM router fed by events; (b) the interactive session takes a coordinator role | (b), Tiago | The pain is juggling interactive sessions; the daemon's dispatch is good enough |
| One coordinator or one per session | (a) one for every project, always the same conversation; (b) per session | (b), Tiago | Fits how he works; no coordinator exists when no session does. It may still look outside its session to follow work |
| What the coordinator is | (a) a standalone skill; (b) an ana agent file like the others | (b), Tiago | Its way of working is described in an `agent.md`, installed and versioned like every other ana agent |
| How it hands off work | (a) always `ana run`; (b) always a subagent; (c) mixed | (c), Tiago | Code work gets a worktree, the agent's own (cheaper) engine and the review flow; short read-only asks come straight back without waiting on a run |
| Where requirements and eval live | (a) sections in the item file; (b) a folder per item with `eval.md`, `results.md`, `evidence/` | (a), Tiago | Every ana project gets it with no protocol migration; folders stay possible later. Freezing the eval, the folder's main advantage, is done with a fingerprint instead (section 6.3) |
| Who writes them | (a) template and rules only, the filer does it; (b) an issue-writer agent plus the template and rules; (c) a standalone skill in the calling session | (b), Tiago | Only (b) keeps the talking session light and also fills in thin items agents filed unattended |

## 5. The coordinator

### 5.1 What it is

A standard ana agent, `coordinator`, with a template in `agent-layer/templates/agents/coordinator/agent.md` (Tiago: an ana agent file; proposal: a template every ana project can add with `ana agent add coordinator`, like the others). It has no `triggerSchedule` and no `triggerAssigned`, so the daemon never starts it; the loader already accepts an agent with neither (it only fires on a schedule or an assignment). It also needs no `engine` key: the loader reads a missing one as `claude`, and nothing launches this agent through it. It exists only while a session plays it. When the session ends there is no coordinator; work it started keeps going through items, runs and the inbox, and the next session's coordinator picks up by reading the items, since the state lives there and not in its context.

A session takes the role the way it takes any ana role today: `/coordinator` in Claude Code or Cursor (the generated slash entry), the generated skill in DeepSeek Harness. Codex and Antigravity get ana agents only as subagents a session can start, not as a role the main session takes; section 9, C1.

### 5.2 What it does

1. **Talks and decides with Tiago**, following the `conversation` skill (cards, two at a time, the reply ending). Discussion, design and decisions happen here.
2. **Turns decisions into items.** It runs the interview itself (interviewing is talking): one question at a time, options with a recommendation first, until nothing that would change what Tiago sees or gets is left to guess. It hands the issue writer a brief as a subagent and relays the writer's questions back to him (section 7).
3. **Hands off work**, mixed (Tiago):
   - Anything that changes code: the item exists and has its sections; the coordinator makes it `ready` for the worker (`ana issue ready <id>`) and starts the worker on it now (`ana run <project> worker --issue <id>`). The worker runs on its own engine and fallbacks in its own worktree, and the normal review and ship flow follows.
   - Read-only or short asks (research, checking a diff, a quick look at how something works, drafting an item): a subagent of the session, whose answer comes straight back.
4. **Follows the work** through the ana CLI: item state and its `## Log` (`ana issues`, `ana issue status`), runs (`ana runs`), the reviewer's verdict. It may look outside its session to do so: runs the daemon started, items in other registered projects (Tiago). Outside its own project it only reads; it files items and starts runs only in the project its session is in (builder-check call).
5. **Brings questions and results back** for the items it owns (5.4). A run it started asks through the inbox, because the run is unattended. The coordinator shows each open question on its items as a card in chat, and records Tiago's chat answer with `agt inbox answer <id> --value <token> --via chat` (proposal). Results come back as a line in its reply: what finished, what passed or failed review, what waits on him.

### 5.3 What it does not do (proposal)

- It never edits project code, never runs a test suite, never starts a dev server. The only files it writes are item files, and only through `ana issue` commands.
- Short reads are fine (a file, a grep, an item). Anything that would take more than a handful of tool calls goes to a subagent or a run.
- It does not answer an agent's inbox question for Tiago. It relays.
- It does not approve, ship or merge. Those stay with Tiago and the shipper, as today.

### 5.4 Which items are its own, and when it reports (Tiago)

**Ownership: each coordinator owns the items it hands off.** Tiago runs several sessions in one project at once, so following everything in the project would put the same question in front of him in two sessions, and two sessions could relay answers to one entry.

- When a coordinator hands an item off (drafted by the issue writer, or made ready and started), it records its session id on the item, in a frontmatter key, through an `ana issue` command that logs it. The key's name and the command are the builder's; the session id comes from the harness (the registry already names each engine's session variable).
- It shows questions and reports results only for items that carry its own session id.
- A later session adopts an item when Tiago points it at one ("pick up the run-notices item"). Adopting re-records the session id, and the item's log says who took it over.
- An item whose session has ended waits until it is adopted. Its inbox questions still reach Tiago through the inbox, as today.

**Reporting: at every turn, and live where the harness can wait.**

- At the start of each reply, the coordinator checks its items and runs, and leads with a progress board of its items in flight, even when nothing changed (Tiago, 2026-12-15, ana 0174), then with what changed. This works on every harness, but it is silent while Tiago is away from the session.
- The board's facts are computed, not judged: `ana issue mine` gives each item its step (the agent whose turn it is: worker, reviewer, Tiago's approval when the ship mode needs it, shipper), the run on it against that agent's usual time (the median of its last 10 finished runs in the project, known from 3), the steps and agent minutes left, and a stuck reason when the run has run more than 10 minutes longer than that agent's longest of its last 10 finished runs, or more than 60 minutes whatever its history (Tiago, 2026-12-15: twice the median flagged 11-12% of normal worker runs; this rule flagged 0-7% over ~1,400 runs and catches a hung run within about an hour), or the last run of that agent on the item failed or was lost and none is running. A silent run cannot be seen: a running Claude run writes nothing to `output.json` until it ends.
- On a harness that can keep a command waiting in the background and wake the session when it prints (Claude Code today), the coordinator also keeps two watches: `ana issue mine --poll --json` on its own items, which prints on each change of step, run, stuck reason or inbox entry and on a 15-minute heartbeat while nothing changed, and the inbox poll for questions. It reports each change, raises a stuck item at once, and on a heartbeat says in one line per item that the work is still going and what is left. One wake costs a little context.
- Elsewhere, the board at each turn is the only report.

### 5.5 Following up on work already handed off

A reviewer fail goes back to the worker through the normal flow (`ana issue verdict <id> fail`), with no coordinator action. For a quick question to an agent's last session, `ana ask <project> <agent> "<question>"` resumes it; whether it picks the right session when an agent has several recent runs is unverified (section 9, C3).

## 6. The item's requirement and eval sections

### 6.1 Shape (Tiago: sections; the headings are a proposal)

```
# NNNN — <title>

**Summary:** what changes, in one or two sentences.

## Why
Why this is wanted, and why it is its own item.

## Requirements
- R-1: <what must be true when done>
- R-2: …

## Out of scope
- <what this item must not do or touch>

## Affected areas
- <file or area>: <what changes there>

## Decisions
**Agreed with Tiago**
- <decision>
**Decided by the writer — please confirm**
- <decision, with the recommended default the writer took>

## Eval
**Setup:** what to prepare before checking (a baseline, test data, a port).

**Checks**
- E-1 (covers R-1, R-2) · <type: command | test | page | manual> · Steps: <exact steps> · Expected: <exact result>
- E-2 …

**Edge cases:** <the unusual cases a check covers, or why none apply>

**Done:** every check passes, and nothing under Out of scope was built.

**Open questions:** <only while the item is not ready>
```

`ana issue new` writes this skeleton instead of today's bare `**Summary:**` line, but only in a project whose `issue-writer` agent is enabled; elsewhere it stays as today, so projects that have not caught up do not get empty sections their agents ignore (builder-check call). An item is in the new shape when it has a `## Eval` heading; the rules and validation below apply only to those.

### 6.2 Rules (added to "What makes a good issue" in the `ana-project` skill)

- Every requirement is covered by at least one check, and every check names the requirements it covers.
- A check gives a pass or fail without the person running it having to judge: exact steps, exact expected result. A check that needs a human's taste says so (`manual`) and says what to look at.
- The eval scales with the item. A size-1 item may have one requirement and one check. The size points already on items say how big the item is; a page of eval on a one-line fix is the anti-goal (proposal).
- An item with open questions, or with anything under "Decided by the writer — please confirm", is not `ready` until Tiago confirms or overrules it. Confirming moves the line under "Agreed with Tiago" (proposal).
- A `manual` check is one only a person can judge. When the reviewer could not run one itself, it may not approve the item (`--approve` in ship mode): the item waits for Tiago's approval, as it does when the project is not in ship mode (builder-check call; stricter than today, never looser).
- Old items keep their `**Done criteria:**`. Every agent reads either shape; nothing rewrites existing items.

### 6.3 Freezing the eval

When work starts on the item (`ana issue take` or `ana issue start`), the command records a fingerprint of the `## Eval` section in the item's frontmatter, if it has none yet. It is recorded only when the worker takes the item or an interactive session starts it, and only once the eval has at least one check; a take by another agent (the project manager, the issue writer) records none, because the eval may not be written yet. Later takes (after a review fail, a shipper hand-back, a hand-over to the project manager) keep it. Work starts there rather than at ready because an item can become ready by hand but work starts through a command (proposal; builder-check call on the details).

A deliberate change to the eval after work started (Tiago corrects it, the coordinator relays a new decision, the issue writer answers a question) re-records the fingerprint through its own `ana issue` command, which logs who did it. The worker never runs that command.

The reviewer compares the section with the fingerprint. A changed eval fails the review, with no exception: a deliberate change is re-recorded before review, by anyone but the worker, and then reads as unchanged. An item with no fingerprint (started before this existed, or taken before its eval had checks) is graded as today, and the review says so.

The fingerprint covers what the eval asks, not the test code a check runs; the worker usually writes those tests. For a `test` check, the reviewer judges the test's strength as it does today and, where it is cheap, runs it on the base branch, where it should fail or not exist (builder-check call).

### 6.4 Validation

`ana validate` and the index flag, without blocking anything (proposal): a requirement no check covers; a check naming a requirement that does not exist; a ready item in the new shape with no `## Eval`; a ready item with writer decisions unconfirmed.

## 7. The issue writer

A standard ana agent, `issue-writer`, template in `agent-layer/templates/agents/issue-writer/agent.md`, `triggerAssigned: true`.

**In a session**, the coordinator starts it as a subagent with a brief: what Tiago wants and why, the decisions already made, the project. The writer:

1. Splits the request into items if it holds more than one change ("What makes a good issue": one change, ships on its own).
2. Reads just enough of the code and docs to write precise sections: the conventions the change must follow, the files it touches. Short, not an audit.
3. Drafts the sections into the item files (`ana issue new`, then edits the body).
4. Returns, as its final message, the items it wrote and every question it could not settle, each with the options and its recommendation.

The coordinator asks Tiago those questions and sends the answers back to the writer (a fresh subagent call with the item and the answers), until nothing is left to guess.

**Unattended**, the daemon starts it like any item-triggered agent, on an item assigned to it. Who assigns to it (proposal): the project manager, for a thin item it would otherwise fill in itself ("Unclear what to build, or no done criteria" in its prompt), when the project has the issue writer enabled; visual-bug-finder and other agents that file items. The writer cannot interview anyone, so it takes the recommended default for every open choice and lists it under "Decided by the writer — please confirm". When it is done it puts the item in `backlog` (`ana issue backlog <id>`), not a hand-back: a hand-back would make the item `ready` again, which its unconfirmed decisions forbid, and would add to the hand-over count (the default limit of 3 is reached by worker → project manager → writer → back). Writer decisions then reach Tiago through the project manager's next plan, which is where backlog items are argued for anyway. Whether `backlog` also resets the hand-over count is for the builder to confirm (builder-check call).

On its weekly visit, the project manager may hand a thin backlog item to the writer (`ana issue ready <id> --assignee issue-writer`) instead of filling it in itself. That is a change to its template, which today forbids state changes on assessment.

## 8. Changes to the worker, reviewer and project manager

- **Worker:** before handing to review, runs every check in the item's `## Eval`, fixes what fails, and reports each check's result in its `## Work` report, with evidence named by check id (`E-3-…`). For an old item, the done criteria as today.
- **Reviewer:** grades against the eval: each check, re-run where it can be, the eval fingerprint, and "nothing under Out of scope was built". For an old item, the done criteria as today.
- **Project manager:** hands thin items to the issue writer when the project has one enabled, instead of writing done criteria itself; checks new-shape items against the rules in 6.2 when it assesses.

These are template changes. Each project's copy picks them up through `ana agent drift` and `caught-up`; ana's own agents first, as the pilot (proposal).

## 9. Open points

- **C1. Taking the role on Codex and Antigravity.** Cursor takes an ana role the same way Claude Code does: a generated slash skill (0214). Codex and Antigravity still install agents only as subagents. The coordinator needs the main session to take the role: a generated skill, a rules file, or a one-line "load this role" prompt, per harness. Which mechanism each of those two supports is unverified.
- **C2. Runs the coordinator starts and the budget.** `ana run` launches "now, ignoring schedule and intensity". Whether those runs should still pass the budget check, and whether they count as autonomous spend or as Tiago's own use, ties into O2 and O4 of the main design.
- **C3. `ana ask` and the right session.** It resumes an agent's latest session; with several recent runs of one agent, it may resume the wrong one.
- **C4. The coordinator's `engine` key.** Resolved by the builder check: a missing `engine` is read as `claude`, so the coordinator's file leaves it out.
- **C5. Inherited or copied** (O7 of the main design): whether `coordinator` and `issue-writer` are added per project with `ana agent add`, as proposed, or inherited by every project.

## 10. Left to the builder

The exact section headings and the skeleton's wording; the fingerprint's form and where in frontmatter it sits, and the name of the re-record command; the ownership key's name, and the commands that record it and adopt an item; how the coordinator lists the inbox questions for its items (`agt inbox` filters); the background watch on Claude Code; validation messages; prompt wording for both agents; tests for `ana issue new`, `take`, `start`, `backlog`, `validate` and the index.
