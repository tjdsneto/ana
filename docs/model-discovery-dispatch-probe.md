# Model discovery, dispatch diagnosis, and the real probe

Before you edit an agent's `engine`, `model` or `fallbacks`, run the checks in order. They answer,
without launching the agent's actual task: *which models does each harness accept*, *what would the
daemon launch for this agent, and why*, and *does one chosen candidate actually generate*.

```text
agt models                                      # 1. what each harness accepts (Agent Tools)
ana dispatch test <project> <agent>             # 2. the candidates, in order, and the skip reasons
ana dispatch test <project> <agent> --probe --model ENGINE/MODEL   # 3. one real, throwaway generation
ana dispatch run [agent] <engine/model> <prompt…>  # 4. run this project's agent under a model, for real
ana validate                                    # 5. is this project's .ana/ sound
```

Model discovery and the raw probe live in Agent Tools (`agt models`), because harness/account
knowledge is generic, not Ana-specific. Ana keeps the dispatch semantics: the read-only selection
walk, the real agent test dispatch, and `.ana/` validation.

None of these changes the daemon's state, cooldowns, items or agent definitions. None prints or
stores credentials. A catalog entry says a harness *accepts* a model id, never that quota remains.

## 1. `agt models` (Agent Tools)

Lists, per engine, the models its harness accepts, with a human and a JSON form (`--json`), the
resolved binary, the query source and the capture instant. It is paginated with `--limit` /
`--offset`. It serves the cache when present, queries live on a cache miss or with `--refresh`; the
cache lives in `~/.local/state/agent-tools/models.json` and records `live: false` for a cached read,
so a cached answer is never mistaken for a fresh one. It supersedes the hand-maintained
`modules/tool-registry/models.tsv`.

| engine | discovery method |
|---|---|
| `cursor` | `agent models` (the account's models, including effort variants) |
| `codex` | `codex app-server --stdio` JSON-RPC `model/list` |
| `claude` | the Claude Code SDK control `initialize` response |
| `deepseek` | authenticated `GET https://api.deepseek.com/models` (the key is read into memory only) |

Aliases versus canonical ids: Claude Code's catalog entries are *picker aliases* (`opus`, `sonnet`);
the canonical model id appears only in the run's `modelUsage`. Codex and DeepSeek entries are
canonical ids you pass to the engine as-is. The catalog records this as `id_kind`.

## 2. `ana dispatch test <project> <agent>`

Reads `.ana/agents/<agent>/agent.md` and the project's `autopilot.engines` filter, then reuses the
daemon's real selection and command assembly (`choose_launch` / `build_command`). For each candidate
in order it shows the resolved executable, the model, and the reason it is skipped — engine not
configured, not allowed by the project, unavailable, or still inside an exhaustion hold. It runs on
a throwaway copy of the daemon state, so it cannot clear or rewrite cooldowns.

`ana run … --dry-run` already exists but only prints the command; it proves neither the catalog nor
that a candidate can generate. This step is the catalog-and-selection view, not a generation test.

## 3. The real probe (explicitly opt-in)

`ana dispatch test … --probe --model ENGINE/MODEL` delegates to `agt models probe ENGINE/MODEL`: one
candidate in a throwaway session with a harmless prompt and tools disabled where the harness supports
it. The candidate is named explicitly; the command refuses to probe a fallback silently. It reports
the harness, the requested model, the model the engine actually reported (or “not reported”), the
response, exit/error/timeout, and a failure classification. It never loads or runs the agent's task,
and it never hands the agent its production tools or credentials — the probe's isolation (cwd, tools,
throwaway session) is part of the output.

`--workdir <dir>` keeps the probe's `output.json` / `stderr.log` for a supervised smoke test; the
default is a temp directory. A supervised smoke test records what was *actually* exercised — a fake
executable proves the plumbing, not real generation.

## 4. `ana dispatch run [agent] <engine/model> <prompt…>`

The strongest check: it actually runs *this project's* agent under exactly `ENGINE/MODEL` with your
instruction. If an agent is named, its role is kept and the prompt is appended as the task, so it
tests the agent as configured (tools, guard rules, boundaries). Without an agent, it is a bare prompt
under that model. No items are taken, no fallback chain runs, and the model is used exactly as given;
a `manual test` run is recorded with a report so the result is inspectable. `--dry-run` prints the
command first, and `--dir` names the project when the current folder is not inside one.

## 5. `ana validate`

One pass over a project's `.ana/`: settings shape, every agent's required frontmatter and value
validity, every item's required fields, duplicate ids, split/`parent`/`dependsOn` references,
`assignee`/`dispatchAfter` validity, and whether the boundaries and rules file are present and current.
It exits non-zero when anything is wrong, so it can gate a dispatch; `--json` is for scripting.

## DeepSeek: `claude-deepseek` today, native `dsh` is separate work

Ana maps the engine `deepseek` to `claude-deepseek` — Claude Code pointed at the DeepSeek API — so it
uses Claude Code's protocol and flags, and `[1m]` is a Claude Code context suffix, not a DeepSeek API
model id. The native `dsh` harness is installed but has no ana adapter yet: the dispatch diagnostic
says so (`… has no ana adapter yet`) instead of emitting incompatible Claude flags or claiming native
support. Building a `dsh` adapter and rolling it out is separate work from this CLI.
