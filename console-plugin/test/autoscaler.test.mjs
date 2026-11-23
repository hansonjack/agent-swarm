import test from 'node:test'
import assert from 'node:assert/strict'
import {
  computeDeficit, clientSpawnRoom, nextWorkerSlot, workerAgentId, buildWorkerPrompt,
} from '../host/autoscaler.js'
import { acquireInjectLock, releaseInjectLock, injectLockBusy, withInjectLock } from '../host/inject-lock.js'
import { normalizeParallel, DEFAULT_PARALLEL, CONFIG_VERSION } from '../host/config.js'

test('computeDeficit：就绪+margin 减当前上下文，受 global_max/budget 截断', () => {
  assert.equal(computeDeficit({ ready: 20, contexts: 8, globalMax: 40, margin: 2, budget: 40 }), 14)
  // global_max 截断：ready 很大但 contexts 已接近上限
  assert.equal(computeDeficit({ ready: 100, contexts: 38, globalMax: 40, margin: 2, budget: 40 }), 2)
  // budget 更紧
  assert.equal(computeDeficit({ ready: 100, contexts: 10, globalMax: 40, margin: 2, budget: 16 }), 6)
  // 已满足 → 0（不扩）
  assert.equal(computeDeficit({ ready: 5, contexts: 8, globalMax: 40, margin: 2, budget: 40 }), 0)
  // 负数不为负
  assert.equal(computeDeficit({ ready: 0, contexts: 8, globalMax: 40, margin: 2, budget: 40 }), 0)
})

test('clientSpawnRoom：hard_cap 减活跃，不为负', () => {
  assert.equal(clientSpawnRoom({ active: 1, hardCap: 8 }), 7)
  assert.equal(clientSpawnRoom({ active: 8, hardCap: 8 }), 0)
  assert.equal(clientSpawnRoom({ active: 9, hardCap: 8 }), 0)
})

test('nextWorkerSlot：取现有 -wN 最大值+1，无则 1', () => {
  assert.equal(nextWorkerSlot([], 'claude_code'), 1)
  assert.equal(nextWorkerSlot(['A-claude-code-auto-w1', 'A-claude-code-auto-w2'], 'claude_code'), 3)
  // 不同客户端互不影响
  assert.equal(nextWorkerSlot(['A-pi-auto-w5'], 'claude_code'), 1)
  // 协调者（无 -wN）不占槽
  assert.equal(nextWorkerSlot(['A-claude-code-desktop-abc'], 'claude_code'), 1)
})

test('workerAgentId：归一客户端名 + auto-wN', () => {
  assert.equal(workerAgentId('claude_code', 3), 'A-claude-code-auto-w3')
  assert.equal(workerAgentId('pi', 1), 'A-pi-auto-w1')
})

test('buildWorkerPrompt：含身份/enter pull 命令/停止条件', () => {
  const p = buildWorkerPrompt({
    workerId: 'A-pi-auto-w1', parent: 'A-pi-desktop-x', client: 'pi',
    projectId: 'P-goal-abc', goal: '测试 目标', skillRoot: '/skill', home: '/home',
    maxTasks: 8, runMinutes: 30,
  })
  assert.match(p, /--agent A-pi-auto-w1/)
  assert.match(p, /--role worker/)
  assert.match(p, /--claim --pick random/)
  assert.match(p, /--parent-agent A-pi-desktop-x/)
  assert.match(p, /P-goal-abc/)
  assert.match(p, /session-guard/)
})

test('inject-lock：互斥、持有者释放、withInjectLock 忙时跳过', async () => {
  assert.equal(injectLockBusy(), false)
  assert.equal(acquireInjectLock('a'), true)
  assert.equal(injectLockBusy(), true)
  assert.equal(acquireInjectLock('b'), false)      // 已被占 → 拿不到
  releaseInjectLock('b')                          // 非持有者释放无效
  assert.equal(injectLockBusy(), true)
  releaseInjectLock('a')
  assert.equal(injectLockBusy(), false)
  // withInjectLock：空闲时执行
  const r1 = await withInjectLock('t', async () => 42)
  assert.equal(r1.skipped, false)
  assert.equal(r1.result, 42)
  assert.equal(injectLockBusy(), false)
  // 占用时跳过
  acquireInjectLock('hold')
  const r2 = await withInjectLock('t', async () => 99)
  assert.equal(r2.skipped, true)
  releaseInjectLock('hold')
})

test('normalizeParallel：默认值、夹取、autoscaler 子块', () => {
  const d = normalizeParallel(null)
  assert.equal(d.global_max_agents, DEFAULT_PARALLEL.global_max_agents)
  assert.equal(d.autoscaler.burst, 4)
  const c = normalizeParallel({ global_max_agents: 999, cli_hard_cap: 0, autoscaler: { burst: 99, tick_ms: 100 } })
  assert.equal(c.global_max_agents, 256)   // 夹到上限
  assert.equal(c.cli_hard_cap, 1)          // 夹到下限
  assert.equal(c.autoscaler.burst, 16)
  assert.equal(c.autoscaler.tick_ms, 3000)
  assert.equal(CONFIG_VERSION, 5)
})
