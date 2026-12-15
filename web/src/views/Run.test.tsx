import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import type { RunDetail } from "../api"
import { RunView } from "./Run"

vi.mock("dompurify", () => ({
	default: { sanitize: (html: string) => html },
}))

function makeRun(overrides: Partial<RunDetail> = {}): RunDetail {
	return {
		runDir: "/proj/.ana/runs/20261215-100000-worker",
		project: "ana",
		agent: "worker",
		name: "20261215-100000-worker",
		exitCode: "0",
		outcome: "finished",
		cause: null,
		meta: { sessionId: "session-1", trigger: "manual", started: "2026-12-15T10:00:00", ended: "2026-12-15T10:05:00" },
		prompt: null,
		report: "Worker report.",
		stderrTail: null,
		result: null,
		...overrides,
	}
}

describe("Run cause line", () => {
	it("labels a finished run's checkout note Checkout changed, not Failed (0170)", () => {
		const html = renderToStaticMarkup(<RunView r={makeRun({
			outcome: "finished",
			cause: "Main checkout changed during worker run: a.txt",
		})} />)
		expect(html).toContain("<strong>Checkout changed</strong>")
		expect(html).not.toContain("Failed")
	})

	it("keeps Failed for a failed run and Lost for a lost run", () => {
		const failed = renderToStaticMarkup(<RunView r={makeRun({
			outcome: "failed",
			exitCode: "1",
			cause: "Worker run wrote to the main checkout: a.txt",
		})} />)
		expect(failed).toContain("<strong>Failed</strong>")
		const lost = renderToStaticMarkup(<RunView r={makeRun({
			outcome: "lost",
			exitCode: null,
			cause: "lost (ended with no exit code)",
		})} />)
		expect(lost).toContain("<strong>Lost</strong>")
		expect(lost).not.toContain("<strong>Failed</strong>")
	})
})
