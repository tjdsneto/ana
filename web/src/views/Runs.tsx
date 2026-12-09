import { useState } from "react"
import { query, type Outcome, type RunRow } from "../api"
import { clock, cost, costTitle, duration, href, OutcomeBadge, Problem, Skeleton, tokens, useData } from "../lib"

const OUTCOMES: Outcome[] = ["running", "finished", "failed", "lost"]

export function Runs() {
	const [project, setProject] = useState("")
	const [agent, setAgent] = useState("")
	const [outcome, setOutcome] = useState("")
	const all = useData<RunRow[]>("/api/runs?limit=500")
	const runs = useData<RunRow[]>(`/api/runs${query({ project, agent, outcome, limit: "500" })}`)
	if (runs.error) return <Problem error={runs.error} />

	const projects = [...new Set((all.data ?? []).map((r) => r.project))].sort()
	const agents = [...new Set((all.data ?? []).filter((r) => !project || r.project === project).map((r) => r.agent))].sort()
	const filtered = Boolean(project || agent || outcome)

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Runs</h1>
				{runs.data && <span className="muted num">{runs.data.length} shown</span>}
			</div>
			<div className="filters" role="group" aria-label="Filter runs">
				<label>
					Project
					<select value={project} onChange={(e) => { setProject(e.target.value); setAgent("") }}>
						<option value="">All</option>
						{projects.map((p) => <option key={p}>{p}</option>)}
					</select>
				</label>
				<label>
					Agent
					<select value={agent} onChange={(e) => setAgent(e.target.value)}>
						<option value="">All</option>
						{agents.map((a) => <option key={a}>{a}</option>)}
					</select>
				</label>
				<label>
					Outcome
					<select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
						<option value="">All</option>
						{OUTCOMES.map((o) => <option key={o} value={o}>{o[0]!.toUpperCase() + o.slice(1)}</option>)}
					</select>
				</label>
				{filtered && (
					<button type="button" className="button-quiet" onClick={() => { setProject(""); setAgent(""); setOutcome("") }}>
						Clear filters
					</button>
				)}
			</div>

			{!runs.data ? (
				<Skeleton rows={8} />
			) : runs.data.length === 0 ? (
				<p className="empty">{filtered ? "No run matches these filters." : "No runs recorded yet. Runs appear here as soon as the daemon launches one."}</p>
			) : (
				<table className="table">
					<thead>
						<tr>
							<th scope="col">Agent</th>
							<th scope="col">Started</th>
							<th scope="col">Trigger</th>
							<th scope="col">Outcome</th>
							<th scope="col" className="right">Duration</th>
							<th scope="col" className="right">Tokens out</th>
							<th scope="col" className="right">Cost</th>
						</tr>
					</thead>
					<tbody>
						{runs.data.map((r) => (
							<tr key={r.run_dir}>
								<td className="cell-primary" data-label="Agent">
									<a href={href("runs", r.project, r.name)}>
										<span className="muted">{r.project} /</span> {r.agent}
									</a>
								</td>
								<td className="num nowrap" data-label="Started">{clock(r.started)}</td>
								<td className="muted" data-label="Trigger">{r.trig ?? "—"}</td>
								<td data-label="Outcome"><OutcomeBadge outcome={r.outcome} /></td>
								<td className="num right nowrap" data-label="Duration">{duration(r.started, r.ended)}</td>
								<td className="num right" data-label="Tokens out">{tokens(r.usage?.outputTokens)}</td>
								<td className="num right" data-label="Cost" title={costTitle(r.usage?.costUsd)}>{cost(r.usage?.costUsd)}</td>
							</tr>
						))}
					</tbody>
				</table>
			)}
		</div>
	)
}
