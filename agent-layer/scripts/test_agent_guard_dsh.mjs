// Contract test for the DeepSeek Harness agent-guard adapter: its tools/pre-execute handler
// turns dsh tool calls into agent-guard decisions and maps a deny into a Cordis deny.
// Run with: node agent-layer/scripts/test_agent_guard_dsh.mjs
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const PLUGIN = resolve(HERE, '..', 'plugins', 'dsh', 'index.js')
const PREFIX = 'ana rule: an autopilot agent may not change'

const { apply, resolveGuard } = await import(pathToFileURL(PLUGIN).href)

const root = mkdtempSync(join(tmpdir(), 'ana-dsh-guard-'))
const saved = { cwd: process.cwd(), agent: process.env.ANA_AGENT, root: process.env.ANA_ROOT }
let failures = []
const check = (cond, msg) => { if (!cond) failures.push(msg) }

let handler
apply({ on(event, fn) { if (event === 'tools/pre-execute') handler = fn } })
check(typeof handler === 'function', 'apply did not register tools/pre-execute')

const guard = resolveGuard()
check(existsSync(guard) && guard.endsWith(join('plugins', 'claude', 'hooks', 'agent-guard')),
  `adapter does not resolve ana agent-guard: ${guard}`)

async function call(exec) {
  let nextCalled = false
  const result = await handler(exec, async () => {
    nextCalled = true
    return { kind: 'allow' }
  })
  return { result, nextCalled }
}

try {
  for (const dir of ['.ana/agents/worker', '.claude/skills/x', 'agent-layer/skills/x']) {
    mkdirSync(join(root, dir), { recursive: true })
  }
  writeFileSync(join(root, '.ana/agents/worker/agent.md'), 'orig\n')
  writeFileSync(join(root, '.claude/skills/x/SKILL.md'), 'orig\n')
  writeFileSync(join(root, 'agent-layer/skills/x/SKILL.md'), 'orig\n')
  process.chdir(root)
  process.env.ANA_ROOT = root

  const denyCases = [
    { name: 'write', arguments: { file_path: '.ana/agents/worker/agent.md', content: 'x' } },
    { name: 'edit', arguments: { file_path: '.claude/skills/x/SKILL.md', old_string: 'a', new_string: 'b' } },
    { name: 'write', arguments: { file_path: 'agent-layer/skills/x/SKILL.md', content: 'x' } },
    { name: 'apply_patch', arguments: { input: '*** Begin Patch\n*** Update File: .ana/agents/worker/agent.md\n@@\n-a\n+b\n*** End Patch\n' } },
    { name: 'bash', arguments: { command: 'ana agent set worker engine=claude' } },
    { name: 'bash', arguments: { command: 'autopilot agent install x' } },
    { name: 'bash', arguments: { command: "sed -i '' s/a/b/ .ana/agents/worker/agent.md" } },
  ]
  process.env.ANA_AGENT = 'worker'
  for (const exec of denyCases) {
    const { result, nextCalled } = await call(exec)
    check(result?.kind === 'deny', `not denied: ${JSON.stringify(exec)} => ${JSON.stringify(result)}`)
    check(typeof result?.reason === 'string' && result.reason.startsWith(PREFIX),
      `deny reason not agent-guard's: ${JSON.stringify(result)}`)
    check(!nextCalled, `deny case called next(): ${JSON.stringify(exec)}`)
  }

  const allowCases = [
    { name: 'bash', arguments: { command: 'cat .ana/agents/worker/agent.md' } },
    { name: 'edit', arguments: { file_path: '.ana/agents/worker/notes.md', old_string: 'a', new_string: 'b' } },
    { name: 'write', arguments: { file_path: '.ana/agents/worker/notes.md', content: 'x' } },
    { name: 'bash', arguments: { command: 'ana issue list' } },
    { name: 'apply_patch', arguments: { input: '*** Begin Patch\n*** Update File: .ana/agents/worker/notes.md\n@@\n-a\n+b\n*** End Patch\n' } },
  ]
  for (const exec of allowCases) {
    const { result, nextCalled } = await call(exec)
    check(nextCalled && result?.kind === 'allow', `harmless call blocked: ${JSON.stringify(exec)} => ${JSON.stringify(result)}`)
  }

  delete process.env.ANA_AGENT
  for (const exec of denyCases) {
    const { result, nextCalled } = await call(exec)
    check(nextCalled && result?.kind === 'allow',
      `outside a run the guard refused: ${JSON.stringify(exec)} => ${JSON.stringify(result)}`)
  }
} finally {
  process.chdir(saved.cwd)
  if (saved.agent === undefined) delete process.env.ANA_AGENT
  else process.env.ANA_AGENT = saved.agent
  if (saved.root === undefined) delete process.env.ANA_ROOT
  else process.env.ANA_ROOT = saved.root
  rmSync(root, { recursive: true, force: true })
}

for (const msg of failures) console.error(`FAIL: ${msg}`)
if (failures.length) process.exit(1)
console.log('ok: agent-guard dsh')
