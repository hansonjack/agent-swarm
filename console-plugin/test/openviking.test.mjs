import test from 'node:test'
import assert from 'node:assert/strict'
import { isLocalUrl, SHARED_ROOT } from '../host/openviking.js'

test('isLocalUrl：本机地址判为本地', () => {
  assert.equal(isLocalUrl('http://127.0.0.1:1933'), true)
  assert.equal(isLocalUrl('http://127.0.0.1:1933/mcp'), true)
  assert.equal(isLocalUrl('http://localhost:1933/mcp'), true)
})

test('isLocalUrl：远程/云端地址判为非本地', () => {
  assert.equal(isLocalUrl('http://192.168.6.11:1933/mcp'), false)
  assert.equal(isLocalUrl('https://api.volcengine.com/mcp'), false)
  assert.equal(isLocalUrl(''), false)
  assert.equal(isLocalUrl(null), false)
})

test('共享命名空间固定为 agent-swarm 资源根', () => {
  assert.equal(SHARED_ROOT, 'viking://resources/agent-swarm')
})
