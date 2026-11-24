import { readFileSync } from "node:fs"
import { join, resolve } from "node:path"

export interface Config {
	databaseUrl: string
	port: number
	anaHome: string
	registry: string
	state: string
	autopilotConfig: string
	dispatchLog: string
	staticDir: string
}

// Every path is a host path. In Compose the projects tree is mounted read-only at the same path.
export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
	const anaHome = resolve(env.ANA_HOME ?? process.cwd())
	const autopilotConfig = join(anaHome, "autopilot", "config.json")
	let dispatchLog = join(anaHome, "autopilot", "state", "dispatch.jsonl")
	try {
		const named = (JSON.parse(readFileSync(autopilotConfig, "utf8")) as { dispatchLog?: string }).dispatchLog
		if (named) dispatchLog = resolve(join(anaHome, "autopilot"), named)
	} catch {
		// no config yet: the default path
	}
	return {
		databaseUrl: env.DATABASE_URL ?? "postgres://localhost:5433/ana",
		port: Number(env.PORT ?? 8796),
		anaHome,
		registry: join(anaHome, "agent-layer", "registry.json"),
		state: join(anaHome, "autopilot", "state", "state.json"),
		autopilotConfig,
		dispatchLog,
		staticDir: env.STATIC_DIR ?? resolve(import.meta.dirname, "..", "..", "web", "dist"),
	}
}
