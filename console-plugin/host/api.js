/** Minimal JSON API served on the Web GUI origin. */
import {
  act, dispatch, evolutionCollect, evolutionDistribute, evolutionGate,
  listClients, listTasks, overview, readLogs,
} from './console.js'
import { loadConfig, saveConfig } from './config.js'
import { dataDir } from './console.js'
import { pickFolder } from './drivers.js'
import { checkCli, readCliChecks } from './cli-check.js'
import { readElections } from './election.js'
import { listDshWorkspaces } from './dsh-native.js'
import { readProjectDetail } from './projects.js'

const CLI_CHECK_MEMO = new Map()

// 健康页会多次刷新：自检结果缓存 10 分钟，避免反复拉起 CLI。
async function checkCliCached(client) {
  const key = client.id || (client.launch && client.launch.command)
  const cached = CLI_CHECK_MEMO.get(key)
  if (cached && Date.now() - cached.at < 10 * 60 * 1000) return cached.value
  const value = await checkCli(client, dataDir())
  CLI_CHECK_MEMO.set(key, { at: Date.now(), value })
  return value
}

// 「全部客户端自检」也走缓存：串行拉起 5 个 CLI 要 ~2 分钟，不能被刷新按钮反复触发。
async function checkAllClientsCached(config) {
  const checks = {}
  for (const [id, client] of Object.entries(config.clients || {})) {
    if (client.method !== 'cli') continue
    checks[id] = await checkCliCached({ ...client, id })
  }
  return checks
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
    'POST /dispatch': async (_url, payload) => dispatch(payload),
    'POST /act': async (_url, payload) => act(payload),
    'GET /evolution/collect': async (url) => evolutionCollect({
      days: Number(url.searchParams.get('days') || 7),
    }),
    'GET /evolution/gate': async () => evolutionGate(),
    'POST /evolution/distribute': async (_url, payload) => evolutionDistribute(payload),
    'GET /config': async () => ({ config: await loadConfig(dataDir()) }),
    'POST /config': async (_url, payload) => ({ config: await saveConfig(dataDir(), payload) }),
    'GET /capabilities': async () => ({ ok: true, home }),
    // DSH 原生工作区列表：面板的目录选择器与原生「添加工作区目录」保持一致
    'GET /workspaces': async () => listDshWorkspaces(),
    // CLI 自检：真跑 --version 作为「能运行」的证据；分发前必须通过。
    'GET /cli/check': async (url) => {
      const id = url.searchParams.get('client')
      const config = await loadConfig(dataDir())
      if (id) {
        const client = config.clients[id]
        if (!client) throw Object.assign(new Error('unknown client: ' + id), { code: 'USAGE' })
        return { checks: { [id]: await checkCli({ ...client, id }, dataDir()) } }
      }
      return { checks: await checkAllClientsCached(config) }
    },
    'GET /cli/checks': async () => readCliChecks(dataDir()),
    // 竞选溯源（只读）：每轮的 状态/参选文档/选票/计票/digest 全量来自技能侧落盘文件。
    'GET /elections': async (url) => {
      const project = url.searchParams.get('project')
      if (!project) throw Object.assign(new Error('project is required'), { code: 'USAGE' })
      return { project, rounds: await readElections(project) }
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
