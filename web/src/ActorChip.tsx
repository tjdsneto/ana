import { REGISTRY_URL, type FiledRun, type SessionInfo } from "./api"
import type { Actor } from "./issueFacts"
import { ago, clock, href, useData } from "./lib"

// Who an issue names: an agent session, shown the way the inbox shows one, or an autopilot run.

const ICONS = {
	session: (
		<>
			<circle cx="8" cy="5" r="2.5" />
			<path d="M3 14v-1a5 5 0 0 1 10 0v1" />
		</>
	),
	run: (
		<>
			<circle cx="8" cy="8" r="5.5" />
			<path d="M8 4.5V8l2 1.5" />
		</>
	),
}

function Icon({ kind }: { kind: keyof typeof ICONS }) {
	return (
		<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
			{ICONS[kind]}
		</svg>
	)
}

const STATE_LABEL = { live: "Live", idle: "Idle", ended: "Ended" } as const

// What the chip says about the session's state, and the words under it when there is no record to show.
function sessionState(info: SessionInfo | null): { key: string; label: string; note: string | null } {
	if (!info) return { key: "loading", label: "…", note: null }
	if (info.status === "unreachable") return { key: "unknown", label: "Unknown", note: "The agent registry did not answer." }
	if (info.status === "unknown") return { key: "unknown", label: "Unknown", note: "Not in the agent registry." }
	return info.state ? { key: info.state, label: STATE_LABEL[info.state], note: null } : { key: "unknown", label: "Unknown", note: null }
}

// What the session was trying to do when it filed the issue. The body keeps the title; the registry's is used only
// while the session is still on that intent.
export interface FiledIntent {
	id: string
	title: string | null
}

export function SessionChipView({ id, engine, info, intent = null }: {
	id: string
	engine: string | null
	info: SessionInfo | null
	intent?: FiledIntent | null
}) {
	const state = sessionState(info)
	const name = info?.engine ?? engine
	const seen = info?.lastSeen ? `seen ${ago(info.lastSeen)}` : null
	const facts = [info?.model, seen].filter(Boolean).join(" · ")
	const goal = intent && (intent.title ?? (info?.intent?.id === intent.id ? info.intent.title : null))
	return (
		<div className="actor">
			<a
				className="actor-chip"
				href={`${REGISTRY_URL}/session/${encodeURIComponent(id)}`}
				target="_blank"
				rel="noreferrer"
				title={`Open session ${id} in the agent registry`}
			>
				<Icon kind="session" />
				{name && <span>{name}</span>}
				<span className="mono">{id.slice(0, 8)}</span>
				<span className="actor-state" data-state={state.key}>{state.label}</span>
			</a>
			{info?.title && <p className="actor-title">{info.title}</p>}
			{(facts || state.note) && <p className="actor-facts">{facts || state.note}</p>}
			{goal && <p className="actor-facts">While working on: <span className="actor-goal">{goal}</span></p>}
		</div>
	)
}

function SessionChip({ id, engine, intent }: { id: string; engine: string | null; intent: FiledIntent | null }) {
	const session = useData<SessionInfo>(`/api/sessions/${encodeURIComponent(id)}`)
	const failed: SessionInfo | null = session.error
		? { id, status: "unreachable", title: null, engine: null, model: null, state: null, project: null, lastSeen: null, intent: null }
		: null
	return <SessionChipView id={id} engine={engine} info={session.data ?? failed} intent={intent} />
}

export function RunChip({ actor, project, run }: { actor: Extract<Actor, { kind: "run" }>; project: string; run: FiledRun | null }) {
	const elsewhere = run && run.project !== project ? `in ${run.project}` : null
	const facts = [elsewhere, run?.model ?? run?.engine, clock(run?.started ?? actor.started)].filter(Boolean).join(" · ")
	const inside = (
		<>
			<Icon kind="run" />
			<span>{actor.agent}</span>
			{run && <span className="actor-state" data-state={run.outcome}>{run.outcome[0]!.toUpperCase() + run.outcome.slice(1)}</span>}
		</>
	)
	return (
		<div className="actor">
			{run ? (
				<a className="actor-chip" href={href("runs", run.project, run.name)} title={`Open run ${run.name}`}>{inside}</a>
			) : (
				<span className="actor-chip" title={actor.name}>{inside}</span>
			)}
			<p className="actor-facts">{facts}</p>
		</div>
	)
}

export function ActorChip({ actor, project, run = null, intent = null }: {
	actor: Actor
	project: string
	run?: FiledRun | null
	intent?: FiledIntent | null
}) {
	if (actor.kind === "session") return <SessionChip id={actor.id} engine={actor.engine} intent={intent} />
	if (actor.kind === "run") return <RunChip actor={actor} project={project} run={run} />
	return <>{actor.text}</>
}
