import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest"
import { needsLook, now, runs } from "./api.js"
import { loadConfig, type Config } from "./config.js"
import { connect, migrate, type Db } from "./db.js"

// Against a real Postgres: DATABASE_URL_TEST (the toolbox sets it to the ana_test database).
const url = process.env.DATABASE_URL_TEST
describe.skipIf(!url)("api", () => {
	let db: Db
	let home: string
	let config: Config

	beforeAll(async () => {
		db = connect(url!)
		await db.query("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
		await migrate(db)
		home = mkdtempSync(join(tmpdir(), "ana-api-"))
		mkdirSync(join(home, "autopilot", "state"), { recursive: true })
		mkdirSync(join(home, "agent-layer"), { recursive: true })
		writeFileSync(join(home, "agent-layer", "registry.json"), JSON.stringify({ projects: [] }))
		config = loadConfig({ ANA_HOME: home })
	})
	afterAll(async () => {
		rmSync(home, { recursive: true, force: true })
		await db.end()
	})
	beforeEach(async () => {
		await db.query("TRUNCATE runs, events RESTART IDENTITY")
	})

	const at = new Date("2026-11-27T12:00:00Z")
	const hoursAgo = (h: number) => new Date(at.getTime() - h * 3_600_000)
	async function insert(name: string, started: Date, outcome: string, lookedAt: Date | null = null, costUsd: number | null = null): Promise<void> {
		const usage = costUsd === null ? null : JSON.stringify({ costUsd })
		await db.query(
			"INSERT INTO runs (run_dir, project, agent, name, started, outcome, looked_at, usage) VALUES ($1, 'proj', 'worker', $2, $3, $4, $5, $6)",
			[`/proj/.ana/runs/${name}`, name, started, outcome, lookedAt, usage],
		)
	}

	// Interpret a host-local naive timestamp in Postgres's TimeZone so tests pass under any DB zone.
	async function localInstant(naive: string): Promise<Date> {
		const row = (await db.query<{ ts: Date }>("SELECT ($1::timestamp AT TIME ZONE current_setting('TimeZone')) AS ts", [naive])).rows[0]!
		return row.ts
	}

	function writeAutopilotFiles(autopilotConfig: unknown, state: unknown): void {
		writeFileSync(config.autopilotConfig, JSON.stringify(autopilotConfig))
		writeFileSync(config.state, JSON.stringify(state))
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

	it("ignores an expired override, falls back to the schedule with its slots, and evaluates wrap rules", async () => {
		const cfg = {
			presets: { off: { maxAgents: 0 }, low: { maxAgents: 1 }, medium: { maxAgents: 1 }, high: { maxAgents: 2 } },
			schedule: [
				{ days: "mon-fri", from: "08:00", to: "18:00", intensity: "low" },
				{ days: "fri", from: "22:00", to: "02:00", intensity: "medium" },
			],
			defaultIntensity: "high",
		}
		writeAutopilotFiles(cfg, { override: { intensity: "high", until: "2026-11-27T08:47" }, running: [] })

		// Friday 10:00 local: expired override drops to the weekday schedule rule (`low`, 1 slot).
		const fridayWork = (await now(config, db, await localInstant("2026-12-11T10:00:00"))) as Record<string, unknown>
		expect(fridayWork).toMatchObject({
			intensity: "low",
			intensityReason: "schedule mon-fri 08:00-18:00",
			override: null,
			slots: 1,
		})

		// Friday 19:00 local: outside schedule windows, falls back to defaultIntensity (`high`, 2 slots).
		const fridayEvening = (await now(config, db, await localInstant("2026-12-11T19:00:00"))) as Record<string, unknown>
		expect(fridayEvening).toMatchObject({
			intensity: "high",
			intensityReason: "schedule default",
			override: null,
			slots: 2,
		})

		// Saturday 01:00 local: matched by Friday's wrap-past-midnight rule (`medium`, 1 slot).
		const satEarly = (await now(config, db, await localInstant("2026-12-12T01:00:00"))) as Record<string, unknown>
		expect(satEarly).toMatchObject({
			intensity: "medium",
			intensityReason: "schedule fri 22:00-02:00",
			override: null,
			slots: 1,
		})

		// Active override (until in the future) takes precedence over the schedule.
		writeAutopilotFiles(cfg, { override: { intensity: "high", until: "2026-12-11T12:00" }, running: [] })
		const active = (await now(config, db, await localInstant("2026-12-11T10:00:00"))) as Record<string, unknown>
		expect(active).toMatchObject({
			intensity: "high",
			intensityReason: "manual until 2026-12-11T12:00",
			override: { intensity: "high", until: "2026-12-11T12:00" },
			slots: 2,
		})

		// Override expires right at `until`.
		const exact = (await now(config, db, await localInstant("2026-12-11T12:00:00"))) as Record<string, unknown>
		expect(exact).toMatchObject({
			intensity: "low",
			intensityReason: "schedule mon-fri 08:00-18:00",
			override: null,
			slots: 1,
		})
	})

	it("returns the 24-hour run count and cost from SQL without a page cap", async () => {
		writeAutopilotFiles({ presets: { high: { maxAgents: 2 } }, defaultIntensity: "high" }, { override: null, running: [] })
		for (let i = 0; i < 125; i++) {
			await insert(`in-${String(i).padStart(3, "0")}`, new Date(hoursAgo(12).getTime() + i * 60_000), "finished", null, 1.5)
		}
		await insert("no-cost", hoursAgo(2), "finished", null, null)
		await insert("too-old", hoursAgo(25), "finished", null, 99)
		await insert("future", new Date(at.getTime() + 60_000), "finished", null, 50)

		const result = (await now(config, db, at)) as { last24h: { runs: number; costUsd: number } }
		expect(result.last24h.runs).toBe(126)
		expect(result.last24h.costUsd).toBeCloseTo(125 * 1.5, 6)
	})
})
