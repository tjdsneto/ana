import type { NeedLookGroup, NeedLookRow, Now as NowData, RunRow } from "../api"
import { post } from "../api"
import { ago, clock, cost, costTitle, duration, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"
import { useEffect, useRef, useState } from "react"

const DAY_LABELS: Record<string, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" }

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

export function Now() {
	const now = useData<NowData>("/api/now")
	const runs = useData<RunRow[]>("/api/runs?limit=8")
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
	if (now.error || runs.error) return <Problem error={now.error ?? runs.error ?? "unknown error"} />
	if (!now.data || !runs.data) return <Skeleton rows={6} />

	const { intensity, intensityReason, override, slots, slotsUsed, last24h, running, needsLook } = now.data

	const isRowHidden = (row: NeedLookRow): boolean => row.runDirs.every((d) => hidden.includes(d))
	const visibleGroups = needsLook
		.map((g) => ({ ...g, rows: g.rows.filter((r) => !isRowHidden(r)) }))
		.filter((g) => g.rows.length > 0)
	const badCount = visibleGroups.reduce((n, g) => n + g.rows.length, 0)

	async function look(dirs: string[]): Promise<void> {
		setConfirmAll(false)
		setLookError(null)
		setHidden((current) => [...current, ...dirs])
		try {
			await post("/api/runs/look", { runDirs: dirs })
		} catch (err) {
			setHidden((current) => current.filter((dir) => !dirs.includes(dir)))
			setLookError(err instanceof Error ? err.message : "could not mark looked")
		}
	}

	const allDirs = visibleGroups.flatMap((g) => g.rows.flatMap((r) => r.runDirs))
	const groupDirs = (g: NeedLookGroup): string[] => g.rows.flatMap((r) => r.runDirs)

	return (
		<div className="stack">
			<section className={`verdict ${badCount ? "verdict-bad" : "verdict-ok"}`} aria-live="polite">
				<h1>{badCount ? `${badCount} need${badCount === 1 ? "s" : ""} a look` : "All clear"}</h1>
				<p>
					{last24h.runs === 0
						? "Nothing ran in the last 24 hours."
						: `${last24h.runs} ${last24h.runs === 1 ? "run" : "runs"} in the last 24 hours, ${cost(last24h.costUsd)} spent.`}{" "}
					{running.length ? `${running.length} running now.` : "Nothing running now."}
				</p>
			</section>

			<dl className="facts">
				<div>
					<dt>Intensity</dt>
					<dd>
						<span className={`intensity intensity-${intensity ?? "unknown"}`}>{intensity ?? "unknown"}</span>
						{override ? (
							<span className="muted"> · manual{override.until ? ` until ${clock(override.until)}` : ""}</span>
						) : (
							<span className="muted"> · {formatIntensityReason(intensityReason)}</span>
						)}
					</dd>
				</div>
				<div>
					<dt>Agent slots</dt>
					<dd className="num">
						{slotsUsed} of {slots ?? "—"} in use
					</dd>
				</div>
			</dl>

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
																	<a href={href("projects", g.project, "issues", id)}>{id}</a>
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
					<ul className="list">
						{running.map((r) => (
							<li key={r.name}>
								<a className="row-link" href={href("runs", r.project, r.name)}>
									<span className="row-main">
										<span className="row-title">{r.agent}</span>
										<span className="row-sub">
											{r.project} · {r.trigger ?? "run"}
										</span>
									</span>
									<span className="row-side">
										<OutcomeBadge outcome="running" />
										<span className="num muted">{duration(r.started, null)}</span>
									</span>
								</a>
							</li>
						))}
					</ul>
				)}
			</section>

			<section>
				<div className="section-head">
					<h2>Latest runs</h2>
					<a href={href("runs")}>All runs</a>
				</div>
				{runs.data.length === 0 ? <p className="empty">No runs recorded yet. Runs appear here as soon as the daemon launches one.</p> : <RunList runs={runs.data.slice(0, 8)} />}
			</section>
		</div>
	)
}

export function RunList({ runs }: { runs: RunRow[] }) {
	return (
		<ul className="list">
			{runs.map((r) => (
				<li key={r.run_dir}>
					<a className="row-link" href={href("runs", r.project, r.name)}>
						<span className="row-main">
							<span className="row-title">{r.agent}</span>
							<span className="row-sub">
								{r.project} · {r.trig ?? "run"} · {ago(r.started)}
							</span>
						</span>
						<span className="row-side">
							<OutcomeBadge outcome={r.outcome} />
							<span className="num muted" title={costTitle(r.usage?.costUsd)}>{cost(r.usage?.costUsd)}</span>
						</span>
					</a>
				</li>
			))}
		</ul>
	)
}
