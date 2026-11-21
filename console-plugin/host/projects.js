/**
 * Read-only project detail for the console "列表" tab.
 *
 * The skill's files are the single authority: PROJECT.json says what the goal
 * was, board/tasks carries created_by (分派) and claim history (处理),
 * delivery/*.json carries verified_by (验证). This module only reads them —
 * it never writes the board, and it does not depend on the monitor SQLite DB.
 *
 * Goal text: the console dispatches `/agent-swarm <goal>`, and the skill writes
 * the verbatim goal to `<home>/input/auto-goals/<goal_key>.txt`. That file is
 * the best "what the user typed in the plugin" record; PROJECT.json's
 * `goal.statement` / `name` are the fallbacks for older projects.
 */
// 客户端名归一：claude_code（配置/旧事件）与 claude-code（Agent 自报）视为同一个。
// 面板各处必须同一口径，否则同一台机器在参选者/投票/事件/参与者表里显示成两个人。
const normClient = (value) => (value ? String(value).trim().toLowerCase().replaceAll('_', '-') : value)
import fs from 'node:fs/promises'
import path from 'node:path'

const PROJECT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/

async function readText(file) {
  try {
    return (await fs.readFile(file, 'utf8')).replace(/^\uFEFF/, '')
  } catch {
    return ''
  }
}

async function readJson(file) {
  const text = await readText(file)
  if (!text.trim()) return null
  try { return JSON.parse(text) } catch { return null }
}

async function namesEndingWith(dir, suffix) {
  try {
    const names = await fs.readdir(dir)
    return names.filter((name) => name.endsWith(suffix)).sort()
  } catch {
    return []
  }
}

function jsonNames(dir) {
  return namesEndingWith(dir, '.json')
}

function projectDir(home, projectId) {
  return path.join(home, 'projects', projectId)
}

function usage(code, message) {
  return Object.assign(new Error(message), { code })
}

function taskNumber(taskId) {
  const match = /^T-(\d+)/i.exec(String(taskId || ''))
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER
}

function timeOf(value) {
  const parsed = Date.parse(String(value || ''))
  return Number.isFinite(parsed) ? parsed : 0
}

async function goalForProject(home, meta, fallbackName) {
  const goalKey = meta && typeof meta.goal_key === 'string' ? meta.goal_key : ''
  if (goalKey) {
    const verbatim = (await readText(path.join(home, 'input', 'auto-goals', `${goalKey}.txt`))).trim()
    if (verbatim) return { goal: verbatim, source: 'plugin-input' }
  }
  const statement = meta && meta.goal && typeof meta.goal.statement === 'string'
    ? meta.goal.statement.trim()
    : ''
  if (statement) return { goal: statement, source: 'project-goal' }
  return { goal: String(fallbackName || '').trim(), source: 'project-name' }
}

/** Add verbatim goal text + fresh PROJECT.json timestamps to skill status entries. */
export async function enrichProjects(home, projects = []) {
  return Promise.all((projects || []).map(async (project) => {
    const meta = await readJson(path.join(projectDir(home, project.project_id), 'PROJECT.json'))
    const { goal, source } = await goalForProject(home, meta, project.name)
    return {
      ...project,
      goal,
      goal_source: source,
      goal_key: (meta && meta.goal_key) || null,
      created_at: (meta && meta.created_at) || null,
      updated_at: (meta && meta.updated_at) || null,
      created_by: (meta && meta.created_by) || null,
      owner: (meta && meta.owner) || project.owner || null,
      closure_owner: project.closure_owner || (meta && meta.closure_owner) || null,
    }
  }))
}

function normalizedClaim(claim) {
  return {
    task_id: claim.task_id || null,
    claim_seq: Number(claim.claim_seq) || 0,
    agent_id: claim.agent_id || claim.claimed_by || null,
    client: normClient(claim.client) || null,
    claimed_at: claim.claimed_at || null,
    lease_until: claim.lease_until || null,
    renewed_at: claim.renewed_at || null,
    fencing_token: claim.fencing_token || null,
    status: claim.status || null,
    takeover_of: claim.takeover_of || null,
    release_reason: claim.release_reason || null,
  }
}

function normalizedDelivery(delivery) {
  return {
    delivery_id: delivery.delivery_id || null,
    task_id: delivery.task_id || null,
    agent_id: delivery.agent_id || null,
    status: delivery.status || null,
    summary: delivery.summary || '',
    submitted_at: delivery.submitted_at || null,
    verified_at: delivery.verified_at || null,
    verified_by: delivery.verified_by || null,
    artifacts: Array.isArray(delivery.artifacts) ? delivery.artifacts : [],
    acceptance: Array.isArray(delivery.acceptance) ? delivery.acceptance : [],
    tests: Array.isArray(delivery.tests) ? delivery.tests : [],
    known_limits: Array.isArray(delivery.known_limits) ? delivery.known_limits : [],
    follow_ups: Array.isArray(delivery.follow_ups) ? delivery.follow_ups : [],
  }
}

/**
 * Read one project and its task board.
 * Returns { project, agents, tasks, project_events }.
 */
export async function readProjectDetail(home, projectId) {
  const id = String(projectId || '').trim()
  if (!id || !PROJECT_ID_RE.test(id) || id.includes('..')) {
    throw usage('USAGE', `invalid project id: ${id}`)
  }
  const dir = projectDir(home, id)
  const meta = await readJson(path.join(dir, 'PROJECT.json'))
  if (!meta) throw usage('USAGE', `project not found: ${id}`)

  const [agentNames, taskNames, claimLiveNames, claimHistoryNames, deliveryNames, eventNames] =
    await Promise.all([
      jsonNames(path.join(dir, 'agents')),
      jsonNames(path.join(dir, 'board', 'tasks')),
      jsonNames(path.join(dir, 'board', 'claims')),
      jsonNames(path.join(dir, 'board', 'claims', 'history')),
      jsonNames(path.join(dir, 'delivery')),
      namesEndingWith(path.join(dir, 'board', 'events'), '.jsonl'),
    ])

  const [agentDocs, taskDocs, claimLiveDocs, claimHistoryDocs, deliveryDocs] = await Promise.all([
    Promise.all(agentNames.map((name) => readJson(path.join(dir, 'agents', name)))),
    Promise.all(taskNames.map((name) => readJson(path.join(dir, 'board', 'tasks', name)))),
    Promise.all(claimLiveNames.map((name) => readJson(path.join(dir, 'board', 'claims', name)))),
    Promise.all(claimHistoryNames.map((name) => readJson(path.join(dir, 'board', 'claims', 'history', name)))),
    Promise.all(deliveryNames.map((name) => readJson(path.join(dir, 'delivery', name)))),
  ])

  // Last event files are enough for a task timeline (events rotate by day).
  const recentEventFiles = eventNames.slice(-4)
  const eventTexts = await Promise.all(recentEventFiles.map((name) =>
    readText(path.join(dir, 'board', 'events', name))))
  const events = []
  for (const text of eventTexts) {
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue
      try {
        const event = JSON.parse(line)
        events.push({
          event_id: event.event_id || null,
          ts: event.ts || null,
          type: event.type || '',
          agent_id: event.agent_id || null,
          client: normClient(event.client) || null,
          task_id: event.task_id || null,
          summary: event.summary || '',
        })
      } catch { /* skip malformed line */ }
    }
  }
  events.sort((a, b) => String(a.ts).localeCompare(String(b.ts)))

  const agents = []
  const agentIndex = new Map()
  for (const agent of agentDocs) {
    if (!agent || !agent.agent_id) continue
    const record = {
      agent_id: agent.agent_id,
      name: agent.name || agent.agent_id,
      client: normClient(agent.client) || null,
      role: (agent.metadata && agent.metadata.role) || null,
      parent_agent: (agent.metadata && agent.metadata.parent_agent) || null,
      status: agent.status || null,
      joined_at: agent.joined_at || null,
      last_seen: agent.last_seen || null,
      current_tasks: Array.isArray(agent.current_tasks) ? agent.current_tasks : [],
    }
    agents.push(record)
    agentIndex.set(record.agent_id, record)
  }
  agents.sort((a, b) => String(a.agent_id).localeCompare(String(b.agent_id)))

  const claimsByTask = new Map()
  for (const doc of [...claimLiveDocs, ...claimHistoryDocs]) {
    if (!doc || !doc.task_id) continue
    const claim = normalizedClaim(doc)
    if (!claimsByTask.has(claim.task_id)) claimsByTask.set(claim.task_id, [])
    const list = claimsByTask.get(claim.task_id)
    if (!list.some((item) => item.claim_seq === claim.claim_seq)) list.push(claim)
  }
  for (const list of claimsByTask.values()) list.sort((a, b) => a.claim_seq - b.claim_seq)

  const deliveriesByTask = new Map()
  for (const doc of deliveryDocs) {
    if (!doc || !doc.task_id) continue
    const delivery = normalizedDelivery(doc)
    if (!deliveriesByTask.has(delivery.task_id)) deliveriesByTask.set(delivery.task_id, [])
    deliveriesByTask.get(delivery.task_id).push(delivery)
  }
  for (const list of deliveriesByTask.values()) {
    list.sort((a, b) => timeOf(a.verified_at || a.submitted_at) - timeOf(b.verified_at || b.submitted_at))
  }

  const eventsByTask = new Map()
  const projectEvents = []
  for (const event of events) {
    if (event.task_id) {
      if (!eventsByTask.has(event.task_id)) eventsByTask.set(event.task_id, [])
      eventsByTask.get(event.task_id).push(event)
    } else {
      projectEvents.push(event)
    }
  }

  const tasks = []
  for (const doc of taskDocs) {
    if (!doc || !doc.task_id) continue
    const claims = claimsByTask.get(doc.task_id) || []
    const deliveries = deliveriesByTask.get(doc.task_id) || []
    const verifiedDelivery = [...deliveries].reverse().find((item) => item.verified_by) || null
    const delivery = verifiedDelivery || deliveries[deliveries.length - 1] || null
    const latestClaim = claims[claims.length - 1] || null

    const assignedBy = doc.created_by || null
    // 处理者优先取交付者（真正产出交付物的人），没有交付时退回最后一次认领。
    const processedBy = (delivery && delivery.agent_id) || (latestClaim && latestClaim.agent_id) || null
    const verifiedBy = (delivery && delivery.verified_by) || (doc.result && doc.result.verified_by) || null
    const verifiedAt = (delivery && delivery.verified_at) || (doc.result && doc.result.verified_at) || null

    tasks.push({
      task_id: doc.task_id,
      title: doc.title || '',
      type: doc.type || null,
      status: doc.status || null,
      priority: doc.priority ?? null,
      risk_level: doc.risk_level || null,
      objective: doc.objective || '',
      inputs: Array.isArray(doc.inputs) ? doc.inputs : [],
      outputs: Array.isArray(doc.outputs) ? doc.outputs : [],
      acceptance_criteria: Array.isArray(doc.acceptance_criteria) ? doc.acceptance_criteria : [],
      dependencies: Array.isArray(doc.dependencies) ? doc.dependencies : [],
      created_at: doc.created_at || null,
      updated_at: doc.updated_at || null,
      parent_task_id: doc.parent_task_id || null,
      // 分派（创建任务）→ 处理（交付/认领）→ 验证（验收交付）
      assigned_by: assignedBy,
      assigned_by_client: normClient(assignedBy && agentIndex.has(assignedBy) ? agentIndex.get(assignedBy).client : null),
      processed_by: processedBy,
      processed_by_client: processedBy
        ? normClient(delivery && delivery.agent_id === processedBy
          ? (agentIndex.get(processedBy)?.client || null)
          : (latestClaim && latestClaim.agent_id === processedBy ? latestClaim.client : (agentIndex.get(processedBy)?.client || null)))
        : null,
      claimed_at: latestClaim ? latestClaim.claimed_at : null,
      claim_status: latestClaim ? latestClaim.status : null,
      lease_until: latestClaim ? latestClaim.lease_until : null,
      verified_by: verifiedBy,
      verified_by_client: verifiedBy && agentIndex.has(verifiedBy)
        ? normClient(agentIndex.get(verifiedBy).client)
        : null,
      verified_at: verifiedAt,
      independent_verify: Boolean(verifiedBy && processedBy && verifiedBy !== processedBy),
      delivery: delivery
        ? {
          delivery_id: delivery.delivery_id,
          status: delivery.status,
          summary: delivery.summary,
          submitted_at: delivery.submitted_at,
          verified_at: delivery.verified_at,
          verified_by: delivery.verified_by,
          artifacts: delivery.artifacts,
          acceptance: delivery.acceptance,
          tests: delivery.tests,
          known_limits: delivery.known_limits,
          follow_ups: delivery.follow_ups,
        }
        : null,
      result_summary: (doc.result && doc.result.summary) || (delivery && delivery.summary) || '',
      claims,
      events: (eventsByTask.get(doc.task_id) || []).slice(-30),
    })
  }
  tasks.sort((a, b) => taskNumber(a.task_id) - taskNumber(b.task_id))

  const counts = {}
  for (const task of tasks) {
    const key = task.status || 'unknown'
    counts[key] = (counts[key] || 0) + 1
  }
  const { goal, source } = await goalForProject(home, meta, meta.name)

  return {
    project: {
      project_id: meta.project_id || id,
      name: meta.name || '',
      status: meta.status || null,
      phase: meta.phase || null,
      goal,
      goal_source: source,
      goal_key: meta.goal_key || null,
      created_at: meta.created_at || null,
      updated_at: meta.updated_at || null,
      created_by: meta.created_by || null,
      owner: meta.owner || null,
      planner: meta.planner || null,
      planner_client: meta.planner_client || null,
      closure_owner: meta.closure_owner || null,
      // 老项目没有 first_entrant 字段时退回创建者（面板别显示成「—」）
  first_entrant: meta.first_entrant || meta.created_by || null,
      election: meta.election || null,
      policy: meta.policy || null,
      counts: {
        tasks: tasks.length,
        completed: counts.completed || 0,
        verified: tasks.filter((task) => task.verified_by).length,
        open: (counts.proposed || 0) + (counts.ready || 0) + (counts.claimed || 0)
          + (counts.in_progress || 0) + (counts.review || 0) + (counts.blocked || 0)
          + (counts.needs_approval || 0),
        by_status: counts,
      },
    },
    agents,
    tasks,
    project_events: projectEvents.slice(-40),
  }
}
