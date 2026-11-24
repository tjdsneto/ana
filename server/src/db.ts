import { readdirSync, readFileSync } from "node:fs"
import { join, resolve } from "node:path"
import pg from "pg"

export type Db = pg.Pool

export const MIGRATIONS_DIR = resolve(import.meta.dirname, "..", "migrations")
export const CHANNEL = "ana"

export function connect(url: string): Db {
	return new pg.Pool({ connectionString: url, max: 5 })
}

// Apply every migrations/*.sql not yet applied, in file-name order, each in its own transaction.
export async function migrate(db: Db, dir = MIGRATIONS_DIR): Promise<string[]> {
	await db.query("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied timestamptz NOT NULL DEFAULT now())")
	const done = new Set((await db.query<{ name: string }>("SELECT name FROM schema_migrations")).rows.map((r) => r.name))
	const applied: string[] = []
	for (const name of readdirSync(dir).filter((f) => f.endsWith(".sql")).sort()) {
		if (done.has(name)) continue
		const client = await db.connect()
		try {
			await client.query("BEGIN")
			await client.query(readFileSync(join(dir, name), "utf8"))
			await client.query("INSERT INTO schema_migrations (name) VALUES ($1)", [name])
			await client.query("COMMIT")
			applied.push(name)
		} catch (err) {
			await client.query("ROLLBACK")
			throw err
		} finally {
			client.release()
		}
	}
	return applied
}

export async function notify(db: Db, what: string): Promise<void> {
	await db.query("SELECT pg_notify($1, $2)", [CHANNEL, what])
}
