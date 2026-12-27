import { describe, expect, it } from "vitest"
import type { IssueDetail, IssueDetailDependency } from "../api"
import { issueStatus, issueSteps, partsText, shipApproval } from "./issueStatus"

function item(meta: Record<string, string>, rest: Partial<IssueDetail> = {}): IssueDetail {
	return {
		project: "ana", id: "0001", file: "0001-x.md", closed: false, meta: { id: "0001", title: "T", ...meta }, body: "", blocked: false, held: false,
		dependencies: [], blocks: [], parent: null, children: [], parked: false, dispatchAfter: null, waitsOnTiago: false, inbox: null,
		oddAssignee: false, shipMode: { effective: "human", source: "project-default" }, runs: [], filedRun: null, ...rest,
	}
}

function dep(id: string, overrides: Partial<IssueDetailDependency> = {}): IssueDetailDependency {
	return { id, title: null, state: "ready", assignee: "worker", closed: false, closedAs: null, complete: false, status: "open", holds: !overrides.complete, held: false, ...overrides }
}

function said(it: IssueDetail): { badge: string; headline: string; notes: string[] } {
	const { badge, headline, notes } = issueStatus(it)
	return { badge: badge.label, headline: partsText(headline), notes: notes.map(partsText) }
}

const steps = (it: IssueDetail): string[] | undefined => issueSteps(it)?.map((s) => `${s.label} ${s.tone}: ${partsText(s.detail)}`)

describe("issueStatus", () => {
	const human = { state: "ready", assignee: "human" }
	const waits = { waitsOnTiago: true }

	it.each([
		["a question, without the entry its button opens", item({ ...human, handedBy: "worker", inbox: "ib-x1", blockedBy: "inbox ib-x1 — which source?" }, { ...waits, inbox: "ib-x1" }),
			{ badge: "for you", headline: "which source?", notes: ["Asked by the worker"] }],
		["a question with no words", item({ ...human, handedBy: "worker" }, { ...waits, inbox: "ib-x1" }),
			{ badge: "for you", headline: "A question waits for your answer.", notes: ["Asked by the worker"] }],
		["a task of his", item({ ...human, handedBy: "worker", blockedBy: "log in to the bank" }, waits),
			{ badge: "for you", headline: "log in to the bank", notes: ["Handed over by the worker"] }],
		["an approval", item({ ...human, reviewVerdict: "pass" }, waits), { badge: "for you", headline: "Passed review. Ship it?", notes: [] }],
		["a stopped ship behind a question", item({ ...human, reviewVerdict: "pass", approved: "2026-12-01", shipBlocked: "tests failed", blockedBy: "inbox ib-x1 — ship it?" }, { ...waits, inbox: "ib-x1" }),
			{ badge: "for you", headline: "ship it?", notes: ["Ship stopped: tests failed"] }],
		["a failed review", item({ ...human, reviewVerdict: "fail" }, waits), { badge: "for you", headline: "The last review failed.", notes: [] }],
		["one dependency", item({ state: "ready" }, { held: true, dependencies: [dep("0002", { assignee: "reviewer" }), dep("0003", { complete: true })] }),
			{ badge: "held", headline: "Waits for 0002, which is waiting for review", notes: ["Then the worker can take it"] }],
		["several dependencies", item({ state: "ready" }, { held: true, dependencies: [dep("0002", { state: "in-progress" }), dep("0003", { status: "missing" }), dep("0004", { status: "deferred" })] }),
			{ badge: "held", headline: "Waits for 0002 (in progress), 0003 (no file), 0004 (closed as deferred, will not ship)", notes: ["Then the worker can take it"] }],
		["a held backlog issue", item({ state: "backlog" }, { dependencies: [dep("0002", { status: "missing" })] }),
			{ badge: "backlog", headline: "Not queued: no agent takes it until it is marked ready", notes: ["It also waits for 0002, which has no file"] }],
		["a dependency held in its turn", item({ state: "ready" }, { held: true, dependencies: [dep("0002", { held: true, title: "The parser" })] }),
			{ badge: "held", headline: "Waits for 0002, which is held by its own dependencies", notes: ["The parser", "Then the worker can take it"] }],
		["a question after a failed review", item({ ...human, reviewVerdict: "fail" }, { ...waits, inbox: "ib-x1" }),
			{ badge: "for you", headline: "A question waits for your answer.", notes: ["The last review failed."] }],
		["a session's wait", item({ state: "in-progress", assignee: "interactive-session", blockedBy: "inbox ib-x1 — pick one" }),
			{ badge: "in progress · interactive-session", headline: "A session is on it", notes: ["Waits on ib-x1: pick one"] }],
		["the backlog", item({ state: "backlog", assignee: "planner" }),
			{ badge: "backlog", headline: "Not queued: no agent takes it until it is marked ready", notes: ["Meant for the planner"] }],
		["work to redo", item({ state: "ready", reviewVerdict: "fail" }),
			{ badge: "ready", headline: "Waiting for the worker to take it", notes: ["The last review failed."] }],
		["review", item({ state: "ready", assignee: "reviewer" }), { badge: "ready · reviewer", headline: "Waiting for review", notes: [] }],
		["a stopped ship", item({ state: "ready", assignee: "shipper", shipBlocked: "push failed" }), { badge: "ship stopped", headline: "Ship stopped: push failed", notes: [] }],
		["put off by the autopilot", item({ state: "ready", dispatchDeferReason: "checkout dirty", dispatchAttempts: "3" }),
			{ badge: "ready", headline: "Waiting for the worker to take it", notes: ["Put off by the autopilot 3 times: checkout dirty"] }],
		["a split parent", item({ state: "split" }), { badge: "split", headline: "No parts yet", notes: [] }],
		["shipped", item({ state: "done", shippedAs: "1234567890abcdef" }, { closed: true }), { badge: "done", headline: "Shipped as 1234567", notes: [] }],
		["shipped in another project", item({ state: "done", shippedAs: "ana@6fdecc6" }, { closed: true }), { badge: "done", headline: "Shipped as ana@6fdecc6", notes: [] }],
		["done with nothing to ship", item({ state: "done", shippedAs: "none (research-only, no commits)" }, { closed: true }),
			{ badge: "done", headline: "Completed", notes: ["Shipped: none (research-only, no commits)"] }],
		["a dependency past review, which holds only a ship", item({ state: "ready", assignee: "reviewer" }, { dependencies: [dep("0002", { assignee: "shipper", holds: false })] }),
			{ badge: "ready · reviewer", headline: "Waiting for review", notes: [] }],
		["discarded", item({ state: "done", closedAs: "discarded" }, { closed: true }), { badge: "done · discarded", headline: "Closed as discarded", notes: [] }],
	])("says %s", (_, it, expected) => {
		expect(said(it)).toEqual(expected)
	})

	it("says until when an issue is parked", () => {
		const { badge, headline } = said(item({ state: "ready" }, { parked: true, dispatchAfter: "2099-01-09T12:00:00Z" }))
		expect(badge).toBe("parked")
		expect(headline).toMatch(/^Parked until \S/)
	})
})

describe("issueSteps", () => {
	it("follows an issue from work to ship", () => {
		expect(steps(item({ state: "ready" }))).toEqual(["Work todo: not started", "Review todo: not yet", "Approval todo: yours, after a pass", "Ship todo: not yet"])
		expect(steps(item({ state: "in-progress", assignee: "worker" }))?.[0]).toBe("Work now: in progress")
		expect(steps(item({ state: "ready", assignee: "reviewer", reportInbox: "ib-r1" }, { shipMode: { effective: "ship", source: "project" } })))
			.toEqual(["Work done: done · report ib-r1", "Review now: waiting", "Approval todo: automatic after a pass", "Ship todo: not yet"])
		expect(steps(item({ state: "ready", assignee: "worker", reviewVerdict: "fail" }))?.slice(0, 2)).toEqual(["Work now: to redo", "Review fail: failed"])
		expect(steps(item({ state: "ready", assignee: "human", reviewVerdict: "pass", approvalInbox: "ib-q1" }, { waitsOnTiago: true }))?.[2])
			.toBe("Approval now: waiting on you · question ib-q1")
		expect(steps(item({ state: "ready", assignee: "shipper", reviewVerdict: "pass", approved: "2026-12-09", approvedBy: "agent" }))?.slice(2))
			.toEqual([expect.stringMatching(/^Approval done: by the reviewer, /), "Ship now: next"])
		expect(steps(item({ state: "ready", assignee: "human", reviewVerdict: "pass", shipBlocked: "tests failed" }))?.[3]).toBe("Ship fail: stopped")
		expect(steps(item({ state: "done", reviewVerdict: "pass", shippedAs: "1234567890" }, { closed: true }))?.[3]).toBe("Ship done: shipped")
		expect(steps(item({ state: "done", reviewVerdict: "pass", shippedAs: "none (no commits)" }, { closed: true }))?.[3]).toBe("Ship todo: no commit recorded")
	})

	it("is left out where there is no such road", () => {
		expect(issueSteps(item({ state: "backlog" }))).toBeNull()
		expect(issueSteps(item({ state: "split", branch: "b" }))).toBeNull()
		expect(issueSteps(item({ state: "done", closedAs: "discarded", branch: "b" }, { closed: true }))).toBeNull()
		expect(issueSteps(item({ state: "done" }, { closed: true }))).toBeNull()
	})
})

describe("shipApproval", () => {
	it.each([
		["human", "item", "Yours: this issue asks for it"],
		["ship", "project", "Automatic after a pass, set by the project"],
		["human", "project", "Yours, set by the project"],
		["human", "project-default", "Yours: the project sets no ship mode"],
	] as const)("says who approves a ship in %s mode set by the %s", (effective, source, text) => {
		expect(shipApproval({ effective, source })).toBe(text)
	})
})
