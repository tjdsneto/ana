import type { ProjectChangelog } from "../api"
import { href, Problem, Skeleton, useData } from "../lib"

export function ChangelogContent({ name, data }: { name: string; data: ProjectChangelog }) {
	const blurb = (
		<p className="pane-blurb">
			Plain-language log of finished work in <code>.ana/changelog.md</code>, grouped by ISO week, newest first.
		</p>
	)

	if (!data.present) {
		return (
			<div className="stack-tight">
				{blurb}
				<p className="empty">
					No changelog yet. Finished items appear in <code>.ana/changelog.md</code> when the shipper publishes them. Closing an item by hand reminds you to add its line.
				</p>
			</div>
		)
	}

	return (
		<div className="stack">
			<div className="stack-tight">
				{blurb}
				{data.problems.length > 0 && (
					<div className="notice-warn" role="status">
						<strong>
							{data.problems.length === 1
								? "Skipped 1 malformed line in .ana/changelog.md:"
								: `Skipped ${data.problems.length} malformed lines in .ana/changelog.md:`}
						</strong>
						<ul className="notice-list">
							{data.problems.map((p) => (
								<li key={`${p.line}-${p.text}`}>
									<span className="mono small">line {p.line}</span> — {p.reason}: <code>{p.text}</code>
								</li>
							))}
						</ul>
					</div>
				)}
				{data.weeks.length === 0 && (
					<p className="empty">
						<code>.ana/changelog.md</code> has no valid entries yet. Completed items are added under their ISO week when they ship.
					</p>
				)}
			</div>
			{data.weeks.map((week) => (
				<section key={week.week} className="stack-tight">
					<h3>{week.week}</h3>
					<ul className="list">
						{week.entries.map((entry, idx) => (
							<li key={`${entry.date}-${entry.itemId}-${idx}`}>
								<a className="row-link" href={href("projects", name, "issues", entry.itemId)}>
									<span className="row-main">
										<span className="row-title row-title-wrap">{entry.text}</span>
										<span className="row-sub">{entry.date}</span>
									</span>
									<span className="row-side">
										<span className="mono muted small">{entry.itemId}</span>
									</span>
								</a>
							</li>
						))}
					</ul>
				</section>
			))}
		</div>
	)
}

export function ChangelogPane({ name }: { name: string }) {
	const changelog = useData<ProjectChangelog>(`/api/projects/${encodeURIComponent(name)}/changelog`)
	if (changelog.error) return <Problem error={changelog.error} />
	if (!changelog.data) return <Skeleton rows={6} />
	return <ChangelogContent name={name} data={changelog.data} />
}
