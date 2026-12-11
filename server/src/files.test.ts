import { mkdirSync, mkdtempSync, realpathSync, symlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { hasRules, markLooked, parseChangelog, parseFrontmatter, readAgentDetail, readAgents, readChangelog, readIssueDetail, readIssueIndex, readProjectDetail, readProjectInfo, readRun, readRunDetail, resolveRunDir, runOutcome } from "./files.js"

function project(): { name: string; path: string } {
	const path = mkdtempSync(join(tmpdir(), "ana-files-"))
	mkdirSync(join(path, ".ana", "runs"), { recursive: true })
	mkdirSync(join(path, ".ana", "agents"), { recursive: true })
	return { name: "proj", path }
}

function runDir(p: { path: string }, name: string, files: Record<string, string>): string {
	const dir = join(p.path, ".ana", "runs", name)
	mkdirSync(dir)
	for (const [file, text] of Object.entries(files)) writeFileSync(join(dir, file), text)
	return dir
}

describe("parseFrontmatter", () => {
	it("reads the flat subset ana_items.py writes, quoted or not", () => {
		const { meta, body } = parseFrontmatter('---\nid: "0007"\ntitle: "Quote \\"this\\": and"\nstate: ready\n# a comment\n---\n\nbody\n')
		expect(meta).toEqual({ id: "0007", title: 'Quote "this": and', state: "ready" })
		expect(body).toBe("\nbody\n")
	})

	it("passes text without frontmatter through", () => {
		expect(parseFrontmatter("plain\n")).toEqual({ meta: {}, body: "plain\n" })
	})
})

describe("runOutcome", () => {
	it("matches the daemon's rules", () => {
		expect(runOutcome({}, null, false)).toBe("running")
		expect(runOutcome({ ended: "x" }, null, false)).toBe("lost")
		expect(runOutcome({}, "1", true)).toBe("failed")
		expect(runOutcome({}, "0", false)).toBe("failed")
		expect(runOutcome({}, "0", true)).toBe("finished")
		expect(runOutcome({ trigger: "question from Tiago" }, "0", false)).toBe("finished")
	})
})

describe("readRun", () => {
	it("reads a run folder and refuses names that could leave .ana/runs", () => {
		const p = project()
		runDir(p, "20261124-100006-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", sessionId: "s1", ended: "2026-11-24T10:10:57" }),
			exit_code: "0\n",
			"report.md": "# Report\n",
			"output.json": JSON.stringify({ result: "Plan written." }),
			"stderr.log": Array.from({ length: 60 }, (_, i) => `line ${i}`).join("\n"),
		})
		const run = readRun(p, "20261124-100006-project-manager")
		expect(run).toMatchObject({ agent: "project-manager", exitCode: "0", outcome: "finished" })
		expect(run?.meta.usage).toBeNull()
		runDir(p, "20261124-102526-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", trigger: "question from Tiago" }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "0103", total_cost_usd: 0.11, num_turns: 1, usage: { output_tokens: 80, cache_read_input_tokens: 250000 } }),
		})
		const asked = readRun(p, "20261124-102526-project-manager")
		expect(asked?.outcome).toBe("finished")
		expect(asked?.meta.usage).toMatchObject({ costUsd: 0.11, outputTokens: 80, cacheReadTokens: 250000, turns: 1 })
		// A question that resumed a session costs the difference from the run it resumed.
		writeFileSync(join(p.path, ".ana", "runs", "20261124-100006-project-manager", "output.json"), JSON.stringify({ result: "Plan written.", total_cost_usd: 4.52, usage: {} }))
		runDir(p, "20261124-103000-project-manager", {
			"meta.json": JSON.stringify({ agent: "project-manager", trigger: "question from Tiago", resumedFrom: "20261124-100006-project-manager", usage: { costUsd: 4.63 } }),
			exit_code: "0\n",
			"output.json": JSON.stringify({ result: "ok", total_cost_usd: 4.63, usage: {} }),
		})
		expect(readRun(p, "20261124-103000-project-manager")?.meta.usage).toMatchObject({ costUsd: 0.11, sessionCostUsd: 4.63 })
		const detail = readRunDetail(p, "20261124-100006-project-manager")
		expect(detail?.result).toBe("Plan written.")
		expect(detail?.stderrTail?.split("\n")).toHaveLength(40)
		for (const bad of ["../../etc", "20261124-100006-../x", "x", ""]) expect(readRun(p, bad)).toBeNull()
		expect(readRun(p, "20261124-100006-project-manager")?.lookedAt).toBeNull()
		const stamp = markLooked(join(p.path, ".ana", "runs", "20261124-100006-project-manager"))
		expect(readRun(p, "20261124-100006-project-manager")?.lookedAt).toBe(stamp)
		expect(resolveRunDir([p], join(p.path, ".ana", "runs", "20261124-100006-project-manager"))).toBe(
			realpathSync(join(p.path, ".ana", "runs", "20261124-100006-project-manager")),
		)
		expect(resolveRunDir([p], join(p.path, ".ana"))).toBeNull()
	})
})

describe("readAgents", () => {
	it("reads each agent's frontmatter and flags a broken one", () => {
		const p = project()
		const agent = (name: string, text: string): void => {
			mkdirSync(join(p.path, ".ana", "agents", name), { recursive: true })
			writeFileSync(join(p.path, ".ana", "agents", name, "agent.md"), text)
		}
		agent("project-manager", '---\nname: project-manager\ndescription: Plans\ntriggerSchedule: "0 20 * * 0"\n---\nprompt\n')
		agent("worker", "---\nname: worker\nenabled: false\n---\n\n")
		mkdirSync(join(p.path, ".ana", "agents", "notes-only"))
		writeFileSync(join(p.path, ".ana", "agents", "legacy.md"), "---\nname: legacy\n---\nold\n")
		mkdirSync(join(p.path, ".ana", "agents", "mid"))
		writeFileSync(join(p.path, ".ana", "agents", "mid", "mid.md"), "---\nname: mid\n---\nx\n")
		const [legacy, mid, pm, worker, ...rest] = readAgents(p)
		expect(rest).toEqual([])
		expect(legacy).toMatchObject({ name: "legacy", problem: "move it to .ana/agents/legacy/agent.md" })
		expect(mid).toMatchObject({ name: "mid", problem: "rename it to agent.md" })
		expect(pm).toMatchObject({ name: "project-manager", description: "Plans", schedule: "0 20 * * 0", enabled: true, problem: null })
		expect(worker).toMatchObject({ name: "worker", enabled: false, problem: "empty prompt" })
	})

	it("reads an agent's routing: assigned items, unassigned ones, or the older trigger", () => {
		const p = project()
		for (const [name, meta] of [["worker", "triggerAssigned: true\ntakesUnassigned: true"], ["reviewer", "triggerAssigned: true"], ["old", "triggerState: review"], ["gated", "triggerSchedule: \"0 9 * * 1\"\nrequiresState: ready"]]) {
			mkdirSync(join(p.path, ".ana", "agents", name!), { recursive: true })
			writeFileSync(join(p.path, ".ana", "agents", name!, "agent.md"), `---\nname: ${name}\n${meta}\n---\n\ndo it\n`)
		}
		const byName = Object.fromEntries(readAgents(p).map((a) => [a.name, a]))
		expect(byName.worker).toMatchObject({ triggerAssigned: true, takesUnassigned: true, problem: null })
		expect(byName.reviewer).toMatchObject({ triggerAssigned: true, takesUnassigned: false })
		expect(byName.old?.problem).toMatch(/triggerAssigned/)
		expect(byName.gated?.problem).toMatch(/triggerAssigned/)
	})

	it("reads an agent's prompt and the other files in its folder", () => {
		const p = project()
		mkdirSync(join(p.path, ".ana", "agents", "reviewer"), { recursive: true })
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "agent.md"), "---\nname: reviewer\ndescription: Judges\ntriggerAssigned: true\n---\n\nReview the item.\n")
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "notes-0001.md"), "# Notes\n\nLooked at 0001.\n")
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "template.json"), '{"from":"reviewer"}\n')
		mkdirSync(join(p.path, ".ana", "agents", "reviewer", "plans"))
		writeFileSync(join(p.path, ".ana", "agents", "reviewer", "plans", "2026-W48.md"), "# Plan\n")
		const detail = readAgentDetail(p, "reviewer")
		expect(detail).toMatchObject({
			name: "reviewer",
			enabled: true,
			problem: null,
			meta: expect.objectContaining({ description: "Judges", triggerAssigned: "true" }),
		})
		expect(detail?.body).toContain("Review the item.")
		expect(detail?.files.map((f) => f.name)).toEqual(["notes-0001.md", "plans", "plans/2026-W48.md", "template.json"])
		expect(detail?.files.find((f) => f.name === "notes-0001.md")?.text).toContain("Looked at 0001")
		expect(readAgentDetail(p, "missing")).toBeNull()
		expect(readAgentDetail(p, "../x")).toBeNull()
	})
})

describe("readProjectInfo", () => {
	it("counts agents and items by state, and sees the autopilot switch and the rules file", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), JSON.stringify({ version: 1, autopilot: { enabled: true, maxAgents: 2 } }))
		mkdirSync(join(p.path, ".ana", "agents", "worker"))
		writeFileSync(join(p.path, ".ana", "agents", "worker", "agent.md"), "---\nname: worker\n---\ndo it\n")
		mkdirSync(join(p.path, ".ana", "agents", "off"))
		writeFileSync(join(p.path, ".ana", "agents", "off", "agent.md"), "---\nname: off\nenabled: false\n---\nx\n")
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0001-a.md"), '---\nid: "0001"\nstate: ready\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0002-b.md"), '---\nid: "0002"\nstate: ready\nassignee: human\ninbox: ib-1\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed-0003-c.md"), '---\nid: "0003"\nstate: done\n---\n')
		mkdirSync(join(p.path, ".ana", "issues", "closed"))
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0004-d.md"), '---\nid: "0004"\nstate: done\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "index.md"), "# index\n")
		const info = readProjectInfo(p)
		expect(info.present).toBe(true)
		expect(info.autopilot).toEqual({ enabled: true, maxAgents: 2 })
		expect(info.agents).toEqual({ total: 2, on: 1, broken: 0 })
		expect(info.items).toEqual({ ready: 2, done: 2 })
		expect(info.forTiago).toBe(1)
		expect(info.boundaries).toBe(false)
		expect(info.rulesFile).toBe(false)
		const slot = (id: string) => info.layer.slots.find((s) => s.id === id)
		expect(slot("settings")).toMatchObject({ present: true, count: null })
		expect(slot("issues")).toMatchObject({ present: true, count: 2 })
		expect(slot("agents")).toMatchObject({ present: true, count: 2 })
		expect(slot("runs")).toMatchObject({ present: true, count: 0 })
		expect(slot("memory")?.present).toBe(false)
		expect(slot("notes")?.count ?? null).toBe(null)
		expect(info.layer.slots.some((s) => s.id === "todo" || s.id === "done")).toBe(false)
		expect(info.layer.extra).toEqual([])
	})

	it("says a project whose folder lost its .ana is not present", () => {
		const info = readProjectInfo({ name: "gone", path: join(tmpdir(), "ana-no-such-project") })
		expect(info.present).toBe(false)
		expect(info.agents.total).toBe(0)
		expect(info.layer.slots.every((s) => !s.present)).toBe(true)
		expect(info.layer.extra).toEqual([])
	})

	it("lists what .ana holds, and skips a symlink and a name that is not one safe segment", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "app-map.md"), "# Map\n")
		writeFileSync(join(p.path, ".ana", "todo.md"), "# Todo\n")
		writeFileSync(join(p.path, ".ana", "weird name.md"), "nope\n")
		mkdirSync(join(p.path, ".ana", "tmp"))
		writeFileSync(join(p.path, ".ana", "tmp", "scratch.txt"), "x")
		symlinkSync(join(p.path, ".ana", "app-map.md"), join(p.path, ".ana", "linked.md"))
		mkdirSync(join(p.path, ".ana", "settings.json"))
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "settings")).toMatchObject({ present: false })
		expect(info.layer.extra.map((n) => n.name)).toEqual(["app-map.md", "settings.json", "tmp"])
		expect(info.layer.extra.find((n) => n.name === "tmp")).toMatchObject({ kind: "dir", count: 1 })
	})
})

describe("readProjectDetail", () => {
	it("reads boundaries, learnings and mistakes, and lists open items in work order", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "boundaries.md"), "# Boundaries\n\n<!--\n- an example, not a rule\n-->\n")
		writeFileSync(join(p.path, ".ana", "learnings.md"), "# Learnings\n\n- one\n")
		writeFileSync(join(p.path, ".ana", "mistakes.json"), JSON.stringify({ mistakes: [
			{ slug: "a", text: "once", count: 1, last_seen: "2026-11-20" },
			{ slug: "b", text: "often", count: 4, last_seen: "2026-11-01" },
		] }))
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0003-c.md"), '---\nid: "0003"\ntitle: "Third"\nstate: backlog\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0002-b.md"), '---\nid: "0002"\ntitle: "Second"\nstate: ready\npriority: "2"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "0001-a.md"), '---\nid: "0001"\ntitle: "First"\nstate: ready\npriority: "5"\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed-0004-d.md"), '---\nid: "0004"\ntitle: "Done"\nstate: done\n---\n')
		const detail = readProjectDetail(p)
		expect(detail.boundaries).toEqual({ text: expect.stringContaining("# Boundaries"), hasRules: false })
		expect(detail.learnings).toContain("- one")
		expect(detail.mistakes.map((m) => m.slug)).toEqual(["b", "a"])
		expect(detail.openItems.map((i) => i.id)).toEqual(["0002", "0001", "0003"])
		expect(detail.issues.map((i) => i.id)).toEqual(["0002", "0001", "0003", "0004"])
		expect(detail.issues.find((i) => i.id === "0004")).toMatchObject({
			closed: true,
			file: "closed-0004-d.md",
			meta: expect.objectContaining({ title: "Done", state: "done" }),
		})
		expect(detail.settingsFile).toBeNull()
		expect(detail.memoryFiles).toEqual([])
		expect(detail.learningsBytes).toBeGreaterThan(0)
		expect(detail.mistakesBytes).toBeGreaterThan(0)
	})

	it("indexes closed/ and deferred issues, and reads one issue's body", () => {
		const p = project()
		mkdirSync(join(p.path, ".ana", "issues"))
		writeFileSync(join(p.path, ".ana", "issues", "0001-open.md"), '---\nid: "0001"\ntitle: "Open"\nstate: ready\nassignee: worker\nseverity: high\n---\n\n# Body\n\nDo the thing.\n')
		writeFileSync(join(p.path, ".ana", "issues", "deferred-0002-later.md"), '---\nid: "0002"\ntitle: "Later"\nstate: done\nclosedAs: deferred\n---\n\nwait\n')
		mkdirSync(join(p.path, ".ana", "issues", "closed"))
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0003-shipped.md"), '---\nid: "0003"\ntitle: "Shipped"\nstate: done\n---\n\nDone.\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0004-set-aside.md"), '---\nid: "0004"\ntitle: "Set aside"\nstate: done\nclosedAs: deferred\n---\n\nNot now.\n')
		const index = readIssueIndex(p)
		expect(index.map((i) => [i.id, i.closed, i.file])).toEqual([
			["0001", false, "0001-open.md"],
			["0002", true, "deferred-0002-later.md"],
			["0003", true, "closed/0003-shipped.md"],
			["0004", true, "closed/0004-set-aside.md"],
		])
		expect(index[3]?.meta.closedAs).toBe("deferred")
		expect(index[0]?.meta).toMatchObject({ assignee: "worker", severity: "high" })
		const open = readIssueDetail(p, "0001")
		expect(open).toMatchObject({ id: "0001", closed: false, file: "0001-open.md" })
		expect(open?.body).toContain("Do the thing.")
		expect(open?.meta.title).toBe("Open")
		expect(readIssueDetail(p, "0003")).toMatchObject({ id: "0003", closed: true, file: "closed/0003-shipped.md" })
		expect(readIssueDetail(p, "0003")?.body).toContain("Done.")
		expect(readIssueDetail(p, "9999")).toBeNull()
		expect(readIssueDetail(p, "../x")).toBeNull()
		expect(readIssueDetail(p, "1")).toBeNull()
	})

	it("reads settings, memory, notes and any other prose file, and caps a long notes directory", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), '{"version":1,"shipMode":"ship"}')
		mkdirSync(join(p.path, ".ana", "memory"))
		writeFileSync(join(p.path, ".ana", "memory", "b.md"), "bee\n")
		writeFileSync(join(p.path, ".ana", "memory", "MEMORY.md"), "# Index\n")
		writeFileSync(join(p.path, ".ana", "memory", "a.md"), "ay\n")
		writeFileSync(join(p.path, ".ana", "memory", "blob.bin"), "\0")
		mkdirSync(join(p.path, ".ana", "notes"))
		for (let i = 0; i <= 30; i++) writeFileSync(join(p.path, ".ana", "notes", `note-${String(i).padStart(2, "0")}.md`), `n${i}`)
		writeFileSync(join(p.path, ".ana", "app-map.md"), "# Map\n")
		const detail = readProjectDetail(p)
		expect(detail.settingsFile).toEqual({ ok: true, json: { version: 1, shipMode: "ship" } })
		expect(detail.memoryFiles.map((f) => [f.name, f.text, f.bytes > 0])).toEqual([
			["MEMORY.md", "# Index\n", true],
			["a.md", "ay\n", true],
			["b.md", "bee\n", true],
			["blob.bin", null, true],
		])
		expect(detail.memoryOmitted).toBe(0)
		expect(detail.notes).toHaveLength(30)
		expect(detail.notes[0].name).toBe("note-30.md")
		expect(detail.notes.at(-1)?.name).toBe("note-01.md")
		expect(detail.notesOmitted).toBe(1)
		expect(detail.extraFiles).toEqual([{ name: "app-map.md", text: "# Map\n", bytes: expect.any(Number) }])
	})

	it("keeps an unreadable settings file as text", () => {
		const p = project()
		writeFileSync(join(p.path, ".ana", "settings.json"), "{ not json")
		expect(readProjectDetail(p).settingsFile).toEqual({ ok: false, raw: "{ not json" })
	})

	it("tells a rule from the starter's comments and headings", () => {
		expect(hasRules("# Boundaries\n\n<!-- - not yet -->\n")).toBe(false)
		expect(hasRules("# Boundaries\n\n- Never push.\n")).toBe(true)
	})
})

describe("readChangelog", () => {
	it("omits heading-only weeks", () => {
		expect(parseChangelog("## 2026-W50").weeks).toEqual([])
	})

	it("reports blank or multiline summaries and omits weeks with only rejected entries", () => {
		const result = parseChangelog([
			"## 2026-W50",
			"- **2026-12-09** —   (0008)",
			"- **2026-12-09** — First\u2028second. (0009)",
			"- **2026-12-09** — First\u2029second. (0010)",
			"- **2026-12-09** — First\rsecond. (0011)",
			"## 2026-W49",
			"- **2026-12-02** — A valid summary. (0012)",
		].join("\r\n"))
		expect(result.problems.map(({ line }) => line)).toEqual([2, 3, 4, 5])
		expect(result.weeks).toEqual([{
			week: "2026-W49",
			entries: [{ date: "2026-12-02", text: "A valid summary.", itemId: "0012" }],
		}])
	})

	it("keeps every entry of a changelog past the generic 200,000-character read limit", () => {
		const p = project()
		const lines = ["# Changelog", "", "## 2026-W50", ""]
		for (let i = 0; i < 1100; i++) {
			lines.push(`- **2026-12-09** — Entry ${i} ${"padded summary text ".repeat(9)}(${String(i).padStart(4, "0")})`)
		}
		const text = lines.join("\n")
		expect(text.length).toBeGreaterThan(200_000)
		writeFileSync(join(p.path, ".ana", "changelog.md"), text)

		const result = readChangelog(p)
		expect(result.problems).toEqual([])
		expect(result.weeks[0]!.entries).toHaveLength(1100)
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "changelog")).toMatchObject({ present: true, count: 1100 })
	})

	it("returns an empty unpresent result when .ana/changelog.md is missing", () => {
		const p = project()
		expect(readChangelog(p)).toEqual({ present: false, weeks: [], problems: [] })
	})

	it("parses ISO weeks newest first, skips malformed lines, and reports them", () => {
		const p = project()
		writeFileSync(
			join(p.path, ".ana", "changelog.md"),
			[
				"# Changelog",
				"",
				"## 2026-W49",
				"",
				"- **2026-12-03** — Older week entry. (0050)",
				"- bad line without date or id",
				"",
				"## 2026-W50",
				"",
				"- **2026-12-08** — Earlier in W50 (with note). (0067)",
				"- **2026-12-09** — Added the project changelog view. (0069)",
				"- **2026-02-30** — Invalid date skipped. (0072)",
				"stray prose line",
				"",
				"## 2026-12-09",
				"- **2026-12-09** — Under bad heading. (0073)",
			].join("\n"),
		)

		const result = readChangelog(p)
		expect(result.present).toBe(true)
		expect(result.weeks).toEqual([
			{
				week: "2026-W50",
				entries: [
					{ date: "2026-12-09", text: "Added the project changelog view.", itemId: "0069" },
					{ date: "2026-12-08", text: "Earlier in W50 (with note).", itemId: "0067" },
				],
			},
			{
				week: "2026-W49",
				entries: [{ date: "2026-12-03", text: "Older week entry.", itemId: "0050" }],
			},
		])
		expect(result.problems).toEqual([
			{ line: 6, text: "- bad line without date or id", reason: "expected `- **YYYY-MM-DD** — <entry> (NNNN)`" },
			{ line: 12, text: "- **2026-02-30** — Invalid date skipped. (0072)", reason: "invalid calendar date in entry" },
			{ line: 13, text: "stray prose line", reason: "unexpected line outside the changelog format" },
			{ line: 15, text: "## 2026-12-09", reason: "expected an ISO-week heading like ## 2026-W50" },
			{ line: 16, text: "- **2026-12-09** — Under bad heading. (0073)", reason: "entry is outside a valid week heading" },
		])
		expect(parseChangelog("").weeks).toEqual([])
		const info = readProjectInfo(p)
		expect(info.layer.slots.find((s) => s.id === "changelog")).toMatchObject({ present: true, count: 3 })
	})
})
