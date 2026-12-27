import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { type IssueLane, type IssueLaneColumn, type IssueRow, type ValuePick } from "../api"
import {
	EMPTY_FILTERS,
	IssueList,
	filterIssues,
	formatIssueHash,
	hasLaneFilters,
	parseIssueFilters,
	sortIssues,
	stateBadge,
	type IssueFilters,
} from "./Issues"

function row(overrides: Partial<IssueRow> & { id: string; project?: string; meta?: Record<string, string> }): IssueRow {
	const { id, project = "ana", meta = {}, ...rest } = overrides
	return {
		project,
		id,
		file: `${id}-item.md`,
		closed: false,
		lane: null,
		meta: { id, title: `Title ${id}`, state: "ready", assignee: "worker", ...meta },
		blocked: false,
		dependencies: [],
		parked: false,
		dispatchAfter: null,
		waitsOnTiago: false,
		inbox: null,
		oddAssignee: false,
		lastRun: null,
		activity: null,
		type: null,
		tags: [],
		priority: null,
		size: null,
		...rest,
	}
}

const emptyFilters = (overrides: Partial<IssueFilters> = {}): IssueFilters => ({
	...EMPTY_FILTERS,
	openOnly: false,
	...overrides,
})

// What /api/issues/lanes serves: server/src/files.ts ISSUE_LANES, copied so these tests read the page alone.
const is = (...values: string[]): ValuePick => ({ not: false, values })
const isNot = (...values: string[]): ValuePick => ({ not: true, values })
const NOT_AN_AGENT = isNot("human", "reviewer", "shipper")
const TAKEN_OR_READY = is("ready", "in-progress")
const COLUMNS: IssueLaneColumn[] = [
	{ lane: "ready", label: "Ready", words: "ready", filters: { state: is("ready"), assignee: NOT_AN_AGENT, waiting: "no" } },
	{ lane: "human", label: "Human", words: "for human", filters: { state: TAKEN_OR_READY, assignee: { not: false, values: ["human"] }, waiting: "" } },
	{ lane: "in-progress", label: "In progress", words: "in progress", filters: { state: is("in-progress"), assignee: NOT_AN_AGENT, waiting: "no" } },
	{ lane: "waiting", label: "Waiting", words: "waiting", filters: { state: TAKEN_OR_READY, assignee: { not: true, values: ["human"] }, waiting: "yes" } },
	{ lane: "review", label: "In review", words: "in review", filters: { state: TAKEN_OR_READY, assignee: { not: false, values: ["reviewer"] }, waiting: "no" } },
	{ lane: "shipping", label: "Shipping", words: "shipping", filters: { state: TAKEN_OR_READY, assignee: { not: false, values: ["shipper"] }, waiting: "no" } },
	{ lane: "backlog", label: "Backlog", words: "in backlog", filters: { state: is("backlog"), assignee: { not: false, values: [] }, waiting: "" } },
]
const preset = (lane: IssueLane): Pick<IssueFilters, "state" | "assignee" | "waiting"> => {
	const { filters } = COLUMNS.find((c) => c.lane === lane)!
	return { state: { ...filters.state, values: [...filters.state.values] }, assignee: { ...filters.assignee, values: [...filters.assignee.values] }, waiting: filters.waiting }
}

describe("Issues list logic and rendering", () => {
	const fixture: IssueRow[] = [
		row({
			id: "0001",
			project: "ana",
			meta: { id: "0001", title: "Critical blocked", state: "ready", assignee: "worker", severity: "critical", priority: "2" },
			lane: "ready",
			blocked: true,
			dependencies: [{ id: "0099", complete: false, status: "open", title: "Dep 0099" }],
		}),
		row({
			id: "0002",
			project: "agent-tools",
			meta: { id: "0002", title: "Waiting on Tiago", state: "ready", assignee: "human", severity: "low", inbox: "ib-uw6y" },
			lane: "human",
			waitsOnTiago: true,
			inbox: "ib-uw6y",
		}),
		row({
			id: "0003",
			project: "beta",
			meta: { id: "0003", title: "Parked item", state: "ready", assignee: "worker", severity: "high", priority: "1", dispatchDeferReason: "dirty" },
			lane: "ready",
			parked: true,
			dispatchAfter: "2099-01-01T12:00:00Z",
		}),
		row({
			id: "0004",
			project: "ana",
			meta: { id: "0004", title: "In review item", state: "ready", assignee: "reviewer", severity: "medium" },
			lane: "review",
			lastRun: { agent: "worker", name: "20261209-100000-worker", started: "2026-12-09T10:00:00Z", outcome: "finished" },
		}),
		row({
			id: "0005",
			project: "am-videos",
			meta: { id: "0005", title: "Backlog human", state: "backlog", assignee: "human", severity: "high" },
			lane: "backlog",
			oddAssignee: true,
		}),
	]

	it("sorts waits-on-Tiago first, then severity, priority, and id", () => {
		const ordered = sortIssues(fixture)
		expect(ordered.map((i) => `${i.project}/${i.id}`)).toEqual([
			"agent-tools/0002",
			"ana/0001",
			"beta/0003",
			"am-videos/0005",
			"ana/0004",
		])
	})

	it("sorts by the chosen key, keeping the default order among ties and unranked items last", () => {
		const items = [
			row({ id: "0030", meta: { severity: "low", priority: "1" }, size: 3, lastRun: { agent: "worker", name: "r1", started: "2026-12-20T10:00:00Z", outcome: "finished" } }),
			row({ id: "0031", meta: { severity: "high" }, size: null, lastRun: null }),
			row({ id: "0032", meta: { severity: "high", priority: "0" }, size: 1, lastRun: { agent: "worker", name: "r2", started: "2026-12-22T10:00:00Z", outcome: "finished" } }),
			row({ id: "0033", meta: { severity: "low" }, size: 3, waitsOnTiago: true, lastRun: null }),
		]
		const ids = (sort: Parameters<typeof sortIssues>[1]) => sortIssues(items, sort).map((i) => i.id)
		expect(ids("")).toEqual(["0033", "0032", "0031", "0030"])
		expect(ids("severity")).toEqual(["0032", "0031", "0033", "0030"])
		expect(ids("priority")).toEqual(["0032", "0030", "0033", "0031"])
		// 0033 and 0030 tie on size 3: the default order puts 0033 (human) first. No size goes last.
		expect(ids("size")).toEqual(["0032", "0033", "0030", "0031"])
		expect(ids("newest")).toEqual(["0033", "0032", "0031", "0030"])
		expect(ids("last-run")).toEqual(["0032", "0030", "0033", "0031"])
	})

	it("keeps the sort in the URL, drops an unknown one, and names the default order on the page", () => {
		const hash = formatIssueHash("#/issues", emptyFilters({ sort: "last-run" }), false)
		expect(hash).toContain("sort=last-run")
		expect(parseIssueFilters(hash, false)).toEqual(emptyFilters({ sort: "last-run" }))
		expect(parseIssueFilters("#/issues?sort=bogus", false).sort).toBe("")
		expect(formatIssueHash("#/issues", emptyFilters(), false)).not.toContain("sort=")
		const markup = renderToStaticMarkup(<IssueList issues={[row({ id: "0040" })]} />)
		expect(markup).toContain("<span class=\"muted small\">Sort</span>")
		expect(markup).toContain('<option value="" selected="">Human first, then severity, priority, id (default)</option>')
	})

	it("filters by State, Assignee, Waiting line, Deps open, Parked, dropdowns, and search", () => {
		const ids = (patch: Partial<IssueFilters>) => filterIssues(fixture, emptyFilters(patch)).map((i) => i.id)
		expect(ids({ state: is("backlog") })).toEqual(["0005"])
		expect(ids({ state: is("ready", "backlog") })).toEqual(["0001", "0002", "0003", "0004", "0005"])
		expect(ids({ assignee: { not: false, values: ["human"] } })).toEqual(["0002", "0005"])
		expect(ids({ assignee: { not: true, values: ["human", "reviewer"] } })).toEqual(["0001", "0003"])
		// "is not" with nothing picked is no filter.
		expect(ids({ assignee: { not: true, values: [] } })).toEqual(["0001", "0002", "0003", "0004", "0005"])
		expect(ids({ blocked: true })).toEqual(["0001"])
		expect(ids({ parked: true })).toEqual(["0003"])
		expect(ids({ project: is("ana"), severity: is("medium") })).toEqual(["0004"])
		expect(ids({ q: "tiago" })).toEqual(["0002"])
		const lines = [
			row({ id: "0020", meta: { state: "in-progress", blockedBy: "waits on 0019" } }),
			row({ id: "0021", meta: { state: "in-progress", blockedBy: "   " } }),
			row({ id: "0022", meta: { state: "in-progress" } }),
		]
		expect(filterIssues(lines, emptyFilters({ waiting: "yes" })).map((i) => i.id)).toEqual(["0020"])
		expect(filterIssues(lines, emptyFilters({ waiting: "no" })).map((i) => i.id)).toEqual(["0021", "0022"])
	})

	it("gives each pill filters that list the items the server counts in its lane", () => {
		expect(filterIssues(fixture, emptyFilters(preset("ready"))).map((i) => i.id)).toEqual(["0001", "0003"])
		expect(filterIssues(fixture, emptyFilters(preset("human"))).map((i) => i.id)).toEqual(["0002"])
		expect(filterIssues(fixture, emptyFilters(preset("review"))).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters(preset("backlog"))).map((i) => i.id)).toEqual(["0005"])
		// The edges: a line moves a ready or taken item to Waiting, unless it is the human's; the human's taken
		// items stay under Human.
		const edges = [
			row({ id: "0030", meta: { state: "ready", assignee: "worker", blockedBy: "waits on 0029" } }),
			row({ id: "0031", meta: { state: "ready", assignee: "reviewer", blockedBy: "waits on CI" } }),
			row({ id: "0032", meta: { state: "in-progress", assignee: "human" } }),
			row({ id: "0033", meta: { state: "ready", assignee: "human", blockedBy: "waits on Jéssika" } }),
			row({ id: "0034", meta: { state: "in-progress", assignee: "interactive-session" } }),
			row({ id: "0035", meta: { state: "ready", assignee: "shipper" } }),
		]
		const lane = (id: string) => COLUMNS.filter((c) => filterIssues(edges, emptyFilters(preset(c.lane))).some((i) => i.id === id)).map((c) => c.lane)
		expect(lane("0030")).toEqual(["waiting"])
		expect(lane("0031")).toEqual(["waiting"])
		expect(lane("0032")).toEqual(["human"])
		expect(lane("0033")).toEqual(["human"])
		expect(lane("0034")).toEqual(["in-progress"])
		expect(lane("0035")).toEqual(["shipping"])
		// Every open state, assignee and line lands under exactly one pill; split lands under none.
		const grid: IssueRow[] = []
		for (const state of ["backlog", "ready", "in-progress", "split"]) {
			for (const assignee of ["", "worker", "project-manager", "interactive-session", "human", "reviewer", "shipper"]) {
				for (const blockedBy of ["", "waits on x"]) grid.push(row({ id: `${state}/${assignee}/${blockedBy}`, meta: { state, assignee, blockedBy } }))
			}
		}
		for (const item of grid) {
			const hits = COLUMNS.filter((c) => filterIssues([item], emptyFilters(preset(c.lane))).length === 1)
			expect([item.id, hits.length]).toEqual([item.id, item.meta.state === "split" ? 0 : 1])
		}
	})

	it("opens a lane link with that pill's filters, and lets the link's own filters win", () => {
		for (const column of COLUMNS) {
			expect(parseIssueFilters(`#/projects/ana/issues?lane=${column.lane}`, true, "ana", COLUMNS)).toMatchObject(preset(column.lane))
			// Older quick= links open the same filters.
			expect(parseIssueFilters(`#/projects/ana/issues?quick=${column.lane}`, true, "ana", COLUMNS)).toMatchObject(preset(column.lane))
		}
		expect(parseIssueFilters("#/issues?quick=for-me", true, undefined, COLUMNS)).toMatchObject(preset("human"))
		expect(parseIssueFilters("#/issues?quick=in-review", true, undefined, COLUMNS)).toMatchObject(preset("review"))
		expect(parseIssueFilters("#/issues?quick=blocked", true, undefined, COLUMNS)).toMatchObject({ state: is(), blocked: true, parked: false })
		expect(parseIssueFilters("#/issues?quick=parked", true, undefined, COLUMNS)).toMatchObject({ state: is(), blocked: false, parked: true })
		expect(parseIssueFilters("#/issues?lane=bogus", true, undefined, COLUMNS)).toMatchObject({ state: is(), assignee: { values: [] }, waiting: "" })
		// Without the lanes (the server did not answer) a lane link sets nothing rather than guessing.
		expect(parseIssueFilters("#/issues?lane=human", true)).toMatchObject({ state: is(), assignee: { values: [] }, waiting: "" })
		expect(parseIssueFilters("#/issues?lane=human&state=in-progress", true, undefined, COLUMNS)).toMatchObject({
			state: is("in-progress"),
			assignee: { not: false, values: ["human"] },
		})
		expect(parseIssueFilters("#/issues?lane=ready&not-assignee=human&waiting=yes", true, undefined, COLUMNS)).toMatchObject({
			state: is("ready"),
			assignee: { not: true, values: ["human"] },
			waiting: "yes",
		})
	})

	it("lights a pill only while the filters are exactly its own", () => {
		const human = COLUMNS.find((c) => c.lane === "human")!.filters
		const backlog = COLUMNS.find((c) => c.lane === "backlog")!.filters
		expect(hasLaneFilters(emptyFilters(preset("human")), human)).toBe(true)
		// The same values in another order still match.
		expect(hasLaneFilters(emptyFilters({ ...preset("human"), state: is("in-progress", "ready") }), human)).toBe(true)
		expect(hasLaneFilters(emptyFilters({ ...preset("human"), state: is("ready") }), human)).toBe(false)
		expect(hasLaneFilters(emptyFilters({ ...preset("human"), waiting: "yes" }), human)).toBe(false)
		expect(hasLaneFilters(emptyFilters({ ...preset("human"), assignee: { not: true, values: ["human"] } }), human)).toBe(false)
		// Backlog's "any assignee" matches "is not" with nothing picked.
		expect(hasLaneFilters(emptyFilters({ state: is("backlog"), assignee: { not: true, values: [] } }), backlog)).toBe(true)
		// Deps open, Parked and the other filters narrow a pill without turning it off.
		expect(hasLaneFilters(emptyFilters({ ...preset("human"), blocked: true, q: "x" }), human)).toBe(true)
		expect(hasLaneFilters(emptyFilters(), backlog)).toBe(false)
	})

	it("round-trips filters in the URL hash across navigation and reload", () => {
		const human = emptyFilters({ ...preset("human"), project: is("agent-tools"), q: "a/b" })
		const saved = formatIssueHash("#/issues", human, false)
		expect(saved).toBe("#/issues?project=agent-tools&state=ready,in-progress&assignee=human&q=a%2Fb")
		expect(parseIssueFilters(saved, false)).toEqual(human)

		const ready = emptyFilters({ ...preset("ready"), blocked: true, parked: true, project: is("ignored") })
		const projectHash = formatIssueHash("#/projects/ana/issues", ready, true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?state=ready&not-assignee=human,reviewer,shipper&waiting=no&blocked=1&parked=1")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual({ ...ready, project: is() })
	})

	it("shows blockedBy under the title and leaves a row without it unchanged", () => {
		const html = renderToStaticMarkup(<IssueList issues={[
			row({ id: "0211", meta: { title: "Waiting item", blockedBy: "inbox ib-x1 — which source" } }),
			row({ id: "0212", meta: { title: "Plain item" } }),
		]} initialFilters={emptyFilters()} />)
		expect(html).toContain("inbox ib-x1 — which source")
		expect(html).toContain("Plain item")
		expect(html).not.toContain("Plain item</a><div className=\"muted small issue-blocked\">")
	})

	it("preserves old scope links and combines Open only with a real state", () => {
		expect(parseIssueFilters("#/issues?state=open", false)).toMatchObject({ openOnly: true, state: is() })
		expect(parseIssueFilters("#/issues?state=all", true)).toMatchObject({ openOnly: false, state: is() })
		expect(parseIssueFilters("#/issues?state=done", true)).toMatchObject({ openOnly: false, state: is("done") })
		const filters = emptyFilters({ openOnly: true, state: is("ready") })
		const hash = formatIssueHash("#/issues", filters, true)
		expect(hash).toBe("#/issues?state=ready&open=1")
		expect(parseIssueFilters(hash, true)).toEqual(filters)
		const issues = [fixture[0]!, row({ id: "0006", closed: true })]
		expect(filterIssues(issues, filters).map((item) => item.id)).toEqual(["0001"])
		// "is none of" a state keeps Open only as it was: excluding backlog still hides closed items.
		const notBacklog = emptyFilters({ openOnly: true, state: isNot("backlog") })
		expect(formatIssueHash("#/issues", notBacklog, true)).toBe("#/issues?not-state=backlog")
		expect(parseIssueFilters("#/issues?not-state=backlog", true)).toEqual(notBacklog)
		expect(filterIssues(issues, notBacklog).map((item) => item.id)).toEqual(["0001"])
		const html = renderToStaticMarkup(<IssueList issues={issues} fixedProject="ana" initialFilters={filters} />)
		expect(html).toContain("Open only")
		expect(html).not.toContain('value="open"')
	})

	it("distinguishes an empty project from an unmatched filter", () => {
		const empty = renderToStaticMarkup(<IssueList issues={[]} fixedProject="ana" />)
		expect(empty).toContain("No issues yet.")
		const unmatched = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters({ q: "absent" })} />)
		expect(unmatched).toContain("No issues match.</p>")
	})

	it("says deps open for an unmet dependency, in the badge and under the title, and never blocked", () => {
		const html = renderToStaticMarkup(<IssueList issues={[
			row({
				id: "0636",
				meta: { title: "Waits for the pilot", state: "ready", assignee: "worker" },
				lane: "ready",
				blocked: true,
				dependencies: [{ id: "0634", complete: false, status: "open", title: "Pilot" }],
			}),
			row({ id: "0637", meta: { title: "Free to start", state: "ready", assignee: "worker" }, lane: "ready" }),
		]} initialFilters={emptyFilters()} />)
		const list = html.slice(html.indexOf('class="row-static issue-row"'))
		expect(list.match(/>deps open</g)).toHaveLength(1)
		expect(list.replace(/<[^>]+>/g, "")).toContain("depends on 0634 (open)")
		expect(list.replace(/<[^>]+>/g, "")).not.toMatch(/blocked/i)
	})

	it("renders rows with Tiago first, severity, inbox/deps/parked/lastRun, and drops repeated filenames", () => {
		const html = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters()} />)
		expect(html.indexOf("0002")).toBeLessThan(html.indexOf("0001"))
		expect(html).toContain("for you")
		expect(html).toContain("ib-uw6y")
		expect(html).toContain("depends on")
		expect(html).toContain("0099")
		expect(html).toContain("parked until")
		expect(html).toContain("last run:")
		expect(html).toContain("assigned to human in backlog")
		expect(html).toContain("critical")
		expect(html).not.toContain("0002-item.md")

		const forMeHtml = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters(preset("human"))} />)
		expect(forMeHtml).toContain("0002")
		expect(forMeHtml).not.toContain("0001")
		expect(forMeHtml).not.toContain("0005")

		const projectHtml = renderToStaticMarkup(<IssueList issues={fixture.filter((i) => i.project === "ana")} fixedProject="ana" initialFilters={emptyFilters()} />)
		expect(projectHtml).not.toContain(">Project<")
		expect(projectHtml).toContain("0001")
		expect(projectHtml).toContain("0004")
	})
})

describe("Issues metadata: type, tags, priority and size", () => {
	// 0101 has a tag from a project's label catalog (component-web) and an older one outside it (visual).
	const meta: IssueRow[] = [
		row({ id: "0101", project: "ana", type: "feature", tags: ["component-web", "visual"], priority: 0, size: 5, meta: { priority: "0", size: "5" } }),
		row({ id: "0102", project: "ana", type: "bug", tags: ["visual"], priority: 2, size: 13, meta: { priority: "2", size: "13" } }),
		row({ id: "0103", project: "am-videos", type: "task", tags: ["desktop"], priority: 4, size: 1, meta: { priority: "4", size: "1" } }),
		// An item from before 0099: none of the fields.
		row({ id: "0104", project: "am-videos", meta: { severity: "low" } }),
	]

	it("renders each field on the row, priority 0 included, and nothing for an item without them", () => {
		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters()} />)
		expect(html).toContain('<span class="issue-type">feature</span>')
		expect(html).toContain('<span class="issue-tag">component-web</span>')
		expect(html).toContain('<span class="issue-tag">visual</span>')
		expect(html).toContain(">P0</span>")
		expect(html).toContain(">5 pt</span>")
		expect(html).toContain(">13 pt</span>")

		const old = renderToStaticMarkup(<IssueList issues={[meta[3]!]} initialFilters={emptyFilters()} />)
		expect(old).not.toContain("issue-type")
		expect(old).not.toContain("issue-tag")
		expect(old).not.toMatch(/>P\d/)
		expect(old).not.toContain(" pt</span>")
		// No metadata on any issue: the four selects stay out of the way.
		expect(old).not.toContain(">Type<")
		expect(old).not.toContain(">Tag<")
		expect(old).not.toContain(">Priority<")
		expect(old).not.toContain(">Size<")
	})

	it("offers what the issues carry: catalog and legacy tags, priorities from 0, sizes in order", () => {
		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters()} />)
		for (const label of [">Type<", ">Tag<", ">Priority<", ">Size<"]) expect(html).toContain(label)
		const box = (label: string) => `<input type="checkbox"/><span>${label}</span>`
		expect(html).toContain(box("component-web"))
		expect(html).toContain(box("visual"))
		expect(html).toContain(box("desktop"))
		expect(html).toContain(box("P0"))
		const priorities = [...html.matchAll(/<input type="checkbox"\/><span>P(\d)<\/span>/g)].map((m) => m[1])
		expect(priorities).toEqual(["0", "2", "4"])
		const sizes = [...html.matchAll(/<input type="checkbox"\/><span>(\d+) pt<\/span>/g)].map((m) => m[1])
		expect(sizes).toEqual(["1", "5", "13"])
		const types = [...html.matchAll(/<input type="checkbox"\/><span>(bug|enhancement|feature|task|epic)<\/span>/g)].map((m) => m[1])
		expect(types).toEqual(["bug", "feature", "task"])
		// Every value filter can say "is none of".
		for (const label of ["Project", "State", "Assignee", "Severity", "Type", "Tag", "Priority", "Size"]) {
			expect(html).toContain(`<input type="radio" name="${label}-mode"/><span>is not</span>`)
		}
	})

	it("filters by each field, priority 0 included, and leaves an item without the field out", () => {
		const ids = (patch: Partial<IssueFilters>) => filterIssues(meta, emptyFilters(patch)).map((i) => i.id)
		expect(ids({ type: is("bug") })).toEqual(["0102"])
		expect(ids({ tag: is("component-web") })).toEqual(["0101"])
		expect(ids({ tag: is("visual") })).toEqual(["0101", "0102"])
		expect(ids({ priority: is("0") })).toEqual(["0101"])
		expect(ids({ priority: is("4") })).toEqual(["0103"])
		expect(ids({ size: is("13") })).toEqual(["0102"])
		expect(ids({ size: is("1") })).toEqual(["0103"])
		expect(ids({ tag: is("visual"), priority: is("2"), project: is("ana") })).toEqual(["0102"])
		expect(ids({ tag: is("visual"), type: is("task") })).toEqual([])
		// Several values are any of them; "is none of" keeps the items without the field.
		expect(ids({ priority: is("0", "4") })).toEqual(["0101", "0103"])
		expect(ids({ priority: isNot("0", "4") })).toEqual(["0102", "0104"])
		expect(ids({ size: isNot("13") })).toEqual(["0101", "0103", "0104"])
		expect(ids({ type: isNot("bug", "feature") })).toEqual(["0103", "0104"])
		expect(ids({ tag: isNot("visual") })).toEqual(["0103", "0104"])
		expect(ids({ tag: is("visual", "desktop") })).toEqual(["0101", "0102", "0103"])
		expect(ids({ project: isNot("ana") })).toEqual(["0103", "0104"])
		expect(ids({ severity: isNot("low") })).toEqual(["0101", "0102", "0103"])
		expect(ids({ state: isNot("ready") })).toEqual([])

		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters({ priority: is("0") })} />)
		expect(html).toContain("0101")
		expect(html).not.toContain("0102")
		expect(html).toContain('<summary title="P0">P0</summary>')
		expect(html).toContain('<input type="checkbox" checked=""/><span>P0</span>')
		expect(html).toContain("Clear filters")
	})

	it("round-trips the new filters through the URL beside the existing ones", () => {
		const filters = emptyFilters({ blocked: true, project: is("ana"), state: is("ready"), severity: is("high"), type: is("bug"), tag: is("component-web"), priority: is("0"), size: is("13"), q: "x" })
		const hash = formatIssueHash("#/issues", filters, false)
		expect(hash).toBe("#/issues?project=ana&state=ready&blocked=1&severity=high&type=bug&tag=component-web&priority=0&size=13&q=x")
		expect(parseIssueFilters(hash, false)).toEqual(filters)

		const projectFilters = emptyFilters({ openOnly: true, tag: is("visual"), priority: is("0") })
		const projectHash = formatIssueHash("#/projects/ana/issues", projectFilters, true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?tag=visual&priority=0")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual(projectFilters)
		// "is none of" writes not-<key>; several values are a comma list.
		const negative = emptyFilters({ state: isNot("backlog", "split"), tag: isNot("visual"), priority: is("0", "1"), size: isNot("13") })
		const negativeHash = formatIssueHash("#/issues", negative, false)
		expect(negativeHash).toBe("#/issues?not-state=backlog,split&not-tag=visual&priority=0,1&not-size=13")
		expect(parseIssueFilters(negativeHash, false)).toEqual(negative)
		// A link without them parses to unset, so older links keep their meaning.
		expect(parseIssueFilters("#/issues?severity=low", false)).toMatchObject({ severity: is("low"), type: is(), tag: is(), priority: is(), size: is() })
		// A tag in the URL that no issue carries stays selected rather than silently dropped.
		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters({ tag: is("scope-gone") })} />)
		expect(html).toContain('<input type="checkbox" checked=""/><span>scope-gone</span>')
		expect(html).toContain("No issues match.")
	})
})

describe("Issues page top", () => {
	it("shows the herdr panel's lanes in its order and labels, then Deps open and Parked, each with its count", () => {
		const markup = renderToStaticMarkup(<IssueList fixedProject="ana" columns={COLUMNS} issues={[
			row({ id: "0001", meta: { state: "in-progress" }, lane: "in-progress" }),
			row({ id: "0002", meta: { state: "in-progress", blockedBy: "Tiago approves the take" }, lane: "waiting" }),
			row({ id: "0003", meta: { assignee: "human" }, lane: "human", waitsOnTiago: true, inbox: "ib-top" }),
			row({ id: "0004", meta: { assignee: "reviewer" }, lane: "review", blocked: true }),
			row({ id: "0005", lane: "ready", parked: true }),
			row({ id: "0006", meta: { assignee: "shipper" }, lane: "shipping" }),
			row({ id: "0007", meta: { state: "backlog" }, lane: "backlog" }),
			row({ id: "0008", meta: { state: "backlog" }, lane: "backlog" }),
		]} />)
		expect(markup).not.toContain("issue-activity")
		expect(markup).not.toContain("<h2>")
		expect(markup.indexOf("Quick filters")).toBeLessThan(markup.indexOf('href="#/issues/ana/0001"'))
		const chips = [...markup.matchAll(/<span>([^<]+)<\/span><span class="chip-count num">(\d+)<\/span>/g)].map((m) => `${m[1]} ${m[2]}`)
		expect(chips).toEqual(["Ready 1", "Human 1", "In progress 1", "Waiting 1", "In review 1", "Shipping 1", "Backlog 2", "Deps open 1", "Parked 1"])
		// The dependency filter says what it means: an open dependency, not a waiting line.
		expect(markup).toContain('title="Depends on an item that is not done yet"')
		expect(markup).not.toContain(">Blocked<")
		// There is no Lane filter: a pill sets State, Assignee and Waiting line instead.
		expect(markup).not.toContain(">Lane<")
		expect(markup).toContain('<span class="muted small">State</span>')
		expect(markup).toContain('<span class="muted small">Assignee</span>')
		expect(markup).toContain('<span class="muted small">Waiting line</span>')
		expect(markup).toContain('/e/ib-top"')
	})

	it("shows an active pill's filters in the controls below", () => {
		const markup = renderToStaticMarkup(<IssueList fixedProject="ana" columns={COLUMNS} issues={[
			row({ id: "0001", meta: { assignee: "human" }, lane: "human", waitsOnTiago: true, blocked: true }),
			row({ id: "0002", meta: { assignee: "human" }, lane: "human", waitsOnTiago: true }),
			row({ id: "0003", lane: "ready" }),
		]} initialFilters={emptyFilters({ ...preset("human"), blocked: true })} />)
		expect(markup).toContain('<button type="button" class="chip chip-active" aria-pressed="true"><span>Human</span>')
		expect(markup).toContain('<button type="button" class="chip" aria-pressed="false"><span>Ready</span>')
		// State and Assignee show the pill's values; Waiting line shows Any.
		expect(markup).toContain('<summary title="ready, in-progress">ready, in-progress</summary>')
		expect(markup).toContain('<summary title="human">human</summary>')
		expect(markup).toMatch(/<input type="checkbox" checked=""\/><span>in-progress<\/span>/)
		expect(markup).toMatch(/<input type="radio" name="Assignee-mode" checked=""\/><span>is<\/span>/)
		expect(markup).toContain('<option value="" selected="">Any</option>')
		expect(markup).toContain('<input type="checkbox" checked=""/><span>Deps open</span>')
		expect(markup).toContain('<input type="checkbox"/><span>Parked</span>')
		expect(markup).toContain('href="#/issues/ana/0001"')
		expect(markup).not.toContain('href="#/issues/ana/0002"')
		expect(markup).not.toContain('href="#/issues/ana/0003"')
		expect(markup).toContain("Clear filters")
	})

	it("draws a queued issue unlike one an agent is on, one that waits on Tiago, or the backlog", () => {
		const metas: Record<string, string>[] = [{ state: "ready", assignee: "worker" }, { state: "in-progress", assignee: "worker" }, { state: "ready", assignee: "human" }, { state: "backlog" }]
		expect(metas.map(stateBadge)).toEqual(["badge-ready", "badge-running", "badge-failed", "badge-muted"])
	})

	it("shows an is-not assignee and a waiting line from the Waiting pill", () => {
		const markup = renderToStaticMarkup(<IssueList fixedProject="ana" columns={COLUMNS} issues={[
			row({ id: "0001", meta: { state: "in-progress", blockedBy: "waits on 0002" }, lane: "waiting" }),
		]} initialFilters={emptyFilters(preset("waiting"))} />)
		expect(markup).toContain('<button type="button" class="chip chip-active" aria-pressed="true"><span>Waiting</span>')
		expect(markup).toContain('<summary title="not human">not human</summary>')
		expect(markup).toMatch(/<input type="radio" name="Assignee-mode" checked=""\/><span>is not<\/span>/)
		expect(markup).toContain('<option value="yes" selected="">')
		expect(markup).toContain('href="#/issues/ana/0001"')
	})
})
