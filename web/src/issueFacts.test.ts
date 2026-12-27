import { describe, expect, it } from "vitest"
import { bodyWithoutTitle, dependencyReasons, intentTitle, parseActor, splitSummary } from "./issueFacts"

const SESSION = "1c711b17-a723-4aa7-85cc-fc2e349b360d"

describe("dependencyReasons", () => {
	const read = (text: string | undefined, ids: string[]) => {
		const { byId, rest } = dependencyReasons(text, ids)
		return { ...Object.fromEntries(byId), ...(rest ? { rest } : {}) }
	}

	it("reads the documented form and the free one", () => {
		expect(read("0012: needs its parser; 0015: edits the same table", ["0012", "0015"]))
			.toEqual({ "0012": "needs its parser", "0015": "edits the same table" })
		expect(read("0634 measures the pilot graders; 0625 adds the motion measures", ["0634", "0625"]))
			.toEqual({ "0634": "measures the pilot graders", "0625": "adds the motion measures" })
	})

	it("keeps a semicolon inside a reason with its dependency", () => {
		expect(read("0136 rewrites the same lines; this item builds on its text; 0140: later", ["0136", "0140"]))
			.toEqual({ "0136": "rewrites the same lines; this item builds on its text", "0140": "later" })
	})

	it("keeps the id where the sentence needs it", () => {
		expect(read("0634's keep retires graphics", ["0634"])).toEqual({ "0634": "0634's keep retires graphics" })
		expect(read("0634 and 0635 touch the same file", ["0634", "0635"])).toEqual({ "0634": "0634 and 0635 touch the same file" })
	})

	it("keeps text that names no dependency of the issue", () => {
		expect(read("both go in through the same intake", ["0663", "0664"])).toEqual({ rest: "both go in through the same intake" })
		expect(read("blocks 0581, which waits on this", [])).toEqual({ rest: "blocks 0581, which waits on this" })
		expect(read("0999 is not listed; nor is this; 0012: is", ["0012"])).toEqual({ "0012": "is", rest: "0999 is not listed; nor is this" })
	})

	it("gives the whole text to the only dependency", () => {
		expect(read("the seed goes in through 0663's intake", ["0663"])).toEqual({ "0663": "the seed goes in through 0663's intake" })
	})

	it("reads nothing from an empty value or a bare id", () => {
		expect(read(undefined, ["0012"])).toEqual({})
		expect(read(" ; 0012: ;", ["0012"])).toEqual({})
	})
})

describe("parseActor", () => {
	it.each([
		[`claude:${SESSION}`, { kind: "session", id: SESSION, engine: "claude" }],
		[SESSION, { kind: "session", id: SESSION, engine: null }],
		["cursor:bc-b0fc5864-e71d-5671-8e2c-71c989336bbe", { kind: "session", id: "bc-b0fc5864-e71d-5671-8e2c-71c989336bbe", engine: "cursor" }],
		["run:20261216-091808-security-finder", { kind: "run", name: "20261216-091808-security-finder", agent: "security-finder", started: "2026-12-16T09:18:08" }],
		["20261209-100000-worker", { kind: "run", name: "20261209-100000-worker", agent: "worker", started: "2026-12-09T10:00:00" }],
		["run:odd", { kind: "text", text: "run:odd" }],
		["Tiago, by hand", { kind: "text", text: "Tiago, by hand" }],
		["  ", null],
		[undefined, null],
	])("reads %j", (value, actor) => {
		expect(parseActor(value)).toEqual(actor)
	})
})

describe("intentTitle", () => {
	const body = `**Found via:** filed in session claude:${SESSION}, under the intent "Design a "loop" for videos" (tp-49ku). Decided: x.`

	it("finds the title of that intent in the Found via line", () => {
		expect(intentTitle(body, "tp-49ku")).toBe('Design a "loop" for videos')
		expect(intentTitle(body, "tp-0000")).toBeNull()
		expect(intentTitle(body, undefined)).toBeNull()
	})
})

describe("bodyWithoutTitle", () => {
	it("drops a first heading that repeats the title", () => {
		expect(bodyWithoutTitle("\n# 0636 — Evals: `mix` kept\n\n**Summary:** x\n", "0636", "Evals: mix kept")).toBe("**Summary:** x\n")
		expect(bodyWithoutTitle("# Evals\n", "0636", "Evals")).toBe("")
	})

	it("keeps a heading that says something else", () => {
		for (const body of ["# 0636 — Older name\n\nText", "## Why\n\nText", "Text\n\n# 0636 — Evals"]) {
			expect(bodyWithoutTitle(body, "0636", "Evals")).toBe(body)
		}
	})
})

describe("splitSummary", () => {
	it.each([
		["**Summary:** one\ntwo\n\n**Found via:** x", "one\ntwo", "**Found via:** x"],
		["**Summary:** one\n**Severity:** high", "one", "**Severity:** high"],
		["**Summary:** one\n## Why\n\nx", "one", "## Why\n\nx"],
		["## Why\n\nx\n\n**Summary:** last", "last", "## Why\n\nx\n"],
		["**Summary:** only", "only", ""],
		["**Summary:** two things:\n\n- one\n  more\n\n- two\n\nThen text.", "two things:\n\n- one\n  more\n\n- two", "Then text."],
		["**Summary:** two:\n\n1. one\n2. two\n\n## Why", "two:\n\n1. one\n2. two", "## Why"],
		["**Summary:** see:\n\n**Severity:** high\n\n- x", "see:", "**Severity:** high\n\n- x"],
	])("takes the paragraph out of %j", (body, summary, rest) => {
		expect(splitSummary(body)).toEqual({ summary, rest })
	})

	it("leaves a body with no summary, or an empty one, as it is", () => {
		for (const body of ["## Why\n\nx", "**Summary:**\n\n## Why", "The **Summary:** is a field"]) {
			expect(splitSummary(body)).toEqual({ summary: null, rest: body })
		}
	})
})
