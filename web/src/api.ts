// Types and fetchers for the ana server's read API.

export type Outcome = "running" | "finished" | "failed" | "lost"

export interface Usage {
	inputTokens?: number
	cacheCreationTokens?: number
	cacheReadTokens?: number
	outputTokens?: number
	costUsd?: number | null
	costEstimated?: boolean
	turns?: number | null
	durationMs?: number | null
}

export interface RunRow {
	run_dir: string
	project: string
	agent: string
	name: string
	session_id: string | null
	trig: string | null
	engine?: string | null
	model: string | null
	started: string | null
	ended: string | null
	exit_code: string | null
	outcome: Outcome
	usage: Usage | null
	inbox_post: string | null
	looked_at: string | null
	items?: string[] | null
	goal?: string | null
}

export interface RunningRun {
	project: string
	agent: string
	name: string
	runDir?: string
	started: string
	trigger?: string
	essential?: boolean
	engine?: string | null
	model?: string | null
	items?: string[] | null
	goal?: string | null
	// The daemon watchdog's flags on this live run (ana 0127), in the order they were raised.
	watchdog?: WatchdogFlag[]
}

// One watchdog flag: `quiet`, `long` or `repeat`, when it was raised, and what tripped it.
export interface WatchdogFlag {
	signal: string
	at: string | null
	detail: string
}

export interface Now {
	intensity: string | null
	intensityReason: string | null
	intensitySince: string | null
	override: { intensity: string; until: string | null } | null
	// When the schedule's level next changes; host-local wall time with no offset, like `override.until`.
	scheduleNext: { at: string; intensity: string } | null
	levelSlots: Record<string, number>
	slots: number | null
	slotsUsed: number
	last24h: { runs: number; costUsd: number; costEstimated?: boolean }
	running: RunningRun[]
	needsLook: NeedLookGroup[]
}

export interface NeedLookRow {
	items: string[] | null
	reason: string | null
	runDirs: string[]
	name: string
	started: string | null
	outcome: Outcome
	attempts: number
}

export interface NeedLookGroup {
	project: string
	agent: string
	failures: number | null
	rows: NeedLookRow[]
}

export interface RunDetail {
	runDir: string
	project: string
	agent: string
	name: string
	exitCode: string | null
	outcome: Outcome
	cause: string | null
	meta: {
		sessionId?: string
		trigger?: string
		engine?: string | null
		model?: string | null
		started?: string
		ended?: string
		usage?: Usage | null
		inboxPost?: string
		resumedFrom?: string
		items?: string[]
		[key: string]: unknown
	}
	prompt: string | null
	report: string | null
	stderrTail: string | null
	result: string | null
}

export interface AgentRow {
	project: string
	name: string
	description: string
	schedule: string | null
	engine: string
	fallbacks: string[]
	model: string | null
	enabled: boolean
	essential: boolean
	triggerAssigned: boolean
	takesUnassigned: boolean
	problem: string | null
	projectEnabled: boolean
	projectMaxAgents: number
	scheduleLabel: string | null
	nextDue: string | null
	failureCount: number
	lastFired: string | null
	lastRun: { name: string; started: string | null; trigger: string | null; outcome: Outcome } | null
	lastDecision: { action: string; reason: string } | null
}

export type DriftState = "current" | "behind" | "local" | "both" | "unknown"

export interface TemplateCopyView {
	project: string
	agent: string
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

export interface TemplateView {
	name: string
	description: string
	meta: Record<string, string>
	body: string
	text: string
	sha256: string
	missing: boolean
	copies: TemplateCopyView[]
}

export interface TemplatesResponse {
	checkedAt: string | null
	projectErrors: { project: string; error: string; checkedAt: string | null }[]
	templates: TemplateView[]
	untracked: { project: string; agent: string; reason: string }[]
}

export interface AnaNode {
	name: string
	kind: "file" | "dir"
	count: number | null
}

export interface AnaSlot extends AnaNode {
	id: string
	present: boolean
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

export interface ProjectRow {
	name: string
	path: string
	layout: string
	appliedVersion: number
	appliedAt: string | null
	protocolVersion: number | null
	status: "current" | "behind" | "missing"
	present: boolean
	autopilot: { enabled: boolean; maxAgents: number | null }
	agents: { total: number; on: number; broken: number }
	items: Record<string, number>
	forTiago: number
	boundaries: boolean
	rulesFile: boolean
	layer: { slots: AnaSlot[]; extra: AnaNode[] }
	lastRun: { agent: string; name: string; started: string | null; outcome: Outcome } | null
	validation: ProjectValidation | null
}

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

export type IssueActivity =
	| { kind: "run"; run: { name: string; agent: string; engine: string | null; model: string | null; started: string | null } }
	| { kind: "session"; sessionId: string | null }

// Read off the frontmatter by the server; unset on an item that does not carry the key.
export interface IssueMetadata {
	type: string | null
	tags: string[]
	priority: number | null
	size: number | null
}

// The server's `issueLane` (server/src/files.ts): the herdr Issues panel's column for an open item, null when closed.
export type IssueLane = "ready" | "human" | "in-progress" | "waiting" | "review" | "shipping" | "backlog"

// A filter on one field (server/src/files.ts `ValuePick`): the value is one of `values`, or with `not` none of
// them. No values means any.
export interface ValuePick {
	not: boolean
	values: string[]
}

// What a lane is made of (server/src/files.ts `IssueLaneFilters`): a pick on the state and one on the assignee, and
// `waiting`, which asks for a blockedBy line or none.
export interface IssueLaneFilters {
	state: ValuePick
	assignee: ValuePick
	waiting: "" | "yes" | "no"
}

export interface IssueLaneColumn {
	lane: IssueLane
	label: string
	words: string
	filters: IssueLaneFilters
}

// /api/issues/lanes: the lanes in order, and each registered project's open items counted by lane.
export interface IssueLanes {
	columns: IssueLaneColumn[]
	projects: { name: string; lanes: Record<IssueLane, number> }[]
}

export interface IssueRow extends IssueIndexEntry, IssueMetadata {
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
	runs: RunRow[]
	filedRun: FiledRun | null
}

// The autopilot run that filed an issue, which may have run in another project.
export interface FiledRun {
	project: string
	agent: string
	name: string
	engine: string | null
	model: string | null
	started: string | null
	outcome: Outcome
}

// /api/sessions/:id: what the agent registry knows about a session (server/src/sessions.ts).
export interface SessionInfo {
	id: string
	status: "known" | "unknown" | "unreachable"
	title: string | null
	engine: string | null
	model: string | null
	state: "live" | "idle" | "ended" | null
	project: string | null
	lastSeen: string | null
	intent: { id: string; title: string | null } | null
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

export interface AgentDetail {
	name: string
	meta: Record<string, string>
	body: string
	enabled: boolean
	problem: string | null
	files: { name: string; kind: "file" | "dir"; bytes: number | null; count: number | null; text: string | null }[]
}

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

export interface ProjectDetail extends Omit<ProjectRow, "boundaries"> {
	boundaries: { text: string; hasRules: boolean } | null
	learnings: string | null
	learningsBytes: number | null
	mistakes: { slug: string; text: string; count: number; firstSeen: string | null; lastSeen: string | null }[]
	mistakesBytes: number | null
	lessons: Lesson[]
	openItems: { id: string; title: string; state: string; priority: string | null; file: string }[]
	issues: IssueRow[]
	agentList: { name: string; description: string; enabled: boolean; problem: string | null }[]
	recentRuns: RunRow[]
	settingsFile: { ok: true; json: unknown } | { ok: false; raw: string } | null
	memoryFiles: { name: string; text: string | null; bytes: number }[]
	memoryOmitted: number
	notes: { name: string; text: string | null; bytes: number }[]
	notesOmitted: number
	extraFiles: { name: string; text: string | null; bytes: number }[]
}

export interface LogEvent {
	id: string
	ts: string
	event: string
	project: string | null
	agent: string | null
	data: Record<string, unknown>
	// The run's own usage from the runs table (run events only); a resumed run's log line carries the session total.
	runUsage?: Usage | null
	runEngine?: string | null
	runModel?: string | null
}

// Another app of this laptop, by the door this page came through: a port of the same tailnet host (`tailscale
// serve`), its own `*.home` name, or loopback.
export function siblingUrl(hostname: string, name: string, servePort: number, port: number): string {
	if (hostname.endsWith(".ts.net")) return `https://${hostname}:${servePort}`
	if (hostname.endsWith(".home")) return `https://${name}.home`
	return `http://127.0.0.1:${port}`
}

const HOSTNAME = typeof location === "undefined" ? "" : location.hostname
export const INBOX_URL = siblingUrl(HOSTNAME, "inbox", 8444, 8797)
export const REGISTRY_URL = siblingUrl(HOSTNAME, "registry", 8447, 8765)

export async function get<T>(path: string): Promise<T> {
	const res = await fetch(path, { headers: { accept: "application/json" } })
	if (!res.ok) {
		const body = (await res.json().catch(() => ({}))) as { error?: string }
		throw new Error(body.error ?? `${res.status} ${res.statusText}`)
	}
	return (await res.json()) as T
}

export async function post<T>(path: string, body: unknown): Promise<T> {
	const res = await fetch(path, {
		method: "POST",
		headers: { accept: "application/json", "content-type": "application/json" },
		body: JSON.stringify(body),
	})
	if (!res.ok) {
		const payload = (await res.json().catch(() => ({}))) as { error?: string; stderr?: string; auditError?: string }
		throw new Error(payload.error || payload.auditError || payload.stderr?.trim() || `${res.status} ${res.statusText}`)
	}
	return (await res.json()) as T
}

export type IssueLever = "ready" | "backlog" | "approve"

export function postIssueLever(action: IssueLever, project: string, id: string) {
	return post<{ stdout: string }>(`/api/levers/issue.${action}`, { project, id })
}

export const INTENSITY_LEVELS = ["off", "low", "medium", "high"] as const

// `for`: "" for no end, "change" for until the schedule's level next changes, or a duration like "2h".
// `auto` returns to the schedule and takes "".
export function postIntensity(level: string, until: string) {
	return post<{ stdout: string }>("/api/levers/intensity.set", { level, for: until })
}

export function query(params: Record<string, string | undefined>): string {
	const q = new URLSearchParams()
	for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
	const s = q.toString()
	return s ? `?${s}` : ""
}
