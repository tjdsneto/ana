import type { ProjectDetail } from "../api"
import { ago, href, Markdown, Problem, Skeleton, useData } from "../lib"
import { RunList } from "./Now"
import { STATUS } from "./Projects"

// Items no one is working on yet; listed folded, below the ones in motion.
const WAITING = new Set(["backlog", "proposed"])

function ItemList({ items }: { items: ProjectDetail["openItems"] }) {
	return (
		<ul className="list">
			{items.map((item) => (
				<li key={item.file} className="row-static">
					<span className="row-main">
						<span className="row-title row-title-wrap">{item.title}</span>
						<span className="row-sub mono">{item.file}</span>
					</span>
					<span className="row-side">
						<span className={`badge ${item.state === "ready" ? "badge-running" : item.state === "blocked" ? "badge-failed" : "badge-muted"}`}>{item.state}</span>
						{item.priority && <span className="muted small num">P{item.priority}</span>}
					</span>
				</li>
			))}
		</ul>
	)
}

export function Project({ name }: { name: string }) {
	const project = useData<ProjectDetail>(`/api/projects/${encodeURIComponent(name)}`)
	if (project.error) return <Problem error={project.error} />
	if (!project.data) return <Skeleton rows={8} />
	const p = project.data
	const status = STATUS[p.status]
	const learnings = p.learnings?.trim() ?? ""
	const active = p.openItems.filter((i) => !WAITING.has(i.state))
	const waiting = p.openItems.filter((i) => WAITING.has(i.state))

	return (
		<article className="stack">
			<nav className="crumbs" aria-label="Breadcrumb">
				<a href={href("projects")}>Projects</a> <span aria-hidden="true">/</span> <span>{p.name}</span>
			</nav>
			<header className="run-head">
				<div>
					<h1>{p.name}</h1>
					<p className="muted">
						<span className="mono">{p.path}</span> · {p.layout}
					</p>
				</div>
				<span className={`badge ${status.badge}`} title={status.hint}>{status.label}</span>
			</header>

			<dl className="facts">
				<div><dt>Autopilot</dt><dd>{p.autopilot.enabled ? `On, ${p.autopilot.maxAgents ?? 1} at a time` : "Off"}</dd></div>
				<div><dt>Agents</dt><dd className="num">{p.agents.total ? `${p.agents.on} of ${p.agents.total} on` : "none"}</dd></div>
				<div><dt>Open items</dt><dd className="num">{p.openItems.length || "none"}</dd></div>
				<div><dt>Last run</dt><dd>{p.lastRun ? <a href={href("runs", p.name, p.lastRun.name)}>{ago(p.lastRun.started)}, {p.lastRun.agent}</a> : "never"}</dd></div>
			</dl>

			<section>
				<h2>Open items</h2>
				{p.openItems.length === 0 ? (
					<p className="empty">Nothing open. Items live in <code>.ana/issues/</code>.</p>
				) : (
					<>
						{active.length === 0 ? (
							<p className="empty">Nothing ready, in progress, in review or blocked.</p>
						) : (
							<ItemList items={active} />
						)}
						{waiting.length > 0 && (
							<details>
								<summary>{waiting.length} in backlog or proposed</summary>
								<ItemList items={waiting} />
							</details>
						)}
					</>
				)}
			</section>

			<section>
				<div className="section-head">
					<h2>Agents</h2>
					{p.agentList.length > 0 && <a href={href("agents")}>All agents</a>}
				</div>
				{p.agentList.length === 0 ? (
					<p className="empty">No agents. An agent is a folder in <code>.ana/agents/</code> holding <code>agent.md</code>.</p>
				) : (
					<ul className="list">
						{p.agentList.map((a) => (
							<li key={a.name} className="row-static">
								<span className="row-main">
									<span className="row-title">{a.name}</span>
									{a.description && <span className="row-sub">{a.description}</span>}
								</span>
								<span className="row-side">
									{a.problem ? <span className="badge badge-failed">Broken</span> : a.enabled ? <span className="badge badge-finished">On</span> : <span className="badge badge-muted">Off</span>}
								</span>
							</li>
						))}
					</ul>
				)}
			</section>

			<section>
				<h2>Recent runs</h2>
				{p.recentRuns.length === 0 ? <p className="empty">No runs yet.</p> : <RunList runs={p.recentRuns} />}
			</section>

			<section>
				<h2>Boundaries</h2>
				{p.boundaries?.hasRules ? (
					<details open={p.boundaries.text.length < 1500}>
						<summary>.ana/boundaries.md</summary>
						<Markdown text={p.boundaries.text} />
					</details>
				) : (
					<p className="empty">
						No rules yet. Write them in <code>.ana/boundaries.md</code>: what no session or agent working here may do. Every Claude session in the project loads them, through <code>.claude/rules/ana.md</code>.
					</p>
				)}
			</section>

			<section>
				<h2>Mistakes</h2>
				{p.mistakes.length === 0 ? (
					<p className="empty">None recorded for this project. Sessions record recurring mistakes in <code>.ana/mistakes.json</code>.</p>
				) : (
					<details open={p.mistakes.length <= 5}>
						<summary>.ana/mistakes.json · {p.mistakes.length}</summary>
						<ul className="list">
							{p.mistakes.map((m) => (
								<li key={m.slug || m.text} className="row-static">
									<span className="row-main">
										<span>{m.text}</span>
										{m.lastSeen && <span className="row-sub">last seen {m.lastSeen}</span>}
									</span>
									<span className="row-side num muted">×{m.count}</span>
								</li>
							))}
						</ul>
					</details>
				)}
			</section>

			<section>
				<h2>Learnings</h2>
				{learnings && learnings.split("\n").filter((l) => l.trim() && !l.startsWith("#")).length > 1 ? (
					<details open={learnings.length < 1500}>
						<summary>.ana/learnings.md</summary>
						<Markdown text={learnings} />
					</details>
				) : (
					<p className="empty">None yet. Sessions add what they learn the hard way to <code>.ana/learnings.md</code>.</p>
				)}
			</section>
		</article>
	)
}
