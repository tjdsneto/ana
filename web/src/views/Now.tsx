import { useEffect, useRef, useState } from "react"
import { INBOX_URL, INTENSITY_LEVELS, post, postIntensity, type IssueRow, type NeedLookGroup, type NeedLookRow, type Now as NowData, type Outcome, type RunRow, type RunningRun, type Usage, type WatchdogFlag } from "../api"
import { ago, clock, duration, href, hrefQuery, OutcomeBadge, Problem, RunCost, Skeleton, TotalCost, useData } from "../lib"
import { severityClass, sortIssues } from "./Issues"
import { shortTrigger } from "./Runs"

const DAY_LABELS: Record<string, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" }

export interface WaitingGroup {
	id: "questions" | "approvals" | "other"
	label: string
	description: string
	items: IssueRow[]
}

export function groupWaitingIssues(issues: IssueRow[]): WaitingGroup[] {
	const waiting = sortIssues(issues.filter((i) => i.waitsOnTiago))
	const questions: IssueRow[] = []
	const approvals: IssueRow[] = []
	const other: IssueRow[] = []
	for (const item of waiting) {
		if (item.inbox) {
			questions.push(item)
		} else if (item.meta.reviewVerdict === "pass" && !item.meta.approved) {
			approvals.push(item)
		} else {
			other.push(item)
		}
	}
	const groups: WaitingGroup[] = [
		{ id: "questions", label: "Waiting on your answer", description: "Answer the inbox question to unblock the issue.", items: questions },
		{ id: "approvals", label: "Waiting on your approval", description: "These issues passed review and need approval to ship.", items: approvals },
		{ id: "other", label: "Waiting on you to do", description: "These issues need you to take action directly.", items: other },
	]
	return groups.filter((group) => group.items.length > 0)
}

export function verdictSummary(badCount: number, waitingCount: number): { tone: "ok" | "warn" | "bad"; headline: string } {
	const parts: string[] = []
	if (badCount > 0) parts.push(`${badCount} ${badCount === 1 ? "run needs" : "runs need"} a look`)
	if (waitingCount > 0) parts.push(`${waitingCount} ${waitingCount === 1 ? "item waits" : "items wait"} on you`)
	if (parts.length === 0) return { tone: "ok", headline: "All clear" }
	return { tone: badCount > 0 ? "bad" : "warn", headline: parts.join(" · ") }
}

function waitingSubtitle(item: IssueRow, groupId: WaitingGroup["id"], sharedWith?: IssueRow): string {
	const parts = [item.project]
	if (groupId === "questions") {
		parts.push(item.meta.handedBy ? `asked by ${item.meta.handedBy}` : "awaiting your inbox answer")
		if (sharedWith) {
			const issue = sharedWith.project === item.project ? sharedWith.id : `${sharedWith.project} ${sharedWith.id}`
			parts.push(`same question as ${issue}`)
		}
	} else if (groupId === "approvals") {
		parts.push("passed review")
	} else if (item.meta.handedBy) {
		parts.push(`handed to you by ${item.meta.handedBy}`)
	} else {
		parts.push("assigned to you")
	}
	if (item.meta.shipBlocked) {
		parts.push(item.meta.shipBlocked)
	} else if (item.blocked) {
		const open = item.dependencies.filter((d) => !d.complete).map((d) => `${d.id} (${d.status})`)
		if (open.length > 0) parts.push(`depends on ${open.join(", ")}`)
	}
	const waitingOn = item.meta.blockedBy?.trim()
	if (waitingOn) parts.push(waitingOn)
	return parts.join(" · ")
}

function WaitingIssueRow({ item, groupId, sharedWith }: { item: IssueRow; groupId: WaitingGroup["id"]; sharedWith?: IssueRow }) {
	const issueHref = href("issues", item.project, item.id)
	const sub = waitingSubtitle(item, groupId, sharedWith)
	const side =
		item.meta.severity || item.meta.priority ? (
			<span className="row-side">
				{item.meta.severity && <span className={severityClass(item.meta.severity)}>{item.meta.severity}</span>}
				{item.meta.priority && <span className="muted small num">P{item.meta.priority}</span>}
			</span>
		) : null

	if (item.inbox) {
		return (
			<li className="row-with-action">
				<div className="row-static">
					<span className="row-main">
						<a className="row-title row-title-wrap issue-title-link" href={issueHref}>
							<span className="mono muted">{item.id}</span> {item.meta.title ?? item.file}
						</a>
						<span className="row-sub">{sub}</span>
					</span>
					{side}
				</div>
				<a
					className="button-quiet nowrap"
					href={`${INBOX_URL}/e/${item.inbox}`}
					target="_blank"
					rel="noreferrer"
					aria-label={`Answer in inbox for ${item.project} issue ${item.id}`}
					title={item.inbox}
				>
					Answer in inbox
				</a>
			</li>
		)
	}

	return (
		<li>
			<a className="row-link" href={issueHref}>
				<span className="row-main">
					<span className="row-title row-title-wrap">
						<span className="mono muted">{item.id}</span> {item.meta.title ?? item.file}
					</span>
					<span className="row-sub">{sub}</span>
				</span>
				{side}
			</a>
		</li>
	)
}

function formatIntensityReason(reason: string | null): string {
	if (!reason) return "schedule"
	if (reason === "schedule default") return reason
	const match = /^schedule (\S+) (\d{2}:\d{2})-(\d{2}:\d{2})$/.exec(reason)
	if (!match) return reason
	const [, daysSpec, from, to] = match
	const days =
		daysSpec === "*"
			? "daily"
			: daysSpec!
					.split(",")
					.map((part) => part.split("-").map((d) => DAY_LABELS[d.toLowerCase()] ?? d).join("–"))
					.join(", ")
	return `schedule ${days} ${from}–${to}`
}

const DURATIONS = [
	{ value: "1h", label: "1 hour" },
	{ value: "2h", label: "2 hours" },
	{ value: "4h", label: "4 hours" },
	{ value: "", label: "No end" },
]

function slotsLabel(slots: number | undefined): string {
	if (!slots) return "none run"
	return `${slots} at a time`
}

type SetIntensity = (level: string, until: string) => Promise<void>

// The manual override on top of the schedule: the same `ana intensity` a terminal runs, through the helper.
export function IntensityControl({ now, onSet, onDone, startOpen = false }: {
	now: Pick<NowData, "intensity" | "override" | "scheduleNext" | "levelSlots">
	onSet?: SetIntensity
	onDone?: () => void
	startOpen?: boolean
}) {
	const { intensity, override, scheduleNext, levelSlots } = now
	const [open, setOpen] = useState(startOpen)
	const [level, setLevel] = useState(intensity ?? "high")
	const [until, setUntil] = useState(scheduleNext ? "change" : "")
	const [saving, setSaving] = useState<"set" | "auto" | null>(null)
	const [error, setError] = useState("")
	const changeRef = useRef<HTMLButtonElement>(null)
	const formRef = useRef<HTMLFormElement>(null)
	const returnFocus = useRef(false)

	useEffect(() => {
		if (open) formRef.current?.querySelector<HTMLInputElement>("input:checked")?.focus()
		else if (returnFocus.current) {
			returnFocus.current = false
			changeRef.current?.focus()
		}
	}, [open])

	function close() {
		returnFocus.current = true
		setOpen(false)
	}

	async function apply(nextLevel: string, nextUntil: string, kind: "set" | "auto") {
		setSaving(kind)
		setError("")
		try {
			await (onSet ?? (async (l, u) => void (await postIntensity(l, u))))(nextLevel, nextUntil)
			if (kind === "set") close()
			else changeRef.current?.focus()
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err))
		} finally {
			setSaving(null)
			onDone?.()
		}
	}

	function start() {
		setLevel(intensity ?? "high")
		setUntil(scheduleNext ? "change" : "")
		setError("")
		setOpen(true)
	}

	return (
		<>
			{(override || !open) && <span className="intensity-actions">
				{override && (
					<button type="button" className="button-quiet" disabled={saving !== null} onClick={() => void apply("auto", "", "auto")}>
						{saving === "auto" ? "Returning…" : "Back to schedule"}
					</button>
				)}
				{!open && (
					<button ref={changeRef} type="button" className="button-quiet" onClick={start}>
						Change
					</button>
				)}
			</span>}
			{error && !open && <span className="intensity-error small" role="alert">{error}</span>}
			{open && (
				<form
					ref={formRef}
					className="intensity-form"
					aria-label="Change intensity"
					onKeyDown={(event) => {
						if (event.key === "Escape" && saving === null) close()
					}}
					onSubmit={(event) => {
						event.preventDefault()
						void apply(level, until, "set")
					}}
				>
					<fieldset className="intensity-levels">
						<legend>Level</legend>
						{INTENSITY_LEVELS.map((name) => (
							<label key={name} className={`chip intensity-choice${level === name ? " chip-active" : ""}`}>
								<input type="radio" name="intensity-level" value={name} checked={level === name} onChange={() => setLevel(name)} />
								<span className="intensity-choice-name">{name}</span>
								<span className="chip-count">{slotsLabel(levelSlots?.[name])}</span>
							</label>
						))}
					</fieldset>
					<label className="intensity-for">
						<span>For</span>
						<select value={until} onChange={(event) => setUntil(event.target.value)}>
							{scheduleNext && (
								<option value="change">Until {clock(scheduleNext.at)}, when it turns {scheduleNext.intensity}</option>
							)}
							{DURATIONS.map((d) => (
								<option key={d.value} value={d.value}>{d.label}</option>
							))}
						</select>
					</label>
					<div className="intensity-submit">
						<button type="submit" className="button" disabled={saving !== null}>
							{saving === "set" ? "Setting…" : `Set ${level}`}
						</button>
						<button type="button" className="button-quiet" disabled={saving !== null} onClick={close}>
							Cancel
						</button>
					</div>
					{error && <p className="intensity-error small" role="alert">{error}</p>}
				</form>
			)}
		</>
	)
}

export function NowView({
	now,
	runs,
	issues,
	onLook,
	onIntensity,
	refresh,
	clockNow,
}: {
	now: NowData
	runs: RunRow[]
	issues: IssueRow[]
	onLook?: (dirs: string[]) => Promise<void>
	onIntensity?: SetIntensity
	refresh?: () => void
	clockNow?: number
}) {
	const [hidden, setHidden] = useState<string[]>([])
	const [lookError, setLookError] = useState<string | null>(null)
	const [confirmAll, setConfirmAll] = useState(false)
	const allLookedRef = useRef<HTMLButtonElement>(null)
	const returnFocusRef = useRef(false)

	useEffect(() => {
		if (!confirmAll && returnFocusRef.current) {
			returnFocusRef.current = false
			allLookedRef.current?.focus()
		}
	}, [confirmAll])

	const { intensity, intensityReason, override, slots, slotsUsed, last24h, running, needsLook } = now

	const isRowHidden = (row: NeedLookRow): boolean => row.runDirs.every((d) => hidden.includes(d))
	const visibleGroups = needsLook
		.map((g) => ({ ...g, rows: g.rows.filter((r) => !isRowHidden(r)) }))
		.filter((g) => g.rows.length > 0)
	const badCount = visibleGroups.reduce((n, g) => n + g.rows.length, 0)

	const waitingGroups = groupWaitingIssues(issues)
	const issuesByQuestion = new Map<string, IssueRow[]>()
	for (const item of waitingGroups.find((group) => group.id === "questions")?.items ?? []) {
		if (!item.inbox) continue
		const sameQuestion = issuesByQuestion.get(item.inbox) ?? []
		sameQuestion.push(item)
		issuesByQuestion.set(item.inbox, sameQuestion)
	}
	const waitingCount = waitingGroups.reduce((n, g) => n + g.items.length, 0)
	const verdict = verdictSummary(badCount, waitingCount)

	async function look(dirs: string[]): Promise<void> {
		setConfirmAll(false)
		setLookError(null)
		setHidden((current) => [...current, ...dirs])
		try {
			if (onLook) await onLook(dirs)
			else await post("/api/runs/look", { runDirs: dirs })
		} catch (err) {
			setHidden((current) => current.filter((dir) => !dirs.includes(dir)))
			setLookError(err instanceof Error ? err.message : "could not mark looked")
		}
	}

	const allDirs = visibleGroups.flatMap((g) => g.rows.flatMap((r) => r.runDirs))
	const groupDirs = (g: NeedLookGroup): string[] => g.rows.flatMap((r) => r.runDirs)
	const runningDirs = new Set(running.map((r) => r.runDir).filter((d): d is string => Boolean(d)))
	const runningKeys = new Set(running.map((r) => `${r.project}/${r.name}`))
	const latestRuns = runs
		.filter((r) => r.outcome !== "running" && !runningDirs.has(r.run_dir) && !runningKeys.has(`${r.project}/${r.name}`))
		.slice(0, 8)

	return (
		<div className="stack">
			<section className={`verdict verdict-${verdict.tone}`} aria-live="polite">
				<h1>{verdict.headline}</h1>
				<p>
					{last24h.runs === 0
						? "Nothing ran in the last 24 hours."
						: <>{last24h.runs} {last24h.runs === 1 ? "run" : "runs"} in the last 24 hours, <TotalCost usd={last24h.costUsd} estimated={last24h.costEstimated} /></>}{" "}
					{running.length ? `${running.length} running now.` : "Nothing running now."}
				</p>
			</section>

			<dl className="facts">
				<div className="fact-intensity">
					<dt>Intensity</dt>
					<dd>
						<span className={`intensity intensity-${intensity ?? "unknown"}`}>{intensity ?? "unknown"}</span>
						{override ? (
							<span className="muted"> · manual{override.until ? ` until ${clock(override.until)}` : ""}</span>
						) : (
							<span className="muted"> · {formatIntensityReason(intensityReason)}</span>
						)}
						<IntensityControl now={now} onSet={onIntensity} onDone={refresh} />
					</dd>
				</div>
				<div>
					<dt>Agent slots</dt>
					<dd className="num">
						{slotsUsed} of {slots ?? "—"} in use
					</dd>
				</div>
			</dl>

			<section aria-labelledby="waiting-heading">
				<div className="section-head">
					<h2 id="waiting-heading">Issues waiting on you</h2>
					<a href={hrefQuery(["issues"], { lane: "human" })}>
						{waitingCount > 0 ? `All ${waitingCount} in Issues` : "Issues"}
					</a>
				</div>
				{waitingCount === 0 ? (
					<p className="empty">No issues need your attention right now.</p>
				) : (
					waitingGroups.map((g) => (
						<div key={g.id} className="look-group waiting-group">
							<div className="look-group-head">
								<h3>{g.label}</h3>
								<span className="muted num">{g.items.length}</span>
							</div>
							<p className="waiting-group-description muted small">{g.description}</p>
							<ul className="list">
								{g.items.map((item) => (
									<WaitingIssueRow
										key={`${item.project}/${item.id}`}
										item={item}
										groupId={g.id}
										sharedWith={item.inbox ? issuesByQuestion.get(item.inbox)?.find((other) => other !== item) : undefined}
									/>
								))}
							</ul>
						</div>
					))
				)}
			</section>

			{badCount > 0 && (
				<section>
					<div className="section-head">
						<h2>Needs a look</h2>
						{confirmAll ? (
							<span
								className="confirm-inline"
								role="group"
								aria-label="Confirm marking all runs looked"
								onKeyDown={(e) => {
									if (e.key === "Escape") {
										returnFocusRef.current = true
										setConfirmAll(false)
									}
								}}
							>
								<span className="muted small">
									Mark {allDirs.length} {allDirs.length === 1 ? "run" : "runs"} looked?
								</span>
								<button type="button" className="button-quiet" onClick={() => void look(allDirs)}>
									Mark all looked
								</button>
								<button
									type="button"
									className="button-quiet"
									autoFocus
									onClick={() => {
										returnFocusRef.current = true
										setConfirmAll(false)
									}}
								>
									Cancel
								</button>
							</span>
						) : (
							<button ref={allLookedRef} type="button" className="button-quiet" onClick={() => setConfirmAll(true)}>
								All looked
							</button>
						)}
					</div>
					{lookError && <p className="problem">{lookError}</p>}
					{visibleGroups.map((g) => (
						<div key={`${g.project}/${g.agent}`} className="look-group">
							<div className="look-group-head">
								<h3>{g.agent}</h3>
								<span className="muted">{g.project}</span>
								{g.failures != null && g.failures > 0 && (
									<span className="badge badge-failed" title="Failures counted by the daemon">
										{g.failures} failure{g.failures === 1 ? "" : "s"}
									</span>
								)}
								<button
									type="button"
									className="button-quiet"
									aria-label={`Mark ${g.project} ${g.agent} (${groupDirs(g).length} ${groupDirs(g).length === 1 ? "run" : "runs"}) looked`}
									onClick={() => look(groupDirs(g))}
								>
									Looked
								</button>
							</div>
							<ul className="list">
								{g.rows.map((r) => (
									<li key={r.runDirs[0]} className="row-with-action">
										<div className="row-static">
											<span className="row-main">
												<span className="row-title-wrap">
													{r.items && r.items.length
														? r.items.map((id, i) => (
																<span key={id}>
																	{i > 0 && ", "}
																	<a href={href("issues", g.project, id)}>{id}</a>
																</span>
															))
														: <span className="muted">no issue</span>}
													{r.reason && <span className="muted"> — {r.reason}</span>}
												</span>
												<span className="row-sub">
													{r.attempts > 1 ? `${r.outcome} ${r.attempts} of ${r.attempts}` : r.outcome} ·{" "}
													<a href={href("runs", g.project, r.name)}>run</a> · {ago(r.started)}
												</span>
											</span>
											<span className="row-side">
												<OutcomeBadge outcome={r.outcome} />
											</span>
										</div>
										<button
											type="button"
											className="button-quiet"
											aria-label={`Mark ${g.project} ${g.agent} run ${r.name}${r.items?.length ? ` (${r.items.join(", ")})` : ""} looked`}
											onClick={() => look(r.runDirs)}
										>
											Looked
										</button>
									</li>
								))}
							</ul>
						</div>
					))}
				</section>
			)}

			<section>
				<h2>Running</h2>
				{running.length === 0 ? (
					<p className="empty">No agent is running. Scheduled agents start on their own when they come due and a slot is free.</p>
				) : (
					<RunList runs={running} now={clockNow} />
				)}
			</section>

			<section>
				<div className="section-head">
					<h2>Latest runs</h2>
					<a href={href("runs")}>All runs</a>
				</div>
				{latestRuns.length === 0 ? (
					<p className="empty">
						{running.length > 0 ? "No finished runs recorded yet." : "No runs recorded yet. Runs appear here as soon as the daemon launches one."}
					</p>
				) : (
					<RunList runs={latestRuns} now={clockNow} />
				)}
			</section>
		</div>
	)
}

export function Now() {
	const [tick, setTick] = useState(0)
	const now = useData<NowData>("/api/now", tick)
	const runs = useData<RunRow[]>("/api/runs?limit=16")
	const issues = useData<IssueRow[]>("/api/issues")
	if (now.error || runs.error || issues.error) return <Problem error={now.error ?? runs.error ?? issues.error ?? "unknown error"} />
	if (!now.data || !runs.data || !issues.data) return <Skeleton rows={6} />
	return <NowView now={now.data} runs={runs.data} issues={issues.data} refresh={() => setTick((n) => n + 1)} />
}

export interface RunListItem {
	key: string
	project: string
	agent: string
	name: string
	outcome: Outcome
	started: string | null
	ended: string | null
	items: string[] | null
	goal: string | null
	trig: string | null
	engine: string | null
	model: string | null
	usage: Usage | null
	// Only a running run carries watchdog flags; every other row has none.
	watchdog: WatchdogFlag[]
}

const WATCHDOG_LABELS: Record<string, string> = { quiet: "quiet", long: "long", repeat: "repeating" }

export function watchdogLabel(signal: string): string {
	return WATCHDOG_LABELS[signal] ?? signal
}

function pad2(n: number): string {
	return String(n).padStart(2, "0")
}

function hhmm(d: Date): string {
	return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

function sameDay(a: Date, b: Date): boolean {
	return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
}

function shortDay(d: Date, nowDate: Date): string {
	return d.toLocaleDateString([], {
		month: "short",
		day: "numeric",
		...(d.getFullYear() !== nowDate.getFullYear() ? { year: "numeric" } : {}),
	})
}

export function formatEngineModel(engine: string | null | undefined, model: string | null | undefined): string | null {
	const e = engine?.trim() || ""
	const m = model?.trim() || ""
	if (!e && !m) return null
	if (!e) return m
	if (!m) return e
	const shortModel = m.toLowerCase().startsWith(`${e.toLowerCase()}-`) ? m.slice(e.length + 1) : m
	return `${e} ${shortModel}`
}

export function formatRunWork(items: string[] | null | undefined, goal: string | null | undefined, trig: string | null | undefined): string | null {
	if (items && items.length > 0) return items.join(", ")
	const trimmedGoal = goal?.trim()
	if (trimmedGoal) return trimmedGoal.length > 60 ? `${trimmedGoal.slice(0, 59)}…` : trimmedGoal
	const short = shortTrigger(trig)
	return short === "—" ? null : short
}

export function formatRunTime(
	started: string | null | undefined,
	ended: string | null | undefined,
	outcome: Outcome,
	now = Date.now(),
): { text: string; title: string | undefined } {
	if (!started) return { text: "—", title: undefined }
	const s = new Date(started)
	if (Number.isNaN(s.getTime())) return { text: "—", title: undefined }
	const nowDate = new Date(now)
	const startClock = sameDay(s, nowDate) ? hhmm(s) : `${shortDay(s, nowDate)} ${hhmm(s)}`
	const title = ago(started, now)
	if (outcome === "running") {
		return { text: `since ${startClock} · ${duration(started, null, now)}`, title }
	}
	if (!ended) {
		return { text: startClock, title }
	}
	const e = new Date(ended)
	if (Number.isNaN(e.getTime())) {
		return { text: startClock, title }
	}
	const endClock = sameDay(s, e) ? hhmm(e) : `${shortDay(e, nowDate)} ${hhmm(e)}`
	return { text: `${startClock}–${endClock} · ${duration(started, ended, now)}`, title }
}

export function toRunListItem(r: RunRow | RunningRun): RunListItem {
	if ("run_dir" in r) {
		return {
			key: r.run_dir,
			project: r.project,
			agent: r.agent,
			name: r.name,
			outcome: r.outcome,
			started: r.started,
			ended: r.ended,
			items: r.items ?? null,
			goal: r.goal ?? null,
			trig: r.trig,
			engine: r.engine ?? null,
			model: r.model ?? null,
			usage: r.usage ?? null,
			watchdog: [],
		}
	}
	return {
		key: r.runDir ?? `${r.project}/${r.name}`,
		project: r.project,
		agent: r.agent,
		name: r.name,
		outcome: "running",
		started: r.started,
		ended: null,
		items: r.items ?? null,
		goal: r.goal ?? null,
		trig: r.trigger ?? null,
		engine: r.engine ?? null,
		model: r.model ?? null,
		usage: null,
		watchdog: r.watchdog ?? [],
	}
}

export function RunListRow({ run, now }: { run: RunListItem; now?: number }) {
	const work = formatRunWork(run.items, run.goal, run.trig)
	const engineModel = formatEngineModel(run.engine, run.model)
	const sub = [run.project, work, engineModel].filter((p): p is string => Boolean(p)).join(" · ")
	const time = formatRunTime(run.started, run.ended, run.outcome, now)
	return (
		<li>
			<a className="row-link run-row" href={href("runs", run.project, run.name)}>
				<span className="row-main">
					<span className="row-title">{run.agent}</span>
					<span className="row-sub">{sub}</span>
					{run.watchdog.length > 0 && (
						<span className="watchdog-flags">
							{run.watchdog.map((flag, i) => (
								<span key={`${flag.signal}-${i}`} className="watchdog-flag" title={flag.at ? `Flagged ${clock(flag.at)}` : undefined}>
									<span className="badge badge-warn">{watchdogLabel(flag.signal)}</span>
									{flag.detail && <span className="watchdog-detail">{flag.detail}</span>}
								</span>
							))}
						</span>
					)}
				</span>
				<span className="row-side">
					<OutcomeBadge outcome={run.outcome} />
					<span className="num muted nowrap run-time" title={time.title}>{time.text}</span>
					<RunCost className="num muted nowrap run-cost" usage={run.usage} engine={run.engine} model={run.model} outcome={run.outcome} />
				</span>
			</a>
		</li>
	)
}

export function RunList({ runs, now }: { runs: (RunRow | RunningRun)[]; now?: number }) {
	return (
		<ul className="list">
			{runs.map((r) => {
				const item = toRunListItem(r)
				return <RunListRow key={item.key} run={item} now={now} />
			})}
		</ul>
	)
}
