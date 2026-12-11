import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { TemplatesResponse } from "../api"
import { TemplatesView } from "./Agents"

describe("TemplatesView", () => {
	it("renders each template, every drift state, templateDiff for behind copies, and untracked agents", () => {
		const data: TemplatesResponse = {
			checkedAt: "2026-12-10T03:00:00.000Z",
			projectErrors: [],
			templates: [
				{
					name: "worker",
					description: "Takes one ready item and ships it to review",
					meta: { name: "worker" },
					body: "You are the worker for $project.\n",
					text: "---\nname: worker\n---\n\nYou are the worker for $project.\n",
					sha256: "abcdef1234567890",
					missing: false,
					copies: [
						{
							project: "alpha",
							agent: "worker",
							copied: "2026-12-01",
							sha256: "111",
							original: "commit 1234567890 (2026-12-01)",
							state: "behind",
							templateChanged: true,
							localChanged: false,
							templateDiff: "--- template worker (original)\n+++ template worker (current)\n@@ -1,1 +1,2 @@\n+New step\n",
							localDiff: null,
							error: null,
							checkedAt: "2026-12-10T03:00:00.000Z",
						},
						{
							project: "beta",
							agent: "worker",
							copied: "2026-12-01",
							sha256: "111",
							original: "commit 1234567890 (2026-12-01)",
							state: "both",
							templateChanged: true,
							localChanged: true,
							templateDiff: "--- template worker (original)\n+++ template worker (current)\n@@ -1,1 +1,2 @@\n+New step\n",
							localDiff: "--- template worker (original)\n+++ worker (project copy)\n@@ -1,1 +1,2 @@\n+Custom rule\n",
							error: null,
							checkedAt: "2026-12-10T03:00:00.000Z",
						},
						{
							project: "gamma",
							agent: "worker",
							copied: "2026-12-09",
							sha256: "abcdef1234567890",
							original: "the current template",
							state: "local",
							templateChanged: false,
							localChanged: true,
							templateDiff: null,
							localDiff: "+Edited\n",
							error: null,
							checkedAt: "2026-12-10T03:00:00.000Z",
						},
						{
							project: "delta",
							agent: "worker",
							copied: "2026-12-09",
							sha256: "abcdef1234567890",
							original: "the current template",
							state: "current",
							templateChanged: false,
							localChanged: false,
							templateDiff: null,
							localDiff: null,
							error: null,
							checkedAt: "2026-12-10T03:00:00.000Z",
						},
						{
							project: "epsilon",
							agent: "worker",
							copied: "2026-11-20",
							sha256: "000",
							original: null,
							state: "unknown",
							templateChanged: false,
							localChanged: false,
							templateDiff: null,
							localDiff: null,
							error: "no version of template 'worker' has the sha256",
							checkedAt: "2026-12-10T03:00:00.000Z",
						},
					],
				},
				{
					name: "reviewer",
					description: "Reviews items",
					meta: { name: "reviewer" },
					body: "Review $project.\n",
					text: "---\nname: reviewer\n---\n\nReview $project.\n",
					sha256: "999988887777",
					missing: false,
					copies: [],
				},
			],
			untracked: [{ project: "am-videos", agent: "worker", reason: "no template.json (origin not recorded)" }],
		}

		const html = renderToStaticMarkup(<TemplatesView data={data} />)
		expect(html).toContain("worker")
		expect(html).toContain("reviewer")
		expect(html).toContain("You are the worker for $project.")
		expect(html).toContain("Behind")
		expect(html).toContain("Behind + local")
		expect(html).toContain("Changed locally")
		expect(html).toContain("Current")
		expect(html).toContain("Unknown")
		expect(html).toContain("+New step")
		expect(html).toContain("+Custom rule")
		expect(html).toContain("no version of template")
		expect(html).toContain("No project uses this template yet.")
		expect(html).toContain("am-videos / worker")
	})
})
