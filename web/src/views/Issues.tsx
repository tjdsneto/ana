import { useEffect, useMemo, useState } from "react"
import { INBOX_URL, type IssueRow } from "../api"
import { ago, clock, duration, formatHashWithQuery, href, Problem, readHashQuery, replaceHashQuery, Skeleton, useData } from "../lib"

export type QuickFilter = "" | "for-me" | "blocked" | "parked" | "ready" | "in-progress" | "waiting" | "in-review"

export interface IssueFilters {
	quick: QuickFilter
	project: string
	openOnly: boolean
	state: string
	assignee: string
	severity: string
	type: string
	tag: string
	// Kept as the text in the URL, so priority 0 is the string "0" and never reads as unset.
	priority: string
	size: string
	q: string
}

export const EMPTY_FILTERS: Omit<IssueFilters, "openOnly"> = {
	quick: "",
	project: "",
	state: "",
	assignee: "",
	severity: "",
	type: "",
	tag: "",
	priority: "",
	size: "",
	q: "",
}

const QUICK_OPTIONS: { id: Exclude<QuickFilter, "">; label: string }[] = [
	{ id: "for-me", label: "For me" },
	{ id: "blocked", label: "Blocked" },
	{ id: "parked", label: "Parked" },
	{ id: "ready", label: "Ready" },
	{ id: "in-progress", label: "In progress" },
	{ id: "waiting", label: "Waiting" },
	{ id: "in-review", label: "In review" },
]

const VALID_QUICK = new Set<string>(QUICK_OPTIONS.map((o) => o.id))

const SEVERITY_RANK: Record<string, number> = {
	critical: 0,
	high: 1,
	medium: 2,
	low: 3,
}

// The order of `ana_items.TYPES`; a type outside it sorts after, by name.
const TYPE_ORDER = ["bug", "enhancement", "feature", "task", "epic"]

// Each distinct value on the issues, for a filter's options: what the files carry, so a tag from the
// project's label catalog and an older tag outside it are both offered when an issue has them.
export function metadataOptions(issues: IssueRow[]): { types: string[]; tags: string[]; priorities: string[]; sizes: string[] } {
	const types = new Set<string>()
	const tags = new Set<string>()
	const priorities = new Set<number>()
	const sizes = new Set<number>()
	for (const item of issues) {
		if (item.type) types.add(item.type)
		for (const tag of item.tags) tags.add(tag)
		if (item.priority !== null) priorities.add(item.priority)
		if (item.size !== null) sizes.add(item.size)
	}
	const typeRank = (t: string) => (TYPE_ORDER.indexOf(t) + 1 || TYPE_ORDER.length + 1)
	return {
		types: [...types].sort((a, b) => typeRank(a) - typeRank(b) || a.localeCompare(b)),
		tags: [...tags].sort((a, b) => a.localeCompare(b)),
		priorities: [...priorities].sort((a, b) => a - b).map(String),
		sizes: [...sizes].sort((a, b) => a - b).map(String),
	}
}

// Whose turn the item is shows on its badge: a ready item assigned to human waits on Tiago, and a closed one
// says how it closed when that was not as completed.
export function stateBadge(meta: Record<string, string>): string {
	const state = meta.state ?? ""
	if (state === "ready" && meta.assignee === "human") return "badge-failed"
	if (state === "ready" || state === "in-progress") return "badge-running"
	if (state === "done") return "badge-finished"
	return "badge-muted"
}

export function stateLabel(meta: Record<string, string>): string {
	const state = meta.state ?? "unknown"
	if (state === "ready" && meta.assignee === "human") return "for you"
	if (state === "ready" && meta.assignee) return `ready · ${meta.assignee}`
	if (state === "in-progress" && meta.assignee) return `in progress · ${meta.assignee}`
	if (state === "done" && meta.closedAs && meta.closedAs !== "completed") return `done · ${meta.closedAs}`
	return state
}

export function isInReview(item: IssueRow): boolean {
	const state = item.meta.state ?? ""
	return !item.closed && (state === "ready" || state === "in-progress") && item.meta.assignee === "reviewer"
}

// The herdr Issues panel's Ready lane (`issue_lane` in cli/ana): a ready item waiting on an agent to pick it up,
// so not one waiting on human, the reviewer or the shipper.
const NOT_READY_LANE = new Set(["human", "reviewer", "shipper"])

export function isReadyLane(item: IssueRow): boolean {
	return !item.closed && item.meta.state === "ready" && !NOT_READY_LANE.has((item.meta.assignee ?? "").trim())
}

// The panel's Waiting lane: a taken item with a blockedBy line, whoever holds it. A line of only spaces is none.
export function isWaitingLane(item: IssueRow): boolean {
	return !item.closed && item.meta.state === "in-progress" && Boolean(item.meta.blockedBy?.trim())
}

// The panel's In progress lane: a taken item being worked, so not waiting and not with the reviewer or the shipper.
const NOT_IN_PROGRESS_LANE = new Set(["reviewer", "shipper"])

export function isInProgressLane(item: IssueRow): boolean {
	return (
		!item.closed &&
		item.meta.state === "in-progress" &&
		!isWaitingLane(item) &&
		!NOT_IN_PROGRESS_LANE.has((item.meta.assignee ?? "").trim())
	)
}

export function matchesQuickFilter(item: IssueRow, quick: QuickFilter): boolean {
	switch (quick) {
		case "for-me":
			return item.waitsOnTiago
		case "blocked":
			return item.blocked
		case "parked":
			return item.parked
		case "ready":
			return isReadyLane(item)
		case "in-progress":
			return isInProgressLane(item)
		case "waiting":
			return isWaitingLane(item)
		case "in-review":
			return isInReview(item)
		default:
			return true
	}
}

export function sortIssues(issues: IssueRow[]): IssueRow[] {
	return [...issues].sort((a, b) => {
		const tiagoDiff = (a.waitsOnTiago ? 0 : 1) - (b.waitsOnTiago ? 0 : 1)
		if (tiagoDiff !== 0) return tiagoDiff
		const closedDiff = (a.closed ? 1 : 0) - (b.closed ? 1 : 0)
		if (closedDiff !== 0) return closedDiff
		const sevA = SEVERITY_RANK[(a.meta.severity ?? "").toLowerCase()] ?? 4
		const sevB = SEVERITY_RANK[(b.meta.severity ?? "").toLowerCase()] ?? 4
		if (sevA !== sevB) return sevA - sevB
		const rawPriA = Number(a.meta.priority)
		const rawPriB = Number(b.meta.priority)
		const priA = a.meta.priority && Number.isFinite(rawPriA) ? rawPriA : Number.POSITIVE_INFINITY
		const priB = b.meta.priority && Number.isFinite(rawPriB) ? rawPriB : Number.POSITIVE_INFINITY
		if (priA !== priB) return priA < priB ? -1 : 1
		return a.id.localeCompare(b.id) || a.project.localeCompare(b.project)
	})
}

function isOpenIssue(item: IssueRow): boolean {
	return !item.closed && item.meta.state !== "done"
}

export function filterIssues(issues: IssueRow[], filters: IssueFilters): IssueRow[] {
	const needle = filters.q.trim().toLowerCase()
	return issues.filter((item) => {
		if (filters.quick && !matchesQuickFilter(item, filters.quick)) return false
		if (filters.project && item.project !== filters.project) return false
		if (filters.openOnly && !isOpenIssue(item)) return false
		if (filters.state && (item.meta.state ?? "") !== filters.state) return false
		if (filters.assignee && (item.meta.assignee ?? "") !== filters.assignee) return false
		if (filters.severity && (item.meta.severity ?? "").toLowerCase() !== filters.severity) return false
		if (filters.type && item.type !== filters.type) return false
		if (filters.tag && !item.tags.includes(filters.tag)) return false
		if (filters.priority && (item.priority === null || String(item.priority) !== filters.priority)) return false
		if (filters.size && (item.size === null || String(item.size) !== filters.size)) return false
		if (!needle) return true
		const title = (item.meta.title ?? "").toLowerCase()
		return item.id.toLowerCase().includes(needle) || title.includes(needle)
	})
}

export function parseIssueFilters(hash: string, defaultOpenOnly: boolean, fixedProject?: string): IssueFilters {
	const params = readHashQuery(hash)
	const rawQuick = params.get("quick") ?? ""
	const quick: QuickFilter = VALID_QUICK.has(rawQuick) ? (rawQuick as QuickFilter) : ""
	const legacyState = params.get("state")
	return {
		quick,
		project: fixedProject ? "" : (params.get("project") ?? ""),
		// Older links encoded the scope in State. Explicit open= wins on new links.
		openOnly: params.has("open") ? params.get("open") === "1" : legacyState === "open" || (legacyState === null && defaultOpenOnly),
		state: legacyState === "open" || legacyState === "all" ? "" : legacyState ?? "",
		assignee: params.get("assignee") ?? "",
		severity: params.get("severity") ?? "",
		type: params.get("type") ?? "",
		tag: params.get("tag") ?? "",
		priority: params.get("priority") ?? "",
		size: params.get("size") ?? "",
		q: params.get("q") ?? "",
	}
}

export function buildFilterParams(filters: IssueFilters, defaultOpenOnly: boolean, fixedProject?: string): URLSearchParams {
	const params = new URLSearchParams()
	if (filters.quick) params.set("quick", filters.quick)
	if (!fixedProject && filters.project) params.set("project", filters.project)
	if (filters.state) params.set("state", filters.state)
	if (filters.openOnly !== (filters.state ? false : defaultOpenOnly)) {
		params.set("open", filters.openOnly ? "1" : "0")
	}
	if (filters.assignee) params.set("assignee", filters.assignee)
	if (filters.severity) params.set("severity", filters.severity)
	if (filters.type) params.set("type", filters.type)
	if (filters.tag) params.set("tag", filters.tag)
	if (filters.priority) params.set("priority", filters.priority)
	if (filters.size) params.set("size", filters.size)
	if (filters.q) params.set("q", filters.q)
	return params
}

export function formatIssueHash(baseHash: string, filters: IssueFilters, defaultOpenOnly: boolean, fixedProject?: string): string {
	return formatHashWithQuery(baseHash, buildFilterParams(filters, defaultOpenOnly, fixedProject))
}

// A value from the URL stays in the list while no issue carries it, so the select shows what is filtered.
function withSelected(values: string[], selected: string): string[] {
	return selected && !values.includes(selected) ? [...values, selected] : values
}

export function severityClass(severity: string | undefined): string {
	const s = (severity ?? "").toLowerCase()
	if (s === "critical" || s === "high" || s === "medium" || s === "low") return `sev sev-${s}`
	return "sev"
}

function waitingReason(meta: Record<string, string>): string | null {
	if (meta.shipBlocked) return `Ship blocked · ${meta.shipBlocked}`
	if (meta.reviewVerdict === "pass" && !meta.approved) return "Needs approval"
	if (meta.reviewVerdict === "fail") return "Review failed"
	if (meta.handedBy) return `From ${meta.handedBy}`
	return null
}

function waitingDetail(item: IssueRow) {
	const inbox = item.inbox?.trim() || null
	const reportInbox = item.meta.reportInbox?.trim() || null
	const reason = waitingReason(item.meta)
	if (inbox) {
		return <>
			{reason && <span>{reason}</span>}
			<a href={`${INBOX_URL}/e/${encodeURIComponent(inbox)}`} target="_blank" rel="noreferrer">Open inbox entry</a>
		</>
	}
	if (reportInbox) {
		return <>
			{reason && <span>{reason}</span>}
			<a href={`${INBOX_URL}/e/${encodeURIComponent(reportInbox)}`} target="_blank" rel="noreferrer">Open completion post</a>
		</>
	}
	return <>
		<span>{reason ?? "Assigned to you"}</span>
		<a href={`${INBOX_URL}/`} target="_blank" rel="noreferrer">Open inbox</a>
	</>
}

function IssueActivityPanel({ issues, fixedProject }: { issues: IssueRow[]; fixedProject?: string }) {
	// A taken item with a blockedBy line is held, not worked: it gets its own group, as in the herdr panel's Waiting lane.
	const held = issues.filter(isWaitingLane)
	const working = issues.filter((item) => item.meta.state === "in-progress" && !isWaitingLane(item))
	const queued =issues.filter(({ meta }) => meta.state === "ready" && (meta.assignee === "reviewer" || meta.assignee === "shipper"))
	const waiting = issues.filter((item) => item.waitsOnTiago)
	const hasLiveRun = working.some((item) => item.activity?.kind === "run")
	const [now, setNow] = useState(() => Date.now())

	useEffect(() => {
		if (!hasLiveRun) return
		const update = () => setNow(Date.now())
		update()
		const timer = window.setInterval(update, 1000)
		return () => window.clearInterval(timer)
	}, [hasLiveRun])

	const groups = [
		{
			title: "Being worked on",
			items: working,
			detail: ({ activity, meta, project }: IssueRow) => {
				if (activity?.kind === "run") {
					const { run } = activity
					const engineAndModel = [run.engine, run.model].filter(Boolean).join(" · ")
					return <>
						<a href={href("runs", project, run.name)}>{run.agent} run</a>
						{engineAndModel && <span>{engineAndModel}</span>}
						{run.started && <span className="num">{duration(run.started, null, now)} elapsed</span>}
					</>
				}
				if (activity?.kind === "session") {
					return <span>Session you drive{activity.sessionId && <> · <span className="mono">{activity.sessionId}</span></>}</span>
				}
				return <span>{meta.assignee ? `${meta.assignee} · ` : ""}In progress with no live run</span>
			},
		},
		{
			title: "Waiting",
			items: held,
			detail: ({ activity, meta }: IssueRow) => <>
				<span>{meta.blockedBy?.trim()}</span>
				{activity?.kind === "session"
					? <span>Session you drive{activity.sessionId && <> · <span className="mono">{activity.sessionId}</span></>}</span>
					: meta.assignee && <span>{meta.assignee}</span>}
			</>,
		},
		{
			title: "Queued",
			items: queued,
			detail: ({ meta, parked, dispatchAfter }: IssueRow) => <>
				<span>{meta.assignee === "reviewer" ? "Review" : "Shipping"}</span>
				{parked && dispatchAfter && (
					<span>Deferred until {clock(dispatchAfter)}{meta.dispatchDeferReason && ` · ${meta.dispatchDeferReason}`}</span>
				)}
			</>,
		},
		{
			title: "Waiting on Tiago",
			items: waiting,
			detail: waitingDetail,
		},
	].filter((group) => group.items.length > 0)

	return (
		<section className="issue-activity" aria-label="Issue activity">
			{groups.length === 0 && <p className="muted small">No issue activity right now.</p>}
			{groups.map(({ title, items, detail }) => (
				<div key={title}>
					<h2>{title}</h2>
					<ul className="list" tabIndex={items.length > 4 ? 0 : undefined} aria-label={title}>
						{items.map((item) => (
							<li key={`${item.project}/${item.file}`} className="row-static">
								<div className="row-main">
									<a className="row-title row-title-wrap issue-title-link" href={href("issues", item.project, item.id)}>
										<span className="mono muted">{item.id}</span> {item.meta.title ?? item.file}
									</a>
									<div className="row-sub issue-sub">
										{!fixedProject && <span>{item.project}</span>}
										{detail(item)}
									</div>
								</div>
							</li>
						))}
					</ul>
				</div>
			))}
		</section>
	)
}

export function IssueList({
	issues,
	fixedProject,
	initialFilters,
}: {
	issues: IssueRow[]
	fixedProject?: string
	initialFilters?: IssueFilters
}) {
	const hasClosed = issues.some((i) => !isOpenIssue(i))

	const [filters, setFilters] = useState<IssueFilters>(() => {
		if (initialFilters) return initialFilters
		const hash = typeof window !== "undefined" ? window.location.hash : ""
		return parseIssueFilters(hash, hasClosed, fixedProject)
	})

	useEffect(() => {
		if (typeof window === "undefined") return
		const onHashChange = (): void => {
			setFilters(parseIssueFilters(window.location.hash, hasClosed, fixedProject))
		}
		window.addEventListener("hashchange", onHashChange)
		return () => window.removeEventListener("hashchange", onHashChange)
	}, [hasClosed, fixedProject])

	function updateFilters(patch: Partial<IssueFilters>): void {
		setFilters((prev) => {
			const next = { ...prev, ...patch }
			replaceHashQuery(buildFilterParams(next, hasClosed, fixedProject))
			return next
		})
	}

	function clearFilters(): void {
		const next: IssueFilters = { ...EMPTY_FILTERS, openOnly: hasClosed }
		setFilters(next)
		replaceHashQuery(buildFilterParams(next, hasClosed, fixedProject))
	}

	const sorted = useMemo(() => sortIssues(issues), [issues])

	const projects = useMemo(
		() => [...new Set(issues.map((i) => i.project).filter(Boolean))].sort(),
		[issues],
	)
	const states = useMemo(
		() => [...new Set(issues.map((i) => i.meta.state).filter((s): s is string => Boolean(s)))].sort(),
		[issues],
	)
	const assignees = useMemo(
		() => [...new Set(issues.map((i) => i.meta.assignee).filter((s): s is string => Boolean(s)))].sort(),
		[issues],
	)
	const severities = useMemo(() => {
		const values = [...new Set(issues.map((i) => (i.meta.severity ?? "").toLowerCase()).filter(Boolean))]
		return values.sort((a, b) => (SEVERITY_RANK[a] ?? 4) - (SEVERITY_RANK[b] ?? 4) || a.localeCompare(b))
	}, [issues])
	const options = useMemo(() => metadataOptions(issues), [issues])

	const quickScope = useMemo(
		() => sorted.filter(isOpenIssue),
		[sorted],
	)
	const quickCounts = useMemo(() => {
		const counts: Record<Exclude<QuickFilter, "">, number> = {
			"for-me": 0,
			blocked: 0,
			parked: 0,
			ready: 0,
			"in-progress": 0,
			waiting: 0,
			"in-review": 0,
		}
		for (const item of quickScope) {
			if (item.waitsOnTiago) counts["for-me"] += 1
			if (item.blocked) counts.blocked += 1
			if (item.parked) counts.parked += 1
			if (isReadyLane(item)) counts.ready += 1
			if (isInProgressLane(item)) counts["in-progress"] += 1
			if (isWaitingLane(item)) counts.waiting += 1
			if (isInReview(item)) counts["in-review"] += 1
		}
		return counts
	}, [quickScope])

	const filtered = useMemo(() => filterIssues(sorted, filters), [sorted, filters])
	const hasActiveFilters = Boolean(
		filters.quick ||
			(!fixedProject && filters.project) ||
			filters.openOnly !== hasClosed ||
			filters.state ||
			filters.assignee ||
			filters.severity ||
			filters.type ||
			filters.tag ||
			filters.priority ||
			filters.size ||
			filters.q,
	)

	const openCount = quickScope.length
	const openStates = new Set(quickScope.map((item) => item.meta.state))
	function isClosedState(state: string): boolean {
		return states.includes(state) && !openStates.has(state)
	}
	const emptyText =
		issues.length === 0
			? fixedProject
				? <>No issues yet. Items live in <code>.ana/issues/</code>.</>
				: "No open issues across registered projects."
			: "No issues match."

	return (
		<div className="stack">
			<IssueActivityPanel issues={quickScope} fixedProject={fixedProject} />
			<div className="issue-controls">
				<div className="quick-filters" role="group" aria-label="Quick filters">
					{QUICK_OPTIONS.map((opt) => {
						const active = filters.quick === opt.id
						const count = quickCounts[opt.id]
						return (
							<button
								key={opt.id}
								type="button"
								className={`chip${active ? " chip-active" : ""}`}
								aria-pressed={active}
								onClick={() => updateFilters({ quick: active ? "" : opt.id })}
							>
								<span>{opt.label}</span>
								<span className="chip-count num">{count}</span>
							</button>
						)
					})}
				</div>

				<div className="filters" role="group" aria-label="Filter issues">
					{!fixedProject && (
						<label>
							<span className="muted small">Project</span>
							<select value={filters.project} onChange={(e) => updateFilters({ project: e.target.value })}>
								<option value="">All</option>
								{projects.map((p) => (
									<option key={p} value={p}>{p}</option>
								))}
							</select>
						</label>
					)}
					{hasClosed && (
						<label className="filter-check">
							<input
								type="checkbox"
								checked={filters.openOnly}
								onChange={(e) => {
									const openOnly = e.target.checked
									updateFilters({ openOnly, state: openOnly && isClosedState(filters.state) ? "" : filters.state })
								}}
							/>
							<span>Open only</span>
						</label>
					)}
					<label>
						<span className="muted small">State</span>
						<select value={filters.state} onChange={(e) => {
							const state = e.target.value
							updateFilters({ state, openOnly: filters.openOnly && !isClosedState(state) })
						}}>
							<option value="">All</option>
							{states.map((s) => (
								<option key={s} value={s}>{s}</option>
							))}
						</select>
					</label>
					<label>
						<span className="muted small">Assignee</span>
						<select value={filters.assignee} onChange={(e) => updateFilters({ assignee: e.target.value })}>
							<option value="">All</option>
							{assignees.map((a) => (
								<option key={a} value={a}>{a}</option>
							))}
						</select>
					</label>
					<label>
						<span className="muted small">Severity</span>
						<select value={filters.severity} onChange={(e) => updateFilters({ severity: e.target.value })}>
							<option value="">All</option>
							{severities.map((s) => (
								<option key={s} value={s}>{s}</option>
							))}
						</select>
					</label>
					{(options.types.length > 0 || filters.type) && (
						<label>
							<span className="muted small">Type</span>
							<select value={filters.type} onChange={(e) => updateFilters({ type: e.target.value })}>
								<option value="">All</option>
								{withSelected(options.types, filters.type).map((t) => (
									<option key={t} value={t}>{t}</option>
								))}
							</select>
						</label>
					)}
					{(options.tags.length > 0 || filters.tag) && (
						<label>
							<span className="muted small">Tag</span>
							<select value={filters.tag} onChange={(e) => updateFilters({ tag: e.target.value })}>
								<option value="">All</option>
								{withSelected(options.tags, filters.tag).map((t) => (
									<option key={t} value={t}>{t}</option>
								))}
							</select>
						</label>
					)}
					{(options.priorities.length > 0 || filters.priority) && (
						<label>
							<span className="muted small">Priority</span>
							<select value={filters.priority} onChange={(e) => updateFilters({ priority: e.target.value })}>
								<option value="">All</option>
								{withSelected(options.priorities, filters.priority).map((p) => (
									<option key={p} value={p}>P{p}</option>
								))}
							</select>
						</label>
					)}
					{(options.sizes.length > 0 || filters.size) && (
						<label>
							<span className="muted small">Size</span>
							<select value={filters.size} onChange={(e) => updateFilters({ size: e.target.value })}>
								<option value="">All</option>
								{withSelected(options.sizes, filters.size).map((n) => (
									<option key={n} value={n}>{n}</option>
								))}
							</select>
						</label>
					)}
					<label className="filter-search">
						<span className="muted small">Search</span>
						<input
							value={filters.q}
							onChange={(e) => updateFilters({ q: e.target.value })}
							placeholder="id or title"
						/>
					</label>
					{hasActiveFilters && (
						<button type="button" className="button-quiet" onClick={clearFilters}>
							Clear filters
						</button>
					)}
				</div>
			</div>

			{filtered.length === 0 ? (
				<p className="empty">{emptyText}</p>
			) : (
				<ul className="list">
					{filtered.map((item) => {
						const incompleteDeps = item.dependencies.filter((d) => !d.complete)
						const completeDeps = item.dependencies.filter((d) => d.complete)
						return (
							<li key={`${item.project}/${item.file}`}>
								<div className="row-static issue-row">
									<div className="row-main">
										<a className="row-title row-title-wrap issue-title-link" href={href("issues", item.project, item.id)}>
											<span className="mono muted">{item.id}</span> {item.meta.title ?? item.file}
										</a>
										{item.meta.blockedBy?.trim() && (
											<div className="muted small issue-blocked">{item.meta.blockedBy.trim()}</div>
										)}
										<div className="row-sub issue-sub">
											{!fixedProject && (
												<a className="issue-project" href={href("projects", item.project, "issues")}>{item.project}</a>
											)}
											{item.type && <span className="issue-type">{item.type}</span>}
											{item.tags.length > 0 && (
												<span className="issue-tags">
													{item.tags.map((tag) => (
														<span key={tag} className="issue-tag">{tag}</span>
													))}
												</span>
											)}
											{item.inbox && (
												<a href={`${INBOX_URL}/e/${item.inbox}`} target="_blank" rel="noreferrer">
													inbox {item.inbox}
												</a>
											)}
											{item.oddAssignee && (
												<span className="issue-flag-odd">assigned to human in backlog</span>
											)}
											{incompleteDeps.length > 0 && (
												<span>
													blocked on{" "}
													{incompleteDeps.map((dep, i) => (
														<span key={dep.id}>
															{i > 0 && ", "}
															{dep.status === "missing" ? (
																<span className="mono">{dep.id} (missing)</span>
															) : (
																<>
																	<a className="mono" href={href("issues", item.project, dep.id)} title={dep.title ?? undefined}>
																		{dep.id}
																	</a>{" "}
																	({dep.status})
																</>
															)}
														</span>
													))}
												</span>
											)}
											{incompleteDeps.length === 0 && completeDeps.length > 0 && (
												<span>
													after{" "}
													{completeDeps.map((dep, i) => (
														<span key={dep.id}>
															{i > 0 && ", "}
															<a className="mono" href={href("issues", item.project, dep.id)} title={dep.title ?? undefined}>
																{dep.id}
															</a>
														</span>
													))}{" "}
													(done)
												</span>
											)}
											{item.parked && item.dispatchAfter && (
												<span>
													parked until {clock(item.dispatchAfter)}
													{item.meta.dispatchDeferReason ? ` (${item.meta.dispatchDeferReason})` : ""}
												</span>
											)}
											{item.lastRun && (
												<span>
													last run:{" "}
													<a href={href("runs", item.project, item.lastRun.name)}>
														{item.lastRun.agent} · {ago(item.lastRun.started)} ({item.lastRun.outcome})
													</a>
												</span>
											)}
										</div>
									</div>
									<div className="row-side issue-side">
										{item.oddAssignee && (
											<span className="badge badge-lost" title="Backlog item assigned to human; not counted as waiting">
												odd
											</span>
										)}
										{item.blocked && <span className="badge badge-lost">blocked</span>}
										{item.parked && <span className="badge badge-muted">parked</span>}
										<span className={`badge ${stateBadge(item.meta)}`}>{stateLabel(item.meta)}</span>
										{item.meta.severity && (
											<span className={severityClass(item.meta.severity)}>{item.meta.severity}</span>
										)}
										{item.priority !== null && <span className="muted small num" title="priority (0 most urgent)">P{item.priority}</span>}
										{item.size !== null && <span className="muted small num" title="size (story points)">{item.size} pt</span>}
									</div>
								</div>
							</li>
						)
					})}
				</ul>
			)}

			<p className="muted small">
				{filtered.length} shown · {openCount} open{hasClosed ? ` · ${issues.length} total` : ""}
			</p>
		</div>
	)
}

export function Issues() {
	const issues = useData<IssueRow[]>("/api/issues")
	if (issues.error) return <Problem error={issues.error} />
	if (!issues.data) return <Skeleton rows={8} />
	const forTiagoCount = issues.data.filter((i) => i.waitsOnTiago).length

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Issues</h1>
				<span className="muted num">
					{issues.data.length} open{forTiagoCount > 0 ? ` · ${forTiagoCount} for you` : ""}
				</span>
			</div>
			<IssueList issues={issues.data} />
		</div>
	)
}
