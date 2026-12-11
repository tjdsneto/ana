import { existsSync, lstatSync, readdirSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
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

function isTrue(value: string | undefined): boolean {
	return ["true", "yes", "1"].includes((value ?? "").toLowerCase())
}

export interface AgentInfo {
	project: string
	name: string
	description: string
	schedule: string | null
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

export interface IssueDetail {
	id: string
	file: string
	closed: boolean
	meta: Record<string, string>
	body: string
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
	openItems: OpenItem[]
	issues: IssueIndexEntry[]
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

// One issue by its four-digit id. Looks in the open folder, then closed/, then a closed-NNNN prefix.
export function readIssueDetail(project: Project, id: string): IssueDetail | null {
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
	const text = readText(hit.path, DOC_LIMIT)
	if (text === null) return null
	const { meta, body } = parseFrontmatter(text)
	const closed = hit.closed || meta.state === "done"
	return { id: meta.id ?? id, file: hit.file, closed, meta, body }
}

// A project's own documents, for its page: boundaries, learnings and mistakes as written, and its
// issues (index only; open items stay as the short open subset for the facts strip).
export function readProjectDetail(project: Project): ProjectDetail {
	const ana = join(project.path, ".ana")
	const boundaries = readText(join(ana, "boundaries.md"))
	const store = readJson<{ mistakes?: { slug?: string; text?: string; count?: number; first_seen?: string; last_seen?: string }[] }>(join(ana, "mistakes.json"), {})
	const mistakes = (store.mistakes ?? [])
		.map((m) => ({ slug: m.slug ?? "", text: m.text ?? "", count: m.count ?? 1, firstSeen: m.first_seen ?? null, lastSeen: m.last_seen ?? null }))
		.sort((a, b) => b.count - a.count || (b.lastSeen ?? "").localeCompare(a.lastSeen ?? ""))
	const issues = readIssueIndex(project)
	const openItems = issues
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
	return {
		boundaries: boundaries === null ? null : { text: boundaries, hasRules: hasRules(boundaries) },
		learnings: readText(learningsPath),
		learningsBytes: existsSync(learningsPath) ? fileBytes(learningsPath) : null,
		mistakes,
		mistakesBytes: existsSync(mistakesPath) ? fileBytes(mistakesPath) : null,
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
