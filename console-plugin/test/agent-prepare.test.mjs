import test from 'node:test'
import assert from 'node:assert/strict'
import { extractAction } from '../host/agent-prepare.js'

test('extractAction：纯 JSON 直接解析', () => {
  const a = extractAction('{"action":"clickText","text":"选择分组","reason":"打开下拉"}')
  assert.equal(a.action, 'clickText')
  assert.equal(a.text, '选择分组')
})

test('extractAction：夹带思考文本时提取 JSON 对象', () => {
  const a = extractAction('我们需要回答用户。先打开工作区下拉。\n{"action":"clickText","text":"选择分组"}\n以上。')
  assert.equal(a.action, 'clickText')
  assert.equal(a.text, '选择分组')
})

test('extractAction：多个 JSON 时取最后一个含 action 的', () => {
  const a = extractAction('{"foo":1} 思考 {"action":"done","reason":"完成"}')
  assert.equal(a.action, 'done')
})

test('extractAction：无 JSON 返回 null', () => {
  assert.equal(extractAction('纯思考文本，没有动作'), null)
  assert.equal(extractAction(''), null)
  assert.equal(extractAction(null), null)
})

test('extractAction：done/fail 动作识别', () => {
  assert.equal(extractAction('{"action":"done","reason":"A和B达成"}').action, 'done')
  assert.equal(extractAction('{"action":"fail","reason":"无法完成"}').action, 'fail')
})
