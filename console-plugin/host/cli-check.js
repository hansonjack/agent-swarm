/**
 * CLI 客户端「能不能真跑」的两段式自检。
 *
 * 用户要求：**先确保 CLI 能正常运行，才能开始使用 CLI**。
 * `agy --version` 退出码是 0，但真跑 prompt 才暴露「GEMINI_API_KEY 未设置」——
 * 所以只验版本号是不够的，必须真跑一轮最小 prompt。
 *
 *   阶段一 version：跑 `--version`，证明二进制可执行
 *   阶段二 smoke  ：真跑一次最小 prompt（-p "只回复 OK"），证明 认证/模型/执行 全链路可用
 *
 * 记录：~/.dsh/agent-swarm-console/cli-checks.json（带时间戳；smoke 超过 TTL 视为需要重测）
 */
import nodeFs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawn } from 'node:child_process'

import { resolveWindowsShim, refreshedEnv } from './drivers.js'

export const CLI_CHECK_TTL_MS = 60 * 60 * 1000 // 1 小时
// 真跑一轮最小 prompt 的超时。实测 pi 冷启动 64s、偶发 122s 就被判 TIMEOUT，
// 于是一次分发直接跳过该客户端 → 先给足余量（可被 client.smoke_timeout_seconds 覆盖）。
const DEFAULT_SMOKE_TIMEOUT_MS = 180000
// 必须真执行一条命令：只回聊天内容的客户端不算「能跑 swarm 任务」。
const SMOKE_SENTINEL = 'AGENT_SWARM_CLI_OK'
const SMOKE_PROMPT = '请执行命令 echo ' + SMOKE_SENTINEL + '，然后只回复该命令的输出，不要做其它事。'

// 这些标记说明 CLI 起来了但「不可用」（缺 key / 未登录 / 模型不可用）
// 注意：unrecognized_model 这类只是告警（实测 claude 走 deepseek 中转仍能正常执行），
// 是否可用以 smoke 的哨兵执行结果为准，不要把告警当故障。
const UNAVAILABLE_PATTERNS = [
  /GEMINI_API_KEY/i, /ANTHROPIC_API_KEY/i, /OPENAI_API_KEY/i,
  /api key/i, /not logged in/i, /authentication/i, /unauthorized/i,
  /no credentials/i, /请先登录/i, /未登录/i,
]

export function cliCheckFile(dataDir) {
  return path.join(dataDir, 'cli-checks.json')
}

export function readCliChecks(dataDir) {
  try {
    const doc = JSON.parse(nodeFs.readFileSync(cliCheckFile(dataDir), 'utf8'))
    return { version: 1, updated_at: null, checks: {}, ...doc }
  } catch {
    return { version: 1, updated_at: null, checks: {} }
  }
}

function writeCliChecks(dataDir, doc) {
  try {
    nodeFs.mkdirSync(dataDir, { recursive: true })
    const target = cliCheckFile(dataDir)
    const temp = `${target}.${process.pid}.tmp`
    nodeFs.writeFileSync(temp, JSON.stringify(doc, null, 2), 'utf8')
    nodeFs.renameSync(temp, target)
  } catch { /* 落盘失败不影响判定 */ }
}

function runProbe(program, args, options = {}) {
  return new Promise((resolve) => {
    const timeoutMs = Number(options.timeoutMs || 20000)
    let stdout = ''
    let stderr = ''
    let child
    try {
      child = spawn(program, args, {
        cwd: options.cwd || os.tmpdir(),
        windowsHide: true,
        env: { ...refreshedEnv(), ...(options.env || {}) },
        stdio: ['ignore', 'pipe', 'pipe'],
      })
    } catch (error) {
      resolve({ ok: false, reason: 'SPAWN_FAILED', message: String(error.message).slice(0, 200) })
      return
    }
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* ignore */ }
      resolve({ ok: false, reason: 'TIMEOUT', timeout_ms: timeoutMs, output: (stdout || stderr).slice(0, 300) })
    }, timeoutMs)
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })
    child.on('error', (error) => {
      clearTimeout(timer)
      resolve({ ok: false, reason: 'SPAWN_ERROR', message: String(error.message).slice(0, 200) })
    })
    child.on('close', (code, signal) => {
      clearTimeout(timer)
      const out = (stdout || '').trim()
      const err = (stderr || '').trim()
      resolve({
        exit_code: code,
        signal: signal || null,
        output: (out || err).slice(0, 400),
        stdout: out.slice(0, 400),
        stderr: err.slice(0, 400),
      })
    })
  })
}

/** smoke 超时：client 级覆盖 > 调用方 options > 默认 180s。 */
function smokeTimeoutMs(client, options) {
  const perClient = Number((client && client.smoke_timeout_seconds) || 0)
  if (Number.isFinite(perClient) && perClient > 0) return perClient * 1000
  const fromOptions = Number((options && options.smokeTimeoutMs) || 0)
  if (Number.isFinite(fromOptions) && fromOptions > 0) return fromOptions
  return DEFAULT_SMOKE_TIMEOUT_MS
}

/** 阶段一：--version 能跑通。 */
async function checkVersion(program, prefixArgs, options) {
  const probe = await runProbe(program, [...prefixArgs, '--version'], { ...options, timeoutMs: 20000 })
  const ok = probe.exit_code === 0 && String(probe.output || '').length > 0
  return { ok, ...probe, reason: ok ? null : (probe.reason || 'VERSION_FAILED') }
}

/** 阶段二：真跑一轮最小 prompt，证明认证/模型可用。 */
async function checkSmoke(client, program, prefixArgs, options) {
  const template = (client.launch && Array.isArray(client.launch.arguments)) ? client.launch.arguments : []
  const permissionArgs = (client.permission && Array.isArray(client.permission.args)) ? client.permission.args : []
  const rendered = [...template, ...permissionArgs.filter((item) => !template.includes(item))]
    .map((item) => String(item).replaceAll('{prompt}', SMOKE_PROMPT).replaceAll('{workdir}', options.cwd || os.tmpdir()))
  const probe = await runProbe(program, [...prefixArgs, ...rendered], { ...options, timeoutMs: smokeTimeoutMs(client, options) })
  const text = `${probe.stdout || ''}\n${probe.stderr || ''}`
  const unavailable = UNAVAILABLE_PATTERNS.find((pattern) => pattern.test(text))
  // 必须看到哨兵值：证明它真的执行了命令（工具调用链路可用），而不只是会聊天。
  const executed = String(probe.stdout || '').includes(SMOKE_SENTINEL)
  const ok = probe.exit_code === 0 && !unavailable && executed
  let reason = null
  if (ok) reason = null
  else if (unavailable) reason = 'CLI_UNAVAILABLE:' + String(unavailable)
  else if (probe.reason) reason = probe.reason
  else if (probe.exit_code !== 0) reason = 'SMOKE_EXIT_' + probe.exit_code
  else reason = 'SMOKE_NO_OUTPUT'
  return { ok, ...probe, reason, prompt: SMOKE_PROMPT }
}

/**
 * 对单个 CLI 客户端做两段式自检并落盘。
 * options.stages: 'both'（默认）| 'version'
 */
export async function checkCli(client, dataDir, options = {}) {
  const stages = options.stages || 'both'
  const command = (client.launch || {}).command
  const started = Date.now()
  const base = {
    client: client.id || null,
    display_name: client.display_name || null,
    command: command || null,
    checked_at: new Date().toISOString(),
  }
  if (!command) return { ...base, ok: false, reason: 'NO_COMMAND', duration_ms: Date.now() - started }

  const shim = resolveWindowsShim(command)
  const program = shim ? shim.program : command
  const prefixArgs = shim ? shim.prefixArgs : []
  const plan = shim ? shim.plan : 'shell'

  const version = await checkVersion(program, prefixArgs, { cwd: options.workdir })
  let smoke = null
  if (stages === 'both' && version.ok) {
    smoke = await checkSmoke(client, program, prefixArgs, { ...options, smokeTimeoutMs: smokeTimeoutMs(client, options) })
  }
  const ok = Boolean(version.ok && (stages === 'version' || (smoke && smoke.ok)))
  const evidence = {
    ...base, plan, program,
    shim: shim ? shim.shim : null,
    version, smoke,
    ok,
    reason: ok ? null : (smoke ? smoke.reason : version.reason),
    // 兼容旧字段（健康页/闸门读 output/exit_code）
    output: (version.stdout || version.output || '').split('\n')[0].slice(0, 200),
    exit_code: version.exit_code,
    duration_ms: Date.now() - started,
  }
  if (dataDir) {
    const doc = readCliChecks(dataDir)
    doc.version = 2
    doc.updated_at = evidence.checked_at
    doc.checks = { ...(doc.checks || {}), [String(client.id || command)]: evidence }
    writeCliChecks(dataDir, doc)
  }
  return evidence
}

export async function checkAllClients(config, dataDir, options = {}) {
  const results = {}
  for (const [id, client] of Object.entries(config.clients || {})) {
    if (client.method !== 'cli') continue
    results[id] = await checkCli({ ...client, id }, dataDir, options)
  }
  return results
}

/** 分发闸门用：必须有新鲜且「两段都过」的记录。 */
export function verifiedCliEntry(dataDir, clientId, now = Date.now()) {
  const doc = readCliChecks(dataDir)
  const entry = (doc.checks || {})[clientId]
  if (!entry || !entry.ok) return null
  if (!entry.smoke || !entry.smoke.ok) return null
  const age = now - Date.parse(entry.checked_at || '')
  if (!Number.isFinite(age) || age > CLI_CHECK_TTL_MS) return null
  return entry
}
