import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { AgentRow, LogEvent, RunRow } from "../api"
import { readHashSearch, selectLoaded } from "../lib"
import { AgentsTable, agentLogHref, agentLogLabel } from "./Agents"
import { LogList, filterLogEvents, logHash, parseLogFilters } from "./Log"
import {
	RunsTable,
	dayLabel,
	groupRunsByDay,
	mergeRunPages,
	mergeRunsIntoOlder,
	parseRunsFilters,
	runsHash,
	shortTrigger,
	visibleRunRows,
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
		expect(html).toContain('<td data-label="Issue"><a class="nowrap" href="#/issues/ana/0080">0080</a></td>')
		expect(html).toContain('<td data-label="Issue"><a class="nowrap" href="#/issues/ana/0073">0073</a>, <a class="nowrap" href="#/issues/ana/0074">0074</a></td>')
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

	it("drops stale rows across Runs filter transitions before and after the new query resolves", () => {
		const unfiltered = [makeRun({ name: "r-all-1" }), makeRun({ name: "r-all-2", project: "other" })]
		const pathAll = "/api/runs?limit=200"
		const keyAll = "\0\0"
		const stateAll = { data: unfiltered, error: null, loading: false, path: pathAll }

		const loadedAll = selectLoaded(stateAll, pathAll)
		const olderAll = mergeRunsIntoOlder({ key: keyAll, rows: [] }, keyAll, loadedAll.data)
		expect(visibleRunRows(loadedAll.data, olderAll, keyAll).map((r) => r.name)).toEqual(["r-all-1", "r-all-2"])

		// Transition commit: filter changes to outcome=failed before useData's effect runs.
		const pathFailed = "/api/runs?outcome=failed&limit=200"
		const keyFailed = "\0\0failed"
		const transitionLoaded = selectLoaded(stateAll, pathFailed)
		expect(transitionLoaded).toEqual({ data: null, error: null, loading: true })

		const resetOlder = { key: keyFailed, rows: [] as RunRow[] }
		const afterEffectOlder = mergeRunsIntoOlder(resetOlder, keyFailed, transitionLoaded.data)
		expect(afterEffectOlder).toEqual({ key: keyFailed, rows: [] })
		expect(visibleRunRows(transitionLoaded.data, afterEffectOlder, keyFailed)).toEqual([])

		// Empty filtered response: shows 0 rows rather than leaking previous unfiltered rows.
		const stateEmpty = { data: [] as RunRow[], error: null, loading: false, path: pathFailed }
		const emptyLoaded = selectLoaded(stateEmpty, pathFailed)
		const olderEmpty = mergeRunsIntoOlder(afterEffectOlder, keyFailed, emptyLoaded.data)
		expect(visibleRunRows(emptyLoaded.data, olderEmpty, keyFailed)).toEqual([])

		// Non-empty filtered response: only filtered rows appear and paging offset uses filtered count.
		const filtered = [makeRun({ name: "r-fail-1", outcome: "failed" })]
		const stateFiltered = { data: filtered, error: null, loading: false, path: pathFailed }
		const filteredLoaded = selectLoaded(stateFiltered, pathFailed)
		const olderFiltered = mergeRunsIntoOlder(afterEffectOlder, keyFailed, filteredLoaded.data)
		const page1 = visibleRunRows(filteredLoaded.data, olderFiltered, keyFailed)
		expect(page1.map((r) => r.name)).toEqual(["r-fail-1"])

		const page2 = [makeRun({ name: "r-fail-2", outcome: "failed" })]
		const afterLoadOlder = mergeRunsIntoOlder(olderFiltered, keyFailed, page2)
		expect(visibleRunRows(filteredLoaded.data, afterLoadOlder, keyFailed).map((r) => r.name)).toEqual(["r-fail-1", "r-fail-2"])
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
				projectMaxAgents: 2,
				engine: "claude",
				fallbacks: ["codex/default"],
				scheduleLabel: null,
				nextDue: null,
				failureCount: 1,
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
				projectMaxAgents: 2,
				engine: "claude",
				fallbacks: ["codex/default"],
				scheduleLabel: null,
				nextDue: null,
				failureCount: 1,
				lastFired: null,
				lastRun: null,
				lastDecision: { action: "fire", reason: "1 ready item assigned to it" },
			},
		]

		expect(agentLogLabel(agents[0]!)).toBe("Why is this waiting?")
		expect(agentLogHref("am-videos", "worker")).toBe("#/log?project=am-videos&agent=worker")
		expect(agentLogLabel(agents[1]!)).toBe("Recent decisions")

		const scheduled = {
			...agents[0]!, schedule: "0 20 * * sun", scheduleLabel: "Sundays at 20:00", nextDue: "2026-12-13T20:00",
		}
		const html = renderToStaticMarkup(<AgentsTable project="am-videos" rows={[scheduled]} refresh={() => {}} />)
		expect(html).toContain('aria-label="am-videos autopilot"')
		expect(html).toContain('aria-label="worker in am-videos"')
		expect(html).toContain('title="0 20 * * sun">Sundays at 20:00')
		expect(html).toContain('dateTime="2026-12-13T20:00"')
		expect(html).toContain('codex/default')
		expect(html).toContain('href="#/log?project=am-videos&amp;agent=worker">Why is this waiting?</a>')

		const parsed = parseLogFilters(readHashSearch(agentLogHref("am-videos", "worker")))
		expect(parsed).toEqual({
			event: "",
			project: "am-videos",
			agent: "worker",
			hideWaitSkip: false,
		})
	})

	it("filters lever events and displays their targets and results", () => {
		const data = { action: "runs.look", run: "20261210-090000-worker" }
		const events: LogEvent[] = [
			{ id: "1", ts: "2026-12-10T09:00:01Z", event: "lever", project: "ana", agent: null, data: { ...data, exitCode: 0 } },
			{ id: "2", ts: "2026-12-10T09:00:02Z", event: "lever", project: "ana", agent: null, data: { ...data, exitCode: 2 } },
			{ id: "3", ts: "2026-12-10T09:00:03Z", event: "lever", project: "ana", agent: null, data: { ...data, exitCode: null } },
		]
		expect(parseLogFilters(new URLSearchParams("event=lever")).event).toBe("lever")
		const html = renderToStaticMarkup(<LogList events={events} />)
		expect(html).toContain("ana / 20261210-090000-worker")
		expect(html).toContain("Succeeded")
		expect(html).toContain("Failed · exit 2")
		expect(html).toContain("Refused or unavailable")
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

	it("marks estimated costs distinctly from recorded costs on Runs and Log with focusable explanations", () => {
		const rows: RunRow[] = [
			makeRun({
				name: "r-est",
				engine: "codex",
				model: "gpt-6.2-sol",
				usage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: 0.25, costEstimated: true },
			}),
			makeRun({
				name: "r-rec",
				engine: "claude",
				model: "claude-opus-5-5",
				usage: { outputTokens: 1200, costUsd: 0.42 },
			}),
		]
		const runsHtml = renderToStaticMarkup(<RunsTable rows={rows} now={new Date("2026-12-09T18:00:00Z")} />)
		expect(runsHtml).toContain("cost-est")
		expect(runsHtml).toContain("<button type=\"button\"")
		expect(runsHtml).toContain("est.</span>")
		expect(runsHtml).toContain("Estimated. Codex doesn&#x27;t report what a run cost")
		expect(runsHtml).toContain('title="Reported by Claude Code">$0.42</span>')

		const events: LogEvent[] = [
			{
				id: "10",
				ts: "2026-12-10T15:24:00Z",
				event: "run.end",
				project: "ana",
				agent: "reviewer",
				data: { runDir: "/ana/.ana/runs/20261210-152100-reviewer", outcome: "finished", exitCode: "0" },
				runEngine: "codex",
				runModel: "gpt-6.2-sol",
				runUsage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: 0.25, costEstimated: true },
			},
		]
		const logHtml = renderToStaticMarkup(<LogList events={events} />)
		expect(logHtml).toContain("cost-est")
		expect(logHtml).toContain("<button type=\"button\"")
		expect(logHtml).toContain("Estimated. Codex doesn&#x27;t report what a run cost")
	})
})
