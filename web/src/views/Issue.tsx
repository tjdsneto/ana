import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { INBOX_URL, postIssueLever, type IssueDetail, type IssueLever, type IssueRelated, type RunRow } from "../api"
import { ActorChip } from "../ActorChip"
import { type Actor, bodyWithoutTitle, dependencyReasons, intentTitle, parseActor, splitSummary } from "../issueFacts"
import { ago, clock, CopyButton, duration, href, Markdown, OutcomeBadge, Problem, renderProse, RunCost, Skeleton, useData } from "../lib"
import { severityClass, stateBadge, stateLabel } from "./Issues"
import { HELD, holding, issueStatus, issueSteps, shipApproval, type Part, type Step } from "./issueStatus"
import { shortTrigger } from "./Runs"

// Every key the page gives a place of its own. The rest are only in "All fields in the file", which counts them.
const PLACED_KEYS = new Set<string>([
	"id", "title", "type", "severity", "priority", "size", "tags", "milestone",
	"state", "assignee", "handedBy", "handoffs", "takenBy", "blockedBy", "humanReason", "inbox", "answered",
	"dispatchAfter", "dispatchAttempts", "dispatchDeferReason",
	"dependsOn", "dependsWhy", "parent",
	"reviewVerdict", "approved", "approvedBy", "shipMode", "shipBlocked", "shippedAs", "closedAs", "reportInbox", "approvalInbox",
	"branch", "baseBranch", "worktree", "github", "filedBy", "filedIntent", "coordinatedBy",
	// Bookkeeping the agents compare; the page has nothing to say about it.
	"evalHash", "reportCommit", "approvalCommit",
])

// On a phone the list of sections stands between the reader and the text, so it starts closed there.
const WIDE = typeof matchMedia !== "undefined" && matchMedia("(min-width: 900px)").matches

const RUNS_SHOWN = 3
const SETTLED_SHOWN = 3

function InboxLink({ id, children }: { id: string; children?: ReactNode }) {
	return (
		<a className={children ? undefined : "mono"} href={`${INBOX_URL}/e/${encodeURIComponent(id)}`} target="_blank" rel="noreferrer">
			{children ?? id}
		</a>
	)
}

function Parts({ parts, project }: { parts: Part[]; project: string }) {
	return parts.map((part, i) => {
		if (typeof part === "string") return <Fragment key={i}>{part}</Fragment>
		if ("issue" in part) return <a key={i} className="mono" href={href("issues", project, part.issue)}>{part.issue}</a>
		if ("inbox" in part) return <InboxLink key={i} id={part.inbox} />
		return (
			<span key={i} className="nowrap">
				<code title={part.commit}>{part.commit.slice(0, 7)}</code>
				<CopyButton value={part.commit} label="commit" />
			</span>
		)
	})
}

function relatedMeta(rel: { state: string | null; assignee: string | null; closed: boolean; closedAs: string | null }): Record<string, string> {
	const meta: Record<string, string> = {}
	if (rel.state) meta.state = rel.state
	else if (rel.closed) meta.state = "done"
	if (rel.assignee) meta.assignee = rel.assignee
	if (rel.closedAs) meta.closedAs = rel.closedAs
	return meta
}

interface Relation {
	rel: IssueRelated
	reason?: string
	// Why this relation will not work out as planned.
	warning?: string
	settled: boolean
}

function RelatedRow({ project, relation: { rel, reason, warning } }: { project: string; relation: Relation }) {
	const meta = relatedMeta(rel)
	const badge = rel.held ? HELD : { tone: stateBadge(meta), label: stateLabel(meta) }
	const main = (
		<span className="row-main">
			<span className="row-title row-title-wrap">
				<span className="mono muted">{rel.id}</span>{rel.title ? ` ${rel.title}` : ""}
			</span>
			{warning && <span className="row-sub row-note issue-flag-odd">{warning}</span>}
			{reason && <span className="row-sub row-note">{reason}</span>}
		</span>
	)
	return (
		<li>
			{rel.missing ? (
				<div className="row-static related-row">
					{main}
					<span className="row-side"><span className="badge badge-failed">missing</span></span>
				</div>
			) : (
				<a className="row-link related-row" href={href("issues", project, rel.id)}>
					{main}
					<span className="row-side"><span className={`badge ${badge.tone}`}>{badge.label}</span></span>
				</a>
			)}
		</li>
	)
}

// What still matters first. A long tail of finished ones folds; a few stay, since a fold costs as much as they do.
function Relations({ title, count, project, relations, note, Heading }: {
	title: string
	count?: string
	project: string
	relations: Relation[]
	note?: string | null
	Heading: "h2" | "h3"
}) {
	if (relations.length === 0 && !note) return null
	const open = relations.filter((r) => !r.settled)
	const settled = relations.filter((r) => r.settled)
	const fold = settled.length > SETTLED_SHOWN
	const shown = fold ? open : [...open, ...settled]
	return (
		<section className="issue-section">
			<div className="section-head">
				<Heading>{title}</Heading>
				{count && <span className="muted small num">{count}</span>}
			</div>
			{shown.length > 0 && (
				<ul className="list">
					{shown.map((r) => <RelatedRow key={r.rel.id} project={project} relation={r} />)}
				</ul>
			)}
			{fold && (
				<details className="issue-fold">
					<summary>{settled.length} done</summary>
					<ul className="list">
						{settled.map((r) => <RelatedRow key={r.rel.id} project={project} relation={r} />)}
					</ul>
				</details>
			)}
			{note && <p className="muted small issue-relation-note">{note}</p>}
		</section>
	)
}

const ACTION_LABELS = {
	ready: "Mark ready",
	backlog: "Back to backlog",
	approve: "Approve",
} satisfies Record<IssueLever, string>

// Only what waits on Tiago is filled.
const ACTION_CLASS = {
	ready: "button",
	backlog: "button",
	approve: "button button-primary",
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

function IssueActions({ item, refresh, refreshing, children }: {
	item: IssueDetail
	refresh?: () => void
	refreshing: boolean
	children?: ReactNode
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

	if (!action && !result && !children) return null
	return (
		<div className="issue-actions">
			{action === "inbox" && item.inbox && (
				<a className="button button-primary" href={`${INBOX_URL}/e/${encodeURIComponent(item.inbox)}`} target="_blank" rel="noreferrer">
					Answer in inbox
				</a>
			)}
			{children}
			{action && action !== "inbox" && (
				<button type="button" className={ACTION_CLASS[action]} disabled={saving || refreshing} onClick={() => void run(action)}>
					{ACTION_LABELS[action]}
				</button>
			)}
			{result && <p className="small" role={result.error ? "alert" : "status"}>{result.text}</p>}
		</div>
	)
}

function Steps({ steps, project }: { steps: Step[]; project: string }) {
	return (
		<ol className="steps" aria-label="Review and ship">
			{steps.map((step) => (
				<li key={step.label} data-tone={step.tone}>
					<span className="step-label">{step.label}</span>
					<span className="step-detail"><Parts parts={step.detail} project={project} /></span>
				</li>
			))}
		</ol>
	)
}

function MetaLine({ meta }: { meta: Record<string, string> }) {
	const tags = (meta.tags ?? "").split(",").map((t) => t.trim()).filter(Boolean)
	const points = meta.size?.trim()
	const facts: ReactNode[] = []
	if (meta.type) facts.push(meta.type)
	if (meta.severity) facts.push(<span className={`${severityClass(meta.severity)} sev-words`}>{meta.severity} severity</span>)
	if (meta.priority) facts.push(<span title="Priority: how soon, 0 is now">{/^\d+$/.test(meta.priority) ? `P${meta.priority}` : `priority ${meta.priority}`}</span>)
	if (points) facts.push(<span title="Size in story points">{points} {points === "1" ? "point" : "points"}{points === "13" ? ", must be split" : ""}</span>)
	if (facts.length === 0 && tags.length === 0) return null
	return (
		<p className="issue-meta">
			{facts.map((fact, i) => <span key={i} className="issue-meta-fact">{fact}</span>)}
			{tags.length > 0 && (
				<span className="issue-tags">{tags.map((tag) => <span key={tag} className="issue-tag">{tag}</span>)}</span>
			)}
		</p>
	)
}

function RunRows({ item }: { item: IssueDetail }) {
	const [all, setAll] = useState(false)
	const shown = all ? item.runs : item.runs.slice(0, RUNS_SHOWN)
	return (
		<>
			<ul className="list issue-runs">
				{shown.map((r) => (
					<li key={r.run_dir}>
						<a className="row-link run-row" href={href("runs", item.project, r.name)} title={r.name}>
							<span className="row-main">
								<span className="row-title">{r.agent}</span>
								<span className="row-sub">
									{clock(r.started)} ({ago(r.started)}) · {shortTrigger(r.trig)}
									{r.model ? ` · ${r.model}` : ""}
								</span>
							</span>
							<span className="row-side">
								<span className="muted small num">{duration(r.started, r.ended)}</span>
								<RunCost className="muted small num run-cost" usage={r.usage} engine={r.engine} model={r.model} outcome={r.outcome} />
								<OutcomeBadge outcome={r.outcome} />
							</span>
						</a>
					</li>
				))}
			</ul>
			{item.runs.length > RUNS_SHOWN && (
				<button type="button" className="button-quiet issue-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>
					{all ? `Show the latest ${RUNS_SHOWN}` : `Show all ${item.runs.length}`}
				</button>
			)}
		</>
	)
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
	return (
		<div>
			<dt>{label}</dt>
			<dd>{children}</dd>
		</div>
	)
}

function Copied({ value, shown = value, label }: { value: string; shown?: string; label: string }) {
	return (
		<span className="copied">
			<span className="mono" title={value}>{shown}</span>
			<CopyButton value={value} label={label} />
		</span>
	)
}

function githubLabel(url: string): string {
	const found = url.match(/^https:\/\/github\.com\/([^/]+\/[^/]+)\/(?:issues|pull)\/(\d+)/)
	return found ? `${found[1]}#${found[2]}` : url
}

const sameSession = (a: Actor | null, b: Actor | null): boolean => a?.kind === "session" && b?.kind === "session" && a.id === b.id

function Details({ item, holder, question }: {
	item: IssueDetail
	holder: Actor | null
	// The issue's inbox entry, when nothing above links it.
	question: string | null
}) {
	const { meta } = item
	const filer = parseActor(meta.filedBy)
	const follower = parseActor(meta.coordinatedBy)
	const same = sameSession(filer, follower)
	// The status names the session on the issue, with its chip.
	const shown = (actor: Actor, chip: ReactNode): ReactNode => (sameSession(actor, holder) ? "The session working on it" : chip)
	const intent = meta.filedIntent ? { id: meta.filedIntent, title: intentTitle(item.body, meta.filedIntent) } : null
	const worktree = meta.worktree?.replace(/\/+$/, "")
	const facts: ReactNode[] = []
	if (question) facts.push(<Fact key="question" label="Question"><InboxLink id={question} /></Fact>)
	if (follower && !same) facts.push(<Fact key="follower" label="Followed by">{shown(follower, <ActorChip actor={follower} project={item.project} />)}</Fact>)
	if (filer) {
		facts.push(
			<Fact key="filer" label={same ? "Filed and followed by" : "Filed by"}>
				{shown(filer, <ActorChip actor={filer} project={item.project} run={item.filedRun} intent={intent} />)}
			</Fact>,
		)
	}
	if (meta.branch) facts.push(<Fact key="branch" label="Branch"><Copied value={meta.branch} label="branch" /></Fact>)
	if (meta.baseBranch) facts.push(<Fact key="base" label="Built on"><Copied value={meta.baseBranch} label="base branch" /></Fact>)
	if (worktree && !item.closed) {
		facts.push(<Fact key="worktree" label="Folder"><Copied value={worktree} shown={worktree.split("/").pop()} label="folder path" /></Fact>)
	}
	if (!item.closed && !meta.approved && meta.state !== "split" && meta.state !== "done") {
		facts.push(<Fact key="ship" label="Ship approval">{shipApproval(item.shipMode)}</Fact>)
	}
	if (meta.milestone) facts.push(<Fact key="milestone" label="Milestone">{meta.milestone}</Fact>)
	if (meta.answered) facts.push(<Fact key="answered" label="Last answer"><InboxLink id={meta.answered} /></Fact>)
	if (meta.github) {
		facts.push(
			<Fact key="github" label="GitHub">
				{/^https?:\/\//i.test(meta.github)
					? <a href={meta.github} target="_blank" rel="noreferrer">{githubLabel(meta.github)}</a>
					: meta.github}
			</Fact>,
		)
	}
	const unplaced = Object.keys(meta).filter((key) => !PLACED_KEYS.has(key)).length
	return (
		<>
			{facts.length > 0 && <dl className="issue-facts">{facts}</dl>}
			<details className="issue-fold issue-raw">
				<summary>
					All fields in the file{unplaced > 0 && <span className="muted"> · {unplaced} only here</span>}
				</summary>
				<p className="mono issue-file">{item.file}</p>
				<dl>
					{Object.entries(meta).map(([key, value]) => (
						<div key={key}>
							<dt>{key}</dt>
							<dd>{/^https?:\/\/\S+$/i.test(value) ? <a href={value} target="_blank" rel="noreferrer">{value}</a> : value}</dd>
						</div>
					))}
				</dl>
			</details>
		</>
	)
}

function toRun(item: IssueDetail, name: string) {
	const row: RunRow | undefined = item.runs.find((r) => r.name === name)
	return row ? { ...row, engine: row.engine ?? null } : null
}

export function IssueDetailView({ item, embedded = false, refresh, refreshing = false }: {
	item: IssueDetail
	embedded?: boolean
	refresh?: () => void
	refreshing?: boolean
}) {
	const Heading = embedded ? "h2" : "h1"
	const SectionHeading = embedded ? "h3" : "h2"
	const { meta } = item
	const status = issueStatus(item)
	const steps = issueSteps(item)
	const holder = meta.state === "in-progress" && !item.closed ? parseActor(meta.takenBy) : null

	// The one dependency that holds the issue: moving it is what moves this one.
	const waitsFor = item.held ? holding(item) : []
	const next = waitsFor.length === 1 && waitsFor[0]!.status !== "missing" ? waitsFor[0] : undefined

	const linked = [status.headline, ...status.notes, ...(steps ?? []).map((s) => s.detail)].flat()
		.some((part) => typeof part !== "string" && "inbox" in part && part.inbox === item.inbox)
	const question = linked || issueAction(item) === "inbox" ? null : item.inbox

	const { summary, rest } = useMemo(() => splitSummary(bodyWithoutTitle(item.body, item.id, meta.title)), [item.body, item.id, meta.title])
	const text = useMemo(() => renderProse(rest, embedded ? 2 : 1), [rest, embedded])
	const sections = text.headings.map((h, n) => ({ ...h, n })).filter((h) => h.depth <= 2)
	const handOver = item.waitsOnTiago ? sections.filter((h) => /^hand-?over to human/i.test(h.text)).pop() : undefined
	const textRef = useRef<HTMLDivElement>(null)
	const goTo = (n: number): void => {
		const heading = textRef.current?.querySelector<HTMLElement>(`[data-heading="${n}"]`)
		heading?.scrollIntoView({ block: "start" })
		heading?.focus({ preventScroll: true })
	}

	const reasons = dependencyReasons(meta.dependsWhy, item.dependencies.map((d) => d.id))
	const dependencies = item.dependencies.map((d): Relation => ({
		rel: { ...d, missing: d.status === "missing" },
		reason: reasons.byId.get(d.id),
		warning: d.complete || d.status === "open" ? undefined : d.status === "missing" ? "No file has this id" : `Closed as ${d.status}: it will not ship`,
		settled: d.complete,
	}))
	const closedAs = meta.closedAs || "completed"
	const lost = (item.closed || meta.state === "done") && closedAs !== "completed"
	const neededBy = item.blocks.map((rel): Relation => ({
		rel,
		warning: lost && !rel.closed ? `${item.id} was closed as ${closedAs}: it will not ship` : undefined,
		settled: rel.closed,
	}))
	const parts = item.children.map((rel): Relation => ({ rel, settled: rel.closed }))
	const partsDone = item.children.filter((c) => c.closed).length

	return (
		<article className="issue">
			{!embedded && (
				<nav className="crumbs" aria-label="Breadcrumb">
					<a href={href("issues")}>Issues</a> <span aria-hidden="true">/</span>{" "}
					<a href={href("projects", item.project, "issues")}>{item.project}</a> <span aria-hidden="true">/</span>{" "}
					<span className="mono">{item.id}</span>
				</nav>
			)}

			<header className="issue-head">
				<Heading>{meta.title ?? item.file}</Heading>
				<MetaLine meta={meta} />
			</header>

			<div className="issue-layout">
				<div className="issue-top">
					<section className="issue-status" aria-label="Status">
						<div className="issue-status-line">
							<span className={`badge ${status.badge.tone}`}>{status.badge.label}</span>
							<p className="issue-headline"><Parts parts={status.headline} project={item.project} /></p>
						</div>
						{status.notes.map((note, i) => <p key={i} className="issue-note"><Parts parts={note} project={item.project} /></p>)}
						{holder && <ActorChip actor={holder} project={item.project} run={holder.kind === "run" ? toRun(item, holder.name) : null} />}
						<IssueActions key={`${item.project}/${item.id}`} item={item} refresh={refresh} refreshing={refreshing}>
							{next && <a className="button" href={href("issues", item.project, next.id)}>Open {next.id}</a>}
							{handOver && <button type="button" className="button-quiet" onClick={() => goTo(handOver.n)}>Read the hand-over</button>}
						</IssueActions>
						{steps && <Steps steps={steps} project={item.project} />}
					</section>

					{summary && (
						<section className="issue-section issue-summary">
							<SectionHeading>Summary</SectionHeading>
							<Markdown text={summary} />
						</section>
					)}

					<Relations
						title="Parts"
						count={parts.length > 0 ? `${partsDone} of ${parts.length} done` : undefined}
						project={item.project}
						relations={parts}
						Heading={SectionHeading}
					/>
					<Relations title="Part of" project={item.project} relations={item.parent ? [{ rel: item.parent, settled: item.parent.closed }] : []} Heading={SectionHeading} />
					<Relations title="Depends on" project={item.project} relations={dependencies} note={reasons.rest} Heading={SectionHeading} />
					<Relations title="Needed by" project={item.project} relations={neededBy} Heading={SectionHeading} />

					{item.runs.length > 0 && (
						<section className="issue-section">
							<div className="section-head">
								<SectionHeading>Runs</SectionHeading>
								<span className="muted small num">{item.runs.length}</span>
							</div>
							<RunRows key={`${item.project}/${item.id}`} item={item} />
						</section>
					)}
				</div>

				<aside className="issue-rail" aria-label="Details">
					<section>
						<SectionHeading>Details</SectionHeading>
						<Details item={item} holder={holder} question={question} />
					</section>
					{sections.length > 2 && (
						<details className="issue-fold" open={WIDE && !embedded}>
							<summary>Sections</summary>
							<ul className="issue-toc">
								{sections.map((h) => (
									<li key={h.n}><button type="button" onClick={() => goTo(h.n)}>{h.text}</button></li>
								))}
							</ul>
						</details>
					)}
				</aside>

				{(rest.trim() || !summary) && (
					<section className="issue-section issue-text" aria-label="Description">
						<SectionHeading>Description</SectionHeading>
						{rest.trim()
							? <div ref={textRef} className="prose" dangerouslySetInnerHTML={{ __html: text.html }} />
							: <p className="empty">No description.</p>}
					</section>
				)}
			</div>
		</article>
	)
}

export function Issue({ project, id, embedded = false }: { project: string; id: string; embedded?: boolean }) {
	const [revision, setRevision] = useState(0)
	const issue = useData<IssueDetail>(`/api/issues/${encodeURIComponent(project)}/${encodeURIComponent(id)}`, revision)
	const title = issue.data?.meta.title
	useEffect(() => {
		if (embedded || !title) return
		const before = document.title
		document.title = `${id} · ${title}`
		return () => {
			document.title = before
		}
	}, [embedded, id, title])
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
