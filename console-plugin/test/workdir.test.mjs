import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import { validateWorkdir } from '../host/console.js'

test('中文真实目录必须被接受（回归：曾误把 CJK 路径当目标文本拒绝）', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'swarm-workdir-'))
  const cn = path.join(base, '数据', '监控')
  await fs.mkdir(cn, { recursive: true })
  const got = await validateWorkdir(cn)
  assert.equal(got, path.resolve(cn))
})

test('含空格/中文混合的真实目录被接受', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'swarm-workdir-'))
  const d = path.join(base, 'BI 06 - 新增调拨单数据表【调拨单出库数据】')
  await fs.mkdir(d, { recursive: true })
  const got = await validateWorkdir(d)
  assert.equal(got, path.resolve(d))
})

test('不存在的中文目录报「不存在」而非「目标文本」', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'swarm-workdir-'))
  const missing = path.join(base, '不存在的目录')
  await assert.rejects(() => validateWorkdir(missing), (e) => /does not exist/.test(e.message))
})

test('目标文本（/agent-swarm 开头 / 含换行）仍被拒绝', async () => {
  // /agent-swarm 开头不是绝对路径，先被 absolute 校验拒绝（同样是 USAGE，正确）。
  await assert.rejects(() => validateWorkdir('/agent-swarm 阅读 docs 出方案'), (e) => /absolute|goal text/.test(e.message))
  await assert.rejects(() => validateWorkdir('D:\\x\n阅读 docs'), (e) => /goal text/.test(e.message))
})

test('相对路径 / 空值校验', async () => {
  await assert.rejects(() => validateWorkdir('relative/dir'), (e) => /absolute/.test(e.message))
  await assert.rejects(() => validateWorkdir(''), (e) => /required/.test(e.message))
  assert.equal(await validateWorkdir('', true), null)
})
