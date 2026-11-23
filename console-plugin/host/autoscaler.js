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
}
let LAST_BURST = 0
export function readAutoscalerStats() {
  return { ...STATS, lock: injectLockState() }
}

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

/** 一个扩缩 tick：读事实 → 算 deficit → burst spawn 无头 CLI worker。返回本轮动作。 */
export async function autoscaleTick({ home, dataDir, now = Date.now() } = {}) {
  const startedAt = Date.now()
  const root = home || resolveHome()
  const dir = dataDir || root
  const finish = (extra) => {
    STATS.runs += 1
    STATS.last_run_at = new Date().toISOString()
    STATS.last_duration_ms = Date.now() - startedAt
    return { spawned: [], ...extra }
  }
  let config
  try { config = await loadConfig(dir) } catch { return finish({ skipped: 'config_error' }) }
  const p = (config.defaults && config.defaults.parallel) || {}
  const a = p.autoscaler || {}
  if (!p.enabled) { STATS.skipped_disabled += 1; return finish({ skipped: 'disabled' }) }
  if (now - LAST_BURST < (a.cooldown_ms || 60000)) { STATS.skipped_cooldown += 1; return finish({ skipped: 'cooldown' }) }
  if (!acquireInjectLock('autoscaler')) { STATS.skipped_lock += 1; return finish({ skipped: 'lock_busy' }) }

  const spawned = []
  try {
    const staleSeconds = 900
    const globalMax = p.global_max_agents || 40
    const budget = a.budget || globalMax
    const margin = a.margin || 2
    const burst = a.burst || 4
    const hardCap = p.cli_hard_cap || 8
    // 只扩「已验证 CLI」：cli-check ok 且未过期。
    const checks = readCliChecks(dir)
    const cliClients = Object.entries(config.clients || {})
      .filter(([, c]) => c.method === 'cli' && c.enabled && c.launch && c.launch.command)
      .filter(([id]) => { const e = (checks.checks || {})[id]; return e && e.ok })
      .map(([id, c]) => ({ id: norm(id), config: c }))
    if (!cliClients.length) return finish({ skipped: 'no_verified_cli' })

    const projectsDir = path.join(root, 'projects')
    const names = (await readdir(projectsDir)).slice(0, MAX_PROJECTS_PER_TICK * 3)
    let globalActive = 0
    let skillRoot = null
    for (const id of names) {
      if (spawned.length >= burst) break
      const facts = await readProjectFacts(root, id, staleSeconds)
      if (!facts) continue
      // 只在选举已封盘（execution/integrating）且有就绪任务的项目扩容。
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
        // 提容量到 hard_cap 内（worker enter 的 check_client_capacity 才放行）。
        const newCap = Math.min(hardCap, active + n)
        try { await raiseClientCapacity(root, cli.id, newCap) } catch { /* 容量写失败则本轮不扩该客户端 */ continue }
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
          } catch (error) {
            STATS.errors += 1
          }
        }
      }
    }
    if (spawned.length) { LAST_BURST = now; STATS.last_burst_at = new Date(now).toISOString() }
    return finish({ spawned, deficit: STATS.last_deficit })
  } catch {
    STATS.errors += 1
    return finish({ spawned, skipped: 'error' })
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
