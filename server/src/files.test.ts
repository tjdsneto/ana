import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, symlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { describe, expect, it, vi } from "vitest"
import { compareIssues, enrichIssues, hasRules, issueLane, ISSUE_LANES, issueMetadata, matchesLaneFilters, matchesPick, projectIssueLanes, parseChangelog, parseFrontmatter, parseIdList, readAgentDetail, readAgents, readChangelog, readDriftFile, readIssueDetail, readIssueIndex, readProjectAgentOrigins, readProjectDetail, readProjectInfo, readRun, readRunDetail, readTemplates, readValidateFile, renderTemplate, resolveRunDir, runOutcome, usageFromOutput } from "./files.js"
import { readPricing } from "./pricing.js"

// readFileSync stays the real one; the spy only lets a test count which files a read opened.
vi.mock("node:fs", async (importOriginal) => {
	const actual = await importOriginal<typeof import("node:fs")>()
	return { ...actual, readFileSync: vi.fn(actual.readFileSync) }
})

// The paths readFileSync opened since the spy was last cleared, as base names.
function readsSince(): string[] {
	const calls = vi.mocked(readFileSync).mock.calls.map(([path]) => String(path).split("/").pop() ?? "")
	vi.mocked(readFileSync).mockClear()
	return calls
}

function project(): { name: string; path: string } {
	const path = mkdtempSync(join(tmpdir(), "ana-files-"))
	mkdirSync(join(path, ".ana", "runs"), { recursive: true })
	mkdirSync(join(path, ".ana", "agents"), { recursive: true })
	return { name: "proj", path }
}

function runDir(p: { path: string }, name: string, files: Record<string, string>): string {
	const dir = join(p.path, ".ana", "runs", name)
	mkdirSync(dir)
	for (const [file, text] of Object.entries(files)) writeFileSync(join(dir, file), text)
	return dir
}

describe("parseFrontmatter", () => {
	it("reads the flat subset ana_items.py writes, quoted or not", () => {
		const { meta, body } = parseFrontmatter('---\nid: "0007"\ntitle: "Quote \\"this\\": and"\nstate: ready\n# a comment\n---\n\nbody\n')
		expect(meta).toEqual({ id: "0007", title: 'Quote "this": and', state: "ready" })
		expect(body).toBe("\nbody\n")
	})

	it("reads backslashes the way ana_items.parse does", () => {
		// Each title line is what ana_items.dump writes for the value beside it.
		const cases: [string, string][] = [
			[String.raw`title: "C:\\Users\\x"`, String.raw`C:\Users\x`],
			[String.raw`title: "regex: \\d+"`, String.raw`regex: \d+`],
			[String.raw`title: "say \"hi\" \\ there"`, String.raw`say "hi" \ there`],
			[String.raw`title: "ends with a backslash: \\"`, "ends with a backslash: \\"],
			[String.raw`title: "both: \\\\ and \\\""`, String.raw`both: \\ and \"`],
		]
		for (const [line, value] of cases) {
			const { meta } = parseFrontmatter(`---\nid: "0001"\n${line}\nstate: backlog\n---\n\nbody\n`)
			expect(meta.title).toBe(value)
		}
	})

	it("passes text without frontmatter through", () => {
		expect(parseFrontmatter("plain\n")).toEqual({ meta: {}, body: "plain\n" })
	})
})

describe("runOutcome", () => {
	it("matches the daemon's rules", () => {
		expect(runOutcome({}, null, false)).toBe("running")
		expect(runOutcome({ ended: "x" }, null, false)).toBe("lost")
		expect(runOutcome({}, "1", true)).toBe("failed")
		expect(runOutcome({}, "0", false)).toBe("failed")
		expect(runOutcome({}, "0", true)).toBe("finished")
		expect(runOutcome({ trigger: "question from Tiago" }, "0", false)).toBe("finished")
		expect(runOutcome({ dirtiedMainCheckout: ["a.txt"] }, "0", true)).toBe("finished")
		expect(runOutcome({ dirtiedMainCheckout: ["a.txt"], mainCheckoutWrites: ["a.txt"] }, "0", true)).toBe("failed")
	})
})

describe("Cursor and Antigravity stream output", () => {
	it.each([
		{ engine: "cursor", inputTokens: 19656, outputTokens: 125, cacheReadTokens: 20480, durationMs: 7395 },
		{ engine: "agy", inputTokens: 26797, outputTokens: 101, cacheReadTokens: 22262, durationMs: 8676 },
	])("reads $engine usage, final result and cause across malformed lines", ({ engine, ...usage }) => {
		const p = project()
		const name = "20261214-133000-worker"
		const fixture = readFileSync(new URL(`../../autopilot/fixtures/${engine}-stream.jsonl`, import.meta.url), "utf8")
		const dir = runDir(p, name, {
			"meta.json": JSON.stringify({ agent: "worker", engine }),
			exit_code: "1\n",
			"output.json": "stdout warning\n" + fixture + '{"cut off":',
		})
		expect(usageFromOutput(dir)).toMatchObject(usage)
		const result = engine === "cursor"
			? "AMBER-1. Running `ls` next.AMBER-1\n\nPermission denied: Command blocked by permissions configuration"
			: "STREAM_PROBE_OK"
		expect(readRunDetail(p, name)).toMatchObject({ result, cause: result.replace(/\s+/g, " ") })

		writeFileSync(join(dir, "output.json"), fixture.trimEnd().split("\n").slice(0, -1).join("\n") + '\n{"cut off":')
		expect(usageFromOutput(dir)).toBeNull()
		expect(readRunDetail(p, name)?.result).toBeNull()
	})

	it("reports a nested Antigravity stream error", () => {
		const p = project()
		const name = "20261214-133000-worker"
		runDir(p, name, {
			"meta.json": JSON.stringify({ agent: "worker", engine: "agy" }),
			exit_code: "1\n",
			"output.json": '{"event":"init"}\n{"event":"result","result":{"status":"ERROR","errors":["rate_limit"]}}\n',
		})
		expect(readRunDetail(p, name)).toMatchObject({ result: null, cause: "rate_limit" })
	})
})

describe("readRun", () => {
	it("reads a run folder and refuses names that could leave .ana/runs", () => {
		const p = project()
		runDir(p, "20261124-100006-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", sessionId: "s1", ended: "2026-11-24T10:10:57" }),
			exit_code: "0\n",
			"report.md": "# Report\n",
			"output.json": JSON.stringify({ result: "Plan written." }),
			"stderr.log": Array.from({ length: 60 }, (_, i) => `line ${i}`).join("\n"),
		})
		const run = readRun(p, "20261124-100006-project-manager")
		expect(run).toMatchObject({ agent: "project-manager", exitCode: "0", outcome: "finished" })
		expect(run?.meta.usage).toBeNull()
		runDir(p, "20261124-102526-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", trigger: "question from Tiago" }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "0103", total_cost_usd: 0.11, num_turns: 1, usage: { output_tokens: 80, cache_read_input_tokens: 250000 } }),
		})
		const asked = readRun(p, "20261124-102526-project-manager")
		expect(asked?.outcome).toBe("finished")
		expect(asked?.meta.usage).toMatchObject({ costUsd: 0.11, outputTokens: 80, cacheReadTokens: 250000, turns: 1 })
		// A question that resumed a session costs the difference from the run it resumed.
		writeFileSync(join(p.path, ".ana", "runs", "20261124-100006-project-manager", "output.json"), JSON.stringify({ result: "Plan written.", total_cost_usd: 4.52, usage: {} }))
		runDir(p, "20261124-103000-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", trigger: "question from Tiago", resumedFrom: "20261124-100006-project-manager", usage: { costUsd: 4.63 } }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "ok", total_cost_usd: 4.63, usage: {} }),
		})
		expect(readRun(p, "20261124-103000-project-manager")?.meta.usage).toMatchObject({ costUsd: 0.11, sessionCostUsd: 4.63 })
		const detail = readRunDetail(p, "20261124-100006-project-manager")
		expect(detail?.result).toBe("Plan written.")
		expect(detail?.stderrTail?.split("\n")).toHaveLength(40)
		for (const bad of ["../../etc", "20261124-100006-../x", "x", ""]) expect(readRun(p, bad)).toBeNull()
		expect(readRun(p, "20261124-100006-project-manager")?.lookedAt).toBeNull()
		const stamp = "2026-11-24T12:00:00Z"
		writeFileSync(join(p.path, ".ana", "runs", "20261124-100006-project-manager", "looked"), stamp + "\n")
		expect(readRun(p, "20261124-100006-project-manager")?.lookedAt).toBe(stamp)
		expect(resolveRunDir([p], join(p.path, ".ana", "runs", "20261124-100006-project-manager"))).toEqual({
			dir: realpathSync(join(p.path, ".ana", "runs", "20261124-100006-project-manager")),
			project: p,
			name: "20261124-100006-project-manager",
		})
		expect(resolveRunDir([p], join(p.path, ".ana"))).toBeNull()
	})

	it("backfills null costUsd and zeroed tokens from output.json across engines and resumed sessions", () => {
		const p = project()
		// 1. Null costUsd in meta.usage is filled from output.json total_cost_usd.
		runDir(p, "20261201-100000-worker", {
			"meta.json": JSON.stringify({
				agent: "worker",
				usage: { inputTokens: 10, outputTokens: 20, cacheReadTokens: 30, cacheCreationTokens: 0, costUsd: null, turns: 2 },
			}),
			exit_code: "0\n",
			"report.md": "# Done\n",
			"output.json": JSON.stringify({
				result: "ok",
				total_cost_usd: 1.42,
				duration_ms: 4200,
				usage: { input_tokens: 10, output_tokens: 20 },
			}),
		})
		const backfilled = readRun(p, "20261201-100000-worker")
		expect(backfilled?.outcome).toBe("finished")
		expect(backfilled?.meta.usage).toMatchObject({ costUsd: 1.42, outputTokens: 20, turns: 2, durationMs: 4200 })

		// 2. modelUsage sum fills costUsd when total_cost_usd is absent/null.
		runDir(p, "20261201-110000-worker", {
			"meta.json": JSON.stringify({ agent: "worker", usage: { outputTokens: 50, costUsd: null } }),
			exit_code: "0\n",
			"report.md": "# Done\n",
			"output.json": JSON.stringify({
				result: "ok",
				total_cost_usd: null,
				modelUsage: { a: { costUSD: 0.25 }, b: { costUSD: 0.5 } },
				usage: { output_tokens: 50 },
			}),
		})
		expect(readRun(p, "20261201-110000-worker")?.meta.usage?.costUsd).toBe(0.75)

		// 3. Cursor camelCase output: zeroed tokens in meta.json are backfilled, costUsd stays null.
		runDir(p, "20261204-180714-worker", {
			"meta.json": JSON.stringify({
				agent: "worker",
				engine: "cursor",
				usage: { inputTokens: 0, cacheCreationTokens: 0, cacheReadTokens: 0, outputTokens: 0, costUsd: null, turns: null, durationMs: 197200 },
			}),
			exit_code: "0\n",
			"report.md": "# Done\n",
			"output.json": JSON.stringify({
				type: "result",
				duration_ms: 197200,
				usage: { inputTokens: 135748, outputTokens: 18307, cacheReadTokens: 3159552, cacheWriteTokens: 0 },
			}),
		})
		expect(readRun(p, "20261204-180714-worker")?.meta.usage).toEqual({
			inputTokens: 135748,
			cacheCreationTokens: 0,
			cacheReadTokens: 3159552,
			outputTokens: 18307,
			costUsd: null,
			turns: null,
			durationMs: 197200,
		})

		// 4. Codex NDJSON without dollar cost leaves costUsd null even when usage is absent from meta.json.
		runDir(p, "20261204-190000-reviewer", {
			"meta.json": JSON.stringify({ agent: "reviewer", engine: "codex" }),
			exit_code: "0\n",
			"report.md": "# Pass\n",
			"output.json": [
				JSON.stringify({ type: "thread.started", thread_id: "t1" }),
				JSON.stringify({ type: "turn.completed", usage: { input_tokens: 300, cached_input_tokens: 100, output_tokens: 45 } }),
			].join("\n"),
		})
		expect(readRun(p, "20261204-190000-reviewer")?.meta.usage).toEqual({
			inputTokens: 300,
			cacheCreationTokens: 0,
			cacheReadTokens: 100,
			outputTokens: 45,
			costUsd: null,
			turns: 1,
			durationMs: null,
		})

		// 5. Resumed session with null costUsd in meta.usage computes delta when output.json records dollars,
		//    and leaves costUsd null when dollars are missing.
		runDir(p, "20261204-200000-project-manager", {
			"meta.json": JSON.stringify({
				agent: "project-manager",
				trigger: "question from Tiago",
				resumedFrom: "20261201-100000-worker",
				usage: { outputTokens: 12, costUsd: null },
			}),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "ok", total_cost_usd: 1.95, usage: { output_tokens: 12 } }),
		})
		expect(readRun(p, "20261204-200000-project-manager")?.meta.usage).toMatchObject({
			costUsd: 0.53,
			sessionCostUsd: 1.95,
			outputTokens: 12,
		})

		runDir(p, "20261204-201000-project-manager", {
			"meta.json": JSON.stringify({
				agent: "project-manager",
				trigger: "question from Tiago",
				resumedFrom: "20261204-190000-reviewer",
				usage: { outputTokens: 8, costUsd: null },
			}),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "ok", usage: { output_tokens: 8 } }),
		})
		expect(readRun(p, "20261204-201000-project-manager")?.meta.usage?.costUsd).toBeNull()
	})

	it("says why a failed or lost run ended (cause), mirroring the daemon", () => {
		const p = project()
		runDir(p, "20261209-000000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
		})
		expect(readRun(p, "20261209-000000-worker")?.cause).toBe("exit 0 without report.md")
		runDir(p, "20261209-010000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "1\n",
		})
		expect(readRun(p, "20261209-010000-worker")?.cause).toBe("exit 1, ended with no output")
		runDir(p, "20261209-020000-worker", {
			"meta.json": JSON.stringify({ agent: "worker", ended: "2026-12-09T02:00:00" }),
		})
		expect(readRun(p, "20261209-020000-worker")?.cause).toBe("lost (ended with no exit code)")
		runDir(p, "20261209-030000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"stderr.log": "noise\nAPI Error: 402 Insufficient Balance\n",
		})
		expect(readRun(p, "20261209-030000-worker")?.cause).toBe("API Error: 402 Insufficient Balance")
		runDir(p, "20261209-040000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"report.md": "# Done\n",
		})
		expect(readRun(p, "20261209-040000-worker")?.cause).toBeNull()
	})

	it("leaves a run finished with a checkout note when only the main checkout changed (0170)", () => {
		const p = project()
		const name = "20261209-040001-worker"
		runDir(p, name, {
			"meta.json": JSON.stringify({ agent: "worker", dirtiedMainCheckout: ["server/src/api.ts"] }),
			exit_code: "0\n",
			"report.md": "# Done\n",
		})
		expect(readRun(p, name)).toMatchObject({
			outcome: "finished",
			cause: "Main checkout changed during worker run: server/src/api.ts",
		})
	})

	it("flags a run failed when its engine record shows it wrote to the main checkout (0170)", () => {
		const p = project()
		const name = "20261209-040002-worker"
		runDir(p, name, {
			"meta.json": JSON.stringify({
				agent: "worker",
				dirtiedMainCheckout: ["server/src/api.ts"],
				mainCheckoutWrites: ["server/src/api.ts"],
			}),
			exit_code: "0\n",
			"report.md": "# Done\n",
		})
		expect(readRun(p, name)).toMatchObject({
			outcome: "failed",
			cause: "Worker run wrote to the main checkout: server/src/api.ts",
		})
	})

	it("does not re-read an unchanged output.json, and reads it again once it changes (0165)", () => {
		const p = project()
		const name = "20261215-100000-reviewer"
		const dir = runDir(p, name, {
			"meta.json": JSON.stringify({ agent: "reviewer", engine: "codex", model: "gpt-5.5" }),
			exit_code: "0\n",
			"report.md": "# Done\n",
			"output.json": JSON.stringify({ type: "turn.completed", usage: { input_tokens: 300, cached_input_tokens: 100, output_tokens: 45 } }) + "\n",
		})
		readsSince()
		const first = readRun(p, name)
		expect(readsSince()).toContain("output.json")
		expect(first?.meta.usage).toMatchObject({ inputTokens: 300, cacheReadTokens: 100, outputTokens: 45 })
		const second = readRun(p, name)
		expect(readsSince()).not.toContain("output.json")
		expect(second).toEqual(first)
		// A caller that changes the record it got does not change what the next read returns.
		second!.meta.usage!.outputTokens = 999
		expect(readRun(p, name)?.meta.usage?.outputTokens).toBe(45)
		readsSince()
		appendFileSync(join(dir, "output.json"), JSON.stringify({ type: "turn.completed", usage: { input_tokens: 500, cached_input_tokens: 200, output_tokens: 70 } }) + "\n")
		const third = readRun(p, name)
		expect(readsSince()).toContain("output.json")
		expect(third?.meta.usage).toMatchObject({ inputTokens: 500, cacheReadTokens: 200, outputTokens: 70, turns: 2 })
	})

	it("does not re-read an unchanged failed run's cause files, and reads them again once one changes (0165)", () => {
		const p = project()
		const name = "20261215-110000-worker"
		const dir = runDir(p, name, {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "1\n",
			"stderr.log": "first line\nengine crashed\n",
		})
		readsSince()
		expect(readRun(p, name)?.cause).toBe("engine crashed")
		expect(readsSince()).toContain("stderr.log")
		expect(readRun(p, name)?.cause).toBe("engine crashed")
		expect(readsSince()).not.toContain("stderr.log")
		appendFileSync(join(dir, "stderr.log"), "retried and gave up\n")
		expect(readRun(p, name)?.cause).toBe("retried and gave up")
		expect(readsSince()).toContain("stderr.log")
		// A report written later is a new cause file, so the cause follows it.
		writeFileSync(join(dir, "report.md"), "The engine kept crashing.\n")
		expect(readRun(p, name)?.cause).toBe("The engine kept crashing.")
	})

	it("mirrors the daemon's engine-specific cause paths", () => {
		const p = project()
		// dsh (newline-delimited output.json): the final event wins over an unrelated stderr line.
		runDir(p, "20261209-050000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"output.json": '{"type":"start","text":"hi"}\n{"type":"final","text":"ANA-DSH-OK"}\n',
			"stderr.log": "[llm-deepseek-api-key] model listing loaded 2 model(s)\n",
		})
		expect(readRun(p, "20261209-050000-worker")?.cause).toBe("ANA-DSH-OK")
		// Codex: last_message.md is the engine's final message.
		runDir(p, "20261209-060000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"last_message.md": "the plan\n",
		})
		expect(readRun(p, "20261209-060000-worker")?.cause).toBe("the plan")
		// A JSON result with only a `response` field (not `result`) still reads.
		runDir(p, "20261209-070000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ response: "answered the question" }),
		})
		expect(readRun(p, "20261209-070000-worker")?.cause).toBe("answered the question")
		// A top-level `errors` array is joined, as the daemon does.
		runDir(p, "20261209-080000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ errors: ["first error", "second error"] }),
		})
		expect(readRun(p, "20261209-080000-worker")?.cause).toBe("first error; second error")
		// An `error` field in a JSONL line is read even when the whole file is not a single JSON doc.
		runDir(p, "20261209-090000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "1\n",
			"output.json": '{"error":"API Error: 402 Insufficient Balance"}\n',
		})
		expect(readRun(p, "20261209-090000-worker")?.cause).toBe("API Error: 402 Insufficient Balance")
	})

	it("extracts the cause from the first non-heading paragraph, like the daemon", () => {
		const p = project()
		// A heading on the first line of the only paragraph block means there is no summary paragraph,
		// so the daemon falls through to the exit fallback rather than reading the line after the heading.
		runDir(p, "20261209-100000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "1\n",
			"report.md": "# Heading\ntext after heading\n",
		})
		expect(readRun(p, "20261209-100000-worker")?.cause).toBe("exit 1, ended with no output")
		// A blank-line-separated paragraph that is not a heading is the summary.
		runDir(p, "20261209-110000-worker", {
			"meta.json": JSON.stringify({ agent: "worker" }),
			exit_code: "1\n",
			"report.md": "# Heading\n\nthe actual summary\n",
		})
		expect(readRun(p, "20261209-110000-worker")?.cause).toBe("the actual summary")
	})
})

describe("readAgents", () => {
	it("reads each agent's frontmatter and flags a broken one", () => {
		const p = project()
		const agent = (name: string, text: string): void => {
			mkdirSync(join(p.path, ".ana", "agents", name), { recursive: true })
			writeFileSync(join(p.path, ".ana", "agents", name, "agent.md"), text)
		}
		agent("project-manager", '---\nname: project-manager\ndescription: Plans\ntriggerSchedule: "0 20 * * 0"\n---\nprompt\n')
		agent("worker", "---\nname: worker\nenabled: false\n---\n\n")
		mkdirSync(join(p.path, ".ana", "agents", "notes-only"))
		writeFileSync(join(p.path, ".ana", "agents", "legacy.md"), "---\nname: legacy\n---\nold\n")
		mkdirSync(join(p.path, ".ana", "agents", "mid"))
		writeFileSync(join(p.path, ".ana", "agents", "mid", "mid.md"), "---\nname: mid\n---\nx\n")
		const [legacy, mid, pm, worker, ...rest] = readAgents(p)
		expect(rest).toEqual([])
		expect(legacy).toMatchObject({ name: "legacy", problem: "move it to .ana/agents/legacy/agent.md" })
		expect(mid).toMatchObject({ name: "mid", problem: "rename it to agent.md" })
		expect(pm).toMatchObject({ name: "project-manager", description: "Plans", schedule: "0 20 * * 0", enabled: true, problem: null })
		expect(worker).toMatchObject({ name: "worker", enabled: false, problem: "empty prompt" })
	})

	it("reads an agent's routing: assigned items, unassigned ones, or the older trigger", () => {
		const p = project()
		for (const [name, meta] of [["worker", "triggerAssigned: true\ntakesUnassigned: true"], ["reviewer", "triggerAssigned: true"], ["old", "triggerState: review"], ["gated", "triggerSchedule: \"0 9 * * 1\"\nrequiresState: ready"]]) {
			mkdirSync(join(p.path, ".ana", "agents", name!), { recursive: true })
			writeFileSync(join(p.path, ".ana", "agents", name!, "agent.md"), `---\nname: ${name}\n${meta}\n---\n\ndo it\n`)
		}
		const byName = Object.fromEntries(readAgents(p).map((a) => [a.name, a]))
		expect(byName.worker).toMatchObject({ triggerAssigned: true, takesUnassigned: true, problem: null })
		expect(byName.reviewer).toMatchObject({ triggerAssigned: true, takesUnassigned: false })
		expect(byName.old?.problem).toMatch(/triggerAssigned/)
		expect(byName.gated?.problem).toMatch(/triggerAssigned/)
	})

	it("reads an agent's prompt and the other files in its folder", () => {
		const p = project()
		mkdirSync(join(p.path, ".ana", "agents", "reviewer"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "agent.md"), "---\nname: reviewer\ndescription: Judges\ntriggerAssigned: true\n---\n\nReview the item.\n")
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "notes-0001.md"), "# Notes\n\nLooked at 0001.\n")
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "template.json"), '{"from":"reviewer"}\n')
		mkdirSync(join(p.path, ".ana", "agents", "reviewer", "plans"))
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "plans", "2026-W48.md"), "# Plan\n")
		const detail = readAgentDetail(p, "reviewer")
		expect(detail).toMatchObject({
			name: "reviewer",
			enabled: true,
			problem: null,
			meta: expect.objectContaining({ description: "Judges", triggerAssigned: "true" }),
		})
		expect(detail?.body).toContain("Review the item.")
		expect(detail?.files.map((f) => f.name)).toEqual(["notes-0001.md", "plans", "plans/2026-W48.md", "template.json"])
		expect(detail?.files.find((f) => f.name === "notes-0001.md")?.text).toContain("Looked at 0001")
		expect(readAgentDetail(p, "missing")).toBeNull()
		expect(readAgentDetail(p, "../x")).toBeNull()
	})
})

describe("readProjectInfo", () => {
	it("counts agents and items by state, and sees the autopilot switch and the rules file", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), JSON.stringify({ version: 1, autopilot: { enabled: true, maxAgents: 2 } }))
		mkdirSync(join(p.path, ".ana", "agents", "worker"))
		writeFileSync(join(p.path, ".ana", "agents", "worker", "agent.md"), "---\nname: worker\n---\ndo it\n")
		mkdirSync(join(p.path, ".ana", "agents", "off"))
		writeFileSync(join(p.path, ".ana", "agents", "off", "agent.md"), "---\nname: off\nenabled: false\n---\nx\n")
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0001-a.md"), '---\nid: "0001"\nstate: ready\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0002-b.md"), '---\nid: "0002"\nstate: ready\nassignee: human\ninbox: ib-1\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed-0003-c.md"), '---\nid: "0003"\nstate: done\n---\n')
		mkdirSync(join(p.path, ".ana", "issues", "closed"))
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0004-d.md"), '---\nid: "0004"\nstate: done\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "index.md"), "# index\n")
		const info = readProjectInfo(p)
		expect(info.present).toBe(true)
		expect(info.autopilot).toEqual({ enabled: true, maxAgents: 2 })
		expect(info.agents).toEqual({ total: 2, on: 1, broken: 0 })
		expect(info.items).toEqual({ ready: 2, done: 2 })
		expect(info.forTiago).toBe(1)
		expect(info.boundaries).toBe(false)
		expect(info.rulesFile).toBe(false)
		const slot = (id: string) => info.layer.slots.find((s) => s.id === id)
		expect(slot("settings")).toMatchObject({ present: true, count: null })
		expect(slot("issues")).toMatchObject({ present: true, count: 2 })
		expect(slot("agents")).toMatchObject({ present: true, count: 2 })
		expect(slot("runs")).toMatchObject({ present: true, count: 0 })
		expect(slot("memory")?.present).toBe(false)
		expect(slot("notes")?.count ?? null).toBe(null)
		expect(info.layer.slots.some((s) => s.id === "todo" || s.id === "done")).toBe(false)
		expect(info.layer.extra).toEqual([])
	})

	it("says a project whose folder lost its .ana is not present", () => {
		const info = readProjectInfo({ name: "gone", path: join(tmpdir(), "ana-no-such-project") })
		expect(info.present).toBe(false)
		expect(info.agents.total).toBe(0)
		expect(info.layer.slots.every((s) => !s.present)).toBe(true)
		expect(info.layer.extra).toEqual([])
	})

	it("lists what .ana holds, and skips a symlink and a name that is not one safe segment", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "app-map.md"), "# Map\n")
		writeFileSync(join(p.path, ".ana", "todo.md"), "# Todo\n")
		writeFileSync(join(p.path, ".ana", "weird name.md"), "nope\n")
		mkdirSync(join(p.path, ".ana", "tmp"))
		writeFileSync(join(p.path, ".ana", "tmp", "scratch.txt"), "x")
		symlinkSync(join(p.path, ".ana", "app-map.md"), join(p.path, ".ana", "linked.md"))
		mkdirSync(join(p.path, ".ana", "settings.json"))
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "settings")).toMatchObject({ present: false })
		expect(info.layer.extra.map((n) => n.name)).toEqual(["app-map.md", "settings.json", "tmp"])
		expect(info.layer.extra.find((n) => n.name === "tmp")).toMatchObject({ kind: "dir", count: 1 })
	})
})

describe("readProjectDetail", () => {
	it("reads boundaries, learnings and mistakes, and lists open items in work order", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "boundaries.md"), "# Boundaries\n\n<!--\n- an example, not a rule\n-->\n")
		writeFileSync(join(p.path, ".ana", "learnings.md"), "# Learnings\n\n- one\n")
		writeFileSync(join(p.path, ".ana", "mistakes.json"), JSON.stringify({ mistakes: [
			{ slug: "a", text: "once", count: 1, last_seen: "2026-11-20" },
			{ slug: "b", text: "often", count: 4, last_seen: "2026-11-01" },
		] }))
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0003-c.md"), '---\nid: "0003"\ntitle: "Third"\nstate: backlog\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0002-b.md"), '---\nid: "0002"\ntitle: "Second"\nstate: ready\npriority: "2"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0001-a.md"), '---\nid: "0001"\ntitle: "First"\nstate: ready\npriority: "5"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed-0004-d.md"), '---\nid: "0004"\ntitle: "Done"\nstate: done\n---\n')
		const detail = readProjectDetail(p)
		expect(detail.boundaries).toEqual({ text: expect.stringContaining("# Boundaries"), hasRules: false })
		expect(detail.learnings).toContain("- one")
		expect(detail.mistakes.map((m) => m.slug)).toEqual(["b", "a"])
		expect(detail.openItems.map((i) => i.id)).toEqual(["0002", "0001", "0003"])
		expect(detail.issues.map((i) => i.id)).toEqual(["0002", "0001", "0003", "0004"])
		expect(detail.issues.find((i) => i.id === "0004")).toMatchObject({
			closed: true,
			file: "closed-0004-d.md",
			meta: expect.objectContaining({ title: "Done", state: "done" }),
		})
		expect(detail.settingsFile).toBeNull()
		expect(detail.memoryFiles).toEqual([])
		expect(detail.learningsBytes).toBeGreaterThan(0)
		expect(detail.mistakesBytes).toBeGreaterThan(0)
	})

	it("joins learnings and mistakes by slug into lessons, with capped excerpts", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "learnings.md"), [
			"# Learnings",
			"",
			"## 2026-11-20 — the daemon keeps old code",
			"**Project:** `/x`",
			"**Task:** fix it",
			"",
			"**[autopilot-restart · project]**: edit then `ana service install`.",
			"",
			"## 2026-11-21 — an old label form",
			"**Project:** `/x`",
			"**Task:** other",
			"",
			"**a plain label**: no slug here.",
			"",
		].join("\n"))
		writeFileSync(join(p.path, ".ana", "mistakes.json"), JSON.stringify({ mistakes: [
			{ slug: "autopilot-restart", text: "restart after edit", count: 3, last_seen: "2026-11-20" },
			{ slug: "orphan", text: "no learning yet", count: 1, last_seen: "2026-11-01" },
		] }))
		const detail = readProjectDetail(p)
		expect(detail.lessons.map((l) => l.slug)).toEqual(["autopilot-restart", "orphan", null])
		const joined = detail.lessons[0]
		expect(joined).toMatchObject({
			slug: "autopilot-restart",
			date: "2026-11-20",
			title: "the daemon keeps old code",
			mistakeText: "restart after edit",
			mistakeCount: 3,
		})
		expect(joined?.excerpt).toContain("edit then")
		expect(joined?.excerpt?.length).toBeLessThanOrEqual(321)
		expect(detail.lessons[1]).toMatchObject({ slug: "orphan", mistakeText: "no learning yet", body: null })
		expect(detail.lessons[2]).toMatchObject({ slug: null, title: "an old label form", mistakeCount: null })
	})

	it("joins every slug in a multi-slug section to its mistake", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "learnings.md"), [
			"# Learnings",
			"",
			"## 2026-11-22 — two mistakes, one story",
			"**Project:** `/x`",
			"",
			"**[stale-dist · project]**: rebuild dist after merge.",
			"**[cd-repo]**: cd into the worktree first.",
			"",
		].join("\n"))
		writeFileSync(join(p.path, ".ana", "mistakes.json"), JSON.stringify({ mistakes: [
			{ slug: "stale-dist", text: "rebuild after merge", count: 5, last_seen: "2026-11-22" },
			{ slug: "cd-repo", text: "cd into the worktree", count: 2, last_seen: "2026-11-22" },
		] }))
		const detail = readProjectDetail(p)
		const stale = detail.lessons.find((l) => l.slug === "stale-dist")
		const cd = detail.lessons.find((l) => l.slug === "cd-repo")
		expect(stale).toMatchObject({ slug: "stale-dist", mistakeText: "rebuild after merge", mistakeCount: 5 })
		expect(stale?.body).toContain("rebuild dist")
		expect(cd).toMatchObject({ slug: "cd-repo", mistakeText: "cd into the worktree", mistakeCount: 2 })
		expect(cd?.body).toContain("rebuild dist")
		// Neither slug is an orphan: the shared story reaches both rows.
		expect(detail.lessons.some((l) => l.slug === "stale-dist" && l.body === null)).toBe(false)
		expect(detail.lessons.some((l) => l.slug === "cd-repo" && l.body === null)).toBe(false)
	})

	it("keeps the newest lesson when learnings is larger than the old read limit", () => {
		const p = project()
		// 205 KB of filler, then the real (newest) lesson at the tail. The old head-truncated read dropped it.
		writeFileSync(join(p.path, ".ana", "learnings.md"), "x".repeat(205_000) + "\n## 2026-12-09 — newest\n\n**[newest]**: the tail story.\n")
		writeFileSync(join(p.path, ".ana", "mistakes.json"), JSON.stringify({ mistakes: [
			{ slug: "newest", text: "the newest rule", count: 1, last_seen: "2026-12-09" },
		] }))
		const detail = readProjectDetail(p)
		const newest = detail.lessons.find((l) => l.slug === "newest")
		expect(newest?.body).toContain("the tail story")
	})

	it("indexes closed/ and deferred issues, and reads one issue's body", () => {
		const p = project()
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0001-open.md"), '---\nid: "0001"\ntitle: "Open"\nstate: ready\nassignee: worker\nseverity: high\n---\n\n# Body\n\nDo the thing.\n')
		writeFileSync(join(p.path, ".ana", "issues", "deferred-0002-later.md"), '---\nid: "0002"\ntitle: "Later"\nstate: done\nclosedAs: deferred\n---\n\nwait\n')
		mkdirSync(join(p.path, ".ana", "issues", "closed"))
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0003-shipped.md"), '---\nid: "0003"\ntitle: "Shipped"\nstate: done\n---\n\nDone.\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0004-set-aside.md"), '---\nid: "0004"\ntitle: "Set aside"\nstate: done\nclosedAs: deferred\n---\n\nNot now.\n')
		const index = readIssueIndex(p)
		expect(index.map((i) => [i.id, i.closed, i.file])).toEqual([
			["0001", false, "0001-open.md"],
			["0002", true, "deferred-0002-later.md"],
			["0003", true, "closed/0003-shipped.md"],
			["0004", true, "closed/0004-set-aside.md"],
		])
		expect(index[3]?.meta.closedAs).toBe("deferred")
		expect(index[0]?.meta).toMatchObject({ assignee: "worker", severity: "high" })
		const open = readIssueDetail(p, "0001")
		expect(open).toMatchObject({ id: "0001", closed: false, file: "0001-open.md" })
		expect(open?.body).toContain("Do the thing.")
		expect(open?.meta.title).toBe("Open")
		expect(open?.shipMode).toEqual({ effective: "human", source: "project-default" })
		expect(readIssueDetail(p, "0003")).toMatchObject({ id: "0003", closed: true, file: "closed/0003-shipped.md" })
		expect(readIssueDetail(p, "0003")?.body).toContain("Done.")
		expect(readIssueDetail(p, "9999")).toBeNull()
		expect(readIssueDetail(p, "../x")).toBeNull()
		expect(readIssueDetail(p, "1")).toBeNull()
	})

	it("reads a long issue to its end", () => {
		const p = project()
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0001-long.md"), `---\nid: "0001"\nstate: ready\n---\n\n${"word ".repeat(18_000)}\n\n## Hand-over to human\n\nThe newest note.\n`)
		const body = readIssueDetail(p, "0001")?.body
		expect(body).toContain("The newest note.")
		expect(body).not.toContain("(truncated)")
	})

	it("returns dependencies, reverse blocks, parent/children, and effective shipMode for issue detail", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), JSON.stringify({ version: 1, shipMode: "ship" }))
		mkdirSync(join(p.path, ".ana", "issues", "closed"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "issues", "0050-epic.md"), '---\nid: "0050"\ntitle: "Parent"\nstate: split\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0069-base.md"), '---\nid: "0069"\ntitle: "Base"\nstate: ready\nassignee: worker\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0070-next.md"), '---\nid: "0070"\ntitle: "Next"\nstate: ready\nassignee: worker\ndependsOn: "0069"\nparent: "0050"\nshipMode: human\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0071-old.md"), '---\nid: "0071"\ntitle: "Old"\nstate: done\ndependsOn: "0069"\n---\n')

		const d70 = readIssueDetail(p, "0070")
		expect(d70).toMatchObject({
			project: "proj",
			id: "0070",
			blocked: true,
			shipMode: { effective: "human", source: "item" },
			parent: { id: "0050", title: "Parent", state: "split", missing: false },
			dependencies: [
				{ id: "0069", complete: false, status: "open", title: "Base", state: "ready", assignee: "worker", closed: false },
			],
		})

		const d69 = readIssueDetail(p, "0069")
		expect(d69).toMatchObject({
			blocked: false,
			shipMode: { effective: "ship", source: "project" },
		})
		expect(d69?.blocks.map((b) => [b.id, b.state, b.closed])).toEqual([
			["0070", "ready", false],
			["0071", "done", true],
		])

		const d50 = readIssueDetail(p, "0050")
		expect(d50?.children.map((c) => c.id)).toEqual(["0070"])
	})

	it("holds an issue as the autopilot does: the shipper until a dependency ships, the others until it passes review", () => {
		const p = project()
		const issues = join(p.path, ".ana", "issues")
		mkdirSync(join(issues, "closed"), { recursive: true })
		const write = (id: string, meta: string): void => writeFileSync(join(issues, `${id}-x.md`), `---\nid: "${id.slice(-4)}"\n${meta}\n---\n`)
		write("0001", "state: ready\nassignee: shipper\nreviewVerdict: pass")
		write("0002", "state: ready\nassignee: worker")
		write("closed/0003", "state: done\nclosedAs: discarded\nreviewVerdict: pass")
		write("closed/0004", "state: done\nclosedAs: completed")
		write("0010", 'state: ready\nassignee: reviewer\ndependsOn: "0001, 0004"')
		write("0011", 'state: ready\nassignee: shipper\ndependsOn: "0001"')
		write("0012", 'state: ready\ndependsOn: "0002"')
		write("0013", 'state: ready\nassignee: worker\ndependsOn: "0003"')
		write("0014", 'state: backlog\nassignee: worker\ndependsOn: "0002"')
		write("0015", 'state: ready\nassignee: human\nreviewVerdict: pass\ndependsOn: "0001"')
		const read = (id: string) => {
			const detail = readIssueDetail(p, id)!
			return [detail.held, detail.dependencies.filter((d) => d.holds).map((d) => d.id)]
		}
		expect(read("0010")).toEqual([false, []])
		expect(read("0011")).toEqual([true, ["0001"]])
		expect(read("0012")).toEqual([true, ["0002"]])
		expect(read("0013")).toEqual([true, ["0003"]])
		expect(read("0014")).toEqual([false, ["0002"]])
		expect(read("0015")).toEqual([false, ["0001"]])
		expect(readIssueDetail(p, "0001")!.blocks.map((b) => [b.id, b.held])).toEqual([["0010", false], ["0011", true], ["0015", false]])
	})

	it("reads settings, memory, notes and any other prose file, and caps a long notes directory", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), '{"version":1,"shipMode":"ship"}')
		mkdirSync(join(p.path, ".ana", "memory"))
		writeFileSync(join(p.path, ".ana", "memory", "b.md"), "bee\n")
		writeFileSync(join(p.path, ".ana", "memory", "MEMORY.md"), "# Index\n")
		writeFileSync(join(p.path, ".ana", "memory", "a.md"), "ay\n")
		writeFileSync(join(p.path, ".ana", "memory", "blob.bin"), "\0")
		mkdirSync(join(p.path, ".ana", "notes"))
		for (let i = 0; i <= 30; i++) writeFileSync(join(p.path, ".ana", "notes", `note-${String(i).padStart(2, "0")}.md`), `n${i}`)
		writeFileSync(join(p.path, ".ana", "app-map.md"), "# Map\n")
		const detail = readProjectDetail(p)
		expect(detail.settingsFile).toEqual({ ok: true, json: { version: 1, shipMode: "ship" } })
		expect(detail.memoryFiles.map((f) => [f.name, f.text, f.bytes > 0])).toEqual([
			["MEMORY.md", "# Index\n", true],
			["a.md", "ay\n", true],
			["b.md", "bee\n", true],
			["blob.bin", null, true],
		])
		expect(detail.memoryOmitted).toBe(0)
		expect(detail.notes).toHaveLength(30)
		expect(detail.notes[0].name).toBe("note-30.md")
		expect(detail.notes.at(-1)?.name).toBe("note-01.md")
		expect(detail.notesOmitted).toBe(1)
		expect(detail.extraFiles).toEqual([{ name: "app-map.md", text: "# Map\n", bytes: expect.any(Number) }])
	})

	it("keeps an unreadable settings file as text", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), "{ not json")
		expect(readProjectDetail(p).settingsFile).toEqual({ ok: false, raw: "{ not json" })
	})

	it("tells a rule from the starter's comments and headings", () => {
		expect(hasRules("# Boundaries\n\n<!-- - not yet -->\n")).toBe(false)
		expect(hasRules("# Boundaries\n\n- Never push.\n")).toBe(true)
	})

	it("parses dependsOn lists, enriches dependency and human states, and sorts waits-on-Tiago first", () => {
		expect(parseIdList(undefined)).toEqual([])
		expect(parseIdList("0001, 0002")).toEqual(["0001", "0002"])
		expect(parseIdList('["0233", "0235"]')).toEqual(["0233", "0235"])

		const p = project()
		mkdirSync(join(p.path, ".ana", "issues", "closed"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0001-shipped.md"), '---\nid: "0001"\ntitle: "Shipped"\nstate: done\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0002-dropped.md"), '---\nid: "0002"\ntitle: "Dropped"\nstate: done\nclosedAs: discarded\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0003-unblocked.md"), '---\nid: "0003"\ntitle: "Unblocked"\nstate: ready\nassignee: worker\nseverity: high\ndependsOn: "0001"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0004-blocked.md"), '---\nid: "0004"\ntitle: "Blocked"\nstate: ready\nassignee: worker\nseverity: critical\ndependsOn: ["0001", "0002", "0003", "0099"]\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0005-tiago.md"), '---\nid: "0005"\ntitle: "Ask Tiago"\nstate: ready\nassignee: human\nseverity: low\ninbox: ib-1234\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0006-odd.md"), '---\nid: "0006"\ntitle: "Odd backlog"\nstate: backlog\nassignee: human\nseverity: high\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0007-parked.md"), '---\nid: "0007"\ntitle: "Parked"\nstate: ready\nassignee: worker\nseverity: medium\npriority: "1"\ndispatchAfter: "2099-01-01T00:00:00Z"\n---\n')

		const at = new Date("2026-12-09T12:00:00Z")
		const enriched = enrichIssues("proj", readIssueIndex(p), { at })
		const byId = new Map(enriched.map((i) => [i.id, i]))

		expect(byId.get("0003")).toMatchObject({
			blocked: false,
			dependencies: [{ id: "0001", complete: true, status: "completed", title: "Shipped" }],
		})
		expect(byId.get("0004")).toMatchObject({
			blocked: true,
			dependencies: [
				{ id: "0001", complete: true, status: "completed", title: "Shipped" },
				{ id: "0002", complete: false, status: "discarded", title: "Dropped" },
				{ id: "0003", complete: false, status: "open", title: "Unblocked" },
				{ id: "0099", complete: false, status: "missing", title: null },
			],
		})
		expect(byId.get("0005")).toMatchObject({ waitsOnTiago: true, oddAssignee: false, inbox: "ib-1234" })
		expect(byId.get("0006")).toMatchObject({ waitsOnTiago: false, oddAssignee: true, inbox: null })
		expect(byId.get("0007")).toMatchObject({ parked: true })

		const openSorted = enriched.filter((i) => !i.closed).sort(compareIssues)
		expect(openSorted.map((i) => i.id)).toEqual(["0005", "0004", "0003", "0006", "0007"])
	})

	it("puts each open item in the lane the herdr panel and the web page both draw", () => {
		const lane = (meta: Record<string, string>, closed = false) => issueLane(closed, meta)
		expect(lane({ state: "backlog", assignee: "human" })).toBe("backlog")
		expect(lane({ state: "ready", assignee: "worker" })).toBe("ready")
		expect(lane({ state: "ready" })).toBe("ready")
		expect(lane({ state: "ready", assignee: "project-manager" })).toBe("ready")
		expect(lane({ state: "ready", assignee: "human" })).toBe("human")
		// Only a taken item waits: a ready one with a line stays where its assignee puts it.
		expect(lane({ state: "ready", assignee: "human", blockedBy: "Tiago grades the cuts" })).toBe("human")
		expect(lane({ state: "ready", assignee: "reviewer" })).toBe("review")
		expect(lane({ state: "in-progress", assignee: "reviewer" })).toBe("review")
		expect(lane({ state: "in-progress", assignee: "reviewer", blockedBy: "Cursor usage limit" })).toBe("waiting")
		expect(lane({ state: "ready", assignee: " shipper " })).toBe("shipping")
		expect(lane({ state: "in-progress", assignee: "worker" })).toBe("in-progress")
		expect(lane({ state: "in-progress", assignee: "interactive-session", blockedBy: "Tiago picks a take" })).toBe("waiting")
		expect(lane({ state: "in-progress", assignee: "worker", blockedBy: "   " })).toBe("in-progress")
		// A ready item with a line waits too, unless it is human's; human's items are Tiago's, taken or not.
		expect(lane({ state: "ready", assignee: "worker", blockedBy: "checkout busy" })).toBe("waiting")
		expect(lane({ state: "ready", assignee: "reviewer", blockedBy: "Cursor usage limit" })).toBe("waiting")
		expect(lane({ state: "in-progress", assignee: "human" })).toBe("human")
		expect(lane({ state: "in-progress", assignee: "human", blockedBy: "Tiago picks" })).toBe("human")
		expect(lane({ state: "split" })).toBeNull()
		expect(lane({ state: "done" })).toBeNull()
		expect(lane({ state: "ready", assignee: "worker" }, true)).toBeNull()
		expect(ISSUE_LANES.map((c) => c.label)).toEqual(["Ready", "Human", "In progress", "Waiting", "In review", "Shipping", "Backlog"])
		// Each lane is its filters: every open combination of state, assignee and line passes at most one lane's, and
		// every ready, taken or backlog one passes exactly one.
		for (const state of ["backlog", "ready", "in-progress", "split"]) {
			for (const assignee of ["", "worker", "project-manager", "interactive-session", "human", "reviewer", "shipper"]) {
				for (const blockedBy of ["", "waits on x"]) {
					const meta = { state, assignee, blockedBy }
					const passed = ISSUE_LANES.filter((c) => matchesLaneFilters(meta, c.filters)).map((c) => c.lane)
					expect(passed.length, JSON.stringify({ meta, passed })).toBe(state === "split" ? 0 : 1)
				}
			}
		}

		// A pick is one of its values, or with `not` none of them; no values passes anything.
		expect(matchesPick("ready", { not: false, values: ["ready", "backlog"] })).toBe(true)
		expect(matchesPick("ready", { not: true, values: ["ready", "backlog"] })).toBe(false)
		expect(matchesPick("split", { not: true, values: ["ready", "backlog"] })).toBe(true)
		expect(matchesPick("", { not: true, values: [] })).toBe(true)

		const p = project()
		const issues = join(p.path, ".ana", "issues")
		mkdirSync(join(issues, "closed"), { recursive: true })
		const write = (path: string, id: string, body: string) => writeFileSync(join(issues, path), `---\nid: "${id}"\n${body}\n---\n`)
		write("closed/0001-done.md", "0001", "state: done")
		write("0002-ready.md", "0002", "state: ready\nassignee: worker")
		write("0003-human.md", "0003", "state: ready\nassignee: human")
		write("0004-held.md", "0004", "state: in-progress\nassignee: interactive-session\nblockedBy: Tiago approves")
		write("0005-taken.md", "0005", "state: in-progress\nassignee: worker")
		write("0006-backlog.md", "0006", "state: backlog")
		write("0007-split.md", "0007", "state: split")
		expect(projectIssueLanes(p)).toEqual({ ready: 1, human: 1, "in-progress": 1, waiting: 1, review: 0, shipping: 0, backlog: 1 })
		const byId = new Map(enrichIssues("proj", readIssueIndex(p)).map((i) => [i.id, i.lane]))
		expect(Object.fromEntries(byId)).toEqual({ "0001": null, "0002": "ready", "0003": "human", "0004": "waiting", "0005": "in-progress", "0006": "backlog", "0007": null })
	})

	it("reads type, tags, priority and size off an issue, and leaves them unset on older items", () => {
		expect(issueMetadata({ type: "feature", tags: " component-web ,, scope-daemon,component-web", priority: "0", size: "5" })).toEqual({
			type: "feature",
			tags: ["component-web", "scope-daemon"],
			priority: 0,
			size: 5,
		})
		// An item from before 0099: none of the keys.
		expect(issueMetadata({ id: "0001", title: "Old", state: "ready" })).toEqual({ type: null, tags: [], priority: null, size: null })
		// Blank values and a priority from before the 0-4 range read as unset; the raw text stays in meta.
		expect(issueMetadata({ type: " ", tags: "", priority: "high", size: "" })).toEqual({ type: null, tags: [], priority: null, size: null })

		const p = project()
		mkdirSync(join(p.path, ".ana", "issues", "closed"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "issues", "0001-new.md"), '---\nid: "0001"\ntitle: "New"\nstate: ready\ntype: bug\ntags: visual\npriority: "0"\nsize: "3"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0002-old.md"), '---\nid: "0002"\ntitle: "Old"\nstate: done\n---\n')
		const byId = new Map(enrichIssues("proj", readIssueIndex(p)).map((i) => [i.id, i]))
		expect(byId.get("0001")).toMatchObject({ type: "bug", tags: ["visual"], priority: 0, size: 3, meta: expect.objectContaining({ priority: "0" }) })
		expect(byId.get("0002")).toMatchObject({ type: null, tags: [], priority: null, size: null })
	})

	it("reads agent templates, project template.json origins, and drift.json", () => {
		const root = mkdtempSync(join(tmpdir(), "ana-tpl-"))
		const tplDir = join(root, "templates")
		mkdirSync(join(tplDir, "worker"), { recursive: true })
		mkdirSync(join(tplDir, "empty"), { recursive: true })
		writeFileSync(join(tplDir, "worker", "agent.md"), "---\nname: worker\ndescription: Builds things\n---\n\nWork on $project and ${project} ($$).\n")

		const tpls = readTemplates(tplDir)
		expect(tpls).toHaveLength(1)
		expect(tpls[0]).toMatchObject({ name: "worker", description: "Builds things" })
		expect(tpls[0]?.sha256).toMatch(/^[0-9a-f]{64}$/)
		expect(renderTemplate(tpls[0]!.text, "demo")).toContain("Work on demo and demo ($).")

		const p = project()
		mkdirSync(join(p.path, ".ana", "agents", "worker"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "agents", "worker", "agent.md"), "Work on proj.\n")
		writeFileSync(join(p.path, ".ana", "agents", "worker", "template.json"), JSON.stringify({ template: "worker", sha256: "abc", copied: "2026-12-01" }))
		mkdirSync(join(p.path, ".ana", "agents", "bare"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "agents", "bare", "agent.md"), "Bare.\n")
		mkdirSync(join(p.path, ".ana", "agents", "bad"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "agents", "bad", "agent.md"), "Bad.\n")
		writeFileSync(join(p.path, ".ana", "agents", "bad", "template.json"), "{not json")

		expect(readProjectAgentOrigins(p)).toEqual([
			{ project: "proj", agent: "bad", agentText: "Bad.\n", hasTemplateJson: true, malformed: true, template: null, sha256: null, copied: null },
			{ project: "proj", agent: "bare", agentText: "Bare.\n", hasTemplateJson: false, malformed: false, template: null, sha256: null, copied: null },
			{ project: "proj", agent: "worker", agentText: "Work on proj.\n", hasTemplateJson: true, malformed: false, template: "worker", sha256: "abc", copied: "2026-12-01" },
		])

		const driftPath = join(root, "drift.json")
		writeFileSync(driftPath, JSON.stringify({
			checkedAt: "2026-12-10T00:00:00",
			projects: {
				proj: {
					checkedAt: "2026-12-10T00:00:00",
					agents: [{ agent: "worker", template: "worker", copied: "2026-12-01", sha256: "abc", original: "commit 1234", state: "behind", templateChanged: true, localChanged: false, templateDiff: "+line", localDiff: null, error: null }],
				},
				broken: { checkedAt: "2026-12-10T00:00:00", agents: [], error: "drift exited 2" },
			},
		}))
		const drift = readDriftFile(driftPath)
		expect(drift?.checks).toHaveLength(2)
		expect(drift?.entries[0]).toMatchObject({ project: "proj", agent: "worker", state: "behind", templateDiff: "+line" })
	})
})

describe("readValidateFile", () => {
	it("parses clean, problem, and failed-check entries, and returns null when missing", () => {
		const dir = mkdtempSync(join(tmpdir(), "ana-validate-"))
		const file = join(dir, "validate.json")
		expect(readValidateFile(file)).toBeNull()
		writeFileSync(file, JSON.stringify({
			checkedAt: "2026-12-09T18:55:00",
			projects: {
				clean: { project: "clean", root: "/clean", ok: true, problems: [] },
				broken: {
					project: "broken",
					root: "/broken",
					ok: false,
					problems: [{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" }],
				},
				errored: { project: "errored", root: "/errored", ok: false, problems: [], error: "validate exited 2" },
			},
		}))
		expect(readValidateFile(file)).toEqual([
			{ project: "clean", root: "/clean", ok: true, problems: [], error: null, checkedAt: "2026-12-09T18:55:00" },
			{
				project: "broken",
				root: "/broken",
				ok: false,
				problems: [{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" }],
				error: null,
				checkedAt: "2026-12-09T18:55:00",
			},
			{ project: "errored", root: "/errored", ok: false, problems: [], error: "validate exited 2", checkedAt: "2026-12-09T18:55:00" },
		])
	})
})

describe("cost estimation from pricing table", () => {
	it("estimates cost for token-only engines, keeps recorded Claude cost, and leaves unpriced or zero-token runs null", () => {
		const pricingPath = resolve(import.meta.dirname, "..", "..", "autopilot", "pricing.json")
		const pricing = readPricing(pricingPath)
		expect(pricing).not.toBeNull()

		const p = project()
		// 1. Codex run with tokens and priced model: subtracts cached_input_tokens from input_tokens.
		runDir(p, "20261210-152100-reviewer", {
			"meta.json": JSON.stringify({
				agent: "reviewer",
				engine: "codex",
				model: "gpt-6.2-sol",
				usage: { inputTokens: 883492, cacheCreationTokens: 0, cacheReadTokens: 815104, outputTokens: 3555, costUsd: null, turns: 1 },
			}),
			exit_code: "0\n",
			"report.md": "# Pass\n",
		})
		const codexRun = readRun(p, "20261210-152100-reviewer", { pricing })
		// (883492 - 815104)*2.0/1e6 + 815104*0.1/1e6 + 3555*10.0/1e6 = 0.136776 + 0.0815104 + 0.03555 = 0.2538364
		expect(codexRun?.meta.usage).toMatchObject({
			costUsd: 0.253836,
			costEstimated: true,
			inputTokens: 883492,
			cacheReadTokens: 815104,
			outputTokens: 3555,
		})

		// 2. Antigravity run: inputTokens does not include cacheReadTokens.
		runDir(p, "20261210-190605-reviewer", {
			"meta.json": JSON.stringify({
				agent: "reviewer",
				engine: "agy",
				model: "gemini-4-hydrogen-high",
				usage: { inputTokens: 251910, cacheCreationTokens: 0, cacheReadTokens: 2018026, outputTokens: 15354, costUsd: null, turns: 1 },
			}),
			exit_code: "0\n",
			"report.md": "# Pass\n",
		})
		const agyRun = readRun(p, "20261210-190605-reviewer", { pricing })
		// 251910*1.5/1e6 + 2018026*0.075/1e6 + 15354*7.5/1e6 = 0.377865 + 0.15135195 + 0.115155 = 0.64437195
		expect(agyRun?.meta.usage).toMatchObject({
			costUsd: 0.644372,
			costEstimated: true,
		})

		// 3. Claude run with recorded cost keeps its reported cost untouched.
		runDir(p, "20261210-182236-shipper", {
			"meta.json": JSON.stringify({
				agent: "shipper",
				engine: "claude",
				model: "claude-opus-5-5",
				usage: { inputTokens: 56, cacheCreationTokens: 84186, cacheReadTokens: 2424656, outputTokens: 8542, costUsd: 1.33 },
			}),
			exit_code: "0\n",
			"report.md": "# Shipped\n",
		})
		const claudeRun = readRun(p, "20261210-182236-shipper", { pricing })
		expect(claudeRun?.meta.usage?.costUsd).toBe(1.33)
		expect(claudeRun?.meta.usage?.costEstimated).toBeUndefined()

		// 4. Unpriced model (cursor/auto) leaves costUsd null.
		runDir(p, "20261203-164121-shipper", {
			"meta.json": JSON.stringify({
				agent: "shipper",
				engine: "cursor",
				model: "auto",
				usage: { inputTokens: 77700, cacheCreationTokens: 0, cacheReadTokens: 265856, outputTokens: 4047, costUsd: null },
			}),
			exit_code: "0\n",
			"report.md": "# Done\n",
		})
		const autoRun = readRun(p, "20261203-164121-shipper", { pricing })
		expect(autoRun?.meta.usage?.costUsd).toBeNull()
		expect(autoRun?.meta.usage?.costEstimated).toBeUndefined()

		// 5. Zero tokens on a priced model leaves costUsd null (no $0.00 estimate).
		runDir(p, "20261210-150000-worker", {
			"meta.json": JSON.stringify({
				agent: "worker",
				engine: "codex",
				model: "gpt-6.2-sol",
				usage: { inputTokens: 0, cacheCreationTokens: 0, cacheReadTokens: 0, outputTokens: 0, costUsd: null },
			}),
			exit_code: "1\n",
		})
		const emptyRun = readRun(p, "20261210-150000-worker", { pricing })
		expect(emptyRun?.meta.usage?.costUsd).toBeNull()
		expect(emptyRun?.meta.usage?.costEstimated).toBeUndefined()
	})
})

describe("readChangelog", () => {
	it("rejects control separators the close reminder also rejects, and accepts a byte-order mark", () => {
		const base = "## 2026-W50\n- **2026-12-09** — A. (0001)"
		expect(parseChangelog(base).weeks[0]!.entries).toHaveLength(1)
		for (const ch of ["\x1c", "\x1f", "\x85"]) {
			expect(parseChangelog(base + ch).weeks).toEqual([])
			expect(parseChangelog(base.replace(" — ", " —" + ch)).weeks).toEqual([])
		}
		expect(parseChangelog("\ufeff" + base).weeks[0]!.entries).toHaveLength(1)
	})

	it("omits heading-only weeks", () => {
		expect(parseChangelog("## 2026-W50").weeks).toEqual([])
	})

	it("reports blank or multiline summaries and omits weeks with only rejected entries", () => {
		const result = parseChangelog([
			"## 2026-W50",
			"- **2026-12-09** —   (0008)",
			"- **2026-12-09** — First\u2028second. (0009)",
			"- **2026-12-09** — First\u2029second. (0010)",
			"- **2026-12-09** — First\rsecond. (0011)",
			"## 2026-W49",
			"- **2026-12-02** — A valid summary. (0012)",
		].join("\r\n"))
		expect(result.problems.map(({ line }) => line)).toEqual([2, 3, 4, 5])
		expect(result.weeks).toEqual([{
			week: "2026-W49",
			entries: [{ date: "2026-12-02", text: "A valid summary.", itemId: "0012" }],
		}])
	})

	it("keeps every entry of a changelog past the generic 200,000-character read limit", () => {
		const p = project()
		const lines = ["# Changelog", "", "## 2026-W50", ""]
		for (let i = 0; i < 1100; i++) {
			lines.push(`- **2026-12-09** — Entry ${i} ${"padded summary text ".repeat(9)}(${String(i).padStart(4, "0")})`)
		}
		const text = lines.join("\n")
		expect(text.length).toBeGreaterThan(200_000)
		writeFileSync(join(p.path, ".ana", "changelog.md"), text)

		const result = readChangelog(p)
		expect(result.problems).toEqual([])
		expect(result.weeks[0]!.entries).toHaveLength(1100)
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "changelog")).toMatchObject({ present: true, count: 1100 })
	})

	it("returns an empty unpresent result when .ana/changelog.md is missing", () => {
		const p = project()
		expect(readChangelog(p)).toEqual({ present: false, weeks: [], problems: [] })
	})

	it("parses ISO weeks newest first, skips malformed lines, and reports them", () => {
		const p = project()
		writeFileSync(
			join(p.path, ".ana", "changelog.md"),
			[
				"# Changelog",
				"",
				"## 2026-W49",
				"",
				"- **2026-12-03** — Older week entry. (0050)",
				"- bad line without date or id",
				"",
				"## 2026-W50",
				"",
				"- **2026-12-08** — Earlier in W50 (with note). (0067)",
				"- **2026-12-09** — Added the project changelog view. (0069)",
				"- **2026-02-30** — Invalid date skipped. (0072)",
				"stray prose line",
				"",
				"## 2026-12-09",
				"- **2026-12-09** — Under bad heading. (0073)",
			].join("\n"),
		)

		const result = readChangelog(p)
		expect(result.present).toBe(true)
		expect(result.weeks).toEqual([
			{
				week: "2026-W50",
				entries: [
					{ date: "2026-12-09", text: "Added the project changelog view.", itemId: "0069" },
					{ date: "2026-12-08", text: "Earlier in W50 (with note).", itemId: "0067" },
				],
			},
			{
				week: "2026-W49",
				entries: [{ date: "2026-12-03", text: "Older week entry.", itemId: "0050" }],
			},
		])
		expect(result.problems).toEqual([
			{ line: 6, text: "- bad line without date or id", reason: "expected `- **YYYY-MM-DD** — <entry> (NNNN)`" },
			{ line: 12, text: "- **2026-02-30** — Invalid date skipped. (0072)", reason: "invalid calendar date in entry" },
			{ line: 13, text: "stray prose line", reason: "unexpected line outside the changelog format" },
			{ line: 15, text: "## 2026-12-09", reason: "expected an ISO-week heading like ## 2026-W50" },
			{ line: 16, text: "- **2026-12-09** — Under bad heading. (0073)", reason: "entry is outside a valid week heading" },
		])
		expect(parseChangelog("").weeks).toEqual([])
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "changelog")).toMatchObject({ present: true, count: 3 })
	})
})
