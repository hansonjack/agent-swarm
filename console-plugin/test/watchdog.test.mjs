import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import {
  holdersOf, clientLiveness, recordClientSession, readSessionMap,
  reviveStaleHolders, WATCHDOG_DEFAULTS,
} from '../host/watchdog.js'

const tmp = async () => fs.mkdtemp(path.join(os.tmpdir(), 'swarm-watchdog-'))
const writeJson = async (f, doc) => { await fs.mkdir(path.dirname(f), { recursive: true }); await fs.writeFile(f, JSON.stringify(doc), 'utf8') }

test('holdersOf: planner+closure 去重，未封盘且无 planner 时只有 closure', () => {
  const sealed = { planner_client: 'pi', closure_client: 'pi', election: { phase: 'execution' } }
  assert.deepEqual(holdersOf(sealed), [{ client: 'pi', role: 'planner' }])
  const two = { planner_client: 'pi', closure_client: 'zcode', election: { phase: 'integrating' } }
  assert.deepEqual(holdersOf(two).map((h) => h.client).sort(), ['pi', 'zcode'])
  const none = { election: { phase: 'campaign' } }
  assert.deepEqual(holdersOf(none), [])
  const closureOnly = { closure_client: 'claude-code' }
  assert.deepEqual(holdersOf(closureOnly), [{ client: 'claude-code', role: 'closure' }])
})

test('holdersOf: 客户端名归一（下划线/连字符/大小写）', () => {
  const p = { planner_client: 'Claude_Code', closure_client: 'claude-code', election: { phase: 'execution' } }
  assert.deepEqual(holdersOf(p), [{ client: 'claude-code', role: 'planner' }])
})

test('clientLiveness: 近期 last_seen=活，过期=断线，无 agent=未入群', async () => {
  const dir = await tmp()
  const now = Date.now()
  await writeJson(path.join(dir, 'agents', 'A-pi.json'), { client: 'pi', last_seen: new Date(now - 1000).toISOString() })
  const live = await clientLiveness(dir, 'pi', now, WATCHDOG_DEFAULTS.idle_ms)
  assert.equal(live.live, true); assert.equal(live.joined, true)
  await writeJson(path.join(dir, 'agents', 'A-pi.json'), { client: 'pi', last_seen: new Date(now - 10 * 60000).toISOString() })
  const stale = await clientLiveness(dir, 'pi', now, WATCHDOG_DEFAULTS.idle_ms)
  assert.equal(stale.live, false); assert.equal(stale.joined, true)
  const absent = await clientLiveness(dir, 'zcode', now, WATCHDOG_DEFAULTS.idle_ms)
  assert.equal(absent.joined, false); assert.equal(absent.live, false)
})

test('recordClientSession/readSessionMap: 归一 key 往返', async () => {
  const dir = await tmp()
  await recordClientSession(dir, { projectId: 'P-x', clientId: 'Claude_Code', method: 'dsh-native', sessionId: 's1', workdir: 'D:/w', goal: 'g' })
  const map = await readSessionMap(dir)
  const row = map['P-x:claude-code']
  assert.ok(row)
  assert.equal(row.session_id, 's1')
  assert.equal(row.method, 'dsh-native')
  assert.equal(row.workdir, 'D:/w')
})

test('reviveStaleHolders: 活着的持有者不注入；未入群不注入；达到上限不注入', async () => {
  const home = await tmp()
  const dataDir = await tmp()
  const now = Date.now()
  const pdir = path.join(home, 'projects', 'P-a')
  await writeJson(path.join(pdir, 'PROJECT.json'), { status: 'active', name: 'goal', planner_client: 'pi', closure_client: 'pi', election: { phase: 'execution' } })
  // 活着的 pi
  await writeJson(path.join(pdir, 'agents', 'A-pi.json'), { client: 'pi', last_seen: new Date(now - 1000).toISOString() })
  const config = { clients: { pi: { enabled: true, method: 'cli', launch: { command: 'pi' } } } }
  const state = {}
  const revived = await reviveStaleHolders({ home, dataDir, config, state, now })
  assert.deepEqual(revived, [])           // 活着 → 不打扰，也不 spawn
  assert.equal(state['P-a:revive:pi'], undefined)

  // 断线但达到上限 → 不注入
  await writeJson(path.join(pdir, 'agents', 'A-pi.json'), { client: 'pi', last_seen: new Date(now - 10 * 60000).toISOString() })
  const state2 = { 'P-a:revive:pi': { count: WATCHDOG_DEFAULTS.revive_limit, last_at: now - 10 * 60000 } }
  const revived2 = await reviveStaleHolders({ home, dataDir, config, state: state2, now })
  assert.deepEqual(revived2, [])

  // 断线且在冷却内 → 不注入
  const state3 = { 'P-a:revive:pi': { count: 0, last_at: now - 1000 } }
  const revived3 = await reviveStaleHolders({ home, dataDir, config, state: state3, now })
  assert.deepEqual(revived3, [])
})

test('reviveStaleHolders: 非 active 项目不处理', async () => {
  const home = await tmp()
  const dataDir = await tmp()
  const pdir = path.join(home, 'projects', 'P-done')
  await writeJson(path.join(pdir, 'PROJECT.json'), { status: 'completed', name: 'g', planner_client: 'pi', election: { phase: 'execution' } })
  const revived = await reviveStaleHolders({ home, dataDir, config: { clients: {} }, state: {}, now: Date.now() })
  assert.deepEqual(revived, [])
})
