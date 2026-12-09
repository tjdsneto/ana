import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterAll, beforeAll, describe, expect, it } from "vitest"
import { needsLook, project, projects, runs } from "./api.js"
import { loadConfig } from "./config.js"
import { connect, migrate, type Db } from "./db.js"
import { ingestOnce } from "./ingest.js"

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

	it("ingests validate.json and serves validation problems on project summaries and details", async () => {
		const root = mkdtempSync(join(tmpdir(), "ana-api-validate-"))
		const makeProj = (name: string): string => {
			const dir = join(root, name)
			mkdirSync(join(dir, ".ana", "issues"), { recursive: true })
			mkdirSync(join(dir, ".ana", "agents"), { recursive: true })
			return dir
		}
		const cleanDir = makeProj("clean")
		const badDir = makeProj("agent-tools")
		const erroredDir = makeProj("errored")
		const uncheckedDir = makeProj("unchecked")

		const registry = join(root, "registry.json")
		writeFileSync(registry, JSON.stringify({
			protocolVersion: 1,
			projects: [
				{ name: "clean", path: cleanDir, layout: "local", appliedVersion: 1, appliedAt: "2026-12-09" },
				{ name: "agent-tools", path: badDir, layout: "local", appliedVersion: 1, appliedAt: "2026-12-09" },
				{ name: "errored", path: erroredDir, layout: "local", appliedVersion: 1, appliedAt: "2026-12-09" },
				{ name: "unchecked", path: uncheckedDir, layout: "local", appliedVersion: 1, appliedAt: "2026-12-09" },
			],
		}))
		const log = join(root, "dispatch.jsonl")
		writeFileSync(log, "")
		const validatePath = join(root, "validate.json")
		writeFileSync(validatePath, JSON.stringify({
			checkedAt: "2026-12-09T18:55:00Z",
			projects: {
				clean: { project: "clean", root: cleanDir, ok: true, problems: [] },
				"agent-tools": {
					project: "agent-tools",
					root: badDir,
					ok: false,
					problems: [{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" }],
				},
				errored: { project: "errored", root: erroredDir, ok: false, problems: [], error: "validate exited 2" },
			},
		}))

		expect(await ingestOnce(db, log, registry, false, validatePath)).toBe(true)
		// Re-ingesting identical validate.json is a no-op.
		expect(await ingestOnce(db, log, registry, false, validatePath)).toBe(false)

		const cfg = { ...loadConfig({ ANA_HOME: root }), registry, dispatchLog: log, validateFile: validatePath }
		const summary = (await projects(cfg, db)) as { name: string; validation: unknown }[]
		const byName = Object.fromEntries(summary.map((p) => [p.name, p]))

		expect(byName.clean?.validation).toEqual({
			ok: true,
			problems: [],
			error: null,
			checkedAt: "2026-12-09T18:55:00.000Z",
		})
		expect(byName["agent-tools"]?.validation).toEqual({
			ok: false,
			problems: [{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" }],
			error: null,
			checkedAt: "2026-12-09T18:55:00.000Z",
		})
		expect(byName.errored?.validation).toEqual({
			ok: false,
			problems: [],
			error: "validate exited 2",
			checkedAt: "2026-12-09T18:55:00.000Z",
		})
		expect(byName.unchecked?.validation).toBeNull()

		const badDetail = (await project(cfg, db, "agent-tools")) as { validation: unknown }
		expect(badDetail.validation).toEqual(byName["agent-tools"]?.validation)
		const cleanDetail = (await project(cfg, db, "clean")) as { validation: unknown }
		expect(cleanDetail.validation).toEqual(byName.clean?.validation)

		// Fixing the problem updates Postgres on the next ingest pass.
		writeFileSync(validatePath, JSON.stringify({
			checkedAt: "2026-12-09T18:56:00Z",
			projects: {
				clean: { project: "clean", root: cleanDir, ok: true, problems: [] },
				"agent-tools": { project: "agent-tools", root: badDir, ok: true, problems: [] },
			},
		}))
		expect(await ingestOnce(db, log, registry, false, validatePath)).toBe(true)
		const fixedDetail = (await project(cfg, db, "agent-tools")) as { validation: { ok: boolean; problems: unknown[] } }
		expect(fixedDetail.validation.ok).toBe(true)
		expect(fixedDetail.validation.problems).toEqual([])
	})
})
