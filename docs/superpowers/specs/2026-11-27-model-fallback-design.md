# Model fallback — design

Approved by Tiago on 2026-11-27. The walk and the failure phrases were each approved in this session. This spec is the source for that behavior. The weekly burn cap in `docs/autonomous-backlog-design.md` (open point O4) is a different check and stays open.

## What it does

An agent names an ordered list of models. Before every dispatch the daemon asks `agt budget` about each model and starts the first one the tool allows. It does not infer from one answer to another: a full window on the first Claude model does not, by itself, skip a second Claude model. The daemon asks about the second one too.

When a run fails because that model's account window is used up, the daemon marks that model out and continues the list. A crash, a missing report, or a prompt that is too long keeps today's retry of the same model.

## The list

Agent frontmatter stays flat `key: value` lines. The primary stays `engine` and `model`. A new key, `fallbacks`, is comma-separated, like `allowedTools`. Each entry is `engine/model`, split on the first slash. The model is the rest, so a model id may contain further slashes.

```
engine: claude
model: claude-opus-5-5
fallbacks: claude/claude-sonnet-5-5, codex/<model id>
```

`<model id>` is whatever that engine accepts. This spec does not choose a Codex model id.

An empty or absent `fallbacks` means today's behavior: one model. A repeated `engine/model` pair is ignored. An entry that is not `engine/model` is an agent problem, and the agent is skipped the way a bad cron line is. `fallbacks` is added to the set of known agent keys.

The candidate list is the primary pair, then each fallback. A missing primary `engine` is `claude`, as today. A primary with no `model` is still sent to the engine with no `--model`.

## The walk

The walk runs for every dispatch: a scheduled run, an item run, an assigned run, and `ana run`. `ana ask` keeps the primary model and does not walk.

For each candidate, in order:

1. Skip it when its engine has no command in `config.json`, or when the project's `engines` list is set and does not include it. Try the next candidate.
2. Ask `agt budget` about that engine and model.
3. If the model is marked out (below), fold this answer into the mark. A mark that is still in force skips the candidate even when the answer is `available`.
4. `unavailable` skips this candidate for this decision only. The daemon does not remember a budget `unavailable`. The next decision asks again.
5. `available` or `unknown` launches this candidate. The run's `meta.json` and the `run.start` log record the engine and model actually started.

`unknown` covers a model the tool cannot read, a missing `agt`, a non-zero exit, and any output that is not one of the three words. The daemon launches it, unless that model is already marked out from a window failure. A marked model is not launched on `unknown`. The failure rule below is what catches a limit the tool did not see.

When every candidate is skipped, the decision is `wait`. That wait does not increment the agent's failure count. The reason names each candidate and why it was skipped, so a later "why didn't this model run?" has an answer.

A tick asks the tool once per candidate it reaches. The tool, not the daemon, is responsible for not starting a fresh usage read for every call in the same minute. The daemon does not cache percentages and does not read `/usage` itself.

## A token-window failure

After a run that did not finish cleanly (today's `failed` outcome: non-zero exit, or exit 0 with no report, or the process gone), the daemon reads that run's `output.json` and `stderr.log`.

Window phrases are checked first. A prompt-too-long phrase counts only when no window phrase matched, so a line that says it hit a token limit is a window failure.

It is a token-window failure when any of these match, case-insensitive:

- a JSON `error` (or `error` inside the output object) equal to `rate_limit` or `rate_limit_error`
- the text contains both `hit your` and `limit`
- the text contains `rate limit` or `usage limit`

These are the phrases the session board already treats as out of tokens (`claude_interrupt_reason` in agent-tools). The daemon copies the phrases. It does not import the registry.

A prompt that is too long is not a token-window failure. These phrases stay an ordinary failure: `prompt_too_long`, `prompt is too long`, `context_length`, `maximum context`, `token limit`, `too many tokens`. A crash or any other text stays an ordinary failure too.

Codex uses the same phrases on its own output. Wording that matches none of them is an ordinary failure until a phrase is added.

On a token-window failure, in the reap that notices it, before the tick decides the next launch:

- The run stays `failed` in its record. `meta.json` and `run.end` gain `limit: "window"`.
- Classification happens before the failure count is updated. A token-window failure does not increment it.
- `lastItems` for that agent is removed, so the unchanged-items hold does not block the next model.
- The model is marked out.
- The same tick then runs the walk. It may dispatch the next candidate.

A reset time is taken from the same text when it matches `resets <Mon> <D> at <H>:<MM><am/pm>` or `resets <Mon> <D> at <H><am/pm>` (the shapes `claude-budget` already parses), or Codex's `try again at <Mon> <D>, <YYYY> <H>:<MM> <am/pm>`. No match means there is no reset time. The clock is read as a local time with no timezone, because the message names none.

## What is remembered

The mark lives in the daemon's `state.json`, under `exhausted`, keyed by `project/agent` and then `engine/model`. It survives a restart. Each mark stores `at` (when the failure was reaped), `until`, and `sawUnavailable`.

`until` is the parsed reset time when there is one, otherwise five hours after `at`.

On a later walk, the budget answer updates the mark:

- `unavailable` sets `sawUnavailable`.
- `available` clears the mark when `now` is at or past `until`, or when `sawUnavailable` is set, and this candidate may launch.
- `unknown` does not clear the mark and does not launch the model. A passed `until` is not a budget read.

While the mark is in force and the answer is `available` before `until`, the model stays out. This is what stops a tool that keeps saying `available` from starting the same model on the next tick. After `until`, the same `available` answer is what lets it run.

## Launch

The chosen pair is passed into the existing command builder for that one run. The agent file is not rewritten. `--model` is the candidate's model. The engine command is `config.json`'s `engines` entry for the candidate's engine.

`engines.codex` is `codex exec` (added 2026-11-27). A candidate whose engine has no command is still skipped at step 1.

## The budget command

`config.json` gains `budget`, an argv prefix, default `["agt", "budget"]`. Tests replace it with a fake, the same way they replace `engines`.

The daemon runs:

```
agt budget available --engine <engine> --model <model>
```

Exit 0 and a first line of `available`, `unavailable`, or `unknown`. An optional second line `reset=<epoch>` is recorded in the decision reason and is not stored. Anything else is `unknown`.

That contract is agent-tools issue 15. The daemon is built against it. A tool that does not have `available` yet answers `unknown`, and the failure rule covers a limit the tool missed.

## Tests

In `autopilot/test_autopilot.py`, with a fake budget command and a fake engine:

- No `fallbacks`: the primary model is launched, and the budget command is asked about it.
- Primary `unavailable`, fallback `available`: the launch uses the fallback model. The primary is asked first.
- Primary `unknown`: the primary is launched. The fallback is not asked.
- Every candidate `unavailable`: the decision is `wait`, and the failure count stays 0.
- An engine missing from `config.json`, and an engine excluded by the project's `engines` list, is skipped and the next candidate is tried.
- A repeated pair is asked once.
- A bad `fallbacks` entry skips the agent with a problem, and does not launch.
- Output containing `rate limit` marks that model out, does not increment the failure count, and the same decision pass launches the next candidate.
- Output containing `prompt is too long` increments the failure count and does not launch the fallback.
- An ordinary non-zero exit does the same as the prompt-too-long case.
- A mark whose `until` is in the future skips that model while the fake budget says `available`.
- A mark whose `until` is in the past follows an `available` answer, and stays in force when the answer is `unknown`.
- Output containing `try again at Nov 28th, 2026 10:57 AM` stores that time as the hold.
- `unavailable` and then `available` on a later decision clears the mark early.
- `ana ask` uses the primary model and does not call the budget command.

## Follow-up this plan includes

The Codex agents that were on `gpt-6-astra` run `gpt-6.2-sol`, with `fallbacks: cursor/claude-opus-5-5-medium`. Am-videos keeps Claude Opus as the primary and falls back through `codex/gpt-6.2-sol`, then that same Cursor Opus. `claude-opus-5-5-medium` is the Cursor id for plain Opus 5.5, not Fable. The Cursor command is `agent` (`agent -p`), added to `config.json` on 2026-11-27. A project whose `engines` list omits `cursor` skips the fallback.

## Out of scope

- The weekly 40% cap (O4), intensity model tiers, and any burn projection.
- Changing generated chat subagents. They keep the primary model.
- A web-app change. A run already shows the model it recorded, and `limit: "window"` rides on the existing run record.
