import test from 'node:test'
import assert from 'node:assert/strict'
import { CONFIG_VERSION, defaultClients, normalizeConfig } from '../host/config.js'

test('CONFIG_VERSION 已升到 4（prepare 代码所有 + 重试）', () => {
  assert.equal(CONFIG_VERSION, 4)
})

test('持久化的旧 prepare 数组必须被丢弃，以代码默认为准', () => {
  const defaults = defaultClients()
  const oldZcodePrepare = [
    { action: 'expectText', container: 'button', text: '完全访问', partial: true, retry: 6, retryMs: 800 },
  ]
  const config = normalizeConfig({
    version: 3,
    clients: { zcode: { prepare: oldZcodePrepare }, workbuddy: { prepare: [] } },
  })
  // 生效值必须等于代码默认（含 optional 修复）
  assert.deepEqual(config.clients.zcode.prepare, defaults.zcode.prepare)
  assert.ok(
    config.clients.zcode.prepare.some((step) => step.action === 'expectText' && step.optional === true),
    'zcode 生效 prepare 必须包含 optional expectText（旧数组会覆盖掉它）'
  )
  assert.notDeepEqual(config.clients.zcode.prepare, oldZcodePrepare)
  assert.deepEqual(config.clients.workbuddy.prepare, defaults.workbuddy.prepare)
})

test('桌面客户端默认重试次数：cdp=2、dsh-native=1、cli=0', () => {
  const config = normalizeConfig({ clients: {} })
  assert.equal(config.clients.zcode.retry_attempts, 2)
  assert.equal(config.clients.workbuddy.retry_attempts, 2)
  assert.equal(config.clients.doubao.retry_attempts, 2)
  assert.equal(config.clients.dsh.retry_attempts, 1)
  assert.equal(config.clients.claude_code.retry_attempts, 0)
  assert.equal(config.clients.pi.retry_attempts, 0)
  assert.equal(config.clients.zcode.retry_backoff_ms, 3000)
})

test('显式 retry_attempts 生效且被限制在 0..4', () => {
  const config = normalizeConfig({
    clients: { zcode: { retry_attempts: 3 }, workbuddy: { retry_attempts: 99 } },
  })
  assert.equal(config.clients.zcode.retry_attempts, 3)
  assert.equal(config.clients.workbuddy.retry_attempts, 4)
})
