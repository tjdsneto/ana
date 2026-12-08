import type { AgentRow } from "../api"
import { ActionBadge, ago, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"

export function Agents() {
	const agents = useData<AgentRow[]>("/api/agents")
	if (agents.error) return <Problem error={agents.error} />
	if (!agents.data) return <Skeleton rows={6} />
	const byProject = new Map<string, AgentRow[]>()
	for (const a of agents.data) byProject.set(a.project, [...(byProject.get(a.project) ?? []), a])

	return (
		<div className="stack">
			<h1>Agents</h1>
			{byProject.size === 0 && (
				<p className="empty">No project has agents yet. An agent is a folder in a project's <code>.ana/agents/</code> holding <code>agent.md</code>; add one with <code>autopilot agent install</code>.</p>
			)}
			{[...byProject].map(([project, rows]) => {
				const on = rows[0]!.projectEnabled
				return (
					<section key={project}>
						<div className="section-head">
							<h2>{project}</h2>
							<span className={`badge ${on ? "badge-finished" : "badge-muted"}`}>{on ? "Autopilot on" : "Autopilot off"}</span>
						</div>
						{!on && <p className="muted small">Scheduled runs are off for this project. Agents still run when started by hand.</p>}
						<table className="table">
							<thead>
								<tr>
									<th scope="col">Agent</th>
									<th scope="col">Runs when</th>
									<th scope="col">Model</th>
									<th scope="col">Last run</th>
									<th scope="col">Last decision</th>
								</tr>
							</thead>
							<tbody>
								{rows.map((a) => (
									<tr key={a.name} className={a.enabled ? "" : "row-off"}>
										<td className="cell-primary" data-label="Agent">
											<span className="strong">{a.name}</span>
											{!a.enabled && <span className="badge badge-muted" title="enabled: false in its agent.md">Off</span>}
											{a.essential && <span className="badge badge-running">Essential</span>}
											{a.problem && <span className="badge badge-failed">Broken: {a.problem}</span>}
											{a.description && <div className="muted small">{a.description}</div>}
											{!a.enabled && <div className="muted small">Off because its <code>agent.md</code> says <code>enabled: false</code>. Delete that line to turn it on.</div>}
										</td>
										<td data-label="Runs when">
											{a.triggerAssigned && !a.triggerState ? (
												<div>
													<div>a ready item is assigned to it{a.takesUnassigned && <span className="muted"> or has no assignee</span>}</div>
													{a.schedule && <div className="muted small">and on its own schedule, <span className="mono">{a.schedule}</span></div>}
												</div>
											) : a.triggerState ? (
												<div>
													<div>
														a {a.triggerState} item is waiting{a.requiresFields && <span className="muted"> with {a.requiresFields}</span>}{a.requiresMissing && <span className="muted"> without {a.requiresMissing}</span>}
													</div>
													<div className="muted small">older routing, read for one release: move it to <code>triggerAssigned: true</code></div>
													{a.schedule && <div className="muted small">retries unchanged items on <span className="mono">{a.schedule}</span></div>}
												</div>
											) : a.schedule ? (
												<div>
													<div className="mono nowrap">{a.schedule}</div>
													{a.requiresState && <div className="muted small">if a {a.requiresState} item is waiting</div>}
												</div>
											) : (
												<span className="muted">only by hand</span>
											)}
										</td>
										<td className="mono nowrap" data-label="Model">{a.model ?? "default"}</td>
										<td data-label="Last run">
											{a.lastRun ? (
												<div>
													<a href={href("runs", a.project, a.lastRun.name)} className="nowrap">{ago(a.lastRun.started)}</a> <OutcomeBadge outcome={a.lastRun.outcome} />
													<div className="muted small">{a.lastRun.trigger === "manual" ? "started by hand" : a.lastRun.trigger}</div>
												</div>
											) : (
												<span className="muted">never</span>
											)}
										</td>
										<td data-label="Last decision">
											{a.lastDecision ? (
												<>
													<ActionBadge action={a.lastDecision.action} /> <span className="muted small">{a.lastDecision.reason}</span>
												</>
											) : (
												<span className="muted">none yet</span>
											)}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</section>
				)
			})}
		</div>
	)
}
