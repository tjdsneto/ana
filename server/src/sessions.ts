import type { Config } from "./config.js"

// What the agent registry (agent-tools, its daemon on the host) knows about one agent session: the fields the
// issue page shows on a session chip. Its socket, pid and token counts stay there.
export interface SessionInfo {
	id: string
	// `unknown`: the registry answered and has no such session. `unreachable`: it did not answer.
	status: "known" | "unknown" | "unreachable"
	title: string | null
	engine: string | null
	model: string | null
	state: "live" | "idle" | "ended" | null
	project: string | null
	lastSeen: string | null
	intent: { id: string; title: string | null } | null
}

// A session id as the engines write them: a uuid, or Cursor's `bc-…`.
export const SESSION_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{5,79}$/

const TIMEOUT_MS = 3_000
// An ended session costs the registry a read of its whole archive, and every open page asks again on each
// "changed", so an answer is kept for a while. A failure is kept for less, so a restarted registry shows up soon.
const KEEP_MS = 30_000
const KEEP_FAILURE_MS = 5_000
const MAX_KEPT = 500

const kept = new Map<string, { until: number; info: Promise<SessionInfo> }>()

const text = (value: unknown): string | null => (typeof value === "string" && value.trim() ? value.trim() : null)

function blank(id: string, status: SessionInfo["status"]): SessionInfo {
	return { id, status, title: null, engine: null, model: null, state: null, project: null, lastSeen: null, intent: null }
}

export function toSessionInfo(id: string, payload: unknown): SessionInfo {
	const raw = payload && typeof payload === "object" ? (payload as { found?: unknown; session?: unknown }) : {}
	if (raw.found !== true || !raw.session || typeof raw.session !== "object") return blank(id, "unknown")
	const session = raw.session as Record<string, unknown>
	const state = text(session.state)
	const intent = session.intent && typeof session.intent === "object" ? (session.intent as Record<string, unknown>) : null
	const intentId = text(intent?.id)
	return {
		id,
		status: "known",
		title: text(session.title),
		engine: text(session.agent_type),
		model: text(session.model),
		state: state === "live" || state === "idle" || state === "ended" ? state : null,
		project: text(session.project),
		lastSeen: text(session.last_ping),
		intent: intentId ? { id: intentId, title: text(intent?.title) } : null,
	}
}

async function ask(config: Config, id: string): Promise<SessionInfo> {
	try {
		const url = new URL("/api/session", config.agentRegistryUrl)
		url.searchParams.set("id", id)
		const response = await fetch(url, { redirect: "error", signal: AbortSignal.timeout(TIMEOUT_MS) })
		if (!response.ok) return blank(id, "unreachable")
		return toSessionInfo(id, await response.json())
	} catch {
		return blank(id, "unreachable")
	}
}

export function readSession(config: Config, id: string, now = Date.now()): Promise<SessionInfo> {
	const key = `${config.agentRegistryUrl} ${id}`
	const hit = kept.get(key)
	if (hit && hit.until > now) return hit.info
	const entry = { until: now + KEEP_MS, info: ask(config, id) }
	kept.delete(key)
	kept.set(key, entry)
	void entry.info.then((info) => {
		if (info.status === "unreachable") entry.until = now + KEEP_FAILURE_MS
	})
	while (kept.size > MAX_KEPT) kept.delete(kept.keys().next().value!)
	return entry.info
}
