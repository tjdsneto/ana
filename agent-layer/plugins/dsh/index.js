/**
 * Cordis plugin: run ana's agent-guard before every DeepSeek Harness tool call.
 *
 * DeepSeek Harness has no hooks.json. `tools/pre-execute` sees each tool call before it
 * runs; this turns a write/edit/apply_patch/bash call into Claude Code's PreToolUse
 * payload, runs `agent-guard` (the one decision place), and maps a deny into a Cordis
 * `{ kind: 'deny', reason }`. Outside an autopilot run (`ANA_AGENT` unset) the guard
 * answers ask, never deny, so the call goes through as it does without the plugin.
 * Fail open: a missing guard, a timeout, or a bad reply never blocks a call.
 *
 * @module agent-guard-dsh
 */

import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'agent-guard'

const HERE = dirname(fileURLToPath(import.meta.url))
const TIMEOUT_MS = 10_000
const FALLBACK_REASON = 'ana rule: an autopilot agent may not change ana agents, ana skills, or this project\'s engine agents and skills.'

const EDIT_TOOLS = new Set(['write', 'edit', 'Write', 'Edit'])
const PATCH_HEADER = /^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$/gm

/**
 * Resolve the guard: AGENT_GUARD_BIN, else ana's claude agent-guard script.
 * @returns {string}
 */
export function resolveGuard() {
  return process.env.AGENT_GUARD_BIN || join(HERE, '..', 'claude', 'hooks', 'agent-guard')
}

/**
 * Run the Python guard with a Claude-shaped event on stdin. Resolves {} on any failure.
 * @param {string} guard
 * @param {object} event
 * @returns {Promise<any>}
 */
export function runGuard(guard, event) {
  return new Promise((done) => {
    let output = ''
    let settled = false
    let timer
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      done(value)
    }
    let child
    try {
      child = spawn(process.env.ANA_PYTHON || 'python3', [guard], { stdio: ['pipe', 'pipe', 'ignore'] })
    } catch {
      finish({})
      return
    }
    timer = setTimeout(() => {
      try { child.kill('SIGKILL') } catch {}
      finish({})
    }, TIMEOUT_MS)
    child.stdout?.on('data', (chunk) => { output += String(chunk) })
    child.on('error', () => finish({}))
    child.on('close', () => {
      if (!output.trim()) return finish({})
      try { finish(JSON.parse(output)) } catch { finish({}) }
    })
    try { child.stdin?.end(JSON.stringify(event)) } catch { finish({}) }
  })
}

/**
 * The Claude-shaped events for one DeepSeek Harness tool call. Empty when the call edits nothing.
 * @param {any} exec
 * @returns {object[]}
 */
export function toolEvents(exec) {
  if (!exec || !exec.name) return []
  const args = exec.arguments && typeof exec.arguments === 'object' ? exec.arguments : {}
  const cwd = process.cwd()
  if (EDIT_TOOLS.has(exec.name)) {
    const path = args.file_path ?? args.path ?? args.file ?? args.target_file
    if (typeof path !== 'string' || !path) return []
    const tool = String(exec.name).toLowerCase() === 'write' ? 'Write' : 'Edit'
    return [{ hook_event_name: 'PreToolUse', tool_name: tool, tool_input: { file_path: path }, cwd }]
  }
  if (exec.name === 'apply_patch') {
    const input = typeof args.input === 'string' ? args.input : ''
    const paths = []
    for (const match of input.matchAll(PATCH_HEADER)) paths.push(match[1])
    return paths.map((path) => ({
      hook_event_name: 'PreToolUse',
      tool_name: 'Edit',
      tool_input: { file_path: path },
      cwd,
    }))
  }
  if (exec.name === 'bash') {
    const command = args.command
    if (typeof command !== 'string') return []
    const workdir = typeof args.workdir === 'string' && args.workdir ? resolve(cwd, args.workdir) : cwd
    return [{ hook_event_name: 'PreToolUse', tool_name: 'Bash', tool_input: { command }, cwd: workdir }]
  }
  return []
}

/**
 * Ask agent-guard about one tool call. Resolves a deny reason, or undefined to allow.
 * @param {any} exec
 * @returns {Promise<string | undefined>}
 */
export async function denyReason(exec) {
  const guard = resolveGuard()
  if (!existsSync(guard)) return undefined
  for (const event of toolEvents(exec)) {
    const verdict = await runGuard(guard, event)
    const output = verdict?.hookSpecificOutput
    if (output?.permissionDecision === 'deny') {
      return output.permissionDecisionReason || FALLBACK_REASON
    }
  }
  return undefined
}

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 */
export function apply(ctx) {
  ctx.on('tools/pre-execute', async (exec, next) => {
    try {
      const reason = await denyReason(exec)
      if (reason) return { kind: 'deny', reason }
    } catch {
      // fail open
    }
    return next()
  })
}
