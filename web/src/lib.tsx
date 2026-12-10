import DOMPurify from "dompurify"
import { marked } from "marked"
import { createContext, useContext, useEffect, useState, type ReactNode } from "react"
import { get, query, type Outcome } from "./api"

// ---------- routing: #/now, #/issues, #/issues/:project/:id, #/runs/…, #/agents, #/projects/:name/:section, #/log ----------

export function useRoute(): string[] {
	const read = (): string[] => {
		const pathOnly = (window.location.hash.replace(/^#\/?/, "").split("?")[0] ?? "") || "now"
		return pathOnly.split("/").map((s) => decodeURIComponent(s))
	}
	const [route, setRoute] = useState(read)
	useEffect(() => {
		const onChange = (): void => setRoute(read())
		window.addEventListener("hashchange", onChange)
		return () => window.removeEventListener("hashchange", onChange)
	}, [])
	return route
}

export function readHashQuery(hash = typeof window !== "undefined" ? window.location.hash : ""): URLSearchParams {
	const qIndex = hash.indexOf("?")
	return new URLSearchParams(qIndex === -1 ? "" : hash.slice(qIndex + 1))
}

export function formatHashWithQuery(hash: string, params: URLSearchParams): string {
	const base = hash.split("?")[0] || "#/now"
	const query = params.toString()
	return query ? `${base}?${query}` : base
}

export function replaceHashQuery(params: URLSearchParams): void {
	if (typeof window === "undefined") return
	const next = formatHashWithQuery(window.location.hash || "#/now", params)
	if (window.location.hash !== next) {
		window.history.replaceState(null, "", next)
	}
}

export const href = (...parts: string[]): string => `#/${parts.map(encodeURIComponent).join("/")}`

export const hrefQuery = (parts: string[], params: Record<string, string | undefined>): string => `${href(...parts)}${query(params)}`

export function readHashSearch(hash: string = typeof window === "undefined" ? "" : window.location.hash): URLSearchParams {
	const idx = hash.indexOf("?")
	return new URLSearchParams(idx === -1 ? "" : hash.slice(idx + 1))
}

export function formatHashWithParams(
	defaultRoute: string,
	params: Record<string, string | undefined>,
	currentHash: string = typeof window === "undefined" ? "" : window.location.hash,
): string {
	const raw = currentHash.replace(/^#\/?/, "")
	const qIdx = raw.indexOf("?")
	const path = (qIdx === -1 ? raw : raw.slice(0, qIdx)) || defaultRoute
	return `#/${path}${query(params)}`
}

export function useHashQuery(defaultRoute: string): [URLSearchParams, (params: Record<string, string | undefined>) => void] {
	const [search, setSearch] = useState(() => readHashSearch())
	useEffect(() => {
		const onHash = (): void => setSearch(readHashSearch())
		window.addEventListener("hashchange", onHash)
		window.addEventListener("popstate", onHash)
		return () => {
			window.removeEventListener("hashchange", onHash)
			window.removeEventListener("popstate", onHash)
		}
	}, [])
	const update = (params: Record<string, string | undefined>): void => {
		const nextHash = formatHashWithParams(defaultRoute, params)
		if (window.location.hash !== nextHash) {
			window.history.replaceState(null, "", nextHash)
		}
		setSearch(readHashSearch(nextHash))
	}
	return [search, update]
}

// ---------- live updates: the server says "changed", every open view refetches ----------

interface Live {
	version: number
	connected: boolean
}

const LiveContext = createContext<Live>({ version: 0, connected: false })

export function LiveProvider({ children }: { children: ReactNode }) {
	const [live, setLive] = useState<Live>({ version: 0, connected: false })
	useEffect(() => {
		let socket: WebSocket | null = null
		let retry: number | undefined
		let stopped = false
		const open = (): void => {
			socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`)
			socket.onopen = () => setLive((l) => ({ version: l.version + 1, connected: true }))
			socket.onmessage = () => setLive((l) => ({ ...l, version: l.version + 1 }))
			socket.onclose = () => {
				setLive((l) => ({ ...l, connected: false }))
				if (!stopped) retry = window.setTimeout(open, 3000)
			}
		}
		open()
		return () => {
			stopped = true
			window.clearTimeout(retry)
			socket?.close()
		}
	}, [])
	return <LiveContext.Provider value={live}>{children}</LiveContext.Provider>
}

export const useLive = (): Live => useContext(LiveContext)

export interface Loaded<T> {
	data: T | null
	error: string | null
	loading: boolean
}

export function selectLoaded<T>(state: Loaded<T> & { path: string | null }, path: string | null): Loaded<T> {
	return state.path === path ? state : { data: null, error: null, loading: Boolean(path) }
}

// Fetch `path`, again whenever it changes or the server announces a change. Keeps showing the last
// data while a refetch is in flight, so live updates never flash an empty screen.
export function useData<T>(path: string | null, refresh = 0): Loaded<T> {
	const { version } = useLive()
	const [state, setState] = useState<Loaded<T> & { path: string | null }>({ data: null, error: null, loading: Boolean(path), path })
	useEffect(() => {
		if (!path) {
			setState({ data: null, error: null, loading: false, path: null })
			return
		}
		let current = true
		setState((s) => (s.path === path ? { ...s, loading: true } : { data: null, error: null, loading: true, path }))
		get<T>(path).then(
			(data) => current && setState({ data, error: null, loading: false, path }),
			(err: Error) => current && setState((s) => ({ ...s, error: err.message, loading: false })),
		)
		return () => {
			current = false
		}
	}, [path, version, refresh])
	return selectLoaded(state, path)
}

// ---------- formatting ----------

export function ago(iso: string | null | undefined, now = Date.now()): string {
	if (!iso) return "—"
	const s = Math.round((now - new Date(iso).getTime()) / 1000)
	if (s < 45) return "just now"
	if (s < 3600) return `${Math.round(s / 60)} min ago`
	if (s < 86400) return `${Math.round(s / 3600)} h ago`
	return `${Math.round(s / 86400)} d ago`
}

export function clock(iso: string | null | undefined): string {
	if (!iso) return "—"
	const d = new Date(iso)
	const today = new Date().toDateString() === d.toDateString()
	const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
	return today ? time : `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`
}

export function duration(start: string | null | undefined, end: string | null | undefined, now = Date.now()): string {
	if (!start) return "—"
	const s = Math.max(0, Math.round(((end ? new Date(end).getTime() : now) - new Date(start).getTime()) / 1000))
	if (s < 60) return `${s} s`
	if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`
	return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`
}

export const cost = (usd: number | null | undefined): string => (usd == null ? "—" : `$${usd.toFixed(2)}`)
export const costTitle = (usd: number | null | undefined): string | undefined =>
	usd == null ? "Cost not reported by this engine (unknown, not free)" : undefined

export function tokens(n: number | undefined): string {
	if (n == null) return "—"
	if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
	if (n >= 1_000) return `${Math.round(n / 1_000)}k`
	return String(n)
}

// ---------- small shared pieces ----------

const OUTCOME_LABEL: Record<Outcome, string> = { running: "Running", finished: "Finished", failed: "Failed", lost: "Lost" }

export function OutcomeBadge({ outcome }: { outcome: Outcome }) {
	return <span className={`badge badge-${outcome}`}>{OUTCOME_LABEL[outcome]}</span>
}

const ACTION_TONE: Record<string, string> = { fire: "running", wait: "lost", skip: "muted", baseline: "muted" }

export function ActionBadge({ action }: { action: string }) {
	return <span className={`badge badge-${ACTION_TONE[action] ?? "muted"}`}>{action}</span>
}

export function Problem({ error }: { error: string }) {
	return (
		<div className="problem" role="alert">
			<strong>Could not load this view.</strong> {error}. The ana server may be down: <code>docker compose up -d server</code> in the ana repo.
		</div>
	)
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
	return (
		<div className="skeleton" aria-busy="true" aria-label="Loading">
			{Array.from({ length: rows }, (_, i) => (
				<div key={i} className="skeleton-row" />
			))}
		</div>
	)
}

export function Markdown({ text }: { text: string }) {
	const html = DOMPurify.sanitize(marked.parse(text, { async: false }))
	return <div className="prose" dangerouslySetInnerHTML={{ __html: html }} />
}
