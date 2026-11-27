import { afterAll, beforeAll, describe, expect, it } from "vitest"
import { needsLook, runs } from "./api.js"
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
