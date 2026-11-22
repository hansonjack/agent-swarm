/**
 * Agent 驱动的自适应 prepare —— 最终方案。
 *
 * 不再写死「点哪个按钮」的脆性选择器序列：给宿主模型一个目标（把工作区设成
 * <workdir>、开完全访问）+ 当前界面快照，让它自己决定下一步点击/输入，循环直到
 * 达成。UI 怎么变它都能自适应。复用 DSH 宿主已配置的模型（ctx.llm），不另配 key。
 *
 * 声明式 prepare（runPrepare）仍保留为回退：prepare_mode='agent' 时走这里。
 */
import { getHostContext } from './dsh-native.js'

function resolveService(name) {
  const ctx = getHostContext()
  if (!ctx || typeof ctx.get !== 'function') return undefined
  try { return ctx.get(name) ?? undefined } catch { return undefined }
}

/** 取宿主默认模型选择，归一成 { provider, model }。 */
export function defaultModel() {
  const svc = resolveService('agentDefaultModel')
  if (!svc || typeof svc.currentSelection !== 'function') return null
  let sel
  try { sel = svc.currentSelection() } catch { return null }
  if (!sel) return null
  const provider = sel.provider || sel.providerId || (sel.route && sel.route.provider) || null
  const model = sel.model || sel.modelId || (sel.route && sel.route.model) || null
  if (!provider || !model) return null
  return { provider, model }
}

/** 把一次模型调用的流式块拼成纯文本。 */
function chunkText(chunk) {
  if (!chunk) return ''
  if (typeof chunk === 'string') return chunk
  if (typeof chunk.text === 'string') return chunk.text
  if (typeof chunk.delta === 'string') return chunk.delta
  const block = chunk.block || chunk.contentBlock || chunk.content
  if (block && typeof block.text === 'string') return block.text
  if (Array.isArray(chunk.content)) return chunk.content.map((b) => (b && b.text) || '').join('')
  return ''
}

/**
 * 用宿主模型跑一次「系统+用户」补全，返回文本。
 * 兼容 prepareCall 的几种契约形态；失败时抛错并带上诊断。
 */
export async function llmText({ system, user, signal, purpose = 'agent-swarm-prepare', maxTokens = 1024 }) {
  const llm = resolveService('llm')
  if (!llm) throw new Error('LLM_UNAVAILABLE: 宿主 ctx.llm 未就绪')
  const model = defaultModel()
  if (!model) throw new Error('MODEL_UNAVAILABLE: 拿不到宿主默认模型选择')
  const messages = [{ role: 'user', content: [{ type: 'text', text: user }] }]
  const baseConfig = { provider: model.provider, model: model.model, maxTokens }

  // 形态一：prepareCall(config) → { config, stream }（session-title 消费者的用法）
  let call = null
  const diag = []
  try {
    call = await llm.prepareCall(baseConfig, signal)
  } catch (e) { diag.push('prepareCall(config): ' + String(e.message || e)) }
  if (!call && typeof llm.prepareCall === 'function') {
    try { call = await llm.prepareCall(model.provider, model.model, signal) }
    catch (e) { diag.push('prepareCall(provider,model): ' + String(e.message || e)) }
  }
  const streamFn = call && typeof call.stream === 'function'
    ? call.stream.bind(call)
    : (typeof llm.stream === 'function' ? llm.stream.bind(llm) : null)
  if (!streamFn) throw new Error('LLM_NO_STREAM: ' + diag.join(' | '))
  const options = {
    ...(call && call.config ? call.config : baseConfig),
    provider: model.provider, model: model.model,
    messages, system, purpose, maxTokens,
    ...(signal ? { signal } : {}),
  }
  let text = ''
  const rawChunks = []
  let finishError = null
  for await (const chunk of streamFn(options)) {
    if (rawChunks.length < 6) rawChunks.push(chunk)
    // finish 块可能携带错误（如 MISSING_CREDENTIAL）：必须 surfaced，不能静默返回空文本。
    if (chunk && chunk.type === 'finish' && chunk.reason && chunk.reason.kind === 'error') {
      finishError = (chunk.reason.failure && (chunk.reason.failure.message || chunk.reason.failure.code)) || 'LLM_FINISH_ERROR'
    }
    text += chunkText(chunk)
    if (signal && signal.aborted) break
  }
  if (!text.trim() && finishError) throw new Error('LLM_CALL_FAILED: ' + finishError)
  return { text: text.trim(), model, diag, rawChunks, finishError }
}

/** 设置宿主默认模型选择（诊断/初始化用，例如切到账号登录态模型）。 */
export async function setDefaultModel(provider, model) {
  const svc = resolveService('agentDefaultModel')
  if (!svc || typeof svc.saveSelection !== 'function') return { ok: false, reason: 'AGENT_DEFAULT_MODEL_UNAVAILABLE' }
  try {
    await svc.saveSelection({ provider, model })
    return { ok: true, selection: defaultModel() }
  } catch (error) {
    return { ok: false, reason: String(error.message || error) }
  }
}

/** 诊断探针：确认宿主模型调用链路可用（面板/脚本可触发）。 */
export async function probeLlm() {
  const llm = resolveService('llm')
  const model = defaultModel()
  const out = {
    llm_present: Boolean(llm),
    llm_methods: llm ? ['prepareCall', 'stream', 'resolveCallConfig', 'listProviders'].filter((m) => typeof llm[m] === 'function') : [],
    model,
  }
  if (!llm || !model) return { ok: false, ...out }
  try {
    const r = await llmText({
      system: '你是一个连通性探针。只回复一个词。',
      user: '请只回复 OK 这两个字母，不要其它内容。',
      maxTokens: 16,
    })
    return { ok: true, ...out, reply: r.text, diag: r.diag, rawChunks: r.rawChunks }
  } catch (error) {
    return { ok: false, ...out, error: String(error.message || error) }
  }
}

/** 抓一份紧凑的可见界面快照供模型决策（可点击元素 + 关键状态）。 */
export async function snapshotUi(session) {
  return session.evaluate(`(() => {
    const text = (n) => (n.innerText || '').trim();
    const vis = (n) => n.offsetParent !== null;
    const clickable = [...document.querySelectorAll('button,[role="button"],[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"],[role="option"],li,a,input,[contenteditable="true"]')]
      .filter(vis)
      .map((n) => {
        const r = n.getBoundingClientRect();
        return { tag: n.tagName, role: n.getAttribute('role') || null,
          text: text(n).slice(0, 40), placeholder: n.getAttribute('placeholder') || null,
          cls: (n.className || '').toString().slice(0, 60),
          x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height) };
      })
      .filter((e) => (e.text || e.placeholder) && e.w > 2 && e.h > 2)
      .slice(0, 80);
    const dialogs = [...document.querySelectorAll('[role="dialog"],[role="alertdialog"]')]
      .filter(vis).map((n) => text(n).slice(0, 200));
    // 显式状态：工作区选择器与权限芯片的当前文案，让模型知道「还差什么」。
    const state = {};
    const ws = document.querySelector('.cr-workspace-picker, [class*="workspace-picker"], [class*="workspace-chip"]');
    state.workspace = ws ? text(ws).slice(0, 40) : null;
    const perm = [...document.querySelectorAll('button,[class*="permission"],[class*="chip"]')]
      .filter(vis).map((n) => text(n)).filter((t) => /完全访问|默认权限|允许完全访问|变更前确认|自主模式|计划模式/.test(t) && t.length < 20);
    state.permission = [...new Set(perm)].slice(0, 4);
    return { url: location.href.slice(-60), title: document.title, state, clickable, dialogs,
      bodyHead: text(document.body).slice(0, 300) };
  })()`)
}

/** 在坐标处真实点击（复用 CDP Input 事件）。 */
async function clickAt(session, x, y) {
  await session.call('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 })
  await session.call('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 })
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

/** 从模型输出（可能夹带思考文本）里提取最后一个含 action 的合法 JSON 对象。 */
export function extractAction(text) {
  if (!text) return null
  const candidates = []
  const re = /\{[^{}]*\}/g
  let m
  while ((m = re.exec(text))) candidates.push(m[0])
  // 也尝试嵌套对象（含内部 {}）：从每个 { 到末尾逐个 } 试解析
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] !== '{') continue
    for (let j = text.length - 1; j > i; j -= 1) {
      if (text[j] !== '}') continue
      const piece = text.slice(i, j + 1)
      if (piece.includes('"action"') || piece.includes("'action'")) { candidates.push(piece); break }
    }
  }
  for (let k = candidates.length - 1; k >= 0; k -= 1) {
    try {
      const obj = JSON.parse(candidates[k])
      if (obj && typeof obj.action === 'string') return obj
    } catch { /* try next */ }
  }
  return null
}

/**
 * Agent 驱动 prepare 主循环。
 * 目标：工作区选择器显示 workdirBase，且权限为完全访问。模型每步输出一个 JSON 动作。
 */
export async function agentPrepare({ session, client, workdir, onPhase, signal, maxSteps = 14 }) {
  const workdirBase = String(workdir || '').split(/[\\/]/).filter(Boolean).pop() || ''
  const wantPermission = (client.permission && client.permission.want) || '完全访问'
  const steps = []
  const system = [
    '你在通过 CDP 驱动一个桌面 AI 客户端的界面，完成两个目标：',
    `A) 工作区/目录 = 「${workdirBase}」（完整路径 ${workdir}）。快照 state.workspace 是当前工作区文案；若它已含「${workdirBase}」则 A 达成。否则点「选择分组/选择工作区」下拉选中同名分组；没有同名分组才用「选择本地文件夹」并在原生对话框填路径。`,
    `B) 权限 = 「${wantPermission}」（完全访问）。快照 state.permission 是当前权限；若已含「${wantPermission}」则 B 达成。否则点权限芯片选完全访问；弹出风险确认对话框时勾「我已了解风险」再点确认。`,
    '每轮收到当前界面快照。你必须只输出一个 JSON 对象，禁止输出思考过程、解释或 markdown。格式：',
    '{"action":"clickText","text":"选择分组","reason":"打开工作区下拉"}',
    '{"action":"clickText","text":"GreaterWMS","reason":"选同名分组"}',
    '{"action":"click","x":123,"y":456,"reason":"点确认"}',
    '{"action":"type","text":"D:\\\\GreaterWMS","reason":"填路径"}',
    '{"action":"done","reason":"A和B都已达成"}',
    '{"action":"fail","reason":"无法完成"}',
    '优先 clickText 按文字点击。坐标只能取自快照 clickable 的 x/y。每轮先核对 state：A、B 都达成才输出 done；否则推进未完成的那个目标。',
  ].join('\n')

  let lastSnapshot = null
  let noJson = 0
  for (let i = 0; i < maxSteps; i += 1) {
    if (signal && signal.aborted) break
    const snap = await snapshotUi(session)
    lastSnapshot = snap
    // 确定性达成判定（不依赖模型自述）：工作区文案含目标名 且 权限含完全访问 → 成功。
    const wsOk = snap && snap.state && typeof snap.state.workspace === 'string'
      && snap.state.workspace.includes(workdirBase)
    const permOk = snap && snap.state && Array.isArray(snap.state.permission)
      && snap.state.permission.some((p) => p.includes(wantPermission))
    if (wsOk && permOk) {
      steps.push({ step: 'agent-done', status: 'ok', reason: 'state verified', workspace: snap.state.workspace, permission: snap.state.permission })
      return { ok: true, steps, snapshot: lastSnapshot }
    }
    const user = [
      `目标工作区名：${workdirBase}（A${wsOk ? '已达成' : '未达成'}）；目标权限：${wantPermission}（B${permOk ? '已达成' : '未达成'}）。`,
      '当前界面快照（JSON）：',
      JSON.stringify(snap),
      steps.length ? '已执行步骤：' + JSON.stringify(steps.slice(-6)) : '尚未执行任何步骤。',
      '只输出一个 JSON 动作对象，推进未完成的目标。',
    ].join('\n')
    let decision
    try {
      const r = await llmText({ system, user, signal, maxTokens: 300 })
      decision = extractAction(r.text)
    } catch (error) {
      steps.push({ step: 'agent-llm', status: 'error', reason: String(error.message || error).slice(0, 200) })
      noJson += 1
      if (noJson >= 4) break
      await sleep(800)
      continue
    }
    if (!decision || !decision.action) {
      noJson += 1
      steps.push({ step: 'agent-decide', status: 'retry', reason: 'NO_JSON', attempt: noJson })
      if (noJson >= 4) { steps.push({ step: 'agent-decide', status: 'failed', reason: 'NO_JSON_EXHAUSTED' }); break }
      await sleep(600)
      continue
    }
    noJson = 0
    onPhase && onPhase('preparing', { agent: true, attempt: i + 1, reason: decision.reason })
    if (decision.action === 'done') {
      // 模型说 done 但状态没达标 → 不轻信，继续推进（下一轮确定性判定会兜底）。
      if (wsOk && permOk) {
        steps.push({ step: 'agent-done', status: 'ok', reason: decision.reason })
        return { ok: true, steps, snapshot: lastSnapshot }
      }
      steps.push({ step: 'agent-done-claimed', status: 'retry', reason: 'state not verified', wsOk, permOk })
      continue
    }
    if (decision.action === 'fail') {
      steps.push({ step: 'agent-fail', status: 'failed', reason: decision.reason })
      return { ok: false, failed: { step: 'agent', reason: decision.reason }, steps }
    }
    try {
      if (decision.action === 'click' && Number.isFinite(decision.x) && Number.isFinite(decision.y)) {
        await clickAt(session, decision.x, decision.y)
        steps.push({ step: 'agent-click', status: 'ok', x: decision.x, y: decision.y, reason: decision.reason })
      } else if (decision.action === 'clickText' && decision.text) {
        const pt = await session.evaluate(`(() => {
          const want = ${JSON.stringify(decision.text)};
          const nodes = [...document.querySelectorAll('button,[role="button"],[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"],[role="option"],li,a,div,span')]
            .filter((n) => n.offsetParent !== null && (n.innerText || '').trim().includes(want));
          if (!nodes.length) return null;
          // 优先选「打开的菜单/下拉/弹层」里的匹配项：避免点到侧边栏同名文件夹/会话卡片。
          const inMenu = (n) => !!n.closest('[role="menu"],[role="listbox"],[class*="dropdown"],[class*="popover"],[class*="picker-popover"],[class*="menu"]');
          const ranked = nodes.sort((a, b) => {
            const ma = inMenu(a) ? 0 : 1, mb = inMenu(b) ? 0 : 1;
            if (ma !== mb) return ma - mb;
            const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
            return (ra.width * ra.height) - (rb.width * rb.height);
          });
          const pick = ranked[0];
          const r = pick.getBoundingClientRect();
          return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
        })()`)
        if (pt) { await clickAt(session, pt[0], pt[1]); steps.push({ step: 'agent-clickText', status: 'ok', text: decision.text, reason: decision.reason }) }
        else steps.push({ step: 'agent-clickText', status: 'failed', text: decision.text, reason: 'TEXT_NOT_FOUND' })
      } else if (decision.action === 'type' && decision.text != null) {
        await session.call('Input.insertText', { text: String(decision.text) })
        steps.push({ step: 'agent-type', status: 'ok', text: String(decision.text).slice(0, 60), reason: decision.reason })
      } else {
        steps.push({ step: 'agent-action', status: 'failed', reason: 'UNKNOWN_ACTION', action: decision.action })
      }
    } catch (error) {
      steps.push({ step: 'agent-exec', status: 'error', reason: String(error.message || error).slice(0, 160) })
    }
    await sleep(1000)
  }
  return { ok: false, failed: { step: 'agent', reason: 'MAX_STEPS' }, steps, snapshot: lastSnapshot }
}
