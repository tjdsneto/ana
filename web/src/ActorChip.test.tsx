import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { SessionChipView } from "./ActorChip"
import { REGISTRY_URL, siblingUrl, type SessionInfo } from "./api"
import { renderProse } from "./lib"

vi.mock("dompurify", () => ({
	default: { sanitize: (html: string) => html },
}))

const ID = "1c711b17-a723-4aa7-85cc-fc2e349b360d"
const nothing: SessionInfo = { id: ID, status: "unknown", title: null, engine: null, model: null, state: null, project: null, lastSeen: null, intent: null }

describe("SessionChipView", () => {
	it("shows what the registry knows", () => {
		const info: SessionInfo = {
			...nothing, status: "known", title: "Video eval system", engine: "claude", model: "claude-opus-5-5", state: "live",
			lastSeen: new Date().toISOString(), intent: { id: "tp-49ku", title: "Design a loop" },
		}
		const html = renderToStaticMarkup(<SessionChipView id={ID} engine="claude" info={info} intent={{ id: "tp-49ku", title: null }} />)
		for (const text of [`/session/${ID}`, ">1c711b17<", "Live", "Video eval system", "claude-opus-5-5 · seen", "Design a loop"]) expect(html).toContain(text)
		// The session has moved on: its intent now says nothing about this issue.
		expect(renderToStaticMarkup(<SessionChipView id={ID} engine="claude" info={info} intent={{ id: "tp-0000", title: null }} />)).not.toContain("While working on")
	})

	it.each([
		[nothing, "Not in the agent registry."],
		[{ ...nothing, status: "unreachable" as const }, "The agent registry did not answer."],
		[null, "…"],
	])("still links the session when there is no record: %j", (info, text) => {
		const html = renderToStaticMarkup(<SessionChipView id={ID} engine="codex" info={info} />)
		expect(html).toContain(`/session/${ID}`)
		expect(html).toContain("codex")
		expect(html).toContain(text)
	})
})

describe("siblingUrl", () => {
	it.each([
		["mac.tail1.ts.net", "https://mac.tail1.ts.net:8444"],
		["ana.home", "https://inbox.home"],
		["127.0.0.1", "http://127.0.0.1:8797"],
		["ana.localhost", "http://127.0.0.1:8797"],
	])("reaches the inbox from %s", (hostname, url) => {
		expect(siblingUrl(hostname, "inbox", 8444, 8797)).toBe(url)
	})
})

describe("renderProse", () => {
	it("links a session named in the text by its short id, and leaves code alone", () => {
		const { html } = renderProse(`filed in session claude:${ID}, under x. Not \`session ${ID}\`.`, 1)
		expect(html).toContain(`in session <a class="mono" href="${REGISTRY_URL}/session/${ID}"`)
		expect(html).toContain(">1c711b17</a>, under x.")
		expect(html).toContain(`<code>session ${ID}</code>`)
	})

	it("moves headings down and numbers them in order", () => {
		const { html, headings } = renderProse("## Why `x`\n\ntext\n\n### More\n\n###### Deep", 1)
		expect(headings).toEqual([{ depth: 2, text: "Why x" }, { depth: 3, text: "More" }, { depth: 6, text: "Deep" }])
		expect(html).toContain('<h3 data-heading="0" tabindex="-1">Why <code>x</code></h3>')
		expect(html).toContain('<h4 data-heading="1"')
		expect(html).toContain('<h6 data-heading="2"')
	})
})
