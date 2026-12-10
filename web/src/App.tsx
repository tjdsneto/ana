import { useCallback, useEffect, useRef, useState } from "react"
import { href, LiveProvider, useLive, useRoute } from "./lib"
import { Agents } from "./views/Agents"
import { Issue } from "./views/Issue"
import { Issues } from "./views/Issues"
import { Log } from "./views/Log"
import { Now } from "./views/Now"
import { Project } from "./views/Project"
import { Projects } from "./views/Projects"
import { Run } from "./views/Run"
import { Runs } from "./views/Runs"

const TABS = [
	["now", "Now"],
	["issues", "Issues"],
	["projects", "Projects"],
	["agents", "Agents"],
	["runs", "Runs"],
	["log", "Log"],
] as const

const TAB_IDS = new Set<string>(TABS.map(([id]) => id))

function Shell() {
	const route = useRoute()
	const { connected } = useLive()
	const [view, project, sectionOrName, issueOrExtra, issueId] = route
	const activeTab = view === "templates" ? "agents" : view && TAB_IDS.has(view) ? view : "now"
	const tabsRef = useRef<HTMLElement>(null)
	const [fade, setFade] = useState({ left: false, right: false })

	const updateFade = useCallback(() => {
		const el = tabsRef.current
		if (!el) return
		const left = el.scrollLeft > 2
		const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 2
		setFade((prev) => (prev.left === left && prev.right === right ? prev : { left, right }))
	}, [])

	useEffect(() => {
		const nav = tabsRef.current
		if (!nav) return
		const active = nav.querySelector<HTMLElement>('[aria-current="page"]')
		if (active) {
			const navRect = nav.getBoundingClientRect()
			const tabRect = active.getBoundingClientRect()
			const pad = 28
			if (tabRect.left < navRect.left + pad) {
				nav.scrollLeft -= navRect.left + pad - tabRect.left
			} else if (tabRect.right > navRect.right - pad) {
				nav.scrollLeft += tabRect.right - (navRect.right - pad)
			}
		}
		updateFade()
	}, [activeTab, updateFade])

	useEffect(() => {
		const nav = tabsRef.current
		if (!nav) return
		updateFade()
		const observer = new ResizeObserver(updateFade)
		observer.observe(nav)
		window.addEventListener("resize", updateFade)
		return () => {
			observer.disconnect()
			window.removeEventListener("resize", updateFade)
		}
	}, [updateFade])

	let page
	if (view === "runs" && project && sectionOrName) page = <Run project={project} name={sectionOrName} />
	else if (view === "runs") page = <Runs />
	else if (view === "issues" && project && sectionOrName) page = <Issue project={project} id={sectionOrName} />
	else if (view === "issues") page = <Issues />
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
					<nav
						ref={tabsRef}
						className={`tabs${fade.left ? " tabs-fade-left" : ""}${fade.right ? " tabs-fade-right" : ""}`}
						aria-label="Views"
						onScroll={updateFade}
					>
						{TABS.map(([id, label]) => (
							<a key={id} href={href(id)} className="tab" aria-current={activeTab === id ? "page" : undefined}>
								{label}
							</a>
						))}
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
