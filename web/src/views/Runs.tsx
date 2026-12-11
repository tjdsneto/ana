import { Fragment, useEffect, useRef, useState } from "react"
import { get, query, type AgentRow, type Outcome, type RunRow } from "../api"
import { duration, href, hrefQuery, OutcomeBadge, Problem, RunCost, Skeleton, tokens, useData, useHashQuery } from "../lib"

const OUTCOMES: Outcome[] = ["running", "finished", "failed", "lost"]
export const RUNS_PAGE_SIZE = 200

export interface RunsFilters {
	project: string
	agent: string
	outcome: string
}

export function parseRunsFilters(search: URLSearchParams): RunsFilters {
	const rawOutcome = search.get("outcome") ?? ""
	return {
		project: search.get("project") ?? "",
		agent: search.get("agent") ?? "",
		outcome: OUTCOMES.includes(rawOutcome as Outcome) ? rawOutcome : "",
	}
}

export function runsHash(filters: RunsFilters): string {
	return hrefQuery(["runs"], {
		project: filters.project || undefined,
		agent: filters.agent || undefined,
		outcome: filters.outcome || undefined,
	})
}

export function shortTrigger(trig: string | null | undefined): string {
	if (!trig || !trig.trim()) return "—"
	const t = trig.trim()
	if (/^manual\b/i.test(t)) return "manual"
	if (/^schedule\b/i.test(t)) return "schedule"
	const retry = /^retry\s+(\d+)\s+of\s+(\d+)\b/i.exec(t)
	if (retry) return `retry ${retry[1]}/${retry[2]}`
	if (/^retry\b/i.test(t)) return "retry"
	if (/^\d+\s+ready\s+items?\b/i.test(t)) return "assigned"
	if (/^question\b/i.test(t)) return "question"
	return t.split(";")[0]?.trim() || t
}

export function dayKey(iso: string | null | undefined): string {
	if (!iso) return "unknown"
	const d = new Date(iso)
	if (Number.isNaN(d.getTime())) return "unknown"
	return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`
}

export function dayLabel(iso: string | null | undefined, now: Date = new Date()): string {
	if (!iso) return "Unknown date"
	const d = new Date(iso)
	if (Number.isNaN(d.getTime())) return "Unknown date"
	const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
	const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
	const target = new Date(d.getFullYear(), d.getMonth(), d.getDate())
	if (target.getTime() === today.getTime()) return "Today"
	if (target.getTime() === yesterday.getTime()) return "Yesterday"
	return d.toLocaleDateString([], {
		weekday: "short",
		month: "short",
		day: "numeric",
		...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}),
	})
}

export function timeOf(iso: string | null | undefined): string {
	if (!iso) return "—"
	const d = new Date(iso)
	if (Number.isNaN(d.getTime())) return "—"
	return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
}

export interface RunDayGroup {
	key: string
	label: string
	runs: RunRow[]
}

export function groupRunsByDay(rows: RunRow[], now: Date = new Date()): RunDayGroup[] {
	const groups: RunDayGroup[] = []
	const byKey = new Map<string, RunDayGroup>()
	for (const r of rows) {
		const key = dayKey(r.started)
		let group = byKey.get(key)
		if (!group) {
			group = { key, label: dayLabel(r.started, now), runs: [] }
			byKey.set(key, group)
			groups.push(group)
		}
		group.runs.push(r)
	}
	return groups
}

export function mergeRunPages(first: RunRow[], older: RunRow[]): RunRow[] {
	const seen = new Set<string>()
	const merged: RunRow[] = []
	for (const r of [...first, ...older]) {
		if (seen.has(r.run_dir)) continue
		seen.add(r.run_dir)
		merged.push(r)
	}
	return merged
}

export interface OlderRunsState {
	key: string
	rows: RunRow[]
}

export function mergeRunsIntoOlder(prev: OlderRunsState, key: string, fresh: RunRow[] | null): OlderRunsState {
	if (!fresh) return prev.key === key ? prev : { key, rows: [] }
	return {
		key,
		rows: prev.key !== key || prev.rows.length === 0 ? fresh : mergeRunPages(fresh, prev.rows),
	}
}

export function visibleRunRows(fresh: RunRow[] | null, older: OlderRunsState, filterKey: string): RunRow[] {
	if (!fresh) return []
	return mergeRunPages(fresh, older.key === filterKey ? older.rows : [])
}

export function RunsTable({ rows, now }: { rows: RunRow[]; now?: Date }) {
	const groups = groupRunsByDay(rows, now)
	return (
		<table className="table">
			<thead>
				<tr>
					<th scope="col">Agent</th>
					<th scope="col">Issue</th>
					<th scope="col">Started</th>
					<th scope="col">Trigger</th>
					<th scope="col">Outcome</th>
					<th scope="col" className="right">Duration</th>
					<th scope="col" className="right">Tokens out</th>
					<th scope="col" className="right">Cost</th>
				</tr>
			</thead>
			{groups.map((g) => (
				<tbody key={g.key}>
					<tr className="table-day">
						<th colSpan={8} scope="colgroup">{g.label}</th>
					</tr>
					{g.runs.map((r) => (
						<tr key={r.run_dir}>
							<td className="cell-primary nowrap" data-label="Agent">
								<a href={href("runs", r.project, r.name)}>
									<span className="muted">{r.project} /</span> {r.agent}
								</a>
							</td>
							<td data-label="Issue">
								{r.items && r.items.length
									? r.items.map((id, i) => (
											<Fragment key={id}>
												{i > 0 && ", "}
												<a className="nowrap" href={href("issues", r.project, id)}>{id}</a>
											</Fragment>
										))
									: <span className="muted">—</span>}
							</td>
							<td className="num nowrap" data-label="Started" title={r.started ? new Date(r.started).toLocaleString() : undefined}>
								{timeOf(r.started)}
							</td>
							<td className="muted nowrap" data-label="Trigger" title={r.trig ?? undefined}>
								{shortTrigger(r.trig)}
							</td>
							<td data-label="Outcome"><OutcomeBadge outcome={r.outcome} /></td>
							<td className="num right nowrap" data-label="Duration">{duration(r.started, r.ended)}</td>
							<td className="num right" data-label="Tokens out">{tokens(r.usage?.outputTokens)}</td>
							<td className="num right" data-label="Cost">
								<RunCost usage={r.usage} engine={r.engine} model={r.model} outcome={r.outcome} focusable />
							</td>
						</tr>
					))}
				</tbody>
			))}
		</table>
	)
}

export function Runs({ pageSize = RUNS_PAGE_SIZE }: { pageSize?: number }) {
	const [search, setHash] = useHashQuery("runs")
	const { project, agent, outcome } = parseRunsFilters(search)
	const filterKey = `${project}\0${agent}\0${outcome}`
	const [older, setOlder] = useState<{ key: string; rows: RunRow[] }>({ key: filterKey, rows: [] })
	const [hasMore, setHasMore] = useState<boolean | null>(null)
	const [loadingOlder, setLoadingOlder] = useState(false)
	const [olderError, setOlderError] = useState<string | null>(null)
	const [seenOptions, setSeenOptions] = useState<{ projects: string[]; agents: { project: string; name: string }[] }>({
		projects: [],
		agents: [],
	})

	const epochRef = useRef(0)

	const agentMeta = useData<AgentRow[]>("/api/agents")
	const runs = useData<RunRow[]>(`/api/runs${query({ project, agent, outcome, limit: String(pageSize) })}`)

	useEffect(() => {
		epochRef.current += 1
		setOlder({ key: filterKey, rows: [] })
		setHasMore(null)
		setLoadingOlder(false)
		setOlderError(null)
	}, [filterKey])

	useEffect(() => {
		if (!runs.data) return
		setOlder((prev) => mergeRunsIntoOlder(prev, filterKey, runs.data))
		setSeenOptions((prev) => {
			const projSet = new Set(prev.projects)
			const agentMap = new Map(prev.agents.map((a) => [`${a.project}\0${a.name}`, a]))
			let changed = false
			for (const r of runs.data!) {
				if (!projSet.has(r.project)) {
					projSet.add(r.project)
					changed = true
				}
				const k = `${r.project}\0${r.agent}`
				if (!agentMap.has(k)) {
					agentMap.set(k, { project: r.project, name: r.agent })
					changed = true
				}
			}
			return changed ? { projects: [...projSet], agents: [...agentMap.values()] } : prev
		})
	}, [runs.data, filterKey])

	if (runs.error) return <Problem error={runs.error} />

	const setFilters = (next: Partial<RunsFilters>): void => {
		const updated: RunsFilters = {
			project: next.project !== undefined ? next.project : project,
			agent: next.agent !== undefined ? next.agent : agent,
			outcome: next.outcome !== undefined ? next.outcome : outcome,
		}
		setHash({
			project: updated.project || undefined,
			agent: updated.agent || undefined,
			outcome: updated.outcome || undefined,
		})
	}

	const rows = visibleRunRows(runs.data, older, filterKey)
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

	const filtered = Boolean(project || agent || outcome)
	const canShowMore = Boolean(runs.data && (hasMore ?? runs.data.length >= pageSize))

	async function loadOlder(): Promise<void> {
		const reqKey = filterKey
		const reqEpoch = epochRef.current
		const reqPath = `/api/runs${query({ project, agent, outcome, limit: String(pageSize), offset: String(rows.length) })}`
		setLoadingOlder(true)
		setOlderError(null)
		try {
			const next = await get<RunRow[]>(reqPath)
			if (epochRef.current !== reqEpoch) return
			setOlder((prev) => mergeRunsIntoOlder(prev, reqKey, next))
			setHasMore(next.length >= pageSize)
		} catch (err) {
			if (epochRef.current !== reqEpoch) return
			setOlderError(err instanceof Error ? err.message : "could not load older runs")
		} finally {
			if (epochRef.current === reqEpoch) setLoadingOlder(false)
		}
	}

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Runs</h1>
				{runs.data && <span className="muted num">{rows.length} shown</span>}
			</div>
			<div className="filters" role="group" aria-label="Filter runs">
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
				<label>
					Outcome
					<select value={outcome} onChange={(e) => setFilters({ outcome: e.target.value })}>
						<option value="">All</option>
						{OUTCOMES.map((o) => <option key={o} value={o}>{o[0]!.toUpperCase() + o.slice(1)}</option>)}
					</select>
				</label>
				{filtered && (
					<button type="button" className="button-quiet" onClick={() => setFilters({ project: "", agent: "", outcome: "" })}>
						Clear filters
					</button>
				)}
			</div>

			{!runs.data ? (
				<Skeleton rows={8} />
			) : rows.length === 0 ? (
				<p className="empty">{filtered ? "No run matches these filters." : "No runs recorded yet. Runs appear here as soon as the daemon launches one."}</p>
			) : (
				<>
					<RunsTable rows={rows} />
					{olderError && <p className="problem">{olderError}</p>}
					{canShowMore && (
						<button type="button" className="button" onClick={() => void loadOlder()} disabled={loadingOlder}>
							{loadingOlder ? "Loading…" : "Show older runs"}
						</button>
					)}
				</>
			)}
		</div>
	)
}
