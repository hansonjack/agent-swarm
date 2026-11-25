/**
 * agent-swarm console — Host half.
 *
 * Owns everything the skill deliberately does not: launching clients, injecting
 * the user's goal through CDP / DSH-native / CLI, writing per-client skill
 * directories, and the console HTTP API. The skill stays the single authority
 * for the task board (`~/.agent-swarm/projects/*` is read-only here).
 *
 * The API is served by this plugin's own loopback server (gateway-plugin
 * pattern), not by the Host webServer: the Client half fetches it directly.
 */
import http from 'node:http'

import { createApi } from './host/api.js'
import { advanceElections, dataDir } from './host/console.js'
import { setHostContext } from './host/dsh-native.js'
import { autoSetupSharedOv } from './host/openviking.js'
import { resolveHome, runSkill } from './host/swarm.js'
import { monitorClients, WATCHDOG_DEFAULTS } from './host/watchdog.js'
import { autoscaleTick } from './host/autoscaler.js'
import { DEFAULT_PARALLEL } from './host/config.js'

/** 竞选推进间隔：比 quorum_poll_seconds(30s) 略快，保证截止时间与超时判定及时。 */
const ELECTION_TICK_MS = Number(process.env.AGENT_SWARM_ELECTION_TICK_MS || 20000)

export const DEFAULT_PORT = Number(process.env.AGENT_SWARM_CONSOLE_PORT || 18777)

function toRequest(req, body) {
  return new Request(`http://127.0.0.1${req.url}`, {
    method: req.method,
    headers: req.headers,
    body: body && body.length ? body : undefined,
  })
}

const MAX_BODY_BYTES = 1024 * 1024

/**
 * 允许的调用方：无 Origin（本机脚本 / 测试）或 DSH 自己的 Web GUI（127.0.0.1/localhost）。
 * 跨站网页一律拒绝 —— 否则任意网站都能 POST /dispatch 驱动本机客户端。
 */
function isAllowedOrigin(origin) {
  if (!origin) return true
  try {
    const host = new URL(origin).hostname
    return host === '127.0.0.1' || host === 'localhost' || host === '::1'
  } catch {
    return false
  }
}

/**
 * 统一 JSON 响应。
 *
 * ACAO 策略：只回显 **loopback** 来源（页面在 127.0.0.1/localhost 上，跨端口访问本 API 时
 * 浏览器需要它）。这样同源路由失效时面板还能退回端口探测，而任意外部网站仍然被挡在 403。
 */
function sendJson(res, status, payload, req) {
  const headers = { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' }
  const origin = req && req.headers && req.headers.origin
  if (origin && isAllowedOrigin(origin)) headers['access-control-allow-origin'] = origin
  res.writeHead(status, headers)
  res.end(JSON.stringify(payload))
}

function fail(res, error) {
  if (res.headersSent) { try { res.end() } catch { /* ignore */ } return }
  res.writeHead(500, { 'content-type': 'application/json' })
  res.end(JSON.stringify({ ok: false, error: { code: 'INTERNAL', message: String(error && error.message || error) } }))
}

function send(res, response, origin) {
  const headers = Object.fromEntries(response.headers.entries())
  // 只对 loopback 来源回 ACAO：同源路由不可用时面板还能退回端口探测。
  if (origin && isAllowedOrigin(origin)) headers['access-control-allow-origin'] = origin
  res.writeHead(response.status, headers)
  response.arrayBuffer().then((buffer) => res.end(Buffer.from(buffer)))
    .catch(() => res.end())
}

export function apply(ctx) {
  // DSH 自身的原生注入需要宿主 Context。这里只交出 Context 本身：
  // workspaceRegistry / sessionController 等宿主行通常晚于 apply 才激活，
  // 所以那些服务必须由 dsh-native.js 在每次注入时惰性 ctx.get(...)，
  // 绝不能在 apply 时快照（否则永久 undefined，且只表现为静默降级）。
  setHostContext(ctx)
  const home = resolveHome()
  const api = createApi({ ctx, home })

  // 自动把各客户端接到本地共享 OpenViking（无需用户配置）：启动后异步跑一次，
  // 幂等（已有配置保留、只补缺失、写前备份），失败不影响插件其它功能。
  setTimeout(() => { try { autoSetupSharedOv() } catch { /* 静默降级 */ } }, 1500)

  // 竞选推进器：没有活着的 agent 时，让竞选截止时间/法定人数超时判定照样前进。
  // （tick 只在 enter/status 触发；一次性 CLI 跑完就退出 → 否则项目永远卡在 campaign）
  ctx.effect(() => {
    let running = false
    const timer = setInterval(() => {
      if (running) return
      running = true
      advanceElections({ home, dataDir: dataDir() })
        .catch(() => {})
        .finally(() => { running = false })
    }, ELECTION_TICK_MS)
    if (typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 客户端持续监控：持有者（planner/closure）断线时把它拉回原会话继续主持。
  // 与竞选推进器独立：推进器只管 campaign/vote/integrating，监控覆盖所有 active 项目。
  ctx.effect(() => {
    let running = false
    const timer = setInterval(() => {
      if (running) return
      running = true
      monitorClients({ home, dataDir: dataDir() })
        .catch(() => {})
        .finally(() => { running = false })
    }, WATCHDOG_DEFAULTS.tick_ms)
    if (typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 策略 C 弹性扩缩：就绪任务多于活跃上下文时，burst spawn 无头 CLI worker 补并行度；
  // 闲了靠 worker 自然退出缩容。与 watchdog/竞选注入器共享 inject-lock 防双 spawn。
  ctx.effect(() => {
    let running = false
    const timer = setInterval(() => {
      if (running) return
      running = true
      autoscaleTick({ home, dataDir: dataDir() })
        .catch(() => {})
        .finally(() => { running = false })
    }, DEFAULT_PARALLEL.autoscaler.tick_ms)
    if (typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 策略 C 审批自动决策：dry-run / 低风险审批自动批准（记 user:auto），
  // 高风险非 dry-run 留给人类在面板一键批准/拒绝（解决 CLI 客户端没有审批入口而卡死）。
  ctx.effect(() => {
    let running = false
    const timer = setInterval(() => {
      if (running) return
      running = true
      runSkill('approval.py', ['auto-decide'], { home })
        .catch(() => {})
        .finally(() => { running = false })
    }, 30000)
    if (typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })
  const server = http.createServer((req, res) => {
    // 跨站来源直接拒（浏览器发起的跨站请求一定带 Origin）
    if (!isAllowedOrigin(req.headers.origin)) {
      sendJson(res, 403, { ok: false, error: { code: 'FORBIDDEN_ORIGIN', message: 'cross-origin requests are not allowed' } }, req)
      return
    }
    if (req.method === 'OPTIONS') {
      // 预检：只对 loopback 来源放行（外部站点拿不到 ACAO，预检必失败）
      const origin = req.headers.origin
      const headers = { 'cache-control': 'no-store' }
      if (origin && isAllowedOrigin(origin)) {
        headers['access-control-allow-origin'] = origin
        headers['access-control-allow-methods'] = 'GET, POST, OPTIONS'
        headers['access-control-allow-headers'] = 'content-type'
        headers['access-control-max-age'] = '600'
      }
      res.writeHead(204, headers); res.end(); return
    }
    if (req.method === 'POST') {
      const type = String(req.headers['content-type'] || '')
      if (!type.includes('application/json')) {
        sendJson(res, 415, { ok: false, error: { code: 'UNSUPPORTED_MEDIA_TYPE', message: 'POST requires content-type: application/json' } }, req)
        return
      }
    }
    const chunks = []
    let size = 0
    let aborted = false
    req.on('data', (chunk) => {
      if (aborted) return
      size += chunk.length
      if (size > MAX_BODY_BYTES) {
        aborted = true
        // 先把 413 发出去，响应写完后才断连接 —— 直接 destroy 会把响应也掐掉，
        // 调用方只会看到 ECONNRESET，拿不到明确的 413。
        sendJson(res, 413, { ok: false, error: { code: 'PAYLOAD_TOO_LARGE', message: 'request body exceeds 1MB' } }, req)
        res.once('finish', () => { try { req.destroy() } catch { /* ignore */ } })
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      if (aborted) return
      const body = Buffer.concat(chunks)
      try {
        const request = toRequest(req, body)
        Promise.resolve(api.handle(request))
          .then((response) => send(res, response, req.headers.origin))
          .catch((error) => fail(res, error))
      } catch (error) {
        fail(res, error)
      }
    })
  })

  ctx.effect(() => {
    // 端口可能被另一个 DSH 实例（例如测试实例）占着：不要直接崩，依次试 18777..18780。
    // 客户端按同样顺序探测，所以哪台先起来都能用。
    const candidates = [DEFAULT_PORT, DEFAULT_PORT + 1, DEFAULT_PORT + 2, DEFAULT_PORT + 3]
    let index = 0
    const listenNext = () => {
      const port = candidates[index]
      const onError = (error) => {
        server.removeListener('listening', onListening)
        if (error && error.code === 'EADDRINUSE' && index < candidates.length - 1) {
          index += 1
          console.warn('[agent-swarm-console] port %d busy, trying %d', port, candidates[index])
          listenNext()
          return
        }
        console.error('[agent-swarm-console] http error', error)
      }
      const onListening = () => {
        server.removeListener('error', onError)
        console.log('[agent-swarm-console] api on http://127.0.0.1:%d (home=%s)', port, home)
      }
      server.once('error', onError)
      server.once('listening', onListening)
      server.listen(port, '127.0.0.1')
    }
    listenNext()
    return () => { try { server.close() } catch { /* ignore */ } }
  }, 'agent-swarm-console:http')

  // 同源注册到 DSH 自己的 webServer：客户端直接 fetch('/agent-swarm-console/api/...')，
  // 不用再猜端口（猜错会打到另一个 DSH 实例上，表现为 404 或数据串台）。
  // 注意：webServer 可能晚于本插件 apply 才激活，所以用 ctx.inject 等它就绪，绝不在 apply 时快照。
  ctx.inject(['webServer'], (serviceCtx) => {
    const webServer = serviceCtx.get('webServer') || serviceCtx.webServer
    if (!webServer || typeof webServer.register !== 'function') {
      console.warn('[agent-swarm-console] webServer unavailable; client will fall back to port probing')
      return
    }
    // 注意：WebResourceRoute 只允许 GET/HEAD（POST 会被 405 拒掉），而控制台的
    // dispatch / config / pick-folder 都是 POST —— 所以这里必须用 handler 路由自己适配。
    const disposed = webServer.register({
      kind: 'prefix',
      path: '/agent-swarm-console/api',
      handler: async (req, res) => {
        const chunks = []
        let size = 0
        let tooLarge = false
        req.on('data', (chunk) => {
          if (tooLarge) return
          size += chunk.length
          if (size > MAX_BODY_BYTES) { tooLarge = true; return }
          chunks.push(chunk)
        })
        await new Promise((resolve) => { req.on('end', resolve); req.on('error', resolve) })
        if (tooLarge) {
          sendJson(res, 413, { ok: false, error: { code: 'PAYLOAD_TOO_LARGE', message: 'request body exceeds 1MB' } }, req)
          return
        }
        const buffer = Buffer.concat(chunks)
        const hasBody = buffer.length > 0 && req.method !== 'GET' && req.method !== 'HEAD'
        try {
          const request = new Request(new URL(req.url || '/', 'http://127.0.0.1'), {
            method: req.method,
            headers: req.headers,
            body: hasBody ? buffer : undefined,
          })
          const response = await api.handle(request)
          res.writeHead(response.status, Object.fromEntries(response.headers.entries()))
          res.end(Buffer.from(await response.arrayBuffer()))
        } catch (error) {
          const payload = JSON.stringify({
            ok: false,
            error: { code: 'INTERNAL', message: String(error && error.message || error) },
          })
          res.writeHead(500, { 'content-type': 'application/json' })
          res.end(payload)
        }
      },
    })
    console.log('[agent-swarm-console] same-origin api mounted at /agent-swarm-console/api')
    serviceCtx.effect(() => () => { try { disposed() } catch { /* ignore */ } })
  })

  console.log('[agent-swarm-console] host ready, home=%s', home)
}

export { createApi }
