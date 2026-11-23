// 客户端持续监控 + 断线持有者自动拉回原会话。
//
// 背景（实盘严重 Bug）：竞选出来的持有者/规划者（planner / closure owner）会中途断线
// （一次性 CLI 跑完退出、桌面应用崩溃/被关、DSH 会话停摆），而技能侧只会在 stale 后
// **重选举换人**，不会把原来那个客户端拉回来继续主持。用户要求：插件持续监控各客户端
// 状态，发现异样就把对应客户端重启回**原来的会话**继续。
//
// 本模块是宿主侧的外部观察者（不依赖任何活着的 agent）：
//   每个 tick 扫描所有 active 项目 → 找出持有者（planner_client / closure_client）→
//   用 board/agents 的 last_seen 判活 → 失活且超过冷却 → 用该客户端自己的驱动重新注入
//   同一个 goal（goal_key 不变 → 回到同一个项目/角色），dsh-native 优先复用原 session_id。
//
// 只读 board 文件判活；注入走 drivers/dsh-native（它们自己负责重启应用/恢复会话）。
import fs from 'node:fs/promises'
import path from 'node:path'
import { loadConfig } from './config.js'
import { resolveHome } from './swarm.js'
import { injectViaCdp, injectViaCli } from './drivers.js'
import { injectViaDshNative } from './dsh-native.js'
import { withInjectLock } from './inject-lock.js'

const read = async (f) => { try { return JSON.parse(await fs.readFile(f, 'utf8')) } catch { return null } }
const norm = (v) => String(v || '').trim().toLowerCase().replaceAll('_', '-')

// 监控参数（代码所有，不读持久化，保证「改了代码即生效」）。
export const WATCHDOG_DEFAULTS = {
  enabled: true,
  tick_ms: 20000,          // 监控周期
  idle_ms: 120000,         // 持有者 2 分钟无活动才算断线
  revive_limit: 3,         // 每个项目每个持有者最多拉回 3 次
  revive_min_interval_ms: 180000, // 两次拉回间隔 ≥3 分钟
}

const STATS = { runs: 0, last_run_at: null, last_duration_ms: 0, revived: 0, skipped_live: 0, errors: 0, holders: 0, inject_skipped: 0 }
export function readWatchdogStats() { return { ...STATS, defaults: { ...WATCHDOG_DEFAULTS } } }

// ---- 会话档案：dispatch 时记录，watchdog 拉回时复用原会话 ----
export function sessionMapFile(dataDir) { return path.join(dataDir, 'client-sessions.json') }
export async function readSessionMap(dataDir) {
  const doc = await read(sessionMapFile(dataDir))
  return doc && typeof doc === 'object' ? doc : {}
}
export async function recordClientSession(dataDir, { projectId, clientId, method, sessionId, workspaceId, workdir, goal, agentId }) {
  if (!projectId || !clientId) return
  try {
    const map = await readSessionMap(dataDir)
    map[`${projectId}:${norm(clientId)}`] = {
      project_id: projectId, client: norm(clientId), method: method || null,
      session_id: sessionId || null, workspace_id: workspaceId || null,
      workdir: workdir || null, goal: goal || null, agent_id: agentId || null,
      recorded_at: new Date().toISOString(),
    }
    await fs.mkdir(dataDir, { recursive: true })
    const temp = `${sessionMapFile(dataDir)}.${process.pid}.tmp`
    await fs.writeFile(temp, JSON.stringify(map, null, 2), 'utf8')
    await fs.rename(temp, sessionMapFile(dataDir))
  } catch { /* 记录失败不影响分发 */ }
}

// ---- 持有者与活性 ----
export function holdersOf(project) {
  const out = []
  const election = project.election || {}
  const sealed = ['integrating', 'execution'].includes(election.phase) || Boolean(project.planner_client)
  if (sealed && project.planner_client) out.push({ client: norm(project.planner_client), role: 'planner' })
  if (project.closure_client) out.push({ client: norm(project.closure_client), role: 'closure' })
  // 去重（planner 与 closure 常为同一客户端）
  const seen = new Set()
  return out.filter((h) => (seen.has(h.client) ? false : (seen.add(h.client), true)))
}

export async function clientLiveness(projectDir, client, now, idleMs) {
  let files = []
  try { files = (await fs.readdir(path.join(projectDir, 'agents'))).filter((f) => f.endsWith('.json')) } catch { return { live: false, lastSeen: 0, joined: false } }
  let lastSeen = 0
  let joined = false
  for (const file of files) {
    const agent = await read(path.join(projectDir, 'agents', file))
    if (!agent || norm(agent.client) !== norm(client)) continue
    joined = true
    const seen = Date.parse(agent.last_seen || '')
    if (Number.isFinite(seen)) lastSeen = Math.max(lastSeen, seen)
  }
  return { live: joined && lastSeen > 0 && (now - lastSeen) < idleMs, lastSeen, joined }
}

async function cwdFromEvents(projectDir, client) {
  const eventsDir = path.join(projectDir, 'board', 'events')
  let files = []
  try { files = (await fs.readdir(eventsDir)).filter((n) => n.endsWith('.jsonl')).sort() } catch { return null }
  let found = null
  for (const file of files) {
    let text = ''
    try { text = await fs.readFile(path.join(eventsDir, file), 'utf8') } catch { continue }
    for (const line of text.split('\n')) {
      if (!line.includes('agent.joined')) continue
      try {
        const e = JSON.parse(line)
        if (norm(e.client) !== norm(client)) continue
        if (e.details && e.details.cwd) found = e.details.cwd
      } catch { /* skip */ }
    }
  }
  return found
}

/**
 * 扫描 active 项目，把断线的持有者拉回原会话/原项目。
 * state：冷却/计数（与 wakes.json 同结构，独立 key 前缀 revive:）。
 */
export async function reviveStaleHolders({ home, dataDir, config, state, now = Date.now() }) {
  const projectsDir = path.join(home, 'projects')
  let names = []
  try { names = await fs.readdir(projectsDir) } catch { return [] }
  const revived = []
  const sessionMap = await readSessionMap(dataDir)
  for (const id of names) {
    const projectDir = path.join(projectsDir, id)
    const project = await read(path.join(projectDir, 'PROJECT.json'))
    if (!project || project.status !== 'active') continue
    const goal = String(project.name || (project.goal && project.goal.statement) || '').trim()
    if (!goal) continue
    for (const holder of holdersOf(project)) {
      STATS.holders += 1
      const client = (config.clients || {})[holder.client]
        || (config.clients || {})[holder.client.replaceAll('-', '_')]
      if (!client || !client.enabled) continue
      const live = await clientLiveness(projectDir, holder.client, now, WATCHDOG_DEFAULTS.idle_ms)
      if (!live.joined) continue          // 从没起来过 → 不是断线，是派发失败，交给分发重试
      if (live.live) { STATS.skipped_live += 1; continue }
      const key = `${id}:revive:${holder.client}`
      const record = state[key] || { count: 0, last_at: 0 }
      if (record.count >= WATCHDOG_DEFAULTS.revive_limit) continue
      if (now - Number(record.last_at || 0) < WATCHDOG_DEFAULTS.revive_min_interval_ms) continue
      const session = sessionMap[`${id}:${holder.client}`] || null
      const workdir = (session && session.workdir) || await cwdFromEvents(projectDir, holder.client) || home
      const prompt = `/agent-swarm ${goal}`   // goal 必须原样，goal_key 不变才能回到原项目
      try {
        let target = null
        if (client.method === 'dsh-native') {
          const r = await injectViaDshNative({
            workdir, prompt,
            preset: (client.permission && client.permission.preset) || undefined,
            resumeSessionId: session && session.session_id ? session.session_id : undefined,
          })
          target = r.target || null
        } else if (client.method === 'cdp') {
          const r = await injectViaCdp(client, prompt, { workdir, launchTimeoutSeconds: 90 })
          target = r.target || null
        } else {
          const r = await injectViaCli(client, prompt, { workdir, clientId: holder.client, traceId: `revive-${now}` })
          target = { pid: r.pid }
        }
        state[key] = { count: record.count + 1, last_at: now, role: holder.role, goal, workdir, resumed_session: Boolean(session && session.session_id) }
        revived.push({ project: id, client: holder.client, role: holder.role, method: client.method, resumed_session: Boolean(session && session.session_id), target })
        STATS.revived += 1
      } catch (error) {
        STATS.errors += 1
        state[key] = { count: record.count + 1, last_at: now, role: holder.role, error: String((error && error.code) || error.message || error) }
      }
    }
  }
  return revived
}

/** 面板「监控」视图：每个 active 项目的持有者 + 活性（只读，不注入）。 */
export async function snapshotHolders({ home } = {}) {
  const root = home || resolveHome()
  const projectsDir = path.join(root, 'projects')
  let names = []
  try { names = await fs.readdir(projectsDir) } catch { return [] }
  const now = Date.now()
  const rows = []
  for (const id of names) {
    const projectDir = path.join(projectsDir, id)
    const project = await read(path.join(projectDir, 'PROJECT.json'))
    if (!project || project.status !== 'active') continue
    for (const holder of holdersOf(project)) {
      const live = await clientLiveness(projectDir, holder.client, now, WATCHDOG_DEFAULTS.idle_ms)
      rows.push({
        project: id, client: holder.client, role: holder.role,
        joined: live.joined, live: live.live,
        last_seen: live.lastSeen ? new Date(live.lastSeen).toISOString() : null,
        idle_seconds: live.lastSeen ? Math.round((now - live.lastSeen) / 1000) : null,
      })
    }
  }
  return rows
}

/** 一个监控 tick：读配置/状态 → 拉回断线持有者 → 写状态/统计。 */
export async function monitorClients({ home, dataDir } = {}) {
  const startedAt = Date.now()
  const root = home || resolveHome()
  const dir = dataDir || root
  if (!WATCHDOG_DEFAULTS.enabled) return { revived: [] }
  let revived = []
  try {
    const config = await loadConfig(dir)
    const stateFile = path.join(dir, 'watchdog.json')
    let state = {}
    try { state = JSON.parse(await fs.readFile(stateFile, 'utf8')) } catch { state = {} }
    // 与竞选注入器/autoscaler 共享注入互斥：锁被占用就跳过本轮拉回（下轮再来），防双注入。
    const { skipped, result } = await withInjectLock('watchdog',
      () => reviveStaleHolders({ home: root, dataDir: dir, config, state }))
    if (skipped) {
      STATS.inject_skipped += 1
      STATS.runs += 1
      STATS.last_run_at = new Date().toISOString()
      STATS.last_duration_ms = Date.now() - startedAt
      return { revived: [], skipped: true }
    }
    revived = result || []
    if (revived.length) {
      await fs.mkdir(dir, { recursive: true })
      const temp = `${stateFile}.${process.pid}.tmp`
      await fs.writeFile(temp, JSON.stringify(state, null, 2), 'utf8')
      await fs.rename(temp, stateFile)
    }
  } catch { STATS.errors += 1 }
  STATS.runs += 1
  STATS.last_run_at = new Date().toISOString()
  STATS.last_duration_ms = Date.now() - startedAt
  return { revived }
}
