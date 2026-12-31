import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { createServer, type Server } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { afterEach, describe, expect, it } from "vitest"
import { serveStatic } from "./static.js"

const web = fileURLToPath(new URL("../../web/", import.meta.url))
const page = readFileSync(join(web, "index.html"), "utf8")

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

function iconLink(rel: string): string {
	const tag = (page.match(/<link\b[^>]*>/g) ?? []).find((link) => link.includes(`rel="${rel}"`))
	const href = tag?.match(/\bhref="([^"]+)"/)?.[1]
	if (!href) throw new Error(`web/index.html has no <link rel="${rel}">`)
	return href
}

afterEach(async () => {
	for (const server of open.splice(0)) {
		const closed = new Promise((resolve) => server.close(resolve))
		server.closeAllConnections() // fetch keeps its connection open, and close() waits for it
		await closed
	}
	for (const dir of temps.splice(0)) rmSync(dir, { recursive: true, force: true })
})

// Vite copies web/public to the root of web/dist as it is, so it stands in for the build here.
describe("the icons web/index.html declares", () => {
	it("serves the apple-touch-icon as an opaque square PNG of 180 px or more", async () => {
		const href = iconLink("apple-touch-icon")
		expect(href).toBe("/apple-touch-icon.png")
		const res = await fetch((await serve(join(web, "public"))) + href)
		expect(res.status).toBe(200)
		expect(res.headers.get("content-type")).toBe("image/png")
		const png = Buffer.from(await res.arrayBuffer())
		expect(png.subarray(1, 4).toString("latin1")).toBe("PNG")
		const width = png.readUInt32BE(16)
		expect(width).toBeGreaterThanOrEqual(180)
		expect(png.readUInt32BE(20)).toBe(width)
		// PNG colour types: 2 is RGB and 3 is a palette, both without an alpha channel. A palette can
		// still carry transparency in a tRNS chunk.
		expect([2, 3]).toContain(png[25])
		expect(png.includes("tRNS")).toBe(false)
	})

	it("serves the tab icon as an image", async () => {
		const res = await fetch((await serve(join(web, "public"))) + iconLink("icon"))
		expect(res.status).toBe(200)
		expect(res.headers.get("content-type")).toMatch(/^image\//)
	})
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
