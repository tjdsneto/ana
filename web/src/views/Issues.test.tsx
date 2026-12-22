import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { type IssueRow } from "../api"
import {
	EMPTY_FILTERS,
	IssueList,
	filterIssues,
	formatIssueHash,
	parseIssueFilters,
	sortIssues,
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

	it("filters by the server's lane, Blocked, Parked, dropdowns, and search", () => {
		expect(filterIssues(fixture, emptyFilters({ lane: "human" })).map((i) => i.id)).toEqual(["0002"])
		expect(filterIssues(fixture, emptyFilters({ blocked: true })).map((i) => i.id)).toEqual(["0001"])
		expect(filterIssues(fixture, emptyFilters({ parked: true })).map((i) => i.id)).toEqual(["0003"])
		expect(filterIssues(fixture, emptyFilters({ lane: "review" })).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters({ lane: "ready" })).map((i) => i.id)).toEqual(["0001", "0003"])
		expect(filterIssues(fixture, emptyFilters({ lane: "backlog" })).map((i) => i.id)).toEqual(["0005"])
		// The page reads the lane the server set and does not work one out from the frontmatter: which lane an item
		// is in is server/src/files.ts `issueLane`, tested there.
		const held = [
			row({ id: "0020", meta: { state: "in-progress", assignee: "worker" }, lane: "waiting" }),
			row({ id: "0021", meta: { state: "in-progress", assignee: "worker" }, lane: "in-progress" }),
			row({ id: "0022", meta: { state: "ready", assignee: "shipper" }, lane: "shipping" }),
			row({ id: "0023", meta: { state: "split" } }),
		]
		expect(filterIssues(held, emptyFilters({ lane: "waiting" })).map((i) => i.id)).toEqual(["0020"])
		expect(filterIssues(held, emptyFilters({ lane: "in-progress" })).map((i) => i.id)).toEqual(["0021"])
		expect(filterIssues(held, emptyFilters({ lane: "shipping" })).map((i) => i.id)).toEqual(["0022"])
		for (const lane of ["ready", "human", "in-progress", "waiting", "review", "shipping", "backlog"] as const) {
			expect(parseIssueFilters(`#/projects/ana/issues?lane=${lane}`, true, "ana")).toMatchObject({ lane })
			// Older quick= links, the herdr panel's and the Now page's among them, open the same lane.
			expect(parseIssueFilters(`#/projects/ana/issues?quick=${lane}`, true, "ana")).toMatchObject({ lane })
		}
		expect(parseIssueFilters("#/issues?quick=for-me", true)).toMatchObject({ lane: "human" })
		expect(parseIssueFilters("#/issues?quick=in-review", true)).toMatchObject({ lane: "review" })
		expect(parseIssueFilters("#/issues?quick=blocked", true)).toMatchObject({ lane: "", blocked: true, parked: false })
		expect(parseIssueFilters("#/issues?quick=parked", true)).toMatchObject({ lane: "", blocked: false, parked: true })
		expect(parseIssueFilters("#/issues?lane=bogus", true)).toMatchObject({ lane: "" })
		// Blocked and Parked combine with a lane: a ready item that is also blocked.
		expect(filterIssues(fixture, emptyFilters({ lane: "ready", blocked: true })).map((i) => i.id)).toEqual(["0001"])
		expect(filterIssues(fixture, emptyFilters({ lane: "ready", parked: true })).map((i) => i.id)).toEqual(["0003"])
		expect(filterIssues(fixture, emptyFilters({ lane: "human", blocked: true })).map((i) => i.id)).toEqual([])
		expect(filterIssues(fixture, emptyFilters({ project: "ana", severity: "medium" })).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters({ q: "tiago" })).map((i) => i.id)).toEqual(["0002"])
	})

	it("round-trips filters in the URL hash across navigation and reload", () => {
		const saved = formatIssueHash("#/issues", emptyFilters({ lane: "human", project: "agent-tools", q: "a/b" }), false)
		expect(saved).toBe("#/issues?lane=human&project=agent-tools&q=a%2Fb")
		expect(parseIssueFilters(saved, false)).toEqual(emptyFilters({ lane: "human", project: "agent-tools", q: "a/b" }))

		const projectHash = formatIssueHash("#/projects/ana/issues", emptyFilters({ lane: "ready", blocked: true, parked: true, state: "", project: "ignored" }), true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?lane=ready&blocked=1&parked=1&open=0")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual(emptyFilters({ lane: "ready", blocked: true, parked: true }))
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
		expect(parseIssueFilters("#/issues?state=open", false)).toMatchObject({ openOnly: true, state: "" })
		expect(parseIssueFilters("#/issues?state=all", true)).toMatchObject({ openOnly: false, state: "" })
		expect(parseIssueFilters("#/issues?state=done", true)).toMatchObject({ openOnly: false, state: "done" })
		const filters = emptyFilters({ openOnly: true, state: "ready" })
		const hash = formatIssueHash("#/issues", filters, true)
		expect(hash).toBe("#/issues?state=ready&open=1")
		expect(parseIssueFilters(hash, true)).toEqual(filters)
		const issues = [fixture[0]!, row({ id: "0006", closed: true })]
		expect(filterIssues(issues, filters).map((item) => item.id)).toEqual(["0001"])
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

	it("renders rows with Tiago first, severity, inbox/deps/parked/lastRun, and drops repeated filenames", () => {
		const html = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters()} />)
		expect(html.indexOf("0002")).toBeLessThan(html.indexOf("0001"))
		expect(html).toContain("for you")
		expect(html).toContain("ib-uw6y")
		expect(html).toContain("blocked on")
		expect(html).toContain("0099")
		expect(html).toContain("parked until")
		expect(html).toContain("last run:")
		expect(html).toContain("assigned to human in backlog")
		expect(html).toContain("critical")
		expect(html).not.toContain("0002-item.md")

		const forMeHtml = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters({ lane: "human" })} />)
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
		expect(html).toContain('<option value="component-web">component-web</option>')
		expect(html).toContain('<option value="visual">visual</option>')
		expect(html).toContain('<option value="desktop">desktop</option>')
		expect(html).toContain('<option value="0">P0</option>')
		const priorities = [...html.matchAll(/<option value="(\d)">P\d<\/option>/g)].map((m) => m[1])
		expect(priorities).toEqual(["0", "2", "4"])
		const types = [...html.matchAll(/<option value="(bug|enhancement|feature|task|epic)">/g)].map((m) => m[1])
		expect(types).toEqual(["bug", "feature", "task"])
	})

	it("filters by each field, priority 0 included, and leaves an item without the field out", () => {
		const ids = (patch: Partial<IssueFilters>) => filterIssues(meta, emptyFilters(patch)).map((i) => i.id)
		expect(ids({ type: "bug" })).toEqual(["0102"])
		expect(ids({ tag: "component-web" })).toEqual(["0101"])
		expect(ids({ tag: "visual" })).toEqual(["0101", "0102"])
		expect(ids({ priority: "0" })).toEqual(["0101"])
		expect(ids({ priority: "4" })).toEqual(["0103"])
		expect(ids({ size: "13" })).toEqual(["0102"])
		expect(ids({ size: "1" })).toEqual(["0103"])
		expect(ids({ tag: "visual", priority: "2", project: "ana" })).toEqual(["0102"])
		expect(ids({ tag: "visual", type: "task" })).toEqual([])

		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters({ priority: "0" })} />)
		expect(html).toContain("0101")
		expect(html).not.toContain("0102")
		expect(html).toContain('<option value="0" selected="">P0</option>')
		expect(html).toContain("Clear filters")
	})

	it("round-trips the new filters through the URL beside the existing ones", () => {
		const filters = emptyFilters({ blocked: true, project: "ana", state: "ready", severity: "high", type: "bug", tag: "component-web", priority: "0", size: "13", q: "x" })
		const hash = formatIssueHash("#/issues", filters, false)
		expect(hash).toBe("#/issues?blocked=1&project=ana&state=ready&severity=high&type=bug&tag=component-web&priority=0&size=13&q=x")
		expect(parseIssueFilters(hash, false)).toEqual(filters)

		const projectFilters = emptyFilters({ openOnly: true, tag: "visual", priority: "0" })
		const projectHash = formatIssueHash("#/projects/ana/issues", projectFilters, true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?tag=visual&priority=0")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual(projectFilters)
		// A link without them parses to unset, so older links keep their meaning.
		expect(parseIssueFilters("#/issues?severity=low", false)).toMatchObject({ type: "", tag: "", priority: "", size: "" })
		// A tag in the URL that no issue carries stays selected rather than silently dropped.
		const html = renderToStaticMarkup(<IssueList issues={meta} initialFilters={emptyFilters({ tag: "scope-gone" })} />)
		expect(html).toContain('<option value="scope-gone" selected="">scope-gone</option>')
		expect(html).toContain("No issues match.")
	})
})

describe("Issues page top", () => {
	it("shows the herdr panel's lanes in its order and labels, then Blocked and Parked, each with its count", () => {
		const markup = renderToStaticMarkup(<IssueList fixedProject="ana" issues={[
			row({ id: "0001", meta: { state: "in-progress" }, lane: "in-progress" }),
			row({ id: "0002", meta: { state: "in-progress", blockedBy: "Tiago approves the take" }, lane: "waiting" }),
			row({ id: "0003", meta: { assignee: "human" }, lane: "human", waitsOnTiago: true, inbox: "ib-top" }),
			row({ id: "0004", meta: { assignee: "reviewer" }, lane: "review", blocked: true }),
			row({ id: "0005", lane: "ready", parked: true }),
			row({ id: "0006", meta: { assignee: "shipper" }, lane: "shipping" }),
			row({ id: "0007", meta: { state: "backlog" }, lane: "backlog" }),
			row({ id: "0008", meta: { state: "backlog" }, lane: "backlog" }),
		]} />)
		// No activity lists above the filters.
		expect(markup).not.toContain("issue-activity")
		expect(markup).not.toContain("Being worked on")
		expect(markup).not.toContain("<h2>")
		expect(markup.indexOf("Quick filters")).toBeLessThan(markup.indexOf('href="#/issues/ana/0001"'))
		const chips = [...markup.matchAll(/<span>([^<]+)<\/span><span class="chip-count num">(\d+)<\/span>/g)].map((m) => `${m[1]} ${m[2]}`)
		expect(chips).toEqual(["Ready 1", "Human 1", "In progress 1", "Waiting 1", "In review 1", "Shipping 1", "Backlog 2", "Blocked 1", "Parked 1"])
		// The list rows keep the inbox link the Waiting on Tiago group used to carry.
		expect(markup).toContain('/e/ib-top"')
	})

	it("shows an active chip's filter in the controls below: the Lane select and the Blocked and Parked boxes", () => {
		const markup = renderToStaticMarkup(<IssueList fixedProject="ana" issues={[
			row({ id: "0001", lane: "human", waitsOnTiago: true, blocked: true }),
			row({ id: "0002", lane: "human", waitsOnTiago: true }),
			row({ id: "0003", lane: "ready" }),
		]} initialFilters={emptyFilters({ lane: "human", blocked: true })} />)
		expect(markup).toContain('<button type="button" class="chip chip-active" aria-pressed="true"><span>Human</span>')
		expect(markup).toContain('<option value="human" selected="">Human (2)</option>')
		expect(markup).toContain('<input type="checkbox" checked=""/><span>Blocked</span>')
		expect(markup).toContain('<input type="checkbox"/><span>Parked</span>')
		// Human and Blocked together list only 0001.
		expect(markup).toContain('href="#/issues/ana/0001"')
		expect(markup).not.toContain('href="#/issues/ana/0002"')
		expect(markup).not.toContain('href="#/issues/ana/0003"')
		expect(markup).toContain("Clear filters")
	})
})
