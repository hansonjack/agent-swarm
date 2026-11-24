// 策略 C 弹性扩缩 CLI（docs/parallel-throughput-proposal.md §5.3）+ 并行观测（§5.8）。
//
// 并行单位 = agent（执行上下文），不是客户端。目标：就绪即被领、领了即并行、不够即扩、闲了即缩。
// 本模块是宿主侧控制器，只读 board 事实做决策；**所有写操作走现有脚本/claim 引擎**：
//   - 扩容 = 用 injectViaCli burst spawn「无头 CLI worker」，worker 自己跑
//     `enter --role worker --claim --pick random --follow` 认领（claim 引擎锁内校验并发）。
//   - 缩容 = worker 自然退出（连续 K=3 timeout / no_tasks / run_limit），不主动杀。
//   - 桌面客户端不自动扩（扇出是协调者原生 sub-agent 的职责，见 worker-fanout.md）；这里只统计扇出率。
//
// 硬约束：只扩「已验证 CLI」；单客户端 ≤ cli_hard_cap；全局 ≤ global_max_agents；
// 单轮 ≤ burst；两次扩容 ≥ cooldown；与 watchdog/竞选注入器共享 inject-lock 防双 spawn。
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'

import { loadConfig } from './config.js'
import { resolveHome, runSkill, findSkillRoot } from './swarm.js'
import { injectViaCli } from './drivers.js'
import { readCliChecks } from './cli-check.js'
import { acquireInjectLock, releaseInjectLock, injectLockState } from './inject-lock.js'

const read = async (f) => { try { return JSON.parse(await fs.readFile(f, 'utf8')) } catch { return null } }
const readdir = async (d) => { try { return await fs.readdir(d) } catch { return [] } }
const norm = (v) => String(v || '').trim().toLowerCase().replaceAll('_', '-')

// worker 运行上限（代码所有）：做完即回任务市场领下一单（pull 循环），到上限/无活自然退出。
export const WORKER_MAX_TASKS = 8
export const WORKER_RUN_MINUTES = 30
const MAX_PROJECTS_PER_TICK = 8
const OPEN_STATUSES = ['ready', 'claimed', 'in_progress', 'review']

const STATS = {
  runs: 0, last_run_at: null, last_duration_ms: 0,
  spawned: 0, skipped_disabled: 0, skipped_cooldown: 0, skipped_lock: 0,
  skipped_no_deficit: 0, errors: 0, last_burst_at: null, last_deficit: 0,
  verifiers_dispatched: 0, materialize_nudges: 0,
  readiness_promoted: 0, readiness_projects: 0, bottlenecks_seen: 0,
}
let LAST_BURST = 0
export function readAutoscalerStats() {
  return { ...STATS, lock: injectLockState() }
}

// 就绪刷新节流（代码所有）：每项目最多每 30s 扫一次，避免每 tick 起 python 进程。
export const REFRESH_COOLDOWN_MS = 30000

// ---- 纯函数（可单测）----

/** deficit = max(0, min(ready+margin, global_max, budget) − 当前上下文数 C)。 */
export function computeDeficit({ ready, contexts, globalMax, margin, budget }) {
  const target = Math.min(Number(ready || 0) + Number(margin || 0), Number(globalMax), Number(budget))
  return Math.max(0, target - Number(contexts || 0))
}

/** 某 CLI 客户端还能扩几个：hard_cap − 当前活跃（容量可由宿主提到 hard_cap）。 */
export function clientSpawnRoom({ active, hardCap }) {
  return Math.max(0, Number(hardCap) - Number(active || 0))
}

/** 选一个不与现有 worker 冲突的槽位 N（A-<client>-auto-wN）。 */
export function nextWorkerSlot(existingAgentIds, client) {
  const c = norm(client)
  const re = new RegExp(`^A-${c}-[a-z0-9-]*-w(\\d+)$`)
  let max = 0
  for (const id of existingAgentIds || []) {
    const m = re.exec(String(id || ''))
    if (m) max = Math.max(max, parseInt(m[1], 10))
  }
  return max + 1
}

export function workerAgentId(client, slot) {
  return `A-${norm(client)}-auto-w${slot}`
}

// ---- board 事实（只读文件，文件权威）----

/** 读一个项目的并行事实：ready/open 任务数、活跃上下文 C、每客户端活跃数、协调者。 */
export async function readProjectFacts(home, projectId, staleSeconds = 900) {
  const pdir = path.join(home, 'projects', projectId)
  const project = await read(path.join(pdir, 'PROJECT.json'))
  if (!project) return null
  const now = Date.now()
  const agentFiles = (await readdir(path.join(pdir, 'agents'))).filter((f) => f.endsWith('.json'))
  const active = []
  const byClient = {}
  const coordinators = {}
  for (const f of agentFiles) {
    const doc = await read(path.join(pdir, 'agents', f))
    if (!doc || doc.status !== 'active') continue
    const seen = Date.parse(doc.last_seen || '')
    if (!Number.isFinite(seen) || now - seen >= staleSeconds * 1000) continue
    const client = norm(doc.client)
    active.push(doc)
    byClient[client] = (byClient[client] || 0) + 1
    const role = (doc.metadata && doc.metadata.role) || 'coordinator'
    if (role === 'coordinator' && !coordinators[client]) coordinators[client] = doc.agent_id
  }
  let ready = 0
  let open = 0
  const taskFiles = (await readdir(path.join(pdir, 'board', 'tasks'))).filter((f) => f.endsWith('.json'))
  for (const f of taskFiles) {
    const t = await read(path.join(pdir, 'board', 'tasks', f))
    if (!t) continue
    if (OPEN_STATUSES.includes(t.status)) open += 1
    if (t.status === 'ready' && !t.claim) ready += 1
  }
  return {
    project_id: projectId,
    election_phase: (project.election && project.election.phase) || 'none',
    goal: String(project.name || (project.goal && project.goal.statement) || '').trim(),
    created_by: project.created_by || null,
    ready, open,
    contexts: active.length,
    byClient, coordinators,
    agent_ids: active.map((a) => a.agent_id),
  }
}

/** 把某客户端容量提到 cap（写 swarm.config.json defaults.client_capacity，只升不降）。 */
export async function raiseClientCapacity(home, client, cap) {
  const file = path.join(home, 'swarm.config.json')
  let doc = {}
  try { const parsed = JSON.parse(await fs.readFile(file, 'utf8')); if (parsed && typeof parsed === 'object') doc = parsed } catch { /* 新建 */ }
  if (!doc.defaults || typeof doc.defaults !== 'object') doc.defaults = {}
  if (!doc.defaults.client_capacity || typeof doc.defaults.client_capacity !== 'object') doc.defaults.client_capacity = {}
  const key = norm(client)
  const current = Number(doc.defaults.client_capacity[key]) || 0
  if (cap <= current) return current
  doc.defaults.client_capacity[key] = cap
  await fs.mkdir(home, { recursive: true }).catch(() => {})
  const temp = `${file}.${process.pid}.tmp`
  await fs.writeFile(temp, JSON.stringify(doc, null, 2) + '\n', 'utf8')
  await fs.rename(temp, file)
  return cap
}

/** 生成无头 CLI worker 的 pull 循环 prompt（worker 自己 enter 认领，claim 引擎校验并发）。 */
export function buildWorkerPrompt({ workerId, parent, client, projectId, goal, skillRoot, home, maxTasks, runMinutes }) {
  const safeGoal = String(goal || '').replace(/\s+/g, ' ').trim()
  return [
    `你是蜂群 worker（宿主 autoscaler 弹性派生，pull 模式）。你的唯一职责：从共享任务板认领任务、真正完成、提交交付，然后立刻回任务市场领下一单，直到没有可领任务或达到上限。不要规划、不要创建/修改任务、不要手改 board/、不要验证自己的任务。`,
    `身份：worker=${workerId} parent=${parent || '-'} client=${client} project=${projectId}`,
    `skill 根目录=${skillRoot}；swarm home=${home}（非默认才加 --home）。目标原文：${safeGoal}`,
    `第一步（立即执行）：`,
    `cd ${skillRoot}`,
    `python scripts/discover_project.py enter --goal-text "${safeGoal}" --agent ${workerId} --role worker --parent-agent ${parent || workerId} --client ${client} --capabilities implementation,testing,verification --follow 60 --claim --pick random --jitter-ms 300 --json`,
    `命中任务（data.claimed.task_id）→ claim_task.py start → 执行（产物写 artifacts/、测试证据写 tests/）→ 长任务每 <=600s renew → validate_delivery.py submit → submit 成功即释放 claim，立刻回到 enter 领下一单（pull 循环，不要原地等验收）。`,
    `停止条件：连续 3 轮 wait_status=timeout/no_tasks/all_claimed/blocked；或完成 ${maxTasks} 单；或约 ${runMinutes} 分钟；或 LEASE_LOST/PROJECT_ARCHIVED/CLIENT_CAPACITY_EXCEEDED/项目 completed。`,
    `结束前必须过 session-guard --assert；项目未完成就继续 follow/认领，不许任务做完就默默结束。高风险任务必须别的 Agent 验证。`,
  ].join('\n')
}

// ---- 主 loop ----

// ---- 验证流水线 / 物化 nudge 参数（代码所有）----
export const VERIFY_STALL_MS = 120000      // 交付 submitted 超过 2 分钟无人验证 → 分派独立验证者
export const VERIFY_PER_TICK = 2           // 单轮最多分派的验证者
export const VERIFY_COOLDOWN_MS = 180000   // 同一交付两次分派间隔
export const VERIFY_LIMIT = 3              // 同一交付最多分派次数
export const MATERIALIZE_COOLDOWN_MS = 120000 // 同一项目两次物化 nudge 间隔
export const MATERIALIZE_LIMIT = 6

async function readControllerState(dir) {
  try { return JSON.parse(await fs.readFile(path.join(dir, 'controller.json'), 'utf8')) } catch { return {} }
}
async function writeControllerState(dir, state) {
  try {
    await fs.mkdir(dir, { recursive: true })
    const file = path.join(dir, 'controller.json')
    const temp = `${file}.${process.pid}.tmp`
    await fs.writeFile(temp, JSON.stringify(state, null, 2), 'utf8')
    await fs.rename(temp, file)
  } catch { /* 状态写失败不影响本轮 */ }
}

/** 读项目交付：只取 submitted（待验证）。 */
export async function readSubmittedDeliveries(home, projectId) {
  const dir = path.join(home, 'projects', projectId, 'delivery')
  const files = (await readdir(dir)).filter((f) => f.endsWith('.json'))
  const out = []
  for (const f of files) {
    const d = await read(path.join(dir, f))
    if (d && d.status === 'submitted') out.push(d)
  }
  return out
}

/** 独立验证者 prompt（验证指定交付，非交付者本人）。 */
export function buildVerifierPrompt({ verifierId, client, deliveryId, taskId, projectId, skillRoot, home }) {
  return [
    `你是蜂群独立验证者（宿主验证流水线分派）。只验证这一单交付，不认领执行任务、不规划、不改 board。`,
    `身份：verifier=${verifierId} client=${client} project=${projectId}；skill 根目录=${skillRoot}；home=${home}。`,
    `立即执行：`,
    `cd ${skillRoot}`,
    `python scripts/validate_delivery.py show --delivery ${deliveryId} --json   # 先读交付与验收标准`,
    `逐条核对 acceptance[].evidence 是否真实可复现（路径/行锚/sha256/exit_code/测试命令）；必要时复跑测试取证。`,
    `证据充分且满足验收 → python scripts/validate_delivery.py verify --delivery ${deliveryId} --by ${verifierId} --json`,
    `不满足 → python scripts/validate_delivery.py reject --delivery ${deliveryId} --by ${verifierId} --reason "<具体哪条验收缺什么证据>" --json`,
    `你不是交付者本人，禁止自验；高风险交付必须独立复核。完成后即退出，不领其它任务。`,
  ].join('\n')
}

/** 选一个已验证 CLI 客户端做验证者：优先与交付者不同的客户端（独立性）。 */
export function pickVerifierClient(cliClients, submitterClient, facts, hardCap) {
  const submitter = norm(submitterClient || '')
  const ordered = [...cliClients].sort((a, b) => {
    const aDiff = a.id !== submitter ? 0 : 1
    const bDiff = b.id !== submitter ? 0 : 1
    return aDiff - bDiff
  })
  for (const cli of ordered) {
    const active = facts.byClient[cli.id] || 0
    if (clientSpawnRoom({ active, hardCap }) > 0) return cli
  }
  return null
}

/** 验证流水线分派（§5.5）：submitted 交付停滞 → spawn 独立验证者（其他客户端优先）。 */
export async function dispatchVerifiers({ root, dir, config, p, now, state, skillRoot }) {
  const checks = readCliChecks(dir)
  const cliClients = Object.entries(config.clients || {})
    .filter(([, c]) => c.method === 'cli' && c.enabled && c.launch && c.launch.command)
    .filter(([id]) => { const e = (checks.checks || {})[id]; return e && e.ok })
    .map(([id, c]) => ({ id: norm(id), config: c }))
  if (!cliClients.length || !skillRoot) return []
  const hardCap = p.cli_hard_cap || 8
  const dispatched = []
  const names = (await readdir(path.join(root, 'projects'))).slice(0, MAX_PROJECTS_PER_TICK * 3)
  for (const id of names) {
    if (dispatched.length >= VERIFY_PER_TICK) break
    const facts = await readProjectFacts(root, id, 900)
    if (!facts || !['execution', 'integrating'].includes(facts.election_phase)) continue
    const deliveries = await readSubmittedDeliveries(root, id)
    for (const d of deliveries) {
      if (dispatched.length >= VERIFY_PER_TICK) break
      const submittedAt = Date.parse(d.submitted_at || '')
      if (!Number.isFinite(submittedAt) || now - submittedAt < VERIFY_STALL_MS) continue
      const key = `${id}:verify:${d.delivery_id}`
      const rec = state[key] || { count: 0, last_at: 0 }
      if (rec.count >= VERIFY_LIMIT) continue
      if (now - Number(rec.last_at || 0) < VERIFY_COOLDOWN_MS) continue
      // 提交者客户端：从 agent 记录解析（验证者优先选不同客户端，独立性最好）。
      const submitterDoc = await read(path.join(root, 'projects', id, 'agents', (d.agent_id || '') + '.json'))
      const submitterClient = (submitterDoc && submitterDoc.client) || ''
      const cli = pickVerifierClient(cliClients, submitterClient, facts, hardCap)
      if (!cli) continue
      const slot = nextWorkerSlot(facts.agent_ids.concat(dispatched.map((x) => x.agent_id)), cli.id)
      const verifierId = `A-${cli.id}-verify-w${slot}`
      const active = facts.byClient[cli.id] || 0
      try { await raiseClientCapacity(root, cli.id, Math.min(hardCap, active + 1)) } catch { continue }
      const prompt = buildVerifierPrompt({
        verifierId, client: cli.id, deliveryId: d.delivery_id, taskId: d.task_id,
        projectId: id, skillRoot, home: root,
      })
      try {
        const r = await injectViaCli(cli.config, prompt, {
          workdir: root, clientId: cli.id, traceId: `verify-${now}`, launchId: `verify-${id}-${d.delivery_id}`,
        })
        dispatched.push({ project: id, client: cli.id, agent_id: verifierId, delivery: d.delivery_id, task: d.task_id, pid: r.pid || null })
        facts.agent_ids.push(verifierId)
        facts.byClient[cli.id] = (facts.byClient[cli.id] || 0) + 1
        state[key] = { count: rec.count + 1, last_at: now }
        STATS.verifiers_dispatched = (STATS.verifiers_dispatched || 0) + 1
      } catch { STATS.errors += 1 }
    }
  }
  return dispatched
}

/** 物化 nudge（§5.4）：就绪任务不足以喂饱上下文（ready<C）且 open<上限 → 催协调者继续拆任务。 */
export async function nudgeMaterialization({ root, dir, config, p, now, state }) {
  const maxOpen = p.max_open_tasks || 60
  const nudged = []
  const names = (await readdir(path.join(root, 'projects'))).slice(0, MAX_PROJECTS_PER_TICK * 3)
  for (const id of names) {
    const facts = await readProjectFacts(root, id, 900)
    if (!facts || !['execution', 'integrating'].includes(facts.election_phase)) continue
    // 就绪不足以喂饱现有上下文，且还有背压余量 → 需要更多 ready 任务。
    if (!(facts.ready < facts.contexts && facts.open < maxOpen)) continue
    const key = `${id}:materialize`
    const rec = state[key] || { count: 0, last_at: 0 }
    if (rec.count >= MATERIALIZE_LIMIT) continue
    if (now - Number(rec.last_at || 0) < MATERIALIZE_COOLDOWN_MS) continue
    // 找协调者客户端（planner_client 优先），重投同一段 goal 让它继续规划/物化。
    const project = await read(path.join(root, 'projects', id, 'PROJECT.json'))
    const plannerClient = norm((project && (project.planner_client || project.created_by_client)) || '')
    const target = Object.entries(config.clients || {}).find(([cid, c]) =>
      c.method === 'cli' && c.enabled && c.launch && c.launch.command &&
      (norm(cid) === plannerClient || !plannerClient))
    if (!target) continue
    const [cid, client] = target
    const goal = facts.goal
    if (!goal) continue
    try {
      await injectViaCli(client, `/agent-swarm ${goal}`, {
        workdir: root, clientId: norm(cid), traceId: `materialize-${now}`, launchId: `materialize-${id}`,
      })
      state[key] = { count: rec.count + 1, last_at: now }
      nudged.push({ project: id, client: norm(cid), ready: facts.ready, contexts: facts.contexts })
      STATS.materialize_nudges = (STATS.materialize_nudges || 0) + 1
    } catch { STATS.errors += 1 }
  }
  return nudged
}

/**
 * 就绪刷新（v1.16，供给修复）：把「依赖已全部完成但仍停在 proposed」的任务提升为 ready。
 *
 * 存在的理由：认领市场只收 ready/needs_approval，而 validate_task create 除非显式
 * --ready 且依赖全完成，否则一律写成 proposed，之后**没有任何机制再提升它**。planner
 * 一次性开图时，下游任务就永久躺在 proposed：市场看起来空、除持闸门者外全部 agent
 * 空闲（实测 11 agent online / current_tasks=[] / 1 in_progress / 7 proposed）。
 * 扩容以 ready 计数为输入，供给被饿死时扩多少都空转——所以必须先补供给再算 deficit。
 *
 * 节流：每项目 REFRESH_COOLDOWN_MS 扫一次。失败只计数，不影响本轮其它动作。
 */
export async function refreshReadiness({ root, dir, config, now = Date.now(), state }) {
    const names = (await readdir(path.join(root, 'projects'))).slice(0, MAX_PROJECTS_PER_TICK * 3)
    const refreshed = []
    for (const id of names) {
      const s = state || {}
      const key = `${id}:refresh`
      const rec = s[key] || { last_at: 0 }
      if (now - Number(rec.last_at || 0) < REFRESH_COOLDOWN_MS) continue
      const pdir = path.join(root, 'projects', id)
      const project = await read(path.join(pdir, 'PROJECT.json'))
      if (!project || ['completed', 'archived'].includes(String(project.status || ''))) continue
      try {
        const out = await runSkill('swarm.py', ['refresh-readiness', '--project', id, '--agent', 'A-host-controller', '--client', 'host'], { home: root, timeoutMs: 20000 })
        const data = (out && out.data) || {}
        const rows = data.projects || []
        let promoted = 0
        let bottlenecks = 0
        for (const row of rows) {
          promoted += (row.promoted || []).length
          const bs = row.bottlenecks || []
          bottlenecks = Math.max(bottlenecks, bs.length)
          if (promoted || bs.length) refreshed.push({ project: id, promoted: row.promoted || [], bottlenecks: bs })
        }
        STATS.readiness_projects += 1
        STATS.readiness_promoted += promoted
        STATS.bottlenecks_seen = Math.max(STATS.bottlenecks_seen, bottlenecks)
        if (state) state[key] = { last_at: now, promoted, bottlenecks }
      } catch { STATS.errors += 1 }
    }
    return refreshed
}

/** 扩缩核心（原 autoscaleTick 的 spawn 逻辑）：返回本轮 spawn 的 worker。 */
async function autoscaleOnce({ root, dir, config, p, now }) {
  const a = p.autoscaler || {}
  const spawned = []
  if (now - LAST_BURST < (a.cooldown_ms || 60000)) return { spawned, skipped: 'cooldown' }
  const staleSeconds = 900
  const globalMax = p.global_max_agents || 40
  const budget = a.budget || globalMax
  const margin = a.margin || 2
  const burst = a.burst || 4
  const hardCap = p.cli_hard_cap || 8
  const checks = readCliChecks(dir)
  const cliClients = Object.entries(config.clients || {})
    .filter(([, c]) => c.method === 'cli' && c.enabled && c.launch && c.launch.command)
    .filter(([id]) => { const e = (checks.checks || {})[id]; return e && e.ok })
    .map(([id, c]) => ({ id: norm(id), config: c }))
  if (!cliClients.length) return { spawned, skipped: 'no_verified_cli' }
  const names = (await readdir(path.join(root, 'projects'))).slice(0, MAX_PROJECTS_PER_TICK * 3)
  let globalActive = 0
  let skillRoot = null
  for (const id of names) {
    if (spawned.length >= burst) break
    const facts = await readProjectFacts(root, id, staleSeconds)
    if (!facts) continue
    if (!['execution', 'integrating'].includes(facts.election_phase)) continue
    if (facts.ready <= 0) continue
    globalActive += facts.contexts
    const deficit = computeDeficit({ ready: facts.ready, contexts: facts.contexts, globalMax, margin, budget })
    STATS.last_deficit = deficit
    if (deficit <= 0) { STATS.skipped_no_deficit += 1; continue }
    let want = Math.min(deficit, burst - spawned.length, globalMax - globalActive)
    if (want <= 0) continue
    if (!skillRoot) { try { skillRoot = await findSkillRoot() } catch { skillRoot = null } }
    if (!skillRoot) break
    for (const cli of cliClients) {
      if (want <= 0) break
      const active = facts.byClient[cli.id] || 0
      const room = clientSpawnRoom({ active, hardCap })
      if (room <= 0) continue
      const n = Math.min(want, room)
      const newCap = Math.min(hardCap, active + n)
      try { await raiseClientCapacity(root, cli.id, newCap) } catch { continue }
      const parent = facts.coordinators[cli.id] || facts.created_by || null
      for (let i = 0; i < n; i += 1) {
        const slot = nextWorkerSlot(facts.agent_ids.concat(spawned.map((s) => s.agent_id)), cli.id)
        const workerId = workerAgentId(cli.id, slot)
        const prompt = buildWorkerPrompt({
          workerId, parent, client: cli.id, projectId: id, goal: facts.goal,
          skillRoot, home: root, maxTasks: WORKER_MAX_TASKS, runMinutes: WORKER_RUN_MINUTES,
        })
        try {
          const r = await injectViaCli(cli.config, prompt, {
            workdir: root, clientId: cli.id, traceId: `autoscale-${now}`, launchId: `autoscale-${id}-${workerId}`,
          })
          spawned.push({ project: id, client: cli.id, agent_id: workerId, parent, pid: r.pid || null })
          facts.agent_ids.push(workerId)
          facts.byClient[cli.id] = (facts.byClient[cli.id] || 0) + 1
          globalActive += 1
          want -= 1
          STATS.spawned += 1
        } catch { STATS.errors += 1 }
      }
    }
  }
  if (spawned.length) { LAST_BURST = now; STATS.last_burst_at = new Date(now).toISOString() }
  return { spawned, skillRoot }
}

/**
 * 控制器 tick（策略 C §4）：同一注入锁内依次做 扩缩 → 验证分派 → 物化 nudge → 统计。
 * 扩缩有自己的 cooldown；验证/物化各有 per-key cooldown，互不阻塞。
 */
export async function autoscaleTick({ home, dataDir, now = Date.now() } = {}) {
  const startedAt = Date.now()
  const root = home || resolveHome()
  const dir = dataDir || root
  const finish = (extra) => {
    STATS.runs += 1
    STATS.last_run_at = new Date().toISOString()
    STATS.last_duration_ms = Date.now() - startedAt
    return { spawned: [], verifiers: [], materialize: [], readiness: [], ...extra }
  }
  let config
  try { config = await loadConfig(dir) } catch { return finish({ skipped: 'config_error' }) }
  const p = (config.defaults && config.defaults.parallel) || {}
  if (!p.enabled) { STATS.skipped_disabled += 1; return finish({ skipped: 'disabled' }) }
  if (!acquireInjectLock('autoscaler')) { STATS.skipped_lock += 1; return finish({ skipped: 'lock_busy' }) }
  try {
    const state = await readControllerState(dir)
    // 供给优先：先把「依赖已满足的 proposed」提升为 ready，否则 deficit 永远为 0
    // （ready 被低估 → 不扩容/不扇出 → 一堆 agent 空闲，实测根因）。
    const readiness = await refreshReadiness({ root, dir, config, now, state })
    const { spawned, skipped, skillRoot } = await autoscaleOnce({ root, dir, config, p, now })
    let resolvedSkillRoot = skillRoot
    if (!resolvedSkillRoot) { try { resolvedSkillRoot = await findSkillRoot() } catch { resolvedSkillRoot = null } }
    const verifiers = await dispatchVerifiers({ root, dir, config, p, now, state, skillRoot: resolvedSkillRoot })
    const materialize = await nudgeMaterialization({ root, dir, config, p, now, state })
    if (spawned.length || verifiers.length || materialize.length || readiness.length) await writeControllerState(dir, state)
    return finish({ spawned, verifiers, materialize, readiness, deficit: STATS.last_deficit, skipped })
  } catch {
    STATS.errors += 1
    return finish({ skipped: 'error' })
  } finally {
    releaseInjectLock('autoscaler')
  }
}

/** 并行观测快照（§5.8）：每个 active 项目的 ready/open/C/每客户端 contexts/扇出率。只读。 */
export async function parallelSnapshot({ home } = {}) {
  const root = home || resolveHome()
  const projectsDir = path.join(root, 'projects')
  const names = await readdir(projectsDir)
  const rows = []
  let totalReady = 0
  let totalContexts = 0
  let totalWorkers = 0
  let totalCoordinators = 0
  for (const id of names) {
    const facts = await readProjectFacts(root, id, 900)
    if (!facts) continue
    const project = await read(path.join(projectsDir, id, 'PROJECT.json'))
    if (!project || project.status !== 'active') continue
    // 扇出率 = worker 上下文 / 总上下文（worker 越多并行度越高）。
    const agentFiles = (await readdir(path.join(projectsDir, id, 'agents'))).filter((f) => f.endsWith('.json'))
    let workers = 0
    let coordinators = 0
    const now = Date.now()
    for (const f of agentFiles) {
      const doc = await read(path.join(projectsDir, id, 'agents', f))
      if (!doc || doc.status !== 'active') continue
      const seen = Date.parse(doc.last_seen || '')
      if (!Number.isFinite(seen) || now - seen >= 900000) continue
      const role = (doc.metadata && doc.metadata.role) || 'coordinator'
      if (role === 'worker') workers += 1; else coordinators += 1
    }
    totalReady += facts.ready
    totalContexts += facts.contexts
    totalWorkers += workers
    totalCoordinators += coordinators
    rows.push({
      project: id, election_phase: facts.election_phase,
      ready: facts.ready, open: facts.open, contexts: facts.contexts,
      workers, coordinators,
      fanout_rate: facts.contexts > 0 ? Math.round((workers / facts.contexts) * 100) / 100 : 0,
      by_client: facts.byClient,
    })
  }
  return {
    projects: rows,
    totals: {
      ready: totalReady, contexts: totalContexts, workers: totalWorkers, coordinators: totalCoordinators,
      fanout_rate: totalContexts > 0 ? Math.round((totalWorkers / totalContexts) * 100) / 100 : 0,
    },
  }
}
