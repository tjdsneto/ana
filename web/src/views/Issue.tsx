import { useState, type ReactNode } from "react"
import { INBOX_URL, postIssueLever, type IssueDetail, type IssueLever, type IssueRelated, type IssueShipMode } from "../api"
import { ago, clock, duration, href, Markdown, OutcomeBadge, Problem, RunCost, Skeleton, useData } from "../lib"
import { severityClass, stateBadge, stateLabel } from "./Issues"
import { shortTrigger } from "./Runs"

const FLOW_KEYS = ["state", "assignee", "handedBy", "handoffs", "takenBy", "dispatchAfter", "dispatchAttempts", "dispatchDeferReason", "blockedBy"] as const
const REVIEW_KEYS = ["reviewVerdict", "approved", "approvedBy", "shipMode", "shipBlocked", "shippedAs", "closedAs"] as const
const CODE_KEYS = ["branch", "baseBranch", "worktree"] as const
const LINK_KEYS = ["inbox", "answered", "reportInbox", "reportCommit", "github"] as const

const KNOWN_PROP_KEYS = new Set<string>([
	"title",
	"dependsOn",
	"parent",
	...FLOW_KEYS,
	...REVIEW_KEYS,
	...CODE_KEYS,
	...LINK_KEYS,
])

const MONO_KEYS = new Set<string>([
	"id",
	"branch",
	"baseBranch",
	"worktree",
	"takenBy",
	"inbox",
	"answered",
	"reportInbox",
	"reportCommit",
	"shippedAs",
	"approved",
	"dispatchAfter",
])

const INBOX_KEYS = new Set<string>(["inbox", "answered", "reportInbox"])

function dependencyHoldText(item: IssueDetail): string {
	const waits = item.dependencies.filter((d) => !d.complete && d.status === "open").map((d) => d.id)
	const never = item.dependencies
		.filter((d) => !d.complete && d.status !== "open")
		.map((d) => `${d.id} (${d.status === "missing" ? "missing" : `closed as ${d.status}`})`)
	const parts: string[] = []
	if (waits.length > 0) parts.push(`waits on ${waits.join(", ")}`)
	if (never.length > 0) parts.push(`depends on ${never.join(", ")}, which will not ship`)
	return parts.join("; ")
}

function tiagoReason(item: IssueDetail): string {
	const parts: string[] = []
	if (item.meta.shipBlocked) parts.push(`ship blocked (${item.meta.shipBlocked})`)
	else if (item.meta.reviewVerdict === "fail") parts.push("review failed")
	else if (item.meta.reviewVerdict === "pass" && !item.meta.approved) parts.push("passed review, needs approval")
	if (item.inbox) parts.push(`question ${item.inbox}`)
	else if (parts.length === 0 && item.meta.handedBy) parts.push(`from ${item.meta.handedBy}`)
	return parts.length > 0 ? `Waiting on you: ${parts.join(", ")}` : "Waiting on you"
}

export function issueTurnSummary(item: IssueDetail): string {
	const state = item.meta.state ?? ""
	const assignee = item.meta.assignee ?? ""
	let summary: string
	if (item.closed || state === "done") {
		const closedAs = item.meta.closedAs?.trim() || "completed"
		if (closedAs !== "completed") summary = `Closed as ${closedAs}`
		else summary = item.meta.shippedAs ? `Closed · shipped as ${item.meta.shippedAs.slice(0, 7)}` : "Closed as completed"
	} else if (state === "split") {
		if (item.children.length === 0) summary = "Split parent · no child items"
		else {
			const doneCount = item.children.filter((c) => c.closed).length
			summary = doneCount === item.children.length
				? "Split parent · all parts done"
				: `Split parent · ${doneCount} of ${item.children.length} parts done`
		}
	} else if (item.waitsOnTiago) {
		const base = tiagoReason(item)
		summary = item.blocked ? `${base} · ${dependencyHoldText(item)}` : base
	} else if (item.meta.shipBlocked) {
		summary = `Ship blocked: ${item.meta.shipBlocked}`
	} else if (item.blocked) {
		summary = `Held: ${dependencyHoldText(item)}`
	} else if (item.parked && item.dispatchAfter) {
		summary = `Parked until ${clock(item.dispatchAfter)}${item.meta.dispatchDeferReason ? ` (${item.meta.dispatchDeferReason})` : ""}`
	} else if (state === "backlog") {
		summary = item.oddAssignee ? "Backlog · assigned to human (odd pairing)" : "Backlog · waiting for prioritization"
	} else if (state === "in-progress") {
		const who = assignee || "worker"
		summary = item.meta.takenBy ? `In progress · ${who} (${item.meta.takenBy})` : `In progress · ${who}`
	} else if (state === "ready") {
		const who = assignee || "worker"
		if (who === "reviewer") summary = "Ready · waiting on reviewer"
		else if (who === "shipper") summary = "Ready · approved, waiting on shipper"
		else summary = item.meta.handedBy ? `Ready · waiting on ${who} (from ${item.meta.handedBy})` : `Ready · waiting on ${who}`
	} else {
		summary = state || "Open"
	}
	const waitingOn = item.meta.blockedBy?.trim()
	return waitingOn ? `${summary} · ${waitingOn}` : summary
}

function relatedMeta(rel: { state: string | null; assignee: string | null; closed: boolean; closedAs: string | null }): Record<string, string> {
	const meta: Record<string, string> = {}
	if (rel.state) meta.state = rel.state
	else if (rel.closed) meta.state = "done"
	if (rel.assignee) meta.assignee = rel.assignee
	if (rel.closedAs) meta.closedAs = rel.closedAs
	return meta
}

function shipModeText(shipMode: IssueShipMode, itemShipMode: string | undefined): string {
	const raw = itemShipMode?.trim()
	if (shipMode.source === "item") return `${shipMode.effective} (from item)`
	if (raw && raw !== shipMode.effective) return `${shipMode.effective} (project requires ${shipMode.effective}; item says ${raw})`
	if (shipMode.source === "project") return `${shipMode.effective} (from project)`
	return `${shipMode.effective} (project default)`
}

function renderPropertyValue(key: string, value: string): ReactNode {
	if (INBOX_KEYS.has(key)) {
		return (
			<a className="mono" href={`${INBOX_URL}/e/${encodeURIComponent(value)}`} target="_blank" rel="noreferrer">
				{value}
			</a>
		)
	}
	if (key === "github" && /^https?:\/\//i.test(value)) {
		return (
			<a href={value} target="_blank" rel="noreferrer">
				{value}
			</a>
		)
	}
	if (key === "takenBy") {
		return <span className="mono">{value}</span>
	}
	if (key === "severity") {
		return <span className={severityClass(value)}>{value}</span>
	}
	return <span className={MONO_KEYS.has(key) ? "mono" : undefined}>{value}</span>
}

interface PropEntry {
	key: string
	value: ReactNode
}

function PropertyGroup({ title, entries }: { title: string; entries: PropEntry[] }) {
	if (entries.length === 0) return null
	return (
		<section className="prop-group">
			<h3 className="prop-group-title">{title}</h3>
			<dl className="facts facts-wide">
				{entries.map((entry) => (
					<div key={entry.key}>
						<dt>{entry.key}</dt>
						<dd>{entry.value}</dd>
					</div>
				))}
			</dl>
		</section>
	)
}

function RelatedRow({ project, rel, note }: { project: string; rel: IssueRelated; note?: ReactNode }) {
	if (rel.missing) {
		return (
			<li>
				<div className="row-static">
					<span className="row-main">
						<span className="row-title mono">{rel.id}</span>
						<span className="row-sub issue-flag-odd">missing (no file)</span>
					</span>
					<span className="row-side">
						<span className="badge badge-failed">missing</span>
					</span>
				</div>
			</li>
		)
	}
	const meta = relatedMeta(rel)
	return (
		<li>
			<a className="row-link" href={href("issues", project, rel.id)}>
				<span className="row-main">
					<span className="row-title row-title-wrap">
						<span className="mono muted">{rel.id}</span> {rel.title ?? rel.id}
					</span>
					{note && <span className="row-sub">{note}</span>}
				</span>
				<span className="row-side">
					<span className={`badge ${stateBadge(meta)}`}>{stateLabel(meta)}</span>
				</span>
			</a>
		</li>
	)
}

const ACTION_LABELS = {
	ready: "Mark ready",
	backlog: "Back to backlog",
	approve: "Approve",
} satisfies Record<IssueLever, string>

function issueAction(item: IssueDetail): IssueLever | "inbox" | null {
	if (item.closed) return null
	const { state, assignee, reviewVerdict, approvedBy } = item.meta
	if (state === "backlog") return "ready"
	if (state !== "ready") return null
	if (assignee === "human") {
		if (reviewVerdict === "pass" && !approvedBy) return "approve"
		if (item.inbox) return "inbox"
	}
	return "backlog"
}

export function confirmIssueAction(action: IssueLever, project: string, id: string) {
	const command = `ana issue ${action} ${id}`
	if (!window.confirm(`${ACTION_LABELS[action]} for ${project}/${id}?\n\nRun ${command}`)) return
	return postIssueLever(action, project, id)
}

function IssueActions({ item, refresh, refreshing }: {
	item: IssueDetail
	refresh?: () => void
	refreshing: boolean
}) {
	const action = issueAction(item)
	const [saving, setSaving] = useState(false)
	const [result, setResult] = useState<{ text: string; error?: boolean } | null>(null)

	async function run(action: IssueLever) {
		const request = confirmIssueAction(action, item.project, item.id)
		if (!request) return
		setSaving(true)
		setResult(null)
		const command = `ana issue ${action} ${item.id}`
		try {
			const response = await request
			const output = response.stdout.trim()
			setResult({ text: `Ran ${command}.${output ? ` ${output}` : ""}` })
		} catch (err) {
			setResult({ text: `${command}: ${err instanceof Error ? err.message : String(err)}`, error: true })
		} finally {
			refresh?.()
			setSaving(false)
		}
	}

	if (!action && !result) return null
	return (
		<div className="issue-actions">
			{action === "inbox" && item.inbox && (
				<a className="button" href={`${INBOX_URL}/e/${encodeURIComponent(item.inbox)}`} target="_blank" rel="noreferrer">
					Open in inbox
				</a>
			)}
			{action && action !== "inbox" && (
				<button type="button" className="button" disabled={saving || refreshing} onClick={() => void run(action)}>
					{ACTION_LABELS[action]}
				</button>
			)}
			{result && <p className="small" role={result.error ? "alert" : "status"}>{result.text}</p>}
		</div>
	)
}

export function IssueDetailView({ item, embedded = false, refresh, refreshing = false }: {
	item: IssueDetail
	embedded?: boolean
	refresh?: () => void
	refreshing?: boolean
}) {
	const Heading = embedded ? "h2" : "h1"
	const SectionHeading = embedded ? "h3" : "h2"
	const RelationHeading = embedded ? "h4" : "h3"
	const turn = issueTurnSummary(item)
	const closedAs = item.meta.closedAs || "completed"

	const pickEntries = (keys: readonly string[]): PropEntry[] => {
		const out: PropEntry[] = []
		for (const key of keys) {
			if (key === "shipMode") {
				out.push({ key, value: shipModeText(item.shipMode, item.meta.shipMode) })
				continue
			}
			const raw = item.meta[key]
			if (raw !== undefined) {
				out.push({ key, value: renderPropertyValue(key, raw) })
			}
		}
		return out
	}

	const flowEntries = pickEntries(FLOW_KEYS)
	const reviewEntries = pickEntries(REVIEW_KEYS)
	const codeEntries = pickEntries(CODE_KEYS)
	const linkEntries = pickEntries(LINK_KEYS)
	const otherEntries: PropEntry[] = Object.entries(item.meta)
		.filter(([k]) => !KNOWN_PROP_KEYS.has(k))
		.map(([key, value]) => ({ key, value: renderPropertyValue(key, value) }))

	return (
		<article className="stack">
			{!embedded && (
				<nav className="crumbs" aria-label="Breadcrumb">
					<a href={href("issues")}>Issues</a> <span aria-hidden="true">/</span>{" "}
					<a href={href("projects", item.project, "issues")}>{item.project}</a> <span aria-hidden="true">/</span>{" "}
					<span className="mono">{item.id}</span>
				</nav>
			)}

			<header className="run-head">
				<div>
					<Heading>{item.meta.title ?? item.file}</Heading>
					<p className="issue-turn">{turn}</p>
					<p className="muted issue-subline">
						<span className="mono">{item.file}</span>
						{item.meta.severity && (
							<>
								{" · "}
								<span className={severityClass(item.meta.severity)}>{item.meta.severity}</span>
							</>
						)}
						{item.meta.priority && (
							<>
								{" · "}
								<span className="num">P{item.meta.priority}</span>
							</>
						)}
					</p>
					<IssueActions key={`${item.project}/${item.id}`} item={item} refresh={refresh} refreshing={refreshing} />
				</div>
				<div className="row-side issue-side">
					{item.oddAssignee && (
						<span className="badge badge-lost" title="Backlog item assigned to human; not counted as waiting">
							odd
						</span>
					)}
					{item.blocked && <span className="badge badge-lost">blocked</span>}
					{item.parked && <span className="badge badge-muted">parked</span>}
					{item.meta.state && <span className={`badge ${stateBadge(item.meta)}`}>{stateLabel(item.meta)}</span>}
				</div>
			</header>

			<section className="stack-tight" aria-label="Properties">
				<PropertyGroup title="Flow" entries={flowEntries} />
				<PropertyGroup title="Review and ship" entries={reviewEntries} />
				<PropertyGroup title="Code" entries={codeEntries} />
				<PropertyGroup title="Links" entries={linkEntries} />
				<PropertyGroup title="Other" entries={otherEntries} />
			</section>

			<section className="stack-tight" aria-labelledby="issue-relations-heading">
				<SectionHeading className="issue-section-heading" id="issue-relations-heading">Dependencies</SectionHeading>
				<div className="issue-relations">
					<div className="issue-relation-block">
						<RelationHeading>Depends on</RelationHeading>
						{item.dependencies.length === 0 ? (
							<p className="muted small">None</p>
						) : (
							<ul className="list">
								{item.dependencies.map((dep) => (
									<RelatedRow
										key={dep.id}
										project={item.project}
										rel={{
											id: dep.id,
											title: dep.title,
											state: dep.state,
											assignee: dep.assignee,
											closed: dep.closed,
											closedAs: dep.closedAs,
											missing: dep.status === "missing",
										}}
										note={
											dep.complete ? (
												"shipped"
											) : dep.status === "open" ? (
												`${item.id} waits on ${dep.id}`
											) : (
												<span className="issue-flag-odd">closed as {dep.status} — will not ship</span>
											)
										}
									/>
								))}
							</ul>
						)}
					</div>

					<div className="issue-relation-block">
						<RelationHeading>Blocks</RelationHeading>
						{item.blocks.length === 0 ? (
							<p className="muted small">None</p>
						) : (
							<ul className="list">
								{item.blocks.map((b) => (
									<RelatedRow
										key={b.id}
										project={item.project}
										rel={b}
										note={
											b.closed ? (
												"closed"
											) : item.meta.state !== "done" ? (
												`${b.id} waits on ${item.id}`
											) : closedAs === "completed" ? (
												`${item.id} is complete`
											) : (
												<span className="issue-flag-odd">closed as {closedAs} — will not ship</span>
											)
										}
									/>
								))}
							</ul>
						)}
					</div>

					{item.parent && (
						<div className="issue-relation-block">
							<RelationHeading>Parent</RelationHeading>
							<ul className="list">
								<RelatedRow project={item.project} rel={item.parent} />
							</ul>
						</div>
					)}

					{(item.children.length > 0 || item.meta.state === "split") && (
						<div className="issue-relation-block">
							<RelationHeading>Children</RelationHeading>
							{item.children.length === 0 ? (
								<p className="muted small">No child items yet.</p>
							) : (
								<ul className="list">
									{item.children.map((c) => (
										<RelatedRow key={c.id} project={item.project} rel={c} />
									))}
								</ul>
							)}
						</div>
					)}
				</div>
			</section>

			<section aria-labelledby="issue-runs-heading">
				<div className="section-head">
					<SectionHeading className="issue-section-heading" id="issue-runs-heading">Runs</SectionHeading>
					{item.runs.length > 0 && <span className="muted small num">{item.runs.length}</span>}
				</div>
				{item.runs.length === 0 ? (
					<p className="empty">No runs have named this issue yet.</p>
				) : (
					<ul className="list">
						{item.runs.map((r) => (
							<li key={r.run_dir}>
								<a className="row-link" href={href("runs", item.project, r.name)}>
									<span className="row-main">
										<span className="row-title">
											{r.agent} <span className="muted mono">{r.name}</span>
										</span>
										<span className="row-sub">
											{shortTrigger(r.trig)} · {clock(r.started)} ({ago(r.started)})
											{r.model ? ` · ${r.model}` : ""}
										</span>
									</span>
									<span className="row-side">
										<span className="muted small num">{duration(r.started, r.ended)}</span>
										<RunCost className="muted small num" usage={r.usage} engine={r.engine} model={r.model} outcome={r.outcome} />
										<OutcomeBadge outcome={r.outcome} />
									</span>
								</a>
							</li>
						))}
					</ul>
				)}
			</section>

			<section>
				<SectionHeading className="issue-section-heading">Body</SectionHeading>
				{item.body.trim() ? <Markdown text={item.body} /> : <p className="empty">No body.</p>}
			</section>
		</article>
	)
}

export function Issue({ project, id, embedded = false }: { project: string; id: string; embedded?: boolean }) {
	const [revision, setRevision] = useState(0)
	const issue = useData<IssueDetail>(`/api/issues/${encodeURIComponent(project)}/${encodeURIComponent(id)}`, revision)
	if (!issue.data) return issue.error ? <Problem error={issue.error} /> : <Skeleton rows={embedded ? 6 : 8} />
	return (
		<>
			{issue.error && <Problem error={issue.error} />}
			<IssueDetailView
				item={issue.data}
				embedded={embedded}
				refresh={() => setRevision((value) => value + 1)}
				refreshing={issue.loading || Boolean(issue.error)}
			/>
		</>
	)
}
