import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { INBOX_URL, type IssueRow, type Now as NowData, type RunDetail, type RunRow } from "../api"
import { IntensityControl, NowView, formatEngineModel, formatRunTime, groupWaitingIssues, verdictSummary } from "./Now"
import { RunView } from "./Run"

vi.mock("dompurify", () => ({
	default: { sanitize: (html: string) => html },
}))

function makeNow(overrides: Partial<NowData> = {}): NowData {
	return {
		intensity: "low",
		intensityReason: "schedule mon-fri 08:00-18:00",
		intensitySince: "2026-12-10T08:00:00Z",
		override: null,
		scheduleNext: { at: "2026-12-10T18:00", intensity: "high" },
		levelSlots: { off: 0, low: 1, medium: 1, high: 4 },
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
		lane: "human",
		meta: { id, title: `Issue ${id}`, state: "ready", assignee: "human", ...meta },
		blocked: false,
		dependencies: [],
		parked: false,
		dispatchAfter: null,
		waitsOnTiago: true,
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

describe("Now intensity control", () => {
	it("offers Change beside the scheduled level, and Back to schedule only while an override is on", () => {
		const scheduled = renderToStaticMarkup(<NowView now={makeNow()} runs={[]} issues={[]} />)
		expect(scheduled).toContain(">Change</button>")
		expect(scheduled).not.toContain("Back to schedule")
		expect(scheduled).not.toContain("<form")

		const manual = renderToStaticMarkup(
			<NowView now={makeNow({ intensity: "high", intensityReason: "manual until 2026-12-10T18:00", override: { intensity: "high", until: "2026-12-10T18:00" } })} runs={[]} issues={[]} />,
		)
		expect(manual).toContain(">Back to schedule</button>")
		expect(manual).toContain(">Change</button>")
	})

	it("opens on the current level, defaulting to until the schedule changes, with each level's slots", () => {
		const html = renderToStaticMarkup(<IntensityControl now={makeNow()} startOpen />)
		expect(html).toContain('aria-label="Change intensity"')
		expect(html).toContain('<input type="radio" name="intensity-level" checked="" value="low"/>')
		expect(html).not.toContain('class="intensity-actions"')
		expect(html).toContain('<option value="change" selected="">Until ')
		expect(html).toContain(", when it turns high</option>")
		for (const label of ["1 hour", "2 hours", "4 hours", "No end"]) expect(html).toContain(`>${label}</option>`)
		expect(html).toContain('<span class="intensity-choice-name">off</span><span class="chip-count">none run</span>')
		expect(html).toContain('<span class="intensity-choice-name">high</span><span class="chip-count">4 at a time</span>')
		expect(html).toContain(">Set low</button>")
		expect(html).not.toContain(">Change</button>")
	})

	it("drops the schedule option when the schedule never changes, and defaults to no end", () => {
		const html = renderToStaticMarkup(<IntensityControl now={makeNow({ scheduleNext: null })} startOpen />)
		expect(html).not.toContain('value="change"')
		expect(html).toContain('<option value="" selected="">No end</option>')
	})
})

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

	it("shows blockedBy on a waiting question row and leaves a row without it unchanged", () => {
		const withLine = makeIssue({
			id: "0211",
			project: "ana",
			inbox: "ib-x1",
			meta: { id: "0211", title: "Waiting item", state: "ready", assignee: "human", handedBy: "worker", blockedBy: "inbox ib-x1 — which source" },
		})
		const without = makeIssue({
			id: "0212",
			project: "ana",
			inbox: "ib-x2",
			meta: { id: "0212", title: "Plain wait", state: "ready", assignee: "human", handedBy: "worker" },
		})
		const html = renderToStaticMarkup(<NowView now={makeNow()} runs={[]} issues={[withLine, without]} />)
		expect(html).toContain("asked by worker · inbox ib-x1 — which source")
		expect(html).toContain("ana · asked by worker")
		expect(html).not.toContain("Plain wait · inbox")
	})

	it("names an unmet dependency in the Issues list's words, and not one that is done", () => {
		const html = renderToStaticMarkup(<NowView now={makeNow()} runs={[]} issues={[
			makeIssue({
				id: "0012",
				blocked: true,
				dependencies: [
					{ id: "0009", complete: false, status: "open", title: "Runs panel" },
					{ id: "0010", complete: true, status: "done", title: "Row ids" },
					{ id: "0099", complete: false, status: "missing", title: null },
				],
			}),
		]} />)
		expect(html).toContain("depends on 0009 (open), 0099 (missing)")
		expect(html).not.toContain("blocked on")
		expect(html).not.toContain("0010")
	})

	it("renders empty state and All clear when nothing waits and no runs need a look", () => {
		const html = renderToStaticMarkup(<NowView now={makeNow()} runs={[]} issues={[]} />)
		expect(html).toContain("verdict-ok")
		expect(html).toContain("All clear")
		expect(html).toContain("No issues need your attention right now.")
		expect(html).not.toContain("Needs a look")
	})
})

function makeRunRow(overrides: Partial<RunRow> & { name: string }): RunRow {
	const { name, project = "ana", agent = "worker", ...rest } = overrides
	return {
		run_dir: `/${project}/.ana/runs/${name}`,
		project,
		agent,
		name,
		session_id: null,
		trig: "2 ready items assigned to it; codex/gpt-6.2-sol (cursor/auto unavailable, deepseek/deepseek-v4-pro unavailable)",
		engine: "codex",
		model: "gpt-6.2-sol",
		started: "2026-12-10T15:21:00",
		ended: "2026-12-10T15:24:00",
		exit_code: "0",
		outcome: "finished",
		usage: { outputTokens: 1200, costUsd: 2.52 },
		inbox_post: null,
		looked_at: null,
		items: ["0044", "0069"],
		...rest,
	}
}

describe("Now run rows", () => {
	it("formats engine/model and start-end/since times deterministically", () => {
		const clockNow = new Date(2026, 11, 10, 15, 27, 0).getTime()
		expect(formatEngineModel("codex", "gpt-6.2-sol")).toBe("codex gpt-6.2-sol")
		expect(formatEngineModel("claude", "claude-opus-5-5")).toBe("claude opus-5-5")
		expect(formatEngineModel("deepseek", "deepseek-v4-pro")).toBe("deepseek v4-pro")
		expect(formatEngineModel("agy", "gemini-4-hydrogen-high")).toBe("agy gemini-4-hydrogen-high")
		expect(formatEngineModel("claude", null)).toBe("claude")
		expect(formatEngineModel(null, null)).toBeNull()

		expect(formatRunTime("2026-12-10T15:21:00", "2026-12-10T15:24:00", "finished", clockNow)).toEqual({
			text: "15:21–15:24 · 3 min 00 s",
			title: "6 min ago",
		})
		expect(formatRunTime("2026-12-10T15:26:42", null, "running", clockNow)).toEqual({
			text: "since 15:26 · 18 s",
			title: "just now",
		})
		const yesterday = formatRunTime("2026-12-09T15:21:00", "2026-12-09T15:24:00", "finished", clockNow)
		expect(yesterday.text).toMatch(/9.*15:21–15:24 · 3 min 00 s/)
		expect(yesterday.title).toBe("1 d ago")
	})

	it("renders Running and Latest runs with the same row shape, drops fallback notes, and avoids listing a running run twice", () => {
		const clockNow = new Date(2026, 11, 10, 15, 24, 18).getTime()
		const runningDir = "/ana/.ana/runs/20261210-152400-worker"
		const triggerWithFallback =
			"3 ready items assigned to it; codex/gpt-6.2-sol (cursor/auto unavailable, deepseek/deepseek-v4-pro unavailable)"
		const nowData = makeNow({
			running: [
				{
					project: "ana",
					agent: "worker",
					name: "20261210-152400-worker",
					runDir: runningDir,
					started: "2026-12-10T15:24:00",
					trigger: triggerWithFallback,
					engine: "agy",
					model: "gemini-4-hydrogen-high",
					items: ["0095", "0096"],
				},
			],
		})
		const runs: RunRow[] = [
			makeRunRow({
				name: "20261210-152400-worker",
				run_dir: runningDir,
				ended: null,
				exit_code: null,
				outcome: "running",
				usage: null,
				engine: "agy",
				model: "gemini-4-hydrogen-high",
				items: ["0095", "0096"],
				trig: triggerWithFallback,
			}),
			makeRunRow({
				name: "20261210-152100-reviewer",
				agent: "reviewer",
				started: "2026-12-10T15:21:00",
				ended: "2026-12-10T15:24:00",
				engine: "codex",
				model: "gpt-6.2-sol",
				items: ["0044", "0069"],
				trig: triggerWithFallback,
				usage: { outputTokens: 900, costUsd: 2.52 },
			}),
			makeRunRow({
				name: "20261210-151000-visual-bug-finder",
				agent: "visual-bug-finder",
				started: "2026-12-10T15:10:00",
				ended: "2026-12-10T15:15:00",
				engine: "claude",
				model: "claude-opus-5-5",
				items: null,
				trig: "schedule 0 9 * * * due 2026-12-10 09:00; claude/claude-opus-5-5 (cursor/auto unavailable)",
				usage: { outputTokens: 500, costUsd: 1.1 },
			}),
		]

		const html = renderToStaticMarkup(<NowView now={nowData} runs={runs} issues={[]} clockNow={clockNow} />)

		// Running and Latest runs both use the shared .run-row layout and same right-hand slot order.
		const runRowCount = html.match(/class="row-link run-row"/g)?.length ?? 0
		expect(runRowCount).toBe(3)

		// Running run appears only once (in Running, not duplicated in Latest runs).
		expect(html.match(/20261210-152400-worker/g)?.length).toBe(1)

		// Trigger reason and fallback note are completely absent from Now page rows.
		expect(html).not.toContain("unavailable")
		expect(html).not.toContain("ready items assigned to it")

		// Second line format: project · items/kind · engine model.
		expect(html).toContain("ana · 0095, 0096 · agy gemini-4-hydrogen-high")
		expect(html).toContain("ana · 0044, 0069 · codex gpt-6.2-sol")
		expect(html).toContain("ana · schedule · claude opus-5-5")

		// Right side slots in order: status badge, time, cost.
		expect(html).toContain("since 15:24 · 18 s")
		expect(html).toContain("15:21–15:24 · 3 min 00 s")
		expect(html).toContain("15:10–15:15 · 5 min 00 s")
		expect(html).toContain("$2.52")
		expect(html).toContain("$1.10")
		expect(html).toContain("run-cost\" title=\"Cost is recorded when the run finishes\">—</span>")

		const runningStart = html.indexOf("20261210-152400-worker")
		const runningBadge = html.indexOf("badge-running", runningStart)
		const runningTime = html.indexOf("since 15:24 · 18 s", runningStart)
		const runningCost = html.indexOf("run-cost", runningStart)
		expect(runningBadge).toBeLessThan(runningTime)
		expect(runningTime).toBeLessThan(runningCost)

		const finishedStart = html.indexOf("20261210-152100-reviewer")
		const finishedBadge = html.indexOf("badge-finished", finishedStart)
		const finishedTime = html.indexOf("15:21–15:24 · 3 min 00 s", finishedStart)
		const finishedCost = html.indexOf("$2.52", finishedStart)
		expect(finishedBadge).toBeLessThan(finishedTime)
		expect(finishedTime).toBeLessThan(finishedCost)
	})

	it("shows each watchdog flag on its running row, in order, in the warning colour, and nothing on an unflagged row (0128)", () => {
		const clockNow = new Date(2026, 11, 13, 13, 0, 0).getTime()
		const quietDetail = "No activity for 40 minutes: its activity source was last written at 2026-12-13 12:20 (threshold 30 minutes)."
		const repeatDetail = "The same tool call 6 times among its last 10: Bash ls -la"
		const longDetail = "Running for 3 h 10 min; the threshold is 3 h 00 min, three times its usual time."
		const nowData = makeNow({
			running: [
				{
					project: "ana",
					agent: "worker",
					name: "20261213-120000-worker",
					runDir: "/ana/.ana/runs/20261213-120000-worker",
					started: "2026-12-13T12:00:00",
					items: ["0128"],
					watchdog: [
						{ signal: "quiet", at: "2026-12-13T12:50:00", detail: quietDetail },
						{ signal: "repeat", at: "2026-12-13T12:55:00", detail: repeatDetail },
					],
				},
				{
					project: "ana",
					agent: "reviewer",
					name: "20261213-123000-reviewer",
					runDir: "/ana/.ana/runs/20261213-123000-reviewer",
					started: "2026-12-13T12:30:00",
					items: ["0127"],
					watchdog: [],
				},
				{
					project: "ana",
					agent: "shipper",
					name: "20261213-124000-shipper",
					runDir: "/ana/.ana/runs/20261213-124000-shipper",
					started: "2026-12-13T12:40:00",
					items: ["0126"],
				},
			],
		})

		const html = renderToStaticMarkup(<NowView now={nowData} runs={[]} issues={[]} clockNow={clockNow} />)

		const flagged = html.slice(html.indexOf("20261213-120000-worker"), html.indexOf("20261213-123000-reviewer"))
		const quiet = flagged.indexOf(">quiet</span>")
		const repeating = flagged.indexOf(">repeating</span>")
		expect(quiet).toBeGreaterThan(-1)
		expect(repeating).toBeGreaterThan(quiet)
		expect(flagged.indexOf(quietDetail)).toBeGreaterThan(quiet)
		expect(flagged.indexOf(quietDetail)).toBeLessThan(repeating)
		expect(flagged.indexOf(repeatDetail)).toBeGreaterThan(repeating)
		expect(flagged.match(/class="badge badge-warn"/g)?.length).toBe(2)
		expect(flagged).not.toContain("badge-failed")
		expect(flagged).not.toContain(">repeat</span>")

		// The unflagged rows, with an empty list and with no key at all, render no flag label.
		const unflagged = html.slice(html.indexOf("20261213-123000-reviewer"))
		expect(unflagged).not.toContain("watchdog-flag")
		expect(unflagged).not.toContain("badge-warn")
		expect(html.match(/class="watchdog-flags"/g)?.length).toBe(1)

		// All three signals show three labels in the order they were raised.
		const all = renderToStaticMarkup(<NowView now={makeNow({
			running: [{
				project: "ana",
				agent: "worker",
				name: "20261213-090000-worker",
				started: "2026-12-13T09:00:00",
				watchdog: [
					{ signal: "long", at: "2026-12-13T12:10:00", detail: longDetail },
					{ signal: "quiet", at: "2026-12-13T12:20:00", detail: quietDetail },
					{ signal: "repeat", at: "2026-12-13T12:30:00", detail: repeatDetail },
				],
			}],
		})} runs={[]} issues={[]} clockNow={clockNow} />)
		const labels = [...all.matchAll(/class="badge badge-warn">([a-z]+)<\/span>/g)].map((m) => m[1])
		expect(labels).toEqual(["long", "quiet", "repeating"])
	})

	it("keeps the full trigger with fallback notes on the Run detail page", () => {
		const fullTrigger =
			"3 ready items assigned to it; codex/gpt-6.2-sol (cursor/auto unavailable, deepseek/deepseek-v4-pro unavailable)"
		const detail: RunDetail = {
			runDir: "/ana/.ana/runs/20261210-152100-reviewer",
			project: "ana",
			agent: "reviewer",
			name: "20261210-152100-reviewer",
			exitCode: "0",
			outcome: "finished",
			cause: null,
			meta: {
				trigger: fullTrigger,
				model: "gpt-6.2-sol",
				started: "2026-12-10T15:21:00",
				ended: "2026-12-10T15:24:00",
				items: ["0044", "0069"],
			},
			prompt: null,
			report: "LGTM",
			stderrTail: null,
			result: null,
		}
		const html = renderToStaticMarkup(<RunView r={detail} />)
		expect(html).toContain(fullTrigger)
	})

	it("renders estimated, recorded, and missing costs distinctly across Now and Run views, and labels totals with estimates", () => {
		const clockNow = new Date("2026-12-10T15:30:00").getTime()
		const runs: RunRow[] = [
			makeRunRow({
				name: "20261210-152100-reviewer",
				agent: "reviewer",
				started: "2026-12-10T15:21:00",
				ended: "2026-12-10T15:24:00",
				engine: "codex",
				model: "gpt-6.2-sol",
				usage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: 0.25, costEstimated: true },
			}),
			makeRunRow({
				name: "20261210-151500-worker",
				agent: "worker",
				started: "2026-12-10T15:15:00",
				ended: "2026-12-10T15:18:00",
				engine: "claude",
				model: "claude-opus-5-5",
				usage: { outputTokens: 500, costUsd: 1.1 },
			}),
			makeRunRow({
				name: "20261210-151000-shipper",
				agent: "shipper",
				started: "2026-12-10T15:10:00",
				ended: "2026-12-10T15:11:00",
				engine: "cursor",
				model: "auto",
				usage: { inputTokens: 77700, cacheReadTokens: 265856, outputTokens: 4047, costUsd: null },
			}),
			makeRunRow({
				name: "20261210-150500-worker",
				agent: "worker",
				started: "2026-12-10T15:05:00",
				ended: "2026-12-10T15:05:10",
				outcome: "failed",
				engine: "codex",
				model: "gpt-6.2-sol",
				usage: null,
			}),
		]

		const nowWithEstimate = makeNow({ last24h: { runs: 4, costUsd: 1.35, costEstimated: true } })
		const html = renderToStaticMarkup(<NowView now={nowWithEstimate} runs={runs} issues={[]} clockNow={clockNow} />)
		expect(html).toContain("spent (includes estimates).")
		expect(html).toContain('cost-est')
		expect(html).toContain("est.</span>")
		expect(html).toContain("Estimated. Codex doesn&#x27;t report what a run cost, so this is 883k input (815k cached) and 3.6k output tokens at gpt-6.2-sol&#x27;s API prices. A subscription run may have cost nothing extra.")
		expect(html).toContain('title="Reported by Claude Code">$1.10</span>')
		expect(html).toContain("auto has no price in the pricing table")
		expect(html).toContain("no token counts were recorded")

		const nowPlain = makeNow({ last24h: { runs: 1, costUsd: 1.1, costEstimated: false } })
		const plainHtml = renderToStaticMarkup(<NowView now={nowPlain} runs={[runs[1]!]} issues={[]} clockNow={clockNow} />)
		expect(plainHtml).toContain("1 run in the last 24 hours, $1.10 spent.")
		expect(plainHtml).not.toContain("includes estimates")
		expect(plainHtml).not.toContain("cost-est")

		const estDetail: RunDetail = {
			runDir: "/ana/.ana/runs/20261210-152100-reviewer",
			project: "ana",
			agent: "reviewer",
			name: "20261210-152100-reviewer",
			exitCode: "0",
			outcome: "finished",
			cause: null,
			meta: {
				engine: "agy",
				model: "gemini-4-hydrogen-high",
				started: "2026-12-10T15:21:00",
				ended: "2026-12-10T15:24:00",
				usage: { inputTokens: 251910, cacheReadTokens: 2018026, outputTokens: 15354, costUsd: 0.64, costEstimated: true },
			},
			prompt: null,
			report: "LGTM",
			stderrTail: null,
			result: null,
		}
		const detailHtml = renderToStaticMarkup(<RunView r={estDetail} />)
		expect(detailHtml).toContain("cost-est")
		expect(detailHtml).toContain("<button type=\"button\"")
		expect(detailHtml).toContain("Estimated. Antigravity doesn&#x27;t report what a run cost, so this is 2.3M input (2.0M cached) and 15k output tokens at gemini-4-hydrogen-high&#x27;s API prices.")
		expect(detailHtml).toContain("(estimated from tokens)")
	})
})
