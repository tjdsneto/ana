import DOMPurify from "dompurify"
import { Marked, marked, type TokenizerAndRendererExtension } from "marked"
import { createContext, useContext, useEffect, useState, type ReactNode } from "react"
import { get, query, REGISTRY_URL, type Outcome, type Usage } from "./api"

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
	// A comma reads back the same unescaped, and keeps a list filter (state=ready,in-progress) readable in the bar.
	const query = params.toString().replace(/%2C/gi, ",")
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

const HARNESS_INFO: Record<string, { label: string; subscription: boolean; inputIncludesCacheRead: boolean }> = {
	claude: { label: "Claude Code", subscription: true, inputIncludesCacheRead: false },
	deepseek: { label: "DeepSeek", subscription: false, inputIncludesCacheRead: false },
	codex: { label: "Codex", subscription: true, inputIncludesCacheRead: true },
	cursor: { label: "Cursor", subscription: true, inputIncludesCacheRead: false },
	agy: { label: "Antigravity", subscription: true, inputIncludesCacheRead: false },
	dsh: { label: "DeepSeek Harness", subscription: false, inputIncludesCacheRead: false },
}

export function formatTokenCount(n: number | undefined): string {
	if (n == null) return "—"
	if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
	if (n >= 10_000) return `${Math.round(n / 1_000)}k`
	if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}k`
	return String(n)
}

export const cost = (usd: number | null | undefined): string => (usd == null ? "—" : `$${usd.toFixed(2)}`)
export const costTitle = (usd: number | null | undefined): string | undefined =>
	usd == null ? "Cost not reported by this engine (unknown, not free)" : undefined

export interface CostDescription {
	label: string
	estimated: boolean
	missing: boolean
	missingKind?: "running" | "no-tokens" | "unpriced-model"
	tooltip: string
}

export function describeCost(
	usage: Usage | null | undefined,
	opts: { engine?: string | null; model?: string | null; outcome?: Outcome | null } = {},
): CostDescription {
	const { engine, model, outcome } = opts
	if (outcome === "running") {
		return {
			label: "—",
			estimated: false,
			missing: true,
			missingKind: "running",
			tooltip: "Cost is recorded when the run finishes",
		}
	}
	const harness = engine ? HARNESS_INFO[engine] : undefined
	const harnessLabel = harness?.label ?? engine ?? "This engine"

	if (usage?.costUsd != null) {
		if (!usage.costEstimated) {
			return {
				label: cost(usage.costUsd),
				estimated: false,
				missing: false,
				tooltip: engine ? `Reported by ${harnessLabel}` : "Reported by the engine",
			}
		}
		const input = usage.inputTokens ?? 0
		const cached = usage.cacheReadTokens ?? 0
		const cacheWrite = usage.cacheCreationTokens ?? 0
		const output = usage.outputTokens ?? 0
		const totalInput = harness?.inputIncludesCacheRead ? input : input + cached

		const cacheNotes: string[] = []
		if (cached > 0) cacheNotes.push(`${formatTokenCount(cached)} cached`)
		if (cacheWrite > 0) cacheNotes.push(`${formatTokenCount(cacheWrite)} cache write`)

		let inputPart: string | null = null
		if (totalInput > 0) {
			inputPart = cacheNotes.length
				? `${formatTokenCount(totalInput)} input (${cacheNotes.join(", ")})`
				: `${formatTokenCount(totalInput)} input`
		} else if (cacheWrite > 0) {
			inputPart = `${formatTokenCount(cacheWrite)} cache write`
		}

		const parts = [inputPart, output > 0 ? `${formatTokenCount(output)} output` : null].filter(
			(p): p is string => Boolean(p),
		)
		const tokenSummary = parts.length ? `${parts.join(" and ")} tokens` : "token counts"
		const priceClause = model ? `at ${model}'s API prices` : "at API prices"
		const subNote = harness?.subscription ? " A subscription run may have cost nothing extra." : ""
		return {
			label: cost(usage.costUsd),
			estimated: true,
			missing: false,
			tooltip: `Estimated. ${harnessLabel} doesn't report what a run cost, so this is ${tokenSummary} ${priceClause}.${subNote}`,
		}
	}

	const totalTokens =
		(usage?.inputTokens ?? 0) +
		(usage?.cacheCreationTokens ?? 0) +
		(usage?.cacheReadTokens ?? 0) +
		(usage?.outputTokens ?? 0)
	if (!usage || totalTokens === 0) {
		return {
			label: "—",
			estimated: false,
			missing: true,
			missingKind: "no-tokens",
			tooltip: engine
				? `${harnessLabel} didn't report cost and no token counts were recorded (unknown, not free).`
				: "Cost not reported and no token counts were recorded (unknown, not free).",
		}
	}

	return {
		label: "—",
		estimated: false,
		missing: true,
		missingKind: "unpriced-model",
		tooltip: model
			? `${harnessLabel} didn't report what this run cost, and ${model} has no price in the pricing table (unknown, not free).`
			: `${harnessLabel} didn't report what this run cost, and no model was recorded to look up API prices (unknown, not free).`,
	}
}

export function RunCost({
	usage,
	engine,
	model,
	outcome,
	className,
	focusable = false,
}: {
	usage: Usage | null | undefined
	engine?: string | null
	model?: string | null
	outcome?: Outcome | null
	className?: string
	focusable?: boolean
}) {
	const [open, setOpen] = useState(false)
	const info = describeCost(usage, { engine, model, outcome })
	if (info.estimated) {
		const cls = [className, "cost-est", focusable ? "cost-btn" : ""].filter(Boolean).join(" ")
		if (focusable) {
			return (
				<button
					type="button"
					className={cls}
					title={info.tooltip}
					data-tip={info.tooltip}
					data-open={open ? "true" : undefined}
					aria-expanded={open}
					aria-label={`${info.label} (estimated). ${info.tooltip}`}
					onClick={() => setOpen((v) => !v)}
					onBlur={() => setOpen(false)}
					onKeyDown={(e) => {
						if (e.key === "Escape") setOpen(false)
					}}
				>
					<span className="cost-est-num">{info.label}</span>
					<span className="cost-est-tag">est.</span>
				</button>
			)
		}
		return (
			<span
				className={cls}
				title={info.tooltip}
				aria-label={`${info.label} (estimated). ${info.tooltip}`}
			>
				<span className="cost-est-num">{info.label}</span>
				<span className="cost-est-tag">est.</span>
			</span>
		)
	}
	if (focusable && info.missing && info.missingKind !== "running") {
		const cls = [className, "cost-btn"].filter(Boolean).join(" ")
		return (
			<button
				type="button"
				className={cls}
				title={info.tooltip}
				data-tip={info.tooltip}
				data-open={open ? "true" : undefined}
				aria-expanded={open}
				aria-label={`Cost unknown. ${info.tooltip}`}
				onClick={() => setOpen((v) => !v)}
				onBlur={() => setOpen(false)}
				onKeyDown={(e) => {
					if (e.key === "Escape") setOpen(false)
				}}
			>
				{info.label}
			</button>
		)
	}
	return (
		<span className={className} title={info.tooltip}>
			{info.label}
		</span>
	)
}

export function TotalCost({ usd, estimated }: { usd: number; estimated?: boolean }): ReactNode {
	const [open, setOpen] = useState(false)
	if (!estimated) return <>{cost(usd)} spent.</>
	const tip = "Total includes API-price estimates for runs on engines that only report token counts."
	return (
		<>
			<button
				type="button"
				className="cost-est cost-btn"
				title={tip}
				data-tip={tip}
				data-open={open ? "true" : undefined}
				aria-expanded={open}
				aria-label={`${cost(usd)} (includes estimates). ${tip}`}
				onClick={() => setOpen((v) => !v)}
				onBlur={() => setOpen(false)}
				onKeyDown={(e) => {
					if (e.key === "Escape") setOpen(false)
				}}
			>
				<span className="cost-est-num">{cost(usd)}</span>
				<span className="cost-est-tag">est.</span>
			</button>{" "}
			spent (includes estimates).
		</>
	)
}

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

// `session claude:<id>` in the text, as `ana issue new` writes it: the id is a link that shows its first eight
// characters, as on a session's chip.
const SESSION_IN_TEXT: TokenizerAndRendererExtension = {
	name: "session",
	level: "inline",
	start: (src) => src.match(/\bsession (?:[a-z]+:)?(?:bc-)?[0-9a-f]{8}-/)?.index,
	tokenizer(src) {
		const found = src.match(/^session (?:[a-z]+:)?((?:bc-)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b/)
		return found ? { type: "session", raw: found[0], id: found[1] } : undefined
	},
	renderer: ({ id }) => `session <a class="mono" href="${REGISTRY_URL}/session/${id}" target="_blank" rel="noreferrer" title="Open session ${id} in the agent registry">${id.slice(0, 8)}</a>`,
}

export interface ProseHeading {
	depth: number
	text: string
}

// Markdown under a heading of the page: its own headings move down by `shift` levels, and each carries its place in
// `headings` as `data-heading`, so a list of them can scroll to it (the hash is the route, so no anchors).
export function renderProse(text: string, shift: number): { html: string; headings: ProseHeading[] } {
	const headings: ProseHeading[] = []
	const parser = new Marked({
		extensions: [SESSION_IN_TEXT],
		renderer: {
			heading({ tokens, depth, text: raw }) {
				const n = headings.push({ depth, text: raw.replace(/[`*]/g, "").trim() }) - 1
				const level = Math.min(6, depth + shift)
				return `<h${level} data-heading="${n}" tabindex="-1">${this.parser.parseInline(tokens)}</h${level}>\n`
			},
		},
	})
	return { html: DOMPurify.sanitize(parser.parse(text, { async: false })), headings }
}

export function CopyButton({ value, label }: { value: string; label: string }) {
	const [said, setSaid] = useState<string | null>(null)
	useEffect(() => {
		if (!said) return
		const timer = window.setTimeout(() => setSaid(null), 1500)
		return () => window.clearTimeout(timer)
	}, [said])
	const copy = (): void => {
		if (!navigator.clipboard) setSaid("Could not copy")
		else navigator.clipboard.writeText(value).then(() => setSaid("Copied"), () => setSaid("Could not copy"))
	}
	return (
		<button type="button" className="copy" onClick={copy} aria-label={`Copy ${label}`} title={`Copy ${value}`}>
			<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
				{said === "Copied" ? <path d="m3.5 8.5 3 3 6-7" /> : <path d="M5.5 5.5h7v8h-7zM3.5 10.5v-8h7" />}
			</svg>
			<span className="copy-said" role="status">{said}</span>
		</button>
	)
}
