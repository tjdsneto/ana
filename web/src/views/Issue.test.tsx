import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { INBOX_URL, REGISTRY_URL, type IssueDetail, type IssueDetailDependency, type IssueRelated, type RunRow } from "../api"
import { confirmIssueAction, IssueDetailView } from "./Issue"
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
		held: false,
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
		filedRun: null,
		...rest,
	}
}

function related(id: string, overrides: Partial<IssueRelated> = {}): IssueRelated {
	return { id, title: `Issue ${id}`, state: "ready", assignee: "worker", closed: false, closedAs: null, missing: false, held: false, ...overrides }
}

function dependency(id: string, overrides: Partial<IssueDetailDependency> = {}): IssueDetailDependency {
	return { id, title: `Issue ${id}`, state: "ready", assignee: "worker", closed: false, closedAs: null, complete: false, status: "open", holds: !overrides.complete, held: false, ...overrides }
}

const shipped = (id: string): IssueDetailDependency =>
	dependency(id, { state: "done", assignee: null, closed: true, closedAs: "completed", complete: true, status: "completed" })

function run(name: string, overrides: Partial<RunRow> = {}): RunRow {
	return {
		run_dir: `/ana/.ana/runs/${name}`, project: "ana", agent: name.slice(16), name, session_id: null, trig: "1 ready item assigned to it",
		model: "opus", started: "2026-12-09T12:00:00Z", ended: "2026-12-09T12:03:00Z", exit_code: "0", outcome: "finished",
		usage: { costUsd: 0.5 }, inbox_post: null, looked_at: null, items: [], ...overrides,
	}
}

const render = (item: IssueDetail, embedded = false): string => renderToStaticMarkup(<IssueDetailView item={item} embedded={embedded} />)

// One section of the page, from its heading to the next section.
function section(html: string, title: string): string {
	const start = html.search(new RegExp(`<h[23]>${title}</h[23]>`))
	return start < 0 ? "" : html.slice(start, html.indexOf("</section>", start))
}

describe("Issue actions", () => {
	afterEach(() => vi.unstubAllGlobals())

	it.each([
		[{ state: "backlog" }, null, "Mark ready"],
		[{ state: "ready", assignee: "reviewer" }, null, "Back to backlog"],
		[{ state: "ready", assignee: "human", reviewVerdict: "pass" }, "ib-fixture", "Approve"],
		[{ state: "ready", assignee: "human", reviewVerdict: "pass", approvedBy: "human" }, null, "Back to backlog"],
		[{ state: "ready", assignee: "human" }, "ib-fixture", "Answer in inbox"],
		[{ state: "in-progress" }, null, null],
		[{ state: "split" }, null, null],
		[{ state: "done" }, null, null],
		[{ state: "blocked" }, null, null],
	] as const)("picks the action for %j with inbox %j", (meta, inbox, label) => {
		const html = renderToStaticMarkup(<IssueDetailView item={makeDetail({ id: "0001", meta, inbox })} />)
		expect([...html.matchAll(/>(Mark ready|Back to backlog|Approve|Answer in inbox)<\//g)].map((m) => m[1]))
			.toEqual(label ? [label] : [])
		if (label === "Answer in inbox") expect(html).toContain(`href="${INBOX_URL}/e/ib-fixture"`)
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
	it("puts the status before the summary, and the summary before the rest of the text", () => {
		const html = render(makeDetail({
			id: "0070",
			meta: { type: "bug", severity: "high", priority: "1", size: "13", tags: "web, ui" },
			body: "# 0070 — Issue 0070\n\n**Summary:** What it is.\n\n**Found via:** a look.\n\n## Why\n\nBecause.",
		}))
		const at = (text: string): number => {
			const index = html.indexOf(text)
			expect(index, text).toBeGreaterThan(-1)
			return index
		}
		expect(at("<h1>Issue 0070</h1>")).toBeLessThan(at("Waiting for the worker to take it"))
		expect(at("Waiting for the worker to take it")).toBeLessThan(at("What it is."))
		expect(at("What it is.")).toBeLessThan(at("Because."))
		expect(html.match(/What it is\./g)).toHaveLength(1)
		expect(html).not.toContain("0070 — Issue 0070")
		for (const fact of ["bug", "high severity", "P1", "13 points, must be split", ">web<", ">ui<"]) expect(html).toContain(fact)
	})

	it("says the held issue's dependency and its state, and puts each reason on its own row", () => {
		const html = render(makeDetail({
			id: "0636",
			meta: { dependsOn: "0634, 0625", dependsWhy: "0634 measures the pilot graders; 0625: adds the motion measures; and one more thing" },
			held: true,
			dependencies: [shipped("0625"), dependency("0634", { assignee: "human" })],
		}))
		expect(html).toContain('Waits for <a class="mono" href="#/issues/ana/0634">0634</a>, which is waiting on you')
		const depends = section(html, "Depends on")
		expect(depends.indexOf("measures the pilot graders")).toBeGreaterThan(depends.indexOf("#/issues/ana/0634"))
		expect(depends.indexOf("adds the motion measures; and one more thing")).toBeGreaterThan(depends.indexOf("#/issues/ana/0625"))
		// The one it still waits for comes first.
		expect(depends.indexOf("#/issues/ana/0634")).toBeLessThan(depends.indexOf("#/issues/ana/0625"))
	})

	it("keeps a reason that names no dependency of the issue", () => {
		const html = render(makeDetail({
			id: "0636",
			meta: { dependsWhy: "0699 was dropped; see the plan" },
			dependencies: [shipped("0625"), shipped("0634")],
		}))
		expect(section(html, "Depends on")).toContain("0699 was dropped; see the plan")
	})

	it("warns about a dependency with no file or that will not ship", () => {
		const html = render(makeDetail({
			id: "0070",
			held: true,
			dependencies: [
				dependency("0068", { status: "missing", title: null, state: null, assignee: null }),
				dependency("0069", { status: "deferred", state: "done", closed: true, closedAs: "deferred" }),
			],
		}))
		const depends = section(html, "Depends on")
		expect(depends).toContain("No file has this id")
		expect(depends).not.toContain('href="#/issues/ana/0068"')
		expect(depends).toContain("Closed as deferred: it will not ship")
	})

	it("folds finished dependencies only when there are more than three", () => {
		const some = ["0001", "0002", "0003"].map(shipped)
		expect(render(makeDetail({ id: "0070", dependencies: some }))).not.toContain("3 done")
		const html = render(makeDetail({ id: "0070", held: true, dependencies: [...some, shipped("0004"), dependency("0005")] }))
		expect(html).toContain("<summary>4 done</summary>")
		expect(html.indexOf('row-link related-row" href="#/issues/ana/0005"')).toBeLessThan(html.indexOf("4 done"))
	})

	it.each([
		["discarded", "0069 was closed as discarded: it will not ship"],
		["deferred", "0069 was closed as deferred: it will not ship"],
		["completed", null],
		["", null],
	])("warns an open dependent when this issue closed as %j", (closedAs, warning) => {
		const html = render(makeDetail({
			id: "0069",
			closed: true,
			meta: { state: "done", ...(closedAs ? { closedAs } : {}) },
			blocks: [related("0070")],
		}))
		const needed = section(html, "Needed by")
		expect(needed).toContain('href="#/issues/ana/0070"')
		if (warning) expect(needed).toContain(warning)
		else expect(needed).not.toContain("will not ship")
	})

	it("leaves out sections with nothing in them", () => {
		const html = render(makeDetail({ id: "0001", body: "Just text." }))
		for (const title of ["Depends on", "Needed by", "Part of", "Parts", "Runs", "Summary"]) expect(section(html, title), title).toBe("")
		expect(html).toContain("Just text.")
	})

	it("nests an embedded issue's headings under the project's", () => {
		const html = render(makeDetail({ id: "0069", body: "**Summary:** s\n\n## Why\n\nx", runs: [run("20261209-120000-worker")] }), true)
		expect(html).toContain("<h2>Issue 0069</h2>")
		for (const title of ["Summary", "Runs", "Description", "Details"]) expect(html).toContain(`<h3>${title}</h3>`)
		expect(html).toMatch(/<h4 [^>]*>Why<\/h4>/)
		expect(html).not.toContain("<h1")
		expect(html).not.toContain("Breadcrumb")
	})

	it("shows one chip when the session that filed the issue follows it", () => {
		const session = "1c711b17-a723-4aa7-85cc-fc2e349b360d"
		const body = `**Found via:** filed in session ${session}, under the intent "Design an eval loop" (tp-49ku).`
		const both = render(makeDetail({ id: "0636", meta: { filedBy: `claude:${session}`, coordinatedBy: session, filedIntent: "tp-49ku" }, body }))
		expect(both).toContain("Filed and followed by")
		expect(both.match(/class="actor-chip"/g)).toHaveLength(1)
		expect(both).toContain(`href="${REGISTRY_URL}/session/${session}"`)
		expect(both).toContain('While working on: <span class="actor-goal">Design an eval loop</span>')

		const other = "2d711b17-a723-4aa7-85cc-fc2e349b360d"
		const two = render(makeDetail({ id: "0636", meta: { filedBy: `claude:${session}`, coordinatedBy: `codex:${other}` } }))
		expect(two).toContain("<dt>Followed by</dt>")
		expect(two).toContain("<dt>Filed by</dt>")
		expect(two.match(/class="actor-chip"/g)).toHaveLength(2)
	})

	it("links the run that filed the issue, in the project it ran in", () => {
		const name = "20261218-210019-registry-mismatch-finder"
		const html = render(makeDetail({
			id: "0205",
			meta: { filedBy: `run:${name}` },
			filedRun: { project: "cockpit", agent: "registry-mismatch-finder", name, engine: "claude", model: "opus", started: "2026-12-19T00:00:19Z", outcome: "finished" },
		}))
		expect(html).toContain(`href="#/runs/cockpit/${name}"`)
		expect(html).toContain("in cockpit")
		expect(render(makeDetail({ id: "0205", meta: { filedBy: `run:${name}` } }))).not.toContain("#/runs/cockpit")
	})

	it("shows who holds an issue in progress", () => {
		const name = "20261209-100000-worker"
		const html = render(makeDetail({ id: "0001", meta: { state: "in-progress", takenBy: name }, runs: [run(name)] }))
		const status = html.slice(html.indexOf('aria-label="Status"'), html.indexOf("</section>"))
		expect(status).toContain("The worker is on it")
		expect(status).toContain(`href="#/runs/ana/${name}"`)
	})

	it("does not repeat the chip of the session at work when it also filed the issue", () => {
		const session = "1c711b17-a723-4aa7-85cc-fc2e349b360d"
		const meta = { state: "in-progress", assignee: "interactive-session", takenBy: session, filedBy: `claude:${session}` }
		const html = render(makeDetail({ id: "0001", meta }))
		expect(html.match(/class="actor-chip"/g)).toHaveLength(1)
		expect(html).toContain("<dt>Filed by</dt><dd>The session working on it</dd>")
		expect(render(makeDetail({ id: "0001", meta: { ...meta, takenBy: session.replace("1c", "2d") } })).match(/class="actor-chip"/g)).toHaveLength(2)
	})

	it("links the one issue that holds it, and says when a related issue is held", () => {
		const held = { held: true, dependencies: [dependency("0002")] }
		expect(render(makeDetail({ id: "0001", ...held }))).toContain('<a class="button" href="#/issues/ana/0002">Open 0002</a>')
		expect(render(makeDetail({ id: "0001", meta: { state: "backlog" }, ...held, held: false }))).not.toContain("Open 0002")
		expect(render(makeDetail({ id: "0001", held: true, dependencies: [dependency("0002"), dependency("0003")] }))).not.toContain("Open 000")
		const needed = section(render(makeDetail({ id: "0002", blocks: [related("0001", { held: true }), related("0003", { state: "backlog" })] })), "Needed by")
		expect([...needed.matchAll(/class="badge [^"]*">([^<]*)/g)].map((m) => m[1])).toEqual(["held", "backlog"])
	})

	it("keeps the link to a question the status does not show", () => {
		const facts = (item: IssueDetail): string => section(render(item), "Details")
		const link = `<dt>Question</dt><dd><a class="mono" href="${INBOX_URL}/e/ib-p5fy"`
		expect(facts(makeDetail({ id: "0191", meta: { state: "backlog", inbox: "ib-p5fy" }, inbox: "ib-p5fy" }))).toContain(link)
		expect(facts(makeDetail({ id: "0191", meta: { assignee: "human", reviewVerdict: "pass" }, waitsOnTiago: true, inbox: "ib-p5fy" }))).toContain(link)
		expect(facts(makeDetail({ id: "0191", meta: { assignee: "human" }, waitsOnTiago: true, inbox: "ib-p5fy" }))).not.toContain("Question")
		expect(facts(makeDetail({ id: "0191", meta: { state: "in-progress", blockedBy: "inbox ib-p5fy — pick one" }, inbox: "ib-p5fy" }))).not.toContain("Question")
	})

	it("says who approves the ship until it is approved", () => {
		expect(render(makeDetail({ id: "0001", meta: { state: "backlog" } }))).toContain("<dt>Ship approval</dt><dd>Yours: the project sets no ship mode</dd>")
		expect(render(makeDetail({ id: "0001", meta: { assignee: "shipper", approved: "2026-12-09" } }))).not.toContain("Ship approval")
		expect(render(makeDetail({ id: "0001", meta: { state: "split" } }))).not.toContain("Ship approval")
	})

	it("offers the hand-over only while the issue waits on Tiago", () => {
		const body = "## Hand-over to human (2026-12-18)\n\nold\n\n## Hand-over to human (2026-12-20)\n\nnew"
		const waiting = makeDetail({ id: "0001", meta: { assignee: "human" }, waitsOnTiago: true, body })
		expect(render(waiting)).toContain("Read the hand-over")
		expect(render({ ...waiting, waitsOnTiago: false })).not.toContain("Read the hand-over")
		expect(render({ ...waiting, body: "## Hand-over to worker\n\nx" })).not.toContain("Read the hand-over")
	})

	it("lists the latest three runs and says how many there are", () => {
		const names = ["20261209-120000-reviewer", "20261209-110000-worker", "20261209-100000-worker", "20261209-090000-worker"]
		const html = render(makeDetail({
			id: "0001",
			runs: names.map((name, i) => run(name, i === 1
				? { engine: "codex", usage: { inputTokens: 883492, cacheReadTokens: 815104, outputTokens: 3555, costUsd: 0.25, costEstimated: true } }
				: {})),
		}))
		for (const name of names.slice(0, 3)) expect(html).toContain(`href="#/runs/ana/${name}"`)
		expect(html).not.toContain(names[3])
		expect(html).toContain("Show all 4")
		expect(html).toContain("Estimated. Codex doesn&#x27;t report what a run cost")
		expect(html.indexOf(names[0]!)).toBeLessThan(html.indexOf(names[1]!))
	})

	it("keeps every key and value of the file, one nobody planned for included", () => {
		const meta: Record<string, string> = {
			id: "0077", title: "Full frontmatter check", state: "ready", type: "feature", severity: "high", priority: "1", size: "5", tags: "web, ui",
			milestone: "2026-q4", assignee: "human", handedBy: "worker", handoffs: "2", takenBy: "20261209-100000-worker",
			dispatchAfter: "2026-12-10T18:00:00", dispatchAttempts: "1", dispatchDeferReason: "main checkout claimed",
			blockedBy: "inbox ib-rqmh — which source", humanReason: "needs a login", reviewVerdict: "fail", approved: "2026-12-09", approvedBy: "human",
			shipMode: "human", shipBlocked: "tests failed", shippedAs: "abc1234", closedAs: "completed", branch: "tn/feat/0077-check",
			baseBranch: "master", worktree: "../ana-wt/0077-check", inbox: "ib-rqmh", answered: "ib-prev", reportInbox: "ib-rep1",
			approvalInbox: "ib-app1", reportCommit: "deadbeef1234", approvalCommit: "deadbeef5678", evalHash: "0123abcd",
			github: "https://github.com/example/repo/issues/1", dependsOn: "0069", dependsWhy: "0069: needs its parser", parent: "0019",
			filedBy: "claude:1c711b17-a723-4aa7-85cc-fc2e349b360d", filedIntent: "tp-49ku", coordinatedBy: "claude:1c711b17-a723-4aa7-85cc-fc2e349b360d",
			permission: "auto", customNote: "preserve me",
		}
		const html = render(makeDetail({
			id: "0077", meta, waitsOnTiago: true, inbox: "ib-rqmh",
			dependencies: [dependency("0069")],
			parent: related("0019", { state: "split", assignee: null }),
			children: [related("0078", { state: "done", closed: true, closedAs: "completed" })],
			shipMode: { effective: "human", source: "item" },
		}))
		const raw = html.slice(html.indexOf("All fields in the file"))
		for (const [key, value] of Object.entries(meta)) {
			expect(raw, key).toContain(`<dt>${key}</dt><dd>${/^https/.test(value) ? `<a href="${value}"` : value}`)
		}
		expect(raw).toContain("0077-fixture.md")
		// permission and customNote have no place of their own.
		expect(raw).toContain("2 only here")
		for (const id of ["ib-rqmh", "ib-rep1", "ib-prev", "ib-app1"]) expect(html).toContain(`href="${INBOX_URL}/e/${id}"`)
		for (const id of ["0019", "0069", "0078"]) expect(html).toContain(`href="#/issues/ana/${id}"`)
		expect(html).toContain("example/repo#1")
		expect(html).toContain("1 of 1 done")
	})
})

describe("an issue in the list", () => {
	it("links the issue and the one it waits for", () => {
		const issue = makeDetail({ id: "0070", blocked: true, dependencies: [dependency("0069")] })
		const html = renderToStaticMarkup(
			<IssueList
				issues={[{
					project: "ana", id: "0070", file: "0070-fixture.md", closed: false, lane: "ready", meta: issue.meta, blocked: true,
					dependencies: issue.dependencies, parked: false, dispatchAfter: null, waitsOnTiago: false, inbox: null, oddAssignee: false,
					lastRun: null, activity: null, type: null, tags: [], priority: null, size: null,
				}]}
			/>,
		)
		expect(html).toContain('href="#/issues/ana/0070"')
		expect(html).toContain('href="#/issues/ana/0069"')
	})
})
