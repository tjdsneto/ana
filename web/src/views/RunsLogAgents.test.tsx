import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { AgentRow, LogEvent, RunRow } from "../api"
import { readHashSearch } from "../lib"
import { AgentsTable, agentLogHref, agentLogLabel } from "./Agents"
import { LogList, filterLogEvents, logHash, parseLogFilters } from "./Log"
import {
	RunsTable,
	dayLabel,
	groupRunsByDay,
	mergeRunPages,
	parseRunsFilters,
	runsHash,
	shortTrigger,
} from "./Runs"

function makeRun(overrides: Partial<RunRow> & { name: string }): RunRow {
	const { name, project = "ana", agent = "worker", ...rest } = overrides
	return {
		run_dir: `/${project}/.ana/runs/${name}`,
		project,
		agent,
		name,
		session_id: null,
		trig: "1 ready item assigned to it; claude/opus",
		model: "opus",
		started: "2026-12-09T14:00:00Z",
		ended: "2026-12-09T14:05:00Z",
		exit_code: "0",
		outcome: "finished",
		usage: { outputTokens: 1200, costUsd: 0.42 },
		inbox_post: null,
		looked_at: null,
		items: null,
		...rest,
	}
}

describe("Runs view helpers and rendering", () => {
	it("formats short trigger labels while keeping full text for hover", () => {
		expect(shortTrigger("1 ready item assigned to it; claude/opus")).toBe("assigned")
		expect(shortTrigger("3 ready items (assigned to it or unassigned); cursor/auto")).toBe("assigned")
		expect(shortTrigger("schedule 0 9 * * * due 2026-12-09 09:00; claude/sonnet")).toBe("schedule")
		expect(shortTrigger("retry 2 of 3 after a failed run; deepseek/v4")).toBe("retry 2/3")
		expect(shortTrigger("retry: ../ana-wt/0080 was busy; claude/opus")).toBe("retry")
		expect(shortTrigger("manual")).toBe("manual")
		expect(shortTrigger("manual test claude/opus")).toBe("manual")
		expect(shortTrigger("question from Tiago")).toBe("question")
		expect(shortTrigger(null)).toBe("—")
	})

	it("renders short trigger labels with full hover title, the issue column, and day headings", () => {
		const now = new Date("2026-12-09T18:00:00Z")
		const rows: RunRow[] = [
			makeRun({
				name: "r-today",
				started: "2026-12-09T15:00:00Z",
				trig: "2 ready items (assigned to it or unassigned); claude/opus",
				items: ["0080"],
			}),
			makeRun({
				name: "r-yesterday",
				agent: "reviewer",
				started: "2026-12-08T15:00:00Z",
				trig: "retry 2 of 3 after a failed run; deepseek/v4",
				items: ["0073", "0074"],
				outcome: "failed",
			}),
			makeRun({
				name: "r-older",
				agent: "project-manager",
				started: "2026-12-05T15:00:00Z",
				trig: "schedule 0 20 * * 0 due 2026-12-05 20:00; claude/opus",
				items: null,
			}),
		]

		const html = renderToStaticMarkup(<RunsTable rows={rows} now={now} />)
		expect(html).toContain(">Issue<")
		expect(html).toContain('href="#/projects/ana/issues/0080">0080</a>')
		expect(html).toContain('href="#/projects/ana/issues/0073">0073</a>')
		expect(html).toContain('href="#/projects/ana/issues/0074">0074</a>')
		expect(html).toContain('title="2 ready items (assigned to it or unassigned); claude/opus">assigned</td>')
		expect(html).toContain('title="retry 2 of 3 after a failed run; deepseek/v4">retry 2/3</td>')
		expect(html).toContain('title="schedule 0 20 * * 0 due 2026-12-05 20:00; claude/opus">schedule</td>')

		const groups = groupRunsByDay(rows, now)
		expect(groups.map((g) => g.label)).toEqual([
			"Today",
			"Yesterday",
			dayLabel("2026-12-05T15:00:00Z", now),
		])
		expect(html).toContain(">Today</th>")
		expect(html).toContain(">Yesterday</th>")
	})

	it("pages past 500 runs without duplicating overlapping rows", () => {
		const page1 = Array.from({ length: 200 }, (_, i) => makeRun({ name: `r-${String(550 - i).padStart(3, "0")}` }))
		const page2 = Array.from({ length: 200 }, (_, i) => makeRun({ name: `r-${String(351 - i).padStart(3, "0")}` }))
		const page3 = Array.from({ length: 151 }, (_, i) => makeRun({ name: `r-${String(151 - i).padStart(3, "0")}` }))

		const merged = mergeRunPages(page1, [...page2, ...page3])
		expect(merged).toHaveLength(550)
		expect(merged[0]?.name).toBe("r-550")
		expect(merged[549]?.name).toBe("r-001")

		const html = renderToStaticMarkup(<RunsTable rows={merged} now={new Date("2026-12-09T18:00:00Z")} />)
		expect(html).toContain("r-001")
		expect(html).toContain("r-550")
	})

	it("round-trips Runs filters through the URL hash", () => {
		const hash = runsHash({ project: "ana", agent: "worker", outcome: "failed" })
		expect(hash).toBe("#/runs?project=ana&agent=worker&outcome=failed")
		expect(parseRunsFilters(readHashSearch(hash))).toEqual({
			project: "ana",
			agent: "worker",
			outcome: "failed",
		})
		expect(parseRunsFilters(readHashSearch("#/runs?outcome=bogus"))).toEqual({
			project: "",
			agent: "",
			outcome: "",
		})
	})
})

describe("Agents to Log decision flow", () => {
	it("links waiting and active agents directly to the Log filtered to that agent", () => {
		const agents: AgentRow[] = [
			{
				project: "am-videos",
				name: "worker",
				description: "Does ready items",
				schedule: null,
				model: "opus",
				enabled: true,
				essential: false,
				triggerAssigned: true,
				takesUnassigned: true,
				problem: null,
				projectEnabled: true,
				lastFired: null,
				lastRun: null,
				lastDecision: { action: "wait", reason: "intensity high has no free agent slot" },
			},
			{
				project: "ana",
				name: "reviewer",
				description: "Reviews items",
				schedule: null,
				model: "opus",
				enabled: true,
				essential: false,
				triggerAssigned: true,
				takesUnassigned: false,
				problem: null,
				projectEnabled: true,
				lastFired: null,
				lastRun: null,
				lastDecision: { action: "fire", reason: "1 ready item assigned to it" },
			},
		]

		expect(agentLogLabel(agents[0]!)).toBe("Why is this waiting?")
		expect(agentLogHref("am-videos", "worker")).toBe("#/log?project=am-videos&agent=worker")
		expect(agentLogLabel(agents[1]!)).toBe("Recent decisions")

		const html = renderToStaticMarkup(<AgentsTable project="am-videos" rows={[agents[0]!]} />)
		expect(html).toContain('href="#/log?project=am-videos&amp;agent=worker">Why is this waiting?</a>')

		const parsed = parseLogFilters(readHashSearch(agentLogHref("am-videos", "worker")))
		expect(parsed).toEqual({
			event: "",
			project: "am-videos",
			agent: "worker",
			hideWaitSkip: false,
		})
	})

	it("supports hide wait and skip toggle and hash persistence in Log", () => {
		const events: LogEvent[] = [
			{ id: "1", ts: "2026-12-09T12:00:00Z", event: "decision", project: "ana", agent: "worker", data: { action: "wait", reason: "no slot" } },
			{ id: "2", ts: "2026-12-09T12:01:00Z", event: "decision", project: "ana", agent: "worker", data: { action: "skip", reason: "no ready item" } },
			{ id: "3", ts: "2026-12-09T12:02:00Z", event: "decision", project: "ana", agent: "worker", data: { action: "fire", reason: "1 ready item" } },
			{ id: "4", ts: "2026-12-09T12:03:00Z", event: "run.start", project: "ana", agent: "worker", data: { trigger: "manual", runDir: "/ana/.ana/runs/r1" } },
		]

		expect(filterLogEvents(events, { hideWaitSkip: false })).toHaveLength(4)
		const filtered = filterLogEvents(events, { hideWaitSkip: true })
		expect(filtered.map((e) => e.id)).toEqual(["3", "4"])

		const html = renderToStaticMarkup(<LogList events={filtered} />)
		expect(html).toContain("fire")
		expect(html).toContain("Started")
		expect(html).not.toContain("no slot")
		expect(html).not.toContain("no ready item")

		const hash = logHash({ project: "ana", agent: "worker", hideWaitSkip: true })
		expect(hash).toBe("#/log?project=ana&agent=worker&hideWaitSkip=1")
		expect(parseLogFilters(readHashSearch(hash))).toEqual({
			event: "",
			project: "ana",
			agent: "worker",
			hideWaitSkip: true,
		})
	})
})
