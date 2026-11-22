
/** 真实按一次 Esc（关闭 radix 菜单/浮层）。 */
async function pressEscape(session, times = 1) {
  for (let i = 0; i < times; i += 1) {
    await session.call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 })
    await session.call('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 })
    await sleep(220)
  }
}

/**
 * 关掉可能残留的浮层：Esc 若干次 + 点一下工具栏空白处（不会命中任何菜单项）。
 * 返回仍可见的浮层数量，便于日志排查。
 */
async function dismissOverlays(session, times = 2) {
  await pressEscape(session, times)
  // 真实鼠标点一下 composer 输入区（浮层外部）——Radix 菜单对真实 pointerdown 才会关。
  const point = await session.evaluate(`(() => {
    const el = document.querySelector('[contenteditable="true"], textarea')
    if (!el) return null
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height) return null
    return [Math.round(r.x + Math.min(24, r.width / 2)), Math.round(r.y + Math.min(10, r.height / 2))]
  })()`).catch(() => null)
  if (point) await clickAt(session, point[0], point[1]).catch(() => {})
  await sleep(300)
  // 只统计「可见」浮层（Radix 关闭后 DOM 仍挂载，offsetParent 为 null）
  return session.evaluate(`(() => [...document.querySelectorAll('[role="menu"], [role="listbox"]')]
    .filter((n) => n.offsetParent !== null && (n.getBoundingClientRect().width || 0) > 0).length)`).catch(() => 0)
}

/**
 * 校验某个坐标点确实落在期望元素上（避免浮层遮挡时"点错人"）。
 * 返回 { ok, hit } —— hit 是实际命中元素的文字，便于日志。
 */
async function pointHitsExpected(session, x, y, expectText) {
  return session.evaluate(`(() => {
    const el = document.elementFromPoint(${x}, ${y});
    if (!el) return { ok: false, hit: null };
    const text = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
    const want = ${JSON.stringify(String(expectText || ''))};
    const inChain = (node) => {
      let cur = el;
      while (cur) { if ((cur.innerText || '').trim() === want) return true; cur = cur.parentElement; }
      return false;
    };
    const ok = !want || inChain(el) || text.includes(want);
    return { ok, hit: text.slice(0, 60) };
  })()`)
}

/** Input drivers: CDP (Electron/Web), native DSH, and CLI clients. */
import { spawn, execFileSync } from 'node:child_process'
import fs from 'node:fs/promises'
import nodeFs from 'node:fs'
import os from 'node:os'
import nodePath from 'node:path'
import { fileURLToPath } from "node:url"
import { createHash } from "node:crypto"

import { probeDshNative } from './dsh-native.js'

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export class DriverError extends Error {
  constructor(code, message, details = {}) {
    super(message)
    this.code = code
    this.details = details
  }
}

/* -------------------------------------------------------------- prepare -- */

/** 用真实鼠标事件点击（很多客户端的菜单只认真实 pointer/mouse 事件）。 */
async function clickAt(session, x, y) {
  for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) {
    await session.call('Input.dispatchMouseEvent', {
      type, x, y, button: 'left', clickCount: 1, buttons: type === 'mousePressed' ? 1 : 0,
    })
    await sleep(50)
  }
}

/** `{workdir}` / `{workdirBase}` / `{workdirName}` placeholders in prepare steps. */
function render(template, workdir) {
  const folder = String(workdir || '')
  const parts = folder.split(/[\\/]+/).filter(Boolean)
  const base = parts.length ? parts[parts.length - 1] : ''
  return String(template ?? '')
    .replaceAll('{workdirBase}', base)
    .replaceAll('{workdirName}', base)
    .replaceAll('{workdir}', folder)
}

/**
 * Workspace preparation, driven entirely by config (`client.prepare`).
 *
 * Every client needs a different gesture before a prompt lands in the right
 * directory: ZCode opens a new task and picks a project, WorkBuddy picks a
 * group, Doubao picks a project (or creates one from a local folder), DSH picks
 * a workspace natively. The console therefore executes a declarative step list
 * instead of naming clients in code — and the directory it selects is always
 * the one the user chose in the console's own directory picker.
 *
 * Step shape: { action, ...params, optional?: true, waitMs?: number }
 * A failed `optional` step is recorded as skipped instead of aborting, so a
 * client whose workspace flow is unavailable still receives the prompt while
 * the trace shows exactly which directory step did not happen.
 */
export async function runPrepare(ctx) {
  const { session, steps = [], workdir, evidence } = ctx
  const done = []
  const skipped = []
  const skippedTexts = new Set()
  for (const step of steps) {
    const action = step.action
    const started = Date.now()
    let result = { ok: true }
    // 兜底链：只有前面某个「选已有项目」的步骤真的没命中，才走「创建项目」分支，
    // 否则会白等一轮 25s 的原生对话框超时。
    if (step.onlyIfSkipped) {
      const gate = render(step.onlyIfSkipped, workdir)
      if (!skippedTexts.has(gate)) {
        skipped.push({ step: action, text: step.text, reason: 'PRECONDITION_NOT_MET', skipped: true })
        continue
      }
    }

    if (action === 'clickText') {
      const text = render(step.text, workdir)
      const container = render(step.container || '', workdir)
      const minX = Number(step.minX || 0)
      const findText = () => session.evaluate(`(() => {
        const want = ${JSON.stringify(text)};
        const scope = ${container ? `[...document.querySelectorAll(${JSON.stringify(container)})]` : '[document.body]'};
        const nodes = ${container ? 'scope.flatMap((root) => [root, ...root.querySelectorAll("*")])' : '[...document.querySelectorAll("div, span, button, a, li")]'}
          .filter((n) => n.offsetParent !== null)
          // 目标文本里的词（例如 goal 里带目录名）不能把输入框/它的外层容器当成菜单项。
          .filter((n) => !['TEXTAREA', 'INPUT', 'PRE', 'CODE'].includes(n.tagName))
          .filter((n) => !n.querySelector('textarea, input[type="text"], [contenteditable="true"]'));
        const wide = nodes.filter((n) => n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= ${minX});
        const onTop = (n) => {
          const r = n.getBoundingClientRect();
          const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
          return Boolean(hit && (hit === n || n.contains(hit) || hit.contains(n)));
        };
        const exact = wide.filter((n) => (n.innerText || '').trim() === want);
        // 部分匹配是显式开关：默认只认完全相等，避免把聊天记录里提到目录名的气泡当成菜单项。
        const usePartial = ${step.partial ? 'true' : 'false'};
        const partial = usePartial ? wide.filter((n) => (n.innerText || '').includes(want)) : [];
        const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
        const pool = (exact.length ? exact : partial);
        const visible = pool.filter(onTop);
        const pick = (visible.length ? visible : pool).sort((a, b) => area(a) - area(b))[0];
        if (!pick) return { ok: false, reason: 'TEXT_NOT_FOUND', candidates: partial.length };
        const box = pick.getBoundingClientRect();
        return { ok: true, text: (pick.innerText || '').trim().slice(0, 60),
          at: [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)] };
      })()`)
      // 菜单项是异步渲染的：默认给几次机会，别把「还没渲染完」当成「不存在」。
      const attempts = Math.max(1, Number(step.retry || 5))
      const retryMs = Number(step.retryMs || 800)
      const useRealMouse = step.real === true
      for (let attempt = 0; attempt < attempts; attempt += 1) {
        if (useRealMouse) {
          result = await findText()
          if (result && result.ok && result.at) break
        } else {
          // 原子点击：查找和点击在同一次 evaluate 里，避免弹层在两步之间被关掉。
          result = await session.evaluate(`(() => {
            const want = ${JSON.stringify(text)};
            const container = ${JSON.stringify(container)};
            const minX = ${minX};
            const scope = container ? [...document.querySelectorAll(container)] : [document.body];
            const nodes = (container ? scope.flatMap((root) => [root, ...root.querySelectorAll('*')]) : [...document.querySelectorAll('div, span, button, a, li')])
              .filter((n) => n.offsetParent !== null)
              .filter((n) => !['TEXTAREA', 'INPUT', 'PRE', 'CODE'].includes(n.tagName))
              .filter((n) => !n.querySelector('textarea, input[type="text"], [contenteditable="true"]'));
            const wide = nodes.filter((n) => n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= minX);
            const exact = wide.filter((n) => (n.innerText || '').trim() === want);
            const usePartial = ${step.partial ? 'true' : 'false'};
            const partial = usePartial ? wide.filter((n) => (n.innerText || '').includes(want)) : [];
            const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
            const onTop = (n) => {
              const r = n.getBoundingClientRect();
              const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
              return Boolean(hit && (hit === n || n.contains(hit) || hit.contains(n)));
            };
            const pool = (exact.length ? exact : partial);
            const visible = pool.filter(onTop);
            const pick = (visible.length ? visible : pool).sort((a, b) => area(a) - area(b))[0];
            if (!pick) return { ok: false, reason: 'TEXT_NOT_FOUND', candidates: partial.length };
            pick.click();
            return { ok: true, text: (pick.innerText || '').trim().slice(0, 60), via: 'dom' };
          })()`)
          if (result && result.ok) break
        }
        if (attempt < attempts - 1) await sleep(retryMs)
      }
      if (useRealMouse && result && result.ok && result.at) await clickAt(session, result.at[0], result.at[1])
      done.push({ step: action, text, ...result, duration_ms: Date.now() - started })
    } else if (action === 'clickSelector') {
      const selector = render(step.selector, workdir)
      result = await session.evaluate(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return { ok: false, reason: 'SELECTOR_NOT_FOUND' };
        const box = el.getBoundingClientRect();
        return { ok: true, tag: el.tagName, text: (el.innerText || '').trim().slice(0, 60),
          at: [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)] };
      })()`)
      if (result && result.ok && result.at) await clickAt(session, result.at[0], result.at[1])
      done.push({ step: action, selector, ...result, duration_ms: Date.now() - started })
    } else if (action === 'openMenu') {
      // 菜单是「切换」语义：上一次留下的展开状态会让这一次点闭合，所以要校验
      // readyText 是否真的出现，没出现就再点一次。
      const selector = render(step.selector, workdir)
      const readyText = render(step.readyText || '', workdir)
      const readySelector = render(step.readySelector || '', workdir)
      const probe = async () => session.evaluate(`(() => {
        const sel = ${JSON.stringify(readySelector)};
        if (sel) return Boolean(document.querySelector(sel) && document.querySelector(sel).offsetParent !== null);
        const want = ${JSON.stringify(readyText)};
        if (!want) return false;
        return [...document.querySelectorAll('div, span, button, li, input')]
          .some((n) => n.offsetParent !== null && ((n.innerText || '').trim() === want
            || n.getAttribute('placeholder') === want));
      })()`)
      const openText = render(step.text || '', workdir)
      const openRegex = render(step.textRegex || '', workdir)
      const beforeText = render(step.beforeText || '', workdir)
      let opener
      if (beforeText) {
        // 目标控件的文案会随状态变化（例如豆包的项目芯片显示「当前项目名」），
        // 所以改为「点它右边的固定邻居的左边那个控件」。
        opener = `(() => {
          const want = ${JSON.stringify(beforeText)};
          const ITEM = 'button, [role="button"], [class*="overflow-visible-item"], li';
          const anchors = [...document.querySelectorAll('button, [role="button"], div, span')]
            .filter((n) => n.offsetParent !== null && (n.innerText || '').trim() === want);
          for (const anchor of anchors) {
            let scope = anchor.parentElement;
            for (let depth = 0; depth < 4 && scope; depth += 1) {
              const items = [...scope.querySelectorAll(ITEM)].filter((n) => n.offsetParent !== null);
              const holder = anchor.closest(ITEM) || anchor;
              const index = items.indexOf(holder);
              if (index > 0) {
                const target = items[index - 1];
                const box = target.getBoundingClientRect();
                if (box.width >= 4 && box.height >= 4) {
                  return [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)];
                }
              }
              scope = scope.parentElement;
            }
          }
          return null;
        })()`
      } else if (openText) {
        opener = `(() => {
            const want = ${JSON.stringify(openText)};
            const minX = ${Number(step.minX || 0)};
            const nodes = [...document.querySelectorAll('button, [role="button"], div, span, a')]
              .filter((n) => n.offsetParent !== null);
            const pick = nodes.filter((n) => (n.innerText || '').trim() === want
              && n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= minX)
              .sort((a, b) => { const ra = a.getBoundingClientRect(); const rb = b.getBoundingClientRect(); return ra.width * ra.height - rb.width * rb.height })[0];
            if (!pick) return null;
            const box = pick.getBoundingClientRect();
            return [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)];
          })()`
      } else if (openRegex) {
        // 标签随状态变化（例如权限芯片显示当前权限），用正则找它。
        opener = `(() => {
          const re = new RegExp(${JSON.stringify(openRegex)});
          const minX = ${Number(step.minX || 0)};
          const nodes = [...document.querySelectorAll('button, [role="button"], div, span, a')]
            .filter((n) => n.offsetParent !== null);
          const pick = nodes.filter((n) => re.test((n.innerText || '').trim())
              && n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= minX)
            .sort((a, b) => { const ra = a.getBoundingClientRect(); const rb = b.getBoundingClientRect(); return ra.width * ra.height - rb.width * rb.height })[0];
          if (!pick) return null;
          const box = pick.getBoundingClientRect();
          return [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)];
        })()`
      } else {
        opener = `(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return null; const box = el.getBoundingClientRect(); return [Math.round(box.x + box.width / 2), Math.round(box.y + box.height / 2)]; })()`
      }
      let opened = await probe()
      let attempts = 0
      const maxAttempts = Math.max(1, Number(step.attempts || 3))
      const betweenMs = Number(step.retryMs || 900)
      let openerFound = false
      let lastHit = null
      while (!opened && attempts < maxAttempts) {
        const at = await session.evaluate(opener)
        if (!at) { openerFound = false; attempts += 1; await sleep(betweenMs); continue }
        openerFound = true
        // 命中校验：残留浮层（例如工作区菜单）会盖住目标控件，此时点下去是"点错人"。
        // 发现被遮挡就先 Esc 关掉浮层再重试，而不是盲点。
        const expectText = openText || beforeText || ''
        const hit = await pointHitsExpected(session, at[0], at[1], expectText).catch(() => null)
        lastHit = hit
        if (hit && hit.ok === false) {
          await dismissOverlays(session, 2)
          attempts += 1
          continue
        }
        await clickAt(session, at[0], at[1])
        await sleep(betweenMs)
        opened = await probe()
        attempts += 1
      }
      result = opened
        ? { ok: true, attempts }
        : { ok: false, reason: openerFound ? 'MENU_NOT_OPEN' : 'MENU_OPENER_NOT_FOUND', attempts, readyText, readySelector, blocked_hit: lastHit }
      done.push({ step: action, selector: openText || beforeText ? undefined : selector, text: openText || undefined,
        beforeText: beforeText || undefined, readyText, ...result, duration_ms: Date.now() - started })
    } else if (action === 'dismiss') {
      // 关掉残留浮层（Esc + 失焦），用于"上一步的菜单还开着"导致后续点击点错人的场景。
      const left = await dismissOverlays(session, Number(step.times || 2))
      result = { ok: true, overlays_left: left }
      if (step.waitMs) await sleep(Number(step.waitMs))
      done.push({ step: action, ...result, duration_ms: Date.now() - started })
    } else if (action === 'pressKey') {
      // 组合键（如 Ctrl+N）：逐个按下修饰键，再按主键，最后逆序释放。
      const combo = String(step.keys || '').split('+').map((s) => s.trim()).filter(Boolean)
      const main = combo.pop() || ''
      const mods = combo.map((m) => (m.toLowerCase() === 'ctrl' ? 'Control' : m))
      const codes = { Control: 17, Shift: 16, Alt: 18 }
      const map = { n: 78, t: 84, k: 75, s: 83, w: 87 }
      try {
        for (const mod of mods) {
          await session.call('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: mod, code: mod, windowsVirtualKeyCode: codes[mod] || 0, modifiers: 2 })
        }
        const keyCode = map[main.toLowerCase()] || main.toUpperCase().charCodeAt(0)
        await session.call('Input.dispatchKeyEvent', { type: 'keyDown', key: main.toUpperCase(), code: 'Key' + main.toUpperCase(), windowsVirtualKeyCode: keyCode, modifiers: mods.length ? 2 : 0 })
        await session.call('Input.dispatchKeyEvent', { type: 'keyUp', key: main.toUpperCase(), code: 'Key' + main.toUpperCase(), windowsVirtualKeyCode: keyCode, modifiers: mods.length ? 2 : 0 })
        for (const mod of [...mods].reverse()) {
          await session.call('Input.dispatchKeyEvent', { type: 'keyUp', key: mod, code: mod, windowsVirtualKeyCode: codes[mod] || 0 })
        }
        result = { ok: true, keys: step.keys }
      } catch (error) {
        result = { ok: false, reason: 'KEY_DISPATCH_FAILED', message: String(error.message).slice(0, 120) }
      }
      if (step.waitMs) await sleep(Number(step.waitMs))
      done.push({ step: action, keys: step.keys, ...result, duration_ms: Date.now() - started })
    } else if (action === 'fillSelector' || action === 'typeInto') {
      const value = render(step.value || '{workdir}', workdir)
      const selector = render(step.selector || '[contenteditable="true"], textarea', workdir)
      result = await session.evaluate(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return { ok: false, reason: 'SELECTOR_NOT_FOUND' };
        el.focus();
        if (el.isContentEditable) { el.innerText = ${JSON.stringify(value)} }
        else {
          const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
          const setter = Object.getOwnPropertyDescriptor(proto, 'value');
          if (setter && setter.set) setter.set.call(el, ${JSON.stringify(value)}); else el.value = ${JSON.stringify(value)};
        }
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return { ok: true, length: ${JSON.stringify(value)}.length };
      })()`)
      done.push({ step: action, selector, ...result, duration_ms: Date.now() - started })
    } else if (action === 'ensureOption') {
      // 每个客户端的「完全访问」文案和弹层结构都不一样：
      //   open  = 怎么打开权限控件（selector / textRegex）
      //   target= 打开后要点的那个选项（container + text）
      // 找不到选项就再点一次控件（弹层是切换语义），最多 attempts 次。
      const openSel = render(step.selector || '', workdir)
      const openRe = render(step.textRegex || '', workdir)
      const targetSel = render(step.container || '*', workdir)
      const targetText = render(step.text || '', workdir)
      const attempts = Math.max(1, Number(step.attempts || 3))
      const openRect = () => session.evaluate(`(() => {
        const re = ${openRe ? 'new RegExp(' + JSON.stringify(openRe) + ')' : 'null'};
        const sel = ${JSON.stringify(openSel)};
        const minX = ${Number(step.minX || 0)};
        const nodes = sel
          ? [...document.querySelectorAll(sel)].filter((n) => n.offsetParent !== null)
          : [...document.querySelectorAll('button, [role="button"], div, span')].filter((n) => n.offsetParent !== null && re && re.test((n.innerText || '').trim()));
        const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
        const pick = nodes.filter((n) => n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= minX)
          .sort((a, b) => area(a) - area(b))[0];
        if (!pick) return null;
        const r = pick.getBoundingClientRect();
        return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
      })()`)
      const findTarget = () => session.evaluate(`(() => {
        const want = ${JSON.stringify(targetText)};
        const nodes = [...document.querySelectorAll(${JSON.stringify(targetSel)})].filter((n) => n.offsetParent !== null);
        const hit = nodes.filter((n) => (n.innerText || '').includes(want));
        const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
        const pick = hit.sort((a, b) => area(a) - area(b))[0];
        if (!pick) return null;
        const r = pick.getBoundingClientRect();
        return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2), (pick.innerText || '').trim().slice(0, 40)];
      })()`)
      let target = await findTarget()
      let tries = 0
      while (!target && tries < attempts) {
        const at = await openRect()
        if (at) await clickAt(session, at[0], at[1])
        await sleep(900)
        target = await findTarget()
        tries += 1
      }
      if (target) {
        await clickAt(session, target[0], target[1])
        result = { ok: true, attempts: tries, clicked: target[2] }
      } else {
        result = { ok: false, reason: 'OPTION_NOT_FOUND', attempts: tries, text: targetText }
      }
      done.push({ step: action, text: targetText, ...result, duration_ms: Date.now() - started })
    } else if (action === 'ensurePermission') {
      // 每个客户端「完全访问」的文案与控件都不同，而且有的控件是开关键（再点一次会关掉）。
      // 所以流程是：先读当前值 → 已经是目标就什么都不点 → 不是才点 → 再读一次确认。
      const readSel = render(step.readSelector || '', workdir)
      const readContainer = render(step.readContainer || '', workdir)
      const want = render(step.want || step.text || '', workdir)
      const openSel = render(step.selector || readSel, workdir)
      const openRe = render(step.textRegex || '', workdir)
      const targetSel = render(step.container || '*', workdir)
      const targetText = render(step.option || want, workdir)
      const attempts = Math.max(1, Number(step.attempts || 3))
      const read = () => session.evaluate(`(() => {
        const want = ${JSON.stringify(want)};
        const sel = ${JSON.stringify(readSel)};
        const box = ${JSON.stringify(readContainer)};
        const roots = sel ? [...document.querySelectorAll(sel)]
          : box ? [...document.querySelectorAll(box)]
          : [...document.querySelectorAll('button, [role="button"]')];
        const nodes = roots.filter((n) => n.offsetParent !== null)
          .flatMap((root) => [root, ...root.querySelectorAll('*')]);
        const hit = nodes.find((n) => (n.innerText || '').includes(want));
        const label = hit ? (hit.innerText || '').trim().slice(0, 40) : null;
        const current = (() => {
          const first = roots.filter((n) => n.offsetParent !== null)[0];
          return first ? (first.innerText || '').trim().slice(0, 40) : null;
        })();
        return { matches: Boolean(hit), label, current };
      })()`)
      let state = await read()
      if (state && state.matches) {
        result = { ok: true, already: true, current: state.current }
      } else {
        const openRect = () => session.evaluate(`(() => {
          const re = ${openRe ? 'new RegExp(' + JSON.stringify(openRe) + ')' : 'null'};
          const sel = ${JSON.stringify(openSel)};
          const nodes = sel
            ? [...document.querySelectorAll(sel)].filter((n) => n.offsetParent !== null)
            : [...document.querySelectorAll('button, [role="button"], div, span')].filter((n) => n.offsetParent !== null && re && re.test((n.innerText || '').trim()));
          const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
          const pick = nodes.sort((a, b) => area(a) - area(b))[0];
          if (!pick) return null;
          const r = pick.getBoundingClientRect();
          return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
        })()`)
        const findOption = () => session.evaluate(`(() => {
          const want = ${JSON.stringify(targetText)};
          const nodes = [...document.querySelectorAll(${JSON.stringify(targetSel)})].filter((n) => n.offsetParent !== null && (n.innerText || '').includes(want));
          const area = (n) => { const r = n.getBoundingClientRect(); return r.width * r.height };
          const pick = nodes.sort((a, b) => area(a) - area(b))[0];
          if (!pick) return null;
          const r = pick.getBoundingClientRect();
          return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
        })()`)
        let tries = 0
        let option = await findOption()
        while (!option && tries < attempts) {
          const at = await openRect()
          if (at) await clickAt(session, at[0], at[1])
          await sleep(900)
          option = await findOption()
          tries += 1
        }
        if (option) await clickAt(session, option[0], option[1])
        if (step.checkbox) {
          // 复选框形态不统一：ZCode/WorkBuddy 用的是 button[role="checkbox"]（不是 input）。
          // 依次尝试配置选择器 → [role="checkbox"] → 「我已了解风险」文字标签，避免点不中。
          const trySelectors = [step.checkbox, '[role="alertdialog"] [role="checkbox"]', '[role="checkbox"]',
            'label:has-text("我已了解风险")'].filter(Boolean)
          let cb = null
          for (const sel of trySelectors) {
            cb = await session.evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el || el.offsetParent === null) return null; const r = el.getBoundingClientRect(); if (r.width < 4 || r.height < 4) return null; return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)]; })()`)
            if (cb) break
          }
          if (!cb) {
            // 兜底：按文字找风险确认标签并点击（label 文字命中通常也能切换选中态）。
            const labelPt = await session.evaluate(`(() => {
              const nodes = [...document.querySelectorAll('label,span,div')]
                .filter((n) => n.offsetParent !== null && (n.innerText || '').includes('我已了解风险'));
              const pick = nodes.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
              if (!pick) return null;
              const r = pick.getBoundingClientRect();
              return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
            })()`)
            if (labelPt) { await clickAt(session, labelPt[0], labelPt[1]); await sleep(500) }
          }
          if (cb) { await clickAt(session, cb[0], cb[1]); await sleep(500) }
        }
        if (step.confirm) {
          const btn = await session.evaluate(`(() => {
            const want = ${JSON.stringify(render(step.confirm, workdir))};
            const nodes = [...document.querySelectorAll('button, [role="button"]')].filter((n) => n.offsetParent !== null && (n.innerText || '').trim() === want);
            const pick = nodes[0];
            if (!pick) return null;
            const r = pick.getBoundingClientRect();
            return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
          })()`)
          if (btn) { await clickAt(session, btn[0], btn[1]); await sleep(1500) }
        }
        const after = await read()
        result = after && after.matches
          ? { ok: true, already: false, attempts: tries, current: after.current }
          : { ok: false, reason: 'PERMISSION_NOT_APPLIED', current: after ? after.current : null, tries }
      }
      done.push({ step: action, want, ...result, duration_ms: Date.now() - started })
    } else if (action === 'forcePermission') {
      // ZCode 的权限菜单没有标准 role（普通 div），clickText/ensurePermission 都可能找不到。
      // 这里按「文字 + 可见 + 小面积」直接操作：读芯片 → 已是目标则跳过 → 点芯片 →
      // 点含目标文字的菜单项 → 处理 alertdialog 勾选/确认 → 回读校验。
      const want = render(step.want || step.text || '', workdir)
      const read = () => session.evaluate(`(() => {
        const want = ${JSON.stringify(want)};
        const nodes = [...document.querySelectorAll('button,div,span')]
          .filter((n) => n.offsetParent !== null && (n.innerText || '').trim() === want);
        return nodes.length ? want : null;
      })()`)
      const clickChip = () => session.evaluate(`(() => {
        const re = /^(完全访问|变更前确认|自主模式|计划模式)$/;
        const nodes = [...document.querySelectorAll('button,div,span')]
          .filter((n) => n.offsetParent !== null && re.test((n.innerText || '').trim()));
        const pick = nodes.sort((a, b) => {
          const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
          return (ra.width * ra.height) - (rb.width * rb.height);
        })[0];
        if (!pick) return false;
        pick.click();
        return true;
      })()`)
      const clickOption = () => session.evaluate(`(() => {
        const want = ${JSON.stringify(want)};
        const nodes = [...document.querySelectorAll('div,button,[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]')]
          .filter((n) => n.offsetParent !== null && (n.innerText || '').includes(want));
        const pick = nodes.sort((a, b) => {
          const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
          return (ra.width * ra.height) - (rb.width * rb.height);
        })[0];
        if (!pick) return false;
        pick.click();
        return true;
      })()`)
      const handleDialog = () => session.evaluate(`(async () => {
        const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
        const dlg = document.querySelector('[role="alertdialog"]');
        if (!dlg) return 'no-dialog';
        const box = dlg.querySelector('[role="checkbox"]') || dlg.querySelector('input[type="checkbox"]');
        if (box && box.getAttribute('aria-checked') !== 'true' && !box.checked) {
          box.click();
          await sleep(400);
        }
        const btn = [...dlg.querySelectorAll('button')].find((b) => (b.innerText || '').trim() === '确认启用');
        if (!btn) return 'no-confirm';
        for (let i = 0; i < 10 && btn.disabled; i += 1) await sleep(200);
        if (btn.disabled) return 'confirm-disabled';
        btn.click();
        await sleep(800);
        return 'confirmed';
      })()`)
      let ok = Boolean(await read())
      if (!ok) {
        await clickChip()
        await sleep(1000)
        await clickOption()
        await sleep(1200)
        const dialogResult = await handleDialog()
        await sleep(800)
        ok = Boolean(await read())
        result = ok ? { ok: true, dialog: dialogResult } : { ok: false, reason: 'PERMISSION_NOT_APPLIED', dialog: dialogResult }
      } else {
        result = { ok: true, already: true }
      }
      done.push({ step: action, want, ...result, duration_ms: Date.now() - started })
    } else if (action === 'press') {

      const key = step.key || 'Enter'
      await session.call('Input.dispatchKeyEvent', { type: 'keyDown', key, code: key, windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 })
      await session.call('Input.dispatchKeyEvent', { type: 'keyUp', key, code: key, windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 })
      done.push({ step: action, key, status: 'ok', duration_ms: Date.now() - started })
    } else if (action === 'waitText') {
      const want = render(step.text, workdir)
      const deadline = Date.now() + Number(step.timeoutMs || 8000)
      let found = false
      while (Date.now() < deadline) {
        const text = await session.evaluate('document.body.innerText')
        if (typeof text === 'string' && text.includes(want)) { found = true; break }
        await sleep(400)
      }
      result = found ? { ok: true } : { ok: false, reason: 'TEXT_NOT_SEEN' }
      done.push({ step: action, text: want, ...result, duration_ms: Date.now() - started })
    } else if (action === 'waitTextGone') {
      const want = render(step.text, workdir)
      const deadline = Date.now() + Number(step.timeoutMs || 20000)
      let gone = false
      while (Date.now() < deadline) {
        const text = await session.evaluate('document.body.innerText')
        if (typeof text === 'string' && !text.includes(want)) { gone = true; break }
        await sleep(500)
      }
      result = gone ? { ok: true } : { ok: false, reason: 'TEXT_STILL_VISIBLE' }
      done.push({ step: action, text: want, ...result, duration_ms: Date.now() - started })
    } else if (action === 'wait') {
      await sleep(Number(step.ms || 800))
      done.push({ step: action, ms: Number(step.ms || 800), status: 'ok', duration_ms: Date.now() - started })
    } else if (action === 'expectText') {
      // 收口断言：目录真的切过去了，而不是「点了但没生效」。
      const text = render(step.text, workdir)
      const container = render(step.container || '', workdir)
      const minX = Number(step.minX || 0)
      let seen = false
      const expectAttempts = Math.max(1, Number(step.retry || 3))
      const expectRetryMs = Number(step.retryMs || 700)
      for (let attempt = 0; attempt < expectAttempts; attempt += 1) {
        seen = await session.evaluate(`(() => {
        const want = ${JSON.stringify(text)};
        const scope = ${container ? `[...document.querySelectorAll(${JSON.stringify(container)})]` : '[document.body]'};
        const nodes = ${container ? 'scope.flatMap((root) => [root, ...root.querySelectorAll("*")])' : '[...document.querySelectorAll("div, span, button, a, li")]'}
          .filter((n) => n.offsetParent !== null);
        return nodes.some((n) => (${step.partial ? '(n.innerText || \'\').trim().includes(want)' : '(n.innerText || \'\').trim() === want'})
          && n.getBoundingClientRect().left + n.getBoundingClientRect().width / 2 >= ${minX});
      })()`)
        if (seen) break
        if (attempt < expectAttempts - 1) await sleep(expectRetryMs)
      }
      result = seen ? { ok: true } : { ok: false, reason: 'EXPECTED_TEXT_MISSING' }
      done.push({ step: action, text, ...result, duration_ms: Date.now() - started })
    } else if (action === 'nativeFolder') {
      // The client just opened its own Windows folder dialog: fill and confirm it.
      const folder = render(step.path || '{workdir}', workdir)
      result = await fillNativeFolder(folder, step.confirm, Number(step.timeoutMs || 20000))
      done.push({ step: action, path: folder, ...result, duration_ms: Date.now() - started })
    } else if (action === 'hostScript') {
      // Host-side effect between UI steps (e.g. confirm a native dialog button).
      result = await runHostScript(step, workdir)
      done.push({ step: action, script: step.script, ...result, duration_ms: Date.now() - started })
    } else if (action === 'eval') {
      const value = await session.evaluate(step.expression || 'null')
      done.push({ step: action, value, duration_ms: Date.now() - started })
    } else {
      done.push({ step: action, ok: false, reason: 'UNKNOWN_ACTION' })
      return { ok: false, failed: done[done.length - 1], steps: done, skipped }
    }

    const record = done[done.length - 1]
    if (evidence) evidence.push({ prepare: record })
    if (record.ok === false) {
      if (step.optional) {
        skipped.push({ ...record, skipped: true })
        if (record.text) skippedTexts.add(record.text)
        continue
      }
      return { ok: false, failed: record, steps: done, skipped }
    }
    if (step.waitMs) await sleep(Number(step.waitMs))
  }
  return { ok: true, steps: done, skipped }
}

/** 宿主侧脚本桥：prepare 里的 `hostScript` 步骤。 */
function runHostScript(step, workdir) {
  const scriptPath = nodePath.join(nodePath.dirname(fileURLToPath(import.meta.url)), render(step.script, workdir))
  const args = (step.args || []).map((item) => render(item, workdir))
  return new Promise((resolve) => {
    const child = spawn(step.shell || 'powershell.exe',
      ['-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File', scriptPath, ...args],
      { windowsHide: true })
    let out = ''
    child.stdout?.on('data', (chunk) => { out += chunk })
    child.stderr?.on('data', (chunk) => { out += chunk })
    child.on('close', (code) => resolve({ ok: code === 0, code, out: out.slice(-400) }))
  })
}

function fillNativeFolder(folderPath, confirmNames, timeoutMs) {
  // 兜底守卫：文件夹对话框只填真实路径，绝不把目标文本/空值填进去。
  const candidate = String(folderPath || '').trim()
  const looksLikePath = /^[A-Za-z]:[\\/]/.test(candidate) || candidate.startsWith('\\\\')
  if (!looksLikePath) return Promise.resolve({ ok: false, reason: 'INVALID_FOLDER_PATH', path: candidate })
  // Win32 填框：Electron 的「选择文件夹」是 Shell 的 Common Item Dialog，
  // 主进程模态时 UIA 拿不到它，Win32 的 EnumWindows 一定能拿到。
  const script = nodePath.join(nodePath.dirname(fileURLToPath(import.meta.url)), 'fill-folder-dialog.ps1')
  const args = ['-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File', script, '-Path', folderPath]
  if (confirmNames) args.push('-ConfirmNames', confirmNames)
  return new Promise((resolve) => {
    const child = spawn(process.env.AGENT_SWARM_POWERSHELL || 'powershell.exe', args, { windowsHide: true })
    let out = ''
    child.stdout?.on('data', (chunk) => { out += chunk })
    child.stderr?.on('data', (chunk) => { out += chunk })
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* ignore */ }
      finish({ ok: false, reason: 'NATIVE_FOLDER_TIMEOUT', raw: out.slice(-200) })
    }, Math.max(5000, timeoutMs))
    child.on('close', () => {
      try {
        const parsed = JSON.parse(out.trim().split(/\r?\n/).filter(Boolean).pop())
        finish(parsed)
      } catch {
        finish({ ok: false, reason: 'NATIVE_FOLDER_NO_OUTPUT', raw: out.slice(-300) })
      }
    })
  })
}

/* ------------------------------------------------------- folder picker -- */

/**
 * Native "pick a working directory" dialog, opened on the host machine.
 *
 * The console's input box sits above a directory chip; clicking it must open a
 * real folder dialog (same affordance as the DSH composer's workspace picker),
 * and the chosen path is then what every client is pointed at.
 */
export async function pickFolder(initial, options = {}) {
  if (process.platform !== 'win32') {
    throw new DriverError('PICK_FOLDER_UNSUPPORTED', 'native folder picker is Windows-only for now', { platform: process.platform })
  }
  const script = nodePath.join(nodePath.dirname(fileURLToPath(import.meta.url)), 'pick-folder.ps1')
  await fs.access(script)
  const outFile = nodePath.join(os.tmpdir(), `agent-swarm-console-pick-${Date.now()}-${process.pid}.json`)
  const args = ['-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File', script, '-OutFile', outFile]
  if (initial) args.push('-Initial', String(initial))
  if (options.title) args.push('-Title', String(options.title))
  const timeoutMs = Number(options.timeoutMs || 180000)
  const started = Date.now()
  // windowsHide 只隐藏「控制台窗口」，脚本自己创建的 Win32 文件夹对话框仍然正常显示
  const child = spawn(process.env.AGENT_SWARM_POWERSHELL || 'powershell.exe', args, { windowsHide: true })
  let stderr = ''
  child.stderr?.on('data', (chunk) => { stderr += chunk })
  const closed = new Promise((resolve) => {
    const timer = setTimeout(() => { try { child.kill() } catch { /* ignore */ } }, timeoutMs)
    child.on('close', (code) => { clearTimeout(timer); resolve(code) })
  })
  const code = await closed
  let parsed = null
  try { parsed = JSON.parse(await fs.readFile(outFile, 'utf8')) } catch { /* handled below */ }
  await fs.rm(outFile, { force: true }).catch(() => {})
  if (parsed) return { ...parsed, elapsed_ms: Date.now() - started }
  throw new DriverError('PICK_FOLDER_NO_RESULT', 'folder dialog produced no result', {
    code, stderr: stderr.slice(-400), elapsed_ms: Date.now() - started,
  })
}

/* ------------------------------------------------------------------ CDP -- */

export async function portInfo(port, timeoutMs = 1500) {
  const started = Date.now()
  try {
    const response = await fetch(`http://127.0.0.1:${port}/json/version`, {
      signal: AbortSignal.timeout(timeoutMs),
    })
    if (!response.ok) return null
    return await response.json()
  } catch {
    return Date.now() - started < timeoutMs ? null : null
  }
}

export async function listTargets(port) {
  const response = await fetch(`http://127.0.0.1:${port}/json/list`, {
    signal: AbortSignal.timeout(2500),
  })
  if (!response.ok) throw new DriverError('CDP_TARGETS_FAILED', `GET /json/list -> ${response.status}`)
  return response.json()
}

export function pickTarget(targets, rules = {}) {
  const pages = (targets || []).filter((item) => (item.type || 'page') === 'page' && item.webSocketDebuggerUrl)
  const titleRe = rules.title_regex ? new RegExp(rules.title_regex, 'i') : null
  const urlRe = rules.url_regex ? new RegExp(rules.url_regex, 'i') : null
  const matches = pages.filter((item) => {
    if (titleRe && !titleRe.test(item.title || '')) return false
    if (urlRe && !urlRe.test(item.url || '')) return false
    return true
  })
  if (matches.length === 1) return matches[0]
  if (matches.length > 1) {
    throw new DriverError('TARGET_AMBIGUOUS', `target rules matched ${matches.length} pages`, {
      candidates: matches.map((item) => ({ title: item.title, url: item.url })),
    })
  }
  if (!titleRe && !urlRe && pages.length >= 1) return pages[0]
  throw new DriverError('TARGET_NOT_FOUND', 'no page matched the target rules', {
    pages: pages.map((item) => ({ title: item.title, url: item.url })),
  })
}

export class Session {
  constructor(url) {
    this.url = url
    this.seq = 0
    this.pending = new Map()
    this.ws = new WebSocket(url)
    this.ready = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new DriverError('CDP_CONNECT_TIMEOUT', 'websocket did not open', { url })), 10000)
      this.ws.addEventListener('open', () => { clearTimeout(timer); resolve() })
      this.ws.addEventListener('error', () => { clearTimeout(timer); reject(new DriverError('CDP_SOCKET_ERROR', 'websocket failed')) })
    })
    this.ws.addEventListener('message', (event) => {
      let payload
      try { payload = JSON.parse(event.data) } catch { return }
      const waiter = this.pending.get(payload.id)
      if (!waiter) return
      this.pending.delete(payload.id)
      if (payload.error) waiter.reject(new DriverError('CDP_CALL_FAILED', payload.error.message || 'cdp error', payload.error))
      else waiter.resolve(payload.result)
    })
  }

  async call(method, params = {}, timeoutMs = 20000) {
    await this.ready
    const id = ++this.seq
    const result = new Promise((resolve, reject) => {
      // 客户端卡住时不能把整个 dispatch 拖死：每次 CDP 调用都有超时。
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new DriverError('CDP_CALL_TIMEOUT', `${method} timed out after ${timeoutMs}ms`, { method }))
      }, timeoutMs)
      this.pending.set(id, {
        resolve: (value) => { clearTimeout(timer); resolve(value) },
        reject: (error) => { clearTimeout(timer); reject(error) },
      })
    })
    this.ws.send(JSON.stringify({ id, method, params }))
    return result
  }

  async evaluate(expression) {
    const result = await this.call('Runtime.evaluate', {
      expression, returnByValue: true, awaitPromise: true,
    })
    return result?.result?.value
  }

  close() {
    try { this.ws.close() } catch { /* ignore */ }
  }
}

export async function attachCdp(port, targetRules) {
  const targets = await listTargets(port)
  const target = pickTarget(targets, targetRules)
  const session = new Session(target.webSocketDebuggerUrl)
  await session.call('Runtime.enable')
  try { await session.call('Page.bringToFront') } catch { /* optional */ }
  return { session, target }
}

const SURFACE_SCRIPT = (selector) => `
(() => {
  const nodes = Array.from(document.querySelectorAll(${JSON.stringify(selector)}));
  const visible = nodes.filter((el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length));
  if (!visible.length) return { ok: false, count: nodes.length, visible: 0 };
  const el = visible[0];
  el.focus();
  return { ok: true, count: nodes.length, tag: el.tagName, editable: el.isContentEditable === true };
})()
`

/** Insert text the way a user would (Input.insertText keeps the editor state). */
export async function injectText(session, text) {
  const selector = '[contenteditable="true"], textarea'
  const surface = await session.evaluate(SURFACE_SCRIPT(selector))
  if (!surface || !surface.ok) {
    throw new DriverError('SURFACE_NOT_FOUND', 'no visible composer found', surface || {})
  }

  // 1) 强制清空（不依赖 activeElement）：selectAll+delete 之后再核对，非空就置空
  const cleared = await session.evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return { ok: false, reason: 'NO_COMPOSER' };
    el.focus();
    for (const cmd of ['selectAll']) { try { document.execCommand(cmd, false, null) } catch {} }
    try { document.execCommand('delete', false, null) } catch {}
    const read = () => (el.isContentEditable ? el.innerText : el.value) || '';
    if (read().trim()) {
      if (el.isContentEditable) {
        el.innerHTML = '';
        el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'deleteContentBackward' }));
      } else {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value');
        if (setter && setter.set) setter.set.call(el, ''); else el.value = '';
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    }
    return { ok: true, empty: !read().trim(), before: read().slice(0, 60) };
  })()`)
  void cleared

  // 2) 插入文本（保留编辑器/框架状态）
  try {
    await session.call('Input.insertText', { text })
  } catch {
    await session.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return false;
      if (el.isContentEditable) el.innerText = ${JSON.stringify(text)};
      else {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value');
        if (setter && setter.set) setter.set.call(el, ${JSON.stringify(text)}); else el.value = ${JSON.stringify(text)};
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })()`)
  }

  // 3) 回读校验：内容必须等于目标（允许首尾空白差异）。不一致就强制覆盖一次。
  const readBack = () => session.evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return { ok: false, text: '' };
    const t = (el.isContentEditable ? el.innerText : el.value) || '';
    return { ok: true, text: t };
  })()`)

  const want = String(text)
  const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim()
  let got = await readBack()
  if (!got || !got.ok || normalize(got.text) !== normalize(want)) {
    // 强制覆盖：直接写 DOM 再触发 input，避免"追加"造成重复输入
    await session.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return false;
      el.focus();
      if (el.isContentEditable) {
        el.innerHTML = '';
        el.innerText = ${JSON.stringify(want)};
      } else {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value');
        if (setter && setter.set) setter.set.call(el, ${JSON.stringify(want)}); else el.value = ${JSON.stringify(want)};
      }
      el.dispatchEvent(new InputEvent('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })()`)
    got = await readBack()
  }
  if (!got || !got.ok || normalize(got.text) !== normalize(want)) {
    throw new DriverError('INJECT_MISMATCH',
      'composer content does not match the prompt after injection（拒绝提交，避免重复输入）',
      { want_length: want.length, got_length: got ? String(got.text || '').length : 0,
        got_head: got ? String(got.text || '').slice(0, 80) : '' })
  }
  return { ...surface, injected_length: want.length }
}

export async function submitComposer(session, submit = {}) {
  const pattern = submit.button_regex || '发送|Send|Submit'
  const clicked = await session.evaluate(`
(() => {
  const re = new RegExp(${JSON.stringify(pattern)}, 'i');
  const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
  const usable = buttons.filter((b) => !b.disabled && !!(b.offsetWidth || b.offsetHeight));
  const match = usable.find((b) => re.test((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '')));
  if (match) { match.click(); return { clicked: true, label: (match.innerText || '').slice(0, 40) }; }
  return { clicked: false, candidates: usable.length };
})()
`)
  if (clicked && clicked.clicked) return clicked
  await session.call('Input.dispatchKeyEvent', {
    type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
  })
  await session.call('Input.dispatchKeyEvent', {
    type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
  })
  return { clicked: false, fallback: 'Enter' }
}

export async function composerSnapshot(session) {
  return session.evaluate(`(() => {
    const el = document.querySelector('[contenteditable="true"], textarea');
    if (!el) return null;
    const text = el.isContentEditable ? el.innerText : el.value;
    return { length: (text || '').length, text: (text || '').slice(0, 200) };
  })()`)
}

/* --------------------------------------------------------------- launch -- */

export function launchApp(client) {
  const { executable, arguments: args = [], env_unset: unset = [] } = client.launch || {}
  if (!executable) throw new DriverError('LAUNCH_NOT_CONFIGURED', 'launch.executable is empty')
  const env = { ...process.env }
  for (const key of unset) delete env[key]
  const child = spawn(executable, args, { detached: true, stdio: 'ignore', env, windowsHide: false })
  child.unref()
  return child.pid
}

export async function waitForPort(port, timeoutSeconds) {
  const deadline = Date.now() + Math.max(1, Number(timeoutSeconds) || 20) * 1000
  while (Date.now() < deadline) {
    const info = await portInfo(port)
    if (info) return info
    await sleep(500)
  }
  throw new DriverError('BROWSE_PORT_CLOSED',
    `no Chromium debugging endpoint on 127.0.0.1:${port} after ${timeoutSeconds}s`, { port })
}

export async function ensureCdpRunning(client, timeoutSeconds = 90) {
  const info = await portInfo(client.port)
  if (info) return { launched: false, info, already_running: true }

  // 应用已在运行（单实例锁）但没开调试端口：再启动只会退出，端口永远不会开。
  // 默认策略：自动重启接管（先温和关闭，必要时强杀），可用 restart_if_running=false 关闭。
  const running = appProcesses(client)
  let restarted = false
  if (running.length) {
    if (!(client.launch && client.launch.restart_if_running === false)) {
      killAppProcesses(running)
      await sleep(2500)
      const still = appProcesses(client)
      if (still.length) {
        forceKillAppProcesses(still)
        await sleep(2000)
      }
      restarted = true
    } else {
      throw new DriverError('APP_RUNNING_WITHOUT_DEBUG_PORT',
        '应用已在运行但没有开启调试端口（pid ' + running.join(',') + '）：请先完全退出该应用，或允许自动重启接管',
        { port: client.port, pids: running })
    }
  }

  const pid = launchApp(client)
  const started = Date.now()
  try {
    const ready = await waitForPort(client.port, timeoutSeconds)
    return { launched: true, pid, info: ready, restarted, killed: running, elapsed_ms: Date.now() - started }
  } catch (error) {
    throw new DriverError('BROWSE_APP_EXITED',
      'client did not open a debugging port within ' + timeoutSeconds + 's (pid ' + pid + '); check launch.env_unset',
      { port: client.port, pid, restarted, cause: error.code })
  }
}

/** 找到该客户端的运行中进程（Windows）。返回 [{ pid, name, path }]。 */
function appProcessesDetailed(client) {
  const exe = (client.launch && client.launch.executable) || ''
  const name = exe.split(/[\\/]/).pop()
  if (!name) return []
  // 1) 先按镜像名粗筛（tasklist 很快）
  let pids = []
  try {
    const out = execFileSync('tasklist', ['/FI', 'IMAGENAME eq ' + name, '/FO', 'CSV', '/NH'],
      { encoding: 'utf8', windowsHide: true, timeout: 8000 })
    pids = out.split(/\r?\n/)
      .map((line) => /^"([^"]+)","(\d+)"/.exec(line))
      .filter(Boolean)
      .map((m) => Number(m[2]))
  } catch {
    return []
  }
  if (!pids.length) return []
  // 2) 再拿可执行路径，只保留「确实是同一条安装路径」的进程：
  //    同名不同目录的实例（用户另装的副本）不该被我们杀掉。
  const targetPath = String(exe).replaceAll('/', '\\').toLowerCase()
  try {
    const script = 'Get-CimInstance Win32_Process -Filter "Name=\'' + name.replace(/'/g, "''") + '\'" | ' +
      'Select-Object ProcessId,ExecutablePath | ConvertTo-Json -Compress'
    const out = execFileSync('powershell', ['-NoProfile', '-NonInteractive', '-Command', script],
      { encoding: 'utf8', windowsHide: true, timeout: 8000 })
    const parsed = JSON.parse(out.trim() || '[]')
    const rows = Array.isArray(parsed) ? parsed : [parsed]
    const matched = rows
      .filter((row) => row && typeof row.ProcessId === 'number')
      .filter((row) => {
        const path = String(row.ExecutablePath || '').replaceAll('/', '\\').toLowerCase()
        return !path || path === targetPath
      })
      .map((row) => ({ pid: row.ProcessId, name, path: row.ExecutablePath || null }))
    if (matched.length) return matched
    // 路径都对不上：可能是升级后路径变了，退回按名字（否则单实例锁会让新实例起不来）
    return pids.map((pid) => ({ pid, name, path: null }))
  } catch {
    return pids.map((pid) => ({ pid, name, path: null }))
  }
}

/** 兼容旧调用：只要 pid 列表。 */
function appProcesses(client) {
  return appProcessesDetailed(client).map((item) => item.pid)
}

/**
 * 关闭已在运行的应用实例（先温和 /T，等待退出，必要时 /F）。
 * 只在「应用在跑但没开调试端口」时使用：单实例锁会让新启动不再开端口。
 */
function killAppProcesses(pids) {
  const killed = []
  for (const pid of pids) {
    try {
      execFileSync('taskkill', ['/PID', String(pid), '/T'], { encoding: 'utf8', windowsHide: true, timeout: 8000 })
      killed.push(pid)
    } catch { /* 已退出或无权限，下一步用 /F */ }
  }
  return killed
}

function forceKillAppProcesses(pids) {
  for (const pid of pids) {
    try {
      execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], { encoding: 'utf8', windowsHide: true, timeout: 8000 })
    } catch { /* ignore */ }
  }

}

/** 轮询等待 CDP 页面出现且能匹配 target 规则（客户端启动早期可能只有 splash 页）。 */
export async function waitForMatchingPage(port, targetRules, options = {}) {
  const timeoutMs = Number(options.timeoutMs || 90000)
  const pollMs = Number(options.pollMs || 1000)
  const deadline = Date.now() + timeoutMs
  let seen = []
  let lastError = null
  while (Date.now() < deadline) {
    try {
      const targets = await listTargets(port)
      seen = targets.map((t) => (t.title || '') + ' | ' + (t.url || ''))
      const target = pickTarget(targets, targetRules)
      if (target) return { target, seen, waited_ms: timeoutMs - Math.max(0, deadline - Date.now()) }
    } catch (error) {
      lastError = error
    }
    await sleep(pollMs)
  }
  throw new DriverError('TARGET_NOT_FOUND',
    'no page matched the target rules within ' + timeoutMs + 'ms（客户端可能还没加载完）',
    { port, timeout_ms: timeoutMs, seen, cause: lastError ? lastError.message : null })
}

/** 轮询等待输入框真的出现且可见（再开始选目录/权限/输入）。 */
export async function waitForComposer(session, options = {}) {
  const timeoutMs = Number(options.timeoutMs || 60000)
  const pollMs = Number(options.pollMs || 800)
  const selector = options.selector || '[contenteditable="true"], textarea'
  const deadline = Date.now() + timeoutMs
  let last = null
  while (Date.now() < deadline) {
    last = await session.evaluate(SURFACE_SCRIPT(selector)).catch(() => null)
    if (last && last.ok) return last
    await sleep(pollMs)
  }
  throw new DriverError('SURFACE_NOT_FOUND',
    'composer/input box not visible within ' + timeoutMs + 'ms（界面可能还没加载完）',
    last || {})
}

export async function injectViaCdp(client, text, options = {}) {
  const steps = []
  const started = Date.now()
  const readies = client.ready || {}
  // 1) 打开（或复用）客户端 —— 串行：调用方保证同一时刻只处理一个客户端
  // 客户端 ready.port_timeout_seconds 优先（桌面应用启动慢，inject_timeout 20s 不够）
  const ensured = await ensureCdpRunning(client, readies.port_timeout_seconds || options.launchTimeoutSeconds)
  options.onPhase && options.onPhase('open', {
    launched: ensured.launched, already_running: ensured.already_running, restarted: ensured.restarted,
  })
  steps.push({ step: 'open', status: 'ok', launched: ensured.launched,
    already_running: Boolean(ensured.already_running), restarted: Boolean(ensured.restarted),
    killed: ensured.killed || null, pid: ensured.pid || null,
    duration_ms: Date.now() - started })

  // 2) 等页面出现并匹配 target 规则（启动早期只有 splash 页时不能动手）
  const page = await waitForMatchingPage(client.port, client.target || {}, {
    timeoutMs: readies.page_timeout_ms, pollMs: readies.poll_ms,
  })
  steps.push({ step: 'ready:page', status: 'ok', title: page.target.title, url: page.target.url,
    waited_ms: page.waited_ms, seen: page.seen })

  const session = new Session(page.target.webSocketDebuggerUrl)
  await session.call('Runtime.enable')
  try { await session.call('Page.bringToFront') } catch { /* optional */ }

  // 3) 等输入框真的可见可用 —— 确认之后才开始选目录/权限/输入
  const composer = await waitForComposer(session, {
    timeoutMs: readies.composer_timeout_ms, pollMs: readies.poll_ms,
    selector: (client.surface && client.surface.selector) || undefined,
  })
  options.onPhase && options.onPhase('ready', { tag: composer.tag })
  steps.push({ step: 'ready:composer', status: 'ok', tag: composer.tag,
    editable: composer.editable })

  try {
    // Workspace first: a prompt must land in the project directory the user
    // picked in the console, not in whatever conversation happened to be open.
    const warnings = []
    // 声明式步骤序列（runPrepare）：作为 agent 模式的回退，也供 prepare_mode='declarative' 使用。
    const runDeclarative = async () => {
      const prepared = await runPrepare({ session, steps: client.prepare, workdir: options.workdir })
      for (const item of prepared.steps || []) steps.push({ step: 'prepare:' + item.step, ...item })
      for (const item of prepared.skipped || []) {
        steps.push({ step: 'prepare-skip:' + item.step, status: 'skipped', reason: item.reason,
          text: item.text || item.selector })
        warnings.push(`WORKDIR_STEP_SKIPPED:${item.step}${item.text ? ':' + item.text : ''}`)
      }
      return prepared
    }
    const hasDeclarative = Array.isArray(client.prepare) && client.prepare.length > 0
    // prepare_mode='agent'：宿主模型驱动的自适应 prepare（最终方案，UI 变了自动适应）。
    // 失败时回退到声明式步骤（双保险），避免模型偶发失误直接让分发失败。
    if (client.prepare_mode === 'agent') {
      const { agentPrepare } = await import('./agent-prepare.js')
      let prepared
      try {
        prepared = await agentPrepare({ session, client, workdir: options.workdir, onPhase: options.onPhase })
      } catch (error) {
        prepared = { ok: false, failed: { step: 'agent', reason: String(error.message || error) }, steps: [] }
      }
      for (const item of prepared.steps || []) steps.push({ step: 'prepare:' + item.step, ...item })
      if (!prepared.ok) {
        if (hasDeclarative) {
          steps.push({ step: 'prepare-agent-fallback', status: 'retry', reason: (prepared.failed || {}).reason })
          const fallback = await runDeclarative()
          if (!fallback.ok) {
            const failed = fallback.failed || {}
            throw new DriverError('PREPARE_FAILED',
              `agent+declarative prepare failed at ${failed.step}: ${failed.reason || ''}`, { failed, steps })
          }
        } else {
          const failed = prepared.failed || {}
          throw new DriverError('PREPARE_FAILED',
            `agent prepare failed: ${failed.reason || 'unknown'}`, { failed, steps })
        }
      }
    } else if (hasDeclarative) {
      const prepared = await runDeclarative()
      if (!prepared.ok) {
        const failed = prepared.failed || {}
        throw new DriverError('PREPARE_FAILED',
          `workspace preparation failed at ${failed.step}${failed.text ? ' (' + failed.text + ')' : ''}${failed.reason ? ': ' + failed.reason : ''}`,
          { failed, steps })
      }
    }
    const surface = await injectText(session, text)
    steps.push({ step: 'inject', status: 'ok', surface })
    const before = await composerSnapshot(session)
    const submit = await submitComposer(session, client.submit || {})
    steps.push({ step: 'submit', status: 'ok', submit })
    await sleep(800)
    const after = await composerSnapshot(session)
    // 提交后仍残留文本 = 没发出去；清空避免下一次注入叠加成重复输入
    if (after && after.length > 0) {
      await session.evaluate(`(() => {
      const el = document.querySelector('[contenteditable="true"], textarea');
      if (!el) return false;
      if (el.isContentEditable) { el.innerHTML = ''; el.dispatchEvent(new InputEvent('input', { bubbles: true })); }
      else {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value');
        if (setter && setter.set) setter.set.call(el, ''); else el.value = '';
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
      return true;
    })()`).catch(() => {})
    }
    options.onPhase && options.onPhase('submitted', { confirmed: !after || after.length === 0 })
    const confirmed = !after || after.length === 0 || (before && after.length < before.length)
    steps.push({ step: 'submit-confirm', status: confirmed ? 'ok' : 'unconfirmed',
      before, after })
    return { steps, warnings, confirmed, target: { title: page.target.title, url: page.target.url } }
  } catch (error) {
    // 失败也要把已完成的步骤带走，否则 trace 里看不到到底走到哪一步。
    if (error && typeof error === 'object' && !error.details) error.details = {}
    if (error && error.details) error.details.steps = [...(error.details.steps || []), ...steps]
    throw error
  } finally {
    session.close()
  }
}

/* ------------------------------------------------------------------ CLI -- */

/** 在 PATH 里查找某个文件（Windows 用 where，POSIX 用 which）。 */
/**
 * 重新从注册表读取 User+Machine 的 PATH（当前进程的 PATH 可能是 DSH 启动时的旧快照）。
 * 这样用户新装 CLI / 调整 PATH 后不必重启 DSH。读不到就退回 process.env.PATH。
 */
let FRESH_PATH_CACHE = null
function freshWindowsPath() {
  if (process.platform !== 'win32') return process.env.PATH || ''
  if (FRESH_PATH_CACHE) return FRESH_PATH_CACHE
  const read = (key) => {
    try {
      const out = execFileSync('reg', ['query', key, '/v', 'Path'],
        { encoding: 'utf8', windowsHide: true, timeout: 8000 })
      const m = /Path\s+REG_(?:EXPAND_)?SZ\s+(.+)$/im.exec(out)
      return m ? m[1].trim() : null
    } catch { return null }
  }
  const machine = read('HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment') || ''
  const user = read('HKCU\\Environment') || ''
  const expand = (text) => text.replace(/%([^%]+)%/g, (whole, name) => process.env[name] || whole)
  // 注册表里的两项 + 当前进程 PATH，去重后合并（保证不会因为读不到而彻底解析失败）
  const parts = []
  for (const chunk of [machine, user, process.env.PATH || '']) {
    for (const dir of String(chunk).split(';')) {
      const clean = expand(dir.trim())
      if (clean && !parts.includes(clean)) parts.push(clean)
    }
  }
  FRESH_PATH_CACHE = parts.join(';')
  return FRESH_PATH_CACHE
}

/**
 * 判断 .cmd 是否是「注入环境变量的 wrapper」（用户自己写的启动器）。
 * npm 生成的 shim 也含 SET，但赋值都是 %~dp0/%dp0% 派生值 —— 用「字面量赋值」排除。
 */
function isEnvWrapperShim(content) {
  const assignments = [...content.matchAll(/set\s+"?([A-Za-z_][A-Za-z0-9_]*)=([^"\r\n]*)"/gi)]
  return assignments.some(([, name, value]) => {
    if (/^(dp0|_prog|_prog2|PATHEXT|COMSPEC|LOCALAPPDATA)$/i.test(name)) return false
    const v = (value || '').trim()
    return v.length > 0 && !v.startsWith('%') && !v.startsWith('%~')
  })
}

function whichSync(name) {
  try {
    const probe = process.platform === 'win32' ? 'where.exe' : 'which'
    const out = execFileSync(probe, [name], {
      encoding: 'utf8', windowsHide: true, timeout: 8000,
      env: { ...process.env, PATH: freshWindowsPath() },
    })
    return out ? out.split(/\r?\n/).find(Boolean) || null : null
  } catch {
    return null
  }
}

/**
 * 解析 npm 全局 shim（<command>.cmd），得到「真实程序 + 前置参数」。
 * 典型两种形态（本机实测）：
 *   pi.cmd     → "%dp0%\node.exe" "%dp0%\node_modules\...\cli.js" %*
 *   claude.cmd → "%dp0%\node_modules\...\claude.exe" %*
 * 解析成功就能绕开 cmd.exe（没有 cmd 就没有控制台窗口）。
 */
// Windows 环境变量刷新：DSH 宿主常在用户设置 API key 之前启动，process.env 里没有
// 后来写入「用户/机器级」的变量（实测 codex 需要 OPENAI_API_KEY，用户级有、宿主进程没有
// → codex 一律报 Missing environment variable）。这里在拉起 CLI 前把注册表里的
// 用户/机器级变量合并进来（process.env 优先，保留宿主自己的覆盖），60s 缓存。
// 不读取/不落盘任何凭据值本身，只是让子进程拿到用户已经配置好的环境。
let ENV_REFRESH_CACHE = null
export function refreshedEnv() {
  if (process.platform !== 'win32') return { ...process.env }
  const now = Date.now()
  if (ENV_REFRESH_CACHE && now - ENV_REFRESH_CACHE.at < 60000) return ENV_REFRESH_CACHE.env
  const merged = {}
  const readKey = (key) => {
    try {
      const out = execFileSync('reg', ['query', key], { encoding: 'utf8', windowsHide: true, timeout: 5000 })
      for (const m of out.matchAll(/^\s+([^\s]+)\s+REG_(?:EXPAND_)?SZ\s+(.+)$/gm)) {
        merged[m[1]] = m[2].trim()
      }
    } catch { /* 读不到就用 process.env */ }
  }
  readKey('HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment')
  readKey('HKCU\\Environment')
  const env = { ...merged, ...process.env }
  ENV_REFRESH_CACHE = { at: now, env }
  return env
}

export function resolveWindowsShim(command) {
  if (!command || /\s/.test(command)) return null
  if (process.platform !== 'win32') return null
  // 优先看 .cmd：用户可能把自己写的 wrapper（shim）放在 PATH 前面。
  const shim = whichSync(command + '.cmd')
  if (shim) {
    let content = ''
    try { content = nodeFs.readFileSync(shim, 'utf8') } catch { content = '' }
    // env 注入型 wrapper：整条交给 cmd 跑 shim 自己，让它 set 的环境生效。
    if (isEnvWrapperShim(content)) {
      return { program: 'cmd.exe', prefixArgs: ['/d', '/s', '/c', shim], shim, plan: 'shim-cmd' }
    }
    const dir = nodePath.dirname(shim)
    const relatives = [...content.matchAll(/"[^"]*%dp0%[\\/]+([^"]*)"/gi)].map((m) => m[1].trim()).filter(Boolean)
    if (relatives.length) {
      const abs = (rel) => nodePath.resolve(dir, rel.replace(/\\/g, '/'))
      const scripts = relatives.filter((rel) => /\.(m?js|cjs)$/i.test(rel)).map(abs)
      const binaries = relatives.filter((rel) => /\.exe$/i.test(rel)).map(abs)
      const nodeRel = relatives.find((rel) => /node\.exe$/i.test(rel))
      if (scripts.length) {
        const nodeExe = nodeRel ? abs(nodeRel) : (whichSync('node') || process.execPath)
        return { program: nodeExe, prefixArgs: [scripts[scripts.length - 1]], shim, plan: 'node-script' }
      }
      if (binaries.length) {
        return { program: binaries[binaries.length - 1], prefixArgs: [], shim, plan: 'exe' }
      }
    }
  }
  // 没有 .cmd：PATH 里就是真 exe 的话直接跑（仍然不经 cmd）。
  const direct = whichSync(command)
  if (direct && /\.exe$/i.test(direct)) {
    return { program: direct, prefixArgs: [], shim: null, plan: 'exe-direct' }
  }
  return null
}

/** 打开 CLI 日志文件（追加），用于后台静默运行时的可溯源性。 */
function openCliLog(traceId, clientId) {
  try {
    const dir = nodePath.join(dataDirCompat(), 'cli-logs')
    nodeFs.mkdirSync(dir, { recursive: true })
    const file = nodePath.join(dir, (traceId || 'manual') + '-' + (clientId || 'cli') + '.log')
    const fd = nodeFs.openSync(file, 'a')
    nodeFs.writeSync(fd, '[' + new Date().toISOString() + '] spawn ' + (clientId || 'cli') + '\n')
    return { fd, file }
  } catch {
    return { fd: null, file: null }
  }
}

function dataDirCompat() {
  return process.env.AGENT_SWARM_CONSOLE_DIR || nodePath.join(os.homedir(), '.dsh', 'agent-swarm-console')
}

/** 每个 launch 独立的 CLI agent id；与 scripts/input/cli_base.py 的 _agent_id_for 同算法。 */
export function cliAgentId(clientId, launchId) {
  const slug = String(clientId || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "cli"
  const digest = createHash("sha256").update(String(launchId || ""), "utf8").digest("hex").slice(0, 12)
  return "A-" + slug + "-cli-" + digest
}

export async function injectViaCli(client, prompt, options = {}) {
  const { command, arguments: args = [] } = client.launch || {}
  if (!command) throw new DriverError('LAUNCH_NOT_CONFIGURED', 'launch.command is empty')
  // CLI 客户端一律带「全部权限」参数：每个 CLI 的开关不同，所以放在该客户端的
  // permission.args 里（claude 是 --dangerously-skip-permissions，pi 是 --approve …）。
  const permissionArgs = (client.permission && Array.isArray(client.permission.args))
    ? client.permission.args
    : []
  const mergedArgs = [...args, ...permissionArgs.filter((item) => !args.includes(item))]
  const rendered = mergedArgs.map((item) => String(item)
    .replaceAll('{prompt}', prompt)
    .replaceAll('{workdir}', options.workdir || process.cwd()))
  const clientId = options.clientId || client.id || 'cli'
  const { fd: logFd, file: logFile } = openCliLog(options.traceId, clientId)
  const stdio = ['ignore', logFd === null ? 'ignore' : logFd, logFd === null ? 'ignore' : logFd]
  const baseEnv = {
    ...refreshedEnv(),
    AGENT_SWARM_ENTRY_PROMPT: prompt,
    // 客户端身份：技能侧把 AGENT_SWARM_CLIENT / AGENT_SWARM_AGENT 当作 --client/--agent 的默认值，
    // 避免 Agent 自己编一个（实测 opencode 曾自称 zcode，导致入群归属错）。
    AGENT_SWARM_CLIENT: clientId,
    AGENT_SWARM_AGENT: cliAgentId(clientId, options.launchId || options.traceId),
    AGENT_SWARM_WORKDIR: options.workdir || '',
  }
  const spawnOptions = {
    // 后台静默：不继承父进程控制台，且 windowsHide 让 Windows 不分配新控制台窗口。
    detached: true, windowsHide: true, stdio,
    cwd: options.workdir || undefined,
    env: baseEnv,
  }

  const shim = resolveWindowsShim(command)
  let child
  let plan = 'shell'
  if (shim) {
    // 直连真实程序：完全不走 cmd.exe → 不可能弹出 cmd 窗口，也没有引号/% 展开的坑。
    child = spawn(shim.program, [...shim.prefixArgs, ...rendered], spawnOptions)
    plan = shim.plan
  } else if (process.platform === 'win32') {
    // 回退：cmd 单命令行（windowsHide 仍然生效）。
    const quote = (value) => {
      const t = String(value).replace(/%/g, '%%')
      if (!/[\s"&|<>^]/.test(t)) return t
      return '"' + t.replace(/"/g, '\"') + '"'
    }
    child = spawn([command, ...rendered].map(quote).join(' '), [], { ...spawnOptions, shell: true })
  } else {
    child = spawn(command, rendered, spawnOptions)
  }
  child.unref()
  if (logFd !== null) {
    child.on('exit', () => { try { nodeFs.closeSync(logFd) } catch { /* ignore */ } })
  }
  if (!child.pid) {
    throw new DriverError('CLI_SPAWN_FAILED', 'CLI process did not start',
      { command, plan, log: logFile })
  }
  options.onPhase && options.onPhase('spawned', { pid: child.pid, plan })
  return {
    steps: [{ step: 'cli-spawn', status: 'ok', pid: child.pid, plan, program: shim ? shim.program : command,
      argv: shim ? [...shim.prefixArgs, ...rendered] : [command, ...rendered],
      detached: true, window_hidden: true, log: logFile }],
    confirmed: true, pid: child.pid, plan, log: logFile,
  }
}

/** 解析 CLI 命令是否存在（Windows 用 where，POSIX 用 which）。 */
function resolveCommand(command) {
  if (!command) return Promise.resolve(null)
  return new Promise((resolve) => {
    const probe = process.platform === 'win32' ? 'where.exe' : 'which'
    const child = spawn(probe, [command], { windowsHide: true })
    let out = ''
    child.stdout?.on('data', (chunk) => { out += chunk })
    child.on('close', (code) => resolve(code === 0 ? out.split(/\r?\n/).find(Boolean) || command : null))
    child.on('error', () => resolve(null))
  })
}

/* ---------------------------------------------------------------- probe -- */

export async function probeClient(client, options = {}) {
  const report = { client: client.display_name, method: client.method, installed: false }
  if (client.method === 'dsh-native') {
    // 如实探测：宿主服务（workspaceRegistry / sessionController）是否真的拿到。
    // 只改这一个分支，其它客户端探测逻辑保持原样。
    const probe = await probeDshNative()
    report.installed = true
    report.target = probe.target
    report.services = probe.services
    report.permission = probe.permission
    report.injectable = Boolean(probe.available)
    if (!probe.available) {
      report.reason = 'DSH_NATIVE_UNAVAILABLE'
      report.detail = probe.missing.length
        ? `宿主服务未装配：${probe.missing.join(', ')}`
        : '宿主服务未装配'
      return report
    }
    report.note = 'DSH 原生：工作区 → 新会话 → 完全访问 → 首条用户消息（宿主 sessionController）'
    if (!probe.permission) report.warning = 'PERMISSION_PRESETS_UNAVAILABLE'
    return report
  }
  if (client.method === 'cli') {
    const command = (client.launch || {}).command
    report.executable = command
    report.permission_args = (client.permission && client.permission.args) || []
    const shim = resolveWindowsShim(command)
    report.resolved = shim ? shim.program : (await resolveCommand(command))
    report.plan = shim ? shim.plan : 'shell'
    // 不自证「装了就算能用」：真跑一次 --version，用退出码和输出作为证据。
    const check = options.cliCheck ? await options.cliCheck(client) : null
    if (check) {
      report.installed = Boolean(check.ok)
      report.injectable = Boolean(check.ok)
      report.cli_check = {
        ok: check.ok, exit_code: check.exit_code, output: check.output,
        checked_at: check.checked_at, duration_ms: check.duration_ms, plan: check.plan,
      }
      report.note = check.ok
        ? 'CLI 已自检通过（--version 退出 0）：后台静默运行 + 启动时全部权限参数'
        : 'CLI 自检失败：' + (check.reason || 'UNKNOWN')
      if (!check.ok) report.reason = check.reason || 'CLI_CHECK_FAILED'
    } else {
      report.installed = Boolean(report.resolved)
      report.injectable = report.installed
      report.note = 'CLI：未做运行自检（仅解析到命令）'
    }
    return report
  }
  const executable = (client.launch || {}).executable
  try {
    await fs.access(executable)
    report.installed = true
  } catch {
    report.installed = false
    report.reason = 'executable not found'
    return report
  }
  const info = await portInfo(client.port)
  report.port = client.port
  report.port_open = Boolean(info)
  if (!info) {
    report.injectable = false
    report.reason = 'BROWSE_PORT_CLOSED'
    return report
  }
  try {
    const { session, target } = await attachCdp(client.port, client.target || {})
    try {
      const surface = await session.evaluate(SURFACE_SCRIPT((client.surface || {}).selector || 'textarea'))
      report.target = { title: target.title, url: target.url }
      report.surface = surface
      report.injectable = Boolean(surface && surface.ok)
      if (!report.injectable) report.reason = 'SURFACE_NOT_FOUND'
    } finally {
      session.close()
    }
  } catch (error) {
    report.injectable = false
    report.reason = error.code || 'CDP_FAILED'
    report.detail = error.message
  }
  return report
}
