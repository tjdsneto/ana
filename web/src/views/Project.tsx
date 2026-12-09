import { useMemo, useState } from "react"
import type { AgentDetail, AnaSlot, IssueDetail, ProjectDetail, ValidationProblem } from "../api"
import { ago, clock, href, Markdown, Problem, Skeleton, useData } from "../lib"
import { RunList } from "./Now"
import { STATUS, anaExtraLabel } from "./Projects"

const DEFAULT_SECTION = "issues"

const SECTION_LABEL: Record<string, string> = {
	settings: "Settings",
	memory: "Memory",
	mistakes: "Mistakes",
	learnings: "Learnings",
	boundaries: "Boundaries",
	issues: "Issues",
	notes: "Daily notes",
	agents: "Agents",
	runs: "Runs",
	validate: "Validation",
	also: "Also",
}

function formatBytes(bytes: number): string {
	if (bytes < 1024) return `${bytes} B`
	if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10_240 ? 1 : 0)} KB`
	return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

// Rough English tokenizer stand-in: ~4 characters per token.
function formatTokens(bytes: number): string {
	const tokens = Math.max(1, Math.round(bytes / 4))
	if (tokens < 1000) return `~${tokens} tokens`
	if (tokens < 10_000) return `~${(tokens / 1000).toFixed(1)}k tokens`
	return `~${Math.round(tokens / 1000)}k tokens`
}

function sizeLabel(bytes: number): string {
	return `${formatBytes(bytes)} · ${formatTokens(bytes)}`
}

function noteDateLabel(name: string): string {
	const match = name.match(/^(\d{4}-\d{2}-\d{2})/)
	const day = match?.[1]
	if (!day) return name
	const date = new Date(`${day}T12:00:00`)
	if (Number.isNaN(date.getTime())) return day
	return date.toLocaleDateString(undefined, { weekday: "short", year: "numeric", month: "short", day: "numeric" })
}

// Whose turn the item is shows on its badge: a ready item assigned to human waits on Tiago, and a closed one
// says how it closed when that was not as completed.
function stateBadge(meta: Record<string, string>): string {
	const state = meta.state ?? ""
	if (state === "ready" && meta.assignee === "human") return "badge-failed"
	if (state === "ready" || state === "in-progress") return "badge-running"
	if (state === "done") return "badge-finished"
	return "badge-muted"
}

function stateLabel(meta: Record<string, string>): string {
	const state = meta.state ?? "unknown"
	if (state === "ready" && meta.assignee === "human") return "for you"
	if (state === "ready" && meta.assignee) return `ready · ${meta.assignee}`
	if (state === "in-progress" && meta.assignee) return `in progress · ${meta.assignee}`
	if (state === "done" && meta.closedAs && meta.closedAs !== "completed") return `done · ${meta.closedAs}`
	return state
}

function IssuesPane({ project, name, focusId }: { project: ProjectDetail; name: string; focusId?: string }) {
	const [state, setState] = useState("open")
	const [assignee, setAssignee] = useState("")
	const [severity, setSeverity] = useState("")
	const [q, setQ] = useState("")

	const states = useMemo(() => [...new Set(project.issues.map((i) => i.meta.state).filter(Boolean))].sort(), [project.issues])
	const assignees = useMemo(() => [...new Set(project.issues.map((i) => i.meta.assignee).filter(Boolean))].sort(), [project.issues])
	const severities = useMemo(() => [...new Set(project.issues.map((i) => i.meta.severity).filter(Boolean))].sort(), [project.issues])

	const filtered = useMemo(() => {
		const needle = q.trim().toLowerCase()
		return project.issues.filter((item) => {
			if (state === "open" && item.closed) return false
			if (state && state !== "open" && (item.meta.state ?? "") !== state) return false
			if (assignee && (item.meta.assignee ?? "") !== assignee) return false
			if (severity && (item.meta.severity ?? "") !== severity) return false
			if (!needle) return true
			const title = (item.meta.title ?? "").toLowerCase()
			return item.id.includes(needle) || title.includes(needle) || item.file.toLowerCase().includes(needle)
		})
	}, [project.issues, state, assignee, severity, q])

	if (focusId) {
		return <IssuePane name={name} issueId={focusId} />
	}

	return (
		<div className="stack">
			<div className="filters">
				<label>
					<span className="muted small">State</span>
					<select value={state} onChange={(e) => setState(e.target.value)}>
						<option value="open">Open</option>
						<option value="">All</option>
						{states.map((s) => <option key={s} value={s}>{s}</option>)}
					</select>
				</label>
				<label>
					<span className="muted small">Assignee</span>
					<select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
						<option value="">All</option>
						{assignees.map((s) => <option key={s} value={s}>{s}</option>)}
					</select>
				</label>
				<label>
					<span className="muted small">Severity</span>
					<select value={severity} onChange={(e) => setSeverity(e.target.value)}>
						<option value="">All</option>
						{severities.map((s) => <option key={s} value={s}>{s}</option>)}
					</select>
				</label>
				<label className="filter-search">
					<span className="muted small">Search</span>
					<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="id or title" />
				</label>
			</div>
			{filtered.length === 0 ? (
				<p className="empty">No issues match. Items live in <code>.ana/issues/</code>.</p>
			) : (
				<ul className="list">
					{filtered.map((item) => (
						<li key={item.file}>
							<a className="row-link" href={href("projects", name, "issues", item.id)}>
								<span className="row-main">
									<span className="row-title row-title-wrap">
										<span className="mono muted">{item.id}</span> {item.meta.title ?? item.file}
									</span>
									<span className="row-sub mono">{item.file}</span>
								</span>
								<span className="row-side">
									<span className={`badge ${stateBadge(item.meta)}`}>{stateLabel(item.meta)}</span>
									{item.meta.priority && <span className="muted small num">P{item.meta.priority}</span>}
								</span>
							</a>
						</li>
					))}
				</ul>
			)}
			<p className="muted small">{filtered.length} shown · {project.openItems.length} open · {project.issues.length} total</p>
		</div>
	)
}

function IssuePane({ name, issueId }: { name: string; issueId: string }) {
	const issue = useData<IssueDetail>(`/api/projects/${encodeURIComponent(name)}/issues/${encodeURIComponent(issueId)}`)
	if (issue.error) return <Problem error={issue.error} />
	if (!issue.data) return <Skeleton rows={6} />
	const item = issue.data
	const props = Object.entries(item.meta).filter(([k]) => k !== "title")

	return (
		<article className="stack">
			<nav className="crumbs" aria-label="Issue">
				<a href={href("projects", name, "issues")}>Issues</a> <span aria-hidden="true">/</span>{" "}
				<span className="mono">{item.id}</span>
			</nav>
			<header className="run-head">
				<div>
					<h2>{item.meta.title ?? item.file}</h2>
					<p className="muted mono">{item.file}{item.closed ? " · closed" : ""}</p>
				</div>
				{item.meta.state && <span className={`badge ${stateBadge(item.meta)}`}>{stateLabel(item.meta)}</span>}
			</header>
			{props.length > 0 && (
				<dl className="facts facts-wide">
					{props.map(([key, value]) => (
						<div key={key}>
							<dt>{key}</dt>
							<dd className={key === "id" || key === "branch" || key === "worktree" ? "mono" : undefined}>{value}</dd>
						</div>
					))}
				</dl>
			)}
			<section>
				<h3>Body</h3>
				{item.body.trim() ? <Markdown text={item.body} /> : <p className="empty">No body.</p>}
			</section>
		</article>
	)
}

function fieldValue(value: unknown): string {
	if (value == null) return ""
	if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value)
	return JSON.stringify(value)
}

function SettingsPane({ project }: { project: ProjectDetail }) {
	if (project.settingsFile == null) {
		return <p className="empty">No settings file. The switches live in <code>.ana/settings.json</code>.</p>
	}
	if (!project.settingsFile.ok) {
		return (
			<>
				<p className="empty">This file is not valid JSON, so it is shown as written.</p>
				<pre className="code">{project.settingsFile.raw}</pre>
			</>
		)
	}
	const json = project.settingsFile.json
	const root = json && typeof json === "object" && !Array.isArray(json) ? json as Record<string, unknown> : null
	if (!root) {
		return <pre className="code">{JSON.stringify(json, null, 2)}</pre>
	}
	const autopilot = root.autopilot && typeof root.autopilot === "object" && !Array.isArray(root.autopilot)
		? root.autopilot as Record<string, unknown>
		: null
	const visual = root.visualBugFinder && typeof root.visualBugFinder === "object" && !Array.isArray(root.visualBugFinder)
		? root.visualBugFinder as Record<string, unknown>
		: null
	const known = new Set(["version", "autopilot", "shipMode", "reviewMode", "visualBugFinder"])
	const extras = Object.entries(root).filter(([key]) => !known.has(key))

	return (
		<form className="settings-form" onSubmit={(e) => e.preventDefault()}>
			<p className="muted small">Read-only mirror of <code>.ana/settings.json</code>.</p>
			<label>
				<span>Version</span>
				<input readOnly value={fieldValue(root.version)} />
			</label>
			<label className="settings-check">
				<input type="checkbox" checked={autopilot?.enabled === true} disabled readOnly />
				<span>Autopilot enabled</span>
			</label>
			<label>
				<span>Max agents</span>
				<input readOnly value={fieldValue(autopilot?.maxAgents ?? "")} />
			</label>
			<label>
				<span>Engines</span>
				<input readOnly value={Array.isArray(autopilot?.engines) ? autopilot.engines.map(String).join(", ") : fieldValue(autopilot?.engines ?? "")} />
			</label>
			<label>
				<span>Ship mode</span>
				<input readOnly value={fieldValue(root.shipMode ?? "")} placeholder="human (default)" />
			</label>
			<label>
				<span>Review mode</span>
				<input readOnly value={fieldValue(root.reviewMode ?? "")} placeholder="issue (default)" />
			</label>
			<label>
				<span>Visual bug finder promotion</span>
				<input readOnly value={fieldValue(visual?.promotion ?? "")} placeholder="inbox-all (default)" />
			</label>
			{extras.map(([key, value]) => (
				<label key={key}>
					<span>{key}</span>
					{typeof value === "object" ? (
						<textarea readOnly rows={4} value={JSON.stringify(value, null, 2)} />
					) : (
						<input readOnly value={fieldValue(value)} />
					)}
				</label>
			))}
		</form>
	)
}

function AgentsPane({ project, name, focusId }: { project: ProjectDetail; name: string; focusId?: string }) {
	if (focusId) return <AgentPane name={name} agentName={focusId} />
	if (project.agentList.length === 0) {
		return <p className="empty">No agents. An agent is a folder in <code>.ana/agents/</code> holding <code>agent.md</code>.</p>
	}
	return (
		<>
			<div className="section-head">
				<h2>Agents</h2>
				<a href={href("agents")}>All agents</a>
			</div>
			<p className="pane-blurb">
				Each agent is a standing role under <code>.ana/agents/&lt;name&gt;/</code>: its prompt in <code>agent.md</code>, plus whatever that role keeps beside it (review notes, weekly plans, <code>template.json</code>). Scratch for a run lives under <code>.ana/tmp/&lt;name&gt;/</code>, not in the agent folder.
			</p>
			<ul className="list">
				{project.agentList.map((a) => (
					<li key={a.name}>
						<a className="row-link" href={href("projects", name, "agents", a.name)}>
							<span className="row-main">
								<span className="row-title">{a.name}</span>
								{a.description && <span className="row-sub">{a.description}</span>}
							</span>
							<span className="row-side">
								{a.problem ? <span className="badge badge-failed">Broken</span> : a.enabled ? <span className="badge badge-finished">On</span> : <span className="badge badge-muted">Off</span>}
							</span>
						</a>
					</li>
				))}
			</ul>
		</>
	)
}

function AgentPane({ name, agentName }: { name: string; agentName: string }) {
	const agent = useData<AgentDetail>(`/api/projects/${encodeURIComponent(name)}/agents/${encodeURIComponent(agentName)}`)
	if (agent.error) return <Problem error={agent.error} />
	if (!agent.data) return <Skeleton rows={6} />
	const a = agent.data
	const props = Object.entries(a.meta).filter(([k]) => k !== "name" && k !== "description")
	const files = a.files.filter((f) => f.kind === "file")
	const dirs = a.files.filter((f) => f.kind === "dir")

	return (
		<article className="stack">
			<nav className="crumbs" aria-label="Agent">
				<a href={href("projects", name, "agents")}>Agents</a> <span aria-hidden="true">/</span> <span>{a.name}</span>
			</nav>
			<header className="run-head">
				<div>
					<h2>{a.name}</h2>
					<p className="muted">{a.meta.description || "No description in frontmatter."}</p>
				</div>
				{a.problem ? <span className="badge badge-failed">Broken</span> : a.enabled ? <span className="badge badge-finished">On</span> : <span className="badge badge-muted">Off</span>}
			</header>
			{a.problem && <p className="empty">Problem: {a.problem}</p>}
			{props.length > 0 && (
				<dl className="facts facts-wide">
					{props.map(([key, value]) => (
						<div key={key}>
							<dt>{key}</dt>
							<dd className="mono">{value}</dd>
						</div>
					))}
				</dl>
			)}
			<section>
				<h3>Prompt</h3>
				{a.body.trim() ? <Markdown text={a.body} /> : <p className="empty">Empty prompt.</p>}
			</section>
			<section>
				<h3>In this folder</h3>
				{a.files.length === 0 ? (
					<p className="empty">Only <code>agent.md</code>. Notes, plans, and <code>template.json</code> appear here when the agent writes them.</p>
				) : (
					<div className="stack-tight">
						{dirs.map((d) => (
							<p key={d.name} className="muted"><code>{d.name}/</code> · {d.count ?? 0}</p>
						))}
						{files.map((file) =>
							file.text == null ? (
								<p key={file.name} className="muted"><code>{file.name}</code>{file.bytes != null ? ` · ${sizeLabel(file.bytes)}` : ""} · not shown as text</p>
							) : (
								<details key={file.name} open={files.length === 1 && file.text.length < 1500}>
									<summary className="summary-row">
										<span className="summary-main">{file.name}</span>
										{file.bytes != null && <span className="summary-meta">{sizeLabel(file.bytes)}</span>}
									</summary>
									{file.name.endsWith(".json") ? <pre className="code">{file.text}</pre> : <Markdown text={file.text} />}
								</details>
							),
						)}
					</div>
				)}
			</section>
		</article>
	)
}

function MemoryPane({ project }: { project: ProjectDetail }) {
	if (project.layer.slots.find((s) => s.id === "memory")?.present === false) {
		return (
			<>
				<p className="pane-blurb">
					Claude auto-memory for this project. Files live in <code>.ana/memory/</code>, pointed at by <code>autoMemoryDirectory</code> in the project's Claude settings. Sessions read <code>MEMORY.md</code> as the index and open a topic file only when that index says it is relevant. Cursor and Codex do not load this folder by themselves.
				</p>
				<p className="empty">No memory yet. Sessions write it under <code>.ana/memory/</code>.</p>
			</>
		)
	}
	if (project.memoryFiles.length === 0) return <p className="empty">The memory folder is empty.</p>
	const totalBytes = project.memoryFiles.reduce((sum, f) => sum + f.bytes, 0)
	return (
		<div className="stack-tight">
			<p className="pane-blurb">
				Claude auto-memory for this project. Files live in <code>.ana/memory/</code>, pointed at by <code>autoMemoryDirectory</code> in the project's Claude settings. Sessions read <code>MEMORY.md</code> as the index and open a topic file only when that index says it is relevant. Cursor and Codex do not load this folder by themselves.
			</p>
			<p className="muted small">Shown files · {sizeLabel(totalBytes)}</p>
			{project.memoryFiles.map((file) =>
				file.text == null ? (
					<p key={file.name} className="muted"><code>{file.name}</code> · {sizeLabel(file.bytes)} · not text</p>
				) : (
					<details key={file.name} open={file.name === "MEMORY.md" && file.text.length < 1500}>
						<summary className="summary-row">
							<span className="summary-main">{file.name}</span>
							<span className="summary-meta">{sizeLabel(file.bytes)}</span>
						</summary>
						<Markdown text={file.text} />
					</details>
				),
			)}
			{project.memoryOmitted > 0 && <p className="muted small">{project.memoryOmitted} more files are not shown.</p>}
		</div>
	)
}

function NotesPane({ project }: { project: ProjectDetail }) {
	if (project.layer.slots.find((s) => s.id === "notes")?.present === false) {
		return <p className="empty">No daily notes. A day lands in <code>.ana/notes/</code>.</p>
	}
	if (project.notes.length === 0) return <p className="empty">The notes folder is empty.</p>
	return (
		<div className="stack-tight">
			{project.notes.map((file) =>
				file.text == null ? (
					<p key={file.name} className="muted">{noteDateLabel(file.name)} · not text</p>
				) : (
					<details key={file.name} open={project.notes.length === 1 && file.text.length < 1500}>
						<summary>{noteDateLabel(file.name)}</summary>
						<Markdown text={file.text} />
					</details>
				),
			)}
			{project.notesOmitted > 0 && <p className="muted small">{project.notesOmitted} older notes are not shown.</p>}
		</div>
	)
}

function MistakesPane({ project }: { project: ProjectDetail }) {
	const blurb = (
		<p className="pane-blurb">
			Counted lessons for this project in <code>.ana/mistakes.json</code>. A stop hook (<code>extract-learnings</code>) writes them when a session records a non-obvious failure; the same slug increments the count. At Claude session start, <code>inject-mistakes</code> prints the highest counts into context so they bind the work. Cursor and Codex do not get that inject — they must read this file (and learnings) themselves. Ranked text is the rule; open the matching learning for the story.
		</p>
	)
	if (project.mistakes.length === 0) {
		return (
			<>
				{blurb}
				<p className="empty">None recorded for this project. Sessions record recurring mistakes in <code>.ana/mistakes.json</code>.</p>
			</>
		)
	}
	return (
		<div className="stack-tight">
			{blurb}
			<details open={project.mistakes.length <= 8}>
				<summary className="summary-row">
					<span className="summary-main">.ana/mistakes.json · {project.mistakes.length}</span>
					<span className="summary-meta">{project.mistakesBytes != null ? sizeLabel(project.mistakesBytes) : "size unknown"}</span>
				</summary>
				<ul className="list">
					{project.mistakes.map((m) => (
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
		</div>
	)
}

function LearningsPane({ project }: { project: ProjectDetail }) {
	const blurb = (
		<p className="pane-blurb">
			The story form of each lesson in <code>.ana/learnings.md</code>. Sessions append when they learn the hard way (same event as a mistakes entry, same slug). Every session in this project is told to read this file when it exists; Claude also gets the top mistakes injected at start. Cross-project lessons stay in <code>~/.claude/learnings.md</code>, not here.
		</p>
	)
	const learnings = project.learnings?.trim() ?? ""
	if (!(learnings && learnings.split("\n").filter((l) => l.trim() && !l.startsWith("#")).length > 1)) {
		return (
			<>
				{blurb}
				<p className="empty">None yet. Sessions add what they learn the hard way to <code>.ana/learnings.md</code>.</p>
			</>
		)
	}
	return (
		<div className="stack-tight">
			{blurb}
			<details open={learnings.length < 1500}>
				<summary className="summary-row">
					<span className="summary-main">.ana/learnings.md</span>
					<span className="summary-meta">{project.learningsBytes != null ? sizeLabel(project.learningsBytes) : "size unknown"}</span>
				</summary>
				<Markdown text={learnings} />
			</details>
		</div>
	)
}

function BoundariesPane({ project }: { project: ProjectDetail }) {
	if (project.boundaries?.hasRules) {
		return <Markdown text={project.boundaries.text} />
	}
	return (
		<p className="empty">
			No rules yet. Write them in <code>.ana/boundaries.md</code>: what no session or agent working here may do. Every Claude session in the project loads them, through <code>.claude/rules/ana.md</code>.
		</p>
	)
}

function AlsoPane({ project }: { project: ProjectDetail }) {
	if (project.layer.extra.length === 0) return <p className="empty">Nothing else beside the known files.</p>
	return (
		<div className="stack-tight">
			{project.layer.extra.map((node) => {
				const file = project.extraFiles.find((item) => item.name === node.name)
				if (node.kind === "dir") {
					return <p key={node.name}><code>.ana/{node.name}/</code> <span className="muted">· {node.count ?? 0}</span></p>
				}
				if (file?.text) {
					return (
						<details key={node.name} open={file.text.length < 1500}>
							<summary>.ana/{node.name}{file.bytes ? ` · ${sizeLabel(file.bytes)}` : ""}</summary>
							<Markdown text={file.text} />
						</details>
					)
				}
				return <p key={node.name} className="muted"><code>.ana/{node.name}</code> is not text, so it is listed only.</p>
			})}
		</div>
	)
}

function problemRefHref(project: ProjectDetail, name: string, prob: ValidationProblem): string | null {
	if (!prob.ref) return null
	if (prob.area === "issues") {
		if (/^\d{4}$/.test(prob.ref)) return href("projects", name, "issues", prob.ref)
		const match = prob.ref.match(/^(?:closed-|deferred-)?(\d{4})-.+\.md$/)
		if (match && project.issues.some((i) => i.id === match[1])) return href("projects", name, "issues", match[1]!)
	}
	if (prob.area === "agents" && project.agentList.some((a) => a.name === prob.ref)) {
		return href("projects", name, "agents", prob.ref)
	}
	return null
}

function ValidationProblemList({ project, name, problems }: { project: ProjectDetail; name: string; problems: ValidationProblem[] }) {
	return (
		<ul className="list">
			{problems.map((prob, index) => {
				const target = problemRefHref(project, name, prob)
				return (
					<li key={`${prob.area}:${prob.ref ?? ""}:${index}`} className="row-static">
						<span className="row-main">
							<span>{prob.message}</span>
							<span className="row-sub">
								{prob.area}
								{prob.ref && (
									<>
										{" · "}
										{target ? <a className="mono" href={target}>{prob.ref}</a> : <code className="mono">{prob.ref}</code>}
									</>
								)}
							</span>
						</span>
						<span className="row-side">
							<span className="badge badge-muted">{prob.area}</span>
						</span>
					</li>
				)
			})}
		</ul>
	)
}

function ValidationPane({ project, name }: { project: ProjectDetail; name: string }) {
	const v = project.validation
	if (!v) {
		return (
			<p className="empty">
				Not checked yet. The autopilot daemon runs <code>ana validate --json</code> on its tick.
			</p>
		)
	}
	const checked = v.checkedAt ? `Checked ${ago(v.checkedAt)} (${clock(v.checkedAt)})` : "Check time unknown"
	return (
		<div className="stack-tight">
			<p className="muted small">{checked}</p>
			{v.error ? (
				<div className="problem" role="alert">
					<strong>Could not check this project.</strong> {v.error}
				</div>
			) : v.problems.length === 0 ? (
				<p className="empty">No problems found by <code>ana validate</code>.</p>
			) : (
				<ValidationProblemList project={project} name={name} problems={v.problems} />
			)}
		</div>
	)
}

function Pane({ project, name, section, focusId }: { project: ProjectDetail; name: string; section: string; focusId?: string }) {
	switch (section) {
		case "settings": return <SettingsPane project={project} />
		case "agents": return <AgentsPane project={project} name={name} focusId={focusId} />
		case "issues": return <IssuesPane project={project} name={name} focusId={focusId} />
		case "memory": return <MemoryPane project={project} />
		case "notes": return <NotesPane project={project} />
		case "runs": return project.recentRuns.length === 0 ? (
			<p className="empty">No runs yet.</p>
		) : (
			<>
				<p className="pane-blurb">
					Each run is a folder under <code>.ana/runs/</code>: prompt, meta, report, stderr, and engine output. Click a row for the full record (report, cost when the engine wrote it, resume command). The Runs tab lists every project the same way.
				</p>
				<RunList runs={project.recentRuns} />
			</>
		)
		case "boundaries": return <BoundariesPane project={project} />
		case "mistakes": return <MistakesPane project={project} />
		case "learnings": return <LearningsPane project={project} />
		case "validate": return <ValidationPane project={project} name={name} />
		case "also": return <AlsoPane project={project} />
		default: return <p className="empty">Unknown section.</p>
	}
}

function navLabel(slot: AnaSlot): string {
	const base = SECTION_LABEL[slot.id] ?? slot.name.replace(/\.(json|md)$/, "")
	if (!slot.present) return base
	if (slot.count != null) return `${base} ${slot.count}`
	return base
}

function sectionHref(name: string, id: string): string {
	return href("projects", name, id)
}

function validationNavLabel(project: ProjectDetail): string {
	const v = project.validation
	if (!v) return SECTION_LABEL.validate!
	if (v.error) return `${SECTION_LABEL.validate} (error)`
	if (v.problems.length > 0) return `${SECTION_LABEL.validate} ${v.problems.length}`
	return SECTION_LABEL.validate!
}

export function Project({ name, section, focusId }: { name: string; section?: string; focusId?: string }) {
	const project = useData<ProjectDetail>(`/api/projects/${encodeURIComponent(name)}`)
	if (project.error) return <Problem error={project.error} />
	if (!project.data) return <Skeleton rows={8} />
	return <ProjectView project={project.data} section={section} focusId={focusId} />
}

export function ProjectView({ project: p, section, focusId }: { project: ProjectDetail; section?: string; focusId?: string }) {
	const status = STATUS[p.status]
	const active = section && (SECTION_LABEL[section] || section === "also") ? section : DEFAULT_SECTION
	const title = SECTION_LABEL[active] ?? active
	const navIds = [
		...p.layer.slots.map((s) => s.id),
		"validate",
		...(p.layer.extra.length > 0 ? ["also"] : []),
	]
	const focusParent = active === "issues" || active === "agents" ? active : null
	const v = p.validation
	const showValidationBanner = active !== "validate" && v != null && (Boolean(v.error) || v.problems.length > 0)

	return (
		<article className="stack">
			<nav className="crumbs" aria-label="Breadcrumb">
				<a href={href("projects")}>Projects</a> <span aria-hidden="true">/</span>{" "}
				<a href={href("projects", p.name)}>{p.name}</a>
				{active !== DEFAULT_SECTION || focusId ? (
					<>
						{" "}<span aria-hidden="true">/</span>{" "}
						{focusId && focusParent ? <a href={href("projects", p.name, focusParent)}>{title}</a> : <span>{title}</span>}
					</>
				) : null}
				{focusId ? <>{" "}<span aria-hidden="true">/</span> <span className="mono">{focusId}</span></> : null}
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
				<div>
					<dt>Validation</dt>
					<dd>
						{!v ? (
							<a href={sectionHref(p.name, "validate")}>Not checked yet</a>
						) : v.error ? (
							<>
								<a href={sectionHref(p.name, "validate")} className="badge badge-lost">Could not check</a>
								{v.checkedAt && <span className="muted small"> · {ago(v.checkedAt)}</span>}
							</>
						) : v.problems.length > 0 ? (
							<>
								<a href={sectionHref(p.name, "validate")} className="badge badge-failed">
									{v.problems.length} {v.problems.length === 1 ? "problem" : "problems"}
								</a>
								{v.checkedAt && <span className="muted small"> · {ago(v.checkedAt)}</span>}
							</>
						) : (
							<>
								<a href={sectionHref(p.name, "validate")}>No problems</a>
								{v.checkedAt && <span className="muted small"> · {ago(v.checkedAt)}</span>}
							</>
						)}
					</dd>
				</div>
				<div><dt>Last run</dt><dd>{p.lastRun ? <a href={href("runs", p.name, p.lastRun.name)}>{ago(p.lastRun.started)}, {p.lastRun.agent}</a> : "never"}</dd></div>
			</dl>

			{showValidationBanner && v && (
				<section className="stack-tight" aria-label="Validation problems">
					<div className="section-head">
						<h2>{v.error ? "Validation check failed" : `Validation problems (${v.problems.length})`}</h2>
						{v.checkedAt && <span className="muted small">checked {ago(v.checkedAt)} ({clock(v.checkedAt)})</span>}
					</div>
					{v.error ? (
						<div className="problem" role="alert">
							<strong>Could not check this project.</strong> {v.error}
						</div>
					) : (
						<ValidationProblemList project={p} name={p.name} problems={v.problems} />
					)}
				</section>
			)}

			<div className="project-layout">
				<nav className="project-side" aria-label=".ana sections">
					<label className="project-side-select">
						<span className="visually-hidden">Section</span>
						<select
							value={active}
							onChange={(e) => {
								window.location.hash = sectionHref(p.name, e.target.value).slice(1)
							}}
						>
							{p.layer.slots.map((slot) => (
								<option key={slot.id} value={slot.id}>
									{navLabel(slot)}{slot.present ? "" : " (missing)"}
								</option>
							))}
							<option value="validate">{validationNavLabel(p)}</option>
							{p.layer.extra.length > 0 && <option value="also">Also {p.layer.extra.length}</option>}
						</select>
					</label>
					<ul className="project-side-list">
						{p.layer.slots.map((slot) => (
							<li key={slot.id}>
								<a
									href={sectionHref(p.name, slot.id)}
									className={slot.present ? undefined : "is-absent"}
									aria-current={active === slot.id ? "page" : undefined}
								>
									{navLabel(slot)}
								</a>
							</li>
						))}
						<li>
							<a href={sectionHref(p.name, "validate")} aria-current={active === "validate" ? "page" : undefined}>
								{validationNavLabel(p)}
							</a>
						</li>
						{p.layer.extra.length > 0 && (
							<li>
								<a href={sectionHref(p.name, "also")} aria-current={active === "also" ? "page" : undefined}>
									Also {p.layer.extra.map(anaExtraLabel).join(" · ")}
								</a>
							</li>
						)}
					</ul>
				</nav>
				<div className="project-pane">
					{!(focusId && (active === "issues" || active === "agents")) && active !== "agents" && (
						<h2 className="project-pane-title">{title}</h2>
					)}
					{navIds.includes(active) || active === "also" ? (
						<Pane project={p} name={p.name} section={active} focusId={focusId} />
					) : (
						<p className="empty">Unknown section.</p>
					)}
				</div>
			</div>
		</article>
	)
}
