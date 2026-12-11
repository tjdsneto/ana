import { defineConfig } from "vitest/config"

export default defineConfig({
	test: {
		include: ["server/src/**/*.test.ts", "web/src/**/*.test.ts", "web/src/**/*.test.tsx"],
		// The db tests share one database and reset it; run files one at a time.
		fileParallelism: false,
	},
})
