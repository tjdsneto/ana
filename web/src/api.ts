// Types and fetchers for the ana server's read API.

export type Outcome = "running" | "finished" | "failed" | "lost"

export interface Usage {
	inputTokens?: number
	cacheCreationTokens?: number
	cacheReadTokens?: number
	outputTokens?: number
	costUsd?: number | null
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
	model: string | null
	started: string | null
	ended: string | null
	exit_code: string | null
	outcome: Outcome
	usage: Usage | null
	inbox_post: string | null
	looked_at: string | null
}

export interface RunningRun {
	project: string
	agent: string
	name: string
	started: string
	trigger?: string
	essential?: boolean
}

export interface Now {
	intensity: string | null
	intensitySince: string | null
	override: { intensity: string; until: string | null } | null
	slots: number | null
	slotsUsed: number
	running: RunningRun[]
	needsLook: RunRow[]
}

export interface RunDetail {
	runDir: string
	project: string
	agent: string
	name: string
	exitCode: string | null
	outcome: Outcome
	meta: {
		sessionId?: string
		trigger?: string
		model?: string | null
		started?: string
		ended?: string
		usage?: Usage | null
		inboxPost?: string
		resumedFrom?: string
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
	model: string | null
	enabled: boolean
	essential: boolean
	requiresState: string | null
	triggerState: string | null
	requiresMissing: string | null
	requiresFields: string | null
	problem: string | null
	projectEnabled: boolean
	lastFired: string | null
	lastRun: { name: string; started: string | null; trigger: string | null; outcome: Outcome } | null
	lastDecision: { action: string; reason: string } | null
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
	boundaries: boolean
	rulesFile: boolean
	lastRun: { agent: string; name: string; started: string | null; outcome: Outcome } | null
}

export interface ProjectDetail extends Omit<ProjectRow, "boundaries"> {
	boundaries: { text: string; hasRules: boolean } | null
	learnings: string | null
	mistakes: { slug: string; text: string; count: number; firstSeen: string | null; lastSeen: string | null }[]
	openItems: { id: string; title: string; state: string; priority: string | null; file: string }[]
	agentList: { name: string; description: string; enabled: boolean; problem: string | null }[]
	recentRuns: RunRow[]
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
}

// On the tailnet the inbox is served on port 8444 of the same host (`tailscale serve`, set up in agent-tools).
export const INBOX_URL = location.hostname.endsWith(".ts.net") ? `https://${location.hostname}:8444` : "http://127.0.0.1:8797"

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
		const payload = (await res.json().catch(() => ({}))) as { error?: string }
		throw new Error(payload.error ?? `${res.status} ${res.statusText}`)
	}
	return (await res.json()) as T
}

export function query(params: Record<string, string | undefined>): string {
	const q = new URLSearchParams()
	for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
	const s = q.toString()
	return s ? `?${s}` : ""
}
