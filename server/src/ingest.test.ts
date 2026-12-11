import { appendFileSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import pg from "pg"
import { afterAll, beforeAll, describe, expect, it } from "vitest"
import { CHANNEL, connect, migrate, type Db } from "./db.js"
import { ingestOnce, readNewLines } from "./ingest.js"

describe("readNewLines", () => {
	it("returns only complete lines, and restarts when the file was replaced", () => {
		const file = join(mkdtempSync(join(tmpdir(), "ana-log-")), "dispatch.jsonl")
		writeFileSync(file, '{"a":1}\n{"b":2}\n{"c":')
		const first = readNewLines(file, 0)
		expect(first.lines.map((l) => l.text)).toEqual(['{"a":1}', '{"b":2}'])
		expect(first.lines[1]?.offset).toBe(8)
		appendFileSync(file, "3}\n")
		const second = readNewLines(file, first.next)
		expect(second.lines.map((l) => l.text)).toEqual(['{"c":3}'])
		writeFileSync(file, '{"d":4}\n')
		const third = readNewLines(file, second.next)
		expect(third.reset).toBe(true)
		expect(third.lines.map((l) => l.text)).toEqual(['{"d":4}'])
	})
})

// Against a real Postgres: DATABASE_URL_TEST (the toolbox sets it to the ana_test database).
const url = process.env.DATABASE_URL_TEST
describe.skipIf(!url)("ingestOnce", () => {
	let db: Db
	let listener: pg.Client
	const notes: string[] = []

	beforeAll(async () => {
		db = connect(url!)
		await db.query("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
		await migrate(db)
		listener = new pg.Client({ connectionString: url })
		await listener.connect()
		listener.on("notification", (m) => notes.push(m.payload ?? ""))
		await listener.query(`LISTEN ${CHANNEL}`)
	})
	afterAll(async () => {
		await listener.end()
		await db.end()
	})

	it("loads the log and the run folders, once, and notifies on change only", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-world-"))
		const project = join(root, "proj")
		const run = join(project, ".ana", "runs", "20261124-100006-project-manager")
		const old = join(project, ".ana", "runs", "20261123-090000-project-manager")
		mkdirSync(run, { recursive: true })
		mkdirSync(old, { recursive: true })
		writeFileSync(join(run, "meta.json"), JSON.stringify({ agent: "project-manager", engine: "codex", model: "gpt-6.2-sol", sessionId: "s1", started: "2026-11-24T10:00:06", trigger: "manual" }))
		writeFileSync(join(old, "meta.json"), JSON.stringify({ agent: "project-manager", engine: "claude", model: "claude-opus-5-5", sessionId: "s0", started: "2026-11-23T09:00:00", ended: "2026-11-23T09:05:00", exitCode: "0" }))
		writeFileSync(join(old, "exit_code"), "0\n")
		writeFileSync(join(old, "report.md"), "done\n")
		const registry = join(root, "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [{ name: "proj", path: project }] }))
		const log = join(root, "dispatch.jsonl")
		writeFileSync(log, [
			{ ts: "2026-11-24T10:00:00", event: "intensity", intensity: "low", previous: null },
			{ ts: "2026-11-24T10:00:06", event: "run.start", project: "proj", agent: "project-manager", runDir: run },
		].map((e) => JSON.stringify(e)).join("\n") + "\nnot json\n")

		expect(await ingestOnce(db, log, registry, true)).toBe(true)
		const events = (await db.query("SELECT event, project, agent FROM events ORDER BY id")).rows
		expect(events).toEqual([
			{ event: "intensity", project: null, agent: null },
			{ event: "run.start", project: "proj", agent: "project-manager" },
		])
		const runs = (await db.query("SELECT name, outcome, session_id, engine, model FROM runs ORDER BY name")).rows
		expect(runs).toEqual([
			{ name: "20261123-090000-project-manager", outcome: "finished", session_id: "s0", engine: "claude", model: "claude-opus-5-5" },
			{ name: "20261124-100006-project-manager", outcome: "running", session_id: "s1", engine: "codex", model: "gpt-6.2-sol" },
		])

		// Nothing new: no rows, no notification.
		await new Promise((r) => setTimeout(r, 100))
		const before = notes.length
		expect(await ingestOnce(db, log, registry, true)).toBe(false)
		await new Promise((r) => setTimeout(r, 100))
		expect(notes.length).toBe(before)
		expect(before).toBeGreaterThan(0)

		// The run ends: the log line names it, so its row refreshes in the same pass.
		writeFileSync(join(run, "exit_code"), "0\n")
		writeFileSync(join(run, "report.md"), "plan\n")
		writeFileSync(join(run, "meta.json"), JSON.stringify({ agent: "project-manager", sessionId: "s1", started: "2026-11-24T10:00:06", ended: "2026-11-24T10:10:57", exitCode: "0", usage: { costUsd: 4.52 } }))
		appendFileSync(log, JSON.stringify({ ts: "2026-11-24T10:10:57", event: "run.end", project: "proj", agent: "project-manager", runDir: run, outcome: "finished" }) + "\n")
		expect(await ingestOnce(db, log, registry, false)).toBe(true)
		const ended = (await db.query("SELECT outcome, usage FROM runs WHERE session_id = 's1'")).rows[0]
		expect(ended).toEqual({ outcome: "finished", usage: { costUsd: 4.52 } })
		expect((await db.query("SELECT count(*)::int AS n FROM events")).rows[0].n).toBe(3)
	})

	it("stores a failure reason and the item each failed run worked on", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-cause-"))
		const project = join(root, "proj")
		mkdirSync(join(project, ".ana", "runs"), { recursive: true })
		const write = (name: string, meta: Record<string, unknown>, files: Record<string, string>): void => {
			const dir = join(project, ".ana", "runs", name)
			mkdirSync(dir)
			writeFileSync(join(dir, "meta.json"), JSON.stringify(meta))
			for (const [file, text] of Object.entries(files)) writeFileSync(join(dir, file), text)
		}
		// A 402 in the final message (the engine's JSON result) is the reason.
		write("20261209-100000-worker", { agent: "worker", items: ["0073"] }, { exit_code: "0\n", "output.json": JSON.stringify({ result: "API Error: 402 Insufficient Balance" }) })
		// A stderr-only failure takes its last meaningful line.
		write("20261209-101000-worker", { agent: "worker", items: ["0073"] }, { exit_code: "0\n", "stderr.log": "noise\nDeepSeek key read failed\n" })
		// A run with no output falls back to the exit code.
		write("20261209-102000-reviewer", { agent: "reviewer", items: ["0067"] }, { exit_code: "1\n" })
		const registry = join(root, "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [{ name: "proj", path: project }] }))
		const log = join(root, "dispatch.jsonl")
		writeFileSync(log, "")

		expect(await ingestOnce(db, log, registry, true)).toBe(true)
		const runs = (await db.query("SELECT name, cause, items FROM runs WHERE name LIKE '20261209-%' ORDER BY name")).rows
		expect(runs).toEqual([
			{ name: "20261209-100000-worker", cause: "API Error: 402 Insufficient Balance", items: ["0073"] },
			{ name: "20261209-101000-worker", cause: "DeepSeek key read failed", items: ["0073"] },
			{ name: "20261209-102000-reviewer", cause: "exit 1, ended with no output", items: ["0067"] },
		])
	})

	it("ingests drift.json and removes stale rows on update", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-drift-"))
		const registry = join(root, "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [] }))
		const log = join(root, "dispatch.jsonl")
		writeFileSync(log, "")
		const driftFile = join(root, "drift.json")
		writeFileSync(driftFile, JSON.stringify({
			checkedAt: "2026-12-10T00:00:00",
			projects: {
				proj: {
					checkedAt: "2026-12-10T00:00:00",
					agents: [
						{ agent: "worker", template: "worker", copied: "2026-12-01", sha256: "abc", original: "commit 1", state: "behind", templateChanged: true, localChanged: false, templateDiff: "+new", localDiff: null, error: null },
						{ agent: "reviewer", template: "reviewer", copied: "2026-12-01", sha256: "def", original: "the current template", state: "current", templateChanged: false, localChanged: false, templateDiff: null, localDiff: null, error: null },
					],
				},
			},
		}))

		expect(await ingestOnce(db, log, registry, false, driftFile)).toBe(true)
		expect(await ingestOnce(db, log, registry, false, driftFile)).toBe(false)

		writeFileSync(driftFile, JSON.stringify({
			checkedAt: "2026-12-10T00:01:00",
			projects: {
				proj: {
					checkedAt: "2026-12-10T00:01:00",
					agents: [
						{ agent: "worker", template: "worker", copied: "2026-12-01", sha256: "abc", original: "commit 1", state: "both", templateChanged: true, localChanged: true, templateDiff: "+new", localDiff: "+edit", error: null },
					],
				},
			},
		}))
		expect(await ingestOnce(db, log, registry, false, driftFile)).toBe(true)
		const rows = (await db.query("SELECT agent, state, local_diff FROM agent_drift ORDER BY agent")).rows
		expect(rows).toEqual([{ agent: "worker", state: "both", local_diff: "+edit" }])
	})

	it("estimates token-only run costs from pricing.json and re-prices when pricing changes", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-pricing-"))
		const project = join(root, "proj")
		const run = join(project, ".ana", "runs", "20261210-152100-reviewer")
		mkdirSync(run, { recursive: true })
		writeFileSync(
			join(run, "meta.json"),
			JSON.stringify({
				agent: "reviewer",
				engine: "codex",
				model: "gpt-6.2-sol",
				started: "2026-12-10T15:21:00",
				ended: "2026-12-10T15:24:00",
				exitCode: "0",
				usage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: null },
			}),
		)
		writeFileSync(join(run, "exit_code"), "0\n")
		writeFileSync(join(run, "report.md"), "Pass\n")
		const registry = join(root, "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [{ name: "proj", path: project }] }))
		const log = join(root, "dispatch.jsonl")
		writeFileSync(log, "")
		const pricingFile = join(root, "pricing.json")
		writeFileSync(
			pricingFile,
			JSON.stringify({
				engines: {
					codex: {
						inputIncludesCacheRead: true,
						models: { "gpt-6.2-sol": { input: 2.0, cacheRead: 0.1, output: 10.0 } },
					},
				},
			}),
		)

		expect(await ingestOnce(db, log, registry, true, undefined, undefined, pricingFile)).toBe(true)
		const first = (await db.query("SELECT usage FROM runs WHERE name = '20261210-152100-reviewer'")).rows[0] as {
			usage: { costUsd: number; costEstimated: boolean }
		}
		expect(first.usage.costUsd).toBeCloseTo(0.253836, 6)
		expect(first.usage.costEstimated).toBe(true)

		// Updating pricing.json re-prices the stored run on the next full scan without touching meta.json.
		writeFileSync(
			pricingFile,
			JSON.stringify({
				engines: {
					codex: {
						inputIncludesCacheRead: true,
						models: { "gpt-6.2-sol": { input: 4.0, cacheRead: 0.2, output: 20.0 } },
					},
				},
			}),
		)
		expect(await ingestOnce(db, log, registry, true, undefined, undefined, pricingFile)).toBe(true)
		const repriced = (await db.query("SELECT usage FROM runs WHERE name = '20261210-152100-reviewer'")).rows[0] as {
			usage: { costUsd: number; costEstimated: boolean }
		}
		expect(repriced.usage.costUsd).toBeCloseTo(0.507673, 6)
		expect(repriced.usage.costEstimated).toBe(true)
	})
})
