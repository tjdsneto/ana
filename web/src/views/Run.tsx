import { useState } from "react"
import { INBOX_URL, type RunDetail } from "../api"
import { clock, describeCost, duration, href, Markdown, OutcomeBadge, Problem, RunCost, Skeleton, tokens, useData } from "../lib"

function Copy({ text, label }: { text: string; label: string }) {
	const [done, setDone] = useState(false)
	return (
		<button
			type="button"
			className="button-quiet"
			onClick={() => {
				void navigator.clipboard.writeText(text).then(() => {
					setDone(true)
					window.setTimeout(() => setDone(false), 1500)
				})
			}}
		>
			{done ? "Copied" : label}
		</button>
	)
}

export function RunView({ r }: { r: RunDetail }) {
	const m = r.meta
	const u = m.usage ?? null
	const costInfo = describeCost(u, { engine: m.engine, model: m.model, outcome: r.outcome })
	const inbox = m.inboxPost && !m.inboxPost.startsWith("error") && !m.inboxPost.startsWith("skipped") ? m.inboxPost : null
	const resume = m.sessionId ? `cd ${r.runDir.split("/.ana/")[0]} && claude --resume ${m.sessionId}` : null

	return (
		<article className="stack">
			<nav className="crumbs" aria-label="Breadcrumb">
				<a href={href("runs")}>Runs</a> <span aria-hidden="true">/</span>{" "}
				<a href={href("projects", r.project)}>{r.project}</a>
			</nav>
			<header className="run-head">
				<div>
					<h1>{r.agent}</h1>
					<p className="muted">
						{m.trigger ?? "run"} · started {clock(m.started)} · <span className="mono">{r.name}</span>
					</p>
				</div>
				<OutcomeBadge outcome={r.outcome} />
			</header>

			{r.cause && (
				<p className="run-cause muted">
					<strong>{r.outcome === "lost" ? "Lost" : r.outcome === "finished" ? "Checkout changed" : "Failed"}</strong> — {r.cause}
				</p>
			)}
			<dl className="facts facts-wide">
				<div><dt>Duration</dt><dd className="num">{duration(m.started, m.ended)}</dd></div>
				<div>
					<dt>Cost</dt>
					<dd className="num">
						<RunCost usage={u} engine={m.engine} model={m.model} outcome={r.outcome} focusable />
						{costInfo.estimated && <span className="muted"> (estimated from tokens)</span>}
						{costInfo.missingKind === "no-tokens" && u && <span className="muted"> (no tokens recorded)</span>}
						{costInfo.missingKind === "unpriced-model" && <span className="muted"> (not reported; model unpriced)</span>}
					</dd>
				</div>
				<div><dt>Turns</dt><dd className="num">{u?.turns ?? "—"}</dd></div>
				<div><dt>Tokens</dt><dd className="num">{u ? `${tokens(u.outputTokens)} out · ${tokens(u.cacheReadTokens)} cached in` : "—"}</dd></div>
				<div><dt>Model</dt><dd className="mono">{m.model ?? "default"}</dd></div>
				<div><dt>Exit code</dt><dd className="num">{r.exitCode ?? "—"}</dd></div>
				<div>
					<dt>Issue</dt>
					<dd>
						{m.items && m.items.length
							? m.items.map((id, i) => (
									<span key={id}>
										{i > 0 && ", "}
										<a href={href("issues", r.project, id)}>{id}</a>
									</span>
								))
							: <span className="muted">none</span>}
					</dd>
				</div>
				<div>
					<dt>Inbox</dt>
					<dd>{inbox ? <a href={`${INBOX_URL}/e/${inbox}`} target="_blank" rel="noreferrer">{inbox}</a> : <span className="muted">{m.inboxPost ?? "not posted"}</span>}</dd>
				</div>
				{m.resumedFrom && (
					<div><dt>Resumed from</dt><dd><a href={href("runs", r.project, m.resumedFrom)} className="mono">{m.resumedFrom}</a></dd></div>
				)}
			</dl>

			<section>
				<h2>Report</h2>
				{r.report ? (
					<Markdown text={r.report} />
				) : r.result ? (
					<>
						<p className="muted">No report.md; this is the agent's final message.</p>
						<Markdown text={r.result} />
					</>
				) : (
					<p className="empty">{r.outcome === "running" ? "The agent has not written its report yet." : "The agent wrote no report and no final message. The error output below says why."}</p>
				)}
			</section>

			{r.report && r.result && (
				<details>
					<summary>Final message</summary>
					<Markdown text={r.result} />
				</details>
			)}
			<details open={!r.report && Boolean(r.stderrTail)}>
				<summary>Error output {r.stderrTail ? "" : "(empty)"}</summary>
				{r.stderrTail ? <pre className="code">{r.stderrTail}</pre> : <p className="empty">Nothing on stderr.</p>}
			</details>
			<details>
				<summary>Prompt</summary>
				{r.prompt ? <Markdown text={r.prompt} /> : <p className="empty">No prompt file.</p>}
			</details>
			<details>
				<summary>Session and meta</summary>
				<div className="stack-tight">
					{resume && (
						<div className="inline-code">
							<code>{resume}</code>
							<Copy text={resume} label="Copy resume command" />
						</div>
					)}
					<pre className="code">{JSON.stringify(m, null, 2)}</pre>
				</div>
			</details>
		</article>
	)
}

export function Run({ project, name }: { project: string; name: string }) {
	const run = useData<RunDetail>(`/api/runs/${encodeURIComponent(project)}/${encodeURIComponent(name)}`)
	if (run.error) return <Problem error={run.error} />
	if (!run.data) return <Skeleton rows={8} />
	return <RunView r={run.data} />
}
