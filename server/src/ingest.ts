import { createHash } from "node:crypto"
import { closeSync, openSync, readSync, statSync } from "node:fs"
import { notify, type Db } from "./db.js"
import { listRunNames, readRegistry, readRun, type Project, type RunRecord } from "./files.js"

// Keeps Postgres in step with the files the daemon writes: the dispatch log (append-only lines) and
// each project's run folders. The files stay the source of truth; the tables are what the app queries.

export interface Line {
	offset: number
	text: string
}

// Complete lines from `offset` on. A trailing line without its newline is still being written, so it
// is left for the next read. A file shorter than `offset` was replaced: read it from the start.
export function readNewLines(path: string, offset: number): { lines: Line[]; next: number; reset: boolean } {
	let size: number
	try {
		size = statSync(path).size
	} catch {
		return { lines: [], next: offset, reset: false }
	}
	const reset = size < offset
	const start = reset ? 0 : offset
	if (size === start) return { lines: [], next: start, reset }
	const buf = Buffer.alloc(size - start)
	const fd = openSync(path, "r")
	try {
		readSync(fd, buf, 0, buf.length, start)
	} finally {
		closeSync(fd)
	}
	const lines: Line[] = []
	let pos = 0
	for (;;) {
		const nl = buf.indexOf(0x0a, pos)
		if (nl === -1) break
		const text = buf.subarray(pos, nl).toString("utf8")
		if (text.trim()) lines.push({ offset: start + pos, text })
		pos = nl + 1
	}
	return { lines, next: start + pos, reset }
}

export interface LogEvent {
	ts: string
	event: string
	project?: string
	agent?: string
	runDir?: string
	[key: string]: unknown
}

export function parseEvent(text: string): LogEvent | null {
	try {
		const e = JSON.parse(text) as unknown
		if (e && typeof e === "object" && typeof (e as LogEvent).ts === "string" && typeof (e as LogEvent).event === "string") return e as LogEvent
	} catch {
		// a damaged line is skipped, not fatal
	}
	return null
}

// Read the log's new lines into `events`. Returns the run folders named by run events, to refresh.
export async function ingestLog(db: Db, logPath: string): Promise<{ inserted: number; runDirs: string[] }> {
	const row = (await db.query<{ read_offset: string }>("SELECT read_offset FROM ingest_state WHERE file = $1", [logPath])).rows[0]
	const { lines, next } = readNewLines(logPath, row ? Number(row.read_offset) : 0)
	let inserted = 0
	const runDirs = new Set<string>()
	for (const line of lines) {
		const e = parseEvent(line.text)
		if (!e) continue
		const key = createHash("sha256").update(`${line.offset}\0${line.text}`).digest("hex").slice(0, 32)
		const res = await db.query(
			`INSERT INTO events (line_key, line_offset, ts, event, project, agent, data)
			 VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (line_key) DO NOTHING`,
			[key, line.offset, e.ts, e.event, e.project ?? null, e.agent ?? null, e],
		)
		inserted += res.rowCount ?? 0
		if (e.event.startsWith("run.") && typeof e.runDir === "string") runDirs.add(e.runDir)
	}
	await db.query(
		`INSERT INTO ingest_state (file, read_offset) VALUES ($1, $2)
		 ON CONFLICT (file) DO UPDATE SET read_offset = EXCLUDED.read_offset`,
		[logPath, next],
	)
	return { inserted, runDirs: [...runDirs] }
}

// Upsert one run row. Returns true when the row was new or changed.
export async function upsertRun(db: Db, run: RunRecord): Promise<boolean> {
	const m = run.meta
	// A jsonb array parameter is serialized by pg as a Postgres array literal, not JSON; stringify it ourselves.
	const items = m.items && m.items.length ? JSON.stringify(m.items) : null
	const res = await db.query(
		`INSERT INTO runs (run_dir, project, agent, name, session_id, trig, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at, cause, items)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
		 ON CONFLICT (run_dir) DO UPDATE SET
			project = EXCLUDED.project, agent = EXCLUDED.agent, name = EXCLUDED.name, session_id = EXCLUDED.session_id,
			trig = EXCLUDED.trig, model = EXCLUDED.model, started = EXCLUDED.started, ended = EXCLUDED.ended,
			exit_code = EXCLUDED.exit_code, outcome = EXCLUDED.outcome, usage = EXCLUDED.usage, inbox_post = EXCLUDED.inbox_post,
			looked_at = EXCLUDED.looked_at, cause = EXCLUDED.cause, items = EXCLUDED.items
		 WHERE (runs.project, runs.agent, runs.name, runs.session_id, runs.trig, runs.model, runs.started, runs.ended,
				runs.exit_code, runs.outcome, runs.usage, runs.inbox_post, runs.looked_at, runs.cause, runs.items)
			IS DISTINCT FROM (EXCLUDED.project, EXCLUDED.agent, EXCLUDED.name, EXCLUDED.session_id, EXCLUDED.trig,
				EXCLUDED.model, EXCLUDED.started, EXCLUDED.ended, EXCLUDED.exit_code, EXCLUDED.outcome, EXCLUDED.usage,
				EXCLUDED.inbox_post, EXCLUDED.looked_at, EXCLUDED.cause, EXCLUDED.items)`,
		[
			run.runDir, run.project, run.agent, run.name, m.sessionId ?? null, m.trigger ?? null, m.model ?? null,
			m.started ?? null, m.ended ?? null, run.exitCode, run.outcome, m.usage ?? null, m.inboxPost ?? null,
			run.lookedAt, run.cause, items,
		],
	)
	return (res.rowCount ?? 0) > 0
}

// Refresh every run folder of every registered project. Catches runs that predate the log and any
// change the log does not announce (the daemon stamping meta.json after a run ends).
export async function scanRuns(db: Db, projects: Project[]): Promise<number> {
	let changed = 0
	for (const project of projects) {
		for (const name of listRunNames(project)) {
			const run = readRun(project, name)
			if (run && (await upsertRun(db, run))) changed++
		}
	}
	return changed
}

// One pass: the log, then the runs it named, then (when asked) every run folder. Notifies listeners
// once when anything changed.
export async function ingestOnce(db: Db, logPath: string, registryPath: string, fullScan: boolean): Promise<boolean> {
	const projects = readRegistry(registryPath)
	const { inserted, runDirs } = await ingestLog(db, logPath)
	let changed = inserted
	for (const runDir of runDirs) {
		const project = projects.find((p) => runDir.startsWith(`${p.path}/.ana/runs/`))
		const run = project && readRun(project, runDir.slice(project.path.length + "/.ana/runs/".length))
		if (run && (await upsertRun(db, run))) changed++
	}
	if (fullScan) changed += await scanRuns(db, projects)
	if (changed > 0) await notify(db, "changed")
	return changed > 0
}
