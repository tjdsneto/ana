import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { createServer, type Server } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import { serveStatic } from "./static.js"

const open: Server[] = []
const temps: string[] = []

async function serve(staticDir: string): Promise<string> {
	const server = createServer((req, res) => serveStatic(staticDir, req, res))
	open.push(server)
	await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve))
	const address = server.address()
	if (!address || typeof address === "string") throw new Error("no port")
	return `http://127.0.0.1:${address.port}`
}

afterEach(async () => {
	for (const server of open.splice(0)) {
		const closed = new Promise((resolve) => server.close(resolve))
		server.closeAllConnections() // fetch keeps its connection open, and close() waits for it
		await closed
	}
	for (const dir of temps.splice(0)) rmSync(dir, { recursive: true, force: true })
})

describe("serveStatic", () => {
	function dist(): string {
		const dir = mkdtempSync(join(tmpdir(), "ana-static-test-"))
		temps.push(dir)
		mkdirSync(join(dir, "assets"))
		writeFileSync(join(dir, "index.html"), "<title>app</title>")
		writeFileSync(join(dir, "assets", "app.js"), "1")
		return dir
	}

	it("answers a client-side route with the page", async () => {
		const res = await fetch(`${await serve(dist())}/runs/12`)
		expect(res.headers.get("content-type")).toBe("text/html; charset=utf-8")
		expect(await res.text()).toBe("<title>app</title>")
	})

	it("answers a built file with its own type", async () => {
		const res = await fetch(`${await serve(dist())}/assets/app.js`)
		expect(res.headers.get("content-type")).toBe("text/javascript; charset=utf-8")
	})
})
