import { useEffect, useMemo, useState } from "react"
import { INBOX_URL, type IssueLane, type IssueRow } from "../api"
import { ago, clock, formatHashWithQuery, href, Problem, readHashQuery, replaceHashQuery, Skeleton, useData } from "../lib"

// "" is the default order. Every other sort keeps the default order among items that tie on its key.
export type IssueSort = "" | "severity" | "priority" | "size" | "newest" | "last-run"

export const SORT_OPTIONS: { id: IssueSort; label: string }[] = [
	{ id: "", label: "Human first, then severity, priority, id (default)" },
	{ id: "severity", label: "Severity, highest first" },
	{ id: "priority", label: "Priority, P0 first" },
	{ id: "size", label: "Size, smallest first" },
	{ id: "newest", label: "Newest id first" },
	{ id: "last-run", label: "Last run, most recent first" },
]

const VALID_SORT = new Set<string>(SORT_OPTIONS.map((o) => o.id).filter(Boolean))

export interface IssueFilters {
	// The herdr panel's lane. The lane chips and the Lane select are this one filter, so either shows what the
	// other set.
	lane: IssueLane | ""
	// Each cuts across the lanes and combines with one; the Blocked and Parked chips and checkboxes toggle them.
	blocked: boolean
	parked: boolean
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
	// Not a filter: Clear filters keeps it.
	sort: IssueSort
}

export const EMPTY_FILTERS: Omit<IssueFilters, "openOnly"> = {
	lane: "",
	blocked: false,
	parked: false,
	project: "",
	state: "",
	assignee: "",
	severity: "",
	type: "",
	tag: "",
	priority: "",
	size: "",
	q: "",
	sort: "",
}

// The herdr Issues panel's columns, in its order and with its labels (server/src/files.ts `ISSUE_LANES`): each
// lists the open items the server put in that lane. Blocked and Parked follow as chips of their own.
const LANE_OPTIONS: { id: IssueLane; label: string }[] = [
	{ id: "ready", label: "Ready" },
	{ id: "human", label: "Human" },
	{ id: "in-progress", label: "In progress" },
	{ id: "waiting", label: "Waiting" },
	{ id: "review", label: "In review" },
	{ id: "shipping", label: "Shipping" },
	{ id: "backlog", label: "Backlog" },
]

const VALID_LANE = new Set<string>(LANE_OPTIONS.map((o) => o.id))

// Older links used quick= for one filter at a time: a lane (for-me was Human, in-review In review), Blocked or
// Parked. The herdr panel and the Now page linked that way; such a link still opens the same list.
const LEGACY_QUICK_LANE: Record<string, IssueLane> = { "for-me": "human", "in-review": "review" }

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

function severityRank(item: IssueRow): number {
	return SEVERITY_RANK[(item.meta.severity ?? "").toLowerCase()] ?? 4
}

// An unset or unreadable priority sorts after every set one.
function priorityRank(item: IssueRow): number {
	const raw = Number(item.meta.priority)
	return item.meta.priority && Number.isFinite(raw) ? raw : Number.POSITIVE_INFINITY
}

function byNumber(a: number, b: number): number {
	return a === b ? 0 : a < b ? -1 : 1
}

function defaultOrder(a: IssueRow, b: IssueRow): number {
	const tiagoDiff = (a.waitsOnTiago ? 0 : 1) - (b.waitsOnTiago ? 0 : 1)
	if (tiagoDiff !== 0) return tiagoDiff
	const closedDiff = (a.closed ? 1 : 0) - (b.closed ? 1 : 0)
	if (closedDiff !== 0) return closedDiff
	return byNumber(severityRank(a), severityRank(b))
		|| byNumber(priorityRank(a), priorityRank(b))
		|| a.id.localeCompare(b.id) || a.project.localeCompare(b.project)
}

const UNSET_LAST = Number.POSITIVE_INFINITY

// Each sort's key, ascending. Items it cannot rank (no size, no run) go last.
const SORT_KEYS: Record<Exclude<IssueSort, "">, (item: IssueRow) => number> = {
	severity: severityRank,
	priority: priorityRank,
	size: (item) => item.size ?? UNSET_LAST,
	newest: (item) => {
		const n = Number.parseInt(item.id, 10)
		return Number.isFinite(n) ? -n : UNSET_LAST
	},
	"last-run": (item) => {
		const started = item.lastRun?.started ? Date.parse(item.lastRun.started) : Number.NaN
		return Number.isFinite(started) ? -started : UNSET_LAST
	},
}

export function sortIssues(issues: IssueRow[], sort: IssueSort = ""): IssueRow[] {
	const ordered = [...issues].sort(defaultOrder)
	if (!sort) return ordered
	const key = SORT_KEYS[sort]
	// Array.prototype.sort is stable, so items that tie on the key keep the default order.
	return ordered.sort((a, b) => byNumber(key(a), key(b)))
}

function isOpenIssue(item: IssueRow): boolean {
	return !item.closed && item.meta.state !== "done"
}

export function filterIssues(issues: IssueRow[], filters: IssueFilters): IssueRow[] {
	const needle = filters.q.trim().toLowerCase()
	return issues.filter((item) => {
		if (filters.lane && item.lane !== filters.lane) return false
		if (filters.blocked && !item.blocked) return false
		if (filters.parked && !item.parked) return false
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
	const quick = params.get("quick") ?? ""
	const rawLane = params.get("lane") ?? LEGACY_QUICK_LANE[quick] ?? quick
	const legacyState = params.get("state")
	return {
		lane: VALID_LANE.has(rawLane) ? (rawLane as IssueLane) : "",
		blocked: params.get("blocked") === "1" || quick === "blocked",
		parked: params.get("parked") === "1" || quick === "parked",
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
		sort: VALID_SORT.has(params.get("sort") ?? "") ? (params.get("sort") as IssueSort) : "",
	}
}

export function buildFilterParams(filters: IssueFilters, defaultOpenOnly: boolean, fixedProject?: string): URLSearchParams {
	const params = new URLSearchParams()
	if (filters.lane) params.set("lane", filters.lane)
	if (filters.blocked) params.set("blocked", "1")
	if (filters.parked) params.set("parked", "1")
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
	if (filters.sort) params.set("sort", filters.sort)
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
		const next: IssueFilters = { ...EMPTY_FILTERS, openOnly: hasClosed, sort: filters.sort }
		setFilters(next)
		replaceHashQuery(buildFilterParams(next, hasClosed, fixedProject))
	}

	const sorted = useMemo(() => sortIssues(issues, filters.sort), [issues, filters.sort])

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
		const lanes = Object.fromEntries(LANE_OPTIONS.map(({ id }) => [id, 0])) as Record<IssueLane, number>
		let blocked = 0
		let parked = 0
		for (const item of quickScope) {
			if (item.lane) lanes[item.lane] += 1
			if (item.blocked) blocked += 1
			if (item.parked) parked += 1
		}
		return { lanes, blocked, parked }
	}, [quickScope])

	const filtered = useMemo(() => filterIssues(sorted, filters), [sorted, filters])
	const hasActiveFilters = Boolean(
		filters.lane ||
			filters.blocked ||
			filters.parked ||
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
			<div className="issue-controls">
				<div className="quick-filters" role="group" aria-label="Quick filters">
					{LANE_OPTIONS.map((opt) => {
						const active = filters.lane === opt.id
						return (
							<button
								key={opt.id}
								type="button"
								className={`chip${active ? " chip-active" : ""}`}
								aria-pressed={active}
								onClick={() => updateFilters({ lane: active ? "" : opt.id })}
							>
								<span>{opt.label}</span>
								<span className="chip-count num">{quickCounts.lanes[opt.id]}</span>
							</button>
						)
					})}
					{(["blocked", "parked"] as const).map((flag) => {
						const active = filters[flag]
						return (
							<button
								key={flag}
								type="button"
								className={`chip${active ? " chip-active" : ""}`}
								aria-pressed={active}
								onClick={() => updateFilters({ [flag]: !active })}
							>
								<span>{flag === "blocked" ? "Blocked" : "Parked"}</span>
								<span className="chip-count num">{quickCounts[flag]}</span>
							</button>
						)
					})}
				</div>

				<div className="filters" role="group" aria-label="Filter and sort issues">
					<label>
						<span className="muted small">Lane</span>
						<select value={filters.lane} onChange={(e) => updateFilters({ lane: e.target.value as IssueLane | "" })}>
							<option value="">All</option>
							{LANE_OPTIONS.map((opt) => (
								<option key={opt.id} value={opt.id}>{opt.label} ({quickCounts.lanes[opt.id]})</option>
							))}
						</select>
					</label>
					{(["blocked", "parked"] as const).map((flag) => (
						<label key={flag} className="filter-check">
							<input type="checkbox" checked={filters[flag]} onChange={(e) => updateFilters({ [flag]: e.target.checked })} />
							<span>{flag === "blocked" ? "Blocked" : "Parked"}</span>
						</label>
					))}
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
					<label>
						<span className="muted small">Sort</span>
						<select value={filters.sort} onChange={(e) => updateFilters({ sort: e.target.value as IssueSort })}>
							{SORT_OPTIONS.map((opt) => (
								<option key={opt.id || "default"} value={opt.id}>{opt.label}</option>
							))}
						</select>
					</label>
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
	// The herdr Issues panel's header words: what waits on an agent and what waits on Tiago.
	const readyCount = issues.data.filter((i) => i.lane === "ready").length
	const humanCount = issues.data.filter((i) => i.lane === "human").length

	return (
		<div className="stack">
			<div className="section-head">
				<h1>Issues</h1>
				<span className="muted num">
					{issues.data.length} open · {readyCount} ready · {humanCount} for human
				</span>
			</div>
			<IssueList issues={issues.data} />
		</div>
	)
}
