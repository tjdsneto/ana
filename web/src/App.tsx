import { href, LiveProvider, useLive, useRoute } from "./lib"
import { Agents } from "./views/Agents"
import { Log } from "./views/Log"
import { Now } from "./views/Now"
import { Project } from "./views/Project"
import { Projects } from "./views/Projects"
import { Run } from "./views/Run"
import { Runs } from "./views/Runs"

const TABS = [
	["now", "Now"],
	["projects", "Projects"],
	["agents", "Agents"],
	["runs", "Runs"],
	["log", "Log"],
] as const

function Shell() {
	const route = useRoute()
	const { connected } = useLive()
	const [view, project, sectionOrName, issueOrExtra, issueId] = route
	let page
	if (view === "runs" && project && sectionOrName) page = <Run project={project} name={sectionOrName} />
	else if (view === "runs") page = <Runs />
	else if (view === "agents" && project === "templates") page = <Agents tab="templates" />
	else if (view === "agents") page = <Agents tab="installed" />
	else if (view === "templates") page = <Agents tab="templates" />
	else if (view === "projects" && project && sectionOrName === "issues" && issueOrExtra) {
		page = <Project name={project} section="issues" focusId={issueOrExtra} />
	} else if (view === "projects" && project && sectionOrName === "agents" && issueOrExtra) {
		page = <Project name={project} section="agents" focusId={issueOrExtra} />
	} else if (view === "projects" && project) {
		page = <Project name={project} section={sectionOrName} focusId={issueId} />
	}
	else if (view === "projects") page = <Projects />
	else if (view === "log") page = <Log />
	else page = <Now />

	return (
		<>
			<header className="topbar">
				<div className="topbar-inner">
					<a className="brand" href={href("now")}>Autopilot</a>
					<nav className="tabs" aria-label="Views">
						{TABS.map(([id, label]) => {
							const active = (view ?? "now") === id || (id === "agents" && view === "templates")
							return (
								<a key={id} href={href(id)} className="tab" aria-current={active ? "page" : undefined}>
									{label}
								</a>
							)
						})}
					</nav>
					<span className={`live ${connected ? "live-on" : "live-off"}`} title={connected ? "Live: updates as the daemon writes" : "Not connected; retrying"}>
						<span className="live-dot" aria-hidden="true" />
						<span className="live-label">{connected ? "Live" : "Offline"}</span>
					</span>
				</div>
			</header>
			<main className="page">{page}</main>
		</>
	)
}

export function App() {
	return (
		<LiveProvider>
			<Shell />
		</LiveProvider>
	)
}
