import { readFileSync } from "node:fs"
import type { IncomingMessage } from "node:http"
import type { Config } from "./config.js"

const FIELDS = {
	"issue.ready": ["id"],
	"issue.backlog": ["id"],
	"issue.approve": ["id"],
	"runs.look": ["run"],
	"agent.set": ["agent", "key", "value"],
	"project.set": ["key", "value"],
	"intensity.set": ["level", "for"],
} as const

// Levers on the daemon itself, not on a project: they carry no `project` field.
const DAEMON_ACTIONS: ReadonlySet<string> = new Set(["intensity.set"])
const INTENSITY_LEVELS: ReadonlySet<string> = new Set(["off", "low", "medium", "high", "auto"])
// No end, until the scheduled level next changes, or a duration; the helper checks the same.
const INTENSITY_FOR = /^(?:|change|[1-9][0-9]{0,3}[mhd])$/

export type LeverAction = keyof typeof FIELDS

export function isLeverAction(action: string): action is LeverAction {
	return Object.hasOwn(FIELDS, action)
}

export function leverPayload(action: LeverAction, body: unknown): body is Record<string, string> {
	if (!body || typeof body !== "object" || Array.isArray(body)) return false
	const fields: string[] = DAEMON_ACTIONS.has(action) ? [...FIELDS[action]] : ["project", ...FIELDS[action]]
	const payload = body as Record<string, unknown>
	return Object.keys(payload).length === fields.length && fields.every((field) => {
		const value = payload[field]
		if (typeof value !== "string" || /[\0\r\n]/.test(value)) return false
		if (action === "intensity.set" && field === "level") return INTENSITY_LEVELS.has(value)
		if (action === "intensity.set" && field === "for") return INTENSITY_FOR.test(value) && (payload.level !== "auto" || value === "")
		if (action === "project.set" && field === "key") return value === "autopilot.enabled"
		if (action === "project.set" && field === "value") return value === "true" || value === "false"
		if (field === "id") return /^[0-9]{4}$/.test(value)
		if (field === "project") return value.length > 0
		return field === "value" || /^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(value)
	})
}

// Browsers send Origin on the web app's POST fetches. A request without one is a local process, not the
// web app, so it is refused: the levers are Tiago's.
export function leverOriginAllowed(config: Config, req: IncomingMessage): boolean {
	const origin = req.headers.origin
	if (!origin) return false
	if (origin === config.webOrigin) return true
	return /^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?$/.test(origin)
}

interface LeverResponse {
	exitCode: number | null
	stdout?: string
	stderr?: string
	error?: string
	auditError?: string
}

export async function callLever(config: Config, action: LeverAction, payload: Record<string, string>): Promise<{
	status: number
	body: LeverResponse
}> {
	let secret: string
	try {
		secret = readFileSync(config.helperSecretFile, "utf8").trim()
	} catch {
		secret = ""
	}
	if (!secret) {
		return {
			status: 503,
			body: { exitCode: null, error: `Host lever helper secret is missing: ${config.helperSecretFile} (start the helper to create it)` },
		}
	}
	try {
		const response = await fetch(new URL(`/levers/${action}`, config.helperUrl), {
			method: "POST",
			headers: { "content-type": "application/json", authorization: `Bearer ${secret}` },
			body: JSON.stringify(payload),
			redirect: "error",
			signal: AbortSignal.timeout(35_000),
		})
		const body = await response.json() as LeverResponse
		if (!body || (body.exitCode !== null && typeof body.exitCode !== "number")) {
			throw new Error("invalid helper response")
		}
		return { status: response.status, body }
	} catch (err) {
		const timedOut = err instanceof Error && err.name === "TimeoutError"
		return {
			status: timedOut ? 504 : 502,
			body: { exitCode: null, error: timedOut ? "Host lever helper timed out" : "Host lever helper unavailable" },
		}
	}
}
