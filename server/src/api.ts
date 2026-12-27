import type { IncomingMessage, ServerResponse } from "node:http"
import { join } from "node:path"
import type { Config } from "./config.js"
import type { Db } from "./db.js"
import { notify } from "./db.js"
import { AGENT_NAME_RE, CHECKOUT_DIRT_CAUSE, CHECKOUT_WRITES_CAUSE, compareIssues, type DriftEntry, type DriftState, type EnrichedIssue, enrichIssues, type IssueLastRun, type IssueLiveRun, isTimestampFuture, ISSUE_ID_RE, ISSUE_LANES, type Outcome, projectIssueLanes, type ProjectValidation, readAgentDetail, readAgents, readChangelog, readIssueDetail, readIssueIndex, readJson, readProjectAgentOrigins, readProjectDetail, readProjectInfo, readRegistry, readRegistryFull, readRun, readRunDetail, readTemplates, renderTemplate, resolveRunDir, RUN_NAME_RE, type RunMeta, type ValidationProblem, watchdogFlags } from "./files.js"

import { ingestOnce } from "./ingest.js"
import { callLever, isLeverAction, leverOriginAllowed, leverPayload } from "./levers.js"
import { readPricing } from "./pricing.js"
import { readSession, SESSION_ID_RE } from "./sessions.js"

interface DaemonState {
	override?: { intensity: string; until: string | null } | null
	agentSchedules?: Record<string, { raw: string; label: string; nextDue: string | null }>
	lastDecision?: Record<string, string>
	running?: {
		project: string
		agent: string
		runDir: string
		started: string
		trigger?: string
		essential?: boolean
		engine?: string | null
		model?: string | null
		items?: string[] | null
		goal?: string | null
	}[]
	failures?: Record<string, { count: number; at: string }>
}

interface ScheduleRule {
	days: string
	from: string
	to: string
	intensity: string
}

interface AutopilotConfig {
	presets?: Record<string, { maxAgents?: number }>
	schedule?: ScheduleRule[]
	defaultIntensity?: string
}

type Json = Record<string, unknown> | unknown[]

const OUTCOMES = new Set(["running", "finished", "failed", "lost"])
const DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const
// `autopilot_core.INTENSITIES`: the levels `ana intensity` accepts, lowest first.
const INTENSITIES = ["off", "low", "medium", "high"] as const

function limitOf(url: URL, fallback: number, max: number): number {
	const n = Number(url.searchParams.get("limit") ?? fallback)
	return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), max) : fallback
}

// Parse `to_char($1::timestamptz, 'YYYY MM DD HH24 MI SS MS ID')` (host-local wall clock in Postgres's TimeZone).
function parseLocalNow(text: string): { wallMs: number; weekday: number; minute: number } {
	const [y = 0, m = 1, d = 1, hh = 0, mm = 0, ss = 0, ms = 0, isoDow = 1] = text.split(" ").map(Number)
	return {
		wallMs: Date.UTC(y, m - 1, d, hh, mm, ss, ms),
		weekday: isoDow - 1,
		minute: hh * 60 + mm,
	}
}

// Matches `autopilot_core.current_intensity`: `until` without an offset is host-local wall time.
function isOverrideActive(override: DaemonState["override"], at: Date, localWallMs: number): boolean {
	if (!override?.intensity) return false
	if (override.until == null) return true
	return isTimestampFuture(override.until, at, localWallMs)
}

async function localNow(db: Db, at: Date): Promise<{ wallMs: number; weekday: number; minute: number }> {
	const row = (
		await db.query<{ local_now: string }>(
			"SELECT to_char($1::timestamptz, 'YYYY MM DD HH24 MI SS MS ID') AS local_now",
			[at],
		)
	).rows[0]!
	return parseLocalNow(row.local_now)
}

function parseDays(spec: string): Set<number> {
	if (spec.trim() === "*") return new Set([0, 1, 2, 3, 4, 5, 6])
	const days = new Set<number>()
	for (const raw of spec.toLowerCase().split(",")) {
		const part = raw.trim()
		const [a = "", b = ""] = part.split("-", 2)
		if (part.includes("-") && !b) return new Set()
		const start = DAY_NAMES.indexOf(a as (typeof DAY_NAMES)[number])
		const end = b ? DAY_NAMES.indexOf(b as (typeof DAY_NAMES)[number]) : start
		if (start === -1 || end === -1) return new Set()
		if (start <= end) {
			for (let d = start; d <= end; d++) days.add(d)
		} else {
			for (let d = start; d < 7; d++) days.add(d)
			for (let d = 0; d <= end; d++) days.add(d)
		}
	}
	return days
}

function parseMinutes(hhmm: string): number | null {
	const m = /^(\d{2}):(\d{2})$/.exec(hhmm)
	return m ? Number(m[1]) * 60 + Number(m[2]) : null
}

// Mirrors `autopilot_core.scheduled_intensity`: first matching rule wins; windows may wrap past midnight.
function scheduledIntensity(cfg: AutopilotConfig, weekday: number, minute: number): { intensity: string; reason: string } {
	for (const rule of cfg.schedule ?? []) {
		const start = parseMinutes(rule.from)
		const end = parseMinutes(rule.to)
		if (start === null || end === null) continue
		const inside = start <= end ? minute >= start && minute < end : minute >= start || minute < end
		const day = start <= end ? weekday : minute >= start ? weekday : (weekday + 6) % 7
		if (inside && parseDays(rule.days).has(day)) {
			return { intensity: rule.intensity, reason: `schedule ${rule.days} ${rule.from}-${rule.to}` }
		}
	}
	return { intensity: cfg.defaultIntensity ?? "off", reason: "schedule default" }
}

// Mirrors `autopilot_core.next_schedule_change`: the level can only change on a minute a rule starts or ends
// at, so only those minutes are checked, in order, for 8 days. `at` is host-local wall time with no offset,
// like an override's `until`, so it is what `ana intensity --until-change` writes.
function nextScheduleChange(cfg: AutopilotConfig, local: { wallMs: number; weekday: number; minute: number }): { at: string; intensity: string } | null {
	const current = scheduledIntensity(cfg, local.weekday, local.minute).intensity
	const marks = [...new Set((cfg.schedule ?? []).flatMap((rule) => [parseMinutes(rule.from), parseMinutes(rule.to)])
		.filter((m): m is number => m !== null))].sort((a, b) => a - b)
	const wall = new Date(local.wallMs)
	const midnight = Date.UTC(wall.getUTCFullYear(), wall.getUTCMonth(), wall.getUTCDate())
	const horizon = local.wallMs + 8 * 24 * 60 * 60_000
	for (let day = 0; day < 10; day++) {
		for (const minute of marks) {
			const ms = midnight + (day * 24 * 60 + minute) * 60_000
			if (ms <= local.wallMs) continue
			if (ms > horizon) return null
			const level = scheduledIntensity(cfg, (local.weekday + day) % 7, minute).intensity
			if (level !== current) return { at: new Date(ms).toISOString().slice(0, 16), intensity: level }
		}
	}
	return null
}

export async function now(config: Config, db: Db, at: Date = new Date()): Promise<Json> {
	const state = readJson<DaemonState>(config.state, {})
	const autopilotCfg = readJson<AutopilotConfig>(config.autopilotConfig, {})
	const presets = autopilotCfg.presets ?? {}
	const last = (await db.query<{ ts: Date; data: { intensity?: string } }>(
		"SELECT ts, data FROM events WHERE event = 'intensity' ORDER BY ts DESC, id DESC LIMIT 1",
	)).rows[0]
	const stats = (await db.query<{ local_now: string; runs_24h: number; cost_24h: number; has_estimated_24h: boolean }>(
		`SELECT
			to_char($1::timestamptz, 'YYYY MM DD HH24 MI SS MS ID') AS local_now,
			COUNT(*)::int AS runs_24h,
			COALESCE(SUM(CASE WHEN jsonb_typeof(usage->'costUsd') = 'number' THEN (usage->>'costUsd')::double precision END), 0) AS cost_24h,
			COALESCE(BOOL_OR(usage->'costEstimated' = 'true'::jsonb), false) AS has_estimated_24h
		FROM runs
		WHERE started <= $1 AND started > $1::timestamptz - interval '1 day'`,
		[at],
	)).rows[0]!
	const local = parseLocalNow(stats.local_now)
	const override = isOverrideActive(state.override, at, local.wallMs)
		? { intensity: state.override!.intensity, until: state.override!.until ?? null }
		: null
	const hasScheduleConfig = autopilotCfg.defaultIntensity !== undefined || (autopilotCfg.schedule?.length ?? 0) > 0
	let intensity: string | null
	let intensityReason: string | null
	if (override) {
		intensity = override.intensity
		intensityReason = override.until ? `manual until ${override.until}` : "manual"
	} else if (hasScheduleConfig) {
		const scheduled = scheduledIntensity(autopilotCfg, local.weekday, local.minute)
		intensity = scheduled.intensity
		intensityReason = scheduled.reason
	} else {
		intensity = last?.data.intensity ?? null
		intensityReason = null
	}
	const running = state.running ?? []
	return {
		intensity,
		intensityReason,
		intensitySince: last?.ts ?? null,
		override,
		scheduleNext: hasScheduleConfig ? nextScheduleChange(autopilotCfg, local) : null,
		// What each level the intensity control offers allows; a level missing from the presets allows none,
		// as in `autopilot_core.max_agents`.
		levelSlots: Object.fromEntries(INTENSITIES.map((level) => [level, presets[level]?.maxAgents ?? 0])),
		slots: intensity ? presets[intensity]?.maxAgents ?? null : null,
		slotsUsed: running.filter((r) => !r.essential).length,
		last24h: { runs: stats.runs_24h, costUsd: stats.cost_24h, costEstimated: stats.has_estimated_24h },
		running: running.map((r) => {
			const read = r.runDir ? readJson<RunMeta | null>(join(r.runDir, "meta.json"), {}) : {}
			const meta: RunMeta = read && typeof read === "object" ? read : {}
			return {
				...r,
				name: r.runDir.split("/").at(-1),
				engine: r.engine ?? meta.engine ?? null,
				model: r.model ?? meta.model ?? null,
				items: r.items ?? meta.items ?? null,
				goal: r.goal ?? meta.goal ?? null,
				watchdog: watchdogFlags(meta),
			}
		}),
		needsLook: await needsLook(db, at, state.failures ?? {}),
	}
}

export interface NeedLookRow {
	// The item ids this run was started for (meta.json `items`); null for a run with no items (schedule, question).
	items: string[] | null
	// Why it failed or was lost, from the latest attempt (files.ts runCause).
	reason: string | null
	// Every run folder folded into this row, so "Looked" can mark them all at once.
	runDirs: string[]
	name: string
	started: string | null
	outcome: "failed" | "lost"
	// How many failed or lost attempts are folded into this row.
	attempts: number
}

export interface NeedLookGroup {
	project: string
	agent: string
	// The agent's failure count from the daemon state (`state.failures`), so a group shows how often it has failed.
	failures: number | null
	rows: NeedLookRow[]
}

// The same window as `ana runs` (`list_runs`): failed or lost, started within the last day, not marked looked.
// No limit, so a failure behind many newer runs still counts. Groups the rows by project and agent, and folds
// retries of one item into a single row ("failed 3 of 3"), so Tiago sees why each failed instead of a trigger line.
export async function needsLook(db: Db, at: Date = new Date(), failures: Record<string, { count: number }> = {}): Promise<NeedLookGroup[]> {
	const rows = (await db.query<{
		run_dir: string
		project: string
		agent: string
		name: string
		started: string | null
		outcome: "failed" | "lost"
		cause: string | null
		items: string[] | null
	}>(
		`SELECT run_dir, project, agent, name, started, outcome, cause, items
		FROM runs WHERE outcome IN ('failed', 'lost') AND looked_at IS NULL AND started <= $1 AND started > $1::timestamptz - interval '1 day'
		ORDER BY started DESC, name DESC`,
		[at],
	)).rows

	const groups: NeedLookGroup[] = []
	const byKey = new Map<string, NeedLookGroup>()
	const byIssue = new Map<string, NeedLookRow>()
	for (const row of rows) {
		const groupKey = `${row.project}\u0000${row.agent}`
		let group = byKey.get(groupKey)
		if (!group) {
			group = { project: row.project, agent: row.agent, failures: failures[`${row.project}/${row.agent}`]?.count ?? null, rows: [] }
			byKey.set(groupKey, group)
			groups.push(group)
		}
		// Keep checkout alerts visible even when a newer attempt at the same item fails for another reason.
		const items = row.items && row.items.length ? row.items : null
		const checkoutAlert = row.cause?.startsWith(CHECKOUT_DIRT_CAUSE) || row.cause?.startsWith(CHECKOUT_WRITES_CAUSE)
		const issueKey = items && !checkoutAlert ? items.join("\u0000") : row.run_dir
		const folded = byIssue.get(`${groupKey}\u0000${issueKey}`)
		if (folded) {
			folded.attempts += 1
			folded.runDirs.push(row.run_dir)
			continue
		}
		const needle: NeedLookRow = {
			items,
			reason: row.cause,
			runDirs: [row.run_dir],
			name: row.name,
			started: row.started,
			outcome: row.outcome,
			attempts: 1,
		}
		byIssue.set(`${groupKey}\u0000${issueKey}`, needle)
		group.rows.push(needle)
	}
	return groups
}

export async function runs(db: Db, url: URL): Promise<Json> {
	const where: string[] = []
	const args: unknown[] = []
	for (const [param, column] of [["project", "project"], ["agent", "agent"], ["outcome", "outcome"]] as const) {
		const value = url.searchParams.get(param)
		if (!value || (param === "outcome" && !OUTCOMES.has(value))) continue
		args.push(value)
		where.push(`${column} = $${args.length}`)
	}
	const rawOffset = Number(url.searchParams.get("offset") ?? 0)
	const offset = Number.isFinite(rawOffset) && rawOffset > 0 ? Math.floor(rawOffset) : 0
	args.push(limitOf(url, 100, 500), offset)
	const sql = `SELECT run_dir, project, agent, name, session_id, trig, engine, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at, items
		FROM runs ${where.length ? `WHERE ${where.join(" AND ")}` : ""} ORDER BY started DESC NULLS LAST, name DESC, run_dir DESC LIMIT $${args.length - 1} OFFSET $${args.length}`
	return (await db.query(sql, args)).rows
}

export function run(config: Config, project: string, name: string): Json | null {
	const found = readRegistry(config.registry).find((p) => p.name === project)
	if (!found || !RUN_NAME_RE.test(name)) return null
	const detail = readRunDetail(found, name, { pricing: readPricing(config.pricingFile) })
	return detail ? { ...detail } : null
}

export async function agents(config: Config, db: Db): Promise<Json> {
	const state = readJson<DaemonState>(config.state, {})
	// A run folder can exist before a launch, and the scheduler's lastFired is a cursor.
	const [starts, runs] = await Promise.all([
		db.query<{ project: string; agent: string; started: Date }>(
			"SELECT project, agent, max(ts) AS started FROM events WHERE event = 'run.start' GROUP BY project, agent",
		),
		db.query<{ project: string; agent: string; name: string; started: Date | null; trig: string | null; outcome: string }>(
			"SELECT DISTINCT ON (project, agent) project, agent, name, started, trig, outcome FROM runs ORDER BY project, agent, started DESC NULLS LAST, name DESC",
		),
	])
	const lastFired = new Map(starts.rows.map((r) => [`${r.project}/${r.agent}`, r.started.toISOString()]))
	const lastRun = new Map(runs.rows.map((r) => [
		`${r.project}/${r.agent}`, { name: r.name, started: r.started, trigger: r.trig, outcome: r.outcome },
	]))
	return readRegistry(config.registry).flatMap((project) => {
		const settings = readJson<{ autopilot?: { enabled?: boolean; maxAgents?: number } }>(
			`${project.path}/.ana/settings.json`, {},
		).autopilot
		const enabled = settings?.enabled === true
		return readAgents(project).map((agent) => {
			const key = `${project.name}/${agent.name}`
			const [action, ...reason] = (state.lastDecision?.[key] ?? "").split("|")
			const observed = state.agentSchedules?.[key]
			const schedule = observed?.raw === agent.schedule ? observed : undefined
			return {
				...agent,
				projectEnabled: enabled,
				projectMaxAgents: settings?.maxAgents ?? 1,
				scheduleLabel: schedule?.label ?? null,
				nextDue: enabled && agent.enabled ? schedule?.nextDue ?? null : null,
				failureCount: state.failures?.[key]?.count ?? 0,
				lastFired: lastFired.get(key) ?? null,
				lastRun: lastRun.get(key) ?? null,
				lastDecision: action ? { action, reason: reason.join("|") } : null,
			}
		})
	})
}

interface DriftRow {
	project: string
	agent: string
	template: string | null
	copied: string | null
	sha256: string | null
	original: string | null
	state: DriftState
	template_changed: boolean
	local_changed: boolean
	template_diff: string | null
	local_diff: string | null
	error: string | null
	checked_at: Date | null
}

export interface TemplateCopyView {
	project: string
	agent: string
	copied: string | null
	sha256: string | null
	original: string | null
	state: DriftState
	templateChanged: boolean
	localChanged: boolean
	templateDiff: string | null
	localDiff: string | null
	error: string | null
	checkedAt: string | null
}

export interface TemplateView {
	name: string
	description: string
	meta: Record<string, string>
	body: string
	text: string
	sha256: string
	missing: boolean
	copies: TemplateCopyView[]
}

export interface UntrackedAgentView {
	project: string
	agent: string
	reason: string
}

interface DriftCheckRow {
	project: string
	error: string | null
	checked_at: Date | null
}

export async function templates(config: Config, db: Db): Promise<Json> {
	const tpls = readTemplates(config.templatesDir)
	const tplByName = new Map(tpls.map((t) => [t.name, t]))
	const projectsList = readRegistry(config.registry)

	const driftRows = (await db.query<DriftRow>(
		`SELECT project, agent, template, copied, sha256, original, state, template_changed, local_changed, template_diff, local_diff, error, checked_at
		 FROM agent_drift`,
	)).rows
	const driftMap = new Map<string, DriftEntry>(
		driftRows.map((r) => [
			`${r.project}\u0000${r.agent}`,
			{
				project: r.project,
				agent: r.agent,
				template: r.template,
				copied: r.copied,
				sha256: r.sha256,
				original: r.original,
				state: r.state,
				templateChanged: r.template_changed,
				localChanged: r.local_changed,
				templateDiff: r.template_diff,
				localDiff: r.local_diff,
				error: r.error,
				checkedAt: r.checked_at ? r.checked_at.toISOString() : null,
			},
		]),
	)
	const checkRows = (await db.query<DriftCheckRow>("SELECT project, error, checked_at FROM project_drift_checks")).rows
	const checkMap = new Map(
		checkRows.map((r) => [
			r.project,
			{ project: r.project, error: r.error, checkedAt: r.checked_at ? r.checked_at.toISOString() : null },
		]),
	)

	const copiesByTemplate = new Map<string, TemplateCopyView[]>()
	const untracked: UntrackedAgentView[] = []

	for (const proj of projectsList) {
		const check = checkMap.get(proj.name)
		for (const origin of readProjectAgentOrigins(proj)) {
			if (!origin.hasTemplateJson) {
				untracked.push({ project: proj.name, agent: origin.agent, reason: "no template.json (origin not recorded)" })
				continue
			}
			const drift = driftMap.get(`${proj.name}\u0000${origin.agent}`)
			const tpl = origin.template ? tplByName.get(origin.template) : undefined
			let view: TemplateCopyView
			if (origin.agentText === null) {
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied,
					sha256: origin.sha256,
					original: null,
					state: "unknown",
					templateChanged: false,
					localChanged: false,
					templateDiff: null,
					localDiff: null,
					error: drift?.error ?? "agent.md does not exist",
					checkedAt: drift?.checkedAt ?? check?.checkedAt ?? null,
				}
			} else if (origin.malformed) {
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied,
					sha256: origin.sha256,
					original: null,
					state: "unknown",
					templateChanged: false,
					localChanged: false,
					templateDiff: null,
					localDiff: null,
					error: drift?.error ?? "template.json does not name a template and its sha256",
					checkedAt: drift?.checkedAt ?? check?.checkedAt ?? null,
				}
			} else if (!tpl) {
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied,
					sha256: origin.sha256,
					original: null,
					state: "unknown",
					templateChanged: false,
					localChanged: false,
					templateDiff: null,
					localDiff: null,
					error: drift?.error ?? `template '${origin.template}' no longer exists`,
					checkedAt: drift?.checkedAt ?? check?.checkedAt ?? null,
				}
			} else if (origin.sha256 === tpl.sha256) {
				const localChanged = origin.agentText !== renderTemplate(tpl.text, proj.name)
				const useRow = drift && !drift.templateChanged && drift.sha256 === origin.sha256 && drift.localChanged === localChanged
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied,
					sha256: origin.sha256,
					original: (useRow ? drift.original : null) ?? "the current template",
					state: localChanged ? "local" : "current",
					templateChanged: false,
					localChanged,
					templateDiff: null,
					localDiff: useRow ? drift.localDiff : null,
					error: null,
					checkedAt: drift?.checkedAt ?? check?.checkedAt ?? null,
				}
			} else if (drift && drift.sha256 === origin.sha256 && drift.template === origin.template) {
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied ?? drift.copied,
					sha256: origin.sha256,
					original: drift.original,
					state: drift.state,
					templateChanged: drift.templateChanged,
					localChanged: drift.localChanged,
					templateDiff: drift.templateDiff,
					localDiff: drift.localDiff,
					error: drift.error,
					checkedAt: drift.checkedAt,
				}
			} else {
				view = {
					project: proj.name,
					agent: origin.agent,
					copied: origin.copied,
					sha256: origin.sha256,
					original: null,
					state: "unknown",
					templateChanged: true,
					localChanged: false,
					templateDiff: null,
					localDiff: null,
					error: check?.error ?? "template changed since copy; waiting for daemon drift check",
					checkedAt: check?.checkedAt ?? null,
				}
			}
			const key = origin.template ?? "(invalid)"
			copiesByTemplate.set(key, [...(copiesByTemplate.get(key) ?? []), view])
		}
	}

	const templateViews: TemplateView[] = tpls.map((t) => ({
		...t,
		missing: false,
		copies: (copiesByTemplate.get(t.name) ?? []).sort((a, b) => a.project.localeCompare(b.project) || a.agent.localeCompare(b.agent)),
	}))
	for (const [name, copies] of [...copiesByTemplate.entries()].sort(([a], [b]) => a.localeCompare(b))) {
		if (tplByName.has(name)) continue
		templateViews.push({
			name,
			description: "",
			meta: {},
			body: "",
			text: "",
			sha256: "",
			missing: true,
			copies: copies.sort((a, b) => a.project.localeCompare(b.project) || a.agent.localeCompare(b.agent)),
		})
	}

	const allChecks = [...checkMap.values()]
	const checkedAt = allChecks
		.map((c) => c.checkedAt)
		.filter((c): c is string => Boolean(c))
		.sort()
		.at(-1) ?? null
	const projectErrors = allChecks
		.filter((c): c is { project: string; error: string; checkedAt: string | null } => Boolean(c.error))
		.sort((a, b) => a.project.localeCompare(b.project))

	return {
		checkedAt,
		projectErrors,
		templates: templateViews,
		untracked: untracked.sort((a, b) => a.project.localeCompare(b.project) || a.agent.localeCompare(b.agent)),
	}
}

interface ValidationRow {
	project: string
	ok: boolean
	problems: ValidationProblem[]
	error: string | null
	checked_at: Date | null
}

function toValidation(row: ValidationRow | undefined): ProjectValidation | null {
	if (!row) return null
	return {
		ok: row.ok,
		problems: row.problems,
		error: row.error,
		checkedAt: row.checked_at ? row.checked_at.toISOString() : null,
	}
}

export async function projects(config: Config, db: Db): Promise<Json> {
	const { protocolVersion, projects: entries } = readRegistryFull(config.registry)
	// The latest run of each project, whatever started it.
	const last = new Map(
		(await db.query<{ project: string; agent: string; name: string; started: Date | null; outcome: string }>(
			"SELECT DISTINCT ON (project) project, agent, name, started, outcome FROM runs ORDER BY project, started DESC NULLS LAST, name DESC",
		)).rows.map((r) => [r.project, { agent: r.agent, name: r.name, started: r.started, outcome: r.outcome }]),
	)
	const validations = new Map(
		(await db.query<ValidationRow>(
			"SELECT project, ok, problems, error, checked_at FROM project_validation",
		)).rows.map((r) => [r.project, toValidation(r)!]),
	)
	return entries.map((entry) => {
		const info = readProjectInfo(entry)
		const status = !info.present ? "missing" : protocolVersion !== null && entry.appliedVersion < protocolVersion ? "behind" : "current"
		return {
			...entry,
			protocolVersion,
			status,
			...info,
			lastRun: last.get(entry.name) ?? null,
			validation: validations.get(entry.name) ?? null,
		}
	})
}

async function lastRunsByIssue(db: Db, projectName?: string): Promise<Map<string, Map<string, IssueLastRun>>> {
	const where = projectName ? "WHERE r.project = $1 AND r.items IS NOT NULL" : "WHERE r.items IS NOT NULL"
	const args = projectName ? [projectName] : []
	const rows = (
		await db.query<{
			project: string
			item_id: string
			agent: string
			name: string
			started: Date | string | null
			outcome: Outcome
		}>(
			`SELECT DISTINCT ON (r.project, item_id) r.project, item_id, r.agent, r.name, r.started, r.outcome
			 FROM runs r, jsonb_array_elements_text(r.items) AS item_id
			 ${where}
			 ORDER BY r.project, item_id, r.started DESC NULLS LAST, r.name DESC`,
			args,
		)
	).rows
	const byProject = new Map<string, Map<string, IssueLastRun>>()
	for (const r of rows) {
		const started = r.started instanceof Date ? r.started.toISOString() : r.started
		let map = byProject.get(r.project)
		if (!map) {
			map = new Map()
			byProject.set(r.project, map)
		}
		map.set(r.item_id, {
			agent: r.agent,
			name: r.name,
			started: started ?? null,
			outcome: r.outcome,
		})
	}
	return byProject
}

async function liveRunsByName(db: Db, project?: string): Promise<Map<string, IssueLiveRun & { items: string[] }>> {
	const { rows } = await db.query<Omit<IssueLiveRun, "started"> & {
		project: string
		started: Date | null
		items: string[]
	}>(
		`SELECT project, name, agent, engine, model, started, items FROM runs
		 WHERE outcome = 'running' AND ended IS NULL AND items IS NOT NULL
		 ${project ? "AND project = $1" : ""}`,
		project ? [project] : [],
	)
	return new Map(rows.map(({ project, started, ...run }) => [
		`${project}/${run.name}`, { ...run, started: started?.toISOString() ?? null },
	]))
}

export async function issues(config: Config, db: Db, at: Date = new Date()): Promise<EnrichedIssue[]> {
	const [local, byProject, liveRuns] = await Promise.all([localNow(db, at), lastRunsByIssue(db), liveRunsByName(db)])
	const all: EnrichedIssue[] = []
	for (const entry of readRegistry(config.registry)) {
		const index = readIssueIndex(entry)
		const lastRuns = byProject.get(entry.name)
		for (const item of enrichIssues(entry.name, index, { at, localWallMs: local.wallMs, lastRuns, liveRuns })) {
			if (!item.closed && item.meta.state !== "done") all.push(item)
		}
	}
	return all.sort(compareIssues)
}

// The herdr Issues panel's table: the lanes in order with their labels, and each registered project's open items
// counted by lane. The web Issues page filters by the same lanes (`lane` on each row of /api/issues).
export function issueLanes(config: Config): Json {
	const projects = readRegistry(config.registry).map((entry) => ({ name: entry.name, lanes: projectIssueLanes(entry) }))
	return { columns: ISSUE_LANES, projects }
}

export async function issue(config: Config, db: Db, projectName: string, id: string, at: Date = new Date()): Promise<Json | null> {
	const entry = readRegistry(config.registry).find((p) => p.name === projectName)
	if (!entry || !ISSUE_ID_RE.test(id)) return null
	const local = await localNow(db, at)
	const detail = readIssueDetail(entry, id, { at, localWallMs: local.wallMs })
	if (!detail) return null
	const runsRes = await db.query(
		`SELECT run_dir, project, agent, name, session_id, trig, engine, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at, items
		 FROM runs
		 WHERE project = $1 AND items IS NOT NULL AND items @> $2::jsonb
		 ORDER BY started DESC NULLS LAST, name DESC, run_dir DESC`,
		[projectName, JSON.stringify([detail.id])],
	)
	return { ...detail, runs: runsRes.rows, filedRun: await filedRun(db, projectName, detail.meta.filedBy) }
}

// The autopilot run an issue was filed in (`filedBy: run:<name>`), as the runs table has it. A run can file an
// issue in another project, and `filedBy` names no project: this project's run of that name wins, then the only
// one there is. Two in other projects cannot be told apart, so neither is named.
async function filedRun(db: Db, projectName: string, filedBy: string | undefined): Promise<unknown> {
	const name = filedBy?.trim().match(/^run:(.+)$/)?.[1]
	if (!name || !RUN_NAME_RE.test(name)) return null
	const found = await db.query<{ project: string }>("SELECT project, agent, name, engine, model, started, outcome FROM runs WHERE name = $1", [name])
	return found.rows.find((row) => row.project === projectName) ?? (found.rows.length === 1 ? found.rows[0] : null)
}

export async function project(config: Config, db: Db, name: string, at: Date = new Date()): Promise<Json | null> {
	const { protocolVersion, projects: entries } = readRegistryFull(config.registry)
	const entry = entries.find((p) => p.name === name)
	if (!entry) return null
	const info = readProjectInfo(entry)
	const status = !info.present ? "missing" : protocolVersion !== null && entry.appliedVersion < protocolVersion ? "behind" : "current"
	const [local, byProject, liveRuns, runsRes, validationRes] = await Promise.all([
		localNow(db, at),
		lastRunsByIssue(db, name),
		liveRunsByName(db, name),
		db.query(
			`SELECT run_dir, project, agent, name, session_id, trig, engine, model, started, ended, exit_code, outcome, usage, inbox_post, looked_at, items
			FROM runs WHERE project = $1 ORDER BY started DESC NULLS LAST, name DESC LIMIT 10`,
			[name],
		),
		db.query<ValidationRow>(
			"SELECT project, ok, problems, error, checked_at FROM project_validation WHERE project = $1",
			[name],
		),
	])
	const lastRuns = byProject.get(name)
	const runs = runsRes.rows
	const validationRow = validationRes.rows[0]
	return {
		...entry, protocolVersion, status, ...info, ...readProjectDetail(entry, { at, localWallMs: local.wallMs, lastRuns, liveRuns }),
		agentList: readAgents(entry).map((a) => ({ name: a.name, description: a.description, enabled: a.enabled, problem: a.problem })),
		recentRuns: runs,
		lastRun: runs[0] ? { agent: runs[0].agent, name: runs[0].name, started: runs[0].started, outcome: runs[0].outcome } : null,
		validation: toValidation(validationRow),
	}
}

export function changelog(config: Config, name: string): Json | null {
	const entry = readRegistry(config.registry).find((p) => p.name === name)
	if (!entry) return null
	return { ...readChangelog(entry) }
}

export async function log(db: Db, url: URL): Promise<Json> {
	const where: string[] = []
	const args: unknown[] = []
	for (const param of ["project", "agent", "event"] as const) {
		const value = url.searchParams.get(param)
		if (!value) continue
		args.push(value)
		where.push(`e.${param} = $${args.length}`)
	}
	if (url.searchParams.get("hideWaitSkip") === "1") {
		where.push("NOT (e.event = 'decision' AND COALESCE(e.data->>'action', '') IN ('wait', 'skip'))")
	}
	const before = Number(url.searchParams.get("before"))
	if (Number.isFinite(before) && before > 0) {
		args.push(before)
		where.push(`e.id < $${args.length}`)
	}
	args.push(limitOf(url, 200, 1000))
	const sql = `SELECT e.id, e.ts, e.event, e.project, e.agent, e.data, r.usage AS "runUsage", r.engine AS "runEngine", r.model AS "runModel"
		FROM events e LEFT JOIN runs r ON r.run_dir = e.data->>'runDir'
		${where.length ? `WHERE ${where.join(" AND ")}` : ""} ORDER BY e.id DESC LIMIT $${args.length}`
	return (await db.query(sql, args)).rows
}

function send(res: ServerResponse, status: number, body: unknown): void {
	res.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" })
	res.end(JSON.stringify(body))
}

async function readJsonBody(req: IncomingMessage): Promise<unknown> {
	const chunks: Buffer[] = []
	let size = 0
	for await (const chunk of req.iterator({ destroyOnReturn: false })) {
		const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
		size += bytes.length
		if (size > 64 * 1024) {
			req.resume()
			throw new Error("JSON body is too large")
		}
		chunks.push(bytes)
	}
	return JSON.parse(Buffer.concat(chunks).toString("utf8")) as unknown
}

async function look(config: Config, db: Db, body: unknown, refresh: Refresh): Promise<{ status: number; body: Json }> {
	const runDirs = (body as { runDirs?: unknown } | null)?.runDirs
	const requested = Array.isArray(runDirs) ? runDirs.filter((d): d is string => typeof d === "string") : []
	if (requested.length === 0) return { status: 400, body: { error: "name the runs" } }
	const projects = readRegistry(config.registry)
	const looked: { runDir: string; lookedAt: string }[] = []
	const missing: string[] = []
	let failure: Awaited<ReturnType<typeof callLever>> | undefined
	for (const runDir of new Set(requested)) {
		const target = resolveRunDir(projects, runDir)
		if (!target) {
			missing.push(runDir)
			continue
		}
		const result = await callLever(config, "runs.look", { project: target.project.name, run: target.name })
		if (result.status !== 200 || result.body.exitCode !== 0) {
			failure ??= result
			continue
		}
		const lookedAt = readRun(target.project, target.name, { pricing: readPricing(config.pricingFile) })?.lookedAt
		if (lookedAt) looked.push({ runDir: target.dir, lookedAt })
		else failure ??= { status: 502, body: { exitCode: null, error: "Host helper returned without a looked marker" } }
	}
	if (looked.length) {
		await refresh(true)
		await notify(db, "looked")
	}
	if (failure) {
		const error = failure.body.error || failure.body.auditError || failure.body.stderr?.trim() || "Could not mark the run looked"
		return { status: failure.status === 200 ? 502 : failure.status, body: { ...failure.body, error, looked, missing } }
	}
	return { status: missing.length && !looked.length ? 404 : 200, body: { looked, missing } }
}

type Refresh = (fullScan: boolean) => Promise<boolean>

// Returns false when the request is not an API route, so the caller can serve the web app.
export async function handle(
	config: Config, db: Db, req: IncomingMessage, res: ServerResponse,
	refresh: Refresh = (fullScan) => ingestOnce(db, config.dispatchLog, config.registry, fullScan, config.driftFile, config.validateFile, config.pricingFile),
): Promise<boolean> {
	const url = new URL(req.url ?? "/", "http://localhost")
	if (!url.pathname.startsWith("/api/")) return false
	const lookRoute = url.pathname === "/api/runs/look"
	if (req.method === "POST" && (lookRoute || url.pathname.startsWith("/api/levers/"))) {
		if (!leverOriginAllowed(config, req)) {
			send(res, 403, { error: "Origin is not allowed" })
			return true
		}
		if (req.headers["content-type"]?.split(";")[0]?.trim().toLowerCase() !== "application/json") {
			send(res, 415, { error: "Expected an application/json body" })
			return true
		}
		const action = url.pathname.slice("/api/levers/".length)
		if (!lookRoute && !isLeverAction(action)) {
			send(res, 404, { error: "Unknown lever action" })
			return true
		}
		let body: unknown
		try {
			body = await readJsonBody(req)
		} catch {
			send(res, 400, { error: "Invalid or oversized JSON body" })
			return true
		}
		try {
			if (lookRoute) {
				const result = await look(config, db, body, refresh)
				send(res, result.status, result.body)
			} else if (isLeverAction(action) && leverPayload(action, body)) {
				const result = await callLever(config, action, body)
				if (result.status === 200 && result.body.exitCode === 0) {
					try {
						const changed = await refresh(action === "runs.look")
						if (action === "runs.look") await notify(db, "looked")
						else if (!changed) await notify(db, "changed")
					} catch (err) {
						// Preserve the CLI result. The periodic ingest can retry the refresh.
						console.error(`lever refresh: ${(err as Error).message}`)
					}
				}
				send(res, result.status, result.body)
			} else {
				send(res, 400, { error: "Invalid lever payload" })
			}
		} catch (err) {
			send(res, 500, { error: (err as Error).message })
		}
		return true
	}
	if (req.method !== "GET") {
		send(res, 405, { error: "read-only" })
		return true
	}
	try {
		const parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent)
		const issueRoute =
			parts.length === 4 && parts[1] === "issues"
				? { project: parts[2]!, id: parts[3]! }
				: parts.length === 5 && parts[1] === "projects" && parts[3] === "issues"
					? { project: parts[2]!, id: parts[4]! }
					: null
		if (url.pathname === "/api/now") send(res, 200, await now(config, db))
		else if (url.pathname === "/api/runs") send(res, 200, await runs(db, url))
		else if (parts.length === 4 && parts[1] === "runs") {
			const detail = run(config, parts[2]!, parts[3]!)
			send(res, detail ? 200 : 404, detail ?? { error: "no such run" })
		} else if (url.pathname === "/api/agents") send(res, 200, await agents(config, db))
		else if (url.pathname === "/api/issues") send(res, 200, await issues(config, db))
		else if (url.pathname === "/api/issues/lanes") send(res, 200, issueLanes(config))
		else if (issueRoute) {
			const entry = readRegistry(config.registry).find((p) => p.name === issueRoute.project)
			if (!entry) send(res, 404, { error: "no such project" })
			else if (!ISSUE_ID_RE.test(issueRoute.id)) send(res, 404, { error: "no such issue" })
			else {
				const detail = await issue(config, db, issueRoute.project, issueRoute.id)
				send(res, detail ? 200 : 404, detail ?? { error: "no such issue" })
			}
		}
		else if (parts.length === 3 && parts[1] === "sessions") {
			if (!SESSION_ID_RE.test(parts[2]!)) send(res, 404, { error: "no such session" })
			else send(res, 200, { ...(await readSession(config, parts[2]!)) })
		}
		else if (url.pathname === "/api/templates") send(res, 200, await templates(config, db))
		else if (url.pathname === "/api/projects") send(res, 200, await projects(config, db))
		else if (parts.length === 5 && parts[1] === "projects" && parts[3] === "agents") {
			const entry = readRegistry(config.registry).find((p) => p.name === parts[2])
			if (!entry) send(res, 404, { error: "no such project" })
			else if (!AGENT_NAME_RE.test(parts[4]!)) send(res, 404, { error: "no such agent" })
			else {
				const detail = readAgentDetail(entry, parts[4]!)
				send(res, detail ? 200 : 404, detail ?? { error: "no such agent" })
			}
		}
		else if (parts.length === 4 && parts[1] === "projects" && parts[3] === "changelog") {
			const detail = changelog(config, parts[2]!)
			send(res, detail ? 200 : 404, detail ?? { error: "no such project" })
		}
		else if (parts.length === 3 && parts[1] === "projects") {
			const detail = await project(config, db, parts[2]!)
			send(res, detail ? 200 : 404, detail ?? { error: "no such project" })
		}
		else if (url.pathname === "/api/log") send(res, 200, await log(db, url))
		else send(res, 404, { error: "no such route" })
	} catch (err) {
		send(res, 500, { error: (err as Error).message })
	}
	return true
}
