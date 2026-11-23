/**
 * DSH-native driver: create a real Session in the Host's own Workspace and
 * submit the prompt as that Session's first user message.
 *
 * 为什么不是 CDP：DSH 自己就在这个进程里，驱动自己的网页要多开一个浏览器
 * 上下文、还会依赖页面状态；宿主本身暴露了 workspaceRegistry /
 * sessionController，直接调服务才是原生路径。
 *
 * 铁律（该插件体系第一大坑）：宿主服务必须「用的时候」再取。
 * `sessionController` / `workspaceRegistry` / `permissionPresets` 这些行通常
 * 晚于插件 apply 才激活；apply 时 `ctx.get(...)` 会得到 undefined 并被闭包/
 * 字段固化，之后永久取不到，而且不报错、只表现为降级。所以这里只保存
 * Context 对象本身（它是稳定的），每次 probe / inject 都重新 get 一次。
 */
import fs from 'node:fs/promises'
import path from 'node:path'

/** 由 index.js 的 apply(ctx) 注入；只存 Context，不存任何宿主服务。 */
let HOST_CTX = null

/** 记下宿主 Context（apply 时调用一次即可，服务仍在每次使用时解析）。 */
export function setHostContext(ctx) {
  HOST_CTX = ctx || null
}

/** 当前宿主 Context（测试/探针用）。 */
export function getHostContext() {
  return HOST_CTX
}

/**
 * DSH 自己的工作区列表（侧边栏「工作区」那一栏）。
 * 面板的目录选择器用它来展示"选择已有工作区"，与原生体验一致。
 */
export async function listDshWorkspaces() {
  const registry = resolveService('workspaceRegistry')
  if (!registry || typeof registry.list !== 'function') return { ok: false, reason: 'WORKSPACE_REGISTRY_UNAVAILABLE', items: [] }
  try {
    const rows = await registry.list() || []
    const items = rows.map((row) => ({
      id: row && (row.id || row.workspaceId) || null,
      title: row && (row.title || row.name) || null,
      path: row && (row.path || row.directory) || null,
      archived: Boolean(row && row.archived),
    })).filter((item) => item.path)
    return { ok: true, items }
  } catch (error) {
    return { ok: false, reason: 'WORKSPACE_LIST_FAILED', message: String(error.message || error), items: [] }
  }
}

export class NativeError extends Error {
  constructor(code, message, details = {}) {
    super(message)
    this.code = code
    this.details = details
  }
}

/**
 * 惰性解析一个宿主服务。`ctx.get` 对未知服务名可能抛错，也可能是 undefined；
 * 两种情况都归一成 undefined（探针要如实报告「没拿到」而不是崩）。
 */
function resolveService(name) {
  const ctx = HOST_CTX
  if (!ctx || typeof ctx.get !== 'function') return undefined
  try {
    return ctx.get(name) ?? undefined
  } catch {
    return undefined
  }
}

function requireContext() {
  if (!HOST_CTX || typeof HOST_CTX.get !== 'function') {
    throw new NativeError('DSH_NATIVE_UNAVAILABLE',
      '宿主 Context 未注入（index.js 未调用 setHostContext，或插件未在宿主进程内加载）')
  }
  return HOST_CTX
}

/** 检查服务存在且具备给定方法；返回 { present, missing, methods }。 */
function inspectService(name, methods) {
  const service = resolveService(name)
  if (!service) return { name, present: false, missing: [...methods], methods: [] }
  const missing = methods.filter((method) => typeof service[method] !== 'function')
  return {
    name,
    present: missing.length === 0,
    missing,
    methods: methods.filter((method) => typeof service[method] === 'function'),
  }
}

/** 注入链路真正必需的两个服务（建工作区 → 建会话 → 发消息）。 */
const REQUIRED_SERVICES = [
  { name: 'workspaceRegistry', methods: ['resolveByPath', 'create'] },
  { name: 'sessionController', methods: ['create', 'prompt'] },
]

/** 权限与活会话句柄：缺了就降级，但如实报告，不假装注入成功。 */
const SUPPORT_SERVICES = [
  { name: 'sessions', methods: ['get'] },
  { name: 'permissionPresets', methods: ['set', 'current'] },
]

/** DSH 的「完全访问」= permission preset `danger-full-access`（sandbox=danger-full-access + approval=never）。 */
export const FULL_ACCESS_PRESET = 'danger-full-access'

/**
 * 如实探测宿主服务是否真的拿到（供 `GET /clients` 的 injectable 用）。
 * @returns {Promise<{available:boolean, services:object, missing:string[], permission:boolean, reason?:string}>}
 */
export async function probeDshNative() {
  const services = {}
  const missing = []
  for (const spec of [...REQUIRED_SERVICES, ...SUPPORT_SERVICES]) {
    const report = inspectService(spec.name, spec.methods)
    services[spec.name] = { present: report.present, missing: report.missing }
    for (const method of report.missing) missing.push(`${spec.name}.${method}`)
  }
  const requiredMissing = REQUIRED_SERVICES
    .flatMap((spec) => services[spec.name].missing.map((method) => `${spec.name}.${method}`))
  const available = requiredMissing.length === 0
  return {
    available,
    services,
    missing,
    permission: services.permissionPresets.present && services.sessions.present,
    target: 'dsh-native',
    ...(available ? {} : { reason: 'DSH_NATIVE_UNAVAILABLE' }),
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** 把事件里任意嵌套的文本片段拼出来（只用于确认 prompt 已经落盘）。 */
function textOf(value, depth = 0) {
  if (depth > 6 || value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map((item) => textOf(item, depth + 1)).join('')
  if (typeof value !== 'object') return ''
  if (value.type === 'text' && typeof value.text === 'string') return value.text
  const parts = []
  for (const [key, child] of Object.entries(value)) {
    if (key === 'source' || key === 'principal') continue
    parts.push(textOf(child, depth + 1))
  }
  return parts.join('')
}

/**
 * 在会话日志里找「第一条用户消息确实落盘」的物证。
 * 先按 requestId（source.rpcId）精确匹配，退化到文本匹配。
 */
function findUserMessage(session, requestId, prompt) {
  if (!session || typeof session.snapshotEvents !== 'function') return null
  let events
  try { events = session.snapshotEvents(0) } catch { return null }
  if (!events) return null
  for (const event of events) {
    const type = event && event.type
    if (type !== 'user/message' && type !== 'agent/inbox/spliced') continue
    const data = event.data || {}
    const rpcId = data.source && (data.source.rpcId || data.source.requestId)
    if (rpcId && rpcId === requestId) {
      return { type, seq: event.seq ?? null, by: 'request_id' }
    }
    if (type === 'user/message' && textOf(data.content ?? data).includes(prompt)) {
      return { type, seq: event.seq ?? null, by: 'text' }
    }
  }
  return null
}

/**
 * 建 `workdir` 对应的真实会话、设完全访问、把 prompt 作为首条用户消息发出去。
 *
 * 顺序（每一步都会写进 steps，失败即停并抛出带 code 的错误）：
 *   mkdir → workspaceRegistry.resolveByPath ?? create → sessionController.create({workspaceId})
 *   → workspace.attachSession → permissionPresets.set(session, 'danger-full-access')
 *   → sessionController.prompt({ requestId, sessionId, mode:'queue', content:[{type:'text'}] })
 *
 * @param {{workdir:string, prompt:string, preset?:string}} input
 * @returns {Promise<{steps:Array, warnings:string[], confirmed:boolean, target:object}>}
 */
export async function injectViaDshNative({ workdir, prompt, preset, onPhase, resumeSessionId } = {}) {
  requireContext()
  if (!workdir || !String(workdir).trim()) {
    throw new NativeError('WORKDIR_REQUIRED', 'dsh-native 注入需要工作目录')
  }
  if (!prompt || !String(prompt).trim()) {
    throw new NativeError('PROMPT_REQUIRED', 'dsh-native 注入需要 prompt')
  }

  const steps = []
  const warnings = []
  const started = Date.now()
  const add = (step, status, extra = {}) => {
    const entry = { step, status, ...extra }
    steps.push(entry)
    return entry
  }

  // 1) 惰性取服务：这一步就是「如实探测」，拿不到直接失败。
  const registry = resolveService('workspaceRegistry')
  const controller = resolveService('sessionController')
  const sessions = resolveService('sessions')
  const presets = resolveService('permissionPresets')
  for (const spec of [...REQUIRED_SERVICES, ...SUPPORT_SERVICES]) {
    const report = inspectService(spec.name, spec.methods)
    add(`service:${spec.name}`, report.present ? 'ok' : (spec.name === 'workspaceRegistry'
      || spec.name === 'sessionController' ? 'fail' : 'degraded'), {
      present: report.present,
      methods: report.methods,
      ...(report.missing.length ? { missing: report.missing } : {}),
    })
  }
  if (!registry || typeof registry.resolveByPath !== 'function' || typeof registry.create !== 'function') {
    throw new NativeError('DSH_NATIVE_UNAVAILABLE',
      '宿主未提供 workspaceRegistry（resolveByPath/create）', { steps })
  }
  if (!controller || typeof controller.create !== 'function' || typeof controller.prompt !== 'function') {
    throw new NativeError('DSH_NATIVE_UNAVAILABLE',
      '宿主未提供 sessionController（create/prompt）', { steps })
  }

  const absolute = path.resolve(String(workdir))
  const wantPreset = String(preset || FULL_ACCESS_PRESET)

  // 2) 目录必须先存在：workspaceRegistry.create 走 realpath，目录缺失会 reject。
  let existed = true
  try { await fs.access(absolute) } catch { existed = false }
  await fs.mkdir(absolute, { recursive: true })
  add('mkdir', 'ok', { path: absolute, created: !existed })

  // 3) 工作区：同路径幂等（重复分发不会堆出重复工作区）。
  let workspace = null
  let workspaceCreated = false
  try {
    workspace = await registry.resolveByPath(absolute)
  } catch (error) {
    warnings.push(`WORKSPACE_RESOLVE_FAILED:${error && error.message ? error.message : error}`)
  }
  if (!workspace) {
    workspace = await registry.create(absolute, path.basename(absolute))
    workspaceCreated = true
  }
  if (!workspace || !workspace.id) {
    throw new NativeError('WORKSPACE_UNAVAILABLE', 'workspaceRegistry 未返回可用工作区', { path: absolute, steps })
  }
  add('workspace', 'ok', {
    workspace_id: String(workspace.id),
    path: workspace.path || absolute,
    title: workspace.title || path.basename(absolute),
    created: workspaceCreated,
  })

  // 4) 会话：resumeSessionId 优先（watchdog 把断线的持有者拉回**原会话**继续主持，
  //    而不是新开一个会话丢掉上下文）；否则只传 workspaceId 新建。
  let sessionId = resumeSessionId ? String(resumeSessionId) : null
  let resumed = Boolean(sessionId)
  if (sessionId) {
    add('session', 'ok', { session_id: sessionId, resumed: true })
  } else {
    const created = await controller.create({ workspaceId: workspace.id })
    sessionId = created && (created.sessionId || created.id)
    if (!sessionId) {
      throw new NativeError('SESSION_NOT_CREATED', 'sessionController.create 未返回会话 id',
        { workspace_id: String(workspace.id), result: created, steps })
    }
    add('session', 'ok', {
      session_id: String(sessionId),
      ...(created.agentPreset ? { agent_preset: created.agentPreset } : {}),
    })
  }
  onPhase && onPhase('ready', { stage: 'session', resumed })

  // 5) 入账：create 内部已经 attach 过，这里再显式 attach 一次（幂等），
  //    保证重启后侧栏还能列出该会话（只存在磁盘上的会话会「消失」）。
  try {
    if (typeof workspace.attachSession !== 'function') {
      add('attach', 'degraded', { reason: 'workspace.attachSession 不存在' })
      warnings.push('ATTACH_UNSUPPORTED')
    } else {
      await workspace.attachSession(String(sessionId))
      add('attach', 'ok', { workspace_id: String(workspace.id), session_id: String(sessionId) })
    }
  } catch (error) {
    add('attach', 'fail', { reason: String((error && error.message) || error) })
    warnings.push('ATTACH_FAILED')
  }

  // 6) 权限=完全访问。permissionPresets.set 需要活的 Session 对象（事件写进会话日志）。
  let session = null
  if (sessions && typeof sessions.get === 'function') {
    try { session = sessions.get(String(sessionId)) || null } catch { session = null }
  }
  if (!session && typeof controller.resolveAgent === 'function') {
    try {
      const resolved = await controller.resolveAgent(String(sessionId))
      if (resolved && resolved.agent) session = resolved.agent.session || null
    } catch { session = null }
  }
  if (!session) {
    add('permission', 'degraded', { reason: 'SESSION_HANDLE_UNAVAILABLE', preset: wantPreset })
    warnings.push('PERMISSION_NOT_APPLIED')
  } else if (!presets || typeof presets.set !== 'function') {
    add('permission', 'degraded', { reason: 'PERMISSION_PRESETS_UNAVAILABLE', preset: wantPreset })
    warnings.push('PERMISSION_NOT_APPLIED')
  } else {
    try {
      presets.set(session, wantPreset)
      const actual = typeof presets.current === 'function' ? presets.current(session) : undefined
      const ok = actual === undefined || actual === wantPreset
      add('permission', ok ? 'ok' : 'fail', {
        preset: wantPreset,
        ...(actual === undefined ? {} : { current: actual }),
      })
      if (!ok) warnings.push(`PERMISSION_MISMATCH:${actual}`)
    } catch (error) {
      add('permission', 'fail', { preset: wantPreset, reason: String((error && error.message) || error) })
      warnings.push('PERMISSION_NOT_APPLIED')
    }
  }

  // 7) 发消息：prompt() = 等价于点「发送」（agent.followup → 首条用户消息 + 开始回合）。
  const requestId = `asw-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
  const abort = new AbortController()
  let accepted = false
  try {
    const receipt = await controller.prompt({
      requestId,
      sessionId: String(sessionId),
      mode: 'queue',
      content: [{ type: 'text', text: String(prompt) }],
    }, abort.signal)
    accepted = Boolean(receipt && receipt.accepted)
    add('prompt', accepted ? 'ok' : 'fail', {
      accepted,
      request_id: requestId,
      mode: 'queue',
      chars: String(prompt).length,
      ...(accepted ? {} : { receipt: receipt || null }),
    })
  } catch (error) {
    add('prompt', 'fail', {
      request_id: requestId,
      reason: String((error && error.message) || error),
      code: (error && error.code) || null,
    })
    throw new NativeError((error && error.code) || 'PROMPT_REJECTED',
      `sessionController.prompt 被拒：${(error && error.message) || error}`,
      { session_id: String(sessionId), steps })
  }

  // 8) 确认：日志里真的出现了这条用户消息（独立于 prompt 的返回值）。
  let evidence = null
  for (let attempt = 0; attempt < 12 && !evidence; attempt += 1) {
    evidence = findUserMessage(session, requestId, String(prompt))
    if (!evidence) await sleep(250)
  }
  let seq = null
  try { seq = session && typeof session.seq === 'number' ? session.seq : null } catch { seq = null }
  add('prompt-confirm', evidence ? 'ok' : 'unconfirmed', {
    session_id: String(sessionId),
    ...(evidence ? { event: evidence.type, seq: evidence.seq, matched_by: evidence.by } : {}),
    ...(evidence ? {} : { reason: session ? 'USER_MESSAGE_NOT_SEEN' : 'SESSION_HANDLE_UNAVAILABLE' }),
    ...(seq === null ? {} : { session_seq: seq }),
  })
  if (!evidence) warnings.push('USER_MESSAGE_NOT_SEEN')

  return {
    steps,
    warnings,
    confirmed: accepted && Boolean(evidence),
    target: {
      workspace_id: String(workspace.id),
      workspace_path: workspace.path || absolute,
      session_id: String(sessionId),
      preset: wantPreset,
    },
    duration_ms: Date.now() - started,
  }
}
