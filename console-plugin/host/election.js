// 控制台新增：竞选溯源。汇总每个项目每轮选举的
// 状态/参选文档（含任务数与理由）/选票/计票/当选方式/digest/事件轨迹，
// 供「列表」页新 tab 展示；数据全部来自技能侧已落盘文件，只读。
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'

const read = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')) } catch { return null } }

/**
 * 汇总一个项目所有轮次的竞选数据。
 * 返回 [{ round, election, result, platforms: [...], ballots: [...], events: [...] }]
 */
export async function readElections(projectId) {
  const home = path.join(os.homedir(), '.agent-swarm', 'projects')
  const base = path.join(home, projectId, 'board', 'election')
  const rounds = []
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
