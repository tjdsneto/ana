import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import { assertMainCheckout } from "./config.js"

const temps: string[] = []

function makeTempDir(): string {
	const dir = mkdtempSync(join(tmpdir(), "ana-config-test-"))
	temps.push(dir)
	return dir
}

afterEach(() => {
	while (temps.length > 0) {
		const dir = temps.pop()
		if (dir) rmSync(dir, { recursive: true, force: true })
	}
})

describe("assertMainCheckout", () => {
	it("allows a main checkout where .git is a directory", () => {
		const dir = makeTempDir()
		mkdirSync(join(dir, ".git"))
		expect(() => assertMainCheckout(dir)).not.toThrow()
	})

	it("allows a directory without .git", () => {
		const dir = makeTempDir()
		expect(() => assertMainCheckout(dir)).not.toThrow()
	})

	it("throws naming the main checkout when .git is a worktree file", () => {
		const dir = makeTempDir()
		writeFileSync(join(dir, ".git"), "gitdir: /Users/tjdsneto/projects/ana/.git/worktrees/0202\n")
		expect(() => assertMainCheckout(dir)).toThrow(/main checkout.*\/Users\/tjdsneto\/projects\/ana/)
	})
})
