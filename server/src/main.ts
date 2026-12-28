import { createReadStream, existsSync, statSync } from "node:fs"
import { createServer } from "node:http"
import { extname, join, normalize } from "node:path"
import pg from "pg"
import { WebSocketServer } from "ws"
import { handle } from "./api.js"
import { assertMainCheckout, loadConfig } from "./config.js"
import { CHANNEL, connect, migrate, notify } from "./db.js"
import { issueFileSnapshot, readRegistry } from "./files.js"
import { ingestOnce } from "./ingest.js"

// The ana server: ingests what the autopilot daemon writes into Postgres, serves the read API and the
// web app, and pushes "changed" over a WebSocket whenever Postgres NOTIFYs on the `ana` channel.
//
// The daemon writes local times without an offset; Postgres reads them in its own time zone (the
// host's), so this process must not set PGTZ.

const INGEST_MS = 2_000
const FULL_SCAN_EVERY = 15 // ingest passes, so every 30 s

const TYPES: Record<string, string> = {
	".html": "text/html; charset=utf-8",
	".js": "text/javascript; charset=utf-8",
	".css": "text/css; charset=utf-8",
	".svg": "image/svg+xml",
	".png": "image/png",
	".ico": "image/x-icon",
	".json": "application/json",
}

async function main(): Promise<void> {
	const config = loadConfig()
	assertMainCheckout(config.anaHome)
	const db = connect(config.databaseUrl)
	const applied = await migrate(db)
	if (applied.length) console.log(`migrated: ${applied.join(", ")}`)

	// The periodic tick and HTTP writes share the log cursor and run rows.
	let pending = Promise.resolve()
	const refresh = (fullScan: boolean): Promise<boolean> => {
		const result = pending.then(() => ingestOnce(db, config.dispatchLog, config.registry, fullScan, config.driftFile, config.validateFile, config.pricingFile))
		pending = result.then(() => undefined, () => undefined)
		return result
	}
	let pass = 0
	let busy = false
	let previousIssues: string | undefined
	const tick = async (): Promise<void> => {
		if (busy) return
		busy = true
		try {
			const nextIssues = JSON.stringify(readRegistry(config.registry).map((project) => [
				project.name, project.path, issueFileSnapshot(project),
			]))
			const changed = await refresh(pass % FULL_SCAN_EVERY === 0)
			if (!changed && previousIssues !== undefined && previousIssues !== nextIssues) {
				await notify(db, "changed")
			}
			previousIssues = nextIssues
		} catch (err) {
			console.error(`ingest: ${(err as Error).message}`)
		} finally {
			pass++
			busy = false
		}
	}
	await tick()
	setInterval(() => void tick(), INGEST_MS)

	const server = createServer((req, res) => {
		void handle(config, db, req, res, refresh).then((handled) => {
			if (handled) return
			// The web app: a file from web/dist, or index.html for any other path (client-side routes).
			const path = normalize(new URL(req.url ?? "/", "http://localhost").pathname).replace(/^(\.\.[/\\])+/, "")
			let file = join(config.staticDir, path)
			if (!file.startsWith(config.staticDir) || !existsSync(file) || statSync(file).isDirectory()) file = join(config.staticDir, "index.html")
			if (!existsSync(file)) {
				res.writeHead(404).end("web app not built")
				return
			}
			res.writeHead(200, { "content-type": TYPES[extname(file)] ?? "application/octet-stream" })
			createReadStream(file).pipe(res)
		})
	})

	const wss = new WebSocketServer({ server, path: "/ws" })
	const listener = new pg.Client({ connectionString: config.databaseUrl })
	await listener.connect()
	listener.on("notification", (msg) => {
		for (const client of wss.clients) if (client.readyState === client.OPEN) client.send(JSON.stringify({ type: msg.payload ?? "changed" }))
	})
	listener.on("error", (err) => {
		console.error(`listen: ${err.message}`)
		process.exit(1) // Compose restarts the service, which listens again
	})
	await listener.query(`LISTEN ${CHANNEL}`)

	server.listen(config.port, () => console.log(`ana server on :${config.port} (log ${config.dispatchLog})`))
}

main().catch((err) => {
	console.error(err)
	process.exit(1)
})
