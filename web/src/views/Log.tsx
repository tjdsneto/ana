import { useState } from "react"
import { query, type LogEvent } from "../api"
import { ActionBadge, clock, cost, costTitle, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"
import type { Outcome } from "../api"

const EVENTS = ["decision", "run.start", "run.end", "intensity"]

function runName(e: LogEvent): string | null {
	const dir = e.data.runDir
	return typeof dir === "string" ? dir.split("/").at(-1) ?? null : null
}

function Describe({ e }: { e: LogEvent }) {
	const d = e.data
	const name = runName(e)
	const link = e.project && name ? <a href={href("runs", e.project, name)}>{e.project} / {e.agent}</a> : <span>{e.project} / {e.agent}</span>
	switch (e.event) {
		case "intensity":
			return <span>Intensity became <strong>{String(d.intensity)}</strong>{d.previous ? <span className="muted"> (was {String(d.previous)})</span> : null}</span>
		case "decision":
			return <span><ActionBadge action={String(d.action)} /> {link} <span className="muted">{String(d.reason ?? "")}</span></span>
		case "run.start":
			return <span>Started {link} <span className="muted">{String(d.trigger ?? "")}</span></span>
		case "run.end": {
			const usage = (e.runUsage ?? d.usage) as { costUsd?: number } | null
			return <span><OutcomeBadge outcome={String(d.outcome) as Outcome} /> {link} <span className="muted num" title={costTitle(usage?.costUsd)}>exit {String(d.exitCode ?? "—")} · {cost(usage?.costUsd)}</span></span>
		}
		default:
			return <span>{e.event}</span>
	}
}

export function Log() {
	const [event, setEvent] = useState("")
	const [project, setProject] = useState("")
	const [limit, setLimit] = useState(200)
	const log = useData<LogEvent[]>(`/api/log${query({ event, project, limit: String(limit) })}`)
	if (log.error) return <Problem error={log.error} />
	const projects = [...new Set((log.data ?? []).map((e) => e.project).filter(Boolean) as string[])].sort()

	return (
		<div className="stack">
			<header className="page-head">
				<h1>Log</h1>
				<p className="muted small">Every dispatch decision, run start and end, and intensity change, newest first. A held agent is logged once when its decision changes, not every minute.</p>
			</header>
			<div className="filters" role="group" aria-label="Filter the log">
				<label>
					Event
					<select value={event} onChange={(e) => setEvent(e.target.value)}>
						<option value="">All</option>
						{EVENTS.map((v) => <option key={v}>{v}</option>)}
					</select>
				</label>
				<label>
					Project
					<select value={project} onChange={(e) => setProject(e.target.value)}>
						<option value="">All</option>
						{(project && !projects.includes(project) ? [project, ...projects] : projects).map((p) => <option key={p}>{p}</option>)}
					</select>
				</label>
			</div>
			{!log.data ? (
				<Skeleton rows={10} />
			) : log.data.length === 0 ? (
				<p className="empty">{event || project ? "No event matches these filters." : "The log is empty. The daemon writes its first line on its next tick."}</p>
			) : (
				<>
					<ol className="log">
						{log.data.map((e) => (
							<li key={e.id}>
								<time className="num muted" dateTime={e.ts}>{clock(e.ts)}</time>
								<Describe e={e} />
							</li>
						))}
					</ol>
					{log.data.length >= limit && (
						<button type="button" className="button" onClick={() => setLimit((n) => n + 200)}>Show older events</button>
					)}
				</>
			)}
		</div>
	)
}
