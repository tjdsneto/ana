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
		writeFileSync(join(run, "meta.json"), JSON.stringify({ agent: "project-manager", sessionId: "s1", started: "2026-11-24T10:00:06", trigger: "manual" }))
		writeFileSync(join(old, "meta.json"), JSON.stringify({ agent: "project-manager", sessionId: "s0", started: "2026-11-23T09:00:00", ended: "2026-11-23T09:05:00", exitCode: "0" }))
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
		const runs = (await db.query("SELECT name, outcome, session_id FROM runs ORDER BY name")).rows
		expect(runs).toEqual([
			{ name: "20261123-090000-project-manager", outcome: "finished", session_id: "s0" },
			{ name: "20261124-100006-project-manager", outcome: "running", session_id: "s1" },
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
})
