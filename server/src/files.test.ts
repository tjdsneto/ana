import { mkdirSync, mkdtempSync, realpathSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { hasRules, markLooked, parseFrontmatter, readAgents, readProjectDetail, readProjectInfo, readRun, readRunDetail, resolveRunDir, runOutcome } from "./files.js"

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
		writeFileSync(join(p.path, ".ana", "issues", "0002-b.md"), '---\nid: "0002"\nstate: ready\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "closed-0003-c.md"), '---\nid: "0003"\nstate: done\n---\n')
		mkdirSync(join(p.path, ".ana", "issues", "closed"))
		writeFileSync(join(p.path, ".ana", "issues", "closed", "0004-d.md"), '---\nid: "0004"\nstate: done\n---\n')
		writeFileSync(join(p.path, ".ana", "issues", "index.md"), "# index\n")
		const info = readProjectInfo(p)
		expect(info.present).toBe(true)
		expect(info.autopilot).toEqual({ enabled: true, maxAgents: 2 })
		expect(info.agents).toEqual({ total: 2, on: 1, broken: 0 })
		expect(info.items).toEqual({ ready: 2, done: 2 })
		expect(info.boundaries).toBe(false)
		expect(info.rulesFile).toBe(false)
	})

	it("says a project whose folder lost its .ana is not present", () => {
		const info = readProjectInfo({ name: "gone", path: join(tmpdir(), "ana-no-such-project") })
		expect(info.present).toBe(false)
		expect(info.agents.total).toBe(0)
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
	})

	it("tells a rule from the starter's comments and headings", () => {
		expect(hasRules("# Boundaries\n\n<!-- - not yet -->\n")).toBe(false)
		expect(hasRules("# Boundaries\n\n- Never push.\n")).toBe(true)
	})
})
