/** Minimal JSON API served on the Web GUI origin. */
import {
  act, dispatch, evolutionCollect, evolutionDistribute, evolutionGate,
  listClients, listTasks, overview, readLogs,
} from './console.js'
import { loadConfig, saveConfig } from './config.js'
import { dataDir } from './console.js'
import { pickFolder } from './drivers.js'

function json(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  })
}

async function body(request) {
  try {
    const text = await request.text()
    return text ? JSON.parse(text) : {}
  } catch {
    return {}
  }
}

export function createApi({ ctx, home }) {
  const routes = {
    'GET /overview': async () => overview(),
    'GET /clients': async () => listClients(),
    'GET /tasks': async (url) => listTasks(url.searchParams.get('project') || undefined),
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
