/**
 * 共享 OpenViking 健康检查与逐客户端配置（本地优先）。
 *
 * 设计（protocols/openviking-swarm.md）：一个蜂群共用一个 OV（同 URL + 同租户）。
 * 本机默认用本地 OV（http://127.0.0.1:1933，dev 模式无需 key），不用云端 controlplane
 * （后者按量计费，余额不足会 402）。本模块：
 *   1) checkSharedOv：REST 探活 + 共享命名空间 viking://resources/agent-swarm 是否存在；
 *   2) auditClients：逐客户端检测 OV 接入方式，分类 local / cloud / missing；
 *   3) setupClients：给缺失的客户端写入「本地共享 OV」配置（HTTP MCP，dev 无 key）。
 * 只读审计不改任务板；配置写入仅动各客户端自己的 MCP 配置文件（合并，不覆盖其它 server）。
 */
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { execFileSync } from 'node:child_process'

const HOME = os.homedir()
export const SHARED_ROOT = 'viking://resources/agent-swarm'

/** agy 用自带 CLI 管理 MCP（agy mcp add/list）；经 shell 跑 agy.cmd。失败返回 null。 */
function runAgy(args, timeoutMs = 15000) {
  try {
    return execFileSync('agy', args, { encoding: 'utf8', timeout: timeoutMs, windowsHide: true, shell: true })
  } catch (error) {
    return (error.stdout || '') + ''
  }
}

export function sharedOvConf() {
  const file = path.join(HOME, '.openviking', 'ovcli.conf')
  let conf = {}
  try { conf = JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '')) } catch { /* ignore */ }
  const url = String(conf.url || 'http://127.0.0.1:1933').replace(/\/+$/, '')
  return { url, apiKey: String(conf.api_key || ''), file }
}

export function isLocalUrl(url) {
  return /127\.0\.0\.1|localhost/.test(String(url || ''))
}

async function httpJson(url, apiKey, timeoutMs = 8000) {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs)
  try {
    const headers = { Accept: 'application/json' }
    if (apiKey) headers.Authorization = 'Bearer ' + apiKey
    const resp = await fetch(url, { headers, signal: ctrl.signal })
    const text = await resp.text()
    let body
    try { body = JSON.parse(text) } catch { body = { raw: text.slice(0, 300) } }
    return { status: resp.status, body }
  } catch (error) {
    return { status: 0, body: { error: String(error.message || error) } }
  } finally {
    clearTimeout(timer)
  }
}

/** 共享本地 OV 探活 + 共享根检查（REST，dev 模式无 key 也可）。 */
export async function checkSharedOv() {
  const { url, apiKey } = sharedOvConf()
  const out = { ok: false, url, auth_mode: apiKey ? 'api_key' : 'dev', shared_root: SHARED_ROOT,
    version: null, user: null, entries: [], project_dirs: 0, error: null }
  const status = await httpJson(url + '/api/v1/system/status', apiKey)
  if (status.status !== 200) {
    out.error = 'OV 不可达（HTTP ' + status.status + '）：' + (status.body.error || status.body.message || '确认本地 OV 已启动（D:\\openviking\\start_server_task.py，端口 1933）')
    return out
  }
  const result = status.body.result || {}
  out.user = result.user || null
  out.version = result.version || null
  out.initialized = Boolean(result.initialized)
  const ls = await httpJson(url + '/api/v1/fs/ls?uri=' + encodeURIComponent(SHARED_ROOT) + '&output=original', apiKey)
  const entries = Array.isArray(ls.body.result) ? ls.body.result : []
  out.entries = entries.slice(0, 30).map((e) => ({ name: e.name, is_dir: Boolean(e.isDir) }))
  out.project_dirs = entries.filter((e) => e.isDir).length
  out.shared_root_exists = ls.status === 200
  out.ok = true
  return out
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '')) } catch { return null }
}

/** 逐客户端 OV 接入审计。返回每个客户端 {client, present, mode, url, status, detail}。 */
export function auditClients(clientIds) {
  const { url: sharedUrl } = sharedOvConf()
  const ids = clientIds && clientIds.length ? clientIds
    : ['dsh', 'zcode', 'workbuddy', 'claude_code', 'pi', 'opencode', 'codex', 'qoder', 'agy']
  const rows = []
  for (const id of ids) {
    const row = { client: id, present: false, mode: null, url: null, status: 'missing', detail: '' }
    const classify = (mode, url, detail) => {
      row.present = true; row.mode = mode; row.url = url || null; row.detail = detail || ''
      // 只分「本地共享 / 未配置」：plugin/stdio-proxy 读 ovcli.conf（本地）；HTTP 看 url 是否本机。
      // 非本地一律归「未配置」（提示需改本地），不再单列云端类别。
      const local = mode === 'plugin' || mode === 'stdio-proxy' || (url && isLocalUrl(url))
      row.status = local ? 'local' : 'missing'
    }
    if (id === 'zcode') {
      const cfg = readJson(path.join(HOME, '.zcode', 'cli', 'config.json'))
      const ov = cfg && cfg.mcp && cfg.mcp.servers && cfg.mcp.servers.openviking
      if (ov) classify(ov.url ? 'http' : 'stdio-proxy', ov.url || sharedUrl, ov.url ? 'HTTP MCP' : 'stdio proxy（读 ovcli.conf）')
    } else if (id === 'claude_code') {
      const cfg = readJson(path.join(HOME, '.claude.json'))
      const ov = cfg && cfg.mcpServers && cfg.mcpServers.openviking
      const plugin = cfg && cfg.pluginUsage && Object.keys(cfg.pluginUsage).some((k) => k.startsWith('openviking-memory'))
      if (ov) classify(ov.type || 'http', ov.url, 'MCP server')
      else if (plugin) classify('plugin', sharedUrl, 'openviking-memory 插件（读 ovcli.conf）')
    } else if (id === 'pi') {
      const cfg = readJson(path.join(HOME, '.pi', 'agent', 'mcp.json'))
      const ov = cfg && cfg.mcpServers && cfg.mcpServers.openviking
      if (ov) classify('http', ov.url, 'HTTP MCP')
    } else if (id === 'workbuddy') {
      const cfg = readJson(path.join(HOME, '.workbuddy', 'mcp.json'))
      const ov = cfg && cfg.mcpServers && cfg.mcpServers.openviking
      if (ov) classify(ov.type || 'streamableHttp', ov.url, 'HTTP MCP')
    } else if (id === 'codex') {
      const toml = (() => { try { return fs.readFileSync(path.join(HOME, '.codex', 'config.toml'), 'utf8') } catch { return '' } })()
      if (/\[mcp_servers\.openviking\]/.test(toml)) {
        // 只取 [mcp_servers.openviking] 块内的 url，避免误匹配顶层 openai_base_url。
        const section = toml.split('[mcp_servers.openviking]')[1] || ''
        const block = section.split(/\n\[/)[0]
        const urlMatch = block.match(/OPENVIKING_MCP_URL\s*=\s*"([^"]+)"/) || block.match(/^\s*url\s*=\s*"([^"]+)"/m)
        const u = urlMatch ? urlMatch[1] : sharedUrl
        classify(/controlplane/.test(block) ? 'cloud' : 'stdio-proxy', u, 'config.toml mcp_servers')
      }
    } else if (id === 'dsh') {
      // DSH：本地 memory-plugin（读 ovcli.conf）+ 全局可能挂着云端 controlplane。
      const pluginDir = path.join(HOME, '.dsh', 'profiles', 'desktop', 'node_modules', '@openviking', 'dsh-memory-plugin')
      const hasPlugin = fs.existsSync(pluginDir)
      const globalYml = (() => { try { return fs.readFileSync(path.join(HOME, '.dsh', 'cordis.patch.yml'), 'utf8') } catch { return '' } })()
      const hasCloud = /openviking-controlplane/.test(globalYml)
      if (hasPlugin) classify('plugin', sharedUrl, 'dsh-memory-plugin（读 ovcli.conf）' + (hasCloud ? '；⚠ 全局另挂云端 controlplane，建议移除' : ''))
      if (hasCloud) { row.cloud_controlplane = true; if (!hasPlugin) { row.status = 'missing'; row.detail = '仅云端 controlplane（需改本地共享 OV）' } }
    } else if (id === 'qoder') {
      const cfg = readJson(path.join(HOME, '.qoder', 'settings.json'))
      const ov = cfg && cfg.mcpServers && cfg.mcpServers.openviking
      if (ov) classify(ov.type || 'http', ov.url, 'HTTP MCP')
    } else if (id === 'opencode') {
      const cfg = readJson(path.join(HOME, '.config', 'opencode', 'opencode.json'))
      const ov = cfg && cfg.mcp && cfg.mcp.openviking
      if (ov) classify(ov.type || 'remote', ov.url, 'opencode mcp')
    } else if (id === 'agy') {
      // agy 用 CLI 管理 MCP：agy mcp list 输出含 openviking 行即已配置。
      const list = runAgy(['mcp', 'list'])
      const line = String(list || '').split('\n').find((l) => /openviking/.test(l))
      if (line) {
        const urlMatch = line.match(/https?:\/\/\S+/)
        classify('http', urlMatch ? urlMatch[0] : sharedUrl, 'agy mcp（CLI 管理）')
      }
    } else if (id === 'codebuddy') {
      row.detail = '本机未安装 CodeBuddy（未检测到命令/进程/配置目录）'
    } else if (id === 'doubao') {
      row.detail = '豆包桌面版为消费级助手，无 MCP 配置入口（仅共享盘协作）'
    } else {
      row.detail = '未检测到 OV 接入入口（仅共享盘协作）'
    }
    rows.push(row)
  }
  return rows
}

/** 给缺失客户端写入本地共享 OV 的 HTTP MCP 配置（合并，不覆盖其它 server）。 */
export function setupClients(clientIds) {
  const { url, apiKey } = sharedOvConf()
  const mcpUrl = url + '/mcp'
  const headers = apiKey ? { Authorization: 'Bearer ' + apiKey } : {}
  const targets = clientIds && clientIds.length ? clientIds
    : ['pi', 'workbuddy', 'zcode', 'claude_code', 'codex', 'qoder', 'opencode', 'agy']
  const results = []
  const mergeJsonMcp = (file, entry, serversKey = 'mcpServers') => {
    const cfg = readJson(file) || {}
    cfg[serversKey] = cfg[serversKey] || {}
    const existed = Boolean(cfg[serversKey].openviking)
    cfg[serversKey].openviking = entry
    fs.mkdirSync(path.dirname(file), { recursive: true })
    if (existed) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
    fs.writeFileSync(file, JSON.stringify(cfg, null, 2), 'utf8')
    return existed ? 'updated' : 'created'
  }
  for (const id of targets) {
    try {
      if (id === 'pi') {
        const r = mergeJsonMcp(path.join(HOME, '.pi', 'agent', 'mcp.json'),
          { url: mcpUrl, headers, exposure: 'direct' })
        results.push({ client: id, action: r, url: mcpUrl })
      } else if (id === 'workbuddy') {
        const r = mergeJsonMcp(path.join(HOME, '.workbuddy', 'mcp.json'),
          { type: 'streamableHttp', url: mcpUrl, headers, disabled: false })
        results.push({ client: id, action: r, url: mcpUrl })
      } else if (id === 'zcode') {
        const file = path.join(HOME, '.zcode', 'cli', 'config.json')
        const cfg = readJson(file) || {}
        cfg.mcp = cfg.mcp || {}; cfg.mcp.servers = cfg.mcp.servers || {}
        const existed = Boolean(cfg.mcp.servers.openviking)
        // 保留已有 stdio proxy（它读 ovcli.conf 即本地）；仅当完全没有时才写 HTTP。
        if (!existed) {
          cfg.mcp.servers.openviking = { type: 'http', url: mcpUrl, headers }
          if (fs.existsSync(file)) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
          fs.writeFileSync(file, JSON.stringify(cfg, null, 2), 'utf8')
          results.push({ client: id, action: 'created', url: mcpUrl })
        } else results.push({ client: id, action: 'kept-existing', url: cfg.mcp.servers.openviking.url || sharedUrl })
      } else if (id === 'claude_code') {
        const file = path.join(HOME, '.claude.json')
        const cfg = readJson(file) || {}
        cfg.mcpServers = cfg.mcpServers || {}
        const existed = Boolean(cfg.mcpServers.openviking)
        cfg.mcpServers.openviking = { type: 'http', url: mcpUrl, headers }
        if (existed) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
        fs.writeFileSync(file, JSON.stringify(cfg, null, 2), 'utf8')
        results.push({ client: id, action: existed ? 'updated' : 'created', url: mcpUrl })
      } else if (id === 'codex') {
        const file = path.join(HOME, '.codex', 'config.toml')
        let toml = (() => { try { return fs.readFileSync(file, 'utf8') } catch { return '' } })()
        if (/\[mcp_servers\.openviking\]/.test(toml)) {
          results.push({ client: id, action: 'kept-existing', url: sharedUrl })
        } else {
          if (fs.existsSync(file)) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
          const block = '\n[mcp_servers.openviking]\nurl = "' + mcpUrl + '"\n' +
            (apiKey ? '\n[mcp_servers.openviking.env]\nOPENVIKING_API_KEY = "' + apiKey + '"\n' : '')
          fs.writeFileSync(file, toml + block, 'utf8')
          results.push({ client: id, action: 'created', url: mcpUrl })
        }
      } else if (id === 'qoder') {
        // qodercli 是 claude-code 形态：settings.json 的 mcpServers（http）。
        const file = path.join(HOME, '.qoder', 'settings.json')
        const cfg = readJson(file) || {}
        cfg.mcpServers = cfg.mcpServers || {}
        const existed = Boolean(cfg.mcpServers.openviking)
        if (!existed) {
          cfg.mcpServers.openviking = { type: 'http', url: mcpUrl, headers }
          if (fs.existsSync(file)) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
          fs.writeFileSync(file, JSON.stringify(cfg, null, 2), 'utf8')
          results.push({ client: id, action: 'created', url: mcpUrl })
        } else results.push({ client: id, action: 'kept-existing', url: cfg.mcpServers.openviking.url || mcpUrl })
      } else if (id === 'opencode') {
        // opencode：opencode.json 的 mcp.<name> = {type:'remote', url}。
        const file = path.join(HOME, '.config', 'opencode', 'opencode.json')
        const cfg = readJson(file) || {}
        cfg.mcp = cfg.mcp || {}
        const existed = Boolean(cfg.mcp.openviking)
        if (!existed) {
          cfg.mcp.openviking = { type: 'remote', url: mcpUrl, enabled: true }
          if (fs.existsSync(file)) fs.copyFileSync(file, file + '.bak-ov-' + Date.now())
          fs.writeFileSync(file, JSON.stringify(cfg, null, 2), 'utf8')
          results.push({ client: id, action: 'created', url: mcpUrl })
        } else results.push({ client: id, action: 'kept-existing', url: cfg.mcp.openviking.url || mcpUrl })
      } else if (id === 'agy') {
        // agy 用自带 CLI：agy mcp add --type http openviking <url>（add or update，幂等）。
        const list = runAgy(['mcp', 'list'])
        if (/openviking/.test(String(list || ''))) {
          results.push({ client: id, action: 'kept-existing', url: mcpUrl })
        } else {
          const out = runAgy(['mcp', 'add', '--type', 'http', 'openviking', mcpUrl])
          const ok = /Added|Updated|already/i.test(String(out || '')) || /openviking/.test(String(runAgy(['mcp', 'list']) || ''))
          results.push({ client: id, action: ok ? 'created' : 'error', url: mcpUrl, detail: ok ? '' : String(out || '').slice(0, 120) })
        }
      } else {
        results.push({ client: id, action: 'unsupported', detail: '无标准 MCP 配置入口（仅共享盘协作）' })
      }
    } catch (error) {
      results.push({ client: id, action: 'error', detail: String(error.message || error) })
    }
  }
  return { url: mcpUrl, auth_mode: apiKey ? 'api_key' : 'dev', results }
}

/** 健康页汇总：共享 OV + 逐客户端。 */
export async function openvikingHealth(clientIds) {
  const shared = await checkSharedOv()
  const clients = auditClients(clientIds)
  const localCount = clients.filter((c) => c.status === 'local').length
  return { shared, clients, summary: {
    shared_ok: shared.ok,
    shared_url: shared.url,
    project_dirs: shared.project_dirs,
    clients_local: localCount,
    clients_total: clients.length,
    cloud_warning: clients.some((c) => c.cloud_controlplane),
  } }
}

/**
 * 自动配置：蜂群插件启动/分发前自动把所有可配客户端接到本地共享 OV，无需用户动手。
 * 幂等：已有配置保留（只补缺失），每次写前自动备份。一个会话内只主动跑一次，
 * 之后调用直接返回上次结果（避免重复写盘）；force=true 可强制重跑。
 */
let AUTO_SETUP_DONE = null
export function autoSetupSharedOv(force = false) {
  if (AUTO_SETUP_DONE && !force) return AUTO_SETUP_DONE
  try {
    AUTO_SETUP_DONE = setupClients()
  } catch (error) {
    AUTO_SETUP_DONE = { error: String(error.message || error), results: [] }
  }
  return AUTO_SETUP_DONE
}
