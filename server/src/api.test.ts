import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs"
import type { IncomingMessage, ServerResponse } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterAll, beforeAll, describe, expect, it } from "vitest"
import { handle, needsLook, runs } from "./api.js"
import type { Config } from "./config.js"
import { connect, migrate, type Db } from "./db.js"

// Against a real Postgres: DATABASE_URL_TEST (the toolbox sets it to the ana_test database).
const url = process.env.DATABASE_URL_TEST
describe.skipIf(!url)("needsLook", () => {
	let db: Db

	beforeAll(async () => {
		db = connect(url!)
		await db.query("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
		await migrate(db)
	})
	afterAll(async () => {
		await db.end()
	})

	const at = new Date("2026-11-27T12:00:00Z")
	const hoursAgo = (h: number) => new Date(at.getTime() - h * 3_600_000)
	async function insert(name: string, started: Date, outcome: string, lookedAt: Date | null = null): Promise<void> {
		await db.query(
			"INSERT INTO runs (run_dir, project, agent, name, started, outcome, looked_at) VALUES ($1, 'proj', 'worker', $2, $3, $4, $5)",
			[`/proj/.ana/runs/${name}`, name, started, outcome, lookedAt],
		)
	}

	it("keeps a failure from the last day that sits behind more than 100 newer runs, with the window of ana runs", async () => {
		await insert("old-failed", hoursAgo(20), "failed")
		await insert("old-lost", hoursAgo(21), "lost")
		for (let i = 0; i < 150; i++) await insert(`newer-${String(i).padStart(3, "0")}`, new Date(hoursAgo(10).getTime() + i * 60_000), "finished")
		await insert("too-old", hoursAgo(25), "failed")
		await insert("looked", hoursAgo(5), "failed", hoursAgo(4))
		await insert("not-yet", new Date(at.getTime() + 60_000), "failed")
		await insert("fine", hoursAgo(3), "finished")

		// The newest 100 runs, what the Now page used to build the banner from, no longer hold the old failure.
		const newest = (await runs(db, new URL("http://localhost/api/runs?limit=100"))) as { name: string }[]
		expect(newest.map((r) => r.name)).not.toContain("old-failed")

		const names = ((await needsLook(db, at)) as { name: string }[]).map((r) => r.name)
		expect(names).toEqual(["old-failed", "old-lost"])
	})
})

describe("GET /api/projects/:name/changelog", () => {
	function testConfig(registryPath: string): Config {
		return {
			port: 0,
			databaseUrl: "",
			registry: registryPath,
			dispatchLog: "",
			state: "",
			autopilotConfig: "",
			staticDir: "",
		}
	}

	async function callGet(config: Config, path: string): Promise<{ status: number; body: unknown }> {
		let status = 0
		let raw = ""
		const req = { method: "GET", url: path } as IncomingMessage
		const res = {
			writeHead(code: number) {
				status = code
				return this
			},
			end(chunk?: unknown) {
				raw = typeof chunk === "string" ? chunk : ""
				return this
			},
		} as unknown as ServerResponse
		const handled = await handle(config, {} as Db, req, res)
		expect(handled).toBe(true)
		return { status, body: JSON.parse(raw) }
	}

	it("serves parsed changelog weeks with skipped malformed lines, and empty when missing", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-api-changelog-"))
		const projA = join(root, "proj-a")
		const projB = join(root, "proj-b")
		mkdirSync(join(projA, ".ana"), { recursive: true })
		mkdirSync(join(projB, ".ana"), { recursive: true })
		writeFileSync(
			join(projA, ".ana", "changelog.md"),
			[
				"## 2026-W50",
				"- **2026-12-09** — Shipped the changelog page. (0069)",
				"- broken bullet line",
				"",
				"## 2026-W49",
				"- **2026-12-02** — Earlier improvement. (0055)",
			].join("\n"),
		)
		const registry = join(root, "registry.json")
		writeFileSync(
			registry,
			JSON.stringify({
				protocolVersion: 1,
				projects: [
					{ name: "proj-a", path: projA, layout: "local", appliedVersion: 1 },
					{ name: "proj-b", path: projB, layout: "local", appliedVersion: 1 },
				],
			}),
		)
		const config = testConfig(registry)

		const resA = await callGet(config, "/api/projects/proj-a/changelog")
		expect(resA.status).toBe(200)
		expect(resA.body).toEqual({
			present: true,
			weeks: [
				{ week: "2026-W50", entries: [{ date: "2026-12-09", text: "Shipped the changelog page.", itemId: "0069" }] },
				{ week: "2026-W49", entries: [{ date: "2026-12-02", text: "Earlier improvement.", itemId: "0055" }] },
			],
			problems: [
				{ line: 3, text: "- broken bullet line", reason: "expected `- **YYYY-MM-DD** — <entry> (NNNN)`" },
			],
		})

		const resB = await callGet(config, "/api/projects/proj-b/changelog")
		expect(resB.status).toBe(200)
		expect(resB.body).toEqual({ present: false, weeks: [], problems: [] })

		const missing = await callGet(config, "/api/projects/no-such/changelog")
		expect(missing.status).toBe(404)
	})
})
