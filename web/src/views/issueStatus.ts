import type { IssueDetail, IssueDetailDependency } from "../api"
import { clock } from "../lib"
import { stateBadge, stateLabel } from "./Issues"

// What the issue page says first: whose turn it is and why, and how far the work is through review and ship.

// A sentence in parts, so an id in it can be a link: an issue of this project, an inbox entry, or a commit.
export type Part = string | { issue: string } | { inbox: string } | { commit: string }

export interface IssueStatus {
	badge: { tone: string; label: string }
	headline: Part[]
	notes: Part[][]
}

export type StepTone = "done" | "now" | "fail" | "todo"

export interface Step {
	label: string
	tone: StepTone
	detail: Part[]
	// Why the step reads as it does, when the words cannot say it all.
	hint?: string
}

export const partsText = (parts: Part[]): string =>
	parts.map((p) => (typeof p === "string" ? p : "issue" in p ? p.issue : "inbox" in p ? p.inbox : p.commit.slice(0, 7))).join("")

const sentence = (text: string): string => text[0]!.toUpperCase() + text.slice(1)

const the = (agent: string): string => (agent === "human" ? "you" : agent === "interactive-session" ? "a session" : `the ${agent}`)

// How far a dependency that holds this issue is, said of the dependency.
function whereItStands(dep: IssueDetailDependency): string {
	if (dep.state === "ready") {
		if (dep.assignee === "human") return "waiting on you"
		if (dep.assignee === "reviewer") return "waiting for review"
		if (dep.assignee === "shipper") return "waiting to ship"
		return `ready for ${the(dep.assignee || "worker")}`
	}
	if (dep.state === "in-progress") return "in progress"
	if (dep.state === "backlog") return "still in the backlog"
	if (dep.state === "split") return "split into parts"
	return "not done"
}

function heldBy(item: IssueDetail): Part[] {
	const open = item.dependencies.filter((d) => !d.complete)
	const only = open.length === 1 ? open[0] : undefined
	if (only) {
		const how = only.status === "missing" ? "has no file" : only.status !== "open" ? `closed as ${only.status} and will not ship` : `is ${whereItStands(only)}`
		return [{ issue: only.id }, `, which ${how}`]
	}
	return open.flatMap((d, i): Part[] => {
		const how = d.status === "missing" ? "no file" : d.status !== "open" ? `closed as ${d.status}, will not ship` : whereItStands(d)
		return [i > 0 ? ", " : "", { issue: d.id }, ` (${how})`]
	})
}

// `blockedBy` is `inbox <entry> — <question>`, or a few words. The entry is the button's; the question is the news.
function blockedByLine(item: IssueDetail): { inbox: string | null; text: string | null } {
	const line = item.meta.blockedBy?.trim()
	if (!line) return { inbox: null, text: null }
	const entry = line.match(/^inbox\s+([A-Za-z]{2}-[A-Za-z0-9]+)\s*(?:[—–:-]\s*([\s\S]*))?$/)
	return entry ? { inbox: entry[1]!, text: entry[2]?.trim() || null } : { inbox: null, text: line }
}

function waitingOnYou(item: IssueDetail): Pick<IssueStatus, "headline" | "notes"> {
	const { shipBlocked, reviewVerdict, approved, handedBy } = item.meta
	const question = blockedByLine(item).text
	const shipStopped = shipBlocked ? `Ship stopped: ${shipBlocked}` : null
	const failed = reviewVerdict === "fail" ? "The last review failed." : null
	const passed = reviewVerdict === "pass" && !approved ? "Passed review. Ship it?" : null
	const headline = question ?? shipStopped ?? failed ?? passed ?? (item.inbox ? "A question waits for your answer." : "Waiting on you.")
	const notes: Part[][] = []
	for (const other of [shipStopped, failed, passed && "Passed review, not approved yet."]) {
		if (other && other !== headline && !(headline === passed && other.startsWith("Passed"))) notes.push([other])
	}
	if (item.blocked) notes.push(["It also waits for ", ...heldBy(item)])
	if (handedBy && handedBy !== "human") notes.push([`${item.inbox ? "Asked" : "Handed over"} by ${the(handedBy)}`])
	return { headline: [headline], notes }
}

// Closed first, then what stops the item, then whose turn it is.
export function issueStatus(item: IssueDetail): IssueStatus {
	const { meta } = item
	const state = meta.state ?? ""
	const who = meta.assignee || "worker"
	const own = { tone: stateBadge(meta), label: stateLabel(meta) }

	if (item.closed || state === "done") {
		const closedAs = meta.closedAs?.trim() || "completed"
		const badge = state === "done" ? own : { tone: "badge-muted", label: "closed" }
		if (closedAs !== "completed") return { badge, headline: [`Closed as ${closedAs}`], notes: [] }
		return { badge, headline: meta.shippedAs ? ["Shipped as ", { commit: meta.shippedAs }] : ["Completed"], notes: [] }
	}

	let badge = own
	let headline: Part[]
	const notes: Part[][] = []
	const line = blockedByLine(item)
	const waitsOn: Part[] | null = line.inbox
		? ["Waits on ", { inbox: line.inbox }, line.text ? `: ${line.text}` : ""]
		: line.text ? [`Waits on: ${line.text}`] : null
	if (waitsOn && !item.waitsOnTiago) notes.push(waitsOn)

	if (state === "split") {
		const done = item.children.filter((c) => c.closed).length
		headline = [item.children.length === 0 ? "No parts yet" : `${done} of ${item.children.length} parts done`]
	} else if (item.waitsOnTiago) {
		const mine = waitingOnYou(item)
		headline = mine.headline
		notes.push(...mine.notes)
	} else if (meta.shipBlocked) {
		badge = { tone: "badge-lost", label: "ship stopped" }
		headline = [`Ship stopped: ${meta.shipBlocked}`]
	} else if (item.blocked) {
		badge = { tone: "badge-lost", label: "held" }
		headline = ["Waits for ", ...heldBy(item)]
		notes.push([state === "ready" ? `Then ${the(who)} can take it` : state === "backlog" ? "Still in the backlog, not queued" : sentence(stateLabel(meta))])
	} else if (item.parked && item.dispatchAfter) {
		badge = { tone: "badge-muted", label: "parked" }
		headline = [`Parked until ${clock(item.dispatchAfter)}`]
		notes.push([`Then ${the(who)} can take it`])
	} else if (state === "backlog") {
		headline = [item.oddAssignee ? "Assigned to you, but not queued" : "Not queued: no agent takes it until it is marked ready"]
		if (meta.assignee && !item.oddAssignee) notes.push([`Meant for ${the(meta.assignee)}`])
	} else if (state === "in-progress") {
		headline = [`${sentence(the(who))} ${who === "human" ? "are" : "is"} on it`]
	} else if (state === "ready") {
		headline = [who === "reviewer" ? "Waiting for review" : who === "shipper" ? "Approved, waiting to ship" : who === "human" ? "Waiting on you" : `Waiting for ${the(who)} to take it`]
		if (who !== "reviewer" && meta.reviewVerdict === "fail") notes.push(["The last review failed."])
	} else {
		headline = [state ? `State: ${state}` : "No state set"]
	}

	if (meta.dispatchDeferReason) {
		const times = Number(meta.dispatchAttempts)
		notes.push([`Put off by the autopilot${times > 0 ? ` ${times === 1 ? "once" : `${times} times`}` : ""}: ${meta.dispatchDeferReason}`])
	}
	if (item.waitsOnTiago && meta.humanReason) notes.push([`Yours because: ${meta.humanReason}`])
	if (Number(meta.handoffs) >= 4) notes.push([`Changed hands ${meta.handoffs} times`])
	return { badge, headline, notes }
}

export function shortDate(value: string): string {
	const date = new Date(`${value.slice(0, 10)}T00:00`)
	return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString([], { month: "short", day: "numeric", year: date.getFullYear() === new Date().getFullYear() ? undefined : "numeric" })
}

const SHIP_MODE_HINT = {
	item: "This issue asks for your approval, whatever its project says.",
	project: { ship: "This project lets a passing review approve the ship.", human: "This project asks for your approval before a ship." },
	"project-default": "This project sets no ship mode, so a ship needs your approval.",
}

// Work, review, approval, ship. Nothing for an issue that is not on that road: a split parent, one closed
// without shipping, or a backlog issue nobody has started.
export function issueSteps(item: IssueDetail): Step[] | null {
	const { meta } = item
	const { state, assignee, reviewVerdict, approved, approvedBy, shippedAs, shipBlocked, reportInbox, approvalInbox, branch } = meta
	const closed = item.closed || state === "done"
	const begun = Boolean(reviewVerdict || approved || shippedAs || reportInbox || branch)
	if (state === "split" || (closed && (meta.closedAs || "completed") !== "completed")) return null
	if ((closed || state === "backlog") && !begun) return null

	const redo = !closed && reviewVerdict === "fail" && assignee !== "human" && assignee !== "reviewer" && assignee !== "shipper"
	const handedIn = Boolean(reviewVerdict || approved || shippedAs || reportInbox || closed || assignee === "reviewer" || assignee === "shipper")
	const working = state === "in-progress" && assignee !== "reviewer" && assignee !== "shipper"
	const report: Part[] = reportInbox ? [" · report ", { inbox: reportInbox }] : []
	const work: Step = working
		? { label: "Work", tone: "now", detail: ["in progress", ...report] }
		: redo ? { label: "Work", tone: "now", detail: ["to redo", ...report] }
			: handedIn ? { label: "Work", tone: "done", detail: ["done", ...report] }
				: branch ? { label: "Work", tone: "now", detail: ["started"] }
					: { label: "Work", tone: "todo", detail: ["not started"] }

	const review: Step = reviewVerdict === "pass"
		? { label: "Review", tone: "done", detail: ["passed"] }
		: reviewVerdict === "fail" ? { label: "Review", tone: "fail", detail: ["failed"] }
			: reviewVerdict ? { label: "Review", tone: "todo", detail: [reviewVerdict] }
				: assignee === "reviewer" && !closed ? { label: "Review", tone: "now", detail: [state === "in-progress" ? "in progress" : "waiting"] }
					: { label: "Review", tone: "todo", detail: [closed ? "not recorded" : "not yet"] }

	const { effective, source } = item.shipMode
	const by = approvedBy === "human" ? "by you" : approvedBy === "agent" ? "by the reviewer" : approvedBy ? `by ${approvedBy}` : "approver not recorded"
	const asked: Part[] = approvalInbox ? [" · question ", { inbox: approvalInbox }] : []
	const yours = item.waitsOnTiago && reviewVerdict === "pass"
	const approval: Step = approved
		? { label: "Approval", tone: "done", detail: [`${by}, ${shortDate(approved)}`, ...asked] }
		: closed ? { label: "Approval", tone: "todo", detail: ["not recorded", ...asked] }
			: {
				label: "Approval",
				tone: yours ? "now" : "todo",
				detail: [yours ? "waiting on you" : effective === "ship" ? "automatic after a pass" : "yours, after a pass", ...asked],
				hint: source === "project" ? SHIP_MODE_HINT.project[effective] : SHIP_MODE_HINT[source],
			}

	const ship: Step = shippedAs
		? { label: "Ship", tone: "done", detail: closed ? ["shipped"] : [{ commit: shippedAs }] }
		: shipBlocked && !closed ? { label: "Ship", tone: "fail", detail: ["stopped"] }
			: assignee === "shipper" && !closed ? { label: "Ship", tone: "now", detail: [state === "in-progress" ? "in progress" : "next"] }
				: { label: "Ship", tone: "todo", detail: [closed ? "no commit recorded" : "not yet"] }

	return [work, review, approval, ship]
}
