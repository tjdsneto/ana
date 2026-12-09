import type { IncomingMessage, ServerResponse } from "node:http"
import type { Config } from "./config.js"
import type { Db } from "./db.js"
import { notify } from "./db.js"
import { AGENT_NAME_RE, ISSUE_ID_RE, markLooked, projectEnabled, readAgentDetail, readAgents, readIssueDetail, readJson, readProjectDetail, readProjectInfo, readRegistry, readRegistryFull, readRunDetail, resolveRunDir, RUN_NAME_RE, type ProjectValidation, type ValidationProblem } from "./files.js"

// The read API, plus one write: marking a run looked at. That write records the same `looked` file as
// `ana runs look`, under a registered project's run folder. Other levers stay on the CLI.

interface DaemonState {
	override?: { intensity: string; until: string | null } | null
	lastFired?: Record<string, string>
	lastDecision?: Record<string, string>
	running?: { project: string; agent: string; runDir: string; started: string; trigger?: string; essential?: boolean }[]
}

type Json = Record<string, unknown> | unknown[]

const OUTCOMES = new Set(["running", "finished", "failed", "lost"])

function limitOf(url: URL, fallback: number, max: number): number {
	const n = Number(url.searchParams.get("limit") ?? fallback)
	return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), max) : fallback
}

export async function now(config: Config, db: Db): Promise<Json> {
	const state = readJson<DaemonState>(config.state, {})
	const presets = readJson<{ presets?: Record<string, { maxAgents?: number }> }>(config.autopilotConfig, {}).presets ?? {}
	const last = (await db.query<{ ts: Date; data: { intensity?: string } }>(
		"SELECT ts, data FROM events WHERE event = 'intensity' ORDER BY ts DESC, id DESC LIMIT 1",
	)).rows[0]
	const intensity = state.override?.intensity ?? last?.data.intensity ?? null
	const running = state.running ?? []
	return {
		intensity,
		intensitySince: last?.ts ?? null,
		override: state.override ?? null,
		slots: intensity ? presets[intensity]?.maxAgents ?? null : null,
		slotsUsed: running.filter((r) => !r.essential).length,
		running: running.map((r) => ({ ...r, name: r.runDir.split("/").at(-1) })),
		needsLook: await needsLook(db),
	}
}

// The same window as `ana runs` (`list_runs`): failed or lost, started within the last day, not marked looked.
// No limit, so a failure behind many newer runs still counts.
export async function needsLook(db: Db, at: Date = new Date()): Promise<unknown[]> {
	return (await db.query(
		`SELECT run_dir, project, agent, name, session_id, trig, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at
		FROM runs WHERE outcome IN ('failed', 'lost') AND looked_at IS NULL AND started <= $1 AND started > $1::timestamptz - interval '1 day'
		ORDER BY started DESC, name DESC`,
		[at],
	)).rows
}

export async function runs(db: Db, url: URL): Promise<Json> {
	const where: string[] = []
	const args: unknown[] = []
	for (const [param, column] of [["project", "project"], ["agent", "agent"], ["outcome", "outcome"]] as const) {
		const value = url.searchParams.get(param)
		if (!value || (param === "outcome" && !OUTCOMES.has(value))) continue
		args.push(value)
		where.push(`${column} = $${args.length}`)
	}
	args.push(limitOf(url, 100, 500))
	const sql = `SELECT run_dir, project, agent, name, session_id, trig, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at
		FROM runs ${where.length ? `WHERE ${where.join(" AND ")}` : ""} ORDER BY started DESC NULLS LAST, name DESC LIMIT $${args.length}`
	return (await db.query(sql, args)).rows
}

export function run(config: Config, project: string, name: string): Json | null {
	const found = readRegistry(config.registry).find((p) => p.name === project)
	if (!found || !RUN_NAME_RE.test(name)) return null
	const detail = readRunDetail(found, name)
	return detail ? { ...detail } : null
}

export async function agents(config: Config, db: Db): Promise<Json> {
	const state = readJson<DaemonState>(config.state, {})
	// The latest run of each agent, whatever started it (schedule, by hand, or a question).
	const last = new Map(
		(await db.query<{ project: string; agent: string; name: string; started: Date | null; trig: string | null; outcome: string }>(
			"SELECT DISTINCT ON (project, agent) project, agent, name, started, trig, outcome FROM runs ORDER BY project, agent, started DESC NULLS LAST, name DESC",
		)).rows.map((r) => [`${r.project}/${r.agent}`, { name: r.name, started: r.started, trigger: r.trig, outcome: r.outcome }]),
	)
	return readRegistry(config.registry).flatMap((project) =>
		readAgents(project).map((agent) => {
			const key = `${project.name}/${agent.name}`
			const [action, ...reason] = (state.lastDecision?.[key] ?? "").split("|")
			return {
				...agent,
				projectEnabled: projectEnabled(project),
				lastFired: state.lastFired?.[key] ?? null,
				lastRun: last.get(key) ?? null,
				lastDecision: action ? { action, reason: reason.join("|") } : null,
			}
		}),
	)
}

interface ValidationRow {
	project: string
	ok: boolean
	problems: ValidationProblem[]
	error: string | null
	checked_at: Date | null
}

function toValidation(row: ValidationRow | undefined): ProjectValidation | null {
	if (!row) return null
	return {
		ok: row.ok,
		problems: row.problems,
		error: row.error,
		checkedAt: row.checked_at ? row.checked_at.toISOString() : null,
	}
}

export async function projects(config: Config, db: Db): Promise<Json> {
	const { protocolVersion, projects: entries } = readRegistryFull(config.registry)
	// The latest run of each project, whatever started it.
	const last = new Map(
		(await db.query<{ project: string; agent: string; name: string; started: Date | null; outcome: string }>(
			"SELECT DISTINCT ON (project) project, agent, name, started, outcome FROM runs ORDER BY project, started DESC NULLS LAST, name DESC",
		)).rows.map((r) => [r.project, { agent: r.agent, name: r.name, started: r.started, outcome: r.outcome }]),
	)
	const validations = new Map(
		(await db.query<ValidationRow>(
			"SELECT project, ok, problems, error, checked_at FROM project_validation",
		)).rows.map((r) => [r.project, toValidation(r)!]),
	)
	return entries.map((entry) => {
		const info = readProjectInfo(entry)
		const status = !info.present ? "missing" : protocolVersion !== null && entry.appliedVersion < protocolVersion ? "behind" : "current"
		return {
			...entry,
			protocolVersion,
			status,
			...info,
			lastRun: last.get(entry.name) ?? null,
			validation: validations.get(entry.name) ?? null,
		}
	})
}

export async function project(config: Config, db: Db, name: string): Promise<Json | null> {
	const { protocolVersion, projects: entries } = readRegistryFull(config.registry)
	const entry = entries.find((p) => p.name === name)
	if (!entry) return null
	const info = readProjectInfo(entry)
	const status = !info.present ? "missing" : protocolVersion !== null && entry.appliedVersion < protocolVersion ? "behind" : "current"
	const runs = (await db.query(
		`SELECT run_dir, project, agent, name, session_id, trig, model, started, ended, exit_code, outcome, usage, inbox_post
		FROM runs WHERE project = $1 ORDER BY started DESC NULLS LAST, name DESC LIMIT 10`,
		[name],
	)).rows
	const validationRow = (await db.query<ValidationRow>(
		"SELECT project, ok, problems, error, checked_at FROM project_validation WHERE project = $1",
		[name],
	)).rows[0]
	return {
		...entry, protocolVersion, status, ...info, ...readProjectDetail(entry),
		agentList: readAgents(entry).map((a) => ({ name: a.name, description: a.description, enabled: a.enabled, problem: a.problem })),
		recentRuns: runs,
		lastRun: runs[0] ? { agent: runs[0].agent, name: runs[0].name, started: runs[0].started, outcome: runs[0].outcome } : null,
		validation: toValidation(validationRow),
	}
}

export async function log(db: Db, url: URL): Promise<Json> {
	const where: string[] = []
	const args: unknown[] = []
	for (const param of ["project", "agent", "event"] as const) {
		const value = url.searchParams.get(param)
		if (!value) continue
		args.push(value)
		where.push(`${param} = $${args.length}`)
	}
	const before = Number(url.searchParams.get("before"))
	if (Number.isFinite(before) && before > 0) {
		args.push(before)
		where.push(`id < $${args.length}`)
	}
	args.push(limitOf(url, 200, 1000))
	const sql = `SELECT e.id, e.ts, e.event, e.project, e.agent, e.data, r.usage AS "runUsage"
		FROM events e LEFT JOIN runs r ON r.run_dir = e.data->>'runDir'
		${where.length ? `WHERE ${where.map((w) => `e.${w}`).join(" AND ")}` : ""} ORDER BY e.id DESC LIMIT $${args.length}`
	return (await db.query(sql, args)).rows
}

function send(res: ServerResponse, status: number, body: unknown): void {
	res.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" })
	res.end(JSON.stringify(body))
}

async function readJsonBody(req: IncomingMessage): Promise<unknown> {
	const chunks: Buffer[] = []
	for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk))
	const text = Buffer.concat(chunks).toString("utf8")
	if (!text.trim()) return {}
	return JSON.parse(text) as unknown
}

async function look(config: Config, db: Db, req: IncomingMessage): Promise<Json> {
	const body = await readJsonBody(req)
	const requested = body && typeof body === "object" && Array.isArray((body as { runDirs?: unknown }).runDirs)
		? (body as { runDirs: unknown[] }).runDirs.filter((d): d is string => typeof d === "string")
		: []
	if (requested.length === 0) return { error: "name the runs" }
	const projects = readRegistry(config.registry)
	const looked: { runDir: string; lookedAt: string }[] = []
	const missing: string[] = []
	for (const runDir of requested) {
		const dir = resolveRunDir(projects, runDir)
		if (!dir) {
			missing.push(runDir)
			continue
		}
		const lookedAt = markLooked(dir)
		looked.push({ runDir: dir, lookedAt })
		await db.query("UPDATE runs SET looked_at = $1 WHERE run_dir = $2 OR run_dir = $3", [lookedAt, runDir, dir])
	}
	if (looked.length) await notify(db, "looked")
	return { looked, missing }
}

// Returns false when the request is not an API route, so the caller can serve the web app.
export async function handle(config: Config, db: Db, req: IncomingMessage, res: ServerResponse): Promise<boolean> {
	const url = new URL(req.url ?? "/", "http://localhost")
	if (!url.pathname.startsWith("/api/")) return false
	if (req.method === "POST" && url.pathname === "/api/runs/look") {
		try {
			const result = await look(config, db, req)
			const missing = (result as { missing?: string[] }).missing ?? []
			const looked = (result as { looked?: unknown[] }).looked ?? []
			if ("error" in (result as object) && looked.length === 0) send(res, 400, result)
			else send(res, missing.length && looked.length === 0 ? 404 : 200, result)
		} catch (err) {
			send(res, 400, { error: (err as Error).message })
		}
		return true
	}
	if (req.method !== "GET") {
		send(res, 405, { error: "read-only" })
		return true
	}
	try {
		const parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent)
		if (url.pathname === "/api/now") send(res, 200, await now(config, db))
		else if (url.pathname === "/api/runs") send(res, 200, await runs(db, url))
		else if (parts.length === 4 && parts[1] === "runs") {
			const detail = run(config, parts[2]!, parts[3]!)
			send(res, detail ? 200 : 404, detail ?? { error: "no such run" })
		} else if (url.pathname === "/api/agents") send(res, 200, await agents(config, db))
		else if (url.pathname === "/api/projects") send(res, 200, await projects(config, db))
		else if (parts.length === 5 && parts[1] === "projects" && parts[3] === "issues") {
			const entry = readRegistry(config.registry).find((p) => p.name === parts[2])
			if (!entry) send(res, 404, { error: "no such project" })
			else if (!ISSUE_ID_RE.test(parts[4]!)) send(res, 404, { error: "no such issue" })
			else {
				const detail = readIssueDetail(entry, parts[4]!)
				send(res, detail ? 200 : 404, detail ?? { error: "no such issue" })
			}
		}
		else if (parts.length === 5 && parts[1] === "projects" && parts[3] === "agents") {
			const entry = readRegistry(config.registry).find((p) => p.name === parts[2])
			if (!entry) send(res, 404, { error: "no such project" })
			else if (!AGENT_NAME_RE.test(parts[4]!)) send(res, 404, { error: "no such agent" })
			else {
				const detail = readAgentDetail(entry, parts[4]!)
				send(res, detail ? 200 : 404, detail ?? { error: "no such agent" })
			}
		}
		else if (parts.length === 3 && parts[1] === "projects") {
			const detail = await project(config, db, parts[2]!)
			send(res, detail ? 200 : 404, detail ?? { error: "no such project" })
		}
		else if (url.pathname === "/api/log") send(res, 200, await log(db, url))
		else send(res, 404, { error: "no such route" })
	} catch (err) {
		send(res, 500, { error: (err as Error).message })
	}
	return true
}
