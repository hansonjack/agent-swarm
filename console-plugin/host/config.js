/** Plugin-owned client configuration (the single list of dispatch targets). */
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

// v5：新增 defaults.parallel（策略 C 并行吞吐：global_max/CLI hard_cap/autoscaler/多认领）。
// v4：prepare 步骤改为「代码所有」（丢弃持久化旧数组）+ 桌面客户端注入重试。
// v3：新增 defaults.election.score_weights（metrics 决胜的评分权重，配置页可调）。
export const CONFIG_VERSION = 5

// 评分分项默认权重 —— 与 scripts/election.py 的 DEFAULT_SCORE_WEIGHTS 保持一致。
export const DEFAULT_SCORE_WEIGHTS = {
  outcomes: 20, acceptance: 10, task_count: 10, atomic: 20,
  deps: 15, risks: 10, rationale: 10,
}
export const SCORE_WEIGHT_ITEMS = [
  ['outcomes', '目标 outcomes'], ['acceptance', '验收标准'],
  ['task_count', '任务草案数量'], ['atomic', '任务原子性'],
  ['deps', '无阻塞依赖'], ['risks', '风险与对策'], ['rationale', '参选理由'],
]

/** 0-50 per item；未知键丢弃；全 0 回退默认（与 skill 侧 normalize_score_weights 同规则）。 */
export function normalizeScoreWeights(raw) {
  const out = { ...DEFAULT_SCORE_WEIGHTS }
  if (raw && typeof raw === 'object') {
    for (const [key] of SCORE_WEIGHT_ITEMS) {
      const value = Number(raw[key])
      if (raw[key] === undefined || raw[key] === null || raw[key] === '' || !Number.isFinite(value)) continue
      out[key] = Math.max(0, Math.min(50, Math.round(value * 1000) / 1000))
    }
  }
  const total = Object.values(out).reduce((a, b) => a + b, 0)
  return total > 0 ? out : { ...DEFAULT_SCORE_WEIGHTS }
}

// ---- 策略 C 并行吞吐（docs/parallel-throughput-proposal.md §6）----
// 并行单位 = agent（执行上下文），不是客户端。稳态 C = min(T_ready, global_max, 预算)。
// 这些是宿主侧调参；技能侧容量硬校验仍走 swarm.config.json 的 defaults（见 client_capacity）。
export const DEFAULT_PARALLEL = {
  enabled: true,
  global_max_agents: 40,        // 总上下文上限（Σ 各客户端 active agents）
  cli_hard_cap: 8,              // 单 CLI 客户端动态扩容上限（桌面不自动扩）
  desktop_capacity: 4,          // 桌面 max_agents_per_client（coordinator 占 1）
  coordinator_max_concurrency: 3, // 协调者在途/流水线（2→3）
  worker_max_concurrency: 1,    // worker 周转（短批次可 2）
  max_open_tasks: 60,           // 背压：open=ready+claimed+in_progress+review
  max_depth: 4,                 // 任务拆分深度上限
  max_verify_rounds: 3,         // 防返工
  autoscaler: {
    tick_ms: 15000,             // 扩缩 loop 周期
    burst: 4,                   // 单轮最多 burst spawn 的无头 CLI worker
    cooldown_ms: 60000,         // 两次扩容间隔（防抖）
    margin: 2,                  // deficit = min(ready+margin, global_max, budget) - C
    budget: 40,                 // 预算上限（可低于 global_max）
  },
}

/** 归一 defaults.parallel：未知键丢弃、数值夹取、autoscaler 子块合并。代码所有。 */
export function normalizeParallel(raw) {
  const src = (raw && typeof raw === 'object') ? raw : {}
  const clampInt = (v, lo, hi, dflt) => {
    const n = Number(v)
    return Number.isFinite(n) ? Math.max(lo, Math.min(hi, Math.round(n))) : dflt
  }
  const a = (src.autoscaler && typeof src.autoscaler === 'object') ? src.autoscaler : {}
  const d = DEFAULT_PARALLEL
  return {
    enabled: src.enabled === undefined ? d.enabled : Boolean(src.enabled),
    global_max_agents: clampInt(src.global_max_agents, 1, 256, d.global_max_agents),
    cli_hard_cap: clampInt(src.cli_hard_cap, 1, 32, d.cli_hard_cap),
    desktop_capacity: clampInt(src.desktop_capacity, 1, 32, d.desktop_capacity),
    coordinator_max_concurrency: clampInt(src.coordinator_max_concurrency, 1, 8, d.coordinator_max_concurrency),
    worker_max_concurrency: clampInt(src.worker_max_concurrency, 1, 4, d.worker_max_concurrency),
    max_open_tasks: clampInt(src.max_open_tasks, 1, 500, d.max_open_tasks),
    max_depth: clampInt(src.max_depth, 1, 12, d.max_depth),
    max_verify_rounds: clampInt(src.max_verify_rounds, 1, 10, d.max_verify_rounds),
    autoscaler: {
      tick_ms: clampInt(a.tick_ms, 3000, 300000, d.autoscaler.tick_ms),
      burst: clampInt(a.burst, 1, 16, d.autoscaler.burst),
      cooldown_ms: clampInt(a.cooldown_ms, 5000, 600000, d.autoscaler.cooldown_ms),
      margin: clampInt(a.margin, 0, 32, d.autoscaler.margin),
      budget: clampInt(a.budget, 1, 256, d.autoscaler.budget),
    },
  }
}

/** The ten clients the console knows about; `enabled` means "auto dispatch". */
export function defaultClients() {
  return {
    dsh: {
      display_name: 'DSH', method: 'dsh-native', enabled: true,
      launch: { executable: '', arguments: [] },
      // DSH 自己不需要 CDP：走宿主的 workspaceRegistry/sessionController
      // （工作区 → 新会话 → 权限 → 首条用户消息）。工作目录 = 插件里选的目录。
      // 权限「完全访问」= 宿主 permission preset `danger-full-access`
      // （sandbox=danger-full-access + approval=never），由 dsh-native 在发消息前写好。
      permission: { preset: 'danger-full-access', label: '完全访问' },
    },
    zcode: {
      display_name: 'ZCode', method: 'cdp', enabled: true, port: 9331,
      launch: {
        executable: path.join(os.homedir(), 'AppData', 'Local', 'Programs', 'ZCode', 'ZCode.exe'),
        arguments: ['--remote-debugging-port=9331'],
        env_unset: ['ELECTRON_RUN_AS_NODE'],
      },
      // 启动后先等：页面出现并匹配 → 输入框可见，确认后才动手
      ready: { page_timeout_ms: 90000, composer_timeout_ms: 60000, poll_ms: 900, port_timeout_seconds: 90 },
      target: { type: 'page', title_regex: 'ZCode' },
      surface: { selector: '[contenteditable="true"], textarea' },
      submit: { button_regex: '发送|Send|Submit', fallback: 'Enter' },
      // 新建任务 → 点工作区 chip → 选同名项目（目录名 = 插件里选的目录名）。
      // 项目不存在时退回「创建项目」（会弹原生文件夹对话框）。
      // 新建任务 → 点工作区 chip → 项目列表里选同名项目；
      // 没有就「创建项目」→ 填项目名称 → 源文件夹「选择文件夹」（原生对话框）→「创建项目」。
      // `onlyIfSkipped` 保证「选已有项目」命中时不会白等一轮原生对话框超时。
      prepare: [
        // 实测：ZCode 侧边栏「新建任务」带快捷键 Ctrl+N；旧文案「今天有什么工作」已不存在，
        // 所以用点击 + 快捷键双保险切换视图，再用 openMenu 轮询等 workspace 芯片出现（结构性就绪判断）。
        // ZCode 的命令面板是常驻 DOM，Ctrl+N 会把它打开并挡住编辑区 → 先 Esc 关掉
        { action: 'dismiss', times: 2, waitMs: 400 },
        { action: 'clickText', text: '新建任务', optional: true, real: true, retry: 2, waitMs: 1200 },
        { action: 'openMenu', selector: '[class*="workspace-chip"]', readyText: '创建项目', attempts: 8, retryMs: 1000 },
        { action: 'clickText', text: '{workdirBase}', minX: 600, optional: true, partial: true, retry: 3, retryMs: 600, waitMs: 1000 },
        { action: 'openMenu', selector: '[class*="workspace-chip"]', readyText: '创建项目', attempts: 8, retryMs: 1000, optional: true, onlyIfSkipped: '{workdirBase}' },
        { action: 'clickText', text: '创建项目', optional: true, onlyIfSkipped: '{workdirBase}', waitMs: 2000 },
        { action: 'fillSelector', selector: 'input[placeholder="新项目"]', value: '{workdirBase}', optional: true, onlyIfSkipped: '{workdirBase}', waitMs: 500 },
        // 空态显示「选择文件夹」拖放区；已经带了文件夹时显示「添加文件夹」，两种都点一遍（只会有其一）
        { action: 'clickText', text: '添加文件夹', optional: true, onlyIfSkipped: '{workdirBase}', real: true, retry: 2, waitMs: 2000 },
        { action: 'clickText', text: '选择文件夹', optional: true, onlyIfSkipped: '{workdirBase}', real: true, retry: 2, waitMs: 2000 },
        { action: 'nativeFolder', optional: true, onlyIfSkipped: '{workdirBase}', timeoutMs: 25000, waitMs: 2000 },
        { action: 'clickText', text: '创建项目', optional: true, onlyIfSkipped: '{workdirBase}', waitMs: 2500 },
        // ZCode 还会弹「信任此文件夹吗？」，必须点「信任文件夹并创建」才算真的建好。
        { action: 'clickText', text: '信任文件夹并创建', optional: true, onlyIfSkipped: '{workdirBase}', waitMs: 3000 },
        // 工作区确认失败降级（实测侧栏结构变化会让它必失败，进而整客户端缺席）
        { action: 'expectText', container: '[class*="workspace-chip"]', text: '{workdirBase}', partial: true, optional: true },
                        // ZCode：工具栏权限芯片（文案随状态：完全访问/变更前确认/自主模式/计划模式）。
        // 选「完全访问」会弹风险确认：勾「我已了解风险」→「确认启用」（未勾选时该按钮 disabled）。
        // 已经是完全访问就一步都不点（避免多余风险弹窗）；建/选项目会重置权限，所以放在项目之后。
        // ZCode：权限芯片文案随状态变；选「完全访问」→ 风险确认「我已了解风险」（未勾选时
        // 「确认启用」是 disabled）→「确认启用」。这段顺序是实测可用的；建/选项目会重置权限，
        // 所以它必须排在项目步骤之后。
        { action: 'dismiss', times: 2, waitMs: 500 },
        { action: 'forcePermission', want: '完全访问', waitMs: 1200 },
      ],
    },
    workbuddy: {
      display_name: 'WorkBuddy', method: 'cdp', enabled: true, port: 9332,
      launch: {
        executable: path.join(os.homedir(), 'AppData', 'Local', 'Programs', 'WorkBuddy', 'WorkBuddy.exe'),
        arguments: ['--remote-debugging-port=9332'],
        env_unset: ['ELECTRON_RUN_AS_NODE'],
      },
      // 启动后先等：页面出现并匹配 → 输入框可见，确认后才动手
      ready: { page_timeout_ms: 90000, composer_timeout_ms: 60000, poll_ms: 900, port_timeout_seconds: 90 },
      target: { type: 'page', title_regex: 'WorkBuddy' },
      surface: { selector: '[contenteditable="true"], textarea' },
      submit: { button_regex: '发送|Send|Submit', fallback: 'Enter' },
      // 新建任务 → 点「选择分组」→ 选同名分组；没有该分组时「选择本地文件夹」弹原生对话框。
      prepare: [
        { action: 'clickText', text: '新建任务', optional: true, waitMs: 1200 },
        // readySelector 等「分组项真正渲染」而不是只等搜索框：实测搜索框先出现、分组项
        // 异步晚到，旧 readyText='搜索分组' 通过后立刻点分组会 TEXT_NOT_FOUND，误入原生文件夹分支。
        { action: 'openMenu', selector: '.cr-workspace-picker', readySelector: '.cr-workspace-picker-popover__item', readyText: '搜索分组' },
        // 分组项可能仍在加载：带重试直到同名分组出现并选中（选中后下拉自动闭合）。
        { action: 'clickText', container: 'li.wb-dropdown__item', text: '{workdirBase}', optional: true, partial: true, retry: 6, retryMs: 700, waitMs: 1500 },
        { action: 'clickText', container: 'li.wb-dropdown__item', text: '选择本地文件夹', optional: true, real: true, waitMs: 1800 },
        { action: 'nativeFolder', optional: true, timeoutMs: 25000, waitMs: 2000 },
        { action: 'expectText', container: '.cr-workspace-picker', text: '{workdirBase}', optional: true },
                        // WorkBuddy：控件文案「允许完全访问」→ 点开后是「确认允许完全访问？」对话框，
        // 要勾「我已了解风险，并对自己的数据安全负责」再点「允许完全访问」；未开时芯片显示「默认权限」。
        { action: 'dismiss', times: 2, waitMs: 500 },
        { action: 'forcePermission', want: '允许完全访问', waitMs: 1200 },
      ],
    },
    codebuddy: {
      display_name: 'CodeBuddy', method: 'cdp', enabled: false, port: 9333,
      launch: { executable: '', arguments: ['--remote-debugging-port=9333'], env_unset: ['ELECTRON_RUN_AS_NODE'] },
      target: { type: 'page', title_regex: 'CodeBuddy' },
      surface: { selector: '[contenteditable="true"], textarea' },
      submit: { button_regex: '发送|Send', fallback: 'Enter' },
    },
    claude_code: {
      display_name: 'Claude Code', method: 'cli', enabled: true,
      // 实测（2026-11-19）：claude 收到 /agent-swarm 后并不挂起，会正常执行
      // init → doctor → 写 goal → discover_project enter，只是慢（2~4 分钟）才入群。
      // 之前误判「挂起」是因为：①验证窗口 120s 太短；②它报名 client 为 claude-code
      // （连字符）与配置 id claude_code 直配不上 → 已用 normalizeClientId 规范化修掉。
      // 因此单独放宽校验窗口。
      verify_seconds: 420,
      launch: { command: 'claude', arguments: ['-p', '{prompt}', '--allowedTools', 'Bash(python:*)'] },
      // 全部权限：绕过所有权限确认
      permission: { args: ['--dangerously-skip-permissions'] },
    },
    pi: {
      display_name: 'Pi', method: 'cli', enabled: true,
      launch: { command: 'pi', arguments: ['--model', 'deepseek-flash', '-p', '{prompt}'] },
      // 全部权限：信任项目本地文件（pi 的 --approve）
      permission: { args: ['--approve'] },
    },
    codex: {
      display_name: 'Codex', method: 'cli', enabled: false,
      launch: { command: 'codex', arguments: ['exec', '{prompt}'] },
      // 全部权限：跳过审批与沙箱
      permission: { args: ['--dangerously-bypass-approvals-and-sandbox'] },
    },
    qoder: {
      display_name: 'Qoder', method: 'cli', enabled: false,
      // qodercli 是 claude-code 形态：-p/--print 非交互单轮。默认不在 PATH 时，
      // 在配置里把 launch.command 覆盖成绝对路径（如 ~/.qoder/bin/qodercli/qodercli.exe）。
      launch: { command: 'qodercli', arguments: ['-p', '{prompt}'] },
      permission: { args: ['--dangerously-skip-permissions'] },
      // 与 claude 同类：冷启动 + 模型响应慢，放宽验证窗口。
      verify_seconds: 420,
    },
    opencode: {
      display_name: 'OpenCode', method: 'cli', enabled: true,
      launch: { command: 'opencode', arguments: ['run', '{prompt}'] },
      // 全部权限：--auto 自动放行
      permission: { args: ['--auto'] },
    },
    agy: {
      display_name: 'AGY', method: 'cli', enabled: true,
      // agy 1.5.12 实测：PATH 里的 agy 指向用户自己的 shim（shim 内部自行处理代理/环境），
      // 与插件无关；插件只是「照用户的方式跑 agy」——解析到 shim 就整条交给 cmd 跑它
      // （plan=shim-cmd），不复制、不实现任何代理逻辑。
      // 非交互参数：-p/--print 跑单轮；--dangerously-skip-permissions 自动批准全部工具权限。
      launch: { command: 'agy', arguments: ['-p', '{prompt}'] },
      permission: { args: ['--dangerously-skip-permissions'] },
      // agy 走本地代理 + 自带工具循环，实测入群明显慢于其它 CLI（分钟级），
      // 默认 120s 验证窗会把它判成 JOIN_TIMEOUT（其实它在跑）。
      verify_seconds: 600,
    },
    doubao: {
      display_name: '豆包', method: 'cdp', enabled: false, port: 9334,
      launch: { executable: '', arguments: ['--remote-debugging-port=9334'], env_unset: ['ELECTRON_RUN_AS_NODE'] },
      // 启动后先等：页面出现并匹配 → 输入框可见，确认后才动手
      ready: { page_timeout_ms: 90000, composer_timeout_ms: 60000, poll_ms: 900, port_timeout_seconds: 60 },
      target: { type: 'page' },
      surface: { selector: '[contenteditable="true"], textarea' },
      submit: { button_regex: '发送|Send', fallback: 'Enter' },
      // 点「项目」→ 选同名项目；没有就「通过本地文件夹创建项目」→ 原生对话框 →「创建」。
      prepare: [
        // 实测：豆包的权限芯片（全部允许）只在「新工作任务」视图出现，老会话里没有 →
        // 先进入新建视图，再选目录/权限。
        { action: 'clickText', text: '新工作任务', optional: true, real: true, retry: 3, waitMs: 1800 },
        // 实测（2026-11-19）豆包工具栏：本地电脑 | 项目 | 全部允许 | 技能 | 插件 | 自动
        // 「项目」芯片点开才有面板：创建新项目 / 通过本地文件夹创建项目 / 项目列表。
        // 注意：不能再用「全部允许左边的邻居」推导，会点到「本地电脑」（执行环境选择）。
        { action: 'dismiss', times: 2, waitMs: 400 },
        { action: 'clickText', text: '新工作任务', optional: true, real: true, retry: 2, waitMs: 1800 },
        { action: 'dismiss', times: 1, waitMs: 400 },
        { action: 'openMenu', textRegex: '^项目$', minX: 420, readyText: '创建新项目', attempts: 5, retryMs: 900, waitMs: 900 },
        { action: 'clickText', container: '[role="listbox"],[class*="list-"]', text: '{workdirBase}', optional: true, retry: 3, waitMs: 1500 },
        { action: 'clickText', text: '通过本地文件夹创建项目', optional: true, real: true, waitMs: 2500 },
        { action: 'nativeFolder', optional: true, timeoutMs: 25000, waitMs: 2500 },
        { action: 'clickText', text: '创建', optional: true, real: true, waitMs: 3000 },
        { action: 'expectText', container: 'button, div', text: '{workdirBase}', minX: 300 },
        // 豆包：权限菜单三项（始终询问 / 按需确认 / 全部允许），要的是「全部允许」。
        { action: 'dismiss', times: 2, waitMs: 500 },
        { action: 'ensurePermission', readSelector: 'button', want: '全部允许',
          textRegex: '^(全部允许|始终询问|按需确认)$',
          container: '[role="menuitemradio"],[role="menuitem"]', option: '全部允许', attempts: 4, waitMs: 800 },
      ],
    },
  }
}

export function configPath(pluginDir) {
  return path.join(pluginDir, 'clients.json')
}

/**
 * v1 时代保存配置时，会把「当时的默认值」原样写进 clients.json；而下面的合并
 * 顺序是「存储值盖默认值」，于是数组字段一旦落盘就再也不会跟着代码升级。
 * 实测踩到：agy 的 launch.arguments 被固化成 ["{prompt}"]（缺 -p/--print），
 * 界面勾上一切正常，但 CLI 自检直接 exit 2，用户看到的就是「勾了不生效」。
 *
 * 这里只升级「确认是历史默认值」的写法；用户自己改过的参数一律不动。
 */
const SUPERSEDED_LAUNCH_ARGS = {
  agy: [['{prompt}']],
}

function sameStringArray(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false
  return a.every((item, index) => item === b[index])
}

function normalizeClient(id, value, fallback) {
  const base = JSON.parse(JSON.stringify(fallback))
  const merged = { ...base, ...(value || {}) }
  merged.launch = { ...base.launch, ...((value && value.launch) || {}) }
  const superseded = SUPERSEDED_LAUNCH_ARGS[id]
  if (superseded && superseded.some((args) => sameStringArray(args, merged.launch.arguments))) {
    merged.launch = { ...merged.launch, arguments: [...(base.launch.arguments || [])] }
  }
  merged.target = { ...base.target, ...((value && value.target) || {}) }
  merged.surface = { ...base.surface, ...((value && value.surface) || {}) }
  merged.submit = { ...base.submit, ...((value && value.submit) || {}) }
  merged.ready = { ...(base.ready || {}), ...((value && value.ready) || {}) }
  // prepare 步骤归代码所有：clients.json 是持久化的，旧数组会永远覆盖新默认
  // （实测 zcode 的 18 步旧数组没有 optional 修复，导致代码修好后依然 PREPARE_FAILED）。
  // 控制台不提供 prepare 编辑入口，因此这里直接丢弃持久化值，只认代码默认。
  merged.prepare = JSON.parse(JSON.stringify(base.prepare || []))
  // prepare 模式：'agent'=宿主模型驱动的自适应 prepare（最终方案，UI 变了自动适应，失败回退声明式）；
  // 'declarative'=步骤序列。桌面 GUI（cdp）客户端默认 agent；持久化值可覆盖。
  merged.prepare_mode = (value && (value.prepare_mode === 'agent' || value.prepare_mode === 'declarative'))
    ? value.prepare_mode
    : (base.prepare_mode || (base.method === 'cdp' ? 'agent' : 'declarative'))
  // 桌面客户端注入重试：cdp 默认 2 次重试（共 3 次尝试），dsh-native 默认 1 次重试；
  // CLI 仍为 0（CLI 失败多为环境/额度问题，重试只会更慢）。
  const retryDefault = base.method === 'cdp' ? 2 : (base.method === 'dsh-native' ? 1 : 0)
  const retry = Number(merged.retry_attempts)
  merged.retry_attempts = Number.isFinite(retry) && retry >= 0
    ? Math.min(4, Math.floor(retry)) : retryDefault
  const backoff = Number(merged.retry_backoff_ms)
  merged.retry_backoff_ms = Number.isFinite(backoff) && backoff >= 0 ? backoff : 3000
  merged.enabled = Boolean(merged.enabled)
  merged.port = Number.isFinite(Number(merged.port)) ? Number(merged.port) : base.port
  return merged
}

export function normalizeConfig(raw) {
  const defaults = defaultClients()
  const incoming = (raw && raw.clients) || {}
  const clients = {}
  for (const [id, fallback] of Object.entries(defaults)) {
    clients[id] = normalizeClient(id, incoming[id], fallback)
  }
  return {
    version: CONFIG_VERSION,
    console: {
      inject_timeout_seconds: 20,
      confirm_timeout_seconds: 15,
      verify_timeout_seconds: 120,
      serial_per_client: true,
      ...(raw && raw.console ? raw.console : {}),
    },
    clients,
    // metrics 决胜的评分权重：面板配置页可调；保存时同时写进技能侧 swarm.config.json，
    // 新项目创建时随 policy 冻结（老项目保持自己的权重，不回溯改历史判断）。
    defaults: {
      election: {
        score_weights: normalizeScoreWeights(
          raw && raw.defaults && raw.defaults.election
            ? raw.defaults.election.score_weights : null),
      },
      // 策略 C 并行吞吐调参（代码所有；旧配置无此块时用默认，保存即落盘）。
      parallel: normalizeParallel(raw && raw.defaults ? raw.defaults.parallel : null),
    },
  }
}

export function validateConfig(config) {
  const errors = []
  const weights = (config && config.defaults && config.defaults.election)
    ? config.defaults.election.score_weights : null
  if (weights) {
    for (const [key, label] of SCORE_WEIGHT_ITEMS) {
      const value = weights[key]
      if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 50) {
        errors.push('score_weights.' + key + ' (' + label + ') must be 0..50')
      }
    }
    const total = Object.values(weights).reduce((a, b) => a + b, 0)
    if (total <= 0) errors.push('score_weights: at least one weight must be > 0')
  }
  if (!config || typeof config !== 'object') errors.push('config must be an object')
  const clients = (config && config.clients) || {}
  for (const [id, client] of Object.entries(clients)) {
    if (!['cdp', 'dsh-native', 'cli'].includes(client.method)) {
      errors.push(`${id}: unknown method ${client.method}`)
    }
    // A disabled client may be installed-but-unconfigured; only an enabled one
    // must be dispatchable. Saving a config that merely lists it must not fail.
    if (!client.enabled) continue
    if (client.method === 'cdp') {
      if (!Number.isInteger(client.port) || client.port < 1024 || client.port > 65535) {
        errors.push(`${id}: cdp port must be 1024..65535`)
      }
      if (!client.launch || !client.launch.executable) {
        errors.push(`${id}: cdp client needs launch.executable`)
      }
    }
    if (client.method === 'cli' && !(client.launch && client.launch.command)) {
      errors.push(`${id}: cli client needs launch.command`)
    }
  }
  return errors
}

async function writeConfig(pluginDir, config) {
  await fs.mkdir(pluginDir, { recursive: true })
  const target = configPath(pluginDir)
  const temp = `${target}.${process.pid}.tmp`
  await fs.writeFile(temp, JSON.stringify(config, null, 2), 'utf8')
  await fs.rename(temp, target)
  return config
}

export async function loadConfig(pluginDir) {
  const file = configPath(pluginDir)
  try {
    const raw = JSON.parse(await fs.readFile(file, 'utf8'))
    const config = normalizeConfig(raw)
    // 老版本配置读进来就顺手升级落盘（只写一次；写不进去也不影响本次使用）
    if ((raw && raw.version) !== CONFIG_VERSION) {
      writeConfig(pluginDir, config).catch(() => {})
    }
    return config
  } catch (error) {
    if (error.code === 'ENOENT') return normalizeConfig(null)
    throw error
  }
}

/**
 * 把评分权重写进技能侧 `<swarmHome>/swarm.config.json` 的 defaults.election。
 * 技能创建新项目时从这里读 policy 并冻结权重；老项目不受影响。
 */
async function writeSwarmScoreWeights(weights) {
  const home = process.env.AGENT_SWARM_HOME || path.join(os.homedir(), '.agent-swarm')
  const file = path.join(home, 'swarm.config.json')
  let doc = {}
  try {
    const parsed = JSON.parse(await fs.readFile(file, 'utf8'))
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) doc = parsed
  } catch { /* 不存在/损坏时就新建 */ }
  if (!doc.defaults || typeof doc.defaults !== 'object') doc.defaults = {}
  if (!doc.defaults.election || typeof doc.defaults.election !== 'object') doc.defaults.election = {}
  doc.defaults.election.score_weights = weights
  await fs.mkdir(home, { recursive: true }).catch(() => {})
  await fs.writeFile(file, JSON.stringify(doc, null, 2) + '\n', 'utf8')
}

export async function saveConfig(pluginDir, raw) {  const config = normalizeConfig(raw)
  const errors = validateConfig(config)
  if (errors.length) {
    const err = new Error(`invalid config: ${errors.join('; ')}`)
    err.code = 'CONFIG_INVALID'
    err.details = { errors }
    throw err
  }
  const written = await writeConfig(pluginDir, config)
  // 同步到技能侧配置（失败不阻断保存：面板已存，下次保存会重试）
  try {
    await writeSwarmScoreWeights(config.defaults.election.score_weights)
  } catch { /* 技能 home 不可写时保存配置仍然成功 */ }
  return written
}

export function enabledClients(config) {
  return Object.entries(config.clients)
    .filter(([, client]) => client.enabled)
    .map(([id, client]) => ({ id, ...client }))
}
