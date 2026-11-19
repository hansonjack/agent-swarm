/** Skill CLI bridge: run the Python skill and parse its JSON envelope. */
import { spawn } from 'node:child_process'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

export const SKILL_CANDIDATES = [
  path.join(os.homedir(), '.agents', 'skills', 'agent-swarm'),
  path.join(os.homedir(), '.zcode', 'skills', 'agent-swarm'),
  path.join(os.homedir(), '.workbuddy', 'skills', 'agent-swarm'),
  path.join(os.homedir(), '.pi', 'agent', 'skills', 'agent-swarm'),
  path.join(os.homedir(), '.claude', 'skills', 'agent-swarm'),
  path.join(os.homedir(), '.codex', 'skills', 'agent-swarm'),
  'D:/agentswarm/agent-swarm',
]

export class PluginError extends Error {
  constructor(code, message, details = {}) {
    super(message)
    this.code = code
    this.details = details
  }
}

export async function findSkillRoot() {
  for (const candidate of SKILL_CANDIDATES) {
    try {
      const stat = await fs.stat(path.join(candidate, 'scripts', 'swarm.py'))
      if (stat.isFile()) return candidate
    } catch { /* try next */ }
  }
  throw new PluginError('SKILL_NOT_FOUND',
    'agent-swarm skill not found; install it or set AGENT_SWARM_SKILL_DIR',
    { tried: SKILL_CANDIDATES })
}

export function resolveHome() {
  return process.env.AGENT_SWARM_HOME || path.join(os.homedir(), '.agent-swarm')
}

function pythonCommand() {
  return process.env.AGENT_SWARM_PYTHON || 'python'
}

/** Run one skill script and return its `data` payload. */
export async function runSkill(script, args = [], { home, timeoutMs = 180000 } = {}) {
  const root = await findSkillRoot()
  const argv = [path.join(root, 'scripts', script), ...args, '--home', home || resolveHome(), '--json']
  const child = spawn(pythonCommand(), argv, {
    cwd: root,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    windowsHide: true,
  })
  let stdout = ''
  let stderr = ''
  child.stdout.on('data', (chunk) => { stdout += chunk })
  child.stderr.on('data', (chunk) => { stderr += chunk })
  const timer = setTimeout(() => child.kill(), timeoutMs)
  const code = await new Promise((resolve) => child.on('close', resolve))
  clearTimeout(timer)
  let envelope = null
  try { envelope = JSON.parse(stdout.trim()) } catch { /* handled below */ }
  if (!envelope) {
    throw new PluginError('SKILL_BAD_OUTPUT',
      `${script} returned non-JSON output (exit ${code})`,
      { stdout: stdout.slice(-800), stderr: stderr.slice(-800) })
  }
  if (code !== 0 || envelope.ok !== true) {
    const error = envelope.error || {}
    throw new PluginError(error.code || 'SKILL_FAILED',
      error.message || `${script} failed with exit ${code}`,
      { ...(error.details || {}), stderr: stderr.slice(-800) })
  }
  return envelope.data ?? {}
}

export async function capabilities(home) {
  return runSkill('swarm.py', ['capabilities'], { home })
}

export async function status(home, project) {
  const args = ['status']
  if (project) args.push('--project', project)
  return runSkill('swarm.py', args, { home })
}

export async function agents(home, project) {
  const args = ['agents']
  if (project) args.push('--project', project)
  return runSkill('swarm.py', args, { home })
}

export async function claimAction(home, action, { project, agent, client, task, extra = [] }) {
  return runSkill('claim_task.py',
    [action, '--project', project, '--agent', agent, '--client', client, '--task', task, ...extra],
    { home })
}

export async function verifyDelivery(home, { project, agent, client, task, by, reject = false }) {
  const args = reject ? ['reject'] : ['verify']
  return runSkill('validate_delivery.py',
    [...args, '--project', project, '--agent', agent, '--client', client, '--task', task, '--by', by],
    { home })
}

export async function answerApproval(home, { project, agent, client, task, decision, note }) {
  const args = ['answer', '--project', project, '--agent', agent, '--client', client,
    '--task', task, '--decision', decision, '--by', 'user:console']
  if (note) args.push('--note', note)
  return runSkill('approval.py', args, { home })
}

export async function handoverAction(home, action, { project, agent, client, task, extra = [] }) {
  return runSkill('handover.py',
    [action, '--project', project, '--agent', agent, '--client', client, '--task', task, ...extra],
    { home })
}

export async function watchdog(home, project) {
  const args = ['watchdog', '--dry-run']
  if (project) args.push('--project', project)
  return runSkill('swarm.py', args, { home })
}

/**
 * Read agent.joined events straight from the board (read-only).
 *
 * 性能：事件文件按天滚动，只解析「不早于 since 那天」的文件；解析结果按
 * (路径, mtime, size) 缓存，verify 循环里每 1.5s 的轮询不会重复解析没变的文件。
 */
const JOIN_FILE_CACHE = new Map()

function eventFilesSince(files, sinceEpochMs) {
  // 文件名形如 2026-11-19.jsonl；无日期的文件（老格式/异常）一律保留。
  const sinceDay = new Date(sinceEpochMs).toISOString().slice(0, 10)
  return files
    .filter((name) => name.endsWith('.jsonl'))
    .filter((name) => {
      const day = /^(\d{4}-\d{2}-\d{2})/.exec(name)
      return day ? day[1] >= sinceDay : true
    })
    .sort()
    .slice(-3)
}

async function parseJoinFile(filePath) {
  let stat = null
  try { stat = await fs.stat(filePath) } catch { return [] }
  const cached = JOIN_FILE_CACHE.get(filePath)
  if (cached && cached.mtimeMs === stat.mtimeMs && cached.size === stat.size) return cached.events
  let text = ''
  try { text = await fs.readFile(filePath, 'utf8') } catch { return [] }
  const events = []
  for (const line of text.split(/\r?\n/)) {
    if (!line.includes('agent.joined') && !line.includes('re-entered')) continue
    try {
      const event = JSON.parse(line)
      const reentered = event.type === 'agent.heartbeat' &&
        /re-entered|following the board/.test(String(event.summary || ''))
      if (event.type !== 'agent.joined' && !reentered) continue
      events.push(event)
    } catch { /* skip malformed */ }
  }
  JOIN_FILE_CACHE.set(filePath, { mtimeMs: stat.mtimeMs, size: stat.size, events })
  // 缓存上限：避免长期运行无限增长
  if (JOIN_FILE_CACHE.size > 2000) {
    const oldest = JOIN_FILE_CACHE.keys().next().value
    JOIN_FILE_CACHE.delete(oldest)
  }
  return events
}

export async function recentJoins(home, sinceEpochMs, limit = 400) {
  const projectsDir = path.join(home, 'projects')
  let dirs = []
  try { dirs = await fs.readdir(projectsDir) } catch { return [] }
  const joins = []
  for (const projectId of dirs) {
    const eventsDir = path.join(projectsDir, projectId, 'board', 'events')
    let files = []
    try { files = await fs.readdir(eventsDir) } catch { continue }
    for (const file of eventFilesSince(files, sinceEpochMs)) {
      for (const event of await parseJoinFile(path.join(eventsDir, file))) {
        const ts = Date.parse(event.ts)
        if (Number.isFinite(ts) && ts < sinceEpochMs) continue
        joins.push({ project_id: projectId, ...event })
        if (joins.length >= limit) return joins
      }
    }
  }
  return joins
}
