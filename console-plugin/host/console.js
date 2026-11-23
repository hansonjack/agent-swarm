/** Console operations: dispatch, health, logs, evolution, distribution. */
import { spawn } from 'node:child_process'
import fs from 'node:fs/promises'
import crypto from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  enabledClients, loadConfig, saveConfig,
} from './config.js'
import {
  DriverError, injectViaCli, injectViaCdp, probeClient,
} from './drivers.js'
// DSH 自身：宿主原生会话注入（不做 CDP）。宿主 Context 由 index.js 的 apply
// 通过 setHostContext 交给它；宿主服务仍在每次注入时惰性解析。
import { injectViaDshNative } from './dsh-native.js'
import { recordClientSession } from './watchdog.js'
import { acquireInjectLock, releaseInjectLock } from './inject-lock.js'
import {
  PluginError, agents, capabilities, findSkillRoot, recentJoins, resolveHome, runSkill, status,
} from './swarm.js'
// 列表页要显示「插件里输入的目标」：目标原文来自技能侧 auto-goals，读文件只读不改板。
import { enrichProjects } from './projects.js'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const DEFAULT_DATA_DIR = process.env.AGENT_SWARM_CONSOLE_DIR
  || path.join(os.homedir(), '.dsh', 'agent-swarm-console')

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/**
 * workdir 守卫：dryRun 允许为空；真实分发必须是存在的绝对目录；明显是目标文本的一律拒绝。
 * 返回规范化后的绝对路径。
 */
export async function validateWorkdir(workdir, dryRun = false) {
  const raw = typeof workdir === 'string' ? workdir.trim() : ''
  if (!raw) {
    if (dryRun) return null
    throw new PluginError('USAGE', 'workdir is required for a real dispatch（先用输入框上方的目录选择器选目录）')
  }
  const isAbsolute = /^[A-Za-z]:[\\/]/.test(raw) || raw.startsWith('\\\\')
  if (!isAbsolute) throw new PluginError('USAGE', `workdir is not an absolute path: ${raw}`)
  // 只拦截明确不是路径的东西；含空格的真实目录是合法的（由存在性检查兜底）。
  // 中文目录名完全合法（如 D:\0skwork\数据\监控），不能按 CJK 字符拒绝；
  // 只拦截「明显是目标文本」：/agent-swarm 斜杠命令开头或含换行。存在性由 fs.stat 兜底。
  if (raw.startsWith('/agent-swarm') || raw.includes('\n')) {
    throw new PluginError('USAGE', `workdir looks like a goal text, not a directory: ${raw}`)
  }
  let stat = null
  try { stat = await fs.stat(raw) } catch { stat = null }
  if (!stat || !stat.isDirectory()) throw new PluginError('USAGE', `workdir does not exist or is not a directory: ${raw}`)
  return path.resolve(raw)
}

const TRAILING_GOAL_PUNCT = /[\s\p{P}\p{S}]+$/u

/**
 * 与技能侧 swarmlib.normalize_goal 对齐：goal 文本 → 归一化形态。
 * 两侧算法必须保持一致，否则 goal_key 对不上、canonical project 匹配会失效。
 */
export function normalizeGoal(text) {
  let normalized = String(text || '').normalize('NFKC').trim().toLowerCase()
  normalized = normalized.replaceAll('\\', '/')
  normalized = normalized.replace(/\/+/g, '/')
  for (let round = 0; round < 2; round += 1) {
    normalized = normalized.replace(/^\s*\/?\s*agent-swarm\b\s*[:：]?\s*/, '')
    normalized = normalized.replace(/^\s*(?:请\s*)?(?:用|应用)\s*agent-swarm\s*执行\s*[:：]?\s*/, '')
  }
  normalized = normalized.replace(/\s+/g, ' ').replace(TRAILING_GOAL_PUNCT, '')
  return normalized.trim()
}

/** 与技能侧 swarmlib.goal_key 对齐：sha256(normalize)[:16]。 */
export function goalKeyOf(text) {
  return crypto.createHash('sha256').update(normalizeGoal(text), 'utf8').digest('hex').slice(0, 16)
}

/** 本次分发期望的项目 id（技能侧 project_id = 'P-goal-' + goal_key[:12]）。 */
export function expectedProjectId(goal) {
  return 'P-goal-' + goalKeyOf(goal).slice(0, 12)
}

/** project_id → 插件里选的工作目录（用户能认的"项目目录"）。 */
function workdirMapFile() {
  return path.join(dataDir(), 'project-workdirs.json')
}

export async function readWorkdirMap() {
  try {
    const text = await fs.readFile(workdirMapFile(), 'utf8')
    const doc = JSON.parse(text)
    return doc && typeof doc === 'object' ? doc : {}
  } catch {
    return {}
  }
}

async function rememberWorkdir(projectId, workdir, extra = {}) {
  if (!projectId || !workdir) return
  try {
    const map = await readWorkdirMap()
    map[projectId] = {
      workdir,
      base: path.basename(workdir),
      at: nowIso(),
      ...extra,
    }
    await fs.mkdir(dataDir(), { recursive: true })
    await fs.writeFile(workdirMapFile(), JSON.stringify(map, null, 2), 'utf8')
  } catch { /* 记录失败不影响分发 */ }
}

/**
 * 分发前快照：所有项目里已存在的 agent_id。
 * 推断归属时用它排除「项目里原来就有的 agent」——它们的 re-entered 心跳不是这次分发的新入群。
 */
async function collectKnownAgentIds(home) {
  const projectsDir = path.join(home, 'projects')
  const known = new Set()
  let projects = []
  try { projects = await fs.readdir(projectsDir) } catch { return known }
  for (const projectId of projects) {
    const agentsDir = path.join(projectsDir, projectId, 'agents')
    let files = []
    try { files = await fs.readdir(agentsDir) } catch { continue }
    for (const file of files) {
      if (file.endsWith('.json')) {
        known.add(file.replace(/\.json$/, ''))
      } else if (file.endsWith('.md')) {
        known.add(file.replace(/\.md$/, ''))
      }
    }
  }
  return known
}

/**
 * 读项目里真实注册的参与者 client 集合（只读 agents/*.json）。
 * 返回 null 表示读不到（此时不做对账，避免误降级）。
 */
async function projectParticipantClients(home, projectId) {
  const dir = path.join(home, 'projects', projectId, 'agents')
  let names = []
  try { names = await fs.readdir(dir) } catch { return null }
  const clients = new Set()
  for (const name of names.filter((item) => item.endsWith('.json'))) {
    try {
      const doc = JSON.parse(await fs.readFile(path.join(dir, name), 'utf8'))
      if (doc && doc.client) clients.add(normalizeClientId(doc.client))
    } catch { /* skip malformed agent doc */ }
  }
  return clients
}

export function dataDir() {
  return DEFAULT_DATA_DIR
}

async function appendJsonl(file, doc) {
  await fs.mkdir(path.dirname(file), { recursive: true })
  await fs.appendFile(file, `${JSON.stringify(doc)}\n`, 'utf8')
}

function nowIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
}

/**
 * client 名规范化：技能侧 CLIENTS 同时接受 claude-code / claude_code，
 * Agent 自己报名时常用连字符（实测 claude 报 claude-code）。
 * 校验时必须按下划线/连字符等价、大小写不敏感比较，否则永远匹配不上。
 */
export function normalizeClientId(value) {
  return String(value || '').trim().toLowerCase().replaceAll('_', '-')
}

function sameClient(a, b) {
  return normalizeClientId(a) === normalizeClientId(b)
}

/**
 * 这个 cwd 是不是「客户端自己的技能目录」？
 * 各客户端都会 cd 到 <client>/skills/agent-swarm 去跑 python，这不是选错目录。
 */
function isSkillDir(cwd) {
  const normalized = String(cwd || '').replaceAll('\\', '/').toLowerCase()
  return normalized.includes('/skills/agent-swarm')
}

export function newTraceId() {
  const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14)
  return `T-${stamp}-${Math.random().toString(16).slice(2, 6)}`
}

/* ------------------------------------------------------- dispatch progress -- */

/**
 * 分发进度（内存）：面板靠它显示「谁在打开 / 谁已打开 / 谁在等入群」。
 * 只保留最近 20 次，避免长跑进程无限增长。
 */
const DISPATCH_PROGRESS = new Map()
const PROGRESS_KEEP = 20

function touch(record) {
  record.updated_at = nowIso()
  return record
}

function pruneProgress() {
  while (DISPATCH_PROGRESS.size > PROGRESS_KEEP) {
    const oldest = DISPATCH_PROGRESS.keys().next().value
    DISPATCH_PROGRESS.delete(oldest)
  }
}

export function beginDispatchProgress({ trace, prompt, workdir, dryRun, targets, config }) {
  const clients = {}
  for (const id of targets) {
    const client = (config && config.clients && config.clients[id]) || {}
    clients[id] = {
      id,
      name: client.display_name || id,
      method: client.method || null,
      state: 'queued',
      detail: '排队中',
      started_at: null,
      ended_at: null,
    }
  }
  const record = touch({
    trace_id: trace,
    status: dryRun ? 'completed' : 'running',
    phase: dryRun ? 'done' : 'dispatching',
    prompt,
    workdir: workdir || null,
    dry_run: Boolean(dryRun),
    started_at: nowIso(),
    finished_at: dryRun ? nowIso() : null,
    clients,
  })
  DISPATCH_PROGRESS.set(trace, record)
  pruneProgress()
  return record
}

/** 更新单个客户端的状态；detail 是给人看的一句话。 */
export function markDispatchClient(trace, clientId, patch) {
  const record = DISPATCH_PROGRESS.get(trace)
  if (!record) return
  const current = record.clients[clientId]
  if (!current) return
  const entering = patch.state && patch.state !== current.state
  Object.assign(current, patch)
  if (entering && !current.started_at && patch.state !== 'queued') current.started_at = nowIso()
  if (['joined', 'uncertain', 'failed', 'skipped', 'sent'].includes(current.state) && !current.ended_at) {
    current.ended_at = nowIso()
    const from = Date.parse(current.started_at || record.started_at || '')
    const to = Date.parse(current.ended_at)
    if (Number.isFinite(from) && Number.isFinite(to)) current.duration_ms = to - from
  }
  if (current.state === 'failed' && !current.ended_at) current.ended_at = nowIso()
  touch(record)
}

export function setDispatchPhase(trace, phase, extra = {}) {
  const record = DISPATCH_PROGRESS.get(trace)
  if (!record) return
  record.phase = phase
  Object.assign(record, extra)
  touch(record)
}

export function finishDispatchProgress(trace, { status, joined = [], failed = [], error = null }) {
  const record = DISPATCH_PROGRESS.get(trace)
  if (!record) return
  // 分发落定 = 看板有新项目/新参与者：列表缓存立刻失效，下次打开看到最新。
  invalidateOverviewCache()
  record.status = error ? 'failed' : (status || 'completed')
  record.phase = 'done'
  record.finished_at = nowIso()
  record.joined = joined
  record.failed = failed
  if (error) record.error = { code: error.code || 'INTERNAL', message: String(error.message || error) }
  const errorText = error ? String(error.message || error) : null
  for (const [id, value] of Object.entries(record.clients)) {
    if (errorText) {
      // 立刻失败（目标为空 / 目录没选 / 校验失败）也要如实落到每一行上
      value.state = 'failed'
      value.detail = '分发未开始'
      value.message = errorText
      value.reason = error && error.code ? error.code : 'DISPATCH_FAILED'
      value.ended_at = value.ended_at || nowIso()
      continue
    }
    if (['joined', 'uncertain', 'failed', 'skipped', 'sent'].includes(value.state)) continue
    value.state = 'uncertain'
    value.detail = '未确认'
    value.ended_at = nowIso()
  }
  touch(record)
}

export function readDispatchProgress(trace) {
  if (!trace) {
    // 没给 trace：返回最近一条，便于面板刷新后恢复
    let latest = null
    for (const record of DISPATCH_PROGRESS.values()) latest = record
    return latest
  }
  return DISPATCH_PROGRESS.get(trace) || null
}

function traceId() {
  return newTraceId()
}

/* ------------------------------------------------------------- dispatch -- */

/**
 * CLI 分发闸门：要求 1 小时内「--version 退出 0」的自检记录；没有记录现场跑一次。
 * 用户要求：先确保 CLI 能正常运行，才能开始使用 CLI。
 */
export async function ensureCliVerified(client) {
  const { checkCli, verifiedCliEntry } = await import('./cli-check.js')
  const cached = verifiedCliEntry(dataDir(), client.id)
  if (cached) return { ...cached, cached: true }
  const fresh = await checkCli(client, dataDir())
  if (fresh.ok) return { ...fresh, cached: false }
  const reason = fresh.reason === 'SPAWN_ERROR' ? 'CLI_NOT_INSTALLED' : (fresh.reason || 'CLI_CHECK_FAILED')
  return { ...fresh, ok: false, reason }
}

/**
 * 把「这次分发点了哪些客户端」落成应到名单（<home>/dispatch/latest.json）。
 *
 * 技能侧开表现场读这份记录算法定人数：到场客户端必须**严格大于 2/3** 才允许封盘，
 * 否则继续等（最多到 campaign_max_seconds 兜底）。没有这份记录时技能退回按时间窗口
 * 封盘——手工在某个客户端里跑 /agent-swarm 就没有「应到多少人」可言。
 */
async function recordDispatchRoster(home, { goal, clients, trace }) {
  const file = path.join(home, 'dispatch', 'latest.json')
  let rows = []
  try {
    const doc = JSON.parse(await fs.readFile(file, 'utf8'))
    rows = Array.isArray(doc) ? doc : (Array.isArray(doc && doc.dispatches) ? doc.dispatches : [])
  } catch { rows = [] }
  rows.push({
    trace,
    goal: String(goal || '').trim().replace(/\s+/g, ' '),
    clients: [...clients],
    // 派发过程中失败的客户端会写进这里：应到名单（以及 quorum）必须跟着收缩，
    // 否则 prepare 失败/CLI 起不来的客户端会让法定人数永远够不到（实测 7 应到、quorum 5 卡死）。
    failed: [],
    created_at: nowIso(),
  })
  await fs.mkdir(path.dirname(file), { recursive: true })
  const temp = `${file}.${process.pid}.tmp`
  await fs.writeFile(temp, JSON.stringify({ dispatches: rows.slice(-20) }, null, 2), 'utf8')
  await fs.rename(temp, file)
}

/** 把某个客户端标记为派发失败：技能侧竞选等待时据此收缩 expected/quorum。 */
async function markRosterClientFailed(home, { trace, clientId, reason }) {
  const file = path.join(home, 'dispatch', 'latest.json')
  let rows = []
  try {
    const doc = JSON.parse(await fs.readFile(file, 'utf8'))
    rows = Array.isArray(doc) ? doc : (Array.isArray(doc && doc.dispatches) ? doc.dispatches : [])
  } catch { return }
  if (!rows.length) return
  // 优先匹配本次 trace，老数据没有 trace 时退回最后一条。
  const target = [...rows].reverse().find((row) => row && row.trace === trace) || rows[rows.length - 1]
  if (!target) return
  const failed = new Set(target.failed || [])
  failed.add(clientId)
  target.failed = [...failed]
  target.failed_reasons = Object.assign({}, target.failed_reasons || {}, { [clientId]: reason || 'DISPATCH_FAILED' })
  const temp = `${file}.${process.pid}.tmp`
  await fs.writeFile(temp, JSON.stringify({ dispatches: rows.slice(-20) }, null, 2), 'utf8')
  await fs.rename(temp, file)
}

/** 从项目事件里取某客户端最近一次入群时的工作目录（唤醒时作为 spawn cwd）。 */
async function clientCwdFromEvents(projectDir, clientId) {
  const eventsDir = path.join(projectDir, 'board', 'events')
  let files = []
  try { files = (await fs.readdir(eventsDir)).filter((name) => name.endsWith('.jsonl')).sort() } catch { return null }
  let found = null
  for (const file of files) {
    let text = ''
    try { text = await fs.readFile(path.join(eventsDir, file), 'utf8') } catch { continue }
    for (const line of text.split('\n')) {
      if (!line.trim() || !line.includes('agent.joined')) continue
      try {
        const event = JSON.parse(line)
        if (event.client !== clientId) continue
        const cwd = event.details && event.details.cwd
        if (cwd) found = cwd
      } catch { /* skip bad line */ }
    }
  }
  return found
}

/** 把一个项目里「该来还没来」的候选者叫回来（有界，避免刷屏）。 */
async function nudgeMissingCandidates({ home, dataDir, config, state }) {
  const projectsDir = path.join(home, 'projects')
  let names = []
  try { names = await fs.readdir(projectsDir) } catch { return [] }
  const nudged = []
  const now = Date.now()
  for (const id of names) {
    const projectDir = path.join(projectsDir, id)
    let project
    try { project = JSON.parse(await fs.readFile(path.join(projectDir, 'PROJECT.json'), 'utf8')) } catch { continue }
    if (!project || project.status !== 'active') continue
    const electionState = project.election || {}
    if (electionState.phase !== 'campaign') continue
    const round = Number(electionState.round || 1)
    let election
    try { election = JSON.parse(await fs.readFile(path.join(projectDir, 'board', 'election', String(round), 'election.json'), 'utf8')) } catch { continue }
    const quorum = Number(election.quorum || 0)
    if (!quorum) continue
    const openedAt = Date.parse(election.opened_at || '')
    const windowMs = Number((election.policy || {}).campaign_window_seconds || 120) * 1000
    if (!Number.isFinite(openedAt) || now - openedAt < windowMs + NUDGE_AFTER_CAMPAIGN_MS) continue
    const expected = Array.isArray(election.expected_clients) ? election.expected_clients : []
    let submitted = []
    try {
      submitted = (await fs.readdir(path.join(projectDir, 'board', 'election', String(round), 'platforms')))
        .filter((f) => f.endsWith('.json')).map((f) => f.replace(/^platform-/, '').replace(/\.json$/, ''))
    } catch { /* 还没有 platforms 目录 */ }
    // 参选者已经够法定人数就不补发：多交方案不会改变封盘结果，纯属浪费 token。
    if (submitted.length >= quorum) continue
    const submittedSet = new Set(submitted.map((name) => String(name).replaceAll('_', '-')))
    // 只看「入群了但没交方案」的人（没入群的补发也没意义，它压根没起来）
    let agentDocs = []
    try { agentDocs = await fs.readdir(path.join(projectDir, 'agents')) } catch { continue }
    const joinedClients = new Map()
    for (const file of agentDocs) {
      try {
        const agent = JSON.parse(await fs.readFile(path.join(projectDir, 'agents', file), 'utf8'))
        const client = String(agent.client || '')
        if (!client) continue
        const seen = Date.parse(agent.last_seen || '')
        const prev = joinedClients.get(client) || { live: false, lastSeen: 0 }
        joinedClients.set(client, {
          live: prev.live || (Number.isFinite(seen) && now - seen < WAKE_IDLE_MS),
          lastSeen: Math.max(prev.lastSeen, Number.isFinite(seen) ? seen : 0),
        })
      } catch { /* skip */ }
    }
    const goal = String(project.name || (project.goal && project.goal.statement) || '').trim()
    if (!goal) continue
    for (const clientId of expected) {
      const key = String(clientId).replaceAll('_', '-')
      if (submittedSet.has(key)) continue
      const joined = joinedClients.get(key) || joinedClients.get(String(clientId))
      if (!joined) continue          // 没入群 → 不是「没交」，是没起来
      if (joined.live) continue      // 还活着 → 它可能正在写，别打断
      const client = (config.clients || {})[String(clientId)]
        || (config.clients || {})[String(clientId).replaceAll('-', '_')]
      if (!client || client.method !== 'cli' || !(client.launch && client.launch.command)) continue
      const stateKey = `${id}:${election.round || 1}:candidate:${key}`
      const record = state[stateKey] || { count: 0, last_at: 0 }
      if (record.count >= NUDGE_LIMIT) continue
      if (now - Number(record.last_at || 0) < NUDGE_INTERVAL_MS) continue
      const cwd = await clientCwdFromEvents(projectDir, joined && agentDocs.length ? key : key)
      try {
        await injectViaCli(client, `/agent-swarm ${goal}`, {
          workdir: cwd || home,
          traceId: `nudge-${Date.now()}`,
          clientId: key,
          onPhase: () => {},
        })
        state[stateKey] = { count: record.count + 1, last_at: now, goal, kind: 'candidate' }
        nudged.push({ project: id, client: key })
      } catch { /* 下一轮再试 */ }
    }
  }
  return nudged
}

/** 唤醒状态（每个项目每轮最多唤醒 WAKE_LIMIT 次，避免刷屏）。 */
async function readWakeState(dataDir) {
  try { return JSON.parse(await fs.readFile(path.join(dataDir, 'wakes.json'), 'utf8')) } catch { return {} }
}

async function writeWakeState(dataDir, state) {
  try {
    await fs.mkdir(dataDir, { recursive: true })
    const file = path.join(dataDir, 'wakes.json')
    const temp = `${file}.${process.pid}.tmp`
    await fs.writeFile(temp, JSON.stringify(state, null, 2), 'utf8')
    await fs.rename(temp, file)
  } catch { /* 状态写不进去不影响唤醒本身 */ }
}

/**
 * 投票期补投票：候选客户端交完方案就退出，往往没人回来投票。
 * 实测：4 个候选只投了 3 票（还有一张票投给了同一个客户端的两种写法），
 * 计票出现 claude-code 与 claude_code 两个人。
 * 这里对「参选了但没投票、且当前没有活 agent」的客户端补发一次同样的 prompt。
 */
async function nudgeMissingVoters({ home, config, state }) {
  const projectsDir = path.join(home, 'projects')
  let names = []
  try { names = await fs.readdir(projectsDir) } catch { return [] }
  const nudged = []
  const now = Date.now()
  for (const id of names) {
    const projectDir = path.join(projectsDir, id)
    let project
    try { project = JSON.parse(await fs.readFile(path.join(projectDir, 'PROJECT.json'), 'utf8')) } catch { continue }
    if (!project || project.status !== 'active') continue
    const electionState = project.election || {}
    if (electionState.phase !== 'vote') continue
    const round = Number(electionState.round || 1)
    const roundDir = path.join(projectDir, 'board', 'election', String(round))
    const norm = (value) => String(value || '').trim().toLowerCase().replaceAll('_', '-')
    let candidates = []
    try {
      candidates = (await fs.readdir(path.join(roundDir, 'platforms')))
        .filter((f) => f.endsWith('.json'))
        .map((f) => norm(f.replace(/^platform-/, '').replace(/\.json$/, '')))
    } catch { continue }
    if (!candidates.length) continue
    let voters = []
    try {
      voters = (await fs.readdir(path.join(roundDir, 'ballots')))
        .filter((f) => f.endsWith('.json'))
        .map((f) => norm(f.replace(/^ballot-/, '').replace(/\.json$/, '')))
    } catch { /* 还没人投票 */ }
    const voterSet = new Set(voters)
    const missing = candidates.filter((client) => !voterSet.has(client))
    if (!missing.length) continue
    // 客户端活性：取该 client 最近一次 last_seen
    const liveness = new Map()
    let agentFiles = []
    try { agentFiles = await fs.readdir(path.join(projectDir, 'agents')) } catch { continue }
    for (const file of agentFiles) {
      try {
        const agent = JSON.parse(await fs.readFile(path.join(projectDir, 'agents', file), 'utf8'))
        const client = norm(agent.client)
        const seen = Date.parse(agent.last_seen || '')
        const prev = liveness.get(client) || 0
        if (Number.isFinite(seen) && seen > prev) liveness.set(client, seen)
      } catch { /* skip */ }
    }
    const goal = String(project.name || (project.goal && project.goal.statement) || '').trim()
    if (!goal) continue
    for (const clientId of missing) {
      const seen = liveness.get(clientId)
      if (Number.isFinite(seen) && now - seen < WAKE_IDLE_MS) continue   // 还活着，别打断
      const client = (config.clients || {})[String(clientId).replaceAll('-', '_')]
        || (config.clients || {})[clientId]
      if (!client || client.method !== 'cli' || !(client.launch && client.launch.command)) continue
      const stateKey = `${id}:${round}:vote:${clientId}`
      const record = state[stateKey] || { count: 0, last_at: 0 }
      if (record.count >= NUDGE_LIMIT) continue
      if (now - Number(record.last_at || 0) < NUDGE_INTERVAL_MS) continue
      const cwd = await clientCwdFromEvents(projectDir, clientId)
      try {
        await injectViaCli(client, `/agent-swarm ${goal}`, {
          workdir: cwd || home,
          traceId: `vote-nudge-${Date.now()}`,
          clientId,
          onPhase: () => {},
        })
        state[stateKey] = { count: record.count + 1, last_at: now, goal, kind: 'vote' }
        nudged.push({ project: id, client: clientId, kind: 'vote' })
      } catch { /* 下一轮再试 */ }
    }
  }
  return nudged
}

const WAKE_LIMIT = 2
const WAKE_MIN_INTERVAL_MS = 180000   // 两次唤醒之间至少 3 分钟
const WAKE_AFTER_SEAL_MS = 90000      // 封盘 90s 仍没人整合才唤醒
const WAKE_IDLE_MS = 120000           // planner 客户端 2 分钟没有活动就算「不在」
// 候选者补发：竞选窗口过后仍有人「入群但没交方案」时，把这些客户端叫回来交方案。
// 实测：pi 80s 交了，opencode/claude 入群后十几分钟都不交，最后只能到点终止。
const NUDGE_AFTER_CAMPAIGN_MS = 60000 // 窗口过期 60s 后开始补发
const NUDGE_INTERVAL_MS = 240000      // 同一个客户端至少间隔 4 分钟
const NUDGE_LIMIT = 1                 // 每轮每个客户端只补发一次

/**
 * 封盘后唤醒 planner：一次性 CLI（claude -p / pi -p / agy -p）在交完方案/投完票后
 * 就退出，而整合必须由当选 planner 自己跑 `election finish` —— 没人活着整合，
 * 项目就卡在 integrating，随后被判 planner 失活、重选举，循环。
 *
 * 这里在宿主侧做一次有界唤醒：重新投递**同一段** `/agent-swarm <goal>`（与用户输入
 * 完全一致，不塞额外指令），当选客户端入场后看到 wait_status=integrating 且
 * planner==自己，就会按 SKILL 的表格去整合。
 */
async function wakePlanners({ home, config, state }) {
  const projectsDir = path.join(home, 'projects')
  let names = []
  try { names = await fs.readdir(projectsDir) } catch { return [] }
  const woke = []
  const now = Date.now()
  for (const id of names) {
    const projectDir = path.join(projectsDir, id)
    let project
    try { project = JSON.parse(await fs.readFile(path.join(projectDir, 'PROJECT.json'), 'utf8')) } catch { continue }
    if (!project || project.status !== 'active') continue
    const electionState = project.election || {}
    if (electionState.phase !== 'integrating') continue
    const plannerClient = String(project.planner_client || '')
    if (!plannerClient) continue
    const sealedAt = Date.parse(electionState.sealed_at || '')
    if (!Number.isFinite(sealedAt) || now - sealedAt < WAKE_AFTER_SEAL_MS) continue
    // planner 客户端还有活着的 agent 就不打扰
    let agents = []
    try { agents = (await fs.readdir(path.join(projectDir, 'agents'))).filter((f) => f.endsWith('.json')) } catch { continue }
    let live = false
    for (const file of agents) {
      try {
        const agent = JSON.parse(await fs.readFile(path.join(projectDir, 'agents', file), 'utf8'))
        if (String(agent.client || '') !== plannerClient) continue
        const seen = Date.parse(agent.last_seen || '')
        if (Number.isFinite(seen) && now - seen < WAKE_IDLE_MS) { live = true; break }
      } catch { /* skip */ }
    }
    if (live) continue
    const client = (config.clients || {})[plannerClient]
      || (config.clients || {})[plannerClient.replaceAll('-', '_')]
    if (!client || client.method !== 'cli' || !(client.launch && client.launch.command)) continue
    const key = `${id}:${electionState.round || 1}`
    const record = state[key] || { count: 0, last_at: 0 }
    if (record.count >= WAKE_LIMIT) continue
    if (now - Number(record.last_at || 0) < WAKE_MIN_INTERVAL_MS) continue
    const goal = String(project.name || (project.goal && project.goal.statement) || '').trim()
    if (!goal) continue
    const cwd = await clientCwdFromEvents(projectDir, plannerClient)
    try {
      await injectViaCli(client, `/agent-swarm ${goal}`, {
        workdir: cwd || home,
        traceId: `wake-${Date.now()}`,
        clientId: plannerClient,
        onPhase: () => {},
      })
      state[key] = { count: record.count + 1, last_at: now, goal, cwd: cwd || null }
      woke.push({ project: id, client: plannerClient, round: electionState.round || 1 })
    } catch { /* 唤醒失败留待下一轮 */ }
  }
  return woke
}
/**
 * 宿主侧竞选推进器：一次性 CLI 跑完就退出，而选举的 tick 只在 enter/status 时发生，
 * 没有活着的 agent 时截止时间与 15 分钟上限永远不会触发。这里定期推进 + 唤醒 planner。
 *
 * 生产性能约束：
 *  - 每个 tick 都要 spawn 一次 python，项目一多就是 O(项目数) 的进程开销；
 *    所以**只推进「快到点」的项目**：竞选/投票截止时间还早的直接跳过（每轮省掉绝大多数 spawn）。
 *  - 推进失败的项目按 60s×失败次数 退避，避免一个坏项目每 20s 拖一次。
 *  - 统计（lastRun/耗时/推进数/跳过数/错误数）暴露给 /ticker 供运维观察。
 */
const TICKER_STATS = {
  runs: 0, last_run_at: null, last_duration_ms: 0,
  advanced: 0, skipped: 0, errors: 0, woke: 0, nudged: 0,
}
const TICKER_BACKOFF = new Map()   // projectId -> { errors, retry_at }

export function readTickerStats() {
  return { ...TICKER_STATS, backoff: [...TICKER_BACKOFF.entries()].map(([id, row]) => ({ project: id, ...row })) }
}

const TICK_WINDOW_MS = 90000       // 截止时间在 90s 内才需要推进
const INTEGRATING_TICK_MIN_MS = 120000  // integrating 项目最多 2 分钟推进一次
const STATUS_CONCURRENCY = 4            // election status 并行度
const MAX_PROJECTS_PER_TICK = 24
const INTEGRATING_LAST = new Map()      // projectId -> last tick ms
// 注入互斥改用共享 inject-lock（与 watchdog/autoscaler 防双 spawn），见 inject-lock.js。

/** 是否需要为这个项目跑一次 tick（省掉没必要的 python 进程）。 */
export function needsTick(electionState, now) {
  const phase = electionState.phase
  if (phase === 'integrating') return true      // 要感知 planner 失活
  const deadline = Date.parse(electionState.campaign_deadline || electionState.vote_deadline || '')
  if (!Number.isFinite(deadline)) return true
  return deadline - now <= TICK_WINDOW_MS
}

export async function advanceElections({ home, dataDir } = {}) {
  const startedAt = Date.now()
  const root = home || resolveHome()
  const projectsDir = path.join(root, 'projects')
  const advanced = []
  const skipped = []
  const errors = []
  let names = []
  try { names = await fs.readdir(projectsDir) } catch {
    TICKER_STATS.runs += 1
    TICKER_STATS.last_run_at = new Date().toISOString()
    TICKER_STATS.last_duration_ms = Date.now() - startedAt
    return { advanced, woke: [], nudged: [] }
  }
  const now = Date.now()
  const jobs = []
  for (const id of names) {
    if (jobs.length >= MAX_PROJECTS_PER_TICK) { skipped.push(id); continue }
    const projectFile = path.join(projectsDir, id, 'PROJECT.json')
    let project
    try { project = JSON.parse(await fs.readFile(projectFile, 'utf8')) } catch { continue }
    if (!project || project.status !== 'active') continue
    const electionState = project.election || {}
    if (!['campaign', 'vote', 'integrating'].includes(electionState.phase)) continue
    const backoff = TICKER_BACKOFF.get(id)
    if (backoff && backoff.retry_at > now) { skipped.push(id); continue }
    if (!needsTick(electionState, now)) { skipped.push(id); continue }
    // 卡在 integrating 的项目以前每轮都被推进（advanced 每轮固定 +3，永不结束）：
    // 限流到 2 分钟一次，并且由技能侧在重选轮次用尽后终止项目。
    if (electionState.phase === 'integrating') {
      const last = INTEGRATING_LAST.get(id) || 0
      if (now - last < INTEGRATING_TICK_MIN_MS) { skipped.push(id); continue }
      INTEGRATING_LAST.set(id, now)
    }
    jobs.push(id)
  }
  const statusStartedAt = Date.now()
  const runStatus = async (id) => {
    const backoff = TICKER_BACKOFF.get(id)
    try {
      await runSkill('swarm.py', ['election', 'status', '--project', id], { home: root, timeoutMs: 60000 })
      advanced.push(id)
      if (backoff) TICKER_BACKOFF.delete(id)
    } catch (error) {
      errors.push(id)
      const failures = (backoff ? backoff.errors : 0) + 1
      TICKER_BACKOFF.set(id, { errors: failures, retry_at: now + Math.min(600000, 60000 * failures) })
    }
  }
  // 并行推进（实测串行时 5 个项目就要 2-5s，叠加注入会到 155s）。
  for (let index = 0; index < jobs.length; index += STATUS_CONCURRENCY) {
    await Promise.all(jobs.slice(index, index + STATUS_CONCURRENCY).map(runStatus))
  }
  TICKER_STATS.last_status_ms = Date.now() - statusStartedAt
  // 唤醒/补发是「发消息给客户端」，不再是推进器必须等待的事：放后台跑，
  // 上一轮没跑完就跳过本轮（实测同步 await 注入把单轮拖到 155 秒）。
  if (!acquireInjectLock('election')) {
    TICKER_STATS.inject_skipped = (TICKER_STATS.inject_skipped || 0) + 1
  } else {
    const injectionStartedAt = Date.now()
    void (async () => {
      const stateDir = dataDir || resolveHome()
      try {
        const config = await loadConfig(stateDir)
        const state = await readWakeState(stateDir)
        const wokeRows = await wakePlanners({ home: root, config, state })
        let nudgedRows = await nudgeMissingCandidates({ home: root, config, state })
        // 投票期补投票：候选客户端交完方案常已退出，没人回来投票。
        nudgedRows = nudgedRows.concat(await nudgeMissingVoters({ home: root, config, state }))
        if (wokeRows.length || nudgedRows.length) await writeWakeState(stateDir, state)
        TICKER_STATS.woke += wokeRows.length
        TICKER_STATS.nudged += nudgedRows.length
      } catch { /* 唤醒/补发失败不影响推进 */ } finally {
        TICKER_STATS.last_inject_ms = Date.now() - injectionStartedAt
        releaseInjectLock('election')
      }
    })()
  }
  TICKER_STATS.runs += 1
  TICKER_STATS.last_run_at = new Date().toISOString()
  TICKER_STATS.last_duration_ms = Date.now() - startedAt
  TICKER_STATS.advanced += advanced.length
  TICKER_STATS.skipped += skipped.length
  TICKER_STATS.errors += errors.length
  return { advanced, woke: [], nudged: [], skipped, errors }
}

export async function dispatch({ goal, workdir, targets, dryRun = false, initiator = 'dsh', trace: presetTrace = null }) {
  if (!goal || !goal.trim()) throw new PluginError('USAGE', 'goal is required')
  // 分发前自动确保各客户端接本地共享 OV（幂等，一会话一次，无需用户配置）。
  try { const { autoSetupSharedOv } = await import('./openviking.js'); autoSetupSharedOv() } catch { /* 静默降级 */ }
  // 目录必须在动手之前校验：空/相对路径/看起来像目标文本/不存在 → USAGE 拒绝。
  const checkedWorkdir = await validateWorkdir(workdir, dryRun)
  const home = resolveHome()
  const config = await loadConfig(dataDir())
  // 显式 targets（控制台勾选框 / 验证脚本）一律尊重：DSH 自己现在也是真正的注入
  // 目标（宿主原生建会话，不驱动自己的网页），所以不能再把发起方 dsh 静默剔掉。
  // 只有「没显式指定目标」（= 分发到所有已启用客户端）时才排除发起方自己。
  const explicitTargets = Array.isArray(targets) && targets.length > 0
  const wanted = explicitTargets
    ? [...new Set(targets.map(String))]
    : enabledClients(config).map((client) => client.id).filter((id) => id !== initiator)
  // 用户明确要求：各客户端收到的内容必须与插件输入一致——
  // 只发送 `/agent-swarm <插件里输入的目标>`，不要塞调试命令/额外指令。
  const prompt = `/agent-swarm ${goal.trim().replace(/\s+/g, ' ')}`
  const trace = presetTrace || traceId()
  const startedAt = Date.now()
  const stepFile = path.join(dataDir(), 'steps', `${trace}.jsonl`)
  const states = {}
  // 进度记录：面板据此显示每个客户端当前在做什么
  beginDispatchProgress({ trace, prompt, workdir: checkedWorkdir, dryRun, targets: wanted, config })
  // 应到名单：先落盘再拉起客户端，保证第一个入群的客户端开表时就能读到。
  if (!dryRun) await recordDispatchRoster(home, { goal, clients: wanted, trace }).catch(() => {})
  const mark = (id, patch) => markDispatchClient(trace, id, patch)

  for (const clientId of wanted) {
    const client = config.clients[clientId]
    if (!client) { states[clientId] = { state: 'FAILED', reason: 'UNKNOWN_CLIENT' }; mark(clientId, { state: 'failed', detail: '未知客户端' }); continue }
    if (!client.enabled) { states[clientId] = { state: 'SKIPPED', reason: 'DISABLED' }; mark(clientId, { state: 'skipped', detail: '未启用' }); continue }
    if (dryRun) { states[clientId] = { state: 'DRY_RUN', prompt }; mark(clientId, { state: 'skipped', detail: '预览' }); continue }
    // CLI 闸门：先证明能真跑（--version 退出 0），未通过/过期则拒绝分发。
    // 例外：TIMEOUT 不等于坏（实测 pi 冷启动 64~180s 波动，模型端慢时会被判超时）。
    // 这种情况下软放行并在证据里标注，否则一次分发会因为「慢」而少一个客户端。
    if (client.method === 'cli') {
      mark(clientId, { state: 'cli-check', detail: '检查 CLI 能否运行' })
      const verified = await ensureCliVerified(client)
      const softPass = !verified.ok && verified.reason === 'TIMEOUT'
      if (!verified.ok && !softPass) {
        mark(clientId, { state: 'failed', detail: 'CLI 自检未通过', reason: verified.reason || 'CLI_NOT_VERIFIED' })
        states[clientId] = { state: 'FAILED', reason: verified.reason || 'CLI_NOT_VERIFIED',
          message: verified.reason === 'CLI_NOT_INSTALLED'
            ? 'CLI 未安装或无法解析（' + ((client.launch && client.launch.command) || '') + '）'
            : 'CLI 自检未通过，已阻止分发（到「健康」页重跑 CLI 自检）',
          evidence: verified }
        await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId, ts: nowIso(), step: 'cli-gate', status: 'failed', reason: verified.reason, evidence: verified })
        await markRosterClientFailed(home, { trace, clientId, reason: 'CLI_GATE_FAILED' }).catch(() => {})
        continue
      }
      await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId, ts: nowIso(), step: 'cli-gate',
        status: softPass ? 'soft-pass' : 'ok', reason: softPass ? 'TIMEOUT_SOFT_PASS' : null,
        version: verified.output, exit_code: verified.exit_code, plan: verified.plan })
    }

    // 桌面客户端注入重试：prepare 失败/界面没就绪/发送失败时自动重试。
    // 实测 ZCode 的 workspace 菜单偶发不出现、WorkBuddy 权限芯片渲染慢，单次失败
    // 就让整个客户端缺席太脆；cdp 默认 2 次重试（共 3 次尝试），dsh-native 默认 1 次。
    const attempts = Math.max(1, Math.min(5, Number(client.retry_attempts || 0) + 1))
    const backoffMs = Math.max(0, Number(client.retry_backoff_ms || 3000))
    let sent = false
    for (let attemptNo = 1; attemptNo <= attempts && !sent; attemptNo += 1) {
      const attemptId = 'A' + attemptNo
      const base = { trace_id: trace, attempt_id: attemptId, client_id: clientId, ts: nowIso() }
      try {
        await appendJsonl(stepFile, { ...base, step: 'dispatch.start', prompt,
          workdir: checkedWorkdir || null, attempt: attemptNo, attempts })
        mark(clientId, {
          state: 'opening',
          attempt: attemptNo,
          detail: attemptNo > 1
            ? `第 ${attemptNo}/${attempts} 次尝试：重新注入（上一次 ${
              (states[clientId] && states[clientId].reason) || '失败'}）`
            : client.method === 'cli' ? '启动 CLI（后台静默）'
              : client.method === 'dsh-native' ? '创建 DSH 会话'
                : '打开客户端',
        })
        const onPhase = (phase, info = {}) => {
          if (phase === 'open') {
            mark(clientId, { state: 'opening', detail: info.restarted ? '已重启客户端（无调试端口）' : (info.already_running ? '复用已开的客户端' : '客户端已启动'), opened: true })
          } else if (phase === 'ready') {
            mark(clientId, { state: 'preparing', detail: '界面就绪，准备目录/权限', ready: true })
          } else if (phase === 'submitted') {
            mark(clientId, { state: 'sent', detail: '已发送，等待入群' })
          } else if (phase === 'spawned') {
            mark(clientId, { state: 'sent', detail: `CLI 已拉起（pid ${info.pid || '?'}）`, pid: info.pid || null })
          }
        }
        const result = client.method === 'cli'
          ? await injectViaCli(client, prompt, { workdir: checkedWorkdir, traceId: trace, launchId: trace, clientId, onPhase })
          : client.method === 'dsh-native'
            // DSH 自己：宿主原生建工作区 → 建会话 → 完全访问 → 首条用户消息。
            ? await injectViaDshNative({
              workdir: checkedWorkdir,
              prompt,
              preset: (client.permission && client.permission.preset) || undefined,
              onPhase,
            })
            : await injectViaCdp(client, prompt, {
              launchTimeoutSeconds: config.console.inject_timeout_seconds,
              workdir: checkedWorkdir,
              onPhase,
            })
        for (const step of result.steps) await appendJsonl(stepFile, { ...base, ...step })
        // 严格串行：一个客户端处理完，留一点时间让它的界面稳定，再处理下一个。
        await sleep(Number(config.console.client_settle_ms) || 1500)
        states[clientId] = { state: 'SENT', confirmed: result.confirmed, trace_id: trace,
          target: result.target || null, warnings: result.warnings || [], attempts: attemptNo }
        mark(clientId, { state: 'sent', detail: '已发送，等待入群', confirmed: result.confirmed, attempts: attemptNo })
        // 记录会话档案：watchdog 断线拉回时据此复用原会话（dsh）/原工作目录。
        await recordClientSession(dataDir(), {
          projectId: expectedProjectId(goal), clientId, method: client.method,
          sessionId: result.target && result.target.session_id, workspaceId: result.target && result.target.workspace_id,
          workdir: checkedWorkdir, goal,
        }).catch(() => {})
        sent = true
      } catch (error) {
        // 先把失败前已完成的步骤写进 trace（否则看不到卡在哪一步）
        for (const step of (error.details && error.details.steps) || []) {
          await appendJsonl(stepFile, { ...base, ...step })
        }
        const willRetry = attemptNo < attempts
        await appendJsonl(stepFile, { ...base, step: 'dispatch.fail',
          code: error.code || 'DRIVER_FAILED', message: error.message,
          details: error.details || {}, retry: willRetry })
        if (willRetry) {
          states[clientId] = { state: 'RETRYING', trace_id: trace,
            reason: error.code || 'DRIVER_FAILED', attempts: attemptNo }
          mark(clientId, {
            state: 'retrying',
            attempt: attemptNo,
            reason: error.code || 'DRIVER_FAILED',
            detail: `第 ${attemptNo} 次注入失败（${error.code || 'DRIVER_FAILED'}），${backoffMs * attemptNo}ms 后重试`,
          })
          await sleep(backoffMs * attemptNo)
        } else {
          states[clientId] = { state: 'FAILED', reason: error.code || 'DRIVER_FAILED',
            message: error.message, trace_id: trace, attempts: attemptNo }
          mark(clientId, { state: 'failed', detail: error.code || '失败',
            reason: error.code || 'DRIVER_FAILED', message: error.message, attempts: attemptNo })
          await markRosterClientFailed(home, { trace, clientId, reason: error.code || 'DRIVER_FAILED' }).catch(() => {})
        }
      }
    }
  }

  if (!dryRun) {
    // 快照：分发前项目里已存在的 agent（用于排除「老参与者的心跳」被当成本次入群）
    const preexistingAgents = await collectKnownAgentIds(home)
    // 每个客户端有自己的等待上限：以前取「所有客户端 verify_seconds 的最大值」，
    // 一个慢客户端（agy/claude 600s）会让整次分发白等 10 分钟（实测 13:14 → 13:22 未结束）。
    const verifyStartedAt = Date.now()
    const deadlineOf = (id) => {
      const client = config.clients[id] || {}
      const seconds = Number(client.verify_seconds) || Number(config.console.verify_timeout_seconds) || 120
      return verifyStartedAt + seconds * 1000
    }
    const verifyUntil = Math.max(...wanted.map(deadlineOf))
    // All clients must land in the SAME project. The first real agent.joined
    // event after this dispatch defines the canonical project; heartbeats from
    // old projects must not count (Pi was once reported JOINED from a stale
    // heartbeat in a different project).
    setDispatchPhase(trace, 'verifying')
    for (const id of wanted) {
      const value = states[id]
      if (value && value.state === 'SENT') mark(id, { state: 'waiting', detail: '已发送，等待入群' })
    }
    let canonicalProject = null
    // 推断归属时已认领的事件，避免一条 join 事件被多个客户端重复使用。
    const claimedEvents = new Set()
    while (Date.now() < verifyUntil) {
      const nowTs = Date.now()
      // 到期的等待者立即定性为超时（不再拖到最后统一判），并按客户端各自的
      // verify_seconds 收缩派发耗时。
      for (const [id, value] of Object.entries(states)) {
        if (value.state !== 'SENT' || nowTs < deadlineOf(id)) continue
        value.state = 'INPUT_UNCERTAIN'
        value.reason = 'JOIN_TIMEOUT'
        mark(id, { state: 'uncertain', detail: '等待入群超时', reason: 'JOIN_TIMEOUT' })
        await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: id,
          ts: nowIso(), step: 'verify', status: 'timeout', reason: 'JOIN_TIMEOUT' })
        await markRosterClientFailed(home, { trace, clientId: id, reason: 'JOIN_TIMEOUT' }).catch(() => {})
      }
      const pending = Object.entries(states).filter(([id, value]) => value.state === 'SENT' && nowTs < deadlineOf(id))
      if (!pending.length) break
      const joins = await recentJoins(home, startedAt - 2000)
      if (!canonicalProject) {
        // 首选：goal_key 精确匹配。技能侧 project_id = 'P-goal-' + goal_key[:12]，
        // 两侧 normalize 算法一致，所以这是确定性的归属，不受旧项目 stale join 干扰。
        const expected = expectedProjectId(goal)
        const exact = joins.find((join) => wanted.some((want) => sameClient(want, join.client)) && join.project_id === expected)
        if (exact) {
          canonicalProject = expected
        } else {
          // 回退：老版本技能写入的事件可能带不出可对齐的 goal_key——按客户端数投票，
          // 并在 trace 里记下这是回退判定（不精确）。
          const byProject = new Map()
          for (const join of joins) {
            if (!wanted.some((want) => sameClient(want, join.client))) continue
            if (!byProject.has(join.project_id)) byProject.set(join.project_id, new Set())
            byProject.get(join.project_id).add(join.client)
          }
          let best = null
          for (const [projectId, clients] of byProject) {
            if (!best || clients.size > best.size) best = { projectId, size: clients.size }
          }
          if (best) {
            canonicalProject = best.projectId
            await appendJsonl(stepFile, { trace_id: trace, ts: nowIso(),
              step: 'verify-canonical', status: 'fallback-vote', project_id: canonicalProject,
              reason: 'no join matched expected ' + expected })
          }
        }
      }
      if (canonicalProject) {
        for (const [clientId, value] of pending) {
          // A client's own agent runs `enter` from its own cwd, so a differing cwd is
          // reported as a warning - not a silent verification timeout.
          const match = joins.find((join) => sameClient(join.client, clientId) &&
            join.project_id === canonicalProject)
          if (match) {
            const joinedCwd = match.details?.cwd || null
            // 客户端都 cd 到自己的技能目录跑 python：这是正常行为，不能算「目录不对」。
            const skillDirCwd = isSkillDir(joinedCwd)
            let cwdOk = null
            if (joinedCwd && checkedWorkdir && !skillDirCwd) {
              try { cwdOk = path.resolve(joinedCwd) === path.resolve(checkedWorkdir) } catch { cwdOk = null }
            }
            value.state = 'JOINED'
            value.project_id = canonicalProject
            value.event_id = match.event_id
            value.cwd = joinedCwd
            value.cwd_ok = cwdOk
            if (cwdOk === false) value.warning = 'WORKDIR_MISMATCH'
            mark(clientId, { state: 'joined', detail: '已入群', project_id: canonicalProject, event_id: match.event_id })
            await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId,
              ts: nowIso(), step: 'verify', status: 'ok', event_id: match.event_id,
              project_id: canonicalProject, cwd: joinedCwd, cwd_ok: cwdOk,
              cwd_kind: skillDirCwd ? 'skill-dir' : 'project' })
          } else {
            // 项目对了但没有该 client 名的 join：可能是 Agent 自报了别的 client 名。
            // 如实标为 inferred（不谎报、不静默超时），并把真实自称写进日志便于排查。
            // 一条 join 事件只能被一个客户端认领（否则多个 pending 会抢同一条事件）。
            // 只认「这次分发之后新出现的 agent」：项目里原有的 agent 重新心跳不算新入群，
            // 否则本次没派 workbuddy 却能把 pi 推断成 workbuddy 的入群。
            const foreign = joins.filter((join) => join.project_id === canonicalProject &&
              !wanted.some((want) => sameClient(want, join.client)) &&
              !claimedEvents.has(join.event_id) &&
              !preexistingAgents.has(String(join.agent_id || '')) &&
              (Number.isFinite(Date.parse(join.ts)) ? Date.parse(join.ts) >= startedAt - 2000 : true))
            if (foreign.length) {
              claimedEvents.add(foreign[0].event_id)
              value.state = 'JOINED'
              value.project_id = canonicalProject
              value.attribution = 'inferred'
              value.warning = 'CLIENT_NAME_MISMATCH'
              value.declared_client = foreign[0].client || null
              value.declared_agent = foreign[0].agent_id || null
              value.event_id = foreign[0].event_id
              mark(clientId, { state: 'joined', detail: '已入群（推断归属）', project_id: canonicalProject, inferred: true })
              await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId,
                ts: nowIso(), step: 'verify', status: 'inferred', event_id: foreign[0].event_id,
                project_id: canonicalProject, declared_client: foreign[0].client || null,
                reason: 'CLIENT_NAME_MISMATCH' })
            }
          }
        }
      }
      await sleep(1500)
    }
    // 对账：JOINED 必须能在项目真实参与者（agents/*.json）里找到对应 client，
    // 否则说明事件匹配错了（例如 stale join / 抢了别人的事件），如实降级。
    if (canonicalProject) {
      let participants = await projectParticipantClients(home, canonicalProject)
      if (participants) {
        // agents/*.json 可能比 join 事件晚写入几十毫秒：有一次降级就稍等再读一次，
        // 避免把「刚入群还没落盘」的客户端误降级。
        const wouldDowngrade = () => Object.entries(states).some(([clientId, value]) => {
          if (value.state !== 'JOINED') return false
          const declared = value.attribution === 'inferred' ? value.declared_client : clientId
          return !((declared && participants.has(normalizeClientId(declared))) ||
            participants.has(normalizeClientId(clientId)))
        })
        if (wouldDowngrade()) {
          await sleep(1500)
          participants = (await projectParticipantClients(home, canonicalProject)) || participants
        }
        for (const [clientId, value] of Object.entries(states)) {
          if (value.state !== 'JOINED') continue
          const declared = value.attribution === 'inferred' ? value.declared_client : clientId
          const present = (declared && participants.has(normalizeClientId(declared))) ||
            participants.has(normalizeClientId(clientId))
          if (!present) {
            value.state = 'INPUT_UNCERTAIN'
            value.reason = 'NOT_IN_PROJECT'
            mark(clientId, { state: 'uncertain', detail: '不在项目参与者中', reason: 'NOT_IN_PROJECT' })
            value.warning = 'JOINED_NOT_IN_PROJECT'
            value.project_participants = [...participants]
            await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId,
              ts: nowIso(), step: 'verify-reconcile', status: 'downgraded',
              reason: 'NOT_IN_PROJECT', project_id: canonicalProject,
              declared_client: declared || null, participants: [...participants] })
          }
        }
      }
    }

    for (const [clientId, value] of Object.entries(states)) {
      if (value.state !== 'SENT') continue
      value.state = 'INPUT_UNCERTAIN'
      value.reason = 'JOIN_TIMEOUT'
      mark(clientId, { state: 'uncertain', detail: '等待入群超时', reason: 'JOIN_TIMEOUT' })
      await appendJsonl(stepFile, { trace_id: trace, attempt_id: 'A1', client_id: clientId,
        ts: nowIso(), step: 'verify', status: 'timeout', reason: 'JOIN_TIMEOUT' })
    }
  }

  // 把「本次分发验证到的项目」与「插件里选的目录」记下来，供列表页显示"项目目录"
  if (!dryRun && checkedWorkdir) {
    const seenProjects = new Set(Object.values(states).map((v) => v && v.project_id).filter(Boolean))
    for (const projectId of seenProjects) {
      await rememberWorkdir(projectId, checkedWorkdir, { trace_id: trace })
    }
  }

  const joined = Object.entries(states).filter(([, v]) => v.state === 'JOINED').map(([k]) => k)
  const failed = Object.entries(states)
    .filter(([, v]) => ['FAILED', 'INPUT_UNCERTAIN'].includes(v.state)).map(([k]) => k)
  finishDispatchProgress(trace, {
    status: Object.values(states).some((v) => ['FAILED', 'INPUT_UNCERTAIN'].includes(v.state)) ? 'partial' : 'completed',
    joined,
    failed: Object.entries(states).filter(([, v]) => ['FAILED', 'INPUT_UNCERTAIN'].includes(v.state)).map(([k]) => k),
  })
  return {
    trace_id: trace, prompt: `/agent-swarm ${goal.trim().replace(/\s+/g, ' ')}`,
    workdir: checkedWorkdir || null, dry_run: dryRun,
    states, joined, failed,
    status: failed.length ? (joined.length ? 'PARTIAL' : 'FAILED') : 'COMPLETED',
    steps_file: stepFile,
  }
}

/* --------------------------------------------------------------- status -- */

// 列表页性能：以前每次 GET /overview 都串行起 2 个 Python 进程（capabilities + status，
// 各 300~700ms），ticker/分发/CLI 自检在跑时抢 CPU 会拖到数秒。看板事实源仍是 JSON 文件
// （与 Python 技能共享，不引入第二份数据库），这里只加：①两个 Python 调用并行；
// ②capabilities 长缓存（技能版本等几乎不变）；③整份 overview 短 TTL 读缓存，
// 写操作（dispatch/act）后主动失效，保证列表不会长时间显示旧数据。
const OVERVIEW_TTL_MS = 2500
const CAPS_TTL_MS = 60000
let OVERVIEW_CACHE = null
let CAPS_CACHE = null

export function invalidateOverviewCache() {
  OVERVIEW_CACHE = null
}

export async function overview() {
  const home = resolveHome()
  const now = Date.now()
  if (OVERVIEW_CACHE && OVERVIEW_CACHE.home === home && now - OVERVIEW_CACHE.at < OVERVIEW_TTL_MS) {
    return OVERVIEW_CACHE.payload
  }
  const config = await loadConfig(dataDir())
  const [capsResult, boardResult] = await Promise.all([
    (async () => {
      try {
        if (CAPS_CACHE && CAPS_CACHE.home === home && now - CAPS_CACHE.at < CAPS_TTL_MS) {
          return { caps: CAPS_CACHE.caps }
        }
        const caps = await capabilities(home)
        CAPS_CACHE = { home, at: Date.now(), caps }
        return { caps }
      } catch (error) { return { capabilityError: error.message } }
    })(),
    (async () => {
      try { return { board: await status(home) } } catch (error) { return { boardError: error.message } }
    })(),
  ])
  const caps = capsResult.caps || null
  const capabilityError = capsResult.capabilityError || null
  if (boardResult.boardError) {
    return { ok: false, error: boardResult.boardError, config, capabilities: caps }
  }
  const board = boardResult.board
  const projects = await enrichProjects(home, board.projects || [])
  // 列表倒序：最近有动静的项目排最前（updated_at 优先，退回 created_at）
  projects.sort((a, b) => {
    const ta = Date.parse(a.updated_at || a.created_at || '') || 0
    const tb = Date.parse(b.updated_at || b.created_at || '') || 0
    if (tb !== ta) return tb - ta
    return String(a.project_id).localeCompare(String(b.project_id))
  })
  // 附加"项目目录"：控制台分发时记录的工作目录（swarm 的 cwd 常是技能目录，不能直接用）
  const workdirMap = await readWorkdirMap()
  for (const project of projects) {
    const known = workdirMap[project.project_id]
    project.workdir = known ? known.workdir : null
    project.workdir_base = known ? (known.base || null) : null
  }
  const payload = {
    ok: true,
    skill: caps,
    capability_error: capabilityError,
    home,
    data_dir: dataDir(),
    clients: enabledClients(config).map((client) => ({
      id: client.id, name: client.display_name, method: client.method,
      port: client.port || null,
    })),
    projects,
    counts: {
      projects: projects.length,
      active: projects.filter((p) => p.status === 'active').length,
      open_tasks: projects.reduce((sum, p) => sum + (p.open_tasks || 0), 0),
      open_claims: projects.reduce((sum, p) => sum + (p.open_claims || 0), 0),
    },
  }
  OVERVIEW_CACHE = { home, at: Date.now(), payload }
  return payload
}

export async function listClients(options = {}) {
  const home = resolveHome()
  const config = await loadConfig(dataDir())
  // 并行探测：串行时 10 个客户端（含 3 个 CDP attach）要 1s+；并行后接近最慢的那一个。
  const reports = await Promise.all(Object.entries(config.clients).map(async ([id, client]) => {
    const report = { id, enabled: client.enabled, method: client.method,
      port: client.port || null, name: client.display_name }
    try {
      Object.assign(report, await probeClient(client, { cliCheck: options.cliCheck }))
    } catch (error) {
      report.injectable = false
      report.reason = error.code || 'PROBE_FAILED'
      report.detail = error.message
    }
    return report
  }))
  return { home, clients: reports, config }
}

export async function listTasks(project) {
  const home = resolveHome()
  const board = await status(home, project)
  const rows = []
  for (const entry of board.projects || []) rows.push(...(entry.tasks_by_status ? [] : []))
  return { projects: board.projects || [] }
}

/* ----------------------------------------------------------------- logs -- */

export async function readLogs({ project, client, limit = 200, trace } = {}) {
  const home = resolveHome()
  const projectsDir = path.join(home, 'projects')
  let dirs = []
  try { dirs = await fs.readdir(projectsDir) } catch { return { events: [], steps: [] } }
  const events = []
  for (const projectId of project ? [project] : dirs) {
    const eventsDir = path.join(projectsDir, projectId, 'board', 'events')
    let files = []
    try { files = await fs.readdir(eventsDir) } catch { continue }
    for (const file of files.filter((name) => name.endsWith('.jsonl')).sort().slice(-2)) {
      let text = ''
      try { text = await fs.readFile(path.join(eventsDir, file), 'utf8') } catch { continue }
      for (const line of text.split(/\r?\n/)) {
        if (!line.trim()) continue
        try {
          const event = JSON.parse(line)
          if (client && event.client !== client) continue
          if (trace && (event.details?.trace_id || '') !== trace) continue
          events.push({ project_id: projectId, ...event })
        } catch { /* skip */ }
      }
    }
  }
  events.sort((a, b) => String(a.ts).localeCompare(String(b.ts)))
  const steps = []
  const stepsDir = path.join(dataDir(), 'steps')
  let stepFiles = []
  try { stepFiles = await fs.readdir(stepsDir) } catch { /* none */ }
  for (const file of stepFiles.filter((name) => name.endsWith('.jsonl')).slice(-10)) {
    let text = ''
    try { text = await fs.readFile(path.join(stepsDir, file), 'utf8') } catch { continue }
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue
      try {
        const step = JSON.parse(line)
        if (client && step.client_id !== client) continue
        if (trace && step.trace_id !== trace) continue
        steps.push(step)
      } catch { /* skip */ }
    }
  }
  steps.sort((a, b) => String(a.ts).localeCompare(String(b.ts)))
  return {
    events: events.slice(-limit).reverse(),
    steps: steps.slice(-limit).reverse(),
  }
}

/* ------------------------------------------------------------- evolution -- */

const DETECTORS = [
  { id: 'DET-TASK-YIELDED', match: (e) => e.type === 'task.yielded', hint: '任务被让位：检查该客户端的额度/限流，或把任务拆小' },
  { id: 'DET-AGENT-FATIGUED', match: (e) => e.type === 'agent.fatigued', hint: '客户端被判疲劳：换模型/加配额/降并发' },
  { id: 'DET-TASK-AT-RISK', match: (e) => e.type === 'task.at_risk', hint: '任务被让位两次以上：先拆分再分配' },
  { id: 'DET-DELIVERY-REJECTED', match: (e) => e.type === 'delivery.rejected', hint: '交付被拒：检查证据质量门与验收标准' },
  { id: 'DET-ERROR-REPORTED', match: (e) => e.type === 'error.reported', hint: '出现显式错误上报：看详情是否可归类' },
  { id: 'DET-BUDGET-WARNING', match: (e) => e.type === 'budget.warning', hint: '预算告警：任务颗粒度可能过大' },
]

export async function evolutionCollect({ days = 7 } = {}) {
  const home = resolveHome()
  const since = Date.now() - days * 86400000
  const { events } = await readLogs({ limit: 20000 })
  const findings = []
  for (const detector of DETECTORS) {
    const hits = events.filter((event) => detector.match(event)
      && Date.parse(event.ts) >= since)
    if (!hits.length) continue
    findings.push({
      detector: detector.id,
      count: hits.length,
      clients: [...new Set(hits.map((hit) => hit.client).filter(Boolean))],
      projects: [...new Set(hits.map((hit) => hit.project_id))],
      evidence: hits.slice(-5).map((hit) => ({ event_id: hit.event_id, ts: hit.ts, summary: hit.summary })),
      hint: detector.hint,
    })
  }
  await fs.mkdir(path.join(dataDir(), 'evolution'), { recursive: true })
  const id = `E-${new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14)}`
  const report = { evolution_id: id, days, generated_at: nowIso(), home, findings }
  await fs.writeFile(path.join(dataDir(), 'evolution', `${id}.json`),
    JSON.stringify(report, null, 2), 'utf8')
  return report
}

export async function evolutionGate() {
  const root = await findSkillRoot()
  const checks = []
  const run = (name, command, args) => new Promise((resolve) => {
    // shell:true 在 Windows 上会经 cmd.exe → 必须 windowsHide，否则每次检查都闪一下黑窗
    const child = spawn(command, args, { cwd: root, shell: process.platform === 'win32', windowsHide: true })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk })
    child.stderr.on('data', (chunk) => { output += chunk })
    child.on('close', (code) => resolve({ name, ok: code === 0, exit_code: code,
      tail: output.slice(-600) }))
  })
  checks.push(await run('doctor', process.env.AGENT_SWARM_PYTHON || 'python',
    [path.join(root, 'scripts', 'swarm.py'), 'doctor', '--json']))
  checks.push(await run('tests', process.env.AGENT_SWARM_PYTHON || 'python',
    ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py']))
  return { skill_root: root, ok: checks.every((check) => check.ok), checks }
}

export async function evolutionDistribute({ version = '', mode = 'dry-run' } = {}) {
  const targets = [
    path.join(os.homedir(), '.agents', 'skills', 'agent-swarm'),
    path.join(os.homedir(), '.zcode', 'skills', 'agent-swarm'),
    path.join(os.homedir(), '.workbuddy', 'skills', 'agent-swarm'),
    path.join(os.homedir(), '.pi', 'agent', 'skills', 'agent-swarm'),
    path.join(os.homedir(), '.claude', 'skills', 'agent-swarm'),
    path.join(os.homedir(), '.codex', 'skills', 'agent-swarm'),
    path.join(os.homedir(), 'Doubao', 'skills', 'agent-swarm'),
  ]
  const results = []
  for (const target of targets) {
    let exists = true
    try { await fs.access(target) } catch { exists = false }
    const row = { target, exists }
    if (!exists) { row.action = 'skip'; row.reason = 'not installed'; results.push(row); continue }
    try {
      const dirty = await git(target, ['status', '--porcelain'])
      row.dirty = Boolean(dirty.trim())
      if (row.dirty) { row.action = 'skip'; row.reason = 'local changes'; results.push(row); continue }
      const backup = Boolean(await fs.access(path.join(target, '.git')))
      row.git = backup
      if (mode === 'dry-run') { row.action = 'would-update'; results.push(row); continue }
      const pull = await git(target, ['pull', '--ff-only', 'origin', 'main'])
      row.action = 'updated'
      row.output = pull.trim().slice(-300)
      const versionFile = path.join(target, 'scripts', 'swarmlib.py')
      const text = await fs.readFile(versionFile, 'utf8')
      row.version = (text.match(/SKILL_VERSION = "([^"]+)"/) || [])[1] || null
      row.ok = !version || row.version === version
    } catch (error) {
      row.action = 'failed'
      row.reason = error.message
    }
    results.push(row)
  }
  return { mode, version, results }
}

function git(cwd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn('git', args, { cwd, windowsHide: true })
    let out = ''
    let err = ''
    child.stdout.on('data', (chunk) => { out += chunk })
    child.stderr.on('data', (chunk) => { err += chunk })
    child.on('close', (code) => (code === 0 ? resolve(out) : reject(new Error(err || `git ${args[0]} failed`))))
  })
}

/* ---------------------------------------------------------------- actions -- */

export async function act({ action, project, agent = 'A-console', client = 'dsh', task, payload = {} }) {
  const home = resolveHome()
  // 控制台动作会改看板（认领/验收/审批）：列表缓存立刻失效。
  invalidateOverviewCache()
  switch (action) {
    case 'claim.renew':
      return runSkill('claim_task.py',
        ['renew', '--project', project, '--agent', agent, '--client', client, '--task', task], { home })
    case 'claim.release':
      return runSkill('claim_task.py',
        ['release', '--project', project, '--agent', agent, '--client', client,
          '--task', task, '--reason', payload.reason || 'console release'], { home })
    case 'delivery.verify':
      return runSkill('validate_delivery.py',
        ['verify', '--project', project, '--agent', agent, '--client', client,
          '--task', task, '--by', payload.by || agent], { home })
    case 'delivery.reject':
      return runSkill('validate_delivery.py',
        ['reject', '--project', project, '--agent', agent, '--client', client,
          '--task', task, '--by', payload.by || agent], { home })
    case 'approval.answer':
      return runSkill('approval.py',
        ['answer', '--project', project, '--agent', agent, '--client', client,
          '--task', task, '--decision', payload.decision || 'approve',
          '--by', payload.by || 'user:console'], { home })
    case 'task.let-go':
      return runSkill('handover.py',
        ['yield', '--project', project, '--agent', agent, '--client', client,
          '--task', task, '--reason', payload.reason || 'quota_exhausted'], { home })
    case 'watchdog':
      return runSkill('swarm.py', ['watchdog', '--dry-run'], { home })
    default:
      throw new PluginError('UNKNOWN_ACTION', `unknown action ${action}`)
  }
}

export {
  agents, capabilities, loadConfig, saveConfig, status, runSkill, findSkillRoot, recentJoins,
  PluginError, DriverError,
}
