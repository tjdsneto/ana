import { readFileSync } from "node:fs"

export interface ModelPrice {
	input: number
	cacheRead?: number
	cacheWrite?: number
	output: number
}

export interface EnginePricing {
	// OpenAI / Codex reports `inputTokens` inclusive of `cacheReadTokens`; other engines split them.
	inputIncludesCacheRead?: boolean
	subscription?: boolean
	models: Record<string, ModelPrice>
}

export interface PricingTable {
	unit?: string
	engines: Record<string, EnginePricing>
}

const isRecord = (v: unknown): v is Record<string, unknown> => Boolean(v && typeof v === "object" && !Array.isArray(v))
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)

/** Load and validate the per-engine/model API pricing table, returning null when missing or unreadable. */
export function readPricing(path: string): PricingTable | null {
	let raw: unknown
	try {
		raw = JSON.parse(readFileSync(path, "utf8")) as unknown
	} catch {
		return null
	}
	if (!isRecord(raw) || !isRecord(raw.engines)) return null
	const engines: Record<string, EnginePricing> = {}
	for (const [engine, spec] of Object.entries(raw.engines)) {
		if (!isRecord(spec) || !isRecord(spec.models)) continue
		const models: Record<string, ModelPrice> = {}
		for (const [model, price] of Object.entries(spec.models)) {
			if (!isRecord(price)) continue
			const input = num(price.input)
			const output = num(price.output)
			if (input === null || output === null) continue
			models[model] = {
				input,
				output,
				...(num(price.cacheRead) !== null ? { cacheRead: num(price.cacheRead)! } : {}),
				...(num(price.cacheWrite) !== null ? { cacheWrite: num(price.cacheWrite)! } : {}),
			}
		}
		engines[engine] = {
			inputIncludesCacheRead: spec.inputIncludesCacheRead === true,
			subscription: spec.subscription === true,
			models,
		}
	}
	return { unit: typeof raw.unit === "string" ? raw.unit : undefined, engines }
}

/**
 * Fill an estimated `costUsd` (and `costEstimated: true`) from token counts and API prices when
 * the engine did not report a dollar cost. Recorded `costUsd` values are never overwritten.
 */
export function estimateUsageCost(
	usage: Record<string, unknown>,
	engine: string | null | undefined,
	model: string | null | undefined,
	pricing: PricingTable | null,
): Record<string, unknown> {
	if (num(usage.costUsd) !== null) return usage
	if (!pricing || !engine || !model) return usage

	const inputTokens = num(usage.inputTokens) ?? 0
	const cacheCreationTokens = num(usage.cacheCreationTokens) ?? 0
	const cacheReadTokens = num(usage.cacheReadTokens) ?? 0
	const outputTokens = num(usage.outputTokens) ?? 0
	if (inputTokens + cacheCreationTokens + cacheReadTokens + outputTokens <= 0) return usage

	const enginePricing = pricing.engines[engine]
	const price = enginePricing?.models[model]
	if (!enginePricing || !price) return usage

	const uncachedInput = enginePricing.inputIncludesCacheRead ? Math.max(0, inputTokens - cacheReadTokens) : inputTokens
	const cacheReadRate = price.cacheRead ?? price.input
	const cacheWriteRate = price.cacheWrite ?? price.input
	const usd =
		(uncachedInput * price.input +
			cacheReadTokens * cacheReadRate +
			cacheCreationTokens * cacheWriteRate +
			outputTokens * price.output) /
		1_000_000
	return {
		...usage,
		costUsd: Math.round(usd * 1e6) / 1e6,
		costEstimated: true,
	}
}
