import { useState } from "react"
import { post, type AgentRow, type DriftState, type TemplateCopyView, type TemplatesResponse, type TemplateView } from "../api"
import { ActionBadge, ago, href, hrefQuery, OutcomeBadge, Problem, Skeleton, useData, useHashQuery } from "../lib"

export function agentLogHref(project: string, agent: string): string {
	return hrefQuery(["log"], { project, agent })
}

export function agentLogLabel(agent: Pick<AgentRow, "lastDecision">): string {
	return agent.lastDecision?.action === "wait" ? "Why is this waiting?" : "Recent decisions"
}

function EnabledSwitch({ project, agent, enabled, refresh }: {
	project: string
	agent?: string
	enabled: boolean
	refresh: () => void
}) {
	const [saving, setSaving] = useState(false)
	const [error, setError] = useState("")
	const label = agent ? `${agent} in ${project}` : `${project} autopilot`

	async function toggle() {
		setSaving(true)
		setError("")
		const value = String(!enabled)
		try {
			if (agent) {
				await post("/api/levers/agent.set", { project, agent, key: "enabled", value })
			} else {
				await post("/api/levers/project.set", { project, key: "autopilot.enabled", value })
			}
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err))
		} finally {
			refresh()
			setSaving(false)
		}
	}

	return (
		<div>
			<label className="agent-switch">
				<input type="checkbox" role="switch" aria-label={label} checked={enabled} disabled={saving} onChange={() => void toggle()} />
				<span>{!agent && "Autopilot "}{saving ? "Saving…" : enabled ? "On" : "Off"}</span>
			</label>
			{error && <div className="small" role="alert">{error}</div>}
		</div>
	)
}

export function AgentsTable({ project, rows, refresh }: {
	project: string
	rows: AgentRow[]
	refresh: () => void
}) {
	const [first] = rows
	if (!first) return null
	return (
		<section>
			<div className="section-head">
				<h2>{project}</h2>
				<span className="muted small">Up to {first.projectMaxAgents} at a time</span>
				<EnabledSwitch project={project} enabled={first.projectEnabled} refresh={refresh} />
			</div>
			{!first.projectEnabled && <p className="muted small">Scheduled runs are off for this project. Agents still run when started by hand.</p>}
			<table className="table">
				<thead>
					<tr>
						<th scope="col">Agent</th>
						<th scope="col">Runs when</th>
						<th scope="col">Engine</th>
						<th scope="col">Last fired</th>
						<th scope="col">Next due</th>
						<th scope="col">Last decision</th>
						<th scope="col">Failures</th>
					</tr>
				</thead>
				<tbody>
					{rows.map((a) => (
						<tr key={a.name} className={a.enabled ? "" : "row-off"}>
							<td className="cell-primary" data-label="Agent">
								<a className="strong" href={`${href("projects", a.project, "agents", a.name)}?from=agents`}>{a.name}</a>
								{a.essential && <span className="badge badge-running">Essential</span>}
								{a.problem && <span className="badge badge-failed">Broken: {a.problem}</span>}
								{a.description && <div className="muted small">{a.description}</div>}
								<EnabledSwitch project={project} agent={a.name} enabled={a.enabled} refresh={refresh} />
							</td>
							<td data-label="Runs when">
								{a.triggerAssigned && <div>When a ready item is assigned to it{a.takesUnassigned && " or has no assignee"}</div>}
								{a.schedule && <div title={a.schedule}>{a.scheduleLabel ?? "Scheduled"}</div>}
								{!a.triggerAssigned && !a.schedule && <span className="muted">Only by hand</span>}
							</td>
							<td data-label="Engine">
								<div className="mono">{a.engine}{a.model && `/${a.model}`}</div>
								{a.fallbacks.length > 0 && <div className="muted small">Fallbacks: {a.fallbacks.join(" → ")}</div>}
							</td>
							<td data-label="Last fired">
								<div className="nowrap" title={a.lastFired ?? undefined}>{ago(a.lastFired)}</div>
								{a.lastRun && (
									<a className="small" href={href("runs", a.project, a.lastRun.name)}>
										Latest run {ago(a.lastRun.started)} <OutcomeBadge outcome={a.lastRun.outcome} />
									</a>
								)}
							</td>
							<td data-label="Next due">
								{a.nextDue ? <time dateTime={a.nextDue}>{a.nextDue.replace("T", " ")}</time> : "—"}
							</td>
							<td data-label="Last decision">
								{a.lastDecision ? (
									<>
										<ActionBadge action={a.lastDecision.action} /> <span className="muted small">{a.lastDecision.reason}</span>
									</>
								) : (
									<span className="muted">none yet</span>
								)}
								<div>
									<a className="small" href={agentLogHref(a.project, a.name)}>{agentLogLabel(a)}</a>
								</div>
							</td>
							<td className="num" data-label="Failures">{a.failureCount}</td>
						</tr>
					))}
				</tbody>
			</table>
		</section>
	)
}

const DRIFT_BADGE: Record<DriftState, { label: string; cls: string; hint: string }> = {
	current: { label: "Current", cls: "badge-finished", hint: "Matches the current template with no local edits" },
	behind: { label: "Behind", cls: "badge-running", hint: "Template has changed since this copy was taken; no local edits" },
	local: { label: "Changed locally", cls: "badge-muted", hint: "Matches the current template baseline, with project edits" },
	both: { label: "Behind + local", cls: "badge-lost", hint: "Both the template and the project copy changed since the copy was taken" },
	unknown: { label: "Unknown", cls: "badge-failed", hint: "Could not resolve the original template baseline" },
}

export function DriftBadge({ state }: { state: DriftState }) {
	const cfg = DRIFT_BADGE[state]
	return <span className={`badge ${cfg.cls}`} title={cfg.hint}>{cfg.label}</span>
}

function diffStats(diff: string): string {
	let add = 0
	let del = 0
	for (const line of diff.split("\n")) {
		if (line.startsWith("+") && !line.startsWith("+++")) add++
		else if (line.startsWith("-") && !line.startsWith("---")) del++
	}
	return `+${add} -${del}`
}

export function DiffBlock({ diff }: { diff: string }) {
	const lines = diff.endsWith("\n") ? diff.slice(0, -1).split("\n") : diff.split("\n")
	return (
		<pre className="diff">
			{lines.map((line, i) => {
				const cls = line.startsWith("+") && !line.startsWith("+++")
					? "diff-line diff-add"
					: line.startsWith("-") && !line.startsWith("---")
						? "diff-line diff-del"
						: line.startsWith("@@")
							? "diff-line diff-hunk"
							: "diff-line"
				return (
					<span key={i} className={cls}>
						{line}
						{"\n"}
					</span>
				)
			})}
		</pre>
	)
}

function AgentsHeader({ tab }: { tab: "installed" | "templates" }) {
	return (
		<div className="section-head">
			<h1>Agents</h1>
			<nav className="subtabs" aria-label="Agents views">
				<a href={href("agents")} className="tab" aria-current={tab === "installed" ? "page" : undefined}>Installed</a>
				<a href={href("agents", "templates")} className="tab" aria-current={tab === "templates" ? "page" : undefined}>Templates</a>
			</nav>
		</div>
	)
}

function CopyChanges({ copy }: { copy: TemplateCopyView }) {
	if (copy.state === "unknown" && copy.error) {
		return <span className="muted small">{copy.error}</span>
	}
	if (copy.state === "current") {
		return <span className="muted small">Up to date</span>
	}
	if (!copy.templateDiff && !copy.localDiff) {
		return <span className="muted small">Changed locally</span>
	}
	return (
		<div className="stack-tight">
			{copy.templateDiff && (
				<details className="diff-details">
					<summary className="summary-row">
						<span className="summary-main">Template changes</span>
						<span className="summary-meta num mono">{diffStats(copy.templateDiff)}</span>
					</summary>
					<DiffBlock diff={copy.templateDiff} />
				</details>
			)}
			{copy.localDiff && (
				<details className="diff-details">
					<summary className="summary-row">
						<span className="summary-main">Project edits</span>
						<span className="summary-meta num mono">{diffStats(copy.localDiff)}</span>
					</summary>
					<DiffBlock diff={copy.localDiff} />
				</details>
			)}
		</div>
	)
}

function templateSummary(copies: TemplateCopyView[]): string {
	if (copies.length === 0) return "no copies"
	const counts: Partial<Record<DriftState, number>> = {}
	for (const c of copies) counts[c.state] = (counts[c.state] ?? 0) + 1
	const parts: string[] = [`${copies.length} ${copies.length === 1 ? "copy" : "copies"}`]
	const ordered: [DriftState, string][] = [
		["behind", "behind"],
		["both", "behind + local"],
		["local", "local"],
		["current", "current"],
		["unknown", "unknown"],
	]
	for (const [state, label] of ordered) {
		if (counts[state]) parts.push(`${counts[state]} ${label}`)
	}
	return parts.join(" · ")
}

function TemplateSection({ tpl }: { tpl: TemplateView }) {
	return (
		<section className="stack-tight">
			<div className="section-head">
				<div>
					<h2>
						{tpl.name}
						{tpl.missing && <span className="badge badge-failed">Missing template</span>}
					</h2>
					{tpl.description && <p className="muted small template-desc">{tpl.description}</p>}
				</div>
				<span className="muted small num nowrap">{templateSummary(tpl.copies)}</span>
			</div>
			{!tpl.missing && (
				<details>
					<summary className="summary-row">
						<span className="summary-main">Template text (<code>agent.md</code>)</span>
						<span className="summary-meta mono">{tpl.sha256.slice(0, 10)}</span>
					</summary>
					<pre className="code">{tpl.text}</pre>
				</details>
			)}
			{tpl.copies.length === 0 ? (
				<p className="empty">No project uses this template yet.</p>
			) : (
				<table className="table">
					<thead>
						<tr>
							<th scope="col">Project</th>
							<th scope="col">Copied</th>
							<th scope="col">Drift</th>
							<th scope="col">Changes</th>
						</tr>
					</thead>
					<tbody>
						{tpl.copies.map((c) => (
							<tr key={`${c.project}/${c.agent}`}>
								<td className="cell-primary" data-label="Project">
									<a className="strong" href={`${href("projects", c.project, "agents", c.agent)}?from=agents`}>
										{c.project}
									</a>
									{c.agent !== tpl.name && <span className="muted"> / {c.agent}</span>}
								</td>
								<td className="num" data-label="Copied">
									<div>{c.copied ?? "—"}</div>
									{c.original && c.original !== "the current template" && (
										<div className="muted small mono">{c.original}</div>
									)}
								</td>
								<td data-label="Drift">
									<DriftBadge state={c.state} />
								</td>
								<td className="cell-block" data-label="Changes">
									<CopyChanges copy={c} />
								</td>
							</tr>
						))}
					</tbody>
				</table>
			)}
		</section>
	)
}

export function TemplatesView({ data }: { data: TemplatesResponse }) {
	const totalCopies = data.templates.reduce((sum, t) => sum + t.copies.length, 0)
	const behindCount = data.templates.reduce(
		(sum, t) => sum + t.copies.filter((c) => c.state === "behind" || c.state === "both").length,
		0,
	)

	return (
		<div className="stack">
			<AgentsHeader tab="templates" />
			<p className="pane-blurb">
				Read-only view of <code>agent-layer/templates/agents/</code> and every project copy tracked by <code>template.json</code>.
				{" "}
				<span className="num">
					{data.templates.length} {data.templates.length === 1 ? "template" : "templates"} · {totalCopies} {totalCopies === 1 ? "copy" : "copies"}
					{behindCount > 0 ? ` · ${behindCount} behind` : ""}
					{data.checkedAt ? ` · checked ${ago(data.checkedAt)}` : ""}
				</span>
			</p>
			{data.projectErrors.length > 0 && (
				<div className="problem" role="alert">
					<strong>Drift check failed for:</strong>{" "}
					{data.projectErrors.map((e) => `${e.project} (${e.error})`).join("; ")}
				</div>
			)}
			{data.templates.length === 0 ? (
				<p className="empty">No agent templates found under <code>agent-layer/templates/agents/</code>.</p>
			) : (
				data.templates.map((tpl) => <TemplateSection key={tpl.name} tpl={tpl} />)
			)}
			{data.untracked.length > 0 && (
				<section className="stack-tight">
					<div className="section-head">
						<h2>Without <code>template.json</code></h2>
						<span className="muted small num">{data.untracked.length}</span>
					</div>
					<p className="pane-blurb">
						These installed agents have no <code>template.json</code>, so no baseline is guessed.
					</p>
					<ul className="list">
						{data.untracked.map((u) => (
							<li key={`${u.project}/${u.agent}`}>
								<a className="row-link" href={`${href("projects", u.project, "agents", u.agent)}?from=agents`}>
									<span className="row-main">
										<span className="row-title">{u.project} / {u.agent}</span>
										<span className="row-sub">{u.reason}</span>
									</span>
								</a>
							</li>
						))}
					</ul>
				</section>
			)}
		</div>
	)
}

function TemplatesPane() {
	const res = useData<TemplatesResponse>("/api/templates")
	if (res.error) return <Problem error={res.error} />
	if (!res.data) return <Skeleton rows={6} />
	return <TemplatesView data={res.data} />
}

export function Agents({ tab = "installed" }: { tab?: "installed" | "templates" }) {
	return tab === "templates" ? <TemplatesPane /> : <InstalledAgents />
}

function InstalledAgents() {
	const [filter, setFilter] = useHashQuery("agents")
	const [revision, setRevision] = useState(0)
	const agents = useData<AgentRow[]>("/api/agents", revision)
	if (agents.error) return <Problem error={agents.error} />
	if (!agents.data) return <Skeleton rows={6} />
	const byProject = new Map<string, AgentRow[]>()
	for (const a of agents.data) byProject.set(a.project, [...(byProject.get(a.project) ?? []), a])

	const selected = filter.get("project") ?? ""
	const projects = [...byProject].filter(([project]) => !selected || project === selected)
	return (
		<div className="stack">
			<AgentsHeader tab="installed" />
			{byProject.size > 0 && (
				<label className="agent-project-filter">
					Project
					<select value={selected} onChange={(event) => setFilter({ project: event.target.value })}>
						<option value="">All projects</option>
						{selected && !byProject.has(selected) && <option value={selected}>{selected}</option>}
						{[...byProject.keys()].map((project) => <option key={project}>{project}</option>)}
					</select>
				</label>
			)}
			{selected && projects.length === 0 && <p className="empty">No agents for {selected}.</p>}
			{byProject.size === 0 && (
				<p className="empty">No project has agents yet. An agent is a folder in a project's <code>.ana/agents/</code> holding <code>agent.md</code>; add one with <code>autopilot agent install</code>.</p>
			)}
			{projects.map(([project, rows]) => (
				<AgentsTable key={project} project={project} rows={rows} refresh={() => setRevision((value) => value + 1)} />
			))}
		</div>
	)
}
