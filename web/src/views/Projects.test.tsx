import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { ProjectDetail, ProjectRow } from "../api"
import { ProjectView } from "./Project"
import { ProjectsList } from "./Projects"

function baseRow(overrides: Partial<ProjectRow> = {}): ProjectRow {
	return {
		name: "ana",
		path: "/Users/tjdsneto/projects/ana",
		layout: "local",
		appliedVersion: 1,
		appliedAt: "2026-12-09",
		protocolVersion: 1,
		status: "current",
		present: true,
		autopilot: { enabled: true, maxAgents: 1 },
		agents: { total: 3, on: 3, broken: 0 },
		items: { ready: 1 },
		forTiago: 0,
		boundaries: true,
		rulesFile: true,
		layer: {
			slots: [
				{ id: "issues", name: "issues", kind: "dir", present: true, count: 1 },
				{ id: "agents", name: "agents", kind: "dir", present: true, count: 3 },
			],
			extra: [],
		},
		lastRun: null,
		validation: { ok: true, problems: [], error: null, checkedAt: "2026-12-09T18:55:00.000Z" },
		...overrides,
	}
}

function baseDetail(overrides: Partial<ProjectDetail> = {}): ProjectDetail {
	const row = baseRow()
	return {
		...row,
		boundaries: { text: "- Never push.", hasRules: true },
		learnings: null,
		learningsBytes: null,
		mistakes: [],
		mistakesBytes: null,
		lessons: [],
		openItems: [],
		issues: [],
		agentList: [{ name: "worker", description: "Does work", enabled: true, problem: null }],
		recentRuns: [],
		settingsFile: { ok: true, json: { version: 1 } },
		memoryFiles: [],
		memoryOmitted: 0,
		notes: [],
		notesOmitted: 0,
		extraFiles: [],
		...overrides,
	}
}

describe("ProjectsList validation display", () => {
	it("shows a problem count on a project with problems, nothing on a clean one, and a failure badge when unchecked", () => {
		const html = renderToStaticMarkup(
			<ProjectsList
				rows={[
					baseRow({ name: "clean", path: "/p/clean", validation: { ok: true, problems: [], error: null, checkedAt: "2026-12-09T18:55:00.000Z" } }),
					baseRow({
						name: "agent-tools",
						path: "/p/agent-tools",
						validation: {
							ok: false,
							problems: [
								{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" },
								{ area: "boundaries", ref: ".ana/boundaries.md", message: "missing" },
							],
							error: null,
							checkedAt: "2026-12-09T18:55:00.000Z",
						},
					}),
					baseRow({
						name: "broken-check",
						path: "/p/broken-check",
						validation: { ok: false, problems: [], error: "validate exited 2", checkedAt: "2026-12-09T18:55:00.000Z" },
					}),
				]}
			/>,
		)

		expect(html).toContain('href="#/projects/agent-tools/validate"')
		expect(html).toContain("2 problems")
		expect(html).toContain('href="#/projects/broken-check/validate"')
		expect(html).toContain("could not check")

		// Clean project's Problems cell is empty.
		const cleanRow = html.match(/<tr[^>]*>.*?\/p\/clean.*?<\/tr>/)?.[0] ?? ""
		expect(cleanRow).toContain('<td data-label="Problems"></td>')
	})
})

describe("ProjectView validation display", () => {
	it("lists each problem with area, message, check time, and links an issue ref to that issue", () => {
		const html = renderToStaticMarkup(
			<ProjectView
				project={baseDetail({
					name: "agent-tools",
					validation: {
						ok: false,
						problems: [
							{ area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" },
							{ area: "settings", ref: "autopilot.maxAgents", message: "not a non-negative integer" },
						],
						error: null,
						checkedAt: "2026-12-09T18:55:00.000Z",
					},
				})}
			/>,
		)

		expect(html).toContain("Validation problems (2)")
		expect(html).toContain("assignee &#x27;lead&#x27; is not an agent here")
		expect(html).toContain('href="#/projects/agent-tools/issues/0082"')
		expect(html).toContain(">0082</a>")
		expect(html).toContain("autopilot.maxAgents")
		expect(html).toContain("checked ")
	})

	it("shows when validation failed to run instead of claiming no problems", () => {
		const html = renderToStaticMarkup(
			<ProjectView
				section="validate"
				project={baseDetail({
					name: "errored",
					validation: { ok: false, problems: [], error: "validate exited 2: crash", checkedAt: "2026-12-09T18:55:00.000Z" },
				})}
			/>,
		)

		expect(html).toContain("Could not check this project.")
		expect(html).toContain("validate exited 2: crash")
		expect(html).not.toContain("No problems found")
	})

	it("shows no-problems status and check time on the Validation pane for a clean project", () => {
		const html = renderToStaticMarkup(
			<ProjectView
				section="validate"
				project={baseDetail({
					name: "ana",
					validation: { ok: true, problems: [], error: null, checkedAt: "2026-12-09T18:55:00.000Z" },
				})}
			/>,
		)

		expect(html).toContain("No problems found by <code>ana validate</code>.")
		expect(html).toContain("Checked ")
	})
})

describe("ProjectView with an issue open", () => {
	const problem = { area: "issues", ref: "0082", message: "assignee 'lead' is not an agent here" }
	const checked = { checkedAt: "2026-12-09T18:55:00.000Z" }

	it("leaves the project's facts out, and keeps its name and the way back to its issues", () => {
		const html = renderToStaticMarkup(<ProjectView project={baseDetail()} section="issues" focusId="0236" />)
		expect(html).toContain('<a href="#/projects/ana">ana</a>')
		expect(html).toContain('<a href="#/projects/ana/issues">Issues</a>')
		expect(html).not.toContain('class="facts"')
		expect(html).not.toContain("<h1")
		expect(html).not.toContain("crumbs-flag")
		expect(renderToStaticMarkup(<ProjectView project={baseDetail()} section="agents" focusId="worker" />)).toContain('class="facts"')
	})

	it.each([
		["1 validation problem", { ok: false, problems: [problem], error: null, ...checked }],
		["2 validation problems", { ok: false, problems: [problem, problem], error: null, ...checked }],
		["Could not check the project", { ok: false, problems: [], error: "validate exited 2", ...checked }],
	])("links to a failed validation as %s", (label, validation) => {
		const html = renderToStaticMarkup(<ProjectView project={baseDetail({ validation })} section="issues" focusId="0236" />)
		expect(html).toMatch(new RegExp(`<a href="#/projects/ana/validate" class="badge crumbs-flag [^"]+">${label}</a>`))
		expect(html).not.toContain("is not an agent here")
	})
})
