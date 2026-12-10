import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { IssueRow } from "../api"
import {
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
		...rest,
	}
}

const emptyFilters = (overrides: Partial<IssueFilters> = {}): IssueFilters => ({
	quick: "",
	project: "",
	openOnly: false,
	state: "",
	assignee: "",
	severity: "",
	q: "",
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

	it("filters For me, Blocked, Parked, In review, dropdowns, and search", () => {
		expect(filterIssues(fixture, emptyFilters({ quick: "for-me" })).map((i) => i.id)).toEqual(["0002"])
		expect(filterIssues(fixture, emptyFilters({ quick: "blocked" })).map((i) => i.id)).toEqual(["0001"])
		expect(filterIssues(fixture, emptyFilters({ quick: "parked" })).map((i) => i.id)).toEqual(["0003"])
		expect(filterIssues(fixture, emptyFilters({ quick: "in-review" })).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters({ project: "ana", severity: "medium" })).map((i) => i.id)).toEqual(["0004"])
		expect(filterIssues(fixture, emptyFilters({ q: "tiago" })).map((i) => i.id)).toEqual(["0002"])
	})

	it("round-trips filters in the URL hash across navigation and reload", () => {
		const saved = formatIssueHash("#/issues", emptyFilters({ quick: "for-me", project: "agent-tools", q: "a/b" }), false)
		expect(saved).toBe("#/issues?quick=for-me&project=agent-tools&q=a%2Fb")
		expect(parseIssueFilters(saved, false)).toEqual({
			quick: "for-me",
			project: "agent-tools",
			openOnly: false,
			state: "",
			assignee: "",
			severity: "",
			q: "a/b",
		})

		const projectHash = formatIssueHash("#/projects/ana/issues", emptyFilters({ quick: "blocked", state: "", project: "ignored" }), true, "ana")
		expect(projectHash).toBe("#/projects/ana/issues?quick=blocked&open=0")
		expect(parseIssueFilters(projectHash, true, "ana")).toEqual({
			quick: "blocked",
			project: "",
			openOnly: false,
			state: "",
			assignee: "",
			severity: "",
			q: "",
		})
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
