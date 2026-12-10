import type { AnaNode, AnaSlot, ProjectRow } from "../api"
import { ago, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"

// The states worth a glance, in the order work moves through them; done is not open.
const OPEN_STATES = ["ready", "in-progress", "split", "backlog"] as const
const CLOSED_STATES = new Set(["done"])

export function anaSlotLabel(slot: Pick<AnaSlot, "name" | "kind" | "count">): string {
	const name = slot.name.replace(/\.(json|md)$/, "")
	if (slot.count != null) return `${name} ${slot.count}`
	return name
}

export function anaExtraLabel(node: AnaNode): string {
	return node.kind === "dir" ? `${node.name} ${node.count ?? 0}` : node.name
}

// Agents, issues and runs already have their own columns.
const GLANCE_SKIP = new Set(["agents", "issues", "runs"])

export function anaGlance(project: ProjectRow): string {
	if (!project.present) return "missing"
	const parts = [
		...project.layer.slots.filter((s) => s.present && !GLANCE_SKIP.has(s.id)).map(anaSlotLabel),
		...project.layer.extra.map(anaExtraLabel),
	]
	return parts.join(" · ") || "—"
}

export const STATUS = {
	current: { label: "Current", badge: "badge-finished", hint: "Has every change of the ana protocol" },
	behind: { label: "Behind", badge: "badge-running", hint: "Run update-ana-projects --apply to bring it up to date" },
	missing: { label: "Missing", badge: "badge-failed", hint: "The folder or its .ana/ is gone; prune it from the registry" },
} as const

function isProtocolException(project: ProjectRow): boolean {
	return project.status !== "current" || (project.present && !project.rulesFile)
}

function isAnaException(project: ProjectRow): boolean {
	if (!project.present) return true
	const required = new Set(["settings", "boundaries"])
	return project.layer.slots.some((s) => required.has(s.id) && !s.present)
}

function ValidationBadge({ project }: { project: ProjectRow }) {
	const v = project.validation
	if (!v) return null
	const target = href("projects", project.name, "validate")
	if (v.error) {
		return <a className="badge badge-lost" href={target} title={v.error}>could not check</a>
	}
	const count = v.problems.length
	if (count === 0) return null
	return (
		<a className="badge badge-failed" href={target} title="ana validate problems">
			{count} {count === 1 ? "problem" : "problems"}
		</a>
	)
}

export function Projects() {
	const projects = useData<ProjectRow[]>("/api/projects")
	if (projects.error) return <Problem error={projects.error} />
	if (!projects.data) return <Skeleton rows={8} />
	return <ProjectsList rows={projects.data} />
}

export function ProjectsList({ rows }: { rows: ProjectRow[] }) {
	const protocol = rows[0]?.protocolVersion
	const autopilotOn = rows.filter((p) => p.autopilot.enabled).length
	const showProtocol = rows.some(isProtocolException)
	const showAna = rows.some((p) => isProtocolException(p) || isAnaException(p))

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Projects</h1>
				<span className="muted num">
					{rows.length} in the registry
					{protocol != null ? ` · protocol ${protocol}${!showProtocol ? " (all current)" : ""}` : ""}
					{" · "}autopilot on in {autopilotOn}
				</span>
			</div>
			{rows.length === 0 ? (
				<p className="empty">The registry lists no projects. Run <code>apply-ana-project</code> in a project to add it.</p>
			) : (
				<table className="table">
					<thead>
						<tr>
							<th scope="col">Project</th>
							{showProtocol && <th scope="col">Protocol</th>}
							<th scope="col">Autopilot</th>
							<th scope="col">Agents</th>
							<th scope="col">Open items</th>
							<th scope="col">Problems</th>
							{showAna && <th scope="col">.ana</th>}
							<th scope="col">Last run</th>
						</tr>
					</thead>
					<tbody>
						{rows.map((p) => {
							const status = STATUS[p.status]
							const protocolException = isProtocolException(p)
							const anaException = protocolException || isAnaException(p)
							const open = Object.entries(p.items).filter(([state]) => !CLOSED_STATES.has(state)).reduce((sum, [, n]) => sum + n, 0)
							return (
								<tr key={p.path} className={p.present ? "" : "row-off"}>
									<td className="cell-primary" data-label="Project">
										<a className="strong" href={href("projects", p.name)}>{p.name}</a>
										<div className="muted small mono">{p.path}</div>
									</td>
									{showProtocol && (
										<td data-label="Protocol">
											{protocolException ? (
												<div>
													<span className={`badge ${status.badge}`} title={status.hint}>{status.label}</span>
													<div className="muted small">
														{p.layout}
														{p.present && !p.rulesFile && " · no rules file"}
													</div>
												</div>
											) : (
												<span className="muted">—</span>
											)}
										</td>
									)}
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
												<a href={href("projects", p.name, "agents")}>{p.agents.on} of {p.agents.total} on</a>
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
												{p.forTiago > 0 && <span className="badge badge-failed" title="Ready items assigned to human: a question, an approval or a proposal">{p.forTiago} for you</span>}
												<div className="muted small">
													{OPEN_STATES.filter((s) => p.items[s]).map((s) => `${p.items[s]} ${s}`).join(" · ")}
												</div>
											</div>
										)}
									</td>
									<td data-label="Problems"><ValidationBadge project={p} /></td>
									{showAna && (
										<td data-label=".ana">
											{anaException ? <span className="muted small">{anaGlance(p)}</span> : <span className="muted">—</span>}
										</td>
									)}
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
