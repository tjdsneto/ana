// Reading an issue's frontmatter values for its page: which dependency a reason belongs to, and who a `filedBy`,
// `coordinatedBy` or `takenBy` names. Text that fits no known form is returned as written, never dropped.

export interface DependencyReasons {
	byId: Map<string, string>
	// What names no dependency of this issue.
	rest: string | null
}

// The documented form is `0012: needs its parser; 0015: edits the same table`. Most files write it freely:
// `0634 measures the pilot graders; 0625 adds the motion measures`. A piece that starts with no id goes on with
// the piece before it, since a reason may hold a semicolon of its own.
export function dependencyReasons(text: string | undefined, ids: readonly string[]): DependencyReasons {
	const byId = new Map<string, string>()
	const rest: string[] = []
	let current: string | null = null
	const add = (id: string | null, piece: string): void => {
		if (id === null) rest.push(piece)
		else byId.set(id, byId.has(id) ? `${byId.get(id)}; ${piece}` : piece)
	}
	for (const raw of (text ?? "").split(";")) {
		const piece = raw.trim()
		if (!piece) continue
		const id = piece.match(/^\d{4}\b/)?.[0]
		if (!id) {
			add(current, piece)
			continue
		}
		current = ids.includes(id) ? id : null
		const after = piece.slice(4)
		// `0634: …` and `0634 measures …` read on from the row's own id; `0634's …` and `0634 and 0635 …` need it.
		const readsOn = /^\s*:/.test(after) || (/^\s/.test(after) && !/^\s+(?:and|or|&)\s/.test(after))
		const reason = after.replace(/^\s*:?\s*/, "")
		if (current && readsOn && !reason) continue
		add(current, current && readsOn ? reason : piece)
	}
	const left = rest.length > 0 ? rest.join("; ") : null
	// With one dependency there is one thing the text can be about.
	if (left && byId.size === 0 && ids.length === 1) return { byId: new Map([[ids[0]!, left]]), rest: null }
	return { byId, rest: left }
}

export type Actor =
	| { kind: "session"; id: string; engine: string | null }
	| { kind: "run"; name: string; agent: string; started: string }
	| { kind: "text"; text: string }

const UUID_RE = /^(?:bc-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// `claude:<session id>`, a bare session id, `run:<run name>` or a bare run name.
export function parseActor(value: string | undefined): Actor | null {
	const text = value?.trim()
	if (!text) return null
	const run = text.match(/^(?:run:)?((\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-([a-z0-9][a-z0-9-]*))$/)
	if (run) {
		const [, name = "", y, mo, d, h, mi, s, agent = ""] = run
		return { kind: "run", name, agent, started: `${y}-${mo}-${d}T${h}:${mi}:${s}` }
	}
	const named = text.match(/^([a-z][a-z0-9_-]*):([A-Za-z0-9][A-Za-z0-9_-]{5,79})$/)
	if (named && named[1] !== "run") return { kind: "session", id: named[2]!, engine: named[1]! }
	if (UUID_RE.test(text)) return { kind: "session", id: text, engine: null }
	return { kind: "text", text }
}

// `ana issue new` writes the intent's title in the body's Found via line, so it outlives the registry's record.
export function intentTitle(body: string, intentId: string | undefined): string | null {
	const id = intentId?.trim()
	if (!id) return null
	for (const [, title, found] of body.matchAll(/under the intent "([^\n]+?)" \((tp-[a-z0-9]+)\)/g)) {
		if (found === id) return title!
	}
	return null
}

const plain = (text: string): string => text.replace(/[`*_\\]/g, "").replace(/\s+/g, " ").trim().toLowerCase()

// The body opens with `# NNNN — <title>`, which the page's own heading already says. A heading that says anything
// else stays.
export function bodyWithoutTitle(body: string, id: string, title: string | undefined): string {
	const found = body.match(/^\s*# +([^\n]+)\n?/)
	if (!found || !title) return body
	const heading = found[1]!.replace(new RegExp(`^${id}\\s*[—–:-]\\s*`), "")
	return plain(heading) === plain(title) ? body.slice(found[0].length).replace(/^\s*\n/, "") : body
}

// A list after a blank line, up to the first blank line that no item or indented text follows.
const LIST_RE = /^\s*\n(?:[-*+]|\d+[.)])[ \t][\s\S]*?(?=\n[ \t]*\n(?![ \t]|[-*+][ \t]|\d+[.)][ \t])|\n#|\n\*\*[A-Z][^*\n]*:\*\*|\s*$)/

// The `**Summary:**` paragraph, which says what the issue is, and the body without it. It ends at a blank line,
// a heading, or the next bold field on a line of its own; one that ends in a colon goes on with the list it opens.
export function splitSummary(body: string): { summary: string | null; rest: string } {
	const found = body.match(/(?:^|\n)\*\*Summary:\*\*[ \t]*(\S[\s\S]*?)(?=\n[ \t]*\n|\n#|\n\*\*[A-Z][^*\n]*:\*\*|\s*$)/)
	if (!found || found.index === undefined) return { summary: null, rest: body }
	const before = body.slice(0, found.index)
	const after = body.slice(found.index + found[0].length)
	const list = found[1]!.trimEnd().endsWith(":") ? after.match(LIST_RE)?.[0] : undefined
	return { summary: `${found[1]!.trim()}${list ?? ""}`, rest: `${before}${after.slice(list?.length ?? 0)}`.replace(/^\s*\n/, "") }
}
