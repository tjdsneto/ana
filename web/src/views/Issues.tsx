import { useEffect, useMemo, useRef, useState } from "react"
import { INBOX_URL, type IssueLane, type IssueLaneColumn, type IssueLaneFilters, type IssueLanes, type IssueRow } from "../api"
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
	// A lane pill sets these three (server/src/files.ts `ISSUE_LANES`), and is lit while they are exactly its own:
	// the state is one of `states`, the assignee is (or with `not`, is not) one of `assignee.values`, and `waiting`
	// asks for a blockedBy line or none. Empty means any.
	states: string[]
	assignee: { not: boolean; values: string[] }
	waiting: "" | "yes" | "no"
	// Unmet dependencies (the Deps open filter) and a future dispatchAfter (Parked); each combines with the rest.
	blocked: boolean
	parked: boolean
	project: string
	openOnly: boolean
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

const ANY_ASSIGNEE = { not: false, values: [] as string[] }

export const EMPTY_FILTERS: Omit<IssueFilters, "openOnly"> = {
	states: [],
	assignee: ANY_ASSIGNEE,
	waiting: "",
	blocked: false,
	parked: false,
	project: "",
	severity: "",
	type: "",
	tag: "",
	priority: "",
	size: "",
	q: "",
	sort: "",
}

const WAITING_OPTIONS: { id: IssueFilters["waiting"]; label: string }[] = [
	{ id: "", label: "Any" },
	{ id: "yes", label: "Has a line" },
	{ id: "no", label: "No line" },
]

// Older links named a lane (lane=, or quick= with for-me for Human and in-review for In review), or quick=blocked
// or quick=parked. The herdr panel and the Now page link that way; such a link opens with that lane's filters set.
const LEGACY_QUICK_LANE: Record<string, IssueLane> = { "for-me": "human", "in-review": "review" }

function sameSet(a: string[], b: string[]): boolean {
	return a.length === b.length && a.every((value) => b.includes(value))
}

// Whether the page's filters are exactly a lane's, so its pill is lit. With no values, is and is not both mean any.
export function hasLaneFilters(filters: IssueFilters, lane: IssueLaneFilters): boolean {
	const notA = filters.assignee.values.length > 0 && filters.assignee.not
	const notB = lane.assignee.values.length > 0 && lane.assignee.not
	return sameSet(filters.states, lane.states)
		&& notA === notB
		&& sameSet(filters.assignee.values, lane.assignee.values)
		&& filters.waiting === lane.waiting
}

function laneFilters(lane: IssueLaneFilters): Pick<IssueFilters, "states" | "assignee" | "waiting"> {
	return { states: [...lane.states], assignee: { not: lane.assignee.not, values: [...lane.assignee.values] }, waiting: lane.waiting }
}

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
		// State, assignee and line read the frontmatter as server/src/files.ts `matchesLaneFilters` does, so a lane's
		// filters list the items the server counts in it.
		if (filters.states.length > 0 && !filters.states.includes(item.meta.state ?? "")) return false
		const { not, values } = filters.assignee
		if (values.length > 0 && values.includes((item.meta.assignee ?? "").trim()) === not) return false
		const hasLine = Boolean(item.meta.blockedBy?.trim())
		if (filters.waiting === "yes" && !hasLine) return false
		if (filters.waiting === "no" && hasLine) return false
		if (filters.blocked && !item.blocked) return false
		if (filters.parked && !item.parked) return false
		if (filters.project && item.project !== filters.project) return false
		if (filters.openOnly && !isOpenIssue(item)) return false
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

function listParam(raw: string | null): string[] {
	return (raw ?? "").split(",").map((v) => v.trim()).filter(Boolean)
}

export function parseIssueFilters(
	hash: string,
	defaultOpenOnly: boolean,
	fixedProject?: string,
	columns: IssueLaneColumn[] = [],
): IssueFilters {
	const params = readHashQuery(hash)
	const quick = params.get("quick") ?? ""
	const laneName = params.get("lane") ?? LEGACY_QUICK_LANE[quick] ?? quick
	const lane = columns.find((c) => c.lane === laneName)
	const legacyState = params.get("state")
	const states = legacyState === "open" || legacyState === "all" ? [] : listParam(legacyState)
	const notAssignee = params.get("not-assignee")
	const waiting = params.get("waiting")
	return {
		// A named lane sets its filters; a state, assignee or line in the same link wins over the lane's.
		...(lane ? laneFilters(lane.filters) : { states: [], assignee: ANY_ASSIGNEE, waiting: "" as const }),
		...(states.length > 0 ? { states } : {}),
		...(notAssignee !== null
			? { assignee: { not: true, values: listParam(notAssignee) } }
			: params.has("assignee") ? { assignee: { not: false, values: listParam(params.get("assignee")) } } : {}),
		...(waiting === "yes" || waiting === "no" ? { waiting } : {}),
		blocked: params.get("blocked") === "1" || quick === "blocked",
		parked: params.get("parked") === "1" || quick === "parked",
		project: fixedProject ? "" : (params.get("project") ?? ""),
		// Older links encoded the scope in State. Explicit open= wins on new links.
		openOnly: params.has("open") ? params.get("open") === "1" : legacyState === "open" || (legacyState === null && defaultOpenOnly),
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
	if (!fixedProject && filters.project) params.set("project", filters.project)
	if (filters.states.length > 0) params.set("state", filters.states.join(","))
	if (filters.openOnly !== (filters.states.length > 0 ? false : defaultOpenOnly)) {
		params.set("open", filters.openOnly ? "1" : "0")
	}
	if (filters.assignee.values.length > 0) {
		params.set(filters.assignee.not ? "not-assignee" : "assignee", filters.assignee.values.join(","))
	}
	if (filters.waiting) params.set("waiting", filters.waiting)
	if (filters.blocked) params.set("blocked", "1")
	if (filters.parked) params.set("parked", "1")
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

// A filter that takes several values, drawn like the selects beside it: the button shows what is chosen and opens
// the choices under it. With `onNot` (Assignee) it also turns "is one of" into "is none of".
function MultiPick({
	label,
	options,
	selected,
	onChange,
	not = false,
	onNot,
}: {
	label: string
	options: string[]
	selected: string[]
	onChange: (values: string[]) => void
	not?: boolean
	onNot?: (not: boolean) => void
}) {
	const ref = useRef<HTMLDetailsElement>(null)
	useEffect(() => {
		const close = (e: MouseEvent): void => {
			const el = ref.current
			if (el?.open && !el.contains(e.target as Node)) el.open = false
		}
		document.addEventListener("mousedown", close)
		return () => document.removeEventListener("mousedown", close)
	}, [])
	const shown = selected.length === 0 ? "All" : `${not ? "not " : ""}${selected.join(", ")}`
	const toggle = (value: string): void =>
		onChange(selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value])
	return (
		<div className="filter-field">
			<span className="muted small">{label}</span>
			<details ref={ref} className="filter-multi">
				<summary title={shown}>{shown}</summary>
				<div className="filter-multi-panel" role="group" aria-label={label}>
					{onNot && (
						<div className="filter-multi-mode">
							{([false, true] as const).map((value) => (
								<label key={String(value)} className="filter-check">
									<input type="radio" name={`${label}-mode`} checked={not === value} onChange={() => onNot(value)} />
									<span>{value ? "is not" : "is"}</span>
								</label>
							))}
						</div>
					)}
					{options.map((option) => (
						<label key={option} className="filter-check">
							<input type="checkbox" checked={selected.includes(option)} onChange={() => toggle(option)} />
							<span>{option}</span>
						</label>
					))}
				</div>
			</details>
		</div>
	)
}

// The values a multi filter offers: what the issues carry, what a lane names, and what the URL selected.
function choices(...lists: string[][]): string[] {
	return [...new Set(lists.flat().filter(Boolean))].sort()
}

const DEPS_TITLE = "Depends on an item that is not done yet"

export function IssueList({
	issues,
	columns = [],
	fixedProject,
	initialFilters,
}: {
	issues: IssueRow[]
	// The lanes from /api/issues/lanes: a pill each, in order.
	columns?: IssueLaneColumn[]
	fixedProject?: string
	initialFilters?: IssueFilters
}) {
	const hasClosed = issues.some((i) => !isOpenIssue(i))

	const [filters, setFilters] = useState<IssueFilters>(() => {
		if (initialFilters) return initialFilters
		const hash = typeof window !== "undefined" ? window.location.hash : ""
		return parseIssueFilters(hash, hasClosed, fixedProject, columns)
	})

	useEffect(() => {
		if (typeof window === "undefined") return
		const onHashChange = (): void => {
			setFilters(parseIssueFilters(window.location.hash, hasClosed, fixedProject, columns))
		}
		window.addEventListener("hashchange", onHashChange)
		return () => window.removeEventListener("hashchange", onHashChange)
	}, [hasClosed, fixedProject, columns])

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
	const stateChoices = useMemo(
		() => choices(states, columns.flatMap((c) => c.filters.states), filters.states),
		[states, columns, filters.states],
	)
	const assigneeChoices = useMemo(
		() => choices(
			issues.map((i) => (i.meta.assignee ?? "").trim()),
			columns.flatMap((c) => c.filters.assignee.values),
			filters.assignee.values,
		),
		[issues, columns, filters.assignee.values],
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
	// Pill counts are the server's lanes, the ones the herdr panel shows; a pill's filters list the same items.
	const quickCounts = useMemo(() => {
		const lanes: Partial<Record<IssueLane, number>> = {}
		let blocked = 0
		let parked = 0
		for (const item of quickScope) {
			if (item.lane) lanes[item.lane] = (lanes[item.lane] ?? 0) + 1
			if (item.blocked) blocked += 1
			if (item.parked) parked += 1
		}
		return { lanes, blocked, parked }
	}, [quickScope])

	const filtered = useMemo(() => filterIssues(sorted, filters), [sorted, filters])
	const hasActiveFilters = Boolean(
		filters.states.length > 0 ||
			filters.assignee.values.length > 0 ||
			filters.waiting ||
			filters.blocked ||
			filters.parked ||
			(!fixedProject && filters.project) ||
			filters.openOnly !== hasClosed ||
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
					{columns.map((column) => {
						const active = hasLaneFilters(filters, column.filters)
						return (
							<button
								key={column.lane}
								type="button"
								className={`chip${active ? " chip-active" : ""}`}
								aria-pressed={active}
								onClick={() => updateFilters(active ? { states: [], assignee: ANY_ASSIGNEE, waiting: "" } : laneFilters(column.filters))}
							>
								<span>{column.label}</span>
								<span className="chip-count num">{quickCounts.lanes[column.lane] ?? 0}</span>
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
								title={flag === "blocked" ? DEPS_TITLE : undefined}
								onClick={() => updateFilters(flag === "blocked" ? { blocked: !active } : { parked: !active })}
							>
								<span>{flag === "blocked" ? "Deps open" : "Parked"}</span>
								<span className="chip-count num">{quickCounts[flag]}</span>
							</button>
						)
					})}
				</div>

				<div className="filters" role="group" aria-label="Filter and sort issues">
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
									updateFilters({ openOnly, states: openOnly ? filters.states.filter((s) => !isClosedState(s)) : filters.states })
								}}
							/>
							<span>Open only</span>
						</label>
					)}
					<MultiPick
						label="State"
						options={stateChoices}
						selected={filters.states}
						onChange={(next) => updateFilters({ states: next, openOnly: filters.openOnly && !next.some(isClosedState) })}
					/>
					<MultiPick
						label="Assignee"
						options={assigneeChoices}
						selected={filters.assignee.values}
						not={filters.assignee.not}
						onChange={(values) => updateFilters({ assignee: { not: filters.assignee.not, values } })}
						onNot={(not) => updateFilters({ assignee: { not, values: filters.assignee.values } })}
					/>
					<label>
						<span className="muted small">Waiting line</span>
						<select value={filters.waiting} onChange={(e) => updateFilters({ waiting: e.target.value as IssueFilters["waiting"] })}>
							{WAITING_OPTIONS.map((opt) => (
								<option key={opt.id || "any"} value={opt.id}>{opt.label}</option>
							))}
						</select>
					</label>
					<label className="filter-check" title={DEPS_TITLE}>
						<input type="checkbox" checked={filters.blocked} onChange={(e) => updateFilters({ blocked: e.target.checked })} />
						<span>Deps open</span>
					</label>
					<label className="filter-check">
						<input type="checkbox" checked={filters.parked} onChange={(e) => updateFilters({ parked: e.target.checked })} />
						<span>Parked</span>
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

// The lanes the pills show, from the server that also feeds the herdr panel. `ready` once they loaded or failed:
// the list waits for them, so a `lane=` link opens with its pill's filters set. A failed load leaves no pills.
export function useIssueLanes(): { columns: IssueLaneColumn[]; ready: boolean } {
	const lanes = useData<IssueLanes>("/api/issues/lanes")
	const columns = useMemo(() => lanes.data?.columns ?? [], [lanes.data])
	return { columns, ready: Boolean(lanes.data || lanes.error) }
}

export function Issues() {
	const issues = useData<IssueRow[]>("/api/issues")
	const lanes = useIssueLanes()
	if (issues.error) return <Problem error={issues.error} />
	if (!issues.data || !lanes.ready) return <Skeleton rows={8} />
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
			<IssueList issues={issues.data} columns={lanes.columns} />
		</div>
	)
}
