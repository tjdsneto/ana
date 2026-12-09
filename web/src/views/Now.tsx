import type { Now as NowData, RunRow } from "../api"
import { post } from "../api"
import { ago, clock, cost, costTitle, duration, href, OutcomeBadge, Problem, Skeleton, useData } from "../lib"
import { useState } from "react"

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
	if (now.error || runs.error) return <Problem error={now.error ?? runs.error ?? "unknown error"} />
	if (!now.data || !runs.data) return <Skeleton rows={6} />

	const { intensity, intensityReason, override, slots, slotsUsed, last24h, running, needsLook } = now.data
	const bad = needsLook.filter((r) => !hidden.includes(r.run_dir))

	async function look(dirs: string[]): Promise<void> {
		setLookError(null)
		setHidden((current) => [...current, ...dirs])
		try {
			await post("/api/runs/look", { runDirs: dirs })
		} catch (err) {
			setHidden((current) => current.filter((dir) => !dirs.includes(dir)))
			setLookError(err instanceof Error ? err.message : "could not mark looked")
		}
	}

	return (
		<div className="stack">
			<section className={`verdict ${bad.length ? "verdict-bad" : "verdict-ok"}`} aria-live="polite">
				<h1>{bad.length ? `${bad.length} ${bad.length === 1 ? "run needs" : "runs need"} a look` : "All clear"}</h1>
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

			{bad.length > 0 && (
				<section>
					<div className="section-head">
						<h2>Needs a look</h2>
						<button type="button" className="button-quiet" onClick={() => look(bad.map((r) => r.run_dir))}>
							All looked
						</button>
					</div>
					{lookError && <p className="problem">{lookError}</p>}
					<LookList runs={bad} onLook={(run) => look([run.run_dir])} />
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

export function LookList({ runs, onLook }: { runs: RunRow[]; onLook: (run: RunRow) => void }) {
	return (
		<ul className="list">
			{runs.map((r) => (
				<li key={r.run_dir} className="row-with-action">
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
					<button type="button" className="button-quiet" onClick={() => onLook(r)}>
						Looked
					</button>
				</li>
			))}
		</ul>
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
