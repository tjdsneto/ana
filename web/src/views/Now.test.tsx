import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { INBOX_URL, type IssueRow, type Now as NowData } from "../api"
import { NowView, groupWaitingIssues, verdictSummary } from "./Now"

function makeNow(overrides: Partial<NowData> = {}): NowData {
	return {
		intensity: "low",
		intensityReason: "schedule mon-fri 08:00-18:00",
		intensitySince: "2026-12-10T08:00:00Z",
		override: null,
		slots: 1,
		slotsUsed: 0,
		last24h: { runs: 12, costUsd: 3.45 },
		running: [],
		needsLook: [],
		...overrides,
	}
}

function makeIssue(overrides: Partial<IssueRow> & { id: string; project?: string; meta?: Record<string, string> }): IssueRow {
	const { id, project = "ana", meta = {}, ...rest } = overrides
	return {
		project,
		id,
		file: `${id}-item.md`,
		closed: false,
		meta: { id, title: `Issue ${id}`, state: "ready", assignee: "human", ...meta },
		blocked: false,
		dependencies: [],
		parked: false,
		dispatchAfter: null,
		waitsOnTiago: true,
		inbox: null,
		oddAssignee: false,
		lastRun: null,
		...rest,
	}
}

describe("Now waiting-on-you view", () => {
	it("summarizes both failed runs and waiting issues in the verdict line", () => {
		expect(verdictSummary(0, 0)).toEqual({ tone: "ok", headline: "All clear" })
		expect(verdictSummary(4, 5)).toEqual({ tone: "bad", headline: "4 runs need a look · 5 items wait on you" })
		expect(verdictSummary(1, 1)).toEqual({ tone: "bad", headline: "1 run needs a look · 1 item waits on you" })
		expect(verdictSummary(2, 0)).toEqual({ tone: "bad", headline: "2 runs need a look" })
		expect(verdictSummary(0, 3)).toEqual({ tone: "warn", headline: "3 items wait on you" })
	})

	it("groups waiting issues by the action they need, ignoring non-waiting items", () => {
		const fixture: IssueRow[] = [
			makeIssue({
				id: "0014",
				project: "agent-tools",
				meta: { id: "0014", title: "Group skills", state: "ready", assignee: "human", severity: "medium", inbox: "ib-uw6y" },
				inbox: "ib-uw6y",
			}),
			makeIssue({
				id: "0084",
				project: "ana",
				meta: { id: "0084", title: "Log lines with time", state: "ready", assignee: "human", severity: "low", reviewVerdict: "pass" },
			}),
			makeIssue({
				id: "0099",
				project: "ana",
				meta: { id: "0099", title: "Manual check", state: "ready", assignee: "human", severity: "high" },
			}),
			makeIssue({
				id: "0067",
				project: "ana",
				meta: {
					id: "0067",
					title: "Shipper question after approval",
					state: "ready",
					assignee: "human",
					severity: "medium",
					reviewVerdict: "pass",
					approved: "2026-12-09",
					inbox: "ib-auzm",
				},
				inbox: "ib-auzm",
			}),
			makeIssue({
				id: "0238",
				project: "am-videos",
				meta: { id: "0238", title: "Backlog human", state: "backlog", assignee: "human", severity: "high" },
				waitsOnTiago: false,
				oddAssignee: true,
			}),
			makeIssue({
				id: "0075",
				project: "ana",
				meta: { id: "0075", title: "Worker item", state: "ready", assignee: "worker" },
				waitsOnTiago: false,
			}),
		]

		const groups = groupWaitingIssues(fixture)
		expect(groups.map((g) => g.id)).toEqual(["questions", "approvals", "other"])
		expect(groups[0]?.items.map((i) => `${i.project}/${i.id}`)).toEqual(["agent-tools/0014", "ana/0067"])
		expect(groups[1]?.items.map((i) => `${i.project}/${i.id}`)).toEqual(["ana/0084"])
		expect(groups[2]?.items.map((i) => `${i.project}/${i.id}`)).toEqual(["ana/0099"])
	})

	it("renders issues by the action they need and identifies shared questions", () => {
		const now = makeNow({
			needsLook: [
				{
					project: "ana",
					agent: "worker",
					failures: 2,
					rows: [
						{
							items: ["0090"],
							reason: "exit 1",
							runDirs: ["/ana/.ana/runs/r1"],
							name: "r1",
							started: "2026-12-10T10:00:00Z",
							outcome: "failed",
							attempts: 1,
						},
					],
				},
			],
		})
		const issues: IssueRow[] = [
			makeIssue({
				id: "0014",
				project: "agent-tools",
				meta: { id: "0014", title: "Group skills", state: "ready", assignee: "human", severity: "medium", priority: "1", handedBy: "worker" },
				inbox: "ib-uw6y",
			}),
			makeIssue({
				id: "0025",
				project: "agent-tools",
				inbox: "ib-uw6y",
			}),
			makeIssue({
				id: "0084",
				project: "ana",
				meta: { id: "0084", title: "Log lines with time", state: "ready", assignee: "human", severity: "low", reviewVerdict: "pass" },
			}),
			makeIssue({
				id: "0099",
				project: "tray",
				meta: { id: "0099", title: "Check tray menu", state: "ready", assignee: "human", severity: "high" },
			}),
		]

		const html = renderToStaticMarkup(<NowView now={now} runs={[]} issues={issues} />)
		expect(html).toContain("1 run needs a look · 4 items wait on you")
		expect(html).toContain("verdict-bad")
		expect(html.indexOf("Issues waiting on you")).toBeLessThan(html.indexOf("Needs a look"))
		expect(html).toContain("Waiting on your answer")
		expect(html).toContain("Answer the inbox question to unblock the issue.")
		expect(html).toContain("Waiting on your approval")
		expect(html).toContain("These issues passed review and need approval to ship.")
		expect(html).toContain("Waiting on you to do")
		expect(html).toContain("These issues need you to take action directly.")
		expect(html).toContain("agent-tools · asked by worker · same question as 0025")
		expect(html).toContain("agent-tools · awaiting your inbox answer · same question as 0014")
		expect(html).toContain(">Answer in inbox</a>")
		expect(html).toContain(">P1</span>")
		expect(html).toContain('href="#/issues/agent-tools/0014"')
		expect(html).toContain(`href="${INBOX_URL}/e/ib-uw6y"`)
		expect(html).toContain('href="#/issues/ana/0084"')
		expect(html).toContain('href="#/issues/tray/0099"')
	})

	it("renders empty state and All clear when nothing waits and no runs need a look", () => {
		const html = renderToStaticMarkup(<NowView now={makeNow()} runs={[]} issues={[]} />)
		expect(html).toContain("verdict-ok")
		expect(html).toContain("All clear")
		expect(html).toContain("No issues need your attention right now.")
		expect(html).not.toContain("Needs a look")
	})
})
