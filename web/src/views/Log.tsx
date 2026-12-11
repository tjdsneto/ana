import { useEffect, useState } from "react"
import { query, type AgentRow, type LogEvent, type Outcome, type Usage } from "../api"
import { ActionBadge, clock, href, hrefQuery, OutcomeBadge, Problem, RunCost, Skeleton, useData, useHashQuery } from "../lib"

const EVENTS = ["decision", "run.start", "run.end", "intensity", "lever"]
export const LOG_PAGE_SIZE = 200

export interface LogFilters {
	event: string
	project: string
	agent: string
	hideWaitSkip: boolean
}

export function parseLogFilters(search: URLSearchParams): LogFilters {
	const rawEvent = search.get("event") ?? ""
	return {
		event: EVENTS.includes(rawEvent) ? rawEvent : "",
		project: search.get("project") ?? "",
		agent: search.get("agent") ?? "",
		hideWaitSkip: search.get("hideWaitSkip") === "1",
	}
}

export function logHash(filters: Partial<LogFilters>): string {
	return hrefQuery(["log"], {
		event: filters.event || undefined,
		project: filters.project || undefined,
		agent: filters.agent || undefined,
		hideWaitSkip: filters.hideWaitSkip ? "1" : undefined,
	})
}

export function filterLogEvents(events: LogEvent[], filters: Pick<LogFilters, "hideWaitSkip">): LogEvent[] {
	if (!filters.hideWaitSkip) return events
	return events.filter((e) => !(e.event === "decision" && (e.data.action === "wait" || e.data.action === "skip")))
}

function runName(e: LogEvent): string | null {
	const dir = e.data.runDir
	return typeof dir === "string" ? dir.split("/").at(-1) ?? null : null
}

function Describe({ e }: { e: LogEvent }) {
	const d = e.data
	const name = runName(e)
	const link = e.project && name ? <a href={href("runs", e.project, name)}>{e.project} / {e.agent}</a> : <span>{e.project} / {e.agent}</span>
	switch (e.event) {
		case "lever": {
			const target = [e.project, d.id, d.run, d.agent, d.key].filter(Boolean).join(" / ")
			const result = d.exitCode === 0 ? "Succeeded" : typeof d.exitCode === "number" ? `Failed · exit ${d.exitCode}` : "Refused or unavailable"
			return <span><strong>{String(d.action || "Unknown lever")}</strong>{target && ` · ${target}`} <span className="muted">· {result}</span></span>
		}
		case "intensity":
			return <span>Intensity became <strong>{String(d.intensity)}</strong>{d.previous ? <span className="muted"> (was {String(d.previous)})</span> : null}</span>
		case "decision":
			return <span><ActionBadge action={String(d.action)} /> {link} <span className="muted">{String(d.reason ?? "")}</span></span>
		case "run.start":
			return <span>Started {link} <span className="muted">{String(d.trigger ?? "")}</span></span>
		case "run.end": {
			const usage = (e.runUsage ?? d.usage) as Usage | null
			const engine = e.runEngine ?? (typeof d.engine === "string" ? d.engine : null)
			const model = e.runModel ?? (typeof d.model === "string" ? d.model : null)
			const outcome = String(d.outcome) as Outcome
			return (
				<span>
					<OutcomeBadge outcome={outcome} /> {link}{" "}
					<span className="muted num">
						exit {String(d.exitCode ?? "—")} · <RunCost usage={usage} engine={engine} model={model} outcome={outcome} focusable />
					</span>
				</span>
			)
		}
		default:
			return <span>{e.event}</span>
	}
}

export function LogList({ events }: { events: LogEvent[] }) {
	return (
		<ol className="log">
			{events.map((e) => (
				<li key={e.id}>
					<time className="num muted" dateTime={e.ts}>{clock(e.ts)}</time>
					<Describe e={e} />
				</li>
			))}
		</ol>
	)
}

export function Log() {
	const [search, setHash] = useHashQuery("log")
	const { event, project, agent, hideWaitSkip } = parseLogFilters(search)
	const [limit, setLimit] = useState(LOG_PAGE_SIZE)
	const [seenOptions, setSeenOptions] = useState<{ projects: string[]; agents: { project: string; name: string }[] }>({
		projects: [],
		agents: [],
	})

	const agentMeta = useData<AgentRow[]>("/api/agents")
	const log = useData<LogEvent[]>(
		`/api/log${query({
			event,
			project,
			agent,
			hideWaitSkip: hideWaitSkip ? "1" : undefined,
			limit: String(limit),
		})}`,
	)

	const filterKey = `${event}\0${project}\0${agent}\0${hideWaitSkip ? "1" : "0"}`
	useEffect(() => {
		setLimit(LOG_PAGE_SIZE)
	}, [filterKey])

	useEffect(() => {
		if (!log.data) return
		setSeenOptions((prev) => {
			const projSet = new Set(prev.projects)
			const agentMap = new Map(prev.agents.map((a) => [`${a.project}\0${a.name}`, a]))
			let changed = false
			for (const e of log.data!) {
				if (e.project && !projSet.has(e.project)) {
					projSet.add(e.project)
					changed = true
				}
				if (e.project && e.agent) {
					const k = `${e.project}\0${e.agent}`
					if (!agentMap.has(k)) {
						agentMap.set(k, { project: e.project, name: e.agent })
						changed = true
					}
				}
			}
			return changed ? { projects: [...projSet], agents: [...agentMap.values()] } : prev
		})
	}, [log.data])

	if (log.error) return <Problem error={log.error} />

	const setFilters = (next: Partial<LogFilters>): void => {
		const updated: LogFilters = {
			event: next.event !== undefined ? next.event : event,
			project: next.project !== undefined ? next.project : project,
			agent: next.agent !== undefined ? next.agent : agent,
			hideWaitSkip: next.hideWaitSkip !== undefined ? next.hideWaitSkip : hideWaitSkip,
		}
		setHash({
			event: updated.event || undefined,
			project: updated.project || undefined,
			agent: updated.agent || undefined,
			hideWaitSkip: updated.hideWaitSkip ? "1" : undefined,
		})
	}

	const projectSet = new Set<string>([
		...seenOptions.projects,
		...(agentMeta.data ?? []).map((a) => a.project),
		...(project ? [project] : []),
	])
	const projects = [...projectSet].sort()

	const agentPairs = [...seenOptions.agents, ...(agentMeta.data ?? []).map((a) => ({ project: a.project, name: a.name }))]
	const agentSet = new Set<string>(
		agentPairs.filter((a) => !project || a.project === project).map((a) => a.name),
	)
	if (agent) agentSet.add(agent)
	const agents = [...agentSet].sort()

	const visible = log.data ? filterLogEvents(log.data, { hideWaitSkip }) : []
	const filtered = Boolean(event || project || agent || hideWaitSkip)

	return (
		<div className="stack">
			<header className="page-head">
				<h1>Log</h1>
				<p className="muted small">Every dispatch decision, run start and end, intensity change, and lever call, newest first. A held agent is logged once when its decision changes, not every minute.</p>
			</header>
			<div className="filters" role="group" aria-label="Filter the log">
				<label>
					Event
					<select value={event} onChange={(e) => setFilters({ event: e.target.value })}>
						<option value="">All</option>
						{EVENTS.map((v) => <option key={v}>{v}</option>)}
					</select>
				</label>
				<label>
					Project
					<select value={project} onChange={(e) => setFilters({ project: e.target.value, agent: "" })}>
						<option value="">All</option>
						{projects.map((p) => <option key={p}>{p}</option>)}
					</select>
				</label>
				<label>
					Agent
					<select value={agent} onChange={(e) => setFilters({ agent: e.target.value })}>
						<option value="">All</option>
						{agents.map((a) => <option key={a}>{a}</option>)}
					</select>
				</label>
				<label className="filter-check">
					<input
						type="checkbox"
						checked={hideWaitSkip}
						onChange={(e) => setFilters({ hideWaitSkip: e.target.checked })}
					/>
					Hide wait and skip
				</label>
				{filtered && (
					<button
						type="button"
						className="button-quiet"
						onClick={() => setFilters({ event: "", project: "", agent: "", hideWaitSkip: false })}
					>
						Clear filters
					</button>
				)}
			</div>
			{!log.data ? (
				<Skeleton rows={10} />
			) : visible.length === 0 ? (
				<p className="empty">{filtered ? "No event matches these filters." : "The log is empty. The daemon writes its first line on its next tick."}</p>
			) : (
				<>
					<LogList events={visible} />
					{log.data.length >= limit && (
						<button type="button" className="button" onClick={() => setLimit((n) => n + LOG_PAGE_SIZE)}>Show older events</button>
					)}
				</>
			)}
		</div>
	)
}
