import { createHash } from "node:crypto"
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http"
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest"
import { agents, handle, issue as issueApi, issues, log, needsLook, now, project as projectApi, projects, runs, templates, type TemplateCopyView, type TemplateView } from "./api.js"
import { loadConfig, type Config } from "./config.js"
import { CHANNEL, connect, migrate, type Db } from "./db.js"
import { ingestLog, ingestOnce } from "./ingest.js"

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
		await db.query("TRUNCATE runs, events, agent_drift, project_drift_checks, project_validation RESTART IDENTITY")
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

	async function listen(server: Server): Promise<string> {
		await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve))
		const address = server.address()
		if (!address || typeof address === "string") throw new Error("Expected a TCP address")
		return `http://127.0.0.1:${address.port}`
	}

	it("shows daemon schedule metadata only for the current agent schedule", async () => {
		const root = join(home, "schedule-project")
		const ana = join(root, ".ana")
		const folder = join(ana, "agents", "daily")
		mkdirSync(folder, { recursive: true })
		writeFileSync(join(ana, "settings.json"), JSON.stringify({ autopilot: { enabled: true, maxAgents: 2 } }))
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "schedule", path: root }] }))
		const file = join(folder, "agent.md")
		const agentFile = (schedule: string) =>
			`---\nengine: codex\nfallbacks: claude/sonnet, cursor/auto\ntriggerSchedule: ${schedule}\n---\nRun the fixture.\n`
		writeFileSync(file, agentFile("daily"))
		writeFileSync(config.state, JSON.stringify({
			agentSchedules: { "schedule/daily": { raw: "daily", label: "Daily at 09:00", nextDue: "2026-12-11T09:00" } },
			failures: { "schedule/daily": { count: 2 } },
		}))
		try {
			expect(await agents(config, db)).toMatchObject([{
				projectMaxAgents: 2, engine: "codex", fallbacks: ["claude/sonnet", "cursor/auto"],
				scheduleLabel: "Daily at 09:00", nextDue: "2026-12-11T09:00", failureCount: 2,
			}])
			writeFileSync(file, agentFile("weekly"))
			expect(await agents(config, db)).toMatchObject([{ scheduleLabel: null, nextDue: null }])
		} finally {
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
			writeFileSync(config.state, JSON.stringify({}))
		}
	})

	it("shows a run start for an item-triggered agent and no launch for a schedule baseline", async () => {
		const root = join(home, "dispatch-project")
		for (const [name, trigger] of [["daily", "triggerSchedule: daily"], ["worker", "triggerAssigned: true"]]) {
			const folder = join(root, ".ana", "agents", name)
			mkdirSync(folder, { recursive: true })
			writeFileSync(join(folder, "agent.md"), `---\n${trigger}\n---\nRun the fixture.\n`)
		}
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "proj", path: root }] }))
		writeFileSync(config.state, JSON.stringify({ lastFired: { "proj/daily": at.toISOString() } }))
		const dispatch = join(home, "fixture-dispatch.jsonl")
		writeFileSync(dispatch, [
			{ event: "decision", action: "baseline", project: "proj", agent: "daily", ts: at.toISOString() },
			{ event: "run.start", trigger: "issue ready", project: "proj", agent: "worker", ts: hoursAgo(2).toISOString() },
			{ event: "run.start", trigger: "issue ready", project: "proj", agent: "worker", ts: hoursAgo(1).toISOString() },
			{ event: "run.end", project: "proj", agent: "worker", ts: at.toISOString() },
		].map((event) => JSON.stringify(event)).join("\n") + "\n")
		try {
			await ingestLog(db, dispatch)
			expect(await agents(config, db)).toEqual(expect.arrayContaining([
				expect.objectContaining({ name: "daily", lastFired: null }),
				expect.objectContaining({ name: "worker", lastFired: hoursAgo(1).toISOString() }),
			]))
		} finally {
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
			writeFileSync(config.state, JSON.stringify({}))
		}
	})

	it("proxies only valid lever requests, refreshes the log, and relays helper refusals", async () => {
		const calls: unknown[] = []
		const helper = createServer(async (req, res) => {
			let raw = ""
			for await (const chunk of req) raw += String(chunk)
			const body = JSON.parse(raw)
			calls.push([req.url, body, req.headers.origin, req.headers.authorization])
			const success = body.id === "0001"
			if (success) writeFileSync(config.dispatchLog, JSON.stringify({
				ts: at.toISOString(), event: "lever", project: "proj", action: "issue.ready", id: body.id, exitCode: 0,
			}) + "\n")
			const status = success ? 200 : body.id === "0002" ? 422 : 400
			res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(status === 400
				? { error: "unregistered project", exitCode: null }
				: { stdout: success ? "ready" : "", stderr: success ? "" : "already closed", exitCode: success ? 0 : 1 }))
		})
		writeFileSync(config.helperSecretFile, "lever-token\n", { mode: 0o600 })
		const cfg = { ...config, helperUrl: await listen(helper), webOrigin: "https://ana.example.test:8446" }
		const api = createServer((req, res) => void handle(cfg, db, req, res))
		const base = await listen(api)
		const post = (action: string, body: unknown, origin: string | null = base) => fetch(`${base}/api/levers/${action}`, {
			method: "POST", headers: { "content-type": "application/json", ...(origin === null ? {} : { origin }) }, body: JSON.stringify(body),
		})
		const look = (origin: string | null) => fetch(`${base}/api/runs/look`, {
			method: "POST", headers: { "content-type": "application/json", ...(origin === null ? {} : { origin }) },
			body: JSON.stringify({ runDirs: [join(home, "proj", ".ana", "runs", "20261127-090000-worker")] }),
		})
		try {
			expect((await post("toString", {})).status).toBe(404)
			expect((await post("issue.ready", { project: "proj", id: "0001", extra: "x" })).status).toBe(400)
			for (const origin of [null, "http://example.test", "null", "http://localhost.example.test"]) {
				const refused = await post("issue.ready", { project: "proj", id: "0001" }, origin)
				expect(refused.status).toBe(403)
				expect(await refused.json()).toEqual({ error: "Origin is not allowed" })
			}
			expect((await look(null)).status).toBe(403)
			expect((await look("http://example.test")).status).toBe(403)
			expect(calls).toHaveLength(0)
			const success = await post("issue.ready", { project: "proj", id: "0001" })
			expect(success.status).toBe(200)
			expect(await success.json()).toEqual({ stdout: "ready", stderr: "", exitCode: 0 })
			expect(calls[0]).toEqual(["/levers/issue.ready", { project: "proj", id: "0001" }, undefined, "Bearer lever-token"])
			for (const origin of [cfg.webOrigin, "http://localhost:8796"]) {
				calls.length = 0
				expect((await post("issue.ready", { project: "proj", id: "0001" }, origin)).status).toBe(200)
				expect(calls).toEqual([["/levers/issue.ready", { project: "proj", id: "0001" }, undefined, "Bearer lever-token"]])
			}
			calls.length = 0
			expect(await log(db, new URL(`${base}/api/log?event=lever`))).toMatchObject([
				{ event: "lever", data: { action: "issue.ready", id: "0001", exitCode: 0 } },
			])
			const failed = await post("issue.ready", { project: "proj", id: "0002" })
			expect(failed.status).toBe(422)
			expect(await failed.json()).toEqual({ stdout: "", stderr: "already closed", exitCode: 1 })
			const refused = await post("issue.ready", { project: "unknown", id: "0003" })
			expect(refused.status).toBe(400)
			expect(await refused.json()).toEqual({ error: "unregistered project", exitCode: null })
			expect(calls).toHaveLength(2)

			calls.length = 0
			rmSync(config.helperSecretFile)
			const missing = await post("issue.ready", { project: "proj", id: "0001" }, cfg.webOrigin)
			expect(missing.status).toBe(503)
			expect(await missing.json()).toMatchObject({ exitCode: null, error: expect.stringContaining("secret is missing") })
			expect(calls).toHaveLength(0)
		} finally {
			rmSync(config.helperSecretFile, { force: true })
			await Promise.all([new Promise<void>((resolve) => api.close(() => resolve())),
				new Promise<void>((resolve) => helper.close(() => resolve()))])
		}
	})

	it("proxies the intensity lever with no project and refuses a bad level or duration", async () => {
		const calls: unknown[] = []
		const helper = createServer(async (req, res) => {
			let raw = ""
			for await (const chunk of req) raw += String(chunk)
			calls.push([req.url, JSON.parse(raw)])
			res.writeHead(200, { "content-type": "application/json" }).end('{"stdout":"intensity: high","stderr":"","exitCode":0}')
		})
		writeFileSync(config.helperSecretFile, "lever-token\n", { mode: 0o600 })
		const cfg = { ...config, helperUrl: await listen(helper) }
		const api = createServer((req, res) => void handle(cfg, db, req, res))
		const base = await listen(api)
		const post = (body: unknown) => fetch(`${base}/api/levers/intensity.set`, {
			method: "POST", headers: { "content-type": "application/json", origin: base }, body: JSON.stringify(body),
		})
		try {
			for (const body of [
				{ level: "max", for: "" },
				{ level: "high", for: "forever" },
				{ level: "high", for: "0h" },
				{ level: "auto", for: "2h" },
				{ level: "auto", for: "change" },
				{ level: "high", for: "", project: "proj" },
				{ level: "high" },
				{ level: "high", for: 2 },
			]) {
				expect((await post(body)).status, JSON.stringify(body)).toBe(400)
			}
			expect(calls).toHaveLength(0)
			for (const body of [{ level: "high", for: "change" }, { level: "low", for: "2h" }, { level: "off", for: "" }, { level: "auto", for: "" }]) {
				const ok = await post(body)
				expect(ok.status).toBe(200)
				expect(await ok.json()).toMatchObject({ exitCode: 0 })
			}
			expect(calls).toEqual([
				["/levers/intensity.set", { level: "high", for: "change" }],
				["/levers/intensity.set", { level: "low", for: "2h" }],
				["/levers/intensity.set", { level: "off", for: "" }],
				["/levers/intensity.set", { level: "auto", for: "" }],
			])
		} finally {
			rmSync(config.helperSecretFile, { force: true })
			await Promise.all([new Promise<void>((resolve) => api.close(() => resolve())),
				new Promise<void>((resolve) => helper.close(() => resolve()))])
		}
	})

	it("marks Looked through the helper and updates the run before broadcasting", async () => {
		const name = "20261127-090000-worker"
		const root = join(home, "proj")
		const runDir = join(root, ".ana", "runs", name)
		const stamp = at.toISOString()
		mkdirSync(runDir, { recursive: true })
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "proj", path: root }] }))
		writeFileSync(join(runDir, "meta.json"), JSON.stringify({ agent: "worker", started: hoursAgo(3).toISOString() }))
		writeFileSync(join(runDir, "exit_code"), "1")
		const calls: unknown[] = []
		writeFileSync(config.helperSecretFile, "look-token\n", { mode: 0o600 })
		const helper = createServer(async (req, res) => {
			let raw = ""
			for await (const chunk of req) raw += String(chunk)
			calls.push([req.url, JSON.parse(raw), req.headers.authorization])
			writeFileSync(join(runDir, "looked"), stamp + "\n")
			res.writeHead(200, { "content-type": "application/json" }).end('{"exitCode":0}')
		})
		const cfg = { ...config, helperUrl: await listen(helper) }
		const api = createServer((req, res) => void handle(cfg, db, req, res))
		const base = await listen(api)
		const listener = await db.connect()
		try {
			await listener.query(`LISTEN ${CHANNEL}`)
			const notifications: (string | undefined)[] = []
			listener.on("notification", (message) => notifications.push(message.payload))
			await ingestOnce(db, config.dispatchLog, config.registry, true)
			const lookAt = (origin?: string) => fetch(`${base}/api/runs/look`, {
				method: "POST", headers: { "content-type": "application/json", ...(origin ? { origin } : {}) },
				body: JSON.stringify({ runDirs: [runDir, join(home, "missing")] }),
			})
			expect((await lookAt()).status).toBe(403)
			expect(calls).toEqual([])
			const response = await lookAt("http://127.0.0.1:8796")
			expect(response.status).toBe(200)
			expect(await response.json()).toMatchObject({ looked: [{ lookedAt: stamp }], missing: [join(home, "missing")] })
			expect(calls).toEqual([["/levers/runs.look", { project: "proj", run: name }, "Bearer look-token"]])
			expect((await db.query("SELECT looked_at FROM runs WHERE project = 'proj' AND name = $1", [name])).rows)
				.toEqual([{ looked_at: at }])
			await expect.poll(() => notifications).toContain("looked")

			calls.length = 0
			rmSync(config.helperSecretFile)
			const missing = await lookAt("http://127.0.0.1:8796")
			expect(missing.status).toBe(503)
			expect(await missing.json()).toMatchObject({ exitCode: null, error: expect.stringContaining("secret is missing") })
			expect(calls).toEqual([])
		} finally {
			await listener.query("UNLISTEN *")
			listener.removeAllListeners("notification")
			listener.release()
			await Promise.all([new Promise<void>((resolve) => api.close(() => resolve())),
				new Promise<void>((resolve) => helper.close(() => resolve()))])
			rmSync(root, { recursive: true })
			rmSync(config.helperSecretFile, { force: true })
			rmSync(config.dispatchLog, { force: true })
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
		}
	})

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

		const names = (await needsLook(db, at)).flatMap((g) => g.rows.map((r) => r.name))
		expect(names).toEqual(["old-failed", "old-lost"])
	})

	it("shows a checkout alert beside a later failure for the same issue, and hides a finished run with only a checkout note", async () => {
		const root = join(home, "checkout-alert-project")
		const alert = "20261209-150000-worker"
		const retry = "20261209-160000-worker"
		const note = "20261209-140000-worker"
		const cause = "Worker run wrote to the main checkout: server/src/api.ts"
		for (const [name, started, dirtied, writes] of [
			[note, hoursAgo(3), ["server/src/api.ts"], undefined],
			[alert, hoursAgo(2), ["server/src/api.ts"], ["server/src/api.ts"]],
			[retry, hoursAgo(1), undefined, undefined],
		] as const) {
			const folder = join(root, ".ana", "runs", name)
			mkdirSync(folder, { recursive: true })
			writeFileSync(join(folder, "meta.json"), JSON.stringify({
				agent: "worker", started, items: ["0042"], dirtiedMainCheckout: dirtied, mainCheckoutWrites: writes,
			}))
			writeFileSync(join(folder, "exit_code"), dirtied ? "0\n" : "1\n")
			if (dirtied) writeFileSync(join(folder, "report.md"), "Worker report.")
		}
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "proj", path: root }] }))
		try {
			await ingestOnce(db, config.dispatchLog, config.registry, true)
			const groups = await needsLook(db, at)
			expect(groups[0]?.rows).toMatchObject([
				{ name: retry, attempts: 1 },
				{ name: alert, reason: cause, outcome: "failed", attempts: 1 },
			])
			expect(groups.flatMap((g) => g.rows.map((r) => r.name))).not.toContain(note)
			const noteRow = (await db.query<{ outcome: string; cause: string | null }>(
				"SELECT outcome, cause FROM runs WHERE name = $1", [note],
			)).rows[0]
			expect(noteRow).toEqual({ outcome: "finished", cause: "Main checkout changed during worker run: server/src/api.ts" })
		} finally {
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
			rmSync(root, { recursive: true })
		}
	})

	it("groups needs-look by project and agent, folds retries of one item, and links each row to its issue", async () => {
		const ins = async (runDir: string, project: string, agent: string, name: string, started: Date, outcome: string, cause: string, items: string[] | null): Promise<void> => {
			await db.query(
				"INSERT INTO runs (run_dir, project, agent, name, started, outcome, cause, items) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
				[runDir, project, agent, name, started, outcome, cause, items ? JSON.stringify(items) : null],
			)
		}
		// ana/worker failed the same item three times (retries) → one folded row, attempts 3.
		await ins("/ana/.ana/runs/r1", "ana", "worker", "r1", hoursAgo(3), "failed", "API Error: 402 Insufficient Balance", ["0073"])
		await ins("/ana/.ana/runs/r2", "ana", "worker", "r2", hoursAgo(2), "failed", "API Error: 402 Insufficient Balance", ["0073"])
		await ins("/ana/.ana/runs/r3", "ana", "worker", "r3", hoursAgo(1), "failed", "API Error: 402 Insufficient Balance", ["0073"])
		// ana/reviewer failed a different item once.
		await ins("/ana/.ana/runs/r4", "ana", "reviewer", "r4", hoursAgo(4), "failed", "DeepSeek key read failed", ["0067"])
		// agent-tools/worker lost with no items → its own row, no issue link.
		await ins("/at/.ana/runs/r5", "agent-tools", "worker", "r5", hoursAgo(5), "lost", "process gone", null)

		const groups = await needsLook(db, at, { "ana/worker": { count: 3 }, "ana/reviewer": { count: 1 } })
		// Ordered by latest failure first, not registry order.
		expect(groups.map((g) => `${g.project}/${g.agent}`)).toEqual(["ana/worker", "ana/reviewer", "agent-tools/worker"])
		expect(groups[0]).toMatchObject({
			project: "ana",
			agent: "worker",
			failures: 3,
			rows: [{
				items: ["0073"],
				reason: "API Error: 402 Insufficient Balance",
				attempts: 3,
				runDirs: ["/ana/.ana/runs/r3", "/ana/.ana/runs/r2", "/ana/.ana/runs/r1"],
				outcome: "failed",
			}],
		})
		expect(groups[1]?.rows).toHaveLength(1)
		expect(groups[1]?.rows[0]).toMatchObject({ items: ["0067"], reason: "DeepSeek key read failed", attempts: 1 })
		expect(groups[2]).toMatchObject({ agent: "worker", failures: null, rows: [{ items: null, reason: "process gone", attempts: 1, outcome: "lost" }] })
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
			scheduleNext: { at: "2026-12-11T18:00", intensity: "high" },
			slots: 1,
		})

		// Friday 19:00 local: outside schedule windows, falls back to defaultIntensity (`high`, 2 slots).
		const fridayEvening = (await now(config, db, await localInstant("2026-12-11T19:00:00"))) as Record<string, unknown>
		expect(fridayEvening).toMatchObject({
			intensity: "high",
			intensityReason: "schedule default",
			override: null,
			scheduleNext: { at: "2026-12-11T22:00", intensity: "medium" },
			slots: 2,
		})

		// Saturday 01:00 local: matched by Friday's wrap-past-midnight rule (`medium`, 1 slot).
		const satEarly = (await now(config, db, await localInstant("2026-12-12T01:00:00"))) as Record<string, unknown>
		expect(satEarly).toMatchObject({
			intensity: "medium",
			intensityReason: "schedule fri 22:00-02:00",
			override: null,
			scheduleNext: { at: "2026-12-12T02:00", intensity: "high" },
			slots: 1,
		})

		// Active override (until in the future) takes precedence over the schedule.
		writeAutopilotFiles(cfg, { override: { intensity: "high", until: "2026-12-11T12:00" }, running: [] })
		const active = (await now(config, db, await localInstant("2026-12-11T10:00:00"))) as Record<string, unknown>
		expect(active).toMatchObject({
			intensity: "high",
			intensityReason: "manual until 2026-12-11T12:00",
			override: { intensity: "high", until: "2026-12-11T12:00" },
			// The schedule's own next change, which `--until-change` would end the override at.
			scheduleNext: { at: "2026-12-11T18:00", intensity: "high" },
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

		// Sunday 23:00 local: the next change is Monday's work window, a day later.
		const sunday = (await now(config, db, await localInstant("2026-12-13T23:00:00"))) as Record<string, unknown>
		expect(sunday).toMatchObject({ intensity: "high", scheduleNext: { at: "2026-12-14T08:00", intensity: "low" } })

		// No rules: the schedule never changes.
		writeAutopilotFiles({ presets: cfg.presets, defaultIntensity: "high" }, { override: null, running: [] })
		const flat = (await now(config, db, await localInstant("2026-12-11T10:00:00"))) as Record<string, unknown>
		expect(flat).toMatchObject({ intensity: "high", scheduleNext: null })
		expect(flat.levelSlots).toEqual({ off: 0, low: 1, medium: 1, high: 2 })
		writeAutopilotFiles({ presets: { high: { maxAgents: 3 } }, defaultIntensity: "high" }, { override: null, running: [] })
		const sparse = (await now(config, db, await localInstant("2026-12-11T10:00:00"))) as Record<string, unknown>
		expect(sparse.levelSlots).toEqual({ off: 0, low: 0, medium: 0, high: 3 })
	})

	it("returns the 24-hour run count and cost from SQL without a page cap", async () => {
		writeAutopilotFiles({ presets: { high: { maxAgents: 2 } }, defaultIntensity: "high" }, { override: null, running: [] })
		for (let i = 0; i < 125; i++) {
			await insert(`in-${String(i).padStart(3, "0")}`, new Date(hoursAgo(12).getTime() + i * 60_000), "finished", null, 1.5)
		}
		await insert("no-cost", hoursAgo(2), "finished", null, null)
		await insert("too-old", hoursAgo(25), "finished", null, 99)
		await insert("future", new Date(at.getTime() + 60_000), "finished", null, 50)

		const result = (await now(config, db, at)) as { last24h: { runs: number; costUsd: number; costEstimated: boolean } }
		expect(result.last24h.runs).toBe(126)
		expect(result.last24h.costUsd).toBeCloseTo(125 * 1.5, 6)
		expect(result.last24h.costEstimated).toBe(false)

		await db.query(
			`INSERT INTO runs (run_dir, project, agent, name, started, outcome, engine, model, usage)
			 VALUES ('/p/.ana/runs/est-1', 'p', 'worker', 'est-1', $1, 'finished', 'codex', 'gpt-6.2-sol', $2::jsonb)`,
			[hoursAgo(1), JSON.stringify({ costUsd: 0.25, costEstimated: true, inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555 })],
		)
		const withEstimate = (await now(config, db, at)) as { last24h: { runs: number; costUsd: number; costEstimated: boolean } }
		expect(withEstimate.last24h.runs).toBe(127)
		expect(withEstimate.last24h.costUsd).toBeCloseTo(125 * 1.5 + 0.25, 6)
		expect(withEstimate.last24h.costEstimated).toBe(true)
	})

	it("reports the run holding an issue and drops its live activity when the run ends", async () => {
		const alpha = join(home, "activity")
		const issueDir = join(alpha, ".ana", "issues")
		mkdirSync(issueDir, { recursive: true })
		writeFileSync(config.registry, JSON.stringify({
			projects: [{ name: "activity", path: alpha, layout: "local", appliedVersion: 1 }],
		}))
		const run = "20261210-090000-worker"
		const live = { kind: "run", run: { name: run, agent: "worker", engine: "codex", model: "gpt-6.2-sol", started: at.toISOString() } }
		const writeItem = (id: string, body: string) => writeFileSync(join(issueDir, `${id}-item.md`), `---\nid: "${id}"\n${body}\n---\n`)
		writeItem("0001", `state: in-progress\nassignee: worker\ntakenBy: ${run}`)
		writeItem("0002", "state: in-progress\nassignee: interactive-session\ntakenBy: chat-session")
		writeItem("0003", "state: in-progress\nassignee: worker\ntakenBy: crashed")
		writeItem("0004", "state: ready\nassignee: reviewer\ndispatchAfter: 2099-01-01T00:00:00Z\ndispatchDeferReason: checkout busy")
		writeItem("0005", "state: ready\nassignee: human\ninbox: ib-activity")
		writeItem("0006", "state: ready\nassignee: human\nhandedBy: reviewer\nreviewVerdict: pass\nreportInbox: ib-approval\nreportCommit: abc1234")
		await db.query(
			`INSERT INTO runs (run_dir, project, agent, name, started, ended, outcome, engine, model, items) VALUES
			 ('/activity/live', 'activity', 'worker', $1, $2, NULL, 'running', 'codex', 'gpt-6.2-sol', '["0001", "0002", "0003", "0004"]'),
			 ('/activity/finished', 'activity', 'worker', 'historical', $3, $3, 'finished', NULL, NULL, '["0001"]'),
			 ('/activity/crashed', 'activity', 'worker', 'crashed', $2, $3, 'lost', NULL, NULL, '["0003"]')`,
			[run, at, new Date(at.getTime() + 60_000)],
		)
		const byId = new Map((await issues(config, db, at)).map((item) => [item.id, item]))
		expect(byId.get("0001")?.activity).toEqual(live)
		expect(byId.get("0002")?.activity).toEqual({ kind: "session", sessionId: "chat-session" })
		expect(byId.get("0003")).toMatchObject({ meta: { state: "in-progress" }, activity: null })
		expect(byId.get("0004")).toMatchObject({ parked: true, meta: { dispatchDeferReason: "checkout busy" }, activity: null })
		expect(byId.get("0005")).toMatchObject({ waitsOnTiago: true, inbox: "ib-activity", activity: null })
		expect(byId.get("0006")).toMatchObject({
			waitsOnTiago: true,
			inbox: null,
			meta: expect.objectContaining({ reviewVerdict: "pass", reportInbox: "ib-approval" }),
			activity: null,
		})
		expect(await projectApi(config, db, "activity", at)).toMatchObject({
			issues: expect.arrayContaining([expect.objectContaining({ id: "0001", activity: live })]),
		})

		await db.query("UPDATE runs SET outcome = 'finished', ended = $1 WHERE name = $2", [at, run])
		const ended = await issues(config, db, at)
		expect(ended.find((item) => item.id === "0001")?.activity).toBeNull()
		writeItem("0001", "state: ready\nassignee: shipper")
		const released = await issues(config, db, at)
		expect(released.find((item) => item.id === "0001")).toMatchObject({ meta: { state: "ready" }, activity: null })
	})

	it("returns every open issue across registered projects with dependencies, parked, human, odd backlog, and lastRun", async () => {
		const alpha = join(home, "alpha")
		const beta = join(home, "beta")
		mkdirSync(join(alpha, ".ana", "issues", "closed"), { recursive: true })
		mkdirSync(join(beta, ".ana", "issues"), { recursive: true })
		writeFileSync(join(alpha, ".ana", "issues", "closed", "0001-done.md"), '---\nid: "0001"\ntitle: "Done"\nstate: done\n---\n')
		writeFileSync(join(alpha, ".ana", "issues", "0002-ready.md"), '---\nid: "0002"\ntitle: "Ready after 0001"\nstate: ready\nassignee: worker\nseverity: high\ndependsOn: "0001"\n---\n')
		writeFileSync(join(alpha, ".ana", "issues", "0003-blocked.md"), '---\nid: "0003"\ntitle: "Blocked"\nstate: ready\nassignee: worker\nseverity: critical\ndependsOn: "0002, 0099"\n---\n')
		writeFileSync(join(alpha, ".ana", "issues", "0004-human.md"), '---\nid: "0004"\ntitle: "Needs Tiago"\nstate: ready\nassignee: human\nseverity: low\ninbox: ib-tiago\n---\n')
		writeFileSync(join(alpha, ".ana", "issues", "0005-odd.md"), '---\nid: "0005"\ntitle: "Backlog human"\nstate: backlog\nassignee: human\nseverity: high\n---\n')
		writeFileSync(join(beta, ".ana", "issues", "0010-parked.md"), '---\nid: "0010"\ntitle: "Parked"\nstate: ready\nassignee: worker\nseverity: medium\npriority: "1"\ndispatchAfter: "2026-12-10T14:00:00"\n---\n')
		writeFileSync(join(beta, ".ana", "issues", "0011-due.md"), '---\nid: "0011"\ntitle: "Past due"\nstate: ready\nassignee: worker\nseverity: medium\npriority: "2"\ndispatchAfter: "2026-12-10T10:00:00"\n---\n')
		writeFileSync(join(beta, ".ana", "issues", "0012-tagged.md"), '---\nid: "0012"\ntitle: "Tagged"\nstate: ready\nassignee: worker\ntype: bug\ntags: "component-web, visual,component-web"\npriority: "0"\nsize: "13"\n---\n')

		writeFileSync(
			config.registry,
			JSON.stringify({
				protocolVersion: 1,
				projects: [
					{ name: "alpha", path: alpha, layout: "local", appliedVersion: 1 },
					{ name: "beta", path: beta, layout: "local", appliedVersion: 1 },
				],
			}),
		)

		const noon = await localInstant("2026-12-10T12:00:00")
		await db.query(
			`INSERT INTO runs (run_dir, project, agent, name, started, outcome, items) VALUES
			 ($1, 'alpha', 'worker', '20261210-080000-worker', $2, 'failed', '["0003"]'),
			 ($3, 'alpha', 'worker', '20261210-090000-worker', $4, 'finished', '["0003", "0002"]'),
			 ($5, 'beta', 'worker', '20261210-070000-worker', $6, 'finished', '["0010"]')`,
			[
				`${alpha}/.ana/runs/20261210-080000-worker`, new Date(noon.getTime() - 4 * 3_600_000),
				`${alpha}/.ana/runs/20261210-090000-worker`, new Date(noon.getTime() - 3 * 3_600_000),
				`${beta}/.ana/runs/20261210-070000-worker`, new Date(noon.getTime() - 5 * 3_600_000),
			],
		)

		const list = await issues(config, db, noon)
		expect(list.map((i) => `${i.project}/${i.id}`)).toEqual([
			"alpha/0004",
			"alpha/0003",
			"alpha/0002",
			"alpha/0005",
			"beta/0010",
			"beta/0011",
			"beta/0012",
		])
		expect(list[0]).toMatchObject({ project: "alpha", id: "0004", waitsOnTiago: true, inbox: "ib-tiago", blocked: false, parked: false, lastRun: null })
		expect(list[1]).toMatchObject({
			project: "alpha",
			id: "0003",
			blocked: true,
			dependencies: [
				{ id: "0002", complete: false, status: "open", title: "Ready after 0001" },
				{ id: "0099", complete: false, status: "missing", title: null },
			],
			lastRun: { agent: "worker", name: "20261210-090000-worker", outcome: "finished" },
		})
		expect(list[2]).toMatchObject({
			project: "alpha",
			id: "0002",
			blocked: false,
			dependencies: [{ id: "0001", complete: true, status: "completed", title: "Done" }],
			lastRun: { agent: "worker", name: "20261210-090000-worker", outcome: "finished" },
		})
		expect(list[3]).toMatchObject({ project: "alpha", id: "0005", waitsOnTiago: false, oddAssignee: true })
		expect(list[4]).toMatchObject({ project: "beta", id: "0010", parked: true, lastRun: { name: "20261210-070000-worker" } })
		expect(list[5]).toMatchObject({ project: "beta", id: "0011", parked: false })
		// 0099's metadata and the existing tags ride on each summary; an item without them reads as unset.
		expect(list[6]).toMatchObject({ project: "beta", id: "0012", type: "bug", tags: ["component-web", "visual"], priority: 0, size: 13 })
		expect(list[4]).toMatchObject({ id: "0010", type: null, tags: [], priority: 1, size: null })
		for (const item of list.slice(0, 4)) expect(item).toMatchObject({ type: null, tags: [], priority: null, size: null })

		const alphaDetail = (await projectApi(config, db, "alpha", noon)) as { issues: typeof list }
		expect(alphaDetail.issues.find((i) => i.id === "0003")?.blocked).toBe(true)
		expect(alphaDetail.issues.find((i) => i.id === "0003")?.lastRun?.name).toBe("20261210-090000-worker")
		const betaDetail = (await projectApi(config, db, "beta", noon)) as { issues: typeof list }
		expect(betaDetail.issues.find((i) => i.id === "0012")).toMatchObject({ type: "bug", tags: ["component-web", "visual"], priority: 0, size: 13 })
		expect(betaDetail.issues.find((i) => i.id === "0011")).toMatchObject({ type: null, tags: [], priority: 2, size: null })
	})

	it("returns items and pages past 500 runs via offset", async () => {
		for (let i = 0; i < 520; i++) {
			const name = `r-${String(i).padStart(3, "0")}`
			const started = new Date(at.getTime() - (520 - i) * 60_000)
			const items = i === 519 ? JSON.stringify(["0080"]) : i === 0 ? JSON.stringify(["0001", "0002"]) : null
			await db.query(
				"INSERT INTO runs (run_dir, project, agent, name, started, outcome, items) VALUES ($1, 'ana', 'worker', $2, $3, 'finished', $4)",
				[`/ana/.ana/runs/${name}`, name, started, items],
			)
		}

		const p1 = (await runs(db, new URL("http://localhost/api/runs?limit=200&offset=0"))) as { name: string; items: string[] | null }[]
		const p2 = (await runs(db, new URL("http://localhost/api/runs?limit=200&offset=200"))) as { name: string; items: string[] | null }[]
		const p3 = (await runs(db, new URL("http://localhost/api/runs?limit=200&offset=400"))) as { name: string; items: string[] | null }[]

		expect(p1).toHaveLength(200)
		expect(p2).toHaveLength(200)
		expect(p3).toHaveLength(120)
		expect(p1[0]).toMatchObject({ name: "r-519", items: ["0080"] })
		expect(p3[119]).toMatchObject({ name: "r-000", items: ["0001", "0002"] })
		const names = new Set([...p1, ...p2, ...p3].map((r) => r.name))
		expect(names.size).toBe(520)
	})

	it("filters log events by agent and hides wait/skip decisions when asked", async () => {
		const addEvent = async (key: string, offset: number, ts: Date, event: string, project: string | null, agent: string | null, data: unknown): Promise<void> => {
			await db.query(
				"INSERT INTO events (line_key, line_offset, ts, event, project, agent, data) VALUES ($1, $2, $3, $4, $5, $6, $7)",
				[key, offset, ts, event, project, agent, JSON.stringify(data)],
			)
		}
		await addEvent("k1", 1, hoursAgo(5), "decision", "ana", "worker", { action: "wait", reason: "no slot" })
		await addEvent("k2", 2, hoursAgo(4), "decision", "ana", "worker", { action: "skip", reason: "no ready item" })
		await addEvent("k3", 3, hoursAgo(3), "decision", "ana", "worker", { action: "fire", reason: "1 ready item" })
		await addEvent("k4", 4, hoursAgo(2), "run.start", "ana", "worker", { trigger: "manual", runDir: "/ana/.ana/runs/r1" })
		await addEvent("k5", 5, hoursAgo(1), "decision", "ana", "reviewer", { action: "wait", reason: "cap" })
		await addEvent("k6", 6, hoursAgo(0.5), "decision", "ana", "worker", {})
		await addEvent("k7", 7, hoursAgo(0.25), "decision", "ana", "worker", { action: null })

		const workerAll = (await log(db, new URL("http://localhost/api/log?project=ana&agent=worker"))) as { line_key?: string; event: string; data: { action?: string | null } }[]
		expect(workerAll).toHaveLength(6)
		expect(workerAll.map((e) => e.data.action ?? e.event)).toEqual(["decision", "decision", "run.start", "fire", "skip", "wait"])

		const workerNoNoise = (await log(db, new URL("http://localhost/api/log?project=ana&agent=worker&hideWaitSkip=1"))) as { id: string; event: string; data: { action?: string | null } }[]
		expect(workerNoNoise.map((e) => e.data.action ?? e.event)).toEqual(["decision", "decision", "run.start", "fire"])
	})

	it("lists every template and installed copy across current, behind, local, both, unknown, and untracked states", async () => {
		const world = mkdtempSync(join(tmpdir(), "ana-tpl-api-"))
		const tplDir = join(world, "agent-layer", "templates", "agents")
		mkdirSync(join(tplDir, "worker"), { recursive: true })
		mkdirSync(join(tplDir, "reviewer"), { recursive: true })
		mkdirSync(join(tplDir, "shipper"), { recursive: true })

		const workerV1 = "---\nname: worker\ndescription: Builds items\n---\n\nWork on $project.\n"
		const workerV2 = "---\nname: worker\ndescription: Builds items\n---\n\nWork on $project.\nVerify tests.\n"
		const reviewerText = "---\nname: reviewer\ndescription: Reviews items\n---\n\nReview $project.\n"
		const shipperText = "---\nname: shipper\ndescription: Ships items\n---\n\nShip $project.\n"
		writeFileSync(join(tplDir, "worker", "agent.md"), workerV2)
		writeFileSync(join(tplDir, "reviewer", "agent.md"), reviewerText)
		writeFileSync(join(tplDir, "shipper", "agent.md"), shipperText)

		const sha = (s: string): string => createHash("sha256").update(s, "utf8").digest("hex")

		const projA = join(world, "alpha")
		const projB = join(world, "beta")
		for (const [p, name] of [[projA, "worker"], [projA, "reviewer"], [projA, "bare"], [projB, "worker"], [projB, "reviewer"], [projB, "lost"]] as const) {
			mkdirSync(join(p, ".ana", "agents", name), { recursive: true })
		}
		// alpha/worker: behind (copied v1, unmodified locally)
		writeFileSync(join(projA, ".ana", "agents", "worker", "agent.md"), workerV1.replace("$project", "alpha"))
		writeFileSync(join(projA, ".ana", "agents", "worker", "template.json"), JSON.stringify({ template: "worker", sha256: sha(workerV1), copied: "2026-12-01" }))
		// alpha/reviewer: current (copied current, unmodified locally)
		writeFileSync(join(projA, ".ana", "agents", "reviewer", "agent.md"), reviewerText.replace("$project", "alpha"))
		writeFileSync(join(projA, ".ana", "agents", "reviewer", "template.json"), JSON.stringify({ template: "reviewer", sha256: sha(reviewerText), copied: "2026-12-05" }))
		// alpha/bare: no template.json -> untracked
		writeFileSync(join(projA, ".ana", "agents", "bare", "agent.md"), "Custom agent.\n")
		// beta/worker: both (copied v1, edited locally)
		writeFileSync(join(projB, ".ana", "agents", "worker", "agent.md"), workerV1.replace("$project", "beta") + "Extra local rule.\n")
		writeFileSync(join(projB, ".ana", "agents", "worker", "template.json"), JSON.stringify({ template: "worker", sha256: sha(workerV1), copied: "2026-12-01" }))
		// beta/reviewer: local (copied current, edited locally; note NOT in drift.json yet -> server detects directly)
		writeFileSync(join(projB, ".ana", "agents", "reviewer", "agent.md"), reviewerText.replace("$project", "beta") + "Local checklist.\n")
		writeFileSync(join(projB, ".ana", "agents", "reviewer", "template.json"), JSON.stringify({ template: "reviewer", sha256: sha(reviewerText), copied: "2026-12-05" }))
		// beta/lost: unknown (unmatched sha256)
		writeFileSync(join(projB, ".ana", "agents", "lost", "agent.md"), "Old.\n")
		writeFileSync(join(projB, ".ana", "agents", "lost", "template.json"), JSON.stringify({ template: "worker", sha256: "0".repeat(64), copied: "2026-11-20" }))

		const registry = join(world, "agent-layer", "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [{ name: "alpha", path: projA }, { name: "beta", path: projB }] }))
		mkdirSync(join(world, "autopilot", "state"), { recursive: true })
		const log = join(world, "autopilot", "state", "dispatch.jsonl")
		writeFileSync(log, "")
		const driftFile = join(world, "autopilot", "state", "drift.json")
		writeFileSync(driftFile, JSON.stringify({
			checkedAt: "2026-12-10T00:10:00",
			projects: {
				alpha: {
					checkedAt: "2026-12-10T00:10:00",
					agents: [
						{ agent: "worker", template: "worker", copied: "2026-12-01", sha256: sha(workerV1), original: "commit 1111111111 (2026-12-01)", state: "behind", templateChanged: true, localChanged: false, templateDiff: "--- template worker (original)\n+++ template worker (current)\n@@ -4,3 +4,4 @@\n Work on alpha.\n+Verify tests.\n", localDiff: null, error: null },
					],
				},
				beta: {
					checkedAt: "2026-12-10T00:10:00",
					agents: [
						{ agent: "worker", template: "worker", copied: "2026-12-01", sha256: sha(workerV1), original: "commit 1111111111 (2026-12-01)", state: "both", templateChanged: true, localChanged: true, templateDiff: "--- template worker (original)\n+++ template worker (current)\n@@ -4,3 +4,4 @@\n Work on beta.\n+Verify tests.\n", localDiff: "--- template worker (original)\n+++ worker (project copy)\n@@ -4,3 +4,4 @@\n Work on beta.\n+Extra local rule.\n", error: null },
						{ agent: "lost", template: "worker", copied: "2026-11-20", sha256: "0".repeat(64), original: null, state: "unknown", templateChanged: false, localChanged: false, templateDiff: null, localDiff: null, error: "no version of template 'worker' has the sha256" },
					],
				},
			},
		}))

		await ingestOnce(db, log, registry, false, driftFile)
		const worldCfg = loadConfig({ ANA_HOME: world })
		const res = (await templates(worldCfg, db)) as {
			checkedAt: string | null
			templates: TemplateView[]
			untracked: { project: string; agent: string; reason: string }[]
		}
		rmSync(world, { recursive: true, force: true })

		expect(res.checkedAt).toBe((await localInstant("2026-12-10T00:10:00")).toISOString())
		expect(res.templates.map((t) => t.name)).toEqual(["reviewer", "shipper", "worker"])
		const byName = new Map(res.templates.map((t) => [t.name, t]))

		const reviewerCopies = byName.get("reviewer")!.copies
		expect(reviewerCopies.map((c: TemplateCopyView) => [c.project, c.state])).toEqual([["alpha", "current"], ["beta", "local"]])

		const workerCopies = byName.get("worker")!.copies
		expect(workerCopies.map((c: TemplateCopyView) => [c.project, c.agent, c.state])).toEqual([
			["alpha", "worker", "behind"],
			["beta", "lost", "unknown"],
			["beta", "worker", "both"],
		])
		expect(workerCopies[0]?.templateDiff).toContain("+Verify tests.")
		expect(workerCopies[2]?.localDiff).toContain("+Extra local rule.")
		expect(workerCopies[1]?.error).toContain("no version of template")

		expect(byName.get("shipper")!.copies).toEqual([])
		expect(res.untracked).toEqual([{ project: "alpha", agent: "bare", reason: "no template.json (origin not recorded)" }])
	})

	it("returns issue detail with runs that named it in meta.json, newest first, plus dependencies and blocks", async () => {
		const world = mkdtempSync(join(tmpdir(), "ana-issue-api-"))
		const alpha = join(world, "alpha")
		const beta = join(world, "beta")
		mkdirSync(join(alpha, ".ana", "issues"), { recursive: true })
		mkdirSync(join(beta, ".ana", "issues"), { recursive: true })
		writeFileSync(join(alpha, ".ana", "settings.json"), JSON.stringify({ version: 1, shipMode: "ship" }))
		writeFileSync(join(alpha, ".ana", "issues", "0069-base.md"), '---\nid: "0069"\ntitle: "Base"\nstate: ready\nassignee: worker\nfiledBy: "run:20261209-120000-reviewer"\n---\n\nBase body.\n')
		writeFileSync(join(alpha, ".ana", "issues", "0070-child.md"), '---\nid: "0070"\ntitle: "Child"\nstate: ready\nassignee: worker\ndependsOn: "0069"\n---\n\nChild body.\n')
		writeFileSync(join(beta, ".ana", "issues", "0070-other.md"), '---\nid: "0070"\ntitle: "Other"\nstate: ready\n---\n')

		const r1 = join(alpha, ".ana", "runs", "20261209-090000-worker")
		const r2 = join(alpha, ".ana", "runs", "20261209-120000-reviewer")
		const rOtherIssue = join(alpha, ".ana", "runs", "20261209-130000-worker")
		const rOtherProj = join(beta, ".ana", "runs", "20261209-140000-worker")
		for (const dir of [r1, r2, rOtherIssue, rOtherProj]) mkdirSync(dir, { recursive: true })
		writeFileSync(join(r1, "meta.json"), JSON.stringify({ agent: "worker", started: "2026-12-09T09:00:00Z", ended: "2026-12-09T09:05:00Z", exitCode: "0", items: ["0069"] }))
		writeFileSync(join(r1, "exit_code"), "0\n")
		writeFileSync(join(r1, "report.md"), "ok\n")
		writeFileSync(join(r2, "meta.json"), JSON.stringify({ agent: "reviewer", started: "2026-12-09T12:00:00Z", ended: "2026-12-09T12:02:00Z", exitCode: "1", items: ["0069", "0070"] }))
		writeFileSync(join(r2, "exit_code"), "1\n")
		writeFileSync(join(rOtherIssue, "meta.json"), JSON.stringify({ agent: "worker", started: "2026-12-09T13:00:00Z", exitCode: "0", items: ["0070"] }))
		writeFileSync(join(rOtherIssue, "exit_code"), "0\n")
		writeFileSync(join(rOtherProj, "meta.json"), JSON.stringify({ agent: "worker", started: "2026-12-09T14:00:00Z", exitCode: "0", items: ["0069"] }))
		writeFileSync(join(rOtherProj, "exit_code"), "0\n")

		mkdirSync(join(world, "agent-layer"), { recursive: true })
		const registry = join(world, "agent-layer", "registry.json")
		writeFileSync(registry, JSON.stringify({ projects: [{ name: "alpha", path: alpha }, { name: "beta", path: beta }] }))
		const logFile = join(world, "dispatch.jsonl")
		writeFileSync(logFile, "")
		await ingestOnce(db, logFile, registry, true)

		const worldCfg = loadConfig({ ANA_HOME: world })

		const detail69 = (await issueApi(worldCfg, db, "alpha", "0069")) as {
			id: string
			blocks: { id: string }[]
			runs: { name: string; agent: string; items: string[] }[]
			shipMode: { effective: string; source: string }
			filedRun: { agent: string; name: string; outcome: string } | null
		}
		const detail70 = (await issueApi(worldCfg, db, "alpha", "0070")) as {
			id: string
			blocked: boolean
			dependencies: { id: string; status: string }[]
			runs: { name: string }[]
			filedRun: unknown
		}
		rmSync(world, { recursive: true, force: true })

		expect(detail69.id).toBe("0069")
		expect(detail69.shipMode).toEqual({ effective: "ship", source: "project" })
		expect(detail69.blocks.map((b) => b.id)).toEqual(["0070"])
		expect(detail69.runs.map((r) => [r.name, r.agent])).toEqual([
			["20261209-120000-reviewer", "reviewer"],
			["20261209-090000-worker", "worker"],
		])

		expect(detail69.filedRun).toMatchObject({ agent: "reviewer", name: "20261209-120000-reviewer", outcome: "failed" })
		expect(detail70.filedRun).toBeNull()

		expect(detail70.blocked).toBe(true)
		expect(detail70.dependencies).toMatchObject([{ id: "0069", status: "open" }])
		expect(detail70.runs.map((r) => r.name)).toEqual([
			"20261209-130000-worker",
			"20261209-120000-reviewer",
		])
	})

	it("names the run that filed an issue: this project's, else the only one of that name", async () => {
		const world = mkdtempSync(join(tmpdir(), "ana-filed-run-"))
		const alpha = join(world, "alpha")
		mkdirSync(join(alpha, ".ana", "issues"), { recursive: true })
		mkdirSync(join(world, "agent-layer"), { recursive: true })
		writeFileSync(join(world, "agent-layer", "registry.json"), JSON.stringify({ projects: [{ name: "alpha", path: alpha }] }))
		const filed: Record<string, string> = {
			"0001": "run:20261209-090000-finder", "0002": "run:20261209-100000-finder", "0003": "run:20261209-110000-finder",
			"0004": "run:20261209-120000-finder", "0005": "run:../../etc", "0006": "claude:1c711b17-a723-4aa7-85cc-fc2e349b360d",
		}
		for (const [id, by] of Object.entries(filed)) {
			writeFileSync(join(alpha, ".ana", "issues", `${id}-x.md`), `---\nid: "${id}"\ntitle: "X"\nstate: backlog\nfiledBy: "${by}"\n---\n`)
		}
		for (const [project, name] of [
			["alpha", "20261209-090000-finder"], ["beta", "20261209-090000-finder"],
			["beta", "20261209-100000-finder"],
			["beta", "20261209-110000-finder"], ["gamma", "20261209-110000-finder"],
		]) {
			await db.query(
				"INSERT INTO runs (run_dir, project, agent, name, started, outcome) VALUES ($1, $2, 'finder', $3, $4, 'finished')",
				[`/${project}/.ana/runs/${name}`, project, name, at],
			)
		}
		try {
			const cfg = loadConfig({ ANA_HOME: world })
			const projectOf = async (id: string) => ((await issueApi(cfg, db, "alpha", id)) as { filedRun: { project: string } | null }).filedRun?.project ?? null
			expect(await Promise.all(Object.keys(filed).map(projectOf))).toEqual(["alpha", "beta", null, null, null, null])
		} finally {
			rmSync(world, { recursive: true, force: true })
		}
	})

	it("serves a session from the registry, and refuses an id that is not one", async () => {
		const registry = createServer((_req, res) => res.writeHead(200, { "content-type": "application/json" })
			.end(JSON.stringify({ found: true, session: { agent_type: "codex", state: "idle", title: "Fixture" } })))
		const upstream = await listen(registry)
		const cfg = loadConfig({ ANA_HOME: home, ANA_AGENT_REGISTRY_URL: upstream })
		const app = createServer((req, res) => void handle(cfg, db, req, res, async () => false))
		const base = await listen(app)
		try {
			const known = await fetch(`${base}/api/sessions/fixture-session-1`)
			expect([known.status, await known.json()]).toMatchObject([200, { id: "fixture-session-1", status: "known", engine: "codex", state: "idle" }])
			expect((await fetch(`${base}/api/sessions/${encodeURIComponent("../x/y/z")}`)).status).toBe(404)
		} finally {
			app.close()
			registry.close()
		}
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

		expect(await ingestOnce(db, log, registry, false, undefined, validatePath)).toBe(true)
		// Re-ingesting identical validate.json is a no-op.
		expect(await ingestOnce(db, log, registry, false, undefined, validatePath)).toBe(false)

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

		const badDetail = (await projectApi(cfg, db, "agent-tools")) as { validation: unknown }
		expect(badDetail.validation).toEqual(byName["agent-tools"]?.validation)
		const cleanDetail = (await projectApi(cfg, db, "clean")) as { validation: unknown }
		expect(cleanDetail.validation).toEqual(byName.clean?.validation)

		// Fixing the problem updates Postgres on the next ingest pass.
		writeFileSync(validatePath, JSON.stringify({
			checkedAt: "2026-12-09T18:56:00Z",
			projects: {
				clean: { project: "clean", root: cleanDir, ok: true, problems: [] },
				"agent-tools": { project: "agent-tools", root: badDir, ok: true, problems: [] },
			},
		}))
		expect(await ingestOnce(db, log, registry, false, undefined, validatePath)).toBe(true)
		const fixedDetail = (await projectApi(cfg, db, "agent-tools")) as { validation: { ok: boolean; problems: unknown[] } }
		expect(fixedDetail.validation.ok).toBe(true)
		expect(fixedDetail.validation.problems).toEqual([])
		rmSync(root, { recursive: true, force: true })
	})

	it("returns engine, model, and items on running runs, /api/runs, and project recentRuns", async () => {
		const root = join(home, "run-fields-project")
		const runningName = "20261210-152400-worker"
		const finishedName = "20261210-152100-reviewer"
		const runningDir = join(root, ".ana", "runs", runningName)
		const finishedDir = join(root, ".ana", "runs", finishedName)
		mkdirSync(runningDir, { recursive: true })
		mkdirSync(finishedDir, { recursive: true })
		writeFileSync(join(runningDir, "meta.json"), JSON.stringify({
			project: "proj",
			agent: "worker",
			started: "2026-12-10T15:24:00",
			engine: "agy",
			model: "gemini-4-hydrogen-high",
			items: ["0095"],
			trigger: "1 ready item; agy/gemini-4-hydrogen-high (cursor/auto unavailable)",
		}))
		writeFileSync(join(finishedDir, "meta.json"), JSON.stringify({
			project: "proj",
			agent: "reviewer",
			started: "2026-12-10T15:21:00",
			ended: "2026-12-10T15:24:00",
			engine: "codex",
			model: "gpt-6.2-sol",
			items: ["0044", "0069"],
			trigger: "2 ready items; codex/gpt-6.2-sol (cursor/auto unavailable)",
		}))
		writeFileSync(join(finishedDir, "exit_code"), "0\n")
		writeFileSync(join(finishedDir, "report.md"), "Pass.")
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "proj", path: root }] }))
		writeAutopilotFiles(
			{ presets: { high: { maxAgents: 2 } }, defaultIntensity: "high" },
			{ override: null, running: [{ project: "proj", agent: "worker", runDir: runningDir, started: "2026-12-10T15:24:00", trigger: "1 ready item; agy/gemini-4-hydrogen-high (cursor/auto unavailable)" }] },
		)
		try {
			await ingestOnce(db, config.dispatchLog, config.registry, true)
			const nowPayload = (await now(config, db, at)) as {
				running: { name: string; engine: string | null; model: string | null; items: string[] | null }[]
			}
			expect(nowPayload.running).toMatchObject([
				{ name: runningName, engine: "agy", model: "gemini-4-hydrogen-high", items: ["0095"] },
			])

			const runList = (await runs(db, new URL("http://localhost/api/runs?limit=10"))) as {
				name: string; engine: string | null; model: string | null; items: string[] | null
			}[]
			expect(runList.find((r) => r.name === finishedName)).toMatchObject({
				engine: "codex", model: "gpt-6.2-sol", items: ["0044", "0069"],
			})

			const proj = (await projectApi(config, db, "proj")) as {
				recentRuns: { name: string; engine: string | null; model: string | null; items: string[] | null }[]
			}
			expect(proj.recentRuns.find((r) => r.name === finishedName)).toMatchObject({
				engine: "codex", model: "gpt-6.2-sol", items: ["0044", "0069"],
			})
		} finally {
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
			writeFileSync(config.state, JSON.stringify({}))
			rmSync(root, { recursive: true, force: true })
		}
	})

	it("returns each running run's watchdog flags in order, and an empty list without them (0128)", async () => {
		const root = join(home, "watchdog-project")
		const flaggedName = "20261213-120000-worker"
		const plainName = "20261213-120500-reviewer"
		const brokenName = "20261213-121000-shipper"
		const flaggedDir = join(root, ".ana", "runs", flaggedName)
		const plainDir = join(root, ".ana", "runs", plainName)
		const brokenDir = join(root, ".ana", "runs", brokenName)
		for (const dir of [flaggedDir, plainDir, brokenDir]) mkdirSync(dir, { recursive: true })
		const quiet = { signal: "quiet", at: "2026-12-13T12:40:00", detail: "No activity for 40 minutes.", inboxPost: "e-1" }
		const repeat = { signal: "repeat", at: "2026-12-13T12:45:00", detail: "The same tool call 6 times among its last 10: Bash ls" }
		writeFileSync(join(flaggedDir, "meta.json"), JSON.stringify({
			project: "proj", agent: "worker", started: "2026-12-13T12:00:00", watchdog: [quiet, repeat],
		}))
		writeFileSync(join(plainDir, "meta.json"), JSON.stringify({ project: "proj", agent: "reviewer", started: "2026-12-13T12:05:00" }))
		writeFileSync(join(brokenDir, "meta.json"), "{ not json")
		writeFileSync(config.registry, JSON.stringify({ projects: [{ name: "proj", path: root }] }))
		writeAutopilotFiles(
			{ presets: { high: { maxAgents: 3 } }, defaultIntensity: "high" },
			{
				override: null,
				running: [
					{ project: "proj", agent: "worker", runDir: flaggedDir, started: "2026-12-13T12:00:00" },
					{ project: "proj", agent: "reviewer", runDir: plainDir, started: "2026-12-13T12:05:00" },
					{ project: "proj", agent: "shipper", runDir: brokenDir, started: "2026-12-13T12:10:00" },
				],
			},
		)
		try {
			const nowPayload = (await now(config, db, at)) as {
				running: { name: string; watchdog: { signal: string; at: string | null; detail: string }[] }[]
			}
			const byName = Object.fromEntries(nowPayload.running.map((r) => [r.name, r.watchdog]))
			expect(byName[flaggedName]).toEqual([
				{ signal: "quiet", at: quiet.at, detail: quiet.detail },
				{ signal: "repeat", at: repeat.at, detail: repeat.detail },
			])
			expect(byName[plainName]).toEqual([])
			expect(byName[brokenName]).toEqual([])
		} finally {
			writeFileSync(config.registry, JSON.stringify({ projects: [] }))
			writeFileSync(config.state, JSON.stringify({}))
			rmSync(root, { recursive: true, force: true })
		}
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
