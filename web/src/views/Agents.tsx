import type { AgentRow, DriftState, TemplateCopyView, TemplatesResponse, TemplateView } from "../api"
import { ActionBadge, ago, href, hrefQuery, OutcomeBadge, Problem, Skeleton, useData } from "../lib"

export function agentLogHref(project: string, agent: string): string {
	return hrefQuery(["log"], { project, agent })
}

export function agentLogLabel(agent: Pick<AgentRow, "lastDecision">): string {
	return agent.lastDecision?.action === "wait" ? "Why is this waiting?" : "Recent decisions"
}

export function AgentsTable({ project, rows }: { project: string; rows: AgentRow[] }) {
	const on = rows[0]!.projectEnabled
	return (
		<section>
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
								<a className="strong" href={`${href("projects", a.project, "agents", a.name)}?from=agents`}>{a.name}</a>
								{!a.enabled && <span className="badge badge-muted" title="enabled: false in its agent.md">Off</span>}
								{a.essential && <span className="badge badge-running">Essential</span>}
								{a.problem && <span className="badge badge-failed">Broken: {a.problem}</span>}
								{a.description && <div className="muted small">{a.description}</div>}
								{!a.enabled && <div className="muted small">Off because its <code>agent.md</code> says <code>enabled: false</code>. Delete that line to turn it on.</div>}
							</td>
							<td data-label="Runs when">
								{a.triggerAssigned ? (
									<div>
										<div>a ready item is assigned to it{a.takesUnassigned && <span className="muted"> or has no assignee</span>}</div>
										{a.schedule && <div className="muted small">and on its own schedule, <span className="mono">{a.schedule}</span></div>}
									</div>
								) : a.schedule ? (
									<div className="mono nowrap">{a.schedule}</div>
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
								<div>
									<a className="small" href={agentLogHref(a.project, a.name)}>{agentLogLabel(a)}</a>
								</div>
							</td>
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
	if (tab === "templates") return <TemplatesPane />

	const agents = useData<AgentRow[]>("/api/agents")
	if (agents.error) return <Problem error={agents.error} />
	if (!agents.data) return <Skeleton rows={6} />
	const byProject = new Map<string, AgentRow[]>()
	for (const a of agents.data) byProject.set(a.project, [...(byProject.get(a.project) ?? []), a])

	return (
		<div className="stack">
			<AgentsHeader tab="installed" />
			{byProject.size === 0 && (
				<p className="empty">No project has agents yet. An agent is a folder in a project's <code>.ana/agents/</code> holding <code>agent.md</code>; add one with <code>autopilot agent install</code>.</p>
			)}
			{[...byProject].map(([project, rows]) => (
				<AgentsTable key={project} project={project} rows={rows} />
			))}
		</div>
	)
}
