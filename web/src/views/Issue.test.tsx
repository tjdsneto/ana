import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { INBOX_URL, type IssueDetail } from "../api"
import { confirmIssueAction, IssueDetailView, issueTurnSummary } from "./Issue"
import { IssueList } from "./Issues"

vi.mock("dompurify", () => ({
	default: { sanitize: (html: string) => html },
}))

function makeDetail(overrides: Partial<IssueDetail> & { id: string; meta?: Record<string, string> }): IssueDetail {
	const { id, meta = {}, ...rest } = overrides
	return {
		project: "ana",
		id,
		file: `${id}-fixture.md`,
		closed: false,
		meta: { id, title: `Issue ${id}`, state: "ready", assignee: "worker", ...meta },
		body: "# Body\n\nDetails.",
		blocked: false,
		dependencies: [],
		blocks: [],
		parent: null,
		children: [],
		parked: false,
		dispatchAfter: null,
		waitsOnTiago: false,
		inbox: null,
		oddAssignee: false,
		shipMode: { effective: "human", source: "project-default" },
		runs: [],
		...rest,
	}
}

describe("Issue actions", () => {
	afterEach(() => vi.unstubAllGlobals())

	it.each([
		[{ state: "backlog" }, null, "Mark ready"],
		[{ state: "ready", assignee: "reviewer" }, null, "Back to backlog"],
		[{ state: "ready", assignee: "human", reviewVerdict: "pass" }, "ib-fixture", "Approve"],
		[{ state: "ready", assignee: "human", reviewVerdict: "pass", approvedBy: "human" }, null, "Back to backlog"],
		[{ state: "ready", assignee: "human" }, "ib-fixture", "Open in inbox"],
		[{ state: "in-progress" }, null, null],
		[{ state: "split" }, null, null],
		[{ state: "done" }, null, null],
		[{ state: "blocked" }, null, null],
	] as const)("picks the action for %j with inbox %j", (meta, inbox, label) => {
		const html = renderToStaticMarkup(<IssueDetailView item={makeDetail({ id: "0001", meta, inbox })} />)
		expect([...html.matchAll(/>(Mark ready|Back to backlog|Approve|Open in inbox)<\//g)].map((m) => m[1]))
			.toEqual(label ? [label] : [])
		if (label === "Open in inbox") expect(html).toContain(`href="${INBOX_URL}/e/ib-fixture"`)
	})

	it.each(["ready", "backlog", "approve"] as const)("posts %s only after confirmation", async (action) => {
		const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
		const fetch = vi.fn(async () => Response.json({ stdout: "Updated 0001" }))
		vi.stubGlobal("window", { confirm })
		vi.stubGlobal("fetch", fetch)

		expect(confirmIssueAction(action, "ana", "0001")).toBeUndefined()
		expect(fetch).not.toHaveBeenCalled()
		await expect(confirmIssueAction(action, "ana", "0001")).resolves.toEqual({ stdout: "Updated 0001" })
		expect(confirm).toHaveBeenCalledWith(expect.stringContaining(`ana issue ${action} 0001`))
		expect(fetch).toHaveBeenCalledExactlyOnceWith(`/api/levers/issue.${action}`, expect.objectContaining({
			method: "POST",
			body: JSON.stringify({ project: "ana", id: "0001" }),
		}))
	})

	it("surfaces a command refusal", async () => {
		vi.stubGlobal("window", { confirm: () => true })
		vi.stubGlobal("fetch", async () => Response.json({ stderr: "Issue is no longer ready\n" }, { status: 422 }))
		await expect(confirmIssueAction("backlog", "ana", "0001")).rejects.toThrow("Issue is no longer ready")
	})
})

describe("Issue detail view", () => {
	it("appends blockedBy to the status line and leaves an item without it unchanged", () => {
		const withLine = makeDetail({
			id: "0211",
			meta: { id: "0211", title: "Waiting item", state: "ready", assignee: "human", handedBy: "worker", inbox: "ib-x1", blockedBy: "inbox ib-x1 — which source" },
			waitsOnTiago: true,
			inbox: "ib-x1",
		})
		const without = makeDetail({
			id: "0212",
			meta: { id: "0212", title: "Plain wait", state: "ready", assignee: "human", handedBy: "worker", inbox: "ib-x2" },
			waitsOnTiago: true,
			inbox: "ib-x2",
		})
		expect(issueTurnSummary(withLine)).toBe("Waiting on you: question ib-x1 · inbox ib-x1 — which source")
		expect(issueTurnSummary(without)).toBe("Waiting on you: question ib-x2")
		expect(renderToStaticMarkup(<IssueDetailView item={withLine} />)).toContain("inbox ib-x1 — which source")
		expect(renderToStaticMarkup(<IssueDetailView item={without} />)).not.toContain("which source")
	})

	it("links 0070 to 0069 with 0069 state and wait reason, and lists 0070 under blocks on 0069", () => {
		const issue0070 = makeDetail({
			id: "0070",
			meta: {
				id: "0070",
				title: "Dependent item",
				state: "ready",
				assignee: "worker",
				dependsOn: "0069",
			},
			blocked: true,
			dependencies: [
				{
					id: "0069",
					complete: false,
					status: "open",
					title: "Prerequisite item",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
				},
			],
		})

		const issue0069 = makeDetail({
			id: "0069",
			meta: {
				id: "0069",
				title: "Prerequisite item",
				state: "ready",
				assignee: "worker",
			},
			blocks: [
				{
					id: "0070",
					title: "Dependent item",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
					missing: false,
				},
			],
		})

		const listHtml = renderToStaticMarkup(
			<IssueList
				issues={[
					{
						project: "ana",
						id: "0070",
						file: "0070-fixture.md",
						closed: false,
						lane: "ready",
						meta: issue0070.meta,
						blocked: true,
						dependencies: issue0070.dependencies,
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
					},
				]}
			/>,
		)
		expect(listHtml).toContain('href="#/issues/ana/0070"')
		expect(listHtml).toContain('href="#/issues/ana/0069"')

		const html70 = renderToStaticMarkup(<IssueDetailView item={issue0070} />)
		expect(html70).toContain("<h1>Dependent item</h1>")
		expect(html70).toContain("Held: waits on 0069")
		expect(html70).toContain('href="#/issues/ana/0069"')
		expect(html70).toContain("Prerequisite item")
		expect(html70).toContain("ready · worker")
		expect(html70).toContain("0070 waits on 0069")

		const html69 = renderToStaticMarkup(<IssueDetailView item={issue0069} />)
		expect(html69).toContain("<h3>Blocks</h3>")
		expect(html69).toContain('href="#/issues/ana/0070"')
		expect(html69).toContain("Dependent item")
		expect(html69).toContain("0070 waits on 0069")
	})

	it.each([
		["discarded", "closed as discarded — will not ship"],
		["deferred", "closed as deferred — will not ship"],
		["completed", "0069 is complete"],
		["", "0069 is complete"],
	])("describes an open dependent when the prerequisite closes as %j", (closedAs, note) => {
		const item = makeDetail({
			id: "0069",
			closed: true,
			meta: { state: "done", ...(closedAs ? { closedAs } : {}) },
			blocks: [
				{
					id: "0070",
					title: "Dependent item",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
					missing: false,
				},
			],
		})

		const html = renderToStaticMarkup(<IssueDetailView item={item} />)
		expect(html).toContain(note)
		expect(html).not.toContain("unblocked")
	})

	it("scopes completion to one prerequisite when another is open", () => {
		const prerequisite = makeDetail({
			id: "0047",
			closed: true,
			meta: { state: "done", closedAs: "completed" },
			blocks: [
				{
					id: "0078",
					title: "Dependent item",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
					missing: false,
				},
			],
		})
		const dependent = makeDetail({
			id: "0078",
			meta: { dependsOn: "0047,0088" },
			blocked: true,
			dependencies: [
				{
					id: "0047",
					title: "Completed prerequisite",
					state: "done",
					assignee: null,
					closed: true,
					closedAs: "completed",
					complete: true,
					status: "completed",
				},
				{
					id: "0088",
					title: "Open prerequisite",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
					complete: false,
					status: "open",
				},
			],
		})

		const blocksHtml = renderToStaticMarkup(<IssueDetailView item={prerequisite} />)
		expect(blocksHtml).toContain('href="#/issues/ana/0078"')
		expect(blocksHtml).toContain("0047 is complete")
		expect(blocksHtml).not.toContain("unblocked")
		expect(renderToStaticMarkup(<IssueDetailView item={dependent} />)).toContain("Held: waits on 0088")
	})

	it("nests the legacy route's sections below its issue heading", () => {
		const item = makeDetail({ id: "0069" })
		const html = renderToStaticMarkup(<IssueDetailView item={item} embedded />)

		expect(html).toContain("<h2>Issue 0069</h2>")
		expect(html).toMatch(/<h3 [^>]*>Dependencies<\/h3>/)
		expect(html).toContain("<h4>Blocks</h4>")
		expect(html).toMatch(/<h3 [^>]*>Runs<\/h3>/)
		expect(html).toMatch(/<h3 [^>]*>Body<\/h3>/)
	})

	it("renders every frontmatter key, parent/children, inbox links, and runs newest first", () => {
		const meta: Record<string, string> = {
			id: "0077",
			title: "Full frontmatter check",
			state: "ready",
			assignee: "human",
			handedBy: "worker",
			handoffs: "2",
			takenBy: "20261209-100000-worker",
			dispatchAfter: "2026-12-10T18:00:00",
			dispatchAttempts: "1",
			dispatchDeferReason: "main checkout claimed",
			reviewVerdict: "fail",
			approved: "2026-12-09",
			approvedBy: "human",
			shipMode: "human",
			shipBlocked: "tests failed",
			shippedAs: "abc1234",
			closedAs: "completed",
			branch: "tn/feat/0077-check",
			baseBranch: "master",
			worktree: "../ana-wt/0077-check",
			inbox: "ib-rqmh",
			answered: "ib-prev",
			reportInbox: "ib-rep1",
			reportCommit: "deadbeef1234",
			github: "https://github.com/example/repo/issues/1",
			dependsOn: "0069",
			parent: "0019",
			severity: "high",
			priority: "1",
			tags: "web, ui",
			permission: "auto",
			customNote: "preserve me",
		}

		const item = makeDetail({
			id: "0077",
			meta,
			waitsOnTiago: true,
			inbox: "ib-rqmh",
			blocked: true,
			dependencies: [
				{
					id: "0069",
					complete: false,
					status: "open",
					title: "Base",
					state: "ready",
					assignee: "worker",
					closed: false,
					closedAs: null,
				},
			],
			parent: {
				id: "0019",
				title: "Split epic",
				state: "split",
				assignee: null,
				closed: false,
				closedAs: null,
				missing: false,
			},
			children: [
				{
					id: "0078",
					title: "Follow-up part",
					state: "done",
					assignee: null,
					closed: true,
					closedAs: "completed",
					missing: false,
				},
			],
			shipMode: { effective: "human", source: "item" },
			runs: [
				{
					run_dir: "/ana/.ana/runs/20261209-120000-reviewer",
					project: "ana",
					agent: "reviewer",
					name: "20261209-120000-reviewer",
					session_id: null,
					trig: "1 ready item assigned to it",
					model: "opus",
					started: "2026-12-09T12:00:00Z",
					ended: "2026-12-09T12:03:00Z",
					exit_code: "0",
					outcome: "finished",
					usage: { costUsd: 0.5 },
					inbox_post: null,
					looked_at: null,
					items: ["0077"],
				},
				{
					run_dir: "/ana/.ana/runs/20261209-090000-worker",
					project: "ana",
					agent: "worker",
					name: "20261209-090000-worker",
					session_id: null,
					trig: "1 ready item assigned to it",
					engine: "codex",
					model: "gpt-6.2-sol",
					started: "2026-12-09T09:00:00Z",
					ended: "2026-12-09T09:10:00Z",
					exit_code: "1",
					outcome: "failed",
					usage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: 0.25, costEstimated: true },
					inbox_post: null,
					looked_at: null,
					items: ["0077"],
				},
			],
		})

		const html = renderToStaticMarkup(<IssueDetailView item={item} />)
		expect(html).toContain("Flow")
		expect(html).toContain("Review and ship")
		expect(html).toContain("Code")
		expect(html).toContain("Links")
		expect(html).toContain("Other")

		for (const [key, value] of Object.entries(meta)) {
			if (key !== "title" && key !== "dependsOn" && key !== "parent") {
				expect(html).toContain(`<dt>${key}</dt>`)
			}
			expect(html).toContain(value)
		}

		expect(html).toContain(`href="${INBOX_URL}/e/ib-rqmh"`)
		expect(html).toContain(`href="${INBOX_URL}/e/ib-rep1"`)
		expect(html).toContain('href="#/issues/ana/0019"')
		expect(html).toContain('href="#/issues/ana/0078"')
		expect(html).toContain('href="#/runs/ana/20261209-120000-reviewer"')
		expect(html).toContain('href="#/runs/ana/20261209-090000-worker"')
		expect(html).toContain('class="muted small num cost-est"')
		expect(html).toContain("Estimated. Codex doesn&#x27;t report what a run cost")
		expect(html.indexOf("20261209-120000-reviewer")).toBeLessThan(html.indexOf("20261209-090000-worker"))
	})

	it("summarizes whose turn it is across waiting, parked, held, and closed states", () => {
		expect(
			issueTurnSummary(
				makeDetail({
					id: "0001",
					meta: { id: "0001", title: "Q", state: "ready", assignee: "human", inbox: "ib-1234" },
					waitsOnTiago: true,
					inbox: "ib-1234",
				}),
			),
		).toBe("Waiting on you: question ib-1234")

		expect(
			issueTurnSummary(
				makeDetail({
					id: "0002",
					meta: { id: "0002", title: "P", state: "ready", assignee: "worker", dispatchDeferReason: "dirty" },
					parked: true,
					dispatchAfter: "2099-01-09T12:00:00Z",
				}),
			),
		).toMatch(/^Parked until .* \(dirty\)$/)

		expect(
			issueTurnSummary(
				makeDetail({
					id: "0003",
					meta: { id: "0003", title: "C", state: "done", shippedAs: "1234567890abcdef" },
					closed: true,
				}),
			),
		).toBe("Closed · shipped as 1234567")
	})
})
