import { createHash } from "node:crypto"
import { existsSync, lstatSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs"
import { basename, join } from "node:path"
import { estimateUsageCost, type PricingTable } from "./pricing.js"

// The only code that reads project folders. Everything it opens is built from a registered project's
// root plus a name that matches a strict pattern, so a request can never walk outside `.ana/`.

export const RUN_NAME_RE = /^\d{8}-\d{6}-[a-z0-9][a-z0-9-]*$/
export const AGENT_NAME_RE = /^[a-z0-9][a-z0-9-]*$/

export interface Project {
	name: string
	path: string
}

export function readJson<T>(path: string, fallback: T): T {
	try {
		return JSON.parse(readFileSync(path, "utf8")) as T
	} catch {
		return fallback
	}
}

export function readText(path: string, limit = 200_000): string | null {
	try {
		const text = readFileSync(path, "utf8")
		return text.length > limit ? text.slice(0, limit) + "\n… (truncated)" : text
	} catch {
		return null
	}
}

export function readRegistry(path: string): Project[] {
	const data = readJson<{ projects?: { name: string; path: string }[] }>(path, {})
	return (data.projects ?? []).map((p) => ({ name: p.name, path: p.path }))
}

export interface ValidationProblem {
	area: string
	message: string
	ref: string | null
}

export interface ProjectValidation {
	ok: boolean
	problems: ValidationProblem[]
	error: string | null
	checkedAt: string | null
}

export interface ValidateEntry extends ProjectValidation {
	project: string
	root: string
}

// Parse `autopilot/state/validate.json`. Returns null when the file is missing or not a valid report,
// so a missing file before the first daemon tick leaves existing rows alone.
export function readValidateFile(path: string): ValidateEntry[] | null {
	const raw = readJson<Record<string, unknown> | null>(path, null)
	if (!raw || typeof raw !== "object" || Array.isArray(raw) || raw.projects == null) return null
	const topCheckedAt = typeof raw.checkedAt === "string" ? raw.checkedAt : null
	const rawList: [string, unknown][] = Array.isArray(raw.projects)
		? raw.projects.map((item, i) => [String((item as { project?: unknown })?.project ?? i), item])
		: typeof raw.projects === "object"
			? Object.entries(raw.projects as Record<string, unknown>)
			: []
	if (!Array.isArray(raw.projects) && typeof raw.projects !== "object") return null
	const entries: ValidateEntry[] = []
	for (const [key, value] of rawList) {
		if (!value || typeof value !== "object") continue
		const row = value as Record<string, unknown>
		const project = Array.isArray(raw.projects)
			? (typeof row.project === "string" && row.project ? row.project : key)
			: key
		if (!project) continue
		const root = typeof row.root === "string" ? row.root : ""
		const error = typeof row.error === "string" && row.error ? row.error : null
		const problems: ValidationProblem[] = Array.isArray(row.problems)
			? row.problems
				.filter((p): p is Record<string, unknown> => Boolean(p && typeof p === "object"))
				.map((p) => ({
					area: typeof p.area === "string" ? p.area : "",
					message: typeof p.message === "string" ? p.message : "",
					ref: typeof p.ref === "string" && p.ref ? p.ref : null,
				}))
			: []
		const ok = error === null && row.ok === true && problems.length === 0
		const checkedAt = typeof row.checkedAt === "string" ? row.checkedAt : topCheckedAt
		entries.push({ project, root, ok, problems, error, checkedAt })
	}
	return entries
}

// One pass undoes the two escapes ana_items._quote writes (`\\` and `\"`), the same as ana_items._unquote.
const unquote = (v: string): string => {
	if (v.length >= 2 && v[0] === v.at(-1) && (v[0] === '"' || v[0] === "'")) {
		const inner = v.slice(1, -1)
		return v[0] === '"' ? inner.replace(/\\(["\\])/g, "$1") : inner.replace(/''/g, "'")
	}
	return v
}

// Flat `key: value` frontmatter, the same subset agent-layer/scripts/ana_items.py writes.
export function parseFrontmatter(text: string): { meta: Record<string, string>; body: string } {
	if (!text.startsWith("---\n")) return { meta: {}, body: text }
	const end = text.indexOf("\n---\n", 4)
	if (end === -1) return { meta: {}, body: text }
	const meta: Record<string, string> = {}
	for (const line of text.slice(4, end).split("\n")) {
		if (!line.trim() || line.trimStart().startsWith("#")) continue
		const i = line.indexOf(":")
		if (i <= 0) continue
		meta[line.slice(0, i).trim()] = unquote(line.slice(i + 1).trim())
	}
	return { meta, body: text.slice(end + 5) }
}

export interface RunMeta {
	project?: string
	agent?: string
	sessionId?: string
	trigger?: string
	engine?: string | null
	model?: string | null
	started?: string
	ended?: string
	exitCode?: string | null
	usage?: Record<string, unknown> | null
	inboxPost?: string
	pid?: number
	dirtiedMainCheckout?: string[]
	// Paths of dirtiedMainCheckout the run's own engine record shows it writing (ana 0170).
	mainCheckoutWrites?: string[]
	resumedFrom?: string
	// The item ids this run was started for (the daemon's `items`), so a run links to the issue it worked on.
	items?: string[]
	goal?: string | null
	// The daemon watchdog's flags on a live run (ana 0127), in the order they were raised.
	watchdog?: unknown
}

// One flag the daemon's watchdog recorded in a live run's meta.json (ana 0127).
export interface WatchdogFlag {
	signal: string
	at: string | null
	detail: string
}

// The watchdog flags in a run's meta.json, in the order they were raised. A missing or malformed
// `watchdog` key, or an entry without a signal, gives nothing rather than an error.
export function watchdogFlags(meta: unknown): WatchdogFlag[] {
	if (!meta || typeof meta !== "object") return []
	const list = (meta as RunMeta).watchdog
	if (!Array.isArray(list)) return []
	const flags: WatchdogFlag[] = []
	for (const entry of list) {
		if (!entry || typeof entry !== "object") continue
		const { signal, at, detail } = entry as Record<string, unknown>
		if (typeof signal !== "string" || !signal) continue
		flags.push({
			signal,
			at: typeof at === "string" ? at : null,
			detail: typeof detail === "string" ? detail : "",
		})
	}
	return flags
}

export type Outcome = "running" | "finished" | "failed" | "lost"

// Same rules as the daemon's run.end: a run without an exit code is running until the daemon stamps
// it ended (then its process vanished: lost). Exit 0 is finished only with a report, except a
// question, which answers in its output. A run whose engine record shows it wrote to the main
// checkout is failed even at exit 0; checkout changes alone are a note on a finished run.
export function runOutcome(meta: RunMeta, exitCode: string | null, hasReport: boolean): Outcome {
	if (exitCode === null) return meta.ended ? "lost" : "running"
	if (exitCode !== "0" || meta.mainCheckoutWrites?.length) return "failed"
	return hasReport || meta.trigger === "question from Tiago" ? "finished" : "failed"
}

function oneLine(text: string, limit = 160): string {
	const flat = text.replace(/\s+/g, " ").trim()
	return flat.length > limit ? flat.slice(0, limit).trimEnd() + "…" : flat
}

// The first non-heading paragraph block, the same as the daemon's `_first_paragraph`.
function firstParagraph(text: string, limit = 200): string {
	for (const block of text.split(/\n\s*\n/)) {
		const stripped = block.trim()
		if (stripped && !stripped.startsWith("#")) {
			return stripped.length <= limit ? stripped : stripped.slice(0, limit).trimEnd() + "…"
		}
	}
	return ""
}

function ndjsonObjects(text: string): Record<string, unknown>[] {
	const rows: Record<string, unknown>[] = []
	for (const line of text.split("\n")) {
		if (!line.trim()) continue
		try {
			const row = JSON.parse(line) as unknown
			if (isRecord(row)) rows.push(row)
		} catch {
			// Skip warnings and an incomplete last event.
		}
	}
	return rows
}

function streamResult(row: Record<string, unknown>): Record<string, unknown> | null {
	if (row.type === "result") return row
	if (row.event === "result" && isRecord(row.result)) return row.result
	return null
}

function outputResultText(result: Record<string, unknown>): string {
	const text = result.result ?? result.response
	return typeof text === "string" ? text.trim() : ""
}

function streamResultText(rows: Record<string, unknown>[]): string | null {
	for (const row of rows.reverse()) {
		const result = streamResult(row)
		if (result) return outputResultText(result)
	}
	return null
}

// The final message can be in Codex's last_message.md, a legacy JSON object, or a terminal stream event.
function engineResult(runDir: string): string {
	const last = readText(join(runDir, "last_message.md"))
	if (last && last.trim()) return last.trim()
	const raw = readText(join(runDir, "output.json"), Infinity)
	if (raw === null) return ""
	try {
		const parsed = JSON.parse(raw) as unknown
		return isRecord(parsed) ? outputResultText(streamResult(parsed) ?? parsed) : ""
	} catch {
		const rows = ndjsonObjects(raw)
		const result = streamResultText(rows)
		if (result !== null) return result
		const dsh = rows.find((row) => row.type === "final" && typeof row.text === "string")
		return typeof dsh?.text === "string" ? dsh.text.trim() : ""
	}
}

// The error strings from legacy output and stream events, as in the daemon's _json_errors.
function jsonErrors(text: string): string[] {
	let rows: Record<string, unknown>[]
	let singleObject = true
	try {
		const parsed = JSON.parse(text) as unknown
		rows = isRecord(parsed) ? [parsed] : []
	} catch {
		singleObject = false
		rows = ndjsonObjects(text)
	}
	const found: string[] = []
	for (const row of rows) {
		if (typeof row.error === "string") found.push(row.error)
		const result = streamResult(row)
		if (!result || (singleObject && result === row)) continue
		if (result !== row && typeof result.error === "string") found.push(result.error)
		if (Array.isArray(result.errors)) {
			for (const error of result.errors) {
				if (typeof error === "string" && error.trim()) found.push(error)
			}
		}
	}
	return found
}

// Why a failed or lost run ended, mirroring the daemon's `run_cause` so the web and the daemon say the
// same thing: report → engine result (Codex last_message.md / dsh final / result·response) → output errors
// → the last stderr line → an exit-code fallback. `failed` is still `failed` — this only says why, so a
// zero-exit run with no report reads "exit 0 without report.md".
export const CHECKOUT_DIRT_CAUSE = "Main checkout changed during worker run: "
export const CHECKOUT_WRITES_CAUSE = "Worker run wrote to the main checkout: "

function runCause(runDir: string, outcome: Outcome, exitCode: string | null, paths?: string[], writes?: string[]): string | null {
	if (writes?.length) return oneLine(CHECKOUT_WRITES_CAUSE + writes.join(", "))
	if (paths?.length) return oneLine(CHECKOUT_DIRT_CAUSE + paths.join(", "))
	if (outcome !== "failed" && outcome !== "lost") return null
	// The cause of an ended run comes from files that rarely change after it ends, so the full scan reads
	// them again only when one of them changed (size, mtime or inode), or the outcome or exit code did.
	const key = [outcome, exitCode ?? "", ...CAUSE_FILES.map((file) => fileStamp(join(runDir, file)))].join("|")
	const cached = runCauseCache.get(runDir)
	if (cached && cached.key === key) return cached.cause
	const cause = readRunCause(runDir, outcome, exitCode)
	runCauseCache.set(runDir, { key, cause })
	return cause
}

// Every file readRunCause reads.
const CAUSE_FILES = ["report.md", "last_message.md", "output.json", "stderr.log"]
const runCauseCache = new Map<string, { key: string; cause: string | null }>()

// A file's identity for a cache: size, mtime and inode, or "-" when it does not exist.
function fileStamp(path: string): string {
	try {
		const stat = statSync(path)
		return `${stat.size}:${stat.mtimeMs}:${stat.ino}`
	} catch {
		return "-"
	}
}

function readRunCause(runDir: string, outcome: Outcome, exitCode: string | null): string | null {
	const report = readText(join(runDir, "report.md"))
	if (report) {
		const line = oneLine(firstParagraph(report, 200))
		if (line) return line
	}
	const result = oneLine(engineResult(runDir))
	if (result) return result
	const raw = readText(join(runDir, "output.json"), Infinity)
	if (raw !== null) {
		let errors = jsonErrors(raw)
		if (!errors.length && raw.trim()) {
			try {
				const parsed = JSON.parse(raw) as unknown
				if (isRecord(parsed) && Array.isArray(parsed.errors)) {
					errors = parsed.errors.filter((e): e is string => typeof e === "string" && e.trim() !== "")
				}
			} catch {
				// ignore
			}
		}
		if (errors.length) {
			const line = oneLine(errors.join("; "))
			if (line) return line
		}
	}
	const stderr = readText(join(runDir, "stderr.log"))
	if (stderr) {
		const lines = stderr.split("\n").map((l) => l.trim()).filter(Boolean)
		if (lines.length) return oneLine(lines[lines.length - 1] ?? "")
	}
	if (exitCode === "0") return "exit 0 without report.md"
	if (exitCode !== null) return `exit ${exitCode}, ended with no output`
	if (outcome === "lost") return "lost (ended with no exit code)"
	return "ended with no output"
}

export interface RunRecord {
	runDir: string
	project: string
	agent: string
	name: string
	meta: RunMeta
	exitCode: string | null
	outcome: Outcome
	cause: string | null
	lookedAt: string | null
}

const isRecord = (v: unknown): v is Record<string, unknown> => Boolean(v && typeof v === "object" && !Array.isArray(v))
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)

function extractCost(out: Record<string, unknown>, usage: Record<string, unknown>): number | null {
	for (const candidate of [
		out.total_cost_usd,
		out.totalCostUsd,
		out.cost_usd,
		out.costUsd,
		usage.total_cost_usd,
		usage.cost_usd,
		usage.costUsd,
	]) {
		const n = num(candidate)
		if (n !== null) return n
	}
	if (isRecord(out.modelUsage)) {
		let sum = 0
		let found = false
		for (const entry of Object.values(out.modelUsage)) {
			if (!isRecord(entry)) continue
			const c = num(entry.costUSD) ?? num(entry.costUsd) ?? num(entry.cost_usd)
			if (c !== null) {
				sum += c
				found = true
			}
		}
		if (found) return Math.round(sum * 1e9) / 1e9
	}
	return null
}

function usageDict(
	usage: Record<string, unknown>,
	out: Record<string, unknown>,
	turns: number | null,
	durationMs: number | null,
): Record<string, unknown> {
	const rawDuration =
		num(out.duration_ms) ?? (num(out.duration_seconds) !== null ? Math.round(num(out.duration_seconds)! * 1000) : null)
	return {
		inputTokens: num(usage.input_tokens) ?? num(usage.inputTokens) ?? 0,
		cacheCreationTokens:
			num(usage.cache_creation_input_tokens) ??
			num(usage.cache_write_input_tokens) ??
			num(usage.cacheWriteTokens) ??
			0,
		cacheReadTokens:
			num(usage.cache_read_input_tokens) ??
			num(usage.cached_input_tokens) ??
			num(usage.cache_read_tokens) ??
			num(usage.cacheReadTokens) ??
			0,
		outputTokens: num(usage.output_tokens) ?? num(usage.outputTokens) ?? 0,
		costUsd: extractCost(out, usage),
		turns: turns ?? num(out.num_turns) ?? num(out.turns) ?? null,
		durationMs: durationMs ?? rawDuration,
	}
}

function parseNdjsonUsage(text: string): Record<string, unknown> | null {
	const rows = ndjsonObjects(text)
	if (rows.length === 0) return null

	const isDsh = rows.some((r) => r.type === "session" || r.phase === "step_end" || r.phase === "turn_end")
	if (isDsh) {
		let dshTurns = 0
		let lastRow: Record<string, unknown> | null = null
		let dshCost: number | null = null
		for (const row of rows) {
			if (row.phase === "turn_end") dshTurns++
			if (isRecord(row.usage)) lastRow = row
			const c = extractCost(row, isRecord(row.usage) ? row.usage : {})
			if (c !== null) dshCost = c
		}
		if (!lastRow && dshCost === null) return null
		const u = lastRow && isRecord(lastRow.usage) ? lastRow.usage : {}
		const result = usageDict(u, lastRow ?? {}, dshTurns || null, null)
		if (dshCost !== null && result.costUsd == null) result.costUsd = dshCost
		return result
	}

	let codexTurns = 0
	let lastTurn: Record<string, unknown> | null = null
	let resultRow: Record<string, unknown> | null = null
	for (const row of rows) {
		if (row.type === "turn.completed" && isRecord(row.usage)) {
			codexTurns++
			lastTurn = row
		}
		const result = streamResult(row)
		if (result && (isRecord(result.usage) || extractCost(result, {}) !== null)) {
			resultRow = result
		}
	}
	if (lastTurn && isRecord(lastTurn.usage)) return usageDict(lastTurn.usage, lastTurn, codexTurns, null)
	if (resultRow) return usageDict(isRecord(resultRow.usage) ? resultRow.usage : {}, resultRow, null, null)
	return null
}

function resumedBaselineCost(resumedDir: string): number | null {
	const prior = readJson<RunMeta | null>(join(resumedDir, "meta.json"), null)
	if (!prior?.usage) return null
	return num(prior.usage.sessionCostUsd) ?? num(prior.usage.costUsd)
}

// The usage parsed from each output.json, keyed by its path and stamped with the file's identity when it
// was read. The full scan reads every run every 30 s and a finished run's output.json never changes, so a
// file whose size, mtime and inode match its stamp is not read and parsed again. A run still writing its
// output, or one rewritten after it ended, changes the stamp and is read afresh.
const outputUsageCache = new Map<string, { stamp: string; usage: Record<string, unknown> | null }>()

// Usage from the engine's JSON result, as the daemon reads it at reap (autopilot_core.run_usage). Runs
// reaped before the daemon recorded usage, or with null costUsd / zeroed camelCase tokens, still carry it in output.json.
// Returns a fresh copy each call, so a caller that changes the record does not change the cache.
export function usageFromOutput(runDir: string): Record<string, unknown> | null {
	const path = join(runDir, "output.json")
	const stamp = fileStamp(path)
	if (stamp === "-") {
		outputUsageCache.delete(path)
		return null
	}
	let entry = outputUsageCache.get(path)
	if (!entry || entry.stamp !== stamp) {
		entry = { stamp, usage: parseOutputUsage(path) }
		outputUsageCache.set(path, entry)
	}
	return entry.usage && { ...entry.usage }
}

function parseOutputUsage(path: string): Record<string, unknown> | null {
	let text: string
	try {
		text = readFileSync(path, "utf8")
	} catch {
		return null
	}
	if (!text.trim()) return null
	try {
		const out = JSON.parse(text) as unknown
		if (!isRecord(out)) return null
		const result = streamResult(out) ?? out
		if (isRecord(result.usage) || extractCost(result, {}) !== null) {
			return usageDict(isRecord(result.usage) ? result.usage : {}, result, null, null)
		}
		return null
	} catch {
		return parseNdjsonUsage(text)
	}
}

export function readRun(project: Project, name: string, options?: { pricing?: PricingTable | null }): RunRecord | null {
	if (!RUN_NAME_RE.test(name)) return null
	const runDir = join(project.path, ".ana", "runs", name)
	const meta = readJson<RunMeta | null>(join(runDir, "meta.json"), null)
	if (!meta) return null
	const fromOut = usageFromOutput(runDir)
	if (!meta.usage) {
		meta.usage = fromOut
	} else if (fromOut) {
		const merged: Record<string, unknown> = { ...meta.usage }
		if (num(merged.costUsd) === null && num(fromOut.costUsd) !== null) {
			merged.costUsd = fromOut.costUsd
		}
		// Earlier Cursor runs recorded 0 for every token field because output.json uses camelCase keys.
		const metaTokens =
			(num(merged.inputTokens) ?? 0) +
			(num(merged.cacheCreationTokens) ?? 0) +
			(num(merged.cacheReadTokens) ?? 0) +
			(num(merged.outputTokens) ?? 0)
		const outTokens =
			(num(fromOut.inputTokens) ?? 0) +
			(num(fromOut.cacheCreationTokens) ?? 0) +
			(num(fromOut.cacheReadTokens) ?? 0) +
			(num(fromOut.outputTokens) ?? 0)
		if (metaTokens === 0 && outTokens > 0) {
			merged.inputTokens = fromOut.inputTokens
			merged.cacheCreationTokens = fromOut.cacheCreationTokens
			merged.cacheReadTokens = fromOut.cacheReadTokens
			merged.outputTokens = fromOut.outputTokens
		}
		if (merged.turns == null && fromOut.turns != null) merged.turns = fromOut.turns
		if (merged.durationMs == null && fromOut.durationMs != null) merged.durationMs = fromOut.durationMs
		meta.usage = merged
	}
	// A question resumes the agent's session, whose reported cost is the session's running total; this run
	// cost the difference from the run it resumed. Computed from both outputs, so older records are right too.
	if (meta.resumedFrom && RUN_NAME_RE.test(meta.resumedFrom) && meta.usage) {
		const total = num(fromOut?.costUsd) ?? num(meta.usage.sessionCostUsd)
		const resumedDir = join(project.path, ".ana", "runs", meta.resumedFrom)
		const before = num(usageFromOutput(resumedDir)?.costUsd) ?? resumedBaselineCost(resumedDir)
		if (total !== null && before !== null) {
			meta.usage = { ...meta.usage, costUsd: Math.round((total - before) * 1e6) / 1e6, sessionCostUsd: total }
		}
	}
	if (meta.usage && options?.pricing) {
		meta.usage = estimateUsageCost(meta.usage, meta.engine, meta.model, options.pricing)
	}
	const exitText = readText(join(runDir, "exit_code"))
	const exitCode = exitText === null ? null : exitText.trim()
	const looked = readText(join(runDir, "looked"))
	const outcome = runOutcome(meta, exitCode, existsSync(join(runDir, "report.md")))
	return {
		runDir,
		project: project.name,
		agent: meta.agent ?? name.slice(16),
		name,
		meta,
		exitCode,
		outcome,
		cause: runCause(runDir, outcome, exitCode, meta.dirtiedMainCheckout, meta.mainCheckoutWrites),
		lookedAt: looked?.trim() || null,
	}
}

// The run folder `runDir` names, when it is one registered project's `.ana/runs/<name>`. Anything else is refused.
export function resolveRunDir(projects: Project[], runDir: string): { dir: string; project: Project; name: string } | null {
	let dir: string
	try {
		dir = realpathSync(runDir)
	} catch {
		return null
	}
	const name = basename(dir)
	if (!RUN_NAME_RE.test(name) || !existsSync(join(dir, "meta.json"))) return null
	for (const project of projects) {
		let runs: string
		try {
			runs = realpathSync(join(project.path, ".ana", "runs"))
		} catch {
			continue
		}
		if (dir === join(runs, name)) return { dir, project, name }
	}
	return null
}

export function listRunNames(project: Project): string[] {
	const dir = join(project.path, ".ana", "runs")
	try {
		return readdirSync(dir).filter((n) => RUN_NAME_RE.test(n) && statSync(join(dir, n)).isDirectory())
	} catch {
		return []
	}
}

export interface RunDetail extends RunRecord {
	prompt: string | null
	report: string | null
	stderrTail: string | null
	result: string | null
}

export function readRunDetail(project: Project, name: string, options?: { pricing?: PricingTable | null }): RunDetail | null {
	const run = readRun(project, name, options)
	if (!run) return null
	const stderr = readText(join(run.runDir, "stderr.log"))
	let result: string | null = null
	const raw = readText(join(run.runDir, "output.json"), Infinity)
	if (raw !== null) {
		try {
			const output = JSON.parse(raw) as unknown
			if (isRecord(output)) {
				if (typeof output.result === "string") result = output.result
				else if (output.event === "result" && isRecord(output.result)) {
					result = outputResultText(output.result) || null
				}
			}
		} catch {
			result = streamResultText(ndjsonObjects(raw)) || null
		}
	}
	return {
		...run,
		prompt: readText(join(run.runDir, "prompt.md")),
		report: readText(join(run.runDir, "report.md")),
		stderrTail: stderr === null ? null : stderr.trimEnd().split("\n").slice(-40).join("\n"),
		result,
	}
}

function isTrue(value: string | undefined): boolean {
	return ["true", "yes", "1"].includes((value ?? "").toLowerCase())
}

export interface AgentInfo {
	project: string
	name: string
	description: string
	schedule: string | null
	engine: string
	fallbacks: string[]
	model: string | null
	enabled: boolean
	essential: boolean
	// Runs for the ready items assigned to it (and, with takesUnassigned, the unassigned ones).
	triggerAssigned: boolean
	takesUnassigned: boolean
	problem: string | null
}

export interface AgentFolderFile {
	name: string
	kind: "file" | "dir"
	bytes: number | null
	count: number | null
	text: string | null
}

export interface AgentDetail {
	name: string
	meta: Record<string, string>
	body: string
	enabled: boolean
	problem: string | null
	files: AgentFolderFile[]
}

// The routing keys from before the ready + assignee model. The daemon holds an agent that still has one, so
// it is listed as broken here too.
const REMOVED_KEYS = ["triggerState", "requiresState", "requiresFields", "requiresMissing"]

// Each agent lives in its own folder: .ana/agents/<name>/agent.md. A file left in an older layout
// (.ana/agents/<name>.md, or <name>/<name>.md) is listed as broken, as the daemon reports it.
export function readAgents(project: Project): AgentInfo[] {
	const dir = join(project.path, ".ana", "agents")
	let entries: string[] = []
	try {
		entries = readdirSync(dir).sort()
	} catch {
		return []
	}
	return entries.flatMap((entry): AgentInfo[] => {
		const flat = entry.endsWith(".md")
		const folder = flat ? entry.slice(0, -3) : entry
		const current = join(dir, entry, "agent.md")
		const older = join(dir, entry, `${entry}.md`)
		const path = flat ? join(dir, entry) : existsSync(current) ? current : older
		if (!flat && !existsSync(path)) return []
		const text = readText(path) ?? ""
		const { meta, body } = parseFrontmatter(text)
		const name = folder
		const problem = flat
			? `move it to .ana/agents/${folder}/agent.md`
			: path === older ? "rename it to agent.md"
			: !text.startsWith("---\n") ? "no frontmatter"
			: !body.trim() ? "empty prompt"
			: meta.name && meta.name !== folder ? `name ${meta.name} does not match its folder`
			: !AGENT_NAME_RE.test(name) ? "bad name"
			: REMOVED_KEYS.some((key) => key in meta) ? "routing from before the ready + assignee model; use triggerAssigned: true"
			: null
		return [{
			project: project.name,
			name,
			description: meta.description ?? "",
			schedule: meta.triggerSchedule ?? null,
			engine: meta.engine?.trim().toLowerCase() || "claude",
			fallbacks: (meta.fallbacks ?? "").split(",").map((entry) => entry.trim()).filter(Boolean),
			model: meta.model ?? null,
			enabled: (meta.enabled ?? "true").toLowerCase() !== "false",
			essential: isTrue(meta.essential),
			triggerAssigned: isTrue(meta.triggerAssigned),
			takesUnassigned: isTrue(meta.takesUnassigned),
			problem,
		}]
	})
}

// Full agent.md plus the other files in its folder (notes, plans, template.json, review scratch).
export function readAgentDetail(project: Project, name: string): AgentDetail | null {
	if (!AGENT_NAME_RE.test(name)) return null
	const folder = join(project.path, ".ana", "agents", name)
	const current = join(folder, "agent.md")
	const older = join(folder, `${name}.md`)
	const path = existsSync(current) ? current : existsSync(older) ? older : null
	if (!path) return null
	const text = readText(path, DOC_LIMIT) ?? ""
	const { meta, body } = parseFrontmatter(text)
	const problem = path === older ? "rename it to agent.md"
		: !text.startsWith("---\n") ? "no frontmatter"
		: !body.trim() ? "empty prompt"
		: meta.name && meta.name !== name ? `name ${meta.name} does not match its folder`
		: null
	const files: AgentFolderFile[] = []
	for (const node of anaChildren(folder)) {
		if (node.name === "agent.md" || node.name === `${name}.md`) continue
		const child = join(folder, node.name)
		if (node.kind === "dir") {
			files.push({ name: node.name, kind: "dir", bytes: null, count: anaChildren(child).length, text: null })
			for (const nested of anaChildren(child).filter((n) => n.kind === "file" && isProseName(n.name)).slice(0, 20)) {
				const nestedPath = join(child, nested.name)
				files.push({
					name: `${node.name}/${nested.name}`,
					kind: "file",
					bytes: fileBytes(nestedPath),
					count: null,
					text: readText(nestedPath, DOC_LIMIT),
				})
			}
			continue
		}
		files.push({
			name: node.name,
			kind: "file",
			bytes: fileBytes(child),
			count: null,
			text: isProseName(node.name) || node.name.endsWith(".json") ? readText(child, DOC_LIMIT) : null,
		})
	}
	return {
		name,
		meta,
		body,
		enabled: (meta.enabled ?? "true").toLowerCase() !== "false",
		problem,
		files,
	}
}

export function projectEnabled(project: Project): boolean {
	const settings = readJson<{ autopilot?: { enabled?: boolean } }>(join(project.path, ".ana", "settings.json"), {})
	return settings.autopilot?.enabled === true
}

export interface RegistryEntry {
	name: string
	path: string
	layout: string
	appliedVersion: number
	appliedAt: string | null
}

export function readRegistryFull(path: string): { protocolVersion: number | null; projects: RegistryEntry[] } {
	const data = readJson<{ protocolVersion?: number; projects?: Partial<RegistryEntry>[] }>(path, {})
	return {
		protocolVersion: typeof data.protocolVersion === "number" ? data.protocolVersion : null,
		projects: (data.projects ?? []).map((p) => ({
			name: p.name ?? "",
			path: p.path ?? "",
			layout: p.layout ?? "",
			appliedVersion: typeof p.appliedVersion === "number" ? p.appliedVersion : 0,
			appliedAt: p.appliedAt ?? null,
		})),
	}
}

export interface ProjectInfo {
	present: boolean
	autopilot: { enabled: boolean; maxAgents: number | null }
	agents: { total: number; on: number; broken: number }
	items: Record<string, number>
	// Open items whose turn is Tiago's: ready and assigned to human.
	forTiago: number
	boundaries: boolean
	rulesFile: boolean
	layer: AnaLayer
}

// A name we will join onto a registered project's `.ana/`. Rejects `..`, hidden names, and anything
// that is not a single path segment, so a listing can never walk out of the directory.
const ANA_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/

export interface AnaNode {
	name: string
	kind: "file" | "dir"
	count: number | null
}

export interface AnaSlot extends AnaNode {
	id: string
	present: boolean
}

export interface AnaLayer {
	slots: AnaSlot[]
	extra: AnaNode[]
}

// Sidebar order: work first, then durable memory, then daily notes. todo.md / done.md are omitted —
// issues are the tracker now — and stay out of "Also".
const ANA_SLOTS: { id: string; name: string; kind: "file" | "dir" }[] = [
	{ id: "settings", name: "settings.json", kind: "file" },
	{ id: "issues", name: "issues", kind: "dir" },
	{ id: "changelog", name: "changelog.md", kind: "file" },
	{ id: "agents", name: "agents", kind: "dir" },
	{ id: "runs", name: "runs", kind: "dir" },
	{ id: "memory", name: "memory", kind: "dir" },
	{ id: "mistakes", name: "mistakes.json", kind: "file" },
	{ id: "learnings", name: "learnings.md", kind: "file" },
	{ id: "boundaries", name: "boundaries.md", kind: "file" },
	{ id: "notes", name: "notes", kind: "dir" },
]

const LAYER_OMIT = new Set(["todo.md", "done.md"])

// One level of `.ana/`, skipping symlinks so a link cannot point the read outside the project.
function anaChildren(dir: string): AnaNode[] {
	let names: string[]
	try {
		names = readdirSync(dir)
	} catch {
		return []
	}
	const out: AnaNode[] = []
	for (const name of names) {
		if (!ANA_NAME_RE.test(name)) continue
		let st
		try {
			st = lstatSync(join(dir, name))
		} catch {
			continue
		}
		if (st.isSymbolicLink()) continue
		if (st.isDirectory()) out.push({ name, kind: "dir", count: null })
		else if (st.isFile()) out.push({ name, kind: "file", count: null })
	}
	out.sort((a, b) => a.name.localeCompare(b.name))
	return out
}

function mistakeCount(path: string): number | null {
	try {
		const data = JSON.parse(readFileSync(path, "utf8")) as { mistakes?: unknown }
		return Array.isArray(data.mistakes) ? data.mistakes.length : null
	} catch {
		return null
	}
}

function changelogCount(path: string): number | null {
	const text = readChangelogText(path)
	if (text === null) return null
	return parseChangelog(text).weeks.reduce((sum, w) => sum + w.entries.length, 0)
}

// The protocol's known files, present or not, plus anything else sitting beside them. Counts are
// open issues, agents, mistake rows, changelog entries, memory children — notes never carry a count.
function readAnaLayer(ana: string, counts: { openIssues: number; agents: number }): AnaLayer {
	const top = anaChildren(ana)
	const byName = new Map(top.map((n) => [n.name, n]))
	const slots = ANA_SLOTS.map((slot): AnaSlot => {
		const node = byName.get(slot.name)
		const present = node?.kind === slot.kind
		let count: number | null = null
		if (present && slot.name === "mistakes.json") count = mistakeCount(join(ana, slot.name))
		else if (present && slot.name === "changelog.md") count = changelogCount(join(ana, slot.name))
		else if (present && slot.kind === "dir" && slot.name === "issues") count = counts.openIssues
		else if (present && slot.kind === "dir" && slot.name === "agents") count = counts.agents
		else if (present && slot.kind === "dir" && slot.name === "notes") count = null
		else if (present && slot.kind === "dir") count = anaChildren(join(ana, slot.name)).length
		return { id: slot.id, name: slot.name, kind: slot.kind, present, count }
	})
	const extra = top
		.filter((n) => {
			if (LAYER_OMIT.has(n.name)) return false
			const slot = ANA_SLOTS.find((s) => s.name === n.name)
			return !slot || slot.kind !== n.kind
		})
		.map((n) => (n.kind === "dir" ? { ...n, count: anaChildren(join(ana, n.name)).length } : n))
	return { slots, extra }
}

const ITEM_FILE_RE = /^(?:closed-|deferred-)?\d{4}-.*\.md$/

// Item file names in an issues folder, or in its closed/ subfolder; none when the folder is missing.
function itemFiles(dir: string): string[] {
	try {
		return readdirSync(dir).filter((f) => ITEM_FILE_RE.test(f))
	} catch {
		return []
	}
}

export function issueFileSnapshot(project: Project): unknown {
	const dir = join(project.path, ".ana", "issues")
	return itemFiles(dir).sort().map((file) => {
		const stat = statSync(join(dir, file), { throwIfNoEntry: false })
		return [file, stat?.mtimeMs, stat?.ino, stat?.size]
	})
}

// What a project's own folder says about it: whether .ana/ is there, its autopilot switch, its agents, and its
// items by state. Item files are read only for their frontmatter.
export function readProjectInfo(project: Project): ProjectInfo {
	const ana = join(project.path, ".ana")
	const settings = readJson<{ autopilot?: { enabled?: boolean; maxAgents?: number } }>(join(ana, "settings.json"), {})
	const agents = readAgents(project)
	const items: Record<string, number> = {}
	let forTiago = 0
	const issues = join(ana, "issues")
	const files = [
		...itemFiles(issues).map((f) => join(issues, f)),
		...itemFiles(join(issues, "closed")).map((f) => join(issues, "closed", f)),
	]
	for (const file of files) {
		const meta = parseFrontmatter(readText(file) ?? "").meta
		const state = meta.state ?? "unknown"
		items[state] = (items[state] ?? 0) + 1
		if (state === "ready" && meta.assignee === "human") forTiago += 1
	}
	const agentCount = agents.length
	const openIssues = Object.entries(items)
		.filter(([state]) => state !== "done")
		.reduce((sum, [, n]) => sum + n, 0)
	return {
		present: existsSync(ana),
		autopilot: { enabled: settings.autopilot?.enabled === true, maxAgents: settings.autopilot?.maxAgents ?? null },
		agents: { total: agentCount, on: agents.filter((a) => a.enabled && !a.problem).length, broken: agents.filter((a) => a.problem).length },
		items,
		forTiago,
		boundaries: existsSync(join(ana, "boundaries.md")),
		rulesFile: existsSync(join(project.path, ".claude", "rules", "ana.md")),
		layer: readAnaLayer(ana, { openIssues, agents: agentCount }),
	}
}

// The same test as agent-layer/scripts/ana_rules.py: a boundaries file holding only headings and comments
// (the starter every project gets) has no rules yet.
export function hasRules(text: string): boolean {
	return text
		.replace(/<!--[\s\S]*?-->/g, "")
		.split("\n")
		.some((line) => line.trim() !== "" && !line.trimStart().startsWith("#"))
}

export interface Mistake {
	slug: string
	text: string
	count: number
	firstSeen: string | null
	lastSeen: string | null
}

// One `## date — title` section of learnings.md, parsed for the Lessons view. A section can carry more
// than one slug line (`**[slug]**` per mistake), so slugs is a list, not a single field.
export interface Learning {
	date: string | null
	title: string
	slugs: string[]
	body: string
	excerpt: string
}

// A lesson as the Lessons view shows it: a learning entry joined to its mistake by slug, or a mistake
// with no learning yet. The short line is the mistake's rule text when there is one, else the learning title.
// `id` is the row's position in the final sorted list, so the web can key each row uniquely even when a
// recurring mistake writes several sections under one slug.
export interface Lesson {
	id: number
	slug: string | null
	date: string | null
	title: string
	excerpt: string | null
	body: string | null
	mistakeText: string | null
	mistakeCount: number | null
	mistakeLastSeen: string | null
}

export interface OpenItem {
	id: string
	title: string
	state: string
	priority: string | null
	file: string
}

// One issue file's index row: full frontmatter, no body (bodies come from readIssueDetail).
export interface IssueIndexEntry {
	id: string
	file: string
	closed: boolean
	meta: Record<string, string>
}

export interface IssueDependency {
	id: string
	complete: boolean
	status: string
	title: string | null
}

export interface IssueLastRun {
	agent: string
	name: string
	started: string | null
	outcome: Outcome
}

export interface IssueLiveRun {
	name: string
	agent: string
	engine: string | null
	model: string | null
	started: string | null
}

export type IssueActivity =
	| { kind: "run"; run: IssueLiveRun }
	| { kind: "session"; sessionId: string | null }

interface IssueEnrichmentOptions {
	at?: Date
	localWallMs?: number
	lastRuns?: Map<string, IssueLastRun>
	liveRuns?: Map<string, IssueLiveRun & { items: string[] }>
}

// The planning metadata from 0099 and the existing tags, read off the frontmatter. Each is absent on older
// items: type null, tags [], priority and size null.
export interface IssueMetadata {
	type: string | null
	tags: string[]
	priority: number | null
	size: number | null
}

export type IssueLane = "ready" | "human" | "in-progress" | "waiting" | "review" | "shipping" | "backlog"

// A filter on one field: the value is one of `values`, or with `not` none of them. No values means any. The web
// Issues page draws every value filter this way.
export interface ValuePick {
	not: boolean
	values: string[]
}

// The filters a lane is made of, the same ones the web Issues page offers under its lane pills: a pick on the
// item's state and one on its assignee, and `waiting`, which asks for a `blockedBy` line ("yes"), none ("no"), or
// either ("").
export interface IssueLaneFilters {
	state: ValuePick
	assignee: ValuePick
	waiting: "" | "yes" | "no"
}

export function matchesPick(value: string, pick: ValuePick): boolean {
	return pick.values.length === 0 || pick.values.includes(value) !== pick.not
}

const ANY = { not: false, values: [] }
const is = (...values: string[]): ValuePick => ({ not: false, values })
const isNot = (...values: string[]): ValuePick => ({ not: true, values })
const TAKEN_OR_READY = is("ready", "in-progress")
const NOT_AN_AGENT = isNot("human", "reviewer", "shipper")

// The lanes the herdr Issues panel and the web Issues page both draw, in order: the lane, its label, the words a
// count's tooltip uses, and the filters that make it. Both surfaces read this list from /api/issues/lanes: the
// panel counts each project's items by `issueLane`, and a web pill sets its lane's filters. The filters are made so
// an open item matches at most one lane.
export const ISSUE_LANES: { lane: IssueLane; label: string; words: string; filters: IssueLaneFilters }[] = [
	{ lane: "ready", label: "Ready", words: "ready",
		filters: { state: is("ready"), assignee: NOT_AN_AGENT, waiting: "no" } },
	{ lane: "human", label: "Human", words: "for human",
		filters: { state: TAKEN_OR_READY, assignee: is("human"), waiting: "" } },
	{ lane: "in-progress", label: "In progress", words: "in progress",
		filters: { state: is("in-progress"), assignee: NOT_AN_AGENT, waiting: "no" } },
	{ lane: "waiting", label: "Waiting", words: "waiting",
		filters: { state: TAKEN_OR_READY, assignee: isNot("human"), waiting: "yes" } },
	{ lane: "review", label: "In review", words: "in review",
		filters: { state: TAKEN_OR_READY, assignee: is("reviewer"), waiting: "no" } },
	{ lane: "shipping", label: "Shipping", words: "shipping",
		filters: { state: TAKEN_OR_READY, assignee: is("shipper"), waiting: "no" } },
	{ lane: "backlog", label: "Backlog", words: "in backlog",
		filters: { state: is("backlog"), assignee: ANY, waiting: "" } },
]

// Whether an item's frontmatter passes a lane's filters; the web page's filters read the same three fields the same
// way (web/src/views/Issues.tsx `filterIssues`).
export function matchesLaneFilters(meta: Record<string, string>, filters: IssueLaneFilters): boolean {
	if (!matchesPick(meta.state ?? "", filters.state)) return false
	if (!matchesPick((meta.assignee ?? "").trim(), filters.assignee)) return false
	const waiting = Boolean((meta.blockedBy ?? "").trim())
	if (filters.waiting === "yes" && !waiting) return false
	if (filters.waiting === "no" && waiting) return false
	return true
}

// An open item's lane: the one whose filters it passes. One assigned to human is Tiago's, line or not; any other
// ready or taken one with a `blockedBy` line is waiting; otherwise the reviewer's and the shipper's are in review and
// shipping, and the rest are ready or in progress. A closed, done or split item is in no lane.
export function issueLane(closed: boolean, meta: Record<string, string>): IssueLane | null {
	if (closed) return null
	return ISSUE_LANES.find(({ filters }) => matchesLaneFilters(meta, filters))?.lane ?? null
}

export type IssueLaneCounts = Record<IssueLane, number>

// Each project's open items counted by lane, for the herdr Issues panel.
export function projectIssueLanes(project: Project): IssueLaneCounts {
	const lanes = Object.fromEntries(ISSUE_LANES.map(({ lane }) => [lane, 0])) as IssueLaneCounts
	for (const entry of readIssueIndex(project)) {
		const lane = issueLane(entry.closed, entry.meta)
		if (lane) lanes[lane] += 1
	}
	return lanes
}

export interface EnrichedIssue extends IssueIndexEntry, IssueMetadata {
	project: string
	lane: IssueLane | null
	blocked: boolean
	dependencies: IssueDependency[]
	parked: boolean
	dispatchAfter: string | null
	waitsOnTiago: boolean
	inbox: string | null
	oddAssignee: boolean
	lastRun: IssueLastRun | null
	activity: IssueActivity | null
}

export interface IssueRelated {
	id: string
	title: string | null
	state: string | null
	assignee: string | null
	closed: boolean
	closedAs: string | null
	missing: boolean
	// Ready, and the autopilot leaves it waiting for something it depends on.
	held: boolean
}

export interface IssueDetailDependency extends IssueDependency {
	state: string | null
	assignee: string | null
	closed: boolean
	closedAs: string | null
	// The issue still waits for it. One that passed review no longer holds a worker or a reviewer, only the shipper.
	holds: boolean
	held: boolean
}

export interface IssueShipMode {
	effective: "ship" | "human"
	source: "project" | "project-default" | "item"
}

export interface IssueDetail {
	project: string
	id: string
	file: string
	closed: boolean
	meta: Record<string, string>
	body: string
	blocked: boolean
	held: boolean
	dependencies: IssueDetailDependency[]
	blocks: IssueRelated[]
	parent: IssueRelated | null
	children: IssueRelated[]
	parked: boolean
	dispatchAfter: string | null
	waitsOnTiago: boolean
	inbox: string | null
	oddAssignee: boolean
	shipMode: IssueShipMode
}

export interface TextFile {
	name: string
	text: string | null
	bytes: number
}

export type SettingsFile = { ok: true; json: unknown } | { ok: false; raw: string }

export interface ProjectDetail {
	boundaries: { text: string; hasRules: boolean } | null
	learnings: string | null
	learningsBytes: number | null
	mistakes: Mistake[]
	mistakesBytes: number | null
	lessons: Lesson[]
	openItems: OpenItem[]
	issues: EnrichedIssue[]
	settingsFile: SettingsFile | null
	memoryFiles: TextFile[]
	memoryOmitted: number
	notes: TextFile[]
	notesOmitted: number
	extraFiles: TextFile[]
}

export const ISSUE_ID_RE = /^\d{4}$/

const MEMORY_SHOWN = 80
const NOTES_SHOWN = 30
const DOC_LIMIT = 20_000

function isProseName(name: string): boolean {
	return name.endsWith(".md") || name.endsWith(".txt")
}

function readSettingsFile(path: string): SettingsFile | null {
	let text: string
	try {
		text = readFileSync(path, "utf8")
	} catch {
		return null
	}
	try {
		return { ok: true, json: JSON.parse(text) as unknown }
	} catch {
		return { ok: false, raw: text.length > DOC_LIMIT ? text.slice(0, DOC_LIMIT) + "\n… (truncated)" : text }
	}
}

function fileBytes(path: string): number {
	try {
		return statSync(path).size
	} catch {
		return 0
	}
}

const LESSON_EXCERPT = 320
const LEARNING_SLUG_RE = /\*\*\[([^\]]+)\]\*\*\s*:/

// A single-line, whitespace-flattened excerpt that breaks at a word when it can.
function excerptOf(text: string, limit: number): string {
	const one = text.replace(/\s+/g, " ").trim()
	if (one.length <= limit) return one
	const cut = one.slice(0, limit)
	const at = cut.lastIndexOf(" ")
	return (at > limit * 0.5 ? cut.slice(0, at) : cut) + "…"
}

// Learnings.md is `## YYYY-MM-DD — title` sections; each `**[slug]**:` line names one mistake the section
// is the story for (an older entry writes `**[slug · scope]**:`, and a plain `**label**:` has no slug).
// A section can carry several slug lines, so every slug is collected. Returns them in file order.
export function parseLearnings(text: string | null): Learning[] {
	if (!text) return []
	const out: Learning[] = []
	let current: Learning | null = null
	for (const line of text.split("\n")) {
		const heading = line.match(/^##\s+(.+)$/)
		if (heading) {
			if (current) out.push(current)
			const raw = heading[1]?.trim() ?? ""
			const dated = raw.match(/^(\d{4}-\d{2}-\d{2})\s*[—-]\s*(.+)$/)
			current = { date: dated?.[1] ?? null, title: dated?.[2] ?? raw, slugs: [], body: "", excerpt: "" }
			continue
		}
		if (!current) continue
		current.body += line + "\n"
		const slug = line.match(LEARNING_SLUG_RE)
		if (slug) {
			const name = (slug[1] ?? "").split("·")[0]?.trim() ?? ""
			if (name && !current.slugs.includes(name)) current.slugs.push(name)
		}
	}
	if (current) out.push(current)
	return out.map((l) => ({ ...l, body: l.body.trim(), excerpt: excerptOf(l.body, LESSON_EXCERPT) }))
}

// Markdown and text in a directory, capped so one project's memory cannot dominate the page.
function readProseDir(dir: string, cap: number, newestFirst: boolean): { files: TextFile[]; omitted: number } {
	let files = anaChildren(dir).filter((n) => n.kind === "file")
	if (newestFirst) files.reverse()
	else files = [...files.filter((n) => n.name === "MEMORY.md"), ...files.filter((n) => n.name !== "MEMORY.md")]
	const shown = files.slice(0, cap)
	return {
		files: shown.map((f) => {
			const path = join(dir, f.name)
			return {
				name: f.name,
				text: isProseName(f.name) ? readText(path, DOC_LIMIT) : null,
				bytes: fileBytes(path),
			}
		}),
		omitted: files.length - shown.length,
	}
}

// The open states in the order work moves through them, then closed.
const STATE_ORDER = ["ready", "in-progress", "split", "backlog", "done"]

function idFromIssueFile(file: string): string {
	const base = file.replace(/^closed-|^deferred-/, "")
	return base.slice(0, 4)
}

function issueSort(a: IssueIndexEntry, b: IssueIndexEntry): number {
	const rank = (s: string) => (STATE_ORDER.indexOf(s) + 1 || STATE_ORDER.length + 1)
	const stateA = a.meta.state ?? "unknown"
	const stateB = b.meta.state ?? "unknown"
	return rank(stateA) - rank(stateB)
		|| Number(a.meta.priority ?? 99) - Number(b.meta.priority ?? 99)
		|| a.id.localeCompare(b.id)
}

// Every issue file under `.ana/issues/` and `closed/`, frontmatter only.
export function readIssueIndex(project: Project): IssueIndexEntry[] {
	const issues = join(project.path, ".ana", "issues")
	const entries: IssueIndexEntry[] = []
	for (const file of itemFiles(issues)) {
		const { meta } = parseFrontmatter(readText(join(issues, file)) ?? "")
		const id = meta.id ?? idFromIssueFile(file)
		const closed = file.startsWith("closed-") || file.startsWith("deferred-") || meta.state === "done"
		entries.push({ id, file, closed, meta })
	}
	for (const file of itemFiles(join(issues, "closed"))) {
		const { meta } = parseFrontmatter(readText(join(issues, "closed", file)) ?? "")
		const id = meta.id ?? idFromIssueFile(file)
		entries.push({ id, file: `closed/${file}`, closed: true, meta })
	}
	return entries.sort(issueSort)
}

function localWallTimeMs(at: Date): number {
	return Date.UTC(at.getFullYear(), at.getMonth(), at.getDate(), at.getHours(), at.getMinutes(), at.getSeconds(), at.getMilliseconds())
}

// Mirrors `autopilot_core.is_override_active` / `_dispatch_after_time`: timestamps without an offset
// are host-local wall times, so callers in a UTC container pass Postgres's `localWallMs`.
export function isTimestampFuture(raw: string | null | undefined, at = new Date(), localWallMs = localWallTimeMs(at)): boolean {
	const text = (raw ?? "").trim()
	if (!text) return false
	if (/[zZ]|[+-]\d{2}:?\d{2}$/.test(text)) {
		const t = Date.parse(text)
		return Number.isFinite(t) && t > at.getTime()
	}
	const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?$/.exec(text)
	if (!m) return false
	const ms = Number((m[7] ?? "").padEnd(3, "0").slice(0, 3))
	const wallMs = Date.UTC(
		Number(m[1]),
		Number(m[2]) - 1,
		Number(m[3]),
		Number(m[4] ?? 0),
		Number(m[5] ?? 0),
		Number(m[6] ?? 0),
		ms,
	)
	return wallMs > localWallMs
}

// Same id-list parsing as agent-layer/scripts/ana_items.py (`id_list`): JSON array or comma-separated.
export function parseIdList(value: string | undefined): string[] {
	const raw = (value ?? "").trim()
	if (!raw) return []
	if (raw.startsWith("[") && raw.endsWith("]")) {
		try {
			const parsed = JSON.parse(raw) as unknown
			if (Array.isArray(parsed)) {
				return parsed.map((item) => String(item).trim()).filter(Boolean)
			}
		} catch {
			// fall through to comma split
		}
	}
	return raw
		.split(",")
		.map((part) => part.trim().replace(/^["']|["']$/g, ""))
		.filter(Boolean)
}

// Mirrors agent-layer/scripts/ana_items.py (`unshipped_dependencies`): a dependency is complete only
// when it exists, its state is `done`, and `closedAs` is `completed` (or omitted).
export function resolveDependencies(meta: Record<string, string>, byId: Map<string, IssueIndexEntry>): IssueDependency[] {
	const seen = new Set<string>()
	const deps: IssueDependency[] = []
	for (const depId of parseIdList(meta.dependsOn)) {
		if (seen.has(depId)) continue
		seen.add(depId)
		const other = byId.get(depId)
		if (!other) {
			deps.push({ id: depId, complete: false, status: "missing", title: null })
			continue
		}
		const state = other.meta.state ?? ""
		const title = other.meta.title ?? null
		if (state !== "done") {
			deps.push({ id: depId, complete: false, status: "open", title })
			continue
		}
		const closedAs = other.meta.closedAs || "completed"
		if (closedAs !== "completed") {
			deps.push({ id: depId, complete: false, status: closedAs, title })
			continue
		}
		deps.push({ id: depId, complete: true, status: "completed", title })
	}
	return deps
}

// Same split as agent-layer/scripts/ana_items.py (`tag_list`): comma-separated, trimmed, empties dropped,
// the first of a duplicate kept, the text as written.
export function tagList(value: string | undefined): string[] {
	const found: string[] = []
	for (const piece of (value ?? "").split(",")) {
		const tag = piece.trim()
		if (tag && !found.includes(tag)) found.push(tag)
	}
	return found
}

// A whole number as written (`"0"`, `"13"`), else null, like `ana_items.priority_sort_key`: a legacy
// value such as `high` reads as unset here and stays visible in `meta`.
function wholeNumber(value: string | undefined): number | null {
	const text = (value ?? "").trim()
	return /^\d+$/.test(text) ? Number(text) : null
}

export function issueMetadata(meta: Record<string, string>): IssueMetadata {
	return {
		type: meta.type?.trim() || null,
		tags: tagList(meta.tags),
		priority: wholeNumber(meta.priority),
		size: wholeNumber(meta.size),
	}
}

export function enrichIssues(
	projectName: string,
	entries: IssueIndexEntry[],
	options: IssueEnrichmentOptions = {},
): EnrichedIssue[] {
	const at = options.at ?? new Date()
	const localWallMs = options.localWallMs ?? localWallTimeMs(at)
	const byId = new Map<string, IssueIndexEntry>()
	for (const entry of entries) {
		if (!byId.has(entry.id)) byId.set(entry.id, entry)
	}
	return entries.map((entry) => {
		const meta = entry.meta
		const state = meta.state ?? ""
		const assignee = meta.assignee ?? ""
		const dependencies = resolveDependencies(meta, byId)
		const blocked = dependencies.some((d) => !d.complete)
		const dispatchAfter = meta.dispatchAfter?.trim() || null
		const parked = !entry.closed && isTimestampFuture(dispatchAfter, at, localWallMs)
		const waitsOnTiago = !entry.closed && state === "ready" && assignee === "human"
		const oddAssignee = !entry.closed && state === "backlog" && assignee === "human"
		const inbox = meta.inbox?.trim() || null
		const lastRun = options.lastRuns?.get(entry.id) ?? null
		let activity: IssueActivity | null = null
		if (!entry.closed && state === "in-progress") {
			if (assignee === "interactive-session") {
				activity = { kind: "session", sessionId: meta.takenBy || null }
			} else {
				const live = options.liveRuns?.get(`${projectName}/${meta.takenBy}`)
				if (live && live.agent === assignee && live.items.includes(entry.id)) {
					const { items, ...run } = live
					activity = { kind: "run", run }
				}
			}
		}
		return {
			...entry,
			...issueMetadata(meta),
			project: projectName,
			lane: issueLane(entry.closed, meta),
			blocked,
			dependencies,
			parked,
			dispatchAfter,
			waitsOnTiago,
			inbox,
			oddAssignee,
			lastRun,
			activity,
		}
	})
}

const SEVERITY_RANK: Record<string, number> = {
	critical: 0,
	high: 1,
	medium: 2,
	low: 3,
}

// Default sort: what waits on Tiago first, then severity, then priority, then id.
export function compareIssues(a: EnrichedIssue, b: EnrichedIssue): number {
	const tiagoDiff = (a.waitsOnTiago ? 0 : 1) - (b.waitsOnTiago ? 0 : 1)
	if (tiagoDiff !== 0) return tiagoDiff
	const closedDiff = (a.closed ? 1 : 0) - (b.closed ? 1 : 0)
	if (closedDiff !== 0) return closedDiff
	const sevA = SEVERITY_RANK[(a.meta.severity ?? "").toLowerCase()] ?? 4
	const sevB = SEVERITY_RANK[(b.meta.severity ?? "").toLowerCase()] ?? 4
	if (sevA !== sevB) return sevA - sevB
	const rawPriA = Number(a.meta.priority)
	const rawPriB = Number(b.meta.priority)
	const priA = a.meta.priority && Number.isFinite(rawPriA) ? rawPriA : Number.POSITIVE_INFINITY
	const priB = b.meta.priority && Number.isFinite(rawPriB) ? rawPriB : Number.POSITIVE_INFINITY
	if (priA !== priB) return priA < priB ? -1 : 1
	return a.id.localeCompare(b.id) || a.project.localeCompare(b.project)
}

// Whether an issue still waits for this dependency: the shipper until it has shipped, and so an issue whose next step
// is the ship; every other agent only until it passes review. Same rule as agent-layer/scripts/ana_items.py
// (`unshipped_dependencies`), which the autopilot dispatches by.
function holdsBack(meta: Record<string, string>, dep: IssueDependency, byId: Map<string, IssueIndexEntry>): boolean {
	if (dep.complete || dep.status !== "open") return !dep.complete
	const shipIsNext = meta.assignee === "shipper" || (meta.assignee === "human" && meta.reviewVerdict === "pass")
	return shipIsNext || byId.get(dep.id)?.meta.reviewVerdict !== "pass"
}

function isHeld(meta: Record<string, string>, byId: Map<string, IssueIndexEntry>): boolean {
	if (meta.state !== "ready" || meta.assignee === "human") return false
	return resolveDependencies(meta, byId).some((dep) => holdsBack(meta, dep, byId))
}

function toRelated(id: string, byId: Map<string, IssueIndexEntry>): IssueRelated {
	const entry = byId.get(id)
	if (!entry) {
		return { id, title: null, state: null, assignee: null, closed: false, closedAs: null, missing: true, held: false }
	}
	const closed = entry.closed || entry.meta.state === "done"
	return {
		id: entry.id,
		title: entry.meta.title ?? null,
		state: entry.meta.state ?? null,
		assignee: entry.meta.assignee ?? null,
		closed,
		closedAs: entry.meta.closedAs?.trim() || null,
		missing: false,
		held: !closed && isHeld(entry.meta, byId),
	}
}

function effectiveShipMode(project: Project, itemMode: string | undefined): IssueShipMode {
	const settings = readSettingsFile(join(project.path, ".ana", "settings.json"))
	const raw =
		settings && settings.ok && settings.json && typeof settings.json === "object" && !Array.isArray(settings.json)
			? (settings.json as Record<string, unknown>).shipMode
			: undefined
	const projectMode = typeof raw === "string" ? raw.trim() : ""
	if (projectMode !== "ship") {
		return { effective: "human", source: projectMode ? "project" : "project-default" }
	}
	if ((itemMode ?? "").trim() === "human") {
		return { effective: "human", source: "item" }
	}
	return { effective: "ship", source: "project" }
}

// One issue by its four-digit id. Looks in the open folder, then closed/, then a closed-NNNN prefix.
export function readIssueDetail(
	project: Project,
	id: string,
	options: { at?: Date; localWallMs?: number } = {},
): IssueDetail | null {
	if (!ISSUE_ID_RE.test(id)) return null
	const issues = join(project.path, ".ana", "issues")
	const candidates: { file: string; path: string; closed: boolean }[] = []
	for (const file of itemFiles(issues)) {
		const fileId = idFromIssueFile(file)
		if (fileId !== id) continue
		candidates.push({
			file,
			path: join(issues, file),
			closed: file.startsWith("closed-") || file.startsWith("deferred-"),
		})
	}
	for (const file of itemFiles(join(issues, "closed"))) {
		if (idFromIssueFile(file) !== id) continue
		candidates.push({ file: `closed/${file}`, path: join(issues, "closed", file), closed: true })
	}
	const hit = candidates.find((c) => !c.closed) ?? candidates[0]
	if (!hit) return null
	// Whole, not DOC_LIMIT: an issue grows at its end, so a cut drops the newest text (the last review, a hand-over).
	const text = readText(hit.path)
	if (text === null) return null
	const { meta, body } = parseFrontmatter(text)
	const issueId = meta.id ?? id
	const closed = hit.closed || meta.state === "done"
	const at = options.at ?? new Date()
	const localWallMs = options.localWallMs ?? localWallTimeMs(at)
	const index = readIssueIndex(project)
	const byId = new Map<string, IssueIndexEntry>()
	for (const entry of index) {
		if (!byId.has(entry.id)) byId.set(entry.id, entry)
	}
	const dependencies: IssueDetailDependency[] = resolveDependencies(meta, byId).map((dep) => {
		const { state, assignee, closed, closedAs, held } = toRelated(dep.id, byId)
		return { ...dep, state, assignee, closed, closedAs, holds: holdsBack(meta, dep, byId), held }
	})
	const blocks = index
		.filter((entry) => entry.id !== issueId && parseIdList(entry.meta.dependsOn).includes(issueId))
		.map((entry) => toRelated(entry.id, byId))
	const parentId = meta.parent?.trim()
	const parent = parentId ? toRelated(parentId, byId) : null
	const children = index
		.filter((entry) => entry.id !== issueId && entry.meta.parent?.trim() === issueId)
		.map((entry) => toRelated(entry.id, byId))
	const state = meta.state ?? ""
	const assignee = meta.assignee ?? ""
	const dispatchAfter = meta.dispatchAfter?.trim() || null
	return {
		project: project.name,
		id: issueId,
		file: hit.file,
		closed,
		meta,
		body,
		blocked: dependencies.some((d) => !d.complete),
		held: !closed && isHeld(meta, byId),
		dependencies,
		blocks,
		parent,
		children,
		parked: !closed && isTimestampFuture(dispatchAfter, at, localWallMs),
		dispatchAfter,
		waitsOnTiago: !closed && state === "ready" && assignee === "human",
		inbox: meta.inbox?.trim() || null,
		oddAssignee: !closed && state === "backlog" && assignee === "human",
		shipMode: effectiveShipMode(project, meta.shipMode),
	}
}

// A project's own documents, for its page: boundaries, learnings and mistakes as written, and its
// issues (index only; open items stay as the short open subset for the facts strip).
export function readProjectDetail(
	project: Project,
	options: IssueEnrichmentOptions = {},
): ProjectDetail {
	const ana = join(project.path, ".ana")
	const boundaries = readText(join(ana, "boundaries.md"))
	const store = readJson<{ mistakes?: { slug?: string; text?: string; count?: number; first_seen?: string; last_seen?: string }[] }>(join(ana, "mistakes.json"), {})
	const mistakes = (store.mistakes ?? [])
		.map((m) => ({ slug: m.slug ?? "", text: m.text ?? "", count: m.count ?? 1, firstSeen: m.first_seen ?? null, lastSeen: m.last_seen ?? null }))
		.sort((a, b) => b.count - a.count || (b.lastSeen ?? "").localeCompare(a.lastSeen ?? ""))
	const rawIssues = readIssueIndex(project)
	const issues = enrichIssues(project.name, rawIssues, options)
	const openItems = rawIssues
		.filter((item) => !item.closed && item.meta.state !== "done")
		.map((item) => ({
			id: item.id,
			title: item.meta.title ?? item.file,
			state: item.meta.state ?? "unknown",
			priority: item.meta.priority ?? null,
			file: item.file,
		}))
	const memory = readProseDir(join(ana, "memory"), MEMORY_SHOWN, false)
	const notes = readProseDir(join(ana, "notes"), NOTES_SHOWN, true)
	const learningsPath = join(ana, "learnings.md")
	const mistakesPath = join(ana, "mistakes.json")
	const extraFiles = anaChildren(ana)
		.filter((n) => n.kind === "file" && !ANA_SLOTS.some((s) => s.name === n.name) && !LAYER_OMIT.has(n.name))
		.map((n) => {
			const path = join(ana, n.name)
			return { name: n.name, text: isProseName(n.name) ? readText(path, DOC_LIMIT) : null, bytes: fileBytes(path) }
		})
	// Learnings append at the end, so the newest section is the tail; read the whole file rather than a
	// head-truncated slice that would drop the most recent lessons on a large project.
	const learningsText = readText(learningsPath, Number.POSITIVE_INFINITY)
	const mistakesBySlug = new Map(mistakes.filter((m) => m.slug).map((m) => [m.slug, m]))
	const lessons: Omit<Lesson, "id">[] = []
	for (const l of parseLearnings(learningsText)) {
		if (l.slugs.length === 0) {
			lessons.push({
				slug: null,
				date: l.date,
				title: l.title,
				excerpt: l.excerpt,
				body: l.body,
				mistakeText: null,
				mistakeCount: null,
				mistakeLastSeen: null,
			})
			continue
		}
		// One row per slug in the section, so a mistake whose story shares a section with others still joins
		// to it instead of rendering "no story yet".
		for (const slug of l.slugs) {
			const m = mistakesBySlug.get(slug)
			lessons.push({
				slug,
				date: l.date,
				title: l.title,
				excerpt: l.excerpt,
				body: l.body,
				mistakeText: m?.text ?? null,
				mistakeCount: m?.count ?? null,
				mistakeLastSeen: m?.lastSeen ?? null,
			})
		}
	}
	for (const m of mistakes) {
		if (m.slug && !lessons.some((l) => l.slug === m.slug)) {
			lessons.push({
				slug: m.slug,
				date: null,
				title: m.text,
				excerpt: null,
				body: null,
				mistakeText: m.text,
				mistakeCount: m.count,
				mistakeLastSeen: m.lastSeen,
			})
		}
	}
	lessons.sort((a, b) =>
		(b.mistakeCount ?? 0) - (a.mistakeCount ?? 0)
		|| (b.mistakeLastSeen ?? "").localeCompare(a.mistakeLastSeen ?? "")
		|| (b.date ?? "").localeCompare(a.date ?? "")
		|| a.title.localeCompare(b.title))
	const lessonsWithId: Lesson[] = lessons.map((l, i) => ({ ...l, id: i }))
	return {
		boundaries: boundaries === null ? null : { text: boundaries, hasRules: hasRules(boundaries) },
		learnings: learningsText,
		learningsBytes: existsSync(learningsPath) ? fileBytes(learningsPath) : null,
		mistakes,
		mistakesBytes: existsSync(mistakesPath) ? fileBytes(mistakesPath) : null,
		lessons: lessonsWithId,
		openItems,
		issues,
		settingsFile: readSettingsFile(join(ana, "settings.json")),
		memoryFiles: memory.files,
		memoryOmitted: memory.omitted,
		notes: notes.files,
		notesOmitted: notes.omitted,
		extraFiles: extraFiles,
	}
}

export interface ChangelogEntry {
	date: string
	text: string
	itemId: string
}

export interface ChangelogWeek {
	week: string
	entries: ChangelogEntry[]
}

export interface ChangelogProblem {
	line: number
	text: string
	reason: string
}

export interface ProjectChangelog {
	present: boolean
	weeks: ChangelogWeek[]
	problems: ChangelogProblem[]
}

const WEEK_HEADING_RE = /^##\s+(\d{4}-W(\d{2}))\s*$/
const CHANGELOG_ENTRY_RE = /^-\s+\*\*(\d{4}-\d{2}-\d{2})\*\*\s+—\s+(.+)\s+\((\d{4})\)\s*$/

function validCalendarDate(dateStr: string): boolean {
	const [y, m, d] = dateStr.split("-").map(Number)
	if (!y || !m || !d) return false
	const dt = new Date(Date.UTC(y, m - 1, d))
	return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d
}

// Fixed `.ana/changelog.md` format: `## YYYY-Www` week headings and `- **YYYY-MM-DD** — <entry> (NNNN)`
// bullets. Malformed lines are skipped and reported so one bad edit never breaks the page.
export function parseChangelog(text: string): { weeks: ChangelogWeek[]; problems: ChangelogProblem[] } {
	const byWeek = new Map<string, ChangelogEntry[]>()
	const problems: ChangelogProblem[] = []
	let currentWeek: string | null = null
	let seenSection = false

	const lines = text.split(/\r?\n/)
	for (let i = 0; i < lines.length; i++) {
		const raw = lines[i]!
		const trimmed = raw.trim()
		const singleLine = !/[\r\u2028\u2029]/.test(raw)
		const line = i + 1
		if (!trimmed) continue
		if (!seenSection && /^#\s+/.test(trimmed)) continue
		if (trimmed.startsWith("##")) {
			seenSection = true
			const match = trimmed.match(WEEK_HEADING_RE)
			const weekNum = match ? Number(match[2]) : 0
			if (singleLine && match && weekNum >= 1 && weekNum <= 53) {
				currentWeek = match[1]!
				if (!byWeek.has(currentWeek)) byWeek.set(currentWeek, [])
			} else {
				currentWeek = null
				problems.push({ line, text: raw, reason: "expected an ISO-week heading like ## 2026-W50" })
			}
			continue
		}
		seenSection = true
		if (trimmed.startsWith("-") || trimmed.startsWith("*")) {
			if (!currentWeek) {
				problems.push({ line, text: raw, reason: "entry is outside a valid week heading" })
				continue
			}
			const match = trimmed.match(CHANGELOG_ENTRY_RE)
			if (!singleLine || !match || !match[2]!.trim()) {
				problems.push({ line, text: raw, reason: "expected `- **YYYY-MM-DD** — <entry> (NNNN)`" })
				continue
			}
			const date = match[1]!
			const entryText = match[2]!.trim()
			const itemId = match[3]!
			if (!validCalendarDate(date)) {
				problems.push({ line, text: raw, reason: "invalid calendar date in entry" })
				continue
			}
			byWeek.get(currentWeek)!.push({ date, text: entryText, itemId })
			continue
		}
		problems.push({ line, text: raw, reason: "unexpected line outside the changelog format" })
	}

	const weeks = [...byWeek.entries()]
		.filter(([, entries]) => entries.length > 0)
		.sort(([a], [b]) => b.localeCompare(a))
		.map(([week, entries]) => ({
			week,
			entries: [...entries].sort((a, b) => b.date.localeCompare(a.date)),
		}))
	return { weeks, problems }
}

// The changelog is history that only grows, so it is read whole: the generic `readText` cap would cut
// the oldest entries off and leave its own truncation marker behind as a "malformed" line.
function readChangelogText(path: string): string | null {
	try {
		return readFileSync(path, "utf8")
	} catch {
		return null
	}
}

export function readChangelog(project: Project): ProjectChangelog {
	const text = readChangelogText(join(project.path, ".ana", "changelog.md"))
	if (text === null) return { present: false, weeks: [], problems: [] }
	return { present: true, ...parseChangelog(text) }
}

export type DriftState = "current" | "behind" | "local" | "both" | "unknown"

const DRIFT_STATES = new Set<DriftState>(["current", "behind", "local", "both", "unknown"])

export interface AgentTemplate {
	name: string
	description: string
	meta: Record<string, string>
	body: string
	text: string
	sha256: string
}

export interface ProjectAgentOrigin {
	project: string
	agent: string
	agentText: string | null
	hasTemplateJson: boolean
	malformed: boolean
	template: string | null
	sha256: string | null
	copied: string | null
}

export interface DriftEntry {
	project: string
	agent: string
	template: string | null
	copied: string | null
	sha256: string | null
	original: string | null
	state: DriftState
	templateChanged: boolean
	localChanged: boolean
	templateDiff: string | null
	localDiff: string | null
	error: string | null
	checkedAt: string | null
}

export interface ProjectDriftCheck {
	project: string
	error: string | null
	checkedAt: string | null
}

export function renderTemplate(text: string, project: string): string {
	return text.replace(/\$\$|\$\{project\}|\$project(?![A-Za-z0-9_])/g, (m) => (m === "$$" ? "$" : project))
}

export function readTemplates(templatesDir: string): AgentTemplate[] {
	let entries: string[] = []
	try {
		entries = readdirSync(templatesDir).sort()
	} catch {
		return []
	}
	const out: AgentTemplate[] = []
	for (const name of entries) {
		if (!AGENT_NAME_RE.test(name)) continue
		const path = join(templatesDir, name, "agent.md")
		if (!existsSync(path)) continue
		let text: string
		try {
			text = readFileSync(path, "utf8")
		} catch {
			continue
		}
		const { meta, body } = parseFrontmatter(text)
		const sha256 = createHash("sha256").update(text, "utf8").digest("hex")
		out.push({
			name,
			description: meta.description ?? "",
			meta,
			body,
			text,
			sha256,
		})
	}
	return out
}

export function readProjectAgentOrigins(project: Project): ProjectAgentOrigin[] {
	const dir = join(project.path, ".ana", "agents")
	let entries: string[] = []
	try {
		entries = readdirSync(dir).sort()
	} catch {
		return []
	}
	const out: ProjectAgentOrigin[] = []
	for (const entry of entries) {
		if (!AGENT_NAME_RE.test(entry)) continue
		const folder = join(dir, entry)
		const agentPath = join(folder, "agent.md")
		const olderPath = join(folder, `${entry}.md`)
		const originPath = join(folder, "template.json")
		const hasAgent = existsSync(agentPath) || existsSync(olderPath)
		const hasTemplateJson = existsSync(originPath)
		if (!hasAgent && !hasTemplateJson) continue
		let agentText: string | null = null
		try {
			if (existsSync(agentPath)) agentText = readFileSync(agentPath, "utf8")
		} catch {
			agentText = null
		}
		if (!hasTemplateJson) {
			out.push({
				project: project.name,
				agent: entry,
				agentText,
				hasTemplateJson: false,
				malformed: false,
				template: null,
				sha256: null,
				copied: null,
			})
			continue
		}
		let parsed: unknown = null
		let malformed = false
		try {
			parsed = JSON.parse(readFileSync(originPath, "utf8"))
		} catch {
			malformed = true
		}
		const obj = isRecord(parsed) ? parsed : null
		const template = obj && typeof obj.template === "string" && obj.template ? obj.template : null
		const sha256 = obj && typeof obj.sha256 === "string" && obj.sha256 ? obj.sha256 : null
		const copied = obj && typeof obj.copied === "string" && obj.copied ? obj.copied : null
		if (!obj || !template || !sha256) malformed = true
		out.push({
			project: project.name,
			agent: entry,
			agentText,
			hasTemplateJson: true,
			malformed,
			template,
			sha256,
			copied,
		})
	}
	return out
}

export function readDriftFile(path: string): { checks: ProjectDriftCheck[]; entries: DriftEntry[] } | null {
	let raw: unknown
	try {
		raw = JSON.parse(readFileSync(path, "utf8"))
	} catch {
		return null
	}
	if (!isRecord(raw) || !isRecord(raw.projects)) return null
	const topCheckedAt = typeof raw.checkedAt === "string" ? raw.checkedAt : null
	const checks: ProjectDriftCheck[] = []
	const entries: DriftEntry[] = []
	for (const [project, val] of Object.entries(raw.projects)) {
		if (!isRecord(val)) continue
		const checkedAt = typeof val.checkedAt === "string" ? val.checkedAt : topCheckedAt
		const projectError = typeof val.error === "string" && val.error ? val.error : null
		checks.push({ project, error: projectError, checkedAt })
		if (!Array.isArray(val.agents)) continue
		for (const item of val.agents) {
			if (!isRecord(item) || typeof item.agent !== "string" || !item.agent) continue
			const rawState = typeof item.state === "string" ? item.state : "unknown"
			const state: DriftState = DRIFT_STATES.has(rawState as DriftState) ? (rawState as DriftState) : "unknown"
			entries.push({
				project,
				agent: item.agent,
				template: typeof item.template === "string" && item.template ? item.template : null,
				copied: typeof item.copied === "string" && item.copied ? item.copied : null,
				sha256: typeof item.sha256 === "string" && item.sha256 ? item.sha256 : null,
				original: typeof item.original === "string" && item.original ? item.original : null,
				state,
				templateChanged: Boolean(item.templateChanged),
				localChanged: Boolean(item.localChanged),
				templateDiff: typeof item.templateDiff === "string" ? item.templateDiff : null,
				localDiff: typeof item.localDiff === "string" ? item.localDiff : null,
				error: typeof item.error === "string" && item.error ? item.error : null,
				checkedAt,
			})
		}
	}
	return { checks, entries }
}
