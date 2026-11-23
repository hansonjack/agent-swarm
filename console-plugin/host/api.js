/** Minimal JSON API served on the Web GUI origin. */
import {
  act, beginDispatchProgress, dispatch, evolutionCollect, evolutionDistribute, evolutionGate,
  listClients, listTasks, newTraceId, overview, readDispatchProgress, readLogs,
  finishDispatchProgress, readTickerStats,
} from './console.js'
import { loadConfig, saveConfig } from './config.js'
import { dataDir } from './console.js'
import { pickFolder } from './drivers.js'
import { checkCli, readCliChecks } from './cli-check.js'
import { readElections } from './election.js'
import { listDshWorkspaces } from './dsh-native.js'
import { readProjectDetail } from './projects.js'
import { probeLlm, setDefaultModel } from './agent-prepare.js'
import { openvikingHealth, setupClients } from './openviking.js'
import { readWatchdogStats, snapshotHolders, monitorClients } from './watchdog.js'
import { readAutoscalerStats, autoscaleTick, parallelSnapshot } from './autoscaler.js'

const CLI_CHECK_MEMO = new Map()
const CLI_CHECK_INFLIGHT = new Map()
const CLI_CHECK_TTL_MS = 10 * 60 * 1000

const cliKey = (client) => client.id || (client.launch && client.launch.command) || 'cli'

/** 真跑一次自检并写缓存；同一客户端的并发请求共用一次进程。 */
function refreshCliCheck(client) {
  const key = cliKey(client)
  if (CLI_CHECK_INFLIGHT.has(key)) return CLI_CHECK_INFLIGHT.get(key)
  const promise = checkCli(client, dataDir())
    .then((value) => { CLI_CHECK_MEMO.set(key, { at: Date.now(), value }); return value })
    .catch((error) => {
      const value = { ok: false, client: key, reason: 'CHECK_ERROR', message: String(error && error.message || error) }
      CLI_CHECK_MEMO.set(key, { at: Date.now(), value })
      return value
    })
    .finally(() => { CLI_CHECK_INFLIGHT.delete(key) })
  CLI_CHECK_INFLIGHT.set(key, promise)
  return promise
}

/**
 * stale-while-revalidate：
 *   - 有缓存（即使过期）→ 立刻返回旧结果，后台刷新（UI 永不卡住）
 *   - 无缓存 → 只能等这一次
 */
async function checkCliCached(client) {
  const key = cliKey(client)
  const cached = CLI_CHECK_MEMO.get(key)
  if (cached) {
    if (Date.now() - cached.at >= CLI_CHECK_TTL_MS) refreshCliCheck(client).catch(() => {})
    return cached.value
  }
  return refreshCliCheck(client)
}

/** 显式自检（按钮）：强制重跑并等结果。 */
async function checkCliForced(client) {
  return refreshCliCheck(client)
}

function json(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  })
}

async function body(request) {
  const text = await request.text()
  if (!text.trim()) return {}
  try {
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw Object.assign(new Error('request body must be a JSON object'), { code: 'USAGE' })
    }
    return parsed
  } catch (error) {
    if (error.code === 'USAGE') throw error
    // 坏 JSON 要明确报 400，而不是当成 {} 让下游报「goal is required」误导人。
    throw Object.assign(new Error('invalid JSON body: ' + String(error.message).slice(0, 120)), { code: 'USAGE' })
  }
}

export function createApi({ ctx, home }) {
  const routes = {
    'GET /overview': async () => overview(),
    'GET /clients': async (url) => {
      const withCheck = !(url && url.searchParams.get('cli_check') === '0')
      return listClients({ cliCheck: withCheck ? (client) => checkCliCached(client) : null })
    },
    'GET /tasks': async (url) => listTasks(url.searchParams.get('project') || undefined),
    // 项目详情（只读）：任务板 + 认领历史 + 交付验收，回答「谁分派 / 谁处理 / 谁验证」。
    'GET /project': async (url) => {
      const project = url.searchParams.get('project')
      if (!project) throw Object.assign(new Error('project is required'), { code: 'USAGE' })
      return readProjectDetail(home, project)
    },
    'GET /logs': async (url) => readLogs({
      project: url.searchParams.get('project') || undefined,
      client: url.searchParams.get('client') || undefined,
      trace: url.searchParams.get('trace') || undefined,
      limit: Number(url.searchParams.get('limit') || 200),
    }),
    // async:true → 立刻返回 trace_id，前端轮询 /dispatch/progress 显示实时进度。
    // 同步模式仍然保留（脚本/测试用），行为不变。
    'POST /dispatch': async (_url, payload) => {
      if (payload && payload.async) {
        const trace = newTraceId()
        const targets = Array.isArray(payload.targets) && payload.targets.length ? payload.targets : []
        // 先建进度记录：dispatch() 可能在校验阶段就立刻失败（目标为空 / 没选目录），
        // 那种失败也必须让面板看得见，否则前端会一直转圈。
        try {
          beginDispatchProgress({
            trace,
            prompt: '/agent-swarm ' + String(payload.goal || ''),
            workdir: payload.workdir || null,
            dryRun: false,
            targets,
            config: await loadConfig(dataDir()),
          })
        } catch { /* 进度记录失败不影响分发 */ }
        dispatch({ ...payload, trace }).catch((error) => {
          finishDispatchProgress(trace, { status: 'failed', error })
        })
        return { trace_id: trace, async: true, targets: payload.targets || null }
      }
      return dispatch(payload)
    },
    'GET /dispatch/progress': async (url) => {
      const trace = url.searchParams.get('trace') || null
      const record = readDispatchProgress(trace)
      if (!record) {
        return { found: false, trace_id: trace, message: '没有这次分发的进度（可能已重启或超过保留条数）' }
      }
      return { found: true, ...record }
    },
    'POST /act': async (_url, payload) => act(payload),
    'GET /evolution/collect': async (url) => evolutionCollect({
      days: Number(url.searchParams.get('days') || 7),
    }),
    'GET /evolution/gate': async () => evolutionGate(),
    'POST /evolution/distribute': async (_url, payload) => evolutionDistribute(payload),
    'GET /config': async () => ({ config: await loadConfig(dataDir()) }),
    'POST /config': async (_url, payload) => ({ config: await saveConfig(dataDir(), payload) }),
    'GET /capabilities': async () => ({ ok: true, home }),
    // Agent 驱动 prepare 的模型链路探针：确认宿主 ctx.llm + 默认模型可用。
    'GET /agent-prepare/probe': async () => probeLlm(),
    'POST /agent-prepare/model': async (_url, payload) => setDefaultModel(payload && payload.provider, payload && payload.model),
    // 共享 OpenViking 健康：本地 OV 探活 + 逐客户端接入审计（local/cloud/missing）。
    'GET /openviking/health': async (url) => {
      const config = await loadConfig(dataDir())
      const ids = Object.keys(config.clients || {})
      const clientParam = url.searchParams.get('clients')
      return openvikingHealth(clientParam ? clientParam.split(',') : ids)
    },
    // 一键给缺失客户端配置「本地共享 OV」（HTTP MCP，dev 无 key）。
    'POST /openviking/setup': async (_url, payload) => setupClients(payload && payload.targets),
    // 运维可观测：宿主推进器跑了多少轮、推进/跳过/错误数、最近的退避项目。
    'GET /ticker': async () => readTickerStats(),
    // 客户端监控：持有者活性快照 + 拉回统计（只读）。
    'GET /watchdog/status': async () => ({ stats: readWatchdogStats(), holders: await snapshotHolders({}) }),
    // 手动触发一次监控 tick（立即检查并拉回断线持有者）。
    'POST /watchdog/tick': async () => monitorClients({ dataDir: dataDir() }),
    // 策略 C 弹性扩缩：统计 + 并行观测快照（ready/open/C/扇出率，只读）。
    'GET /autoscaler/status': async () => ({ stats: readAutoscalerStats(), parallel: await parallelSnapshot({}) }),
    // 手动触发一次扩缩 tick（立即算 deficit 并 burst spawn 无头 CLI worker）。
    'POST /autoscaler/tick': async () => autoscaleTick({ dataDir: dataDir() }),
    // 并行观测快照（每项目 ready/open/contexts/扇出率）。
    'GET /parallel/snapshot': async () => parallelSnapshot({}),
    // DSH 原生工作区列表：面板的目录选择器与原生「添加工作区目录」保持一致
    'GET /workspaces': async () => listDshWorkspaces(),
    // CLI 自检：真跑 --version 作为「能运行」的证据；分发前必须通过。
    'GET /cli/check': async (url) => {
      const id = url.searchParams.get('client')
      const config = await loadConfig(dataDir())
      if (id) {
        const client = config.clients[id]
        if (!client) throw Object.assign(new Error('unknown client: ' + id), { code: 'USAGE' })
        return { checks: { [id]: await checkCliForced({ ...client, id }) } }
      }
      // 显式点「跑自检」= 强制重跑；缓存只服务自动路径（面板首屏、分发闸门）。
      // 并行跑：串行时 N 个 CLI 的 smoke 逐个等（实测 27s+），并行后接近最慢的一个。
      const entries = Object.entries(config.clients || {}).filter(([, client]) => client.method === 'cli')
      const results = await Promise.all(entries.map(async ([clientId, client]) =>
        [clientId, await checkCliForced({ ...client, id: clientId })]))
      const checks = Object.fromEntries(results)
      return { checks }
    },
    'GET /cli/checks': async () => readCliChecks(dataDir()),
    // 竞选溯源（只读）：每轮的 状态/参选文档/选票/计票/digest 全量来自技能侧落盘文件。
    'GET /elections': async (url) => {
      const project = url.searchParams.get('project')
      if (!project) throw Object.assign(new Error('project is required'), { code: 'USAGE' })
      // 评分权重（配置页可调）：host 用同一套权重复算老轮次，保证和 skill 决胜一致。
      const config = await loadConfig(dataDir())
      const weights = (config && config.defaults && config.defaults.election)
        ? config.defaults.election.score_weights : null
      return { project, rounds: await readElections(project, { weights }) }
    },
    'GET /elections/trace': async (url) => {
      const project = url.searchParams.get('project')
      if (!project) throw Object.assign(new Error('project is required'), { code: 'USAGE' })
      const rounds = await readElections(project)
      return { project, rounds: rounds.map((round) => ({ round: round.round, events: round.events })) }
    },
    // 输入框上方的「工作目录」选择器：弹原生文件夹对话框，返回用户选中的绝对路径。
    'POST /pick-folder': async (_url, payload) => pickFolder(payload.initial || payload.workdir, {
      title: payload.title,
    }),
  }

  async function handle(request) {
    const url = new URL(request.url, 'http://127.0.0.1')
    const pathname = url.pathname.replace(/^\/agent-swarm-console\/api\/?/, '')
    const key = `${request.method} /${pathname.replace(/^\/+/, '')}`
    const route = routes[key]
    if (!route) return json(404, { ok: false, error: { code: 'NOT_FOUND', message: key } })
    try {
      const payload = request.method === 'POST' ? await body(request) : {}
      const data = await route(url, payload)
      return json(200, { ok: true, data })
    } catch (error) {
      const status = error.code === 'USAGE' ? 400 : 500
      return json(status, {
        ok: false,
        error: { code: error.code || 'INTERNAL', message: error.message, details: error.details || {} },
      })
    }
  }

  return { handle, routes, ctx }
}
