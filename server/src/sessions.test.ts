import { createServer, type Server } from "node:http"
import { afterEach, describe, expect, it } from "vitest"
import { loadConfig } from "./config.js"
import { readSession, SESSION_ID_RE, toSessionInfo } from "./sessions.js"

const ID = "1c711b17-a723-4aa7-85cc-fc2e349b360d"
const FOUND = {
	found: true,
	session: {
		session_id: ID, agent_type: "claude", title: "Video engine quality eval system", model: "claude-opus-5-5", state: "ended",
		project: "am-videos", last_ping: "2026-12-26T17:45:12.877649+00:00", intent: { id: "tp-49ku", title: "Design an eval loop" },
		socket: "/tmp/cc-socks/9784.sock", pid: 9784,
	},
}

describe("session lookup", () => {
	const servers: Server[] = []
	afterEach(() => {
		for (const server of servers.splice(0)) server.close()
	})

	async function registry(answer: (url: string) => { status?: number; body: string }): Promise<{ url: string; asked: string[] }> {
		const asked: string[] = []
		const server = createServer((req, res) => {
			asked.push(req.url ?? "")
			const { status = 200, body } = answer(req.url ?? "")
			res.writeHead(status, { "content-type": "application/json" }).end(body)
		})
		servers.push(server)
		await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve))
		const address = server.address()
		if (!address || typeof address === "string") throw new Error("Expected a TCP address")
		return { url: `http://127.0.0.1:${address.port}`, asked }
	}

	it("keeps the fields a chip shows and leaves the socket and pid behind", () => {
		expect(toSessionInfo(ID, FOUND)).toEqual({
			id: ID, status: "known", title: "Video engine quality eval system", engine: "claude", model: "claude-opus-5-5", state: "ended",
			project: "am-videos", lastSeen: "2026-12-26T17:45:12.877649+00:00", intent: { id: "tp-49ku", title: "Design an eval loop" },
		})
	})

	it.each([[{ found: false, session: null }], [null], ["nope"], [{ found: true, session: null }]])("reads %j as an unknown session", (payload) => {
		expect(toSessionInfo(ID, payload)).toMatchObject({ id: ID, status: "unknown", title: null, engine: null, intent: null })
	})

	it("drops a state and field types it does not know", () => {
		expect(toSessionInfo(ID, { found: true, session: { state: "odd", title: 3, model: " ", intent: "tp-1" } }))
			.toMatchObject({ status: "known", state: null, title: null, model: null, intent: null })
	})

	it("asks the registry once while an answer is fresh, and again after it", async () => {
		const { url, asked } = await registry(() => ({ body: JSON.stringify(FOUND) }))
		const config = loadConfig({ ANA_AGENT_REGISTRY_URL: url })
		expect(await readSession(config, ID, 0)).toMatchObject({ status: "known", engine: "claude" })
		await readSession(config, ID, 29_000)
		expect(asked).toEqual([`/api/session?id=${ID}`])
		await readSession(config, ID, 31_000)
		expect(asked).toHaveLength(2)
	})

	it.each([[503, "{}"], [200, "not json"]])("reads a registry answering %i %s as unreachable, and asks again sooner", async (status, body) => {
		const { url, asked } = await registry(() => ({ status, body }))
		const config = loadConfig({ ANA_AGENT_REGISTRY_URL: url })
		expect(await readSession(config, ID, 0)).toMatchObject({ id: ID, status: "unreachable" })
		await readSession(config, ID, 6_000)
		expect(asked).toHaveLength(2)
	})

	it("reads a registry that is down as unreachable", async () => {
		const { url } = await registry(() => ({ body: "{}" }))
		servers.splice(0).forEach((server) => server.close())
		expect(await readSession(loadConfig({ ANA_AGENT_REGISTRY_URL: url }), "bc-b0fc5864", 0)).toMatchObject({ status: "unreachable" })
	})

	it("takes uuids and Cursor ids, not paths", () => {
		for (const id of [ID, "bc-b0fc5864-e71d-5671-8e2c-71c989336bbe"]) expect(SESSION_ID_RE.test(id)).toBe(true)
		for (const id of ["", "abc", "../etc/passwd", "a b c d e f", "x".repeat(90)]) expect(SESSION_ID_RE.test(id)).toBe(false)
	})
})
