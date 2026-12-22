import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { INBOX_URL, type IssueRow } from "../api"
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
			blocked: true,
			dependencies: [{ id: "0099", complete: false, status: "open", title: "Dep 0099" }],
		}),
		row({
			id: "0002",
			project: "agent-tools",
			meta: { id: "0002", title: "Waiting on Tiago", state: "ready", assignee: "human", severity: "low", inbox: "ib-uw6y" },
			waitsOnTiago: true,
			inbox: "ib-uw6y",
		}),
		row({
			id: "0003",
			project: "beta",
			meta: { id: "0003", title: "Parked item", state: "ready", assignee: "worker", severity: "high", priority: "1", dispatchDeferReason: "dirty" },
			parked: true,
			dispatchAfter: "2099-01-01T12:00:00Z",
		}),
		row({
			id: "0004",
			project: "ana",
			meta: { id: "0004", title: "In review item", state: "ready", assignee: "reviewer", severity: "medium" },
			lastRun: { agent: "worker", name: "20261209-100000-worker", started: "2026-12-09T10:00:00Z", outcome: "finished" },
		}),
		row({
			id: "0005",
			project: "am-videos",
			meta: { id: "0005", title: "Backlog human", state: "backlog", assignee: "human", severity: "high" },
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

	it("filters For me, Blocked, Parked, Ready, In progress, Waiting, In review, dropdowns, and search", () => {
		expect(filterIssues(fixture, emptyFilters({ quick: "for-me" })).map((i) => i.id)).toEqual(["0002"])
		expect(filterIssues(fixture, emptyFilters({ quick: "blocked" })).map((i) => i.id)).toEqual(["0001"])
		expect(filterIssues(fixture, emptyFilters({ quick: "parked" })).map((i) => i.id)).toEqual(["0003"])
		expect(filterIssues(fixture, emptyFilters({ quick: "in-review" })).map((i) => i.id)).toEqual(["0004"])
		// Ready is the herdr Issues panel's Ready lane: ready, and not waiting on human, the reviewer or the shipper.
		expect(filterIssues(fixture, emptyFilters({ quick: "ready" })).map((i) => i.id)).toEqual(["0001", "0003"])
		const lane = [
			row({ id: "0010", meta: { state: "ready", assignee: "" } }),
			row({ id: "0011", meta: { state: "ready", assignee: "project-manager" } }),
			row({ id: "0012", meta: { state: "ready", assignee: "shipper" } }),
			row({ id: "0013", meta: { state: "in-progress", assignee: "worker" } }),
			row({ id: "0014", meta: { state: "ready", assignee: "worker" }, closed: true }),
		]
		expect(filterIssues(lane, emptyFilters({ quick: "ready" })).map((i) => i.id)).toEqual(["0010", "0011"])
		expect(parseIssueFilters("#/projects/ana/issues?quick=ready", true, "ana")).toMatchObject({ quick: "ready" })
		// In progress and Waiting are the panel's lanes for taken items: a blockedBy line (not just spaces) makes one
		// waiting, whoever holds it; the reviewer's and the shipper's taken items are in neither In progress nor Ready.
		const taken = [
			row({ id: "0020", meta: { state: "in-progress", assignee: "worker" } }),
			row({ id: "0021", meta: { state: "in-progress", assignee: "interactive-session", blockedBy: "Tiago picks a take" } }),
			row({ id: "0022", meta: { state: "in-progress", assignee: "reviewer", blockedBy: "Cursor usage limit" } }),
			row({ id: "0023", meta: { state: "in-progress", assignee: "reviewer" } }),
			row({ id: "0024", meta: { state: "in-progress", assignee: "worker", blockedBy: "   " } }),
			row({ id: "0025", meta: { state: "ready", assignee: "human", blockedBy: "Tiago grades the cuts" } }),
			row({ id: "0026", meta: { state: "in-progress", assignee: "worker", blockedBy: "x" }, closed: true }),
		]
		expect(filterIssues(taken, emptyFilters({ quick: "in-progress" })).map((i) => i.id)).toEqual(["0020", "0024"])
		expect(filterIssues(taken, emptyFilters({ quick: "waiting" })).map((i) => i.id)).toEqual(["0021", "0022"])
		expect(parseIssueFilters("#/projects/ana/issues?quick=waiting", true, "ana")).toMatchObject({ quick: "waiting" })
		expect(parseIssueFilters("#/projects/ana/issues?quick=in-progress", true, "ana")).toMatchObject({ quick: "in-progress" })
		expect(filterIssues(fixture, emptyFilters({ project: "ana", severity: "medium" })).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters({ q: "tiago" })).map((i) => i.id)).toEqual(["0002"])
	})

	it("round-trips filters in the URL hash across navigation and reload", () => {
		const saved = formatIssueHash("#/issues", emptyFilters({ quick: "for-me", project: "agent-tools", q: "a/b" }), false)
		expect(saved).toBe("#/issues?quick=for-me&project=agent-tools&q=a%2Fb")
		expect(parseIssueFilters(saved, false)).toEqual(emptyFilters({ quick: "for-me", project: "agent-tools", q: "a/b" }))

		const projectHash = formatIssueHash("#/projects/ana/issues", emptyFilters({ quick: "blocked", state: "", project: "ignored" }), true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?quick=blocked&open=0")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual(emptyFilters({ quick: "blocked" }))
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

		const forMeHtml = renderToStaticMarkup(<IssueList issues={fixture} initialFilters={emptyFilters({ quick: "for-me" })} />)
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
		const filters = emptyFilters({ quick: "blocked", project: "ana", state: "ready", severity: "high", type: "bug", tag: "component-web", priority: "0", size: "13", q: "x" })
		const hash = formatIssueHash("#/issues", filters, false)
		expect(hash).toBe("#/issues?quick=blocked&project=ana&state=ready&severity=high&type=bug&tag=component-web&priority=0&size=13&q=x")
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

describe("Issue activity", () => {
	it("shows live owners, queue deferrals, and inbox links above the issue filters", () => {
		const markup = renderToStaticMarkup(<IssueList issues={[
			row({
				id: "0001",
				meta: { state: "in-progress" },
				activity: { kind: "run", run: { name: "live-run", agent: "worker", engine: "codex", model: "gpt-6.2-sol", started: new Date(Date.now() - 60_000).toISOString() } },
			}),
			row({
				id: "0002",
				meta: { state: "in-progress", assignee: "interactive-session" },
				activity: { kind: "session", sessionId: "chat-session" },
			}),
			row({ id: "0003", meta: { state: "in-progress" } }),
			row({
				id: "0004",
				meta: { assignee: "shipper", dispatchDeferReason: "checkout busy" },
				parked: true,
				dispatchAfter: "2099-01-01T12:00:00Z",
			}),
			row({ id: "0005", meta: { assignee: "human" }, waitsOnTiago: true, inbox: "ib-activity" }),
			row({
				id: "0008",
				meta: { state: "in-progress", assignee: "interactive-session", blockedBy: "Tiago approves the take" },
				activity: { kind: "session", sessionId: "held-session" },
			}),
		]} initialFilters={emptyFilters({ q: "matches nothing" })} />)
		expect(markup).toContain("Being worked on")
		expect(markup).toContain('href="#/runs/ana/live-run"')
		expect(markup).toContain("codex · gpt-6.2-sol")
		expect(markup).toContain("elapsed")
		expect(markup).toContain("Session you drive")
		expect(markup).toContain("chat-session")
		expect(markup).toContain("In progress with no live run")
		expect(markup).toContain("Queued")
		expect(markup).toContain("Shipping")
		expect(markup).toContain("Deferred until")
		expect(markup).toContain("checkout busy")
		expect(markup).toContain("Waiting on Tiago")
		expect(markup).toContain('/e/ib-activity"')
		expect(markup.indexOf("Being worked on")).toBeLessThan(markup.indexOf("Quick filters"))
		// A held item sits only under Waiting, with its blockedBy line, never under Being worked on.
		expect(markup).toContain("<h2>Waiting</h2>")
		expect(markup).toContain("Tiago approves the take")
		expect(markup).toContain("held-session")
		expect(markup.split('href="#/issues/ana/0008"')).toHaveLength(2)
		expect(markup.indexOf('href="#/issues/ana/0008"')).toBeGreaterThan(markup.indexOf("<h2>Waiting</h2>"))
		expect(markup.indexOf("<h2>Waiting</h2>")).toBeGreaterThan(markup.indexOf('href="#/issues/ana/0003"'))
	})

	it("omits empty groups and shows a single message when there is no activity", () => {
		const idle = renderToStaticMarkup(<IssueList issues={[row({ id: "0006" })]} />)
		expect(idle).toContain("No issue activity right now.")
		expect(idle).not.toContain("Being worked on")
		expect(idle).not.toContain("Waiting on Tiago")
		const queued = renderToStaticMarkup(<IssueList fixedProject="ana" issues={[
			row({ id: "0007", meta: { assignee: "reviewer" } }),
		]} />)
		expect(queued).toContain("Queued")
		expect(queued).toContain("Review")
		expect(queued).not.toContain("Being worked on")
		expect(queued).not.toContain("Waiting on Tiago")
		expect(queued).not.toContain("No issue activity right now.")
		const held = renderToStaticMarkup(<IssueList fixedProject="ana" issues={[
			row({ id: "0009", meta: { state: "in-progress", assignee: "worker", blockedBy: "Cursor usage limit" } }),
			row({ id: "0011", meta: { state: "in-progress", assignee: "worker", blockedBy: "   " } }),
		]} />)
		expect(held).toContain("<h2>Waiting</h2>")
		expect(held).toContain("Cursor usage limit")
		expect(held).toContain("worker")
		// A blank line does not hold the item: it stays under Being worked on.
		expect(held).toContain("Being worked on")
		expect(held.indexOf('href="#/issues/ana/0011"')).toBeLessThan(held.indexOf("<h2>Waiting</h2>"))
	})

	it("links human-approval items to reportInbox and falls back to the inbox home when neither reference exists", () => {
		const approval = renderToStaticMarkup(<IssueList issues={[
			row({
				id: "0010",
				meta: {
					state: "ready",
					assignee: "human",
					handedBy: "reviewer",
					reviewVerdict: "pass",
					reportInbox: "ib-approval",
				},
				waitsOnTiago: true,
			}),
		]} />)
		expect(approval).toContain("Waiting on Tiago")
		expect(approval).toContain("Needs approval")
		expect(approval).toContain(`href="${INBOX_URL}/e/ib-approval"`)
		expect(approval).toContain(">Open completion post</a>")

		const noRef = renderToStaticMarkup(<IssueList issues={[
			row({
				id: "0473",
				project: "am-videos",
				meta: {
					state: "ready",
					assignee: "human",
					handedBy: "reviewer",
					reviewVerdict: "pass",
				},
				waitsOnTiago: true,
			}),
		]} />)
		expect(noRef).toContain("Waiting on Tiago")
		expect(noRef).toContain("Needs approval")
		expect(noRef).toContain(`href="${INBOX_URL}/"`)
		expect(noRef).toContain(">Open inbox</a>")
		expect(noRef).not.toContain("/e/")
	})
})
