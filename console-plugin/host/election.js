// 控制台新增：竞选溯源。汇总每个项目每轮选举的
// 状态/参选文档（含任务数与理由）/选票/计票/当选方式/digest/事件轨迹，
// 供「列表」页新 tab 展示；数据全部来自技能侧已落盘文件，只读。
import { DEFAULT_SCORE_WEIGHTS } from './config.js'
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'

const read = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')) } catch { return null } }

/**
 * 项目里的 coordinator 智能体（谁到场、什么时候入群）。
 * 面板要显示「应到 / 到场 / 参选」三组人，光有 platform 是不够的：
 * 没提交方案的人也得看得见，否则只有 1 个参选人的轮次看起来像没办竞选。
 */
function readAgents(pdir) {
  const dir = path.join(pdir, 'agents')
  const rows = []
  let files = []
  try { files = fs.readdirSync(dir).filter((f) => f.endsWith('.json')) } catch { return rows }
  for (const file of files) {
    const doc = read(path.join(dir, file))
    if (!doc) continue
    const role = String((doc.metadata && doc.metadata.role) || doc.role || '')
    if (role && role !== 'coordinator') continue
    rows.push({
      agent_id: doc.agent_id || file.replace(/\.json$/, ''),
      client: String(doc.client || '').trim(),
      role: role || 'coordinator',
      joined_at: doc.joined_at || null,
      last_seen: doc.last_seen || null,
    })
  }
  return rows
}

const SCORE_LABELS = [
  ['outcomes', '目标 outcomes'],
  ['acceptance', '验收标准'],
  ['task_count', '任务草案数量'],
  ['atomic', '任务原子性'],
  ['deps', '无阻塞依赖'],
  ['risks', '风险与对策'],
  ['rationale', '参选理由'],
]

/**
 * 平台评分明细分项 —— 与 scripts/election.py 的 score_breakdown 同一套规则。
 * weights 来自配置页（defaults.election.score_weights），与 skill 冻结时用的权重一致；
 * 老轮次 result.json 没冻结分数时用这里实时复算。
 */
export function scoreBreakdown(doc, weights = DEFAULT_SCORE_WEIGHTS) {
  const weight = {}
  for (const [key] of SCORE_LABELS) {
    const value = Number(weights && weights[key])
    weight[key] = Number.isFinite(value) ? Math.max(0, Math.min(50, value)) : DEFAULT_SCORE_WEIGHTS[key]
  }
  if (Object.values(weight).reduce((a, b) => a + b, 0) <= 0) {
    for (const [key] of SCORE_LABELS) weight[key] = DEFAULT_SCORE_WEIGHTS[key]
  }
  const goal = (doc && doc.goal_refinement && typeof doc.goal_refinement === 'object') ? doc.goal_refinement : {}
  const outcomes = (goal.outcomes || []).filter((x) => String(x || '').trim())
  const acceptance = (goal.acceptance_criteria || []).filter((x) => String(x || '').trim())
  const tasks = (doc.tasks || []).filter((t) => t && typeof t === 'object')
  let atomic = 0
  for (const task of tasks) {
    const outputs = task.outputs || []
    const acc = task.acceptance_criteria || []
    const objective = String(task.objective || '')
    if (outputs.length <= 4 && acc.length <= 6 && objective.length <= 400) atomic += 1
  }
  const deps = tasks.reduce((sum, task) => sum + ((task.dependencies || []).length), 0)
  const risks = (goal.risks || []).filter((r) => r && typeof r === 'object' && r.mitigation)
  const parts = {
    outcomes: outcomes.length ? weight.outcomes : 0,
    acceptance: acceptance.length ? weight.acceptance : 0,
    // 任务数量按权重等比缩放（默认权重 10 时每任务 1.5 分）
    task_count: Math.min(weight.task_count, tasks.length * (weight.task_count / 10) * 1.5),
    atomic: tasks.length ? weight.atomic * (atomic / tasks.length) : 0,
    // 无依赖给满，有依赖给 2/3（与默认 15/10 的比例一致）
    deps: tasks.length ? (deps ? Math.round(weight.deps * 2 / 3 * 1000) / 1000 : weight.deps) : 0,
    risks: risks.length ? weight.risks : 0,
    rationale: doc.rationale ? weight.rationale : 0,
  }
  const total = Math.round(Math.min(100, Object.values(parts).reduce((a, b) => a + b, 0)) * 1000) / 1000
  return {
    total,
    parts: SCORE_LABELS.map(([key, label]) => ({
      key, label, max: weight[key], points: Math.round(parts[key] * 1000) / 1000,
    })),
    facts: {
      tasks: tasks.length, atomic_tasks: atomic, dependencies: deps,
      outcomes: outcomes.length, acceptance: acceptance.length, risks: risks.length,
    },
    weights: { ...weight },
  }
}

/**
 * 方案正文的实际字数（面板显示「方案 N 字」必须与内容一致）。
 * 以前显示的是 rationale 长度（几十字），而正文含目标/交付物/验收/任务草案约几千字，
 * 用户看到「方案 107 字」再去点开发现一大篇，直接判定数据不可信。
 */
function platformContentChars(doc) {
  const parts = []
  const gr = (doc && doc.goal_refinement) || {}
  for (const key of ['outcomes', 'deliverables', 'acceptance_criteria', 'constraints']) {
    for (const item of (gr[key] || [])) parts.push(String(item || ''))
  }
  for (const risk of (gr.risks || [])) {
    parts.push(String((risk && risk.risk) || ''), String((risk && risk.mitigation) || ''))
  }
  for (const task of (doc.tasks || [])) {
    if (!task || typeof task !== 'object') continue
    parts.push(String(task.title || ''), String(task.objective || ''))
    for (const key of ['inputs', 'outputs', 'acceptance_criteria', 'required_capabilities']) {
      for (const item of (task[key] || [])) parts.push(String(item || ''))
    }
  }
  parts.push(String(doc.rationale || ''))
  for (const item of (doc.assumptions || [])) parts.push(String(item || ''))
  for (const item of (doc.non_goals || [])) parts.push(String(item || ''))
  return parts.join('').length
}

/** 同一个客户端的多种写法：控制台配置用下划线（claude_code），Agent 自报连字符（claude-code）。 */
const normClient = (value) => String(value || '').trim().toLowerCase().replaceAll('_', '-')

/** 入群时间不晚于这一轮封盘 = 赶上了这轮竞选。 */
function joinedBy(agent, cutoffMs) {
  const ts = Date.parse(agent.joined_at || '')
  if (!Number.isFinite(ts)) return false
  return cutoffMs === null || ts <= cutoffMs
}

/**
 * 每轮的参选者名单 = 应到（election.expected_clients）∪ 到场（agents）∪ 已提交 platform。
 * 每个条目都带 submitted 标记；提交了的才可点开方案全文。
 */
function buildParticipants(round, agents) {
  const election = round.election || {}
  const result = round.result || {}
  const cutoff = Date.parse(result.sealed_at || election.sealed_at || '')
  const windowEnd = Number.isFinite(cutoff) ? cutoff : null
  const expected = Array.isArray(election.expected_clients) ? election.expected_clients : []
  const expectedSet = new Set(expected.map(normClient))
  const winner = normClient(result.winner_client || '')
  const byPlatform = new Map()
  for (const pf of round.platforms || []) {
    const client = normClient(pf.author_client || pf.platform_id || '')
    if (client) byPlatform.set(client, pf)
  }
  const joined = new Map()
  for (const agent of agents) {
    if (windowEnd !== null && !joinedBy(agent, windowEnd)) continue
    const key = normClient(agent.client || '')
    if (!key) continue
    if (!joined.has(key)) joined.set(key, [])
    joined.get(key).push(agent)
  }
  const ids = new Set([...expectedSet, ...joined.keys(), ...byPlatform.keys()])
  const rows = []
  for (const client of ids) {
    if (!client) continue
    const platform = byPlatform.get(client) || null
    const arrivals = joined.get(client) || []
    rows.push({
      client,
      expected: expectedSet.has(client),
      joined: arrivals.length > 0,
      joined_at: arrivals.length ? arrivals.map((item) => item.joined_at).filter(Boolean).sort()[0] : null,
      agents: arrivals.map((item) => item.agent_id).filter(Boolean),
      submitted: Boolean(platform),
      platform_id: platform ? (platform.platform_id || client) : null,
      winner: Boolean(winner) && winner === client,
    })
  }
  // 排序：提交了方案的在前（就是真正的参选人），其次到场，最后只应到没来。
  rows.sort((a, b) => {
    if (a.submitted !== b.submitted) return a.submitted ? -1 : 1
    if (a.joined !== b.joined) return a.joined ? -1 : 1
    return String(a.client).localeCompare(String(b.client))
  })
  return rows
}

/**
 * 汇总一个项目所有轮次的竞选数据。
 * 返回 [{ round, election, result, platforms: [...], ballots: [...], events: [...] }]
 */
/** 技能数据根目录：与 host/swarm.js 的 resolveHome() 保持一致（支持 AGENT_SWARM_HOME 覆盖）。 */
function swarmHome() {
  return process.env.AGENT_SWARM_HOME || path.join(os.homedir(), '.agent-swarm')
}

export async function readElections(projectId, options = {}) {
  const weights = (options && options.weights) || DEFAULT_SCORE_WEIGHTS
  const home = path.join(swarmHome(), 'projects')
  const base = path.join(home, projectId, 'board', 'election')
  const projectDir = path.join(home, projectId)
  const rounds = []
  const agents = readAgents(projectDir)
  let dirs = []
  try { dirs = fs.readdirSync(base).filter((name) => /^\d+$/.test(name)).sort((a, b) => Number(a) - Number(b)) } catch { return rounds }

  for (const roundDir of dirs) {
    const roundBase = path.join(base, roundDir)
    const round = Number(roundDir)
    const election = read(path.join(roundBase, 'election.json'))
    const result = read(path.join(roundBase, 'result.json'))
    const platforms = []
    const platformsDir = path.join(roundBase, 'platforms')
    try {
      for (const file of fs.readdirSync(platformsDir).filter((f) => f.endsWith('.json'))) {
        const doc = read(path.join(platformsDir, file))
        if (!doc) continue
        platforms.push({
          platform_id: doc.platform_id || file.replace(/\.json$/, ''),
          author_client: doc.author_client || null,
          author_agent: doc.author_agent || null,
          version: doc.version || null,
          updated_at: doc.updated_at || null,
          // 全文保留：参选方案是各客户端智能体写的，面板要能点开看完整方案
          //（目标细化 outcomes/验收/约束/风险、任务草案、理由、假设、非目标）。
          tasks_count: Array.isArray(doc.tasks) ? doc.tasks.length : 0,
          tasks: Array.isArray(doc.tasks) ? doc.tasks : [],
          goal_refinement: (doc.goal_refinement && typeof doc.goal_refinement === 'object') ? doc.goal_refinement : {},
          rationale: String(doc.rationale || ''),
          // 面板「方案 N 字」用这个：正文实际字数（含目标/验收/任务草案），不是 rationale 长度。
          content_chars: platformContentChars(doc),
          // 评分明细：面板「metrics 决胜」时展示（与 skill 的 score_breakdown 同规则）
          score_detail: scoreBreakdown(doc, weights),
          assumptions: Array.isArray(doc.assumptions) ? doc.assumptions : [],
          non_goals: Array.isArray(doc.non_goals) ? doc.non_goals : [],
          capabilities: Array.isArray(doc.capabilities) ? doc.capabilities : [],
          file: path.join(platformsDir, file),
        })
      }
    } catch { /* no platforms dir */ }
    const ballots = []
    const ballotsDir = path.join(roundBase, 'ballots')
    try {
      for (const file of fs.readdirSync(ballotsDir).filter((f) => f.endsWith('.json'))) {
        const doc = read(path.join(ballotsDir, file))
        if (!doc) continue
        ballots.push({
          voter_client: doc.voter_client || null,
          voter_agent: doc.voter_agent || null,
          voted_for: doc.voted_for || null,
          reason: String(doc.reason || ''),
          voted_at: doc.voted_at || null,
          file: path.join(ballotsDir, file),
        })
      }
    } catch { /* no ballots dir */ }
    rounds.push({
      round, election, result, platforms, ballots, events: [],
      // 参选者名单：应到 ∪ 到场 ∪ 已提交，每项带 submitted/joined/winner 标记。
      // 面板据此把「谁参选了、谁到场没交方案、谁没来」一次列全，而不是只列交了方案的。
      participants: buildParticipants({ election, result, platforms }, agents),
      // 统一摘要字段：result_digest 写在 election.json，platforms/ballots 摘要在 result.json。
      // 消费者不需要知道文件布局，直接读 digests 即可复算防篡改。
      digests: {
        result: (election && election.result_digest) || (result && result.result_digest) || null,
        platforms: (result && result.platforms_digest) || null,
        ballots: (result && result.ballots_digest) || null,
      },
      sealed_by: (result && result.sealed_by) || null,
      sealed_at: (result && result.sealed_at) || (election && election.sealed_at) || null,
      platforms_dir: platformsDir,
      ballots_dir: ballotsDir,
    })
  }

  // 事件轨迹（election.*）——按 project 汇总后回填到每一轮
  const events = []
  const eventsDir = path.join(home, projectId, 'board', 'events')
  try {
    for (const file of fs.readdirSync(eventsDir).filter((f) => f.endsWith('.jsonl'))) {
      for (const line of fs.readFileSync(path.join(eventsDir, file), 'utf8').split('\n').filter(Boolean)) {
        try {
          const event = JSON.parse(line)
          if (!String(event.type || '').startsWith('election.')) continue
          events.push({ project_id: projectId, ...event })
        } catch { /* skip bad line */ }
      }
    }
  } catch { /* no events dir */ }
  events.sort((a, b) => String(a.ts).localeCompare(String(b.ts)))
  // 事件未必带 round 字段：用该轮的 opened_at→下一轮 opened_at（或末尾）时间窗归属。
  const openedAt = (round) => {
    const ts = round.election?.opened_at || round.result?.sealed_at || ''
    return ts ? Date.parse(ts) : 0
  }
  const opens = rounds.map((round) => openedAt(round)).sort((a, b) => a - b)
  for (const round of rounds) {
    const start = openedAt(round)
    const later = opens.filter((t) => t > start)
    const stop = later.length ? Math.min(...later) : Number.MAX_SAFE_INTEGER
    round.events = events.filter((event) => {
      const ts = Date.parse(event.ts || '')
      return ts >= start && ts < stop
    })
  }
  return rounds
}
