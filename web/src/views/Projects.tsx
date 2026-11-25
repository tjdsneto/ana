import type { ProjectRow } from "../api"
import { ago, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"

// The states worth a glance, in the order work moves through them; done and deferred are not open.
const OPEN_STATES = ["ready", "in-progress", "review", "blocked", "backlog", "proposed"] as const
const CLOSED_STATES = new Set(["done", "deferred"])

const STATUS = {
	current: { label: "Current", badge: "badge-finished", hint: "Has every change of the ana protocol" },
	behind: { label: "Behind", badge: "badge-running", hint: "Run update-ana-projects --apply to bring it up to date" },
	missing: { label: "Missing", badge: "badge-failed", hint: "The folder or its .ana/ is gone; prune it from the registry" },
} as const

export function Projects() {
	const projects = useData<ProjectRow[]>("/api/projects")
	if (projects.error) return <Problem error={projects.error} />
	if (!projects.data) return <Skeleton rows={8} />
	const rows = projects.data
	const protocol = rows[0]?.protocolVersion
	const autopilotOn = rows.filter((p) => p.autopilot.enabled).length

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Projects</h1>
				<span className="muted num">
					{rows.length} in the registry{protocol != null ? ` · protocol ${protocol}` : ""} · autopilot on in {autopilotOn}
				</span>
			</div>
			{rows.length === 0 ? (
				<p className="empty">The registry lists no projects. Run <code>apply-ana-project</code> in a project to add it.</p>
			) : (
				<table className="table">
					<thead>
						<tr>
							<th scope="col">Project</th>
							<th scope="col">Protocol</th>
							<th scope="col">Autopilot</th>
							<th scope="col">Agents</th>
							<th scope="col">Open items</th>
							<th scope="col">Last run</th>
						</tr>
					</thead>
					<tbody>
						{rows.map((p) => {
							const status = STATUS[p.status]
							const open = Object.entries(p.items).filter(([state]) => !CLOSED_STATES.has(state)).reduce((sum, [, n]) => sum + n, 0)
							return (
								<tr key={p.path} className={p.present ? "" : "row-off"}>
									<td className="cell-primary" data-label="Project">
										<span className="strong">{p.name}</span>
										{p.boundaries && <span className="badge badge-muted" title=".ana/boundaries.md, copied into .claude/rules/ana.md">Boundaries</span>}
										<div className="muted small mono">{p.path}</div>
									</td>
									<td data-label="Protocol">
										<div>
											<span className={`badge ${status.badge}`} title={status.hint}>{status.label}</span>
											<div className="muted small">
												{p.layout}
												{p.present && !p.rulesFile && " · no rules file"}
											</div>
										</div>
									</td>
									<td data-label="Autopilot">
										{p.autopilot.enabled ? (
											<div>
												On<div className="muted small">{p.autopilot.maxAgents ?? 1} at a time</div>
											</div>
										) : (
											<span className="muted">Off</span>
										)}
									</td>
									<td className="num" data-label="Agents">
										{p.agents.total === 0 ? (
											<span className="muted">none</span>
										) : (
											<div>
												<a href={href("agents")}>{p.agents.on} of {p.agents.total} on</a>
												{p.agents.broken > 0 && <div className="small badge badge-failed">{p.agents.broken} broken</div>}
											</div>
										)}
									</td>
									<td data-label="Open items">
										{open === 0 ? (
											<span className="muted">none</span>
										) : (
											<div>
												<span className="num">{open}</span>
												<div className="muted small">
													{OPEN_STATES.filter((s) => p.items[s]).map((s) => `${p.items[s]} ${s}`).join(" · ")}
												</div>
											</div>
										)}
									</td>
									<td data-label="Last run">
										{p.lastRun ? (
											<div>
												<a href={href("runs", p.name, p.lastRun.name)} className="nowrap">{ago(p.lastRun.started)}</a> <OutcomeBadge outcome={p.lastRun.outcome} />
												<div className="muted small">{p.lastRun.agent}</div>
											</div>
										) : (
											<span className="muted">never</span>
										)}
									</td>
								</tr>
							)
						})}
					</tbody>
				</table>
			)}
		</div>
	)
}
