import { existsSync, readdirSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
import { basename, join } from "node:path"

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

const unquote = (v: string): string => {
	if (v.length >= 2 && v[0] === v.at(-1) && (v[0] === '"' || v[0] === "'")) {
		const inner = v.slice(1, -1)
		return v[0] === '"' ? inner.replace(/\\"/g, '"').replace(/\\\\/g, "\\") : inner.replace(/''/g, "'")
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
	model?: string | null
	started?: string
	ended?: string
	exitCode?: string | null
	usage?: Record<string, unknown> | null
	inboxPost?: string
	pid?: number
	resumedFrom?: string
}

export type Outcome = "running" | "finished" | "failed" | "lost"

// Same rules as the daemon's run.end: a run without an exit code is running until the daemon stamps
// it ended (then its process vanished: lost). Exit 0 is finished only with a report, except a
// question, which answers in its output.
export function runOutcome(meta: RunMeta, exitCode: string | null, hasReport: boolean): Outcome {
	if (exitCode === null) return meta.ended ? "lost" : "running"
	if (exitCode !== "0") return "failed"
	return hasReport || meta.trigger === "question from Tiago" ? "finished" : "failed"
}

export interface RunRecord {
	runDir: string
	project: string
	agent: string
	name: string
	meta: RunMeta
	exitCode: string | null
	outcome: Outcome
	lookedAt: string | null
}

// Usage from the engine's JSON result, as the daemon reads it at reap (autopilot_core.run_usage). Runs
// reaped before the daemon recorded usage still carry it in output.json.
export function usageFromOutput(runDir: string): Record<string, unknown> | null {
	const out = readJson<Record<string, unknown> | null>(join(runDir, "output.json"), null)
	if (!out || typeof out !== "object" || !out.usage) return null
	const u = out.usage as Record<string, number | undefined>
	return {
		inputTokens: u.input_tokens ?? 0,
		cacheCreationTokens: u.cache_creation_input_tokens ?? 0,
		cacheReadTokens: u.cache_read_input_tokens ?? 0,
		outputTokens: u.output_tokens ?? 0,
		costUsd: out.total_cost_usd ?? null,
		turns: out.num_turns ?? null,
		durationMs: out.duration_ms ?? null,
	}
}

export function readRun(project: Project, name: string): RunRecord | null {
	if (!RUN_NAME_RE.test(name)) return null
	const runDir = join(project.path, ".ana", "runs", name)
	const meta = readJson<RunMeta | null>(join(runDir, "meta.json"), null)
	if (!meta) return null
	if (!meta.usage) meta.usage = usageFromOutput(runDir)
	// A question resumes the agent's session, whose reported cost is the session's running total; this run
	// cost the difference from the run it resumed. Computed from both outputs, so older records are right too.
	if (meta.resumedFrom && RUN_NAME_RE.test(meta.resumedFrom) && meta.usage) {
		const total = usageFromOutput(runDir)?.costUsd
		const before = usageFromOutput(join(project.path, ".ana", "runs", meta.resumedFrom))?.costUsd
		if (typeof total === "number" && typeof before === "number") {
			meta.usage = { ...meta.usage, costUsd: Math.round((total - before) * 1e6) / 1e6, sessionCostUsd: total }
		}
	}
	const exitText = readText(join(runDir, "exit_code"))
	const exitCode = exitText === null ? null : exitText.trim()
	const looked = readText(join(runDir, "looked"))
	return {
		runDir,
		project: project.name,
		agent: meta.agent ?? name.slice(16),
		name,
		meta,
		exitCode,
		outcome: runOutcome(meta, exitCode, existsSync(join(runDir, "report.md"))),
		lookedAt: looked?.trim() || null,
	}
}

// The mark that a run has been looked at. A sibling of meta.json, so the daemon's reap can rewrite
// meta.json without clearing it. The same file `ana runs look` writes.
export function markLooked(runDir: string): string {
	const dir = realpathSync(runDir)
	const name = basename(dir)
	if (!RUN_NAME_RE.test(name) || !existsSync(join(dir, "meta.json"))) throw new Error(`no run at ${runDir}`)
	const stamp = new Date().toISOString()
	writeFileSync(join(dir, "looked"), `${stamp}\n`)
	return stamp
}

// The run folder `runDir` names, when it is one registered project's `.ana/runs/<name>`. Anything else is refused.
export function resolveRunDir(projects: Project[], runDir: string): string | null {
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
		if (dir === join(runs, name)) return dir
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

export function readRunDetail(project: Project, name: string): RunDetail | null {
	const run = readRun(project, name)
	if (!run) return null
	const stderr = readText(join(run.runDir, "stderr.log"))
	let result: string | null = null
	const output = readJson<{ result?: unknown } | null>(join(run.runDir, "output.json"), null)
	if (output && typeof output.result === "string") result = output.result
	return {
		...run,
		prompt: readText(join(run.runDir, "prompt.md")),
		report: readText(join(run.runDir, "report.md")),
		stderrTail: stderr === null ? null : stderr.trimEnd().split("\n").slice(-40).join("\n"),
		result,
	}
}

export interface AgentInfo {
	project: string
	name: string
	description: string
	schedule: string | null
	model: string | null
	enabled: boolean
	essential: boolean
	requiresState: string | null
	triggerState: string | null
	requiresMissing: string | null
	requiresFields: string | null
	problem: string | null
}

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
			: null
		return [{
			project: project.name,
			name,
			description: meta.description ?? "",
			schedule: meta.triggerSchedule ?? null,
			model: meta.model ?? null,
			enabled: (meta.enabled ?? "true").toLowerCase() !== "false",
			essential: ["true", "yes", "1"].includes((meta.essential ?? "").toLowerCase()),
			requiresState: meta.requiresState ?? null,
			triggerState: meta.triggerState ?? null,
			requiresMissing: meta.requiresMissing ?? null,
			requiresFields: meta.requiresFields ?? null,
			problem,
		}]
	})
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
	boundaries: boolean
	rulesFile: boolean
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

// What a project's own folder says about it: whether .ana/ is there, its autopilot switch, its agents, and its
// items by state. Item files are read only for their frontmatter.
export function readProjectInfo(project: Project): ProjectInfo {
	const ana = join(project.path, ".ana")
	const settings = readJson<{ autopilot?: { enabled?: boolean; maxAgents?: number } }>(join(ana, "settings.json"), {})
	const agents = readAgents(project)
	const items: Record<string, number> = {}
	const issues = join(ana, "issues")
	const files = [
		...itemFiles(issues).map((f) => join(issues, f)),
		...itemFiles(join(issues, "closed")).map((f) => join(issues, "closed", f)),
	]
	for (const file of files) {
		const state = parseFrontmatter(readText(file) ?? "").meta.state ?? "unknown"
		items[state] = (items[state] ?? 0) + 1
	}
	return {
		present: existsSync(ana),
		autopilot: { enabled: settings.autopilot?.enabled === true, maxAgents: settings.autopilot?.maxAgents ?? null },
		agents: { total: agents.length, on: agents.filter((a) => a.enabled && !a.problem).length, broken: agents.filter((a) => a.problem).length },
		items,
		boundaries: existsSync(join(ana, "boundaries.md")),
		rulesFile: existsSync(join(project.path, ".claude", "rules", "ana.md")),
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

export interface OpenItem {
	id: string
	title: string
	state: string
	priority: string | null
	file: string
}

export interface ProjectDetail {
	boundaries: { text: string; hasRules: boolean } | null
	learnings: string | null
	mistakes: Mistake[]
	openItems: OpenItem[]
}

const STATE_ORDER = ["ready", "in-progress", "review", "blocked", "split", "backlog", "proposed"]

// A project's own documents, for its page: boundaries, learnings and mistakes as written, and its open
// items (everything not done or deferred), in the order work moves through them.
export function readProjectDetail(project: Project): ProjectDetail {
	const ana = join(project.path, ".ana")
	const boundaries = readText(join(ana, "boundaries.md"))
	const store = readJson<{ mistakes?: { slug?: string; text?: string; count?: number; first_seen?: string; last_seen?: string }[] }>(join(ana, "mistakes.json"), {})
	const mistakes = (store.mistakes ?? [])
		.map((m) => ({ slug: m.slug ?? "", text: m.text ?? "", count: m.count ?? 1, firstSeen: m.first_seen ?? null, lastSeen: m.last_seen ?? null }))
		.sort((a, b) => b.count - a.count || (b.lastSeen ?? "").localeCompare(a.lastSeen ?? ""))
	const openItems = itemFiles(join(ana, "issues"))
		.map((file) => {
			const { meta } = parseFrontmatter(readText(join(ana, "issues", file)) ?? "")
			return { id: meta.id ?? file.slice(0, 4), title: meta.title ?? file, state: meta.state ?? "unknown", priority: meta.priority ?? null, file }
		})
		.filter((item) => item.state !== "done" && item.state !== "deferred")
		.sort((a, b) => {
			const rank = (s: string) => (STATE_ORDER.indexOf(s) + 1 || STATE_ORDER.length + 1)
			return rank(a.state) - rank(b.state) || Number(a.priority ?? 99) - Number(b.priority ?? 99) || a.id.localeCompare(b.id)
		})
	return {
		boundaries: boundaries === null ? null : { text: boundaries, hasRules: hasRules(boundaries) },
		learnings: readText(join(ana, "learnings.md")),
		mistakes,
		openItems,
	}
}
