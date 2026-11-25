window.__ModuleLoader__.load({
  id: 'agent-swarm-console',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useCallback, useEffect, useMemo, useState } = React

    // API 定位：
    //   1) 优先同源（宿主把 API 挂到 DSH 自己的 webServer 上）→ 不会打错实例，也没有 CORS
    //   2) 同源不可用时退回端口探测（老版本宿主 / 独立端口模式）
    const SAME_ORIGIN = '/agent-swarm-console/api'
    const API_CANDIDATES = [18777, 18778, 18779, 18780].map((port) => `http://127.0.0.1:${port}/agent-swarm-console/api`)
    let API = SAME_ORIGIN
    let apiProbe = null
    // 探针必须验「确实是我们的 API」：只看 response.ok 会把 SPA fallback 的
    // 200 index.html 当成成功（旧宿主没挂路由时就是这样），随后 JSON 解析全炸。
    async function probeApi(base, timeoutMs) {
      try {
        const response = await fetch(`${base}/capabilities`, { signal: AbortSignal.timeout(timeoutMs) })
        if (!response.ok) return false
        const type = String(response.headers.get('content-type') || '')
        if (!type.includes('application/json')) return false
        const body = await response.json()
        return Boolean(body && body.ok === true && body.data)
      } catch {
        return false
      }
    }
    async function resolveApi() {
      if (apiProbe) return apiProbe
      apiProbe = (async () => {
        if (await probeApi(SAME_ORIGIN, 2000)) { API = SAME_ORIGIN; return API }
        for (const base of API_CANDIDATES) {
          if (await probeApi(base, 1500)) { API = base; return base }
        }
        API = SAME_ORIGIN
        return API
      })()
      return apiProbe
    }
    const TABS = [
      ['input', '输入'], ['config', '配置'], ['lists', '列表'],
      ['health', '健康'], ['logs', '日志'], ['evolution', '进化'],
    ]

    async function call(path, options = {}) {
      await resolveApi()
      let response
      try {
        response = await fetch(`${API}${path}`, {
          headers: { 'content-type': 'application/json' },
          ...options,
        })
      } catch (problem) {
        // 「Failed to fetch」= 请求根本没到服务端：把地址和原因一起说清楚，别让用户猜
        throw new Error(`连不上控制台 API（${API}${path}）：${problem.message || problem}。请确认 DSH 已重启并加载了最新插件。`)
      }
      const type = String(response.headers.get('content-type') || '')
      if (!type.includes('application/json')) {
        throw new Error(`API 返回的不是 JSON（HTTP ${response.status}，${type || '无 content-type'}）：${API}${path} —— 可能是插件版本不一致，重启 DSH 后再试`)
      }
      const body = await response.json()
      if (!body.ok) {
        const error = body.error || {}
        throw new Error(`${error.code || 'ERROR'}: ${error.message || 'request failed'}`)
      }
      return body.data
    }

    // 进度状态 → 展示用的文字/颜色
    const PROGRESS_LABEL = {
      queued: '排队中',
      'cli-check': '检查 CLI',
      opening: '正在打开',
      preparing: '准备目录/权限',
      retrying: '注入失败，自动重试',
      sent: '已发送，等待入群',
      waiting: '等待入群',
      joined: '已入群',
      uncertain: '未确认',
      failed: '失败',
      skipped: '已跳过',
    }
    function progressColor(state) {
      if (state === 'joined') return '#1a7f37'
      if (state === 'failed') return '#b3261e'
      if (state === 'uncertain') return '#9a6700'
      if (state === 'retrying') return '#b26a00'
      if (state === 'queued' || state === 'skipped') return '#6b7280'
      return '#247bbf'
    }

    const styles = {
      wrap: { display: 'flex', flexDirection: 'column', gap: 12, padding: 16, height: '100%',
        overflow: 'auto', fontFamily: 'var(--dsw-font-sans, system-ui)', fontSize: 13,
        color: 'var(--dsw-alias-label-primary, #1c1c1c)' },
      tabs: { display: 'flex', gap: 6, borderBottom: '1px solid var(--dsw-alias-border-l1, #ddd)',
        paddingBottom: 8, position: 'sticky', top: 0, background: 'var(--dsw-alias-bg-layer-1, #fff)', zIndex: 2 },
      tab: (active) => ({ padding: '6px 10px', borderRadius: 6, cursor: 'pointer',
        border: '1px solid ' + (active ? 'var(--dsw-alias-brand-primary, #247bbf)' : 'transparent'),
        background: active ? 'var(--dsw-alias-bg-layer-2, #eaf3fb)' : 'transparent' }),
      card: { border: '1px solid var(--dsw-alias-border-l1, #ddd)', borderRadius: 8, padding: 12,
        display: 'flex', flexDirection: 'column', gap: 8 },
      row: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
      input: { padding: '6px 8px', borderRadius: 10, border: '1px solid var(--dsw-alias-border-l1, #ddd)',
        background: 'transparent', color: 'inherit', font: 'inherit', outline: 'none' },
      // 原生 composer 的输入区：无边框、透明、随内容长高
      chipRow: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
      // 客户端选择胶囊（原生卡片底部的 chip 观感）
      pill: {
        padding: '4px 10px', borderRadius: 999, cursor: 'pointer', fontSize: 12, lineHeight: 1.4,
        border: '1px solid var(--dsw-alias-border-l1, #ddd)', background: 'transparent',
        color: 'var(--dsw-alias-label-secondary, inherit)',
      },
      pillActive: {
        border: '1px solid var(--dsw-alias-brand-primary, #247bbf)',
        background: 'var(--dsw-alias-bg-layer-2, rgba(36,123,191,0.08))',
        color: 'var(--dsw-alias-label-primary, inherit)',
        fontWeight: 500,
      },
      // 圆形发送键（DSH 原生 composer 右下角那颗）
      sendButton: {
        width: 32, height: 32, borderRadius: 999, display: 'inline-flex', alignItems: 'center',
        justifyContent: 'center', cursor: 'pointer', fontSize: 15, lineHeight: 1,
        border: '1px solid var(--dsw-alias-brand-primary, #247bbf)',
        background: 'var(--dsw-alias-brand-primary, #247bbf)', color: '#fff',
      },
      ghostMini: {
        padding: '6px 12px', borderRadius: 999, cursor: 'pointer', fontSize: 12,
        border: '1px solid var(--dsw-alias-border-l1, #ddd)', background: 'transparent',
        color: 'inherit',
      },
      composerInput: { width: '100%', border: 'none', outline: 'none', background: 'transparent',
        color: 'var(--dsw-alias-label-primary, inherit)', font: 'inherit', fontSize: 14, lineHeight: 1.55,
        resize: 'none', minHeight: 72, maxHeight: 280, padding: 0 },
      button: { padding: '8px 18px', borderRadius: 999, cursor: 'pointer', fontSize: 13,
        border: '1px solid var(--dsw-alias-brand-primary, #247bbf)',
        background: 'var(--dsw-alias-brand-primary, #247bbf)', color: '#fff' },
      buttonDisabled: { opacity: 0.45, cursor: 'not-allowed' },
      ghost: { padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
        border: '1px solid var(--dsw-alias-border-l1, #ccc)', background: 'transparent', color: 'inherit' },
      table: { width: '100%', borderCollapse: 'collapse' },
      th: { textAlign: 'left', padding: '6px 8px', borderBottom: '1px solid var(--dsw-alias-border-l1, #ddd)',
        fontWeight: 600, fontSize: 12, opacity: 0.8 },
      td: { padding: '6px 8px', borderBottom: '1px solid var(--dsw-alias-border-l1, #eee)',
        verticalAlign: 'top' },
      pre: { margin: 0, padding: 8, background: 'var(--dsw-alias-bg-layer-2, #f6f8fa)', borderRadius: 6,
        maxHeight: 260, overflow: 'auto', fontSize: 12, whiteSpace: 'pre-wrap' },
      tag: (color) => ({ padding: '2px 8px', borderRadius: 999, fontSize: 12,
        background: color === 'ok' ? '#e6f4ea' : color === 'bad' ? '#fdecea' : '#fff4e5',
        color: color === 'ok' ? '#1e7b34' : color === 'bad' ? '#b3261e' : '#8a5300' }),
      /* 输入区外壳：贴合 DSH 输入框的形态 —— 上沿是工作目录选择器，中间是输入框，下沿是动作。 */
      composer: {
        border: '1px solid var(--dsw-alias-border-l1, #e3e3e3)', borderRadius: 16, padding: 12,
        display: 'flex', flexDirection: 'column', gap: 10,
        background: 'var(--dsw-alias-bg-layer-1, #fff)',
      },
      composerTop: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
      composerFoot: {
        display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap',
        borderTop: '1px solid var(--dsw-alias-border-l1, #eee)', paddingTop: 8,
      },
      workdirMenu: {
        position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 40, minWidth: 360, maxWidth: 520,
        maxHeight: 420, overflowY: 'auto',
        padding: 6, borderRadius: 10, background: 'var(--dsw-alias-bg-overlay, #fff)',
        border: '1px solid var(--dsw-alias-border-l1, #ddd)',
        boxShadow: '0 8px 24px rgba(0,0,0,0.16)',
      },
      workdirMenuHead: { padding: '6px 10px 4px', fontSize: 11, opacity: 0.6, fontWeight: 600 },
      workdirMenuItem: {
        display: 'flex', width: '100%', alignItems: 'center', gap: 8, padding: '7px 10px',
        border: 'none', borderRadius: 8, background: 'transparent', cursor: 'pointer',
        textAlign: 'left', fontSize: 13, color: 'inherit', lineHeight: 1.3,
        whiteSpace: 'nowrap',
      },
      workdirMenuItemActive: { background: 'var(--dsw-alias-bg-layer-2, rgba(0,0,0,0.06))' },
      workdirMenuPath: {
        marginLeft: 10, flex: '0 1 auto', fontSize: 11, opacity: 0.5, maxWidth: 240,
        overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
      },
      workdirMenuSep: { height: 1, margin: '6px 4px', background: 'var(--dsw-alias-border-l1, #eee)' },
      workdirMenuEmpty: { padding: '6px 10px', fontSize: 12, opacity: 0.5 },
      workdirChip: { display: 'inline-flex', gap: 6, alignItems: 'center', padding: '4px 10px',
        borderRadius: 999, cursor: 'pointer', maxWidth: 260,
        border: '1px solid var(--dsw-alias-border-l1, #ccc)', background: 'transparent',
        color: 'inherit', font: 'inherit', fontSize: 12 },
      workdirPath: { fontSize: 11, opacity: 0.6, maxWidth: 320, overflow: 'hidden',
        textOverflow: 'ellipsis', whiteSpace: 'nowrap', direction: 'rtl', textAlign: 'left' },
      link: { padding: 0, border: 'none', background: 'transparent', color: 'inherit',
        opacity: 0.6, cursor: 'pointer', fontSize: 11 },
    }

    // 客户端 Cordis Context（apply 时注入）；宿主服务必须惰性取，不能固化成值。
    let SHARED_CTX = null
    /** 当前语言是不是英文（决定入口名用 Swarm 还是 蜂群）。 */
    function localeIsEnglish() {
      try {
        const service = clientService('locale')
        const snapshot = service && service.getLocale ? service.getLocale() : null
        const id = String((snapshot && (snapshot.id || snapshot.locale)) || '')
        return id.toLowerCase().startsWith('en')
      } catch { return false }
    }

    function clientService(name) {
      try {
        const service = SHARED_CTX && SHARED_CTX.get ? SHARED_CTX.get(name) : null
        return service || null
      } catch { return null }
    }

    function stateColor(value) {
      if (value === 'JOINED' || value === 'ok') return 'ok'
      if (value === 'FAILED' || value === 'INPUT_UNCERTAIN' || value === 'unconfirmed') return 'bad'
      return 'warn'
    }

    function Table({ columns, rows, empty = '暂无数据', onRowClick }) {
      if (!rows || !rows.length) return h('div', { style: { opacity: 0.6 } }, empty)
      return h('table', { style: styles.table },
        h('thead', null, h('tr', null, columns.map(([key, label]) =>
          h('th', { key, style: styles.th }, label)))),
        h('tbody', null, rows.map((row, index) =>
          h('tr', {
            key: row && row.key != null ? row.key : index,
            style: onRowClick ? { cursor: 'pointer' } : null,
            title: onRowClick ? '点击查看详情' : undefined,
            onClick: onRowClick ? () => onRowClick(row) : undefined,
          }, columns.map(([key, label, render]) =>
            // 第三项可选：自定义单元格（状态标签 / 目标摘要等）。
            h('td', { key, style: styles.td }, render ? render(row) : (row[key] ?? '')))))))
    }

    const pad2 = (n) => String(n).padStart(2, '0')

    /**
     * 统一时间显示：技能侧所有时间戳都是 UTC ISO（...Z），这里一律转成本机时区，
     * 输出 'YYYY-MM-DD HH:mm:ss'。无时区信息的裸时间按 UTC 解释（技能侧就是这么写的）。
     */
    function fmtTime(value) {
      if (!value) return '—'
      let date = null
      if (value instanceof Date) {
        date = value
      } else if (typeof value === 'number') {
        date = new Date(value)
      } else {
        const raw = String(value).trim()
        // '2026-11-19 10:51' 这种 MySQL 风格：补 T 再按 UTC 解析
        const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(raw) ? raw.replace(' ', 'T') + 'Z' : raw
        date = new Date(normalized)
      }
      if (!date || Number.isNaN(date.getTime())) return String(value)
      return date.getFullYear() + '-' + pad2(date.getMonth() + 1) + '-' + pad2(date.getDate())
        + ' ' + pad2(date.getHours()) + ':' + pad2(date.getMinutes()) + ':' + pad2(date.getSeconds())
    }

    /** 文本里内嵌的 ISO-8601 UTC 时间（...Z）一律换成本机时区写法。 */
    const ISO_UTC_RE = /(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z/g
    function fmtText(value) {
      if (value == null) return ''
      return String(value).replace(ISO_UTC_RE, (match, y, mo, d, h, mi, s) => fmtTime(`${y}-${mo}-${d}T${h}:${mi}:${s}Z`))
    }

    /** 只有时分秒（进度/自检这类当天信息）。 */
    function fmtClock(value) {
      const full = fmtTime(value)
      return full.length >= 19 ? full.slice(11, 19) : full
    }

    // 非当天的时间要带日期，否则「两天前 22:42」会显示成「22:42:48」像未来时间。
    function fmtDayClock(value) {
      const full = fmtTime(value)
      return full.length >= 16 ? full.slice(5, 16) : full
    }

    // 与 host/cli-check.js 的 CLI_CHECK_TTL_MS 保持一致（1h）。
    const CLI_CHECK_TTL_MS = 60 * 60 * 1000

    function person(agentId, client) {
      if (!agentId) return '—'
      return client ? `${client} / ${agentId}` : String(agentId)
    }

    function projectTag(status) {
      if (status === 'active' || status === 'completed') return 'ok'
      return 'warn'
    }

    function taskTag(status) {
      if (status === 'completed') return 'ok'
      if (status === 'failed' || status === 'blocked' || status === 'cancelled') return 'bad'
      return 'warn'
    }

    function InputTab({ enabled }) {
      const [goal, setGoal] = useState('')
      const [workdir, setWorkdir] = useState(() => {
        try { return window.localStorage.getItem('agent-swarm-console.workdir') || '' } catch { return '' }
      })
      const [selected, setSelected] = useState([])
      const [picking, setPicking] = useState(false)
      const [menuOpen, setMenuOpen] = useState(false)
      const [dshWorkspaces, setDshWorkspaces] = useState([])
      const [manualMode, setManualMode] = useState(false)
      const [result, setResult] = useState(null)
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const [progress, setProgress] = useState(null)

      useEffect(() => {
        setSelected(enabled.map((client) => client.id))
      }, [enabled.map((client) => client.id).join(',')])

      useEffect(() => {
        try {
          if (workdir) window.localStorage.setItem('agent-swarm-console.workdir', workdir)
          else window.localStorage.removeItem('agent-swarm-console.workdir')
        } catch { /* ignore */ }
      }, [workdir])

      const toggle = (id) => setSelected((current) =>
        current.includes(id) ? current.filter((item) => item !== id) : [...current, id])

      const workdirName = useMemo(() => {
        const parts = String(workdir || '').split(/[\\/]+/).filter(Boolean)
        return parts.length ? parts[parts.length - 1] : ''
      }, [workdir])

      // 输入框随内容长高（原生 composer 行为）
      const rows = useMemo(() => {
        const lineCount = String(goal || '').split('\n').length
        return Math.min(14, Math.max(3, lineCount + 1))
      }, [goal])

      // Enter 发送、Shift+Enter 换行（与原生一致）
      function onComposerKeyDown(event) {
        if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent?.isComposing) {
          event.preventDefault()
          if (!busy && goal.trim() && selected.length) run(false)
        }
      }

      // 输入框上方的目录选择器：弹宿主原生文件夹对话框，选中的目录就是每个客户端要注入的工作目录。
      // 选中目录：写入状态（各客户端分发时会切到这个目录）
      function applyWorkdir(path) {
        if (!path) return
        setWorkdir(path)
        setMenuOpen(false)
        setManualMode(false)
      }

      // 打开下拉时刷新 DSH 工作区列表（与原生侧边栏同一份数据）
      useEffect(() => {
        if (!menuOpen) return
        call('/workspaces')
          .then((data) => setDshWorkspaces((data && data.items) || []))
          .catch(() => setDshWorkspaces([]))
      }, [menuOpen])

      // 原生目录选择器：和 DSH「添加工作区目录」完全同一个选择器
      async function pickWithNativePicker() {
        setPicking(true); setError('')
        try {
          const ui = clientService('uiWorkspace')
          if (ui && typeof ui.pickDirectory === 'function') {
            const path = await ui.pickDirectory()
            if (path) { applyWorkdir(path); return }
            return
          }
          // 退化路径：宿主原生对话框
          const picked = await call('/pick-folder', {
            method: 'POST',
            body: JSON.stringify({ initial: workdir, title: '选择蜂群工作目录' }),
          })
          if (picked && picked.ok && picked.path) applyWorkdir(picked.path)
        } catch (problem) { setError(problem.message) } finally { setPicking(false) }
      }

      // 把当前目录添加为 DSH 工作区（出现在侧边栏「工作区」里，和原生一致）
      async function addAsWorkspace(path) {
        const target = path || workdir
        if (!target) return
        setPicking(true); setError('')
        try {
          const workspaces = clientService('workspaces')
          if (workspaces && typeof workspaces.create === 'function') {
            await workspaces.create({ path: target })
            setMenuOpen(false)
          } else {
            setError('当前环境下无法创建 DSH 工作区')
          }
        } catch (problem) { setError(problem.message) } finally { setPicking(false) }
      }


      // 轮询进度：直到 status 不再是 running
      async function watchProgress(traceId) {
        let misses = 0
        for (let i = 0; i < 3000; i += 1) {
          let snapshot = null
          try {
            snapshot = await call('/dispatch/progress?trace=' + encodeURIComponent(traceId))
          } catch { /* 网络抖动就让下一轮再试 */ }
          if (snapshot && snapshot.found) {
            misses = 0
            setProgress(snapshot)
            if (snapshot.status !== 'running') return snapshot
          } else {
            // 连续 5 次都查不到这次分发 = 宿主根本没开始（进程重载/版本不一致）
            misses += 1
            if (misses >= 5) {
              setError('宿主没有这次分发的进度记录（trace ' + traceId + '）——请重启 DSH 后再试')
              return null
            }
          }
          await new Promise((resolve) => setTimeout(resolve, 700))
        }
        return null
      }

      async function run(dryRun) {
        // 先在本地拦住最常见的误操作：没选工作目录（宿主也会拒，但这里提示更快更清楚）
        if (!dryRun && !String(workdir || '').trim()) {
          setError('请先在上方选择工作目录（点「选择工作目录」）')
          return
        }
        setBusy(true); setError(''); setResult(null); setProgress(null)
        try {
          // 预览（dryRun）走同步，秒回；真实分发走异步 + 进度轮询
          if (dryRun) {
            const preview = await call('/dispatch', {
              method: 'POST',
              body: JSON.stringify({ goal, workdir, targets: selected, dryRun: true }),
            })
            setResult(preview)
            return
          }
          const started = await call('/dispatch', {
            method: 'POST',
            body: JSON.stringify({ goal, workdir, targets: selected, async: true }),
          })
          const finalSnapshot = await watchProgress(started.trace_id)
          if (finalSnapshot) {
            setProgress(finalSnapshot)
            setResult({
              trace_id: finalSnapshot.trace_id,
              status: String(finalSnapshot.status || '').toUpperCase(),
              workdir: finalSnapshot.workdir,
              prompt: finalSnapshot.prompt,
              joined: finalSnapshot.joined || [],
              failed: finalSnapshot.failed || [],
              states: Object.fromEntries(Object.entries(finalSnapshot.clients || {}).map(([id, value]) => [id, {
                state: value.state === 'joined' ? 'JOINED'
                  : value.state === 'failed' ? 'FAILED'
                    : value.state === 'uncertain' ? 'INPUT_UNCERTAIN' : 'SENT',
                reason: value.reason || value.detail || '',
                project_id: value.project_id || '',
              }])),
            })
          } else {
            setError('进度轮询超时（>35 分钟），请到「日志」页看 trace ' + started.trace_id)
          }
        } catch (problem) { setError(problem.message) } finally { setBusy(false) }
      }

      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
      h('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 } },
        // 卡片外：目录选择（原生也是把工作区芯片放在输入框上方）
        h('div', { style: styles.chipRow },
      // 目录选择器（对齐 DSH 原生「选择 / 添加工作区目录」）
      h('div', { style: { position: 'relative' } },
      h('button', { type: 'button', style: styles.workdirChip, disabled: picking,
      title: workdir || '选择工作目录（与 DSH 工作区同一套选择器）',
      onClick: () => setMenuOpen((open) => !open) },
      h('span', { 'aria-hidden': true, style: { opacity: 0.75 } }, '📁'),
      h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } },
      picking ? '选择中…' : (workdirName || '选择工作目录')),
      h('span', { style: { opacity: 0.5 } }, '⌄')),
      menuOpen ? h('div', { style: styles.workdirMenu },
      h('button', { type: 'button', style: styles.workdirMenuItem, disabled: picking,
      onClick: pickWithNativePicker },
      h('span', null, '＋ 选择文件夹…'),
      h('span', { style: styles.workdirMenuPath }, '系统目录选择器')),
      workdir ? h('button', { type: 'button', style: styles.workdirMenuItem, disabled: picking,
      onClick: () => addAsWorkspace(workdir) },
      h('span', null, '＋ 添加为 DSH 工作区'),
      h('span', { style: styles.workdirMenuPath }, workdirName)) : null,
      h('button', { type: 'button', style: styles.workdirMenuItem,
      onClick: () => { setManualMode((current) => !current) } },
      h('span', null, '⌨ 手动输入路径…')),
      manualMode ? h('div', { style: { padding: '6px 10px 10px' } },
      h('input', { type: 'text', value: workdir, placeholder: 'D:\\path\\to\\project',
      style: { ...styles.input, width: '100%', fontSize: 12 },
      onChange: (event) => setWorkdir(event.target.value),
      onKeyDown: (event) => { if (event.key === 'Enter') setMenuOpen(false) } }),
      h('div', { style: { fontSize: 11, opacity: 0.55, marginTop: 4 } }, '回车确认')) : null,
      h('div', { style: styles.workdirMenuSep }),
      h('div', { style: styles.workdirMenuHead }, 'DSH 工作区'),
      dshWorkspaces.length
      ? dshWorkspaces.slice(0, 12).map((item) => h('button', {
      key: item.id || item.path,
      type: 'button',
      style: { ...styles.workdirMenuItem, ...(workdir === item.path ? styles.workdirMenuItemActive : {}) },
      title: item.path || '',
      onClick: () => applyWorkdir(item.path),
      },
      h('span', { style: { fontWeight: 500 } }, item.title || (item.path || '').split(/[\\/]/).filter(Boolean).pop()),
      h('span', { style: styles.workdirMenuPath }, item.path || '')))
      : h('div', { style: styles.workdirMenuEmpty }, '还没有工作区'),
      ) : null),
      workdir ? h('span', { style: styles.workdirPath, title: workdir }, workdir) : null,
      h('span', { style: { marginLeft: 'auto', fontSize: 11, opacity: 0.6 } },
      '分发时各客户端会自动切到这个目录')),
        // 卡片：无边框输入区 + 底部工具条（对齐 DSH 原生 composer）
        h('div', { style: styles.composer },
          h('textarea', { value: goal, rows, style: styles.composerInput,
            placeholder: '描述你想让蜂群做什么…（Enter 发送，Shift+Enter 换行）',
            onChange: (event) => setGoal(event.target.value),
            onKeyDown: onComposerKeyDown }),
          h('div', { style: styles.composerFoot },
            h('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' } },
              enabled.map((client) => h('button', {
                key: client.id,
                type: 'button',
                style: { ...styles.pill, ...(selected.includes(client.id) ? styles.pillActive : {}) },
                onClick: () => toggle(client.id),
                title: client.name + '（' + client.method + '）',
              }, client.name))),
            h('span', { style: { marginLeft: 'auto', fontSize: 12, opacity: 0.55 } },
              '只有 agent.joined 才算成功'),
            h('button', { style: styles.ghostMini, disabled: busy || !goal.trim(),
              onClick: () => run(true) }, '预览'),
            h('button', {
              type: 'button',
              style: { ...styles.sendButton, ...(busy || !goal.trim() || !selected.length ? styles.buttonDisabled : {}) },
              disabled: busy || !goal.trim() || !selected.length,
              onClick: () => run(false),
              title: '分发（Enter）',
            }, busy ? '···' : '↑')),
        ),
      ),
      // 进度清单：哪个客户端在打开、哪个已打开、哪个已入群
      progress && progress.clients
        ? h('div', { style: styles.card },
          h('div', { style: styles.row },
            h('strong', null, '分发进度'),
            h('span', { style: styles.tag(progress.status === 'completed' ? 'ok' : progress.status === 'failed' ? 'bad' : 'warn') },
              progress.status === 'running' ? '进行中' : progress.status === 'completed' ? '已完成' : progress.status === 'partial' ? '部分完成' : '失败'),
            h('span', { style: { fontSize: 12, opacity: 0.55 } }, 'trace ' + progress.trace_id),
            progress.phase === 'verifying'
              ? h('span', { style: { fontSize: 12, opacity: 0.7 } }, '（等待各客户端入群…）')
              : null),
          h('div', { style: { display: 'flex', flexDirection: 'column', gap: 2 } },
            Object.values(progress.clients).map((item) => h('div', {
              key: item.id,
              style: { display: 'flex', gap: 10, alignItems: 'center', padding: '4px 2px', fontSize: 13,
                borderBottom: '1px solid var(--dsw-alias-border-l1, #f0f0f0)' },
            },
            h('span', { style: { width: 10, height: 10, borderRadius: 999, flex: '0 0 auto',
              background: progressColor(item.state) } }),
            h('span', { style: { width: 96, flex: '0 0 auto' } }, item.name || item.id),
            h('span', { style: { width: 130, flex: '0 0 auto', whiteSpace: 'nowrap',
              color: progressColor(item.state) } },
              PROGRESS_LABEL[item.state] || item.state),
            h('span', { style: { flex: '1 1 auto', minWidth: 0, opacity: 0.75, overflow: 'hidden',
              textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
              title: item.message || item.detail || '' },
              // 状态文字已经说明了就不重复；有额外说明（失败原因/pid）才显示
              (() => {
                const detail = String(item.message || item.detail || '')
                const label = PROGRESS_LABEL[item.state] || item.state
                return detail === label ? '' : detail
              })()),
            item.duration_ms
              ? h('span', { style: { fontSize: 11, opacity: 0.5, flex: '0 0 auto' } }, (item.duration_ms / 1000).toFixed(1) + 's')
              : null))))
        : null,
        error ? h('div', { style: { color: '#b3261e' } }, error) : null,
        result ? h('div', { style: styles.card },
          h('div', { style: styles.row },
            h('strong', null, `trace ${result.trace_id}`),
            h('span', { style: styles.tag(stateColor(result.status === 'COMPLETED' ? 'ok' : 'warn')) },
              result.status)),
          result.workdir ? h('div', { style: styles.row },
            h('span', { style: { opacity: 0.6 } }, '工作目录'),
            h('code', null, result.workdir)) : null,
          h('div', { style: styles.row }, h('code', null, result.prompt)),
          h('table', { style: styles.table },
            h('thead', null, h('tr', null, ['客户端', '状态', '原因', '项目'].map((label) =>
              h('th', { key: label, style: styles.th }, label)))),
            h('tbody', null, Object.entries(result.states).map(([id, value]) =>
              h('tr', { key: id },
                h('td', { style: styles.td }, id),
                h('td', { style: styles.td }, h('span', { style: styles.tag(stateColor(value.state)) }, value.state)),
                h('td', { style: styles.td }, value.reason || value.message || ''),
                h('td', { style: styles.td }, value.project_id || ''))))),
        ) : null)
    }

    function ConfigTab({ config, reload }) {
      const [draft, setDraft] = useState(config)
      const [message, setMessage] = useState('')
      useEffect(() => setDraft(config), [config && config.version])

      if (!draft) return h('div', null, '加载配置…')
      const clients = draft.clients || {}

      function patch(id, change) {
        setDraft((current) => ({
          ...current,
          clients: { ...current.clients, [id]: { ...current.clients[id], ...change } },
        }))
      }

      async function save() {
        try {
          const saved = await call('/config', { method: 'POST', body: JSON.stringify(draft) })
          const count = Object.values((saved && saved.config && saved.config.clients) || {}).filter((item) => item.enabled).length
          setMessage(`已保存：${count} 个客户端启用（下次分发即生效）`)
          if (reload) reload()
        } catch (problem) { setMessage(problem.message) }
      }

      const header = h('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 } },
        h('div', { style: { fontWeight: 600 } }, '客户端（勾上 = 自动分发注入）'),
        h('div', { style: { fontSize: 12, opacity: 0.6 } },
          '「自动重启」只对桌面客户端（cdp）生效：应用开着但没开调试端口时，会先关闭该应用再带端口重启。只针对本行配置的可执行文件，不会动浏览器或其它程序。'))
      const head = h('thead', null, h('tr', null,
        ['启用', '客户端', '方法', '端口', '可执行 / 命令', '自动重启'].map((label) =>
          h('th', { key: label, style: styles.th }, label))))
      const body = h('tbody', null, Object.entries(clients).map(([id, client]) => {
        const launch = client.launch || {}
        return h('tr', {
          key: id,
          style: { cursor: 'pointer' },
          title: '点整行切换启用 / 停用',
          // 整行可点：实测用户会去点客户端名字，而只有那个小方框绑了事件，
          // 结果「选了没反应」→ 保存写回的仍是旧值。行内控件自己的点击要放过。
          onClick: (event) => {
            const tag = String(((event && event.target) || {}).tagName || '').toUpperCase()
            if (tag === 'INPUT' || tag === 'SELECT' || tag === 'OPTION' || tag === 'BUTTON' || tag === 'TEXTAREA') return
            patch(id, { enabled: !client.enabled })
          },
        },
          h('td', { style: styles.td }, h('input', {
            type: 'checkbox', checked: !!client.enabled,
            onChange: (event) => patch(id, { enabled: event.target.checked }),
          })),
          h('td', { style: styles.td }, client.display_name || id),
          h('td', { style: styles.td }, h('select', {
            value: client.method, style: styles.input,
            onChange: (event) => patch(id, { method: event.target.value }),
          }, ['cdp', 'dsh-native', 'cli'].map((method) =>
            h('option', { key: method, value: method }, method)))),
          h('td', { style: styles.td }, client.port || '—'),
          h('td', { style: styles.td }, h('input', {
            value: launch.executable || launch.command || '',
            style: { ...styles.input, width: 320 },
            onChange: (event) => patch(id, {
              launch: {
                ...launch,
                ...(client.method === 'cli'
                  ? { command: event.target.value }
                  : { executable: event.target.value }),
              },
            }),
          })),
          h('td', { style: styles.td },
            client.method === 'cdp'
              ? h('label', {
                style: { display: 'inline-flex', gap: 4, alignItems: 'center', cursor: 'pointer' },
                title: '应用开着但没开调试端口时，先关掉这个客户端的实例再带端口重启；只针对本行配置的可执行文件，不碰其它程序',
              },
              h('input', {
                type: 'checkbox',
                checked: !(launch && launch.restart_if_running === false),
                onChange: (event) => patch(id, { launch: { ...launch, restart_if_running: event.target.checked } }),
              }),
              '允许')
              : h('span', { style: { opacity: 0.4 } }, '—')),
        )
      }))
      const table = h('table', { style: styles.table }, head, body)

      // 评分权重：metrics 决胜/平票决胜时按这些权重算总分。
      // 存进 defaults.election.score_weights，同时写技能侧 swarm.config.json；
      // 新项目创建时随 policy 冻结，老项目保持自己的历史权重。
      const weights = (draft.defaults && draft.defaults.election
        && draft.defaults.election.score_weights) || {}
      const weightItems = [
        ['outcomes', '目标 outcomes', '有目标结果描述就给满分'],
        ['acceptance', '验收标准', '有可验证的验收条件就给满分'],
        ['task_count', '任务草案数量', '任务越多分越高（按权重等比）'],
        ['atomic', '任务原子性', '单任务输出≤4、验收≤6、目标≤400 字算原子'],
        ['deps', '无阻塞依赖', '任务间无依赖给满，有依赖给 2/3'],
        ['risks', '风险与对策', '每条风险都有 mitigation 给满'],
        ['rationale', '参选理由', '有 rationale 给满'],
      ]
      const weightTotal = weightItems.reduce((sum, [key]) => sum + (Number(weights[key]) || 0), 0)
      function patchWeight(key, value) {
        setDraft((current) => ({
          ...current,
          defaults: {
            ...(current.defaults || {}),
            election: {
              ...((current.defaults && current.defaults.election) || {}),
              score_weights: {
                ...((current.defaults && current.defaults.election
                  && current.defaults.election.score_weights) || {}),
                [key]: Number(value),
              },
            },
          },
        }))
      }
      const weightCard = h('div', { style: styles.card },
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 } },
          h('div', { style: { fontWeight: 600 } }, '评分权重（metrics 决胜 / 平票决胜）'),
          h('div', { style: { fontSize: 12, opacity: 0.6 } },
            '票数相同（或没人投票）时按总分高者当选。权重即该项满分，0-50；'
            + '保存后写入技能侧 swarm.config.json，新项目创建时冻结进 policy。'
            + '当前满分合计 ' + weightTotal + '（超过 100 的部分不计入总分）。')),
        h('div', {
          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 8 },
        }, weightItems.map(([key, label, hint]) =>
          h('label', {
            key,
            title: hint,
            style: { display: 'flex', flexDirection: 'column', gap: 2, fontSize: 12 },
          },
          h('span', null, label),
          h('input', {
            type: 'number', min: 0, max: 50, step: 1,
            value: weights[key] === undefined ? '' : weights[key],
            style: { ...styles.input, width: 90 },
            onChange: (event) => patchWeight(key, event.target.value),
          })))),
        h('div', { style: { fontSize: 11, opacity: 0.55 } },
          '提示：权重改动只影响之后创建的项目；已封盘的轮次显示当时冻结的权重（面板标注「封盘时冻结」）。'))

      const actions = h('div', { style: styles.row },
        h('button', { style: styles.button, onClick: save }, '保存'),
        h('span', { style: { opacity: 0.7 } }, message))

      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.card }, header, table, actions),
        weightCard)
    }

    /* 任务详情：只读展示 分派（created_by）→ 处理（交付/认领）→ 验证（verified_by）。
     * 数据语义与技能侧 monitor 的 v_tasks_enriched 一致：创建者不等于执行者，
     * 验收者与处理者不同则标「独立验证」。 */
    function TaskDetail({ task, onApproval }) {
      const delivery = task.delivery || null
      const approvalBtn = (label, color, decision) => h('button', {
        onClick: (event) => {
          event.stopPropagation()
          if (onApproval) onApproval(task.task_id, decision)
        },
        style: { padding: '5px 12px', borderRadius: 6, border: `1px solid ${color}`,
          background: 'transparent', color, cursor: 'pointer', fontWeight: 600 },
      }, label)
      const flowBox = (label, value, time, extra) => h('div', {
        style: { flex: '1 1 180px', minWidth: 150, border: '1px solid var(--dsw-alias-border-l1, #ddd)',
          borderRadius: 8, padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: 3 },
      },
      h('div', { style: { fontSize: 11, opacity: 0.6 } }, label),
      h('div', { style: { fontWeight: 600, wordBreak: 'break-all' } }, value),
      time ? h('div', { style: { fontSize: 11, opacity: 0.6 } }, time) : null,
      extra || null)

      const box = (title, content) => content
        ? h('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 } },
          h('div', { style: { fontWeight: 600, fontSize: 12 } }, title), content)
        : null
      const list = (items) => h('ul', { style: { margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 3 } },
        items.map((item, index) => h('li', { key: index }, String(item))))

      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12, padding: '4px 0' } },
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: 2 } },
          h('div', { style: { fontWeight: 600, fontSize: 14, lineHeight: 1.45 } },
            `${task.task_id} · ${task.title || '（无标题）'}`),
          h('div', { style: { fontSize: 12, opacity: 0.6 } },
            `${task.type || '—'} · 优先级 ${task.priority ?? '—'} · 风险 ${task.risk_level || '—'}`
            + `${delivery ? ` · 交付 ${delivery.delivery_id}（${delivery.status || '—'}）` : ''}`)),
        h('div', { style: { display: 'flex', gap: 8, alignItems: 'stretch', flexWrap: 'wrap' } },
          flowBox('分派（创建任务）', person(task.assigned_by, task.assigned_by_client),
            `创建 ${fmtTime(task.created_at)}`),
          h('div', { style: { opacity: 0.35, alignSelf: 'center' } }, '→'),
          flowBox('处理（交付 / 认领）', person(task.processed_by, task.processed_by_client),
            task.claimed_at ? `认领 ${fmtTime(task.claimed_at)}` : '无认领记录'),
          h('div', { style: { opacity: 0.35, alignSelf: 'center' } }, '→'),
          flowBox('验证（验收交付）', person(task.verified_by, task.verified_by_client),
            task.verified_at ? `验收 ${fmtTime(task.verified_at)}` : '未验收',
            task.independent_verify ? h('span', { style: styles.tag('ok') }, '独立验证') : null)),
        task.status === 'needs_approval'
          ? h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' } },
            h('span', { style: { fontSize: 12, opacity: 0.7 } }, '需要你审批（CLI 客户端无弹窗，这里一键决定）：'),
            approvalBtn('✅ 批准', '#1a7f37', 'approve'),
            approvalBtn('⛔ 拒绝', '#b42318', 'reject'))
          : null,
        task.objective ? box('目标', h('div', { style: { lineHeight: 1.55 } }, task.objective)) : null,
        task.acceptance_criteria.length ? box('验收标准', list(task.acceptance_criteria)) : null,
        task.outputs.length ? box('产物路径', list(task.outputs)) : null,
        task.result_summary ? box('结果摘要', h('div', { style: { lineHeight: 1.55 } }, task.result_summary)) : null,
        delivery && delivery.artifacts.length ? box('交付物',
          h('div', { style: { display: 'flex', flexDirection: 'column', gap: 3 } },
            delivery.artifacts.map((artifact, index) => h('div', { key: index, style: { fontSize: 12 } },
              h('code', null, artifact.path || ''),
              artifact.bytes ? h('span', { style: { opacity: 0.55 } }, `  ${artifact.bytes} B`) : null)))) : null,
        delivery && delivery.acceptance.length ? box('验收核对',
          h('div', { style: { display: 'flex', flexDirection: 'column', gap: 3 } },
            delivery.acceptance.map((item, index) => h('div', { key: index, style: { fontSize: 12 } },
              h('span', { style: styles.tag(item.passed === false ? 'bad' : 'ok') },
                item.passed === false ? '未通过' : '通过'),
              ' ', h('span', null, item.criterion || ''))))) : null,
        task.claims.length ? box(`认领历史（${task.claims.length}）`,
          h('div', { style: { display: 'flex', flexDirection: 'column', gap: 3 } },
            task.claims.map((claim) => h('div', { key: claim.claim_seq, style: { fontSize: 12 } },
              `#${claim.claim_seq} ${person(claim.agent_id, claim.client)} · ${fmtTime(claim.claimed_at)} · ${claim.status || ''}`
              + `${claim.release_reason ? ` · ${claim.release_reason}` : ''}`
              + `${claim.takeover_of ? ` · 接管 ${claim.takeover_of}` : ''}`)))) : null,
        task.events.length ? box('任务事件（最近）', h('pre', { style: styles.pre },
          task.events.map((event) => `${fmtTime(event.ts)}  ${event.type}  ${event.client || ''} ${event.agent_id || ''}  ${fmtText(event.summary)}`).join('\n'))) : null,
        delivery && delivery.known_limits.length ? box('已知限制', list(delivery.known_limits)) : null,
        delivery && delivery.follow_ups.length ? box('后续', list(delivery.follow_ups)) : null,
      )
    }

    /* 项目详情：目标原文 + 任务表（分派/处理/验证），点任务行展开完整证据。 */
    function ProjectDetail({ projectId, onBack }) {
      const [data, setData] = useState(null)
      const [error, setError] = useState('')
      const [openTask, setOpenTask] = useState('')
      const load = useCallback(() => {
        setError('')
        call(`/project?project=${encodeURIComponent(projectId)}`)
          .then(setData)
          .catch((problem) => setError(problem.message))
      }, [projectId])
      useEffect(() => { setData(null); load() }, [load])
      const onApproval = (taskId, decision) => {
        call('/act', { method: 'POST', body: JSON.stringify({
          action: 'approval.answer', project: projectId, agent: 'A-console', client: 'dsh',
          task: taskId, payload: { decision, by: 'user:console' },
        }) }).then(() => load()).catch((problem) => setError(problem.message))
      }

      if (error) return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('button', { style: styles.ghost, onClick: onBack }, '← 返回项目列表'),
        h('div', { style: { color: '#b3261e' } }, error))
      if (!data) return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('button', { style: styles.ghost, onClick: onBack }, '← 返回项目列表'),
        h('div', { style: { opacity: 0.6 } }, '加载项目详情…'))

      const project = data.project
      const tasks = data.tasks || []
      const sourceLabel = project.goal_source === 'plugin-input'
        ? '插件输入原文'
        : project.goal_source === 'project-goal' ? 'PROJECT.json goal' : 'PROJECT.json name'
      const metaChip = (label, value) => h('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 2, padding: '6px 10px',
          border: '1px solid var(--dsw-alias-border-l1, #eee)', borderRadius: 6 },
      },
      h('span', { style: { fontSize: 11, opacity: 0.55 } }, label),
      h('span', { style: { fontSize: 12 } }, value || '—'))

      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.row },
          h('button', { style: styles.ghost, onClick: onBack }, '← 返回项目列表'),
          h('code', null, project.project_id),
          h('span', { style: styles.tag(projectTag(project.status)) }, project.status || '?'),
          project.phase ? h('span', { style: { opacity: 0.6 } }, `阶段 ${project.phase}`) : null,
          h('button', { style: { ...styles.ghost, marginLeft: 'auto' }, onClick: load }, '刷新')),
        // 项目详情顶部：竞选过程与结果（原来是一个独立的「竞选」页签）
        h(ElectionBlock, { projectId }),
        h('div', { style: styles.card },
          h('div', { style: { fontWeight: 600 } }, '目标（插件里输入的）'),
          h('div', { style: { whiteSpace: 'pre-wrap', lineHeight: 1.6, fontSize: 14 } }, project.goal || '—'),
          h('div', { style: { fontSize: 12, opacity: 0.6 } },
            `来源：${sourceLabel} · 创建 ${fmtTime(project.created_at)} · 更新 ${fmtTime(project.updated_at)}`),
          h('div', { style: styles.row },
            metaChip('分派 / 创建人', person(project.created_by, null)),
            metaChip('planner', person(project.planner, project.planner_client)),
            metaChip('闭包负责人', project.closure_owner),
            metaChip('首个入场', project.first_entrant))),
        h('div', { style: styles.row },
          h('span', { style: styles.tag('ok') }, `任务 ${project.counts.tasks}`),
          h('span', { style: styles.tag('ok') }, `已完成 ${project.counts.completed}`),
          h('span', { style: styles.tag('warn') }, `未完成 ${project.counts.open}`),
          h('span', { style: styles.tag('ok') }, `已验证 ${project.counts.verified}`)),
        h('div', { style: styles.card },
          h('div', { style: { fontWeight: 600 } }, `任务（${tasks.length}）· 分派 → 处理 → 验证`),
          h('div', { style: { fontSize: 12, opacity: 0.6 } }, '点击任务行展开：目标、验收标准、交付物、认领历史与事件。'),
          tasks.length ? h('table', { style: styles.table },
            h('thead', null, h('tr', null,
              ['任务（标题）', '状态', '分派（创建）', '处理（交付）', '验证（验收）', '更新'].map((label) =>
                h('th', { key: label, style: styles.th }, label)))),
            h('tbody', null, tasks.map((task) => h(React.Fragment, { key: task.task_id },
              h('tr', {
                style: { cursor: 'pointer' },
                title: '点击展开任务详情',
                onClick: () => setOpenTask(openTask === task.task_id ? '' : task.task_id),
              },
              h('td', { style: styles.td },
                h('div', { style: { fontWeight: 600, lineHeight: 1.45, maxWidth: 460 } },
                  `${openTask === task.task_id ? '▾ ' : '▸ '}${task.title || '（无标题）'}`),
                h('div', { style: { fontSize: 11, opacity: 0.55 } }, task.task_id)),
              h('td', { style: styles.td },
                h('span', { style: styles.tag(taskTag(task.status)) }, task.status || '?')),
              h('td', { style: styles.td }, person(task.assigned_by, task.assigned_by_client)),
              h('td', { style: styles.td }, person(task.processed_by, task.processed_by_client)),
              h('td', { style: styles.td },
                person(task.verified_by, task.verified_by_client),
                task.independent_verify
                  ? h('span', { style: { ...styles.tag('ok'), marginLeft: 6 } }, '独立')
                  : null),
              h('td', { style: { ...styles.td, fontSize: 12, opacity: 0.7, whiteSpace: 'nowrap' } }, fmtTime(task.updated_at))),
              openTask === task.task_id
                ? h('tr', { key: `${task.task_id}-detail` },
                  h('td', { colSpan: 6, style: { ...styles.td, background: 'var(--dsw-alias-bg-layer-2, #fafafa)' } },
                    h(TaskDetail, { task, onApproval })))
                : null)))) : h('div', { style: { opacity: 0.6 } }, '该项目还没有任务文件。')),
        h('div', { style: styles.card },
          h('div', { style: { fontWeight: 600 } }, `参与者（${(data.agents || []).length}）`),
          h(Table, {
            columns: [['agent_id', 'Agent'], ['client', '客户端'], ['role', '角色'], ['status', '状态'],
              ['joined_at', '入场'], ['last_seen', '最近活动']],
            rows: (data.agents || []).map((agent) => ({
              ...agent,
              role: agent.role || '—',
              joined_at: fmtTime(agent.joined_at),
              last_seen: fmtTime(agent.last_seen),
            })),
            empty: '没有 agent 文件',
          })),
        (data.project_events || []).length ? h('div', { style: styles.card },
          h('strong', null, '项目事件（最近）'),
          h('pre', { style: styles.pre },
            data.project_events.map((event) =>
              `${fmtTime(event.ts)}  ${event.type}  ${event.client || ''} ${event.agent_id || ''}  ${fmtText(event.summary)}`).join('\n'))) : null,
      )
    }

    function ListsTab() {
      const [data, setData] = useState(null)
      const [error, setError] = useState('')
      const [selected, setSelected] = useState(null)
      const load = useCallback(() => {
        setError('')
        call('/overview').then(setData).catch((problem) => setError(problem.message))
      }, [])
      useEffect(() => { load() }, [load])

      if (selected) {
        return h(ProjectDetail, {
          projectId: selected,
          onBack: () => { setSelected(null); load() },
        })
      }
      if (error) return h('div', { style: { color: '#b3261e' } }, error)
      if (!data) return h('div', null, '加载中…')
      // 倒序：最近更新的项目排最前（后端也排，这里兜底老版本 host）
      const sortedProjects = [...(data.projects || [])].sort((a, b) => {
        const ta = Date.parse(a.updated_at || a.created_at || '') || 0
        const tb = Date.parse(b.updated_at || b.created_at || '') || 0
        if (tb !== ta) return tb - ta
        return String(a.project_id).localeCompare(String(b.project_id))
      })
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.card },
          h('div', { style: { fontWeight: 600 } }, `项目（${(data.projects || []).length}）· 点击项目查看任务详情`),
          h('div', { style: { fontSize: 12, opacity: 0.6 } },
            '「目标」列是插件输入框里分发的目标原文；进入项目后按 分派 → 处理 → 验证 展示每个任务。'),
          h(Table, {
            onRowClick: (row) => setSelected(row.project_id),
            columns: [
              ['project_id', '项目'],
              // 用户要的：一眼看到这个蜂群对应的项目目录（悬停看完整路径）
              ['workdir_base', '项目目录', (row) => (row.workdir_base
                ? h('span', { title: row.workdir || '', style: { fontFamily: 'monospace' } }, row.workdir_base)
                : h('span', { style: { opacity: 0.45 } }, '—'))],
              // 用户要的那一列：插件里输入的目标，原文完整显示（自动换行），悬停可看全文。
              ['goal', '目标（插件输入）', (row) => h('span', {
                title: row.goal || '',
                style: { display: 'block', maxWidth: 460, whiteSpace: 'normal', lineHeight: 1.45 },
              }, row.goal || '—')],
              ['status', '状态', (row) => h('span', { style: styles.tag(projectTag(row.status)) }, row.status || '—')],
              ['phase', '阶段'],
              ['planner', 'planner', (row) => row.planner || '—'],
              ['open_tasks', '未完成'],
              ['open_claims', '认领中'],
              ['updated_at', '更新', (row) => fmtTime(row.updated_at)],
            ],
            rows: sortedProjects,
          })),
        h('div', { style: styles.card },
          h('div', { style: { fontWeight: 600 } }, '客户端（启用 = 自动分发）'),
          h(Table, {
            columns: [['name', '客户端'], ['method', '方法'], ['port', '端口']],
            rows: data.clients || [],
          })),
      )
    }

    function HealthTab() {
      const [data, setData] = useState(null)
      const [checks, setChecks] = useState(null)
      const [error, setError] = useState('')
      const [busy, setBusy] = useState(false)
      // 首屏：探测（cli_check=0，~1s）+ 上次落盘的自检证据（/cli/checks，~3ms）。
      // 绝不在这里跑真自检——那要 30~40s。
      async function load() {
        setBusy(true); setError('')
        try {
          const [probe, evidence] = await Promise.all([
            call('/clients?cli_check=0'),
            call('/cli/checks').catch(() => ({ checks: {} })),
          ])
          setData(probe)
          setChecks(evidence)
        } catch (problem) { setError(problem.message) } finally { setBusy(false) }
      }
      // 「跑自检」：真跑（强制刷新），完成后取回证据。
      async function runChecks() {
        setBusy(true); setError('')
        try {
          await call('/cli/check')
          setChecks(await call('/cli/checks').catch(() => ({ checks: {} })))
        } catch (problem) { setError(problem.message) } finally { setBusy(false) }
      }
      useEffect(() => { load() }, [])
      if (error) return h('div', { style: { color: '#b3261e' } }, error)
      if (!data) return h('div', null, busy ? '检测中…' : '加载中…')
      // 有效可注入 = 宿主判定可注入 且（非 CLI 或自检未过期）。
      // 表头必须用同一口径，否则会出现「5/10 可注入」但表格里 4 个是「需重测」。
      const staleOf = (clientId) => {
        const entry = checks && checks.checks ? checks.checks[clientId] : null
        if (!entry || !entry.checked_at) return false
        const age = Date.now() - Date.parse(entry.checked_at)
        return Number.isFinite(age) && age > CLI_CHECK_TTL_MS
      }
      const injectableNow = (client) =>
        client.method === 'cli' && staleOf(client.id) ? false : Boolean(client.injectable)
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.card },
        h('div', { style: styles.row },
          h('strong', null, `环境健康（${data.clients.filter(injectableNow).length}/${data.clients.length} 可注入）`),
          h('button', { style: styles.ghost, onClick: load, disabled: busy }, busy ? '检测中…' : '重新检测')),
        h('div', { style: { opacity: 0.65, fontSize: 12 } },
          'CLI 客户端必须通过「--version 真跑」自检才允许分发；未通过/过期会被分发闸门拦截。'),
        h('div', { style: styles.row },
          h('button', { style: styles.ghost, onClick: runChecks, disabled: busy },
            busy ? '自检中…' : '跑 CLI 自检（--version + 真跑）'),
          h('span', { style: { fontSize: 12, opacity: 0.6 } },
            checks && checks.updated_at
              ? ('上次自检: ' + fmtTime(checks.updated_at))
              : '还没有自检记录')),
        h(Table, {
          columns: [['name', '客户端'], ['method', '方法'], ['installed', '已安装'],
            ['port_open', '端口'], ['cli_version', '自检版本'], ['injectable', '可注入'], ['reason', '原因']],
          rows: data.clients.map((client) => ({
            ...client,
            installed: client.installed ? '是' : '否',
            port_open: client.port ? (client.port_open ? '通' : '未开') : '—',
            injectable: (() => {
              // 自检超过 TTL（1h）时，面板不能继续显示「可注入」：实测两天前的
              // 自检记录仍显示「是」，而健康页只显示时刻（22:42:48）看不出已过期。
              const entry = checks && checks.checks ? checks.checks[client.id] : null
              const age = entry && entry.checked_at ? Date.now() - Date.parse(entry.checked_at) : Infinity
              if (client.method === 'cli' && entry && age > CLI_CHECK_TTL_MS) return '需重测'
              return client.injectable ? '是' : '否'
            })(),
            reason: client.reason || (client.surface ? 'surface ok' : ''),
          cli_version: (() => {
            const entry = checks && checks.checks ? checks.checks[client.id] : null
            if (!entry) return client.method === 'cli' ? '未自检' : '—'
            const stages = entry.stages || {}
            const smoke = stages.smoke || entry.smoke || null
            const version = stages.version || entry.version || null
            const when = entry.checked_at ? fmtClock(entry.checked_at) : ''
            // 时间要带日期：两天前的自检只显示「22:42:48」看起来像今天/未来。
            const stale = entry.checked_at
              ? Date.now() - Date.parse(entry.checked_at) > CLI_CHECK_TTL_MS : false
            const whenLabel = entry.checked_at
              ? (new Date(entry.checked_at).toDateString() === new Date().toDateString()
                ? when : fmtDayClock(entry.checked_at))
              : ''
            const staleSuffix = stale ? '（已过期，分发前会重测）' : ''
            // 版本号必须来自 `--version` 的输出；smoke 的 output 是哨兵文本
            // （AGENT_SWARM_CLI_OK），以前优先取 smoke → 面板显示「vAGENT_SWARM_CLI_OK」。
            const rawVersion = String((version && version.output) || '').split('\n')[0].trim()
            const shownVersion = rawVersion
              // 有的 CLI 自己就带版本前缀（opencode v2.2.5 / claude 2.1.316），别拼成 vopencode。
              ? (/(^|\s)v?\d+\.\d+/i.test(rawVersion) && /\bv\d/i.test(rawVersion)
                ? rawVersion
                : (/\d+\.\d+/.test(rawVersion) ? 'v' + rawVersion : rawVersion))
              : ''
            if (smoke && smoke.ok) {
              return (shownVersion ? shownVersion + ' · ' : '') + '真跑通过 ' + whenLabel + staleSuffix
            }
            if (version && version.ok) {
              return (shownVersion ? shownVersion + ' · ' : '') + '版本通过（未真跑） ' + whenLabel + staleSuffix
            }
            const why = (smoke && (smoke.reason || smoke.exit_code))
              || (version && (version.reason || version.exit_code))
              || (client.installed ? '未通过' : '未安装')
            // 未安装的 CLI 直接说「未安装」，别把 SPAWN_ERROR 这种内部码甩给用户。
            return '自检失败: ' + (client.installed ? why : '未安装') + ' ' + whenLabel
          })(),
          })),
        })),
        h(OpenVikingHealth))
    }

    function OpenVikingHealth() {
      const [data, setData] = useState(null)
      const [error, setError] = useState('')
      const [busy, setBusy] = useState(false)
      const [setupMsg, setSetupMsg] = useState('')
      async function load() {
        setBusy(true); setError('')
        try { setData(await call('/openviking/health')) }
        catch (problem) { setError(problem.message) } finally { setBusy(false) }
      }
      async function setup() {
        setBusy(true); setSetupMsg(''); setError('')
        try {
          const r = await call('/openviking/setup', { method: 'POST', body: JSON.stringify({}) })
          setSetupMsg('已配置：' + (r.results || []).map((x) => `${x.client}=${x.action}`).join('，'))
          await load()
        } catch (problem) { setError(problem.message) } finally { setBusy(false) }
      }
      useEffect(() => { load() }, [])
      if (error) return h('div', { style: { ...styles.card, color: '#b3261e' } }, 'OpenViking: ' + error)
      if (!data) return h('div', { style: styles.card }, busy ? 'OpenViking 检测中…' : 'OpenViking 加载中…')
      const s = data.summary || {}
      const shared = data.shared || {}
      const statusLabel = { local: '本地共享', missing: '未配置' }
      const statusColor = { local: '#1a7f37', missing: '#6b7280' }
      return h('div', { style: styles.card },
        h('div', { style: styles.row },
          h('strong', null, `共享 OpenViking（${s.clients_local || 0}/${s.clients_total || 0} 客户端接本地）`),
          h('button', { style: styles.ghost, onClick: load, disabled: busy }, '重新检测')),
        h('div', { style: { fontSize: 12, opacity: 0.7 } },
          `本地服务 ${shared.url || ''} · ${shared.ok ? '健康' : '不可达'} · 认证 ${shared.auth_mode || 'dev'} · 共享根 ${shared.shared_root || ''}（${shared.project_dirs || 0} 个项目目录）`),
        !shared.ok ? h('div', { style: { color: '#b3261e', fontSize: 12 } }, shared.error || '本地 OV 不可达') : null,
        s.cloud_warning ? h('div', { style: { color: '#b3261e', fontSize: 12 } },
          '⚠ 检测到残留云端 controlplane：蜂群只用本地共享 OV，请移除云端接入（点下方一键配置统一接本地）。') : null,
        h('div', { style: { fontSize: 12, opacity: 0.6 } },
          '插件启动/分发时已自动把各客户端接到同一个本地 OV（同 URL+同租户），无需手动配置；经验写到 viking://resources/agent-swarm/ 即跨客户端共享。'),
        h(Table, {
          columns: [['client', '客户端'], ['status', 'OV 接入'], ['mode', '方式'], ['url', 'URL'], ['detail', '说明']],
          rows: (data.clients || []).map((c) => ({
            client: c.client,
            status: h('span', { style: { color: statusColor[c.status] || '#6b7280', fontWeight: 600 } }, statusLabel[c.status] || c.status),
            mode: c.mode || '—',
            url: c.url || '—',
            detail: c.detail || '',
          })),
        }),
        h('div', { style: styles.row },
          h('button', { style: styles.ghost, onClick: setup, disabled: busy },
            busy ? '同步中…' : '重新同步本地共享 OV'),
          setupMsg ? h('span', { style: { fontSize: 12, color: '#1a7f37' } }, setupMsg) : null))
    }

    function LogsTab() {
      const [data, setData] = useState(null)
      const [client, setClient] = useState('')
      const [error, setError] = useState('')
      async function load() {
        try { setData(await call(`/logs?limit=200${client ? `&client=${client}` : ''}`)) }
        catch (problem) { setError(problem.message) }
      }
      useEffect(() => { load() }, [client])
      if (error) return h('div', { style: { color: '#b3261e' } }, error)
      if (!data) return h('div', null, '加载中…')
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.row },
          h('input', { value: client, placeholder: '按客户端过滤（zcode / pi …）', style: styles.input,
            onChange: (event) => setClient(event.target.value) }),
          h('button', { style: styles.ghost, onClick: load }, '刷新')),
        h('div', { style: styles.card },
          h('strong', null, '分发步骤（插件侧）'),
          h('div', { style: styles.pre }, (data.steps || []).map((step) =>
            `${fmtTime(step.ts)} ${step.client_id || ''} ${step.step} ${step.status || ''} ${step.code || ''}`).join('\n') || '（无）')),
        h('div', { style: styles.card },
          h('strong', null, '项目事件（共识层）'),
          h('div', { style: styles.pre }, (data.events || []).map((event) =>
            `${fmtTime(event.ts)} ${event.client || ''} ${event.type} ${event.task_id || ''} ${fmtText(event.summary)}`).join('\n') || '（无）')),
      )
    }

    /**
     * 单个参选方案的全文视图：目标细化 / 交付物 / 验收 / 约束 / 风险 / 任务草案 / 理由 / 假设 / 非目标。
     * 方案内容全部由各客户端智能体撰写，这里只做展示。
     */
    function PlatformDetail({ platform }) {
      const gr = platform.goal_refinement || {}
      const section = (title, items, render) => {
        const list = Array.isArray(items) ? items : []
        if (!list.length) return null
        return h('div', null,
          h('div', { style: { fontWeight: 600, fontSize: 12, margin: '6px 0 3px' } }, title + '（' + list.length + '）'),
          h('ul', { style: { margin: 0, paddingLeft: 18 } },
            list.map((item, i) => h('li', { key: i, style: { fontSize: 12, lineHeight: 1.6 } },
              render ? render(item, i) : String(item)))))
      }
      const taskRow = (task) => h('li', { key: task.draft_id || task.title, style: { fontSize: 12, lineHeight: 1.6 } },
        h('strong', null, (task.draft_id || '?') + ' ' + (task.title || '')),
        task.objective ? h('div', { style: { opacity: 0.8 } }, task.objective) : null,
        h('div', { style: { opacity: 0.6, fontSize: 11 } },
          '产出: ' + ((task.outputs || []).join(', ') || '—')
          + ' · 验收: ' + ((task.acceptance_criteria || []).length) + ' 条'
          + (task.estimated_cost ? ' · 预估 ' + task.estimated_cost : '')
          + (task.risk_level ? ' · 风险 ' + task.risk_level : '')))
      return h('div', {
        style: { borderTop: '1px solid var(--dsw-alias-border-l1, #eee)', padding: '8px 4px 4px',
          display: 'flex', flexDirection: 'column', gap: 4 },
      },
      h('div', { style: styles.row },
        h('strong', null, '竞选方案全文'),
        h('span', { style: { fontSize: 11, opacity: 0.55 } },
          '作者 ' + (platform.author_client || '?') + ' / ' + (platform.author_agent || '?')
          + ' · v' + (platform.version || '?') + ' · 更新 ' + fmtTime(platform.updated_at))),
      (gr.rationale || platform.rationale)
        ? h('div', { style: { fontSize: 12, lineHeight: 1.7, padding: '6px 8px',
          background: 'var(--dsw-alias-bg-layer-2, #f7f8fa)', borderRadius: 6 } },
          h('strong', null, '参选理由：'), gr.rationale || platform.rationale)
        : null,
      section('目标 outcomes', gr.outcomes),
      section('交付物 deliverables', gr.deliverables),
      section('验收标准 acceptance_criteria', gr.acceptance_criteria),
      section('约束 constraints', gr.constraints),
      section('风险与对策 risks', gr.risks || [], (r) => String((r && r.risk) || '') + (r && r.mitigation ? ' → 对策: ' + r.mitigation : '')),
      section('假设 assumptions', platform.assumptions),
      section('非目标 non_goals', platform.non_goals),
      (platform.tasks || []).length ? h('div', null,
        h('div', { style: { fontWeight: 600, fontSize: 12, margin: '6px 0 3px' } },
          '任务草案 tasks（' + platform.tasks.length + '）'),
        h('ul', { style: { margin: 0, paddingLeft: 18 } }, platform.tasks.map(taskRow))) : null,
      section('能力 capabilities', platform.capabilities))
    }

    /**
     * 竞选过程 + 结果（挂在项目详情顶部）。
     * 数据全量来自技能侧落盘的 election.json / result.json / platforms / ballots / events（只读）。
     */
    function ElectionBlock({ projectId }) {
      const [rounds, setRounds] = useState(null)
      const [expanded, setExpanded] = useState('')
      const [error, setError] = useState('')
      const load = useCallback(() => {
        setError('')
        call('/elections?project=' + encodeURIComponent(projectId || ''))
          .then((data) => setRounds(data.rounds || []))
          .catch((problem) => setError(problem.message))
      }, [projectId])
      useEffect(() => { setRounds(null); load() }, [load])

      if (!projectId) return null
      if (error) {
        return h('div', { style: styles.card },
          h('div', { style: styles.row },
            h('strong', null, '竞选'),
            h('span', { style: { color: '#b3261e', fontSize: 12 } }, error),
            h('button', { style: { ...styles.ghost, marginLeft: 'auto' }, onClick: load }, '重试')))
      }
      if (!rounds) {
        return h('div', { style: styles.card },
          h('strong', null, '竞选'),
          h('span', { style: { opacity: 0.6 } }, '加载中…'))
      }
      if (!rounds.length) {
        return h('div', { style: styles.card },
          h('strong', null, '竞选'),
          h('span', { style: { opacity: 0.6, fontSize: 12 } }, '该项目没有竞选记录（老版本技能未开启竞选，或尚未进入选举阶段）。'))
      }

      const sorted = rounds.slice().sort((a, b) => Number(b.round) - Number(a.round))
      const latest = sorted[0]
      const outcome = latest && latest.result

      // 当选方式必须说实话：只有一个参选人时不是「胜出」，是压根没竞选。
      const resultLabel = (result) => {
        const who = result.winner_client || '?'
        const method = String(result.method || '?')
        if (method === 'single_client') return '未竞选 · 唯一参选 ' + who
        if (method === 'quorum_short') return '未竞选 · 人数不足 ' + who
        if (method === 'fallback') return '无候选 · 兜底 ' + who
        return '胜出: ' + who + '（' + method + '）'
      }
      const quorumText = (election) => {
        const expected = (election && election.expected_clients) || []
        const quorum = election && election.quorum
        if (!quorum || !expected.length) return ''
        return ' · 法定人数 ' + quorum + '/' + expected.length + '（应到 ' + expected.join(',') + '）'
      }
      // 竞选阶段要能一眼看出「还在等人」和「人不够已终止」。
      const phaseLabel = (value) => {
        const labels = {
          campaign: '竞选（等参选者）', vote: '投票', sealed: '已封盘',
          integrating: '整合方案', execution: '执行中',
          aborted: '已终止（人数不足）', off: '未启用',
        }
        return labels[value] || value || '?'
      }

      // —— 单轮卡片：把 children 分步构建，避免深层嵌套括号错位 ——
      const renderRound = (round) => {
        const kids = []

        // 头部行
        kids.push(h('div', { style: styles.row },
          h('strong', null, '第 ' + round.round + ' 轮'),
          h('span', { style: styles.tag(stateColor(round.election && round.election.phase === 'execution' ? 'ok' : 'warn')) },
            phaseLabel(round.election && round.election.phase)),
          round.result ? h('span', { style: styles.tag(stateColor('ok')) },
            resultLabel(round.result)) : null,
          h('span', { style: { opacity: 0.6, fontSize: 12 } },
            '发起 ' + ((round.election && round.election.opened_by) || '?')
            + ' @ ' + fmtTime(round.election && round.election.opened_at))))

        // 窗口
        kids.push(h('div', { style: { fontSize: 12, opacity: 0.6 } },
          '窗口：竞选至 ' + fmtTime(round.election && round.election.campaign_deadline)
          + ' / 投票至 ' + fmtTime(round.election && round.election.vote_deadline)
          + quorumText(round.election)))

        // 参选者名单：应到 ∪ 到场 ∪ 已提交，一个不漏。
        // 以前只列「交了 platform 的人」→ 单参选轮次看着像没人参选，用户没法判断
        // 是没人来还是没人交。现在每个人一行，交了方案的可点开全文。
        const platforms = round.platforms || []
        // 索引键必须和 participants 同样归一（claude_code → claude-code）：
        // 否则 claude-code 那行显示「已提交方案」却取不到 platform，右侧变成入群时间、也点不开。
        const normClient = (value) => String(value || '').trim().toLowerCase().replaceAll('_', '-')
        const platformByClient = {}
        for (const pf of platforms) {
          const who = normClient(pf.author_client || pf.platform_id)
          if (who) platformByClient[who] = pf
        }
        const participants = round.participants && round.participants.length
          ? round.participants
          : // host 没给新字段时退回旧的「只列 platform」，保证老版本照常能看
            platforms.map((pf) => ({
              client: normClient(pf.author_client || pf.platform_id) || '?', expected: false,
              joined: true, joined_at: null, agents: [pf.author_agent].filter(Boolean),
              submitted: true, platform_id: pf.platform_id || null, winner: false,
            }))

        const submittedCount = participants.filter((item) => item.submitted).length
        const joinedCount = participants.filter((item) => item.joined).length
        const expectedCount = participants.filter((item) => item.expected).length

        if (!participants.length) {
          kids.push(h('div', { style: { fontSize: 12, opacity: 0.6, padding: '4px 0' } },
            '本轮无人到场（没有客户端在竞选窗口内入群）'))
        } else {
          kids.push(h('div', { style: { fontSize: 12, opacity: 0.6 } },
            '参选者 ' + submittedCount + ' · 到场 ' + joinedCount
            + (expectedCount ? ' · 应到 ' + expectedCount : '')
            + '（点参选者查看方案全文）'))

          const cards = []
          for (const item of participants) {
            const who = item.client || '?'
            const pf = platformByClient[who] || null
            const openId = 'platform:' + round.round + ':' + (item.platform_id || who)
            const open = Boolean(pf) && expanded === openId
            const gr = (pf && pf.goal_refinement) || {}
            // 状态标签：已提交方案 / 到场但没交 / 压根没到场
            const stateTag = item.submitted
              ? h('span', { style: styles.tag(stateColor('ok')) }, '已提交方案')
              : item.joined
                ? h('span', { style: styles.tag(stateColor('warn')) }, '到场未提交')
                : h('span', { style: styles.tag(stateColor('bad')) }, '未到场')
            const winnerTag = item.winner
              ? h('span', { style: styles.tag(stateColor('ok')) }, '当选 planner')
              : null
            const rightText = pf
              ? '任务草案 ' + ((pf.tasks || []).length || pf.tasks_count || 0)
                + ' · 目标 ' + (gr.outcomes || []).length
                // 字数据主：正文实际字数（含目标/验收/任务草案），老数据回退 rationale
                + ' · 方案 ' + (Number.isFinite(pf.content_chars)
                  ? pf.content_chars : String(pf.rationale || '').length) + ' 字'
              : item.joined
                ? '入群 ' + fmtTime(item.joined_at)
                : '未在竞选窗口内入群'
            cards.push(h('div', {
              key: openId,
              style: { border: '1px solid var(--dsw-alias-border-l1, #eee)', borderRadius: 8,
                opacity: pf ? 1 : 0.75 },
            },
            h('div', {
              style: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px',
                cursor: pf ? 'pointer' : 'default' },
              title: pf ? '点击查看该客户端智能体撰写的竞选方案全文' : '这个客户端没有提交参选方案',
              onClick: pf ? () => setExpanded((current) => (current === openId ? '' : openId)) : undefined,
            },
              h('span', { style: { fontSize: 11, opacity: 0.6, width: 10, flex: '0 0 auto' } },
                pf ? (open ? '▾' : '▸') : '·'),
              h('strong', { style: { fontSize: 13 } }, who),
              (item.agents || []).length
                ? h('span', { style: { fontSize: 11, opacity: 0.6 } }, (item.agents || []).join(','))
                : null,
              stateTag,
              winnerTag,
              h('span', { style: { marginLeft: 'auto', fontSize: 11, opacity: 0.6 } }, rightText)),
            open ? h(PlatformDetail, { platform: pf }) : null))
          }
          kids.push(h('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 } }, cards))
        }

        // 选票
        kids.push(h(Table, {
          columns: [['voter_client', '投票客户端'], ['voted_for', '投给'],
            ['reason', '理由'], ['voted_at', '时间', (row) => fmtTime(row.voted_at)]],
          rows: round.ballots || [],
          empty: '本轮无选票（未进入投票环节，见当选方式）',
        }))

        // 计票 + digest
        if (round.result) {
          kids.push(h('div', { style: styles.row },
            h('span', { style: { opacity: 0.6, fontSize: 12 } }, '计票 tally:'),
            h('code', { style: { fontSize: 12 } }, JSON.stringify(round.result.tally || {})),
            h('span', { style: { opacity: 0.5, fontSize: 11 }, title: '防篡改摘要（sha256，可复算）' },
              'digest: ' + String((round.election && round.election.result_digest) || (round.result.result_digest || '')).slice(7, 19)
              + ' / platforms: ' + String(round.result.platforms_digest || '').slice(7, 19)
              + ' / ballots: ' + String(round.result.ballots_digest || '').slice(7, 19))))
        }

        // 评分明细：metrics 决胜/平票决胜必须能解释「凭什么是它」。
        // 优先用封盘时冻结在 result.scores 的分数（就是真正参与决胜的那份）；
        // 老轮次没有冻结字段时，用 host 按同一规则实时复算的 platform.score_detail。
        if (round.result) {
          const scoreList = []
          let frozen = false
          if (round.result.scores && typeof round.result.scores === 'object'
              && Object.keys(round.result.scores).length) {
            frozen = true
            for (const [client, detail] of Object.entries(round.result.scores)) {
              scoreList.push({ client, detail: detail || {} })
            }
          } else {
            for (const pf of (round.platforms || [])) {
              if (!pf || !pf.score_detail) continue
              scoreList.push({
                client: normClient(pf.author_client || pf.platform_id),
                detail: pf.score_detail,
              })
            }
          }
          scoreList.sort((a, b) => (b.detail.total || 0) - (a.detail.total || 0))
          if (scoreList.length) {
            const partKeys = (scoreList[0].detail.parts || []).map((part) => part.key)
            const fmtPart = (detail, key) => {
              const part = (detail.parts || []).find((item) => item.key === key)
              return part ? String(Math.round(part.points * 10) / 10) : '—'
            }
            const method = String(round.result.method || '')
            const scoreTitle = method === 'metrics'
              ? '评分明细（metrics 决胜：总分高者当选）'
              : method === 'plurality'
                ? '参考评分（plurality 按票数决胜；票数相同才看总分）'
                : '参考评分（本轮未用评分决胜，仅供对比）'
            kids.push(h('details', { style: { marginTop: 2 } },
              h('summary', { style: { fontSize: 12, fontWeight: 600, cursor: 'pointer' } },
                scoreTitle),
              h(Table, {
                columns: [
                  ['client', '参选者'],
                  ['total', '总分'],
                  ...(scoreList[0].detail.parts || []).map((part) => [part.key, part.label, (row) =>
                    fmtPart(row.detail, part.key) + ' / ' + part.max]),
                ],
                rows: scoreList.map((row) => ({
                  ...row,
                  client: row.client + (String(round.result.winner_client || '') === normClient(row.client) ? ' ★' : ''),
                  total: String(Math.round((row.detail.total || 0) * 10) / 10),
                  _facts: row.detail.facts || {},
                })),
              }),
              h('div', { style: { fontSize: 11, opacity: 0.6, marginTop: 4 } },
                (frozen ? '分数来源：封盘时冻结在 result.json（真正参与决胜的那份）'
                  : '分数来源：按当前 platform 实时复算（该轮封盘时尚未记录分数）')
                + ' · 分项求和 = 总分，可复算；★ = 本轮当选'),
              h('div', { style: { fontSize: 11, opacity: 0.55 } },
                scoreList.map((row) => {
                  const facts = row.detail.facts || {}
                  return normClient(row.client) + '：任务 ' + (facts.tasks || 0)
                    + '（原子 ' + (facts.atomic_tasks || 0) + '）· 依赖 ' + (facts.dependencies || 0)
                    + ' · 目标 ' + (facts.outcomes || 0) + ' · 验收 ' + (facts.acceptance || 0)
                    + ' · 风险 ' + (facts.risks || 0)
                }).join(' ｜ '))))
          }
        }

        // 事件轨迹
        if (round.events && round.events.length) {
          kids.push(h('div', null,
            h('div', { style: { fontWeight: 600, fontSize: 12 } }, '竞选事件轨迹'),
            h('pre', { style: styles.pre },
              round.events.map((event) => fmtTime(event.ts) + '  ' + event.type + '  ' + (event.agent_id || '')
                + '  ' + fmtText(event.summary)).join('\n'))))
        }

        return h('div', {
          key: round.round,
          style: { border: '1px solid var(--dsw-alias-border-l1, #eee)', borderRadius: 8, padding: 10,
            display: 'flex', flexDirection: 'column', gap: 8 },
        }, kids)
      }

      const roundCards = sorted.map(renderRound)

      return h('div', { style: styles.card },
        h('div', { style: styles.row },
          h('strong', null, '竞选'),
          h('span', { style: { opacity: 0.6, fontSize: 12 } }, rounds.length + ' 轮'),
          outcome
            ? h('span', { style: styles.tag(stateColor('ok')) },
              '第 ' + latest.round + ' 轮 · ' + resultLabel(outcome))
            : (latest.election && latest.election.phase) === 'aborted'
              ? h('span', { style: styles.tag(stateColor('bad')) },
                '第 ' + latest.round + ' 轮 · 已终止（人数不足）')
              : h('span', { style: styles.tag(stateColor('warn')) },
                '第 ' + latest.round + ' 轮进行中'),
          h('button', { style: { ...styles.ghost, marginLeft: 'auto' }, onClick: load }, '刷新')),
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: 10 } }, roundCards))
    }

    function EvolutionTab() {
      const [report, setReport] = useState(null)
      const [gate, setGate] = useState(null)
      const [distribute, setDistribute] = useState(null)
      const [error, setError] = useState('')
      const [busy, setBusy] = useState('')
      async function run(name, fn) {
        setBusy(name); setError('')
        try { await fn() } catch (problem) { setError(problem.message) } finally { setBusy('') }
      }
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', { style: styles.row },
          h('button', { style: styles.button, disabled: !!busy,
            onClick: () => run('collect', async () => setReport(await call('/evolution/collect?days=7'))) },
            busy === 'collect' ? '分析中…' : '分析最近 7 天'),
          h('button', { style: styles.ghost, disabled: !!busy,
            onClick: () => run('gate', async () => setGate(await call('/evolution/gate'))) },
            busy === 'gate' ? '跑门禁…' : '跑门禁（doctor + 全量测试）'),
          h('button', { style: styles.ghost, disabled: !!busy,
            onClick: () => run('dist', async () => setDistribute(await call('/evolution/distribute',
              { method: 'POST', body: JSON.stringify({ mode: 'dry-run' }) }))) },
            busy === 'dist' ? '检查中…' : '分发预检'),
          h('span', { style: { opacity: 0.6 } }, '默认只提案，不改代码、不写客户端目录。')),
        error ? h('div', { style: { color: '#b3261e' } }, error) : null,
        report ? h('div', { style: styles.card },
          h('strong', null, `发现 ${report.findings.length} 类信号（${report.evolution_id}）`),
          h(Table, {
            columns: [['detector', '检测器'], ['count', '次数'], ['clients', '客户端'], ['hint', '建议']],
            rows: report.findings.map((finding) => ({ ...finding,
              // 归一 client 名并**去重**：claude_code / claude-code 归一后是同一个，
              // 直接 join 会出现「opencode, pi, claude-code, claude-code」这种重复。
              clients: Array.from(new Set((finding.clients || [])
                .map((item) => String(item || '').toLowerCase().replaceAll('_', '-'))
                .filter(Boolean))).join(', ') })),
          })) : null,
        gate ? h('div', { style: styles.card },
          h('strong', null, `门禁：${gate.ok ? '全部通过' : '有失败项'}`),
          h(Table, { columns: [['name', '检查'], ['ok', '结果'], ['exit_code', '退出码']],
            rows: gate.checks.map((check) => ({ ...check, ok: check.ok ? '通过' : '失败' })) })) : null,
        distribute ? h('div', { style: styles.card },
          h('strong', null, `分发预检（${distribute.mode}）`),
          h(Table, { columns: [['target', '目录'], ['action', '动作'], ['reason', '原因'], ['version', '版本']],
            rows: distribute.results })) : null,
      )
    }

        function SwarmIcon({ size = 16 }) {
          // 与包根 icon.svg 同款：36×36 透明底、不画底板（DSH 自己画方块）、单色系 restrained 渐变。
          const id = React.useId ? React.useId().replace(/[:]/g, '') : 'asc'
          return h('svg', {
            width: size, height: size, viewBox: '0 0 36 36', 'aria-hidden': true, fill: 'none',
            style: { display: 'block', flex: '0 0 auto' },
          },
          h('defs', null,
            h('linearGradient', { id: `ascHub-${id}`, x1: '12', y1: '11', x2: '24', y2: '25',
              gradientUnits: 'userSpaceOnUse' },
              h('stop', { stopColor: '#69B9FF' }),
              h('stop', { offset: '1', stopColor: '#324DE2' })),
            h('linearGradient', { id: `ascNode-${id}`, x1: '18', y1: '4', x2: '18', y2: '9',
              gradientUnits: 'userSpaceOnUse' },
              h('stop', { stopColor: '#45E7A4' }),
              h('stop', { offset: '1', stopColor: '#05909D' }))),
          // 分发连线
          h('g', { stroke: '#69B9FF', strokeOpacity: 0.55, strokeWidth: 1.4, strokeLinecap: 'round' },
            h('path', { d: 'M18 12.4 V 10.6' }),
            h('path', { d: 'M13.9 20.6 L 8.4 24.2' }),
            h('path', { d: 'M22.1 20.6 L 27.6 24.2' })),
          // 中枢六边形（蜂巢单元）
          h('path', {
            d: 'M18 11.2 L 23.9 14.6 L 23.9 21.4 L 18 24.8 L 12.1 21.4 L 12.1 14.6 Z',
            fill: `url(#ascHub-${id})`, fillOpacity: 0.9,
          }),
          // 中枢里的三个 Agent
          h('g', { fill: '#FFFFFF', fillOpacity: 0.92 },
            h('circle', { cx: 18, cy: 16.4, r: 1.25 }),
            h('circle', { cx: 15.6, cy: 19.9, r: 1.25 }),
            h('circle', { cx: 20.4, cy: 19.9, r: 1.25 })),
          // 环绕节点：上=已入群（绿），左右=待分发（蓝）
          h('circle', { cx: 18, cy: 7.4, r: 2.3, fill: `url(#ascNode-${id})` }),
          h('circle', { cx: 6.6, cy: 25.6, r: 2.3, fill: '#69B9FF', fillOpacity: 0.85 }),
          h('circle', { cx: 29.4, cy: 25.6, r: 2.3, fill: '#69B9FF', fillOpacity: 0.85 }))
        }
    /** 侧栏入口图标：与内置/九星同一规格（24×24 viewBox、18px、currentColor 描线）。 */
    function SwarmPanelIcon() {
      return h('svg', {
        viewBox: '0 0 24 24', width: 16, height: 16, 'aria-hidden': true,
        style: { display: 'block' },
      },
      // 分发连线
      h('g', { fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeOpacity: 0.65, strokeLinecap: 'round' },
        h('path', { d: 'M12 7 V 5.2' }),
        h('path', { d: 'M8.4 15.4 L 6.2 17.2' }),
        h('path', { d: 'M15.6 15.4 L 17.8 17.2' })),
      // 中枢六边形（蜂巢单元）
      h('path', {
        d: 'M12 7 L16.3 9.5 V14.5 L12 17 L7.7 14.5 V9.5 Z',
        fill: 'none', stroke: 'currentColor', strokeWidth: 1.6, strokeLinejoin: 'round',
      }),
      // 三个 Agent 点
      h('g', { fill: 'currentColor', fillOpacity: 0.85 },
        h('circle', { cx: 12, cy: 11, r: 0.9 }),
        h('circle', { cx: 10.3, cy: 13.4, r: 0.9 }),
        h('circle', { cx: 13.7, cy: 13.4, r: 0.9 })),
      // 环绕节点
      h('g', { fill: 'none', stroke: 'currentColor', strokeWidth: 1.5 },
        h('circle', { cx: 12, cy: 3.6, r: 1.7 }),
        h('circle', { cx: 4.6, cy: 18.8, r: 1.7 }),
        h('circle', { cx: 19.4, cy: 18.8, r: 1.7 })))
    }

    function Console() {
      const [tab, setTab] = useState('input')
      const [config, setConfig] = useState(null)
      const [error, setError] = useState('')

      // 首屏只要配置和「装没装」，不要等 CLI 自检（首跑 30~40s 会卡住整个面板）。
      // 自检证据在「健康」页按需查看/按需触发。
      const reload = useCallback(() => {
        call('/clients?cli_check=0').then((data) => setConfig(data.config)).catch((problem) => setError(problem.message))
      }, [])
      useEffect(() => { reload() }, [reload])

      const enabled = useMemo(() => {
        if (!config) return []
        return Object.entries(config.clients || {})
          .filter(([, client]) => client.enabled)
          .map(([id, client]) => ({ id, name: client.display_name || id, method: client.method }))
      }, [config])

      return h('div', { style: styles.wrap },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center' } },
          h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 8 } },
            h(SwarmIcon, { size: 18 }),
            h('strong', null, localeIsEnglish() ? 'Swarm' : '蜂群')),
          h('span', { style: { opacity: 0.6 } }, '配置驱动的分发 / 健康 / 日志 / 进化')),
        h('div', { style: styles.tabs }, TABS.map(([key, label]) =>
          h('div', { key, style: styles.tab(tab === key), onClick: () => setTab(key) }, label))),
        error ? h('div', { style: { color: '#b3261e' } }, error) : null,
        // Keep InputTab mounted while switching tabs: otherwise its local busy
        // state is lost and the button shows "分发" again while a dispatch is
        // still running (and a second click starts a duplicate dispatch).
        h('div', { style: { display: tab === 'input' ? 'block' : 'none' } },
          h(InputTab, { enabled })),
        tab === 'config' ? h(ConfigTab, { config, reload }) : null,
        tab === 'lists' ? h(ListsTab, null) : null,
        tab === 'health' ? h(HealthTab, null) : null,

        tab === 'logs' ? h(LogsTab, null) : null,
        tab === 'evolution' ? h(EvolutionTab, null) : null,
      )
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        SHARED_CTX = ctx
        const slots = ctx && ctx.slots
        if (!slots || typeof slots.inject !== 'function') {
          console.warn('[agent-swarm-console] slots service unavailable')
          return
        }
        // Content seat: the central panel, selected by the sidebar entry id.
        slots.inject('main', () => slots.register({
          name: 'main', key: 'agent-swarm-console',
        }, function SwarmConsolePanel() {
          return h('div', { style: { padding: '0 16px', height: '100%', overflow: 'auto' } },
            h(Console, null))
        }))
        // 侧栏入口：注册参数里的第二个参数就是「图标组件」（与九星同规格：
        // 24×24 viewBox、18px、currentColor 描线）。文字由侧栏自己渲染 label，这里只画图标，
        // 否则会出现两个入口名，且图标位置/尺寸与其它入口对不齐。
        slots.inject('sidebar.panellist', () => slots.register({
          name: 'sidebar.panellist', id: 'agent-swarm-console', order: 30,
          label: () => (localeIsEnglish() ? 'Swarm' : '蜂群'),
        }, SwarmPanelIcon))
      },
    }
  },
})
