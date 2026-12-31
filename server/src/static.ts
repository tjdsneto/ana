import { createReadStream, existsSync, statSync } from "node:fs"
import type { IncomingMessage, ServerResponse } from "node:http"
import { extname, join, normalize } from "node:path"

const TYPES: Record<string, string> = {
	".html": "text/html; charset=utf-8",
	".js": "text/javascript; charset=utf-8",
	".css": "text/css; charset=utf-8",
	".svg": "image/svg+xml",
	".png": "image/png",
	".ico": "image/x-icon",
	".json": "application/json",
}

// The web app: a file from web/dist, or index.html for any other path (client-side routes).
export function serveStatic(staticDir: string, req: IncomingMessage, res: ServerResponse): void {
	const path = normalize(new URL(req.url ?? "/", "http://localhost").pathname).replace(/^(\.\.[/\\])+/, "")
	let file = join(staticDir, path)
	if (!file.startsWith(staticDir) || !existsSync(file) || statSync(file).isDirectory()) file = join(staticDir, "index.html")
	if (!existsSync(file)) {
		res.writeHead(404).end("web app not built")
		return
	}
	res.writeHead(200, { "content-type": TYPES[extname(file)] ?? "application/octet-stream" })
	createReadStream(file).pipe(res)
}
