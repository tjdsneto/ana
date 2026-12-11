import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ChangelogContent } from "./Changelog"

describe("ChangelogContent", () => {
	it("shows why there is no changelog when .ana/changelog.md is missing", () => {
		const html = renderToStaticMarkup(<ChangelogContent name="ana" data={{ present: false, weeks: [], problems: [] }} />)
		expect(html).toContain("No changelog yet.")
		expect(html).toContain(".ana/changelog.md")
	})

	it("shows an empty state when the file exists with no valid entries", () => {
		const html = renderToStaticMarkup(<ChangelogContent name="ana" data={{ present: true, weeks: [], problems: [] }} />)
		expect(html).toContain("has no valid entries yet.")
	})

	it("renders weeks newest first, links each entry to its item, and reports malformed lines", () => {
		const html = renderToStaticMarkup(
			<ChangelogContent
				name="my proj"
				data={{
					present: true,
					weeks: [
						{
							week: "2026-W50",
							entries: [{ date: "2026-12-09", text: "Each project now has a changelog view.", itemId: "0069" }],
						},
						{
							week: "2026-W49",
							entries: [{ date: "2026-12-02", text: "Added run cost display.", itemId: "0041" }],
						},
					],
					problems: [{ line: 4, text: "- broken entry", reason: "expected `- **YYYY-MM-DD** — <entry> (NNNN)`" }],
				}}
			/>,
		)

		expect(html.indexOf("2026-W50")).toBeLessThan(html.indexOf("2026-W49"))
		expect(html).toContain("Each project now has a changelog view.")
		expect(html).toContain("2026-12-09")
		expect(html).toContain('href="#/projects/my%20proj/issues/0069"')
		expect(html).toContain('href="#/projects/my%20proj/issues/0041"')
		expect(html).toContain("Skipped 1 malformed line in .ana/changelog.md:")
		expect(html).toContain("line 4")
		expect(html).toContain("- broken entry")
	})
})
