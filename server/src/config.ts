import { existsSync, readFileSync, statSync } from "node:fs"
import { dirname, join, resolve } from "node:path"

export interface Config {
	databaseUrl: string
	port: number
	helperUrl: string
	// The host helper's per-install token, read on every lever call. Only the path is configured.
	helperSecretFile: string
	webOrigin?: string
	// The agent registry's daemon (agent-tools), asked about the sessions an issue names. Read only.
	agentRegistryUrl: string
	anaHome: string
	registry: string
	templatesDir: string
	state: string
	autopilotConfig: string
	pricingFile: string
	dispatchLog: string
	driftFile: string
	validateFile: string
	staticDir: string
}

// Every path is a host path. In Compose the projects tree is mounted read-only at the same path.
export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
	const anaHome = resolve(env.ANA_HOME ?? process.cwd())
	const autopilotConfig = join(anaHome, "autopilot", "config.json")
	let pricingFile = join(anaHome, "autopilot", "pricing.json")
	let dispatchLog = join(anaHome, "autopilot", "state", "dispatch.jsonl")
	let driftFile = join(anaHome, "autopilot", "state", "drift.json")
	let validateFile = join(anaHome, "autopilot", "state", "validate.json")
	try {
		const named = JSON.parse(readFileSync(autopilotConfig, "utf8")) as {
			pricingFile?: string
			dispatchLog?: string
			driftFile?: string
			validateFile?: string
		}
		if (named.pricingFile) pricingFile = resolve(join(anaHome, "autopilot"), named.pricingFile)
		if (named.dispatchLog) dispatchLog = resolve(join(anaHome, "autopilot"), named.dispatchLog)
		if (named.driftFile) driftFile = resolve(join(anaHome, "autopilot"), named.driftFile)
		else if (named.dispatchLog) driftFile = join(dirname(dispatchLog), "drift.json")
		if (named.validateFile) validateFile = resolve(join(anaHome, "autopilot"), named.validateFile)
		else if (named.dispatchLog) validateFile = join(dirname(dispatchLog), "validate.json")
	} catch {
		// no config yet: the default path
	}
	return {
		databaseUrl: env.DATABASE_URL ?? "postgres://localhost:5433/ana",
		port: Number(env.PORT ?? 8796),
		helperUrl: env.ANA_HELPER_URL ?? "http://127.0.0.1:8802",
		helperSecretFile: env.ANA_HELPER_SECRET_FILE ?? join(anaHome, "autopilot", "state", "helper-secret"),
		webOrigin: env.ANA_WEB_ORIGIN,
		agentRegistryUrl: env.ANA_AGENT_REGISTRY_URL ?? "http://127.0.0.1:8765",
		anaHome,
		registry: join(anaHome, "agent-layer", "registry.json"),
		templatesDir: join(anaHome, "agent-layer", "templates", "agents"),
		state: join(anaHome, "autopilot", "state", "state.json"),
		autopilotConfig,
		pricingFile,
		dispatchLog,
		driftFile,
		validateFile,
		staticDir: env.STATIC_DIR ?? resolve(import.meta.dirname, "..", "..", "web", "dist"),
	}
}

/** Refuse to start the server against a git worktree (`.git` is a file rather than a directory). */
export function assertMainCheckout(anaHome: string): void {
	const gitPath = join(anaHome, ".git")
	if (existsSync(gitPath) && !statSync(gitPath).isDirectory()) {
		throw new Error(`refusing to start ana server from a worktree (${anaHome}); run from the main checkout (/Users/tjdsneto/projects/ana)`)
	}
}
