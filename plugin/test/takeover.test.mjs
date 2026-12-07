/**
 * 接管所有会话：开关关着时未映射会话必须 "交给下一个"（next()），
 * 开着时把审批投到主人私聊，标签是 gui:<session 前 8 位>。
 */
import { mkdtemp } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label) }
}

const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-takeover-'))
const port = 39097
const token = 'takeover-token'
const listeners = new Map()

const controller = {
  async create() { return { sessionId: 'session-x' } },
  async prompt() { return { accepted: true } },
  async selectModel() { return { ok: true } },
}

const ctx = {
  effect(fn) { const dispose = fn(); return dispose },
  on(event, handler) { listeners.set(event, handler) },
  inject(_services, callback) { callback({ sessionController: controller, effect: ctx.effect }) },
}

process.env.DSH_HOME = dataDir
apply(ctx, {
  port,
  token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'state.json'),
  approvalTimeoutMs: 4000,
  takeoverAllSessions: true,
})

const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const auth = { 'x-bridge-token': token, 'content-type': 'application/json' }
const url = 'http://127.0.0.1:' + port

for (let attempt = 0; attempt < 40; attempt += 1) {
  try { await fetch(url + '/health', { headers: auth }); break } catch { await delay(50) }
}

// 绑一个主人私聊，并让插件认为"机器人在轮询"
await fetch(url + '/inbound', {
  method: 'POST',
  headers: auth,
  body: JSON.stringify({ convKey: 'c2c:owner', text: '在吗', senderName: '主人', isOwner: true }),
}).then(r => r.json())
const pulled = await fetch(url + '/pull?since=0&wait=300', { headers: auth }).then(r => r.json())
const cursor = pulled.cursor

// 开：未映射会话的审批要投到主人私聊
const handler = listeners.get('approval/request')
check(typeof handler === 'function', 'approval/request listener registered')
let nextCalled = false
const decision = handler(
  { agent: { session: { id: 'unmapped-session-1' } }, toolName: 'run_code', reason: 'demo' },
  async () => { nextCalled = true; return 'next' },
)
await delay(80)
const event = await fetch(url + '/pull?since=' + cursor + '&wait=800', { headers: auth })
  .then(r => r.json())
  .then(body => body.events.find(item => item.type === 'approval'))
check(event !== undefined, 'unmapped session approval is pushed to QQ')
check(event?.target === 'c2c:owner', 'approval targets the owner c2c')
check(String(event?.convKey || '').startsWith('gui:'), 'convKey is labelled gui:<id>')
check(nextCalled === false, 'next() is not called while we still own the decision')

const answered = await fetch(url + '/approval', {
  method: 'POST',
  headers: auth,
  body: JSON.stringify({ approvalId: event.approvalId, decision: 'allow' }),
}).then(r => r.json())
check(answered?.ok === true, 'bridge accepts the approval answer')
check(await decision === 'allowed-once', 'decision returns allowed-once to the agent')


// 提问通道：接管开着时，未映射会话的提问也要投到主人私聊（bot 面板的 /api/question）
const questionHandler = listeners.get('user-questions/request')
check(typeof questionHandler === 'function', 'user-questions/request listener installed under takeover')
const posted = []
const realFetch = globalThis.fetch
globalThis.fetch = async (input, init) => {
  const target = String(input)
  if (target.includes(':39062/api/question')) {
    posted.push(JSON.parse(String(init?.body ?? '{}')))
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  return realFetch(input, init)
}
const questionPromise = questionHandler(
  { agent: { id: 'unmapped-agent-9' }, questions: [{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }] },
  async () => ({ answers: [] }),
)
await delay(120)
globalThis.fetch = realFetch
check(posted.length === 1, 'question is posted to the bot panel')
check(String(posted[0]?.convKey || '').startsWith('gui:'), 'question convKey is labelled gui:<id>')
check(posted[0]?.target === 'c2c:owner', 'question delivers to the owner c2c')

const answeredQuestion = await fetch(url + '/answer', {
  method: 'POST',
  headers: auth,
  body: JSON.stringify({ id: posted[0].id, index: 1 }),
}).then(r => r.json())
check(answeredQuestion?.ok === true, 'bridge accepts the question answer')
const questionResult = await questionPromise
check(questionResult?.answers?.[0]?.selected?.[0] === 'B', 'question answer maps back to the option label')
check(typeof questionResult?.answers?.[0]?.id === 'string' && questionResult.answers[0].id !== '', 'answer carries the question id (契约要求 id，不是 questionIndex)')


// 「其他」自定义答案：直接发消息过来，custom 填内容、selected 留空
const postedBefore = posted.length
globalThis.fetch = async (input, init) => {
  const target = String(input)
  if (target.includes(':39062/api/question')) {
    posted.push(JSON.parse(String(init?.body ?? '{}')))
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  return realFetch(input, init)
}
const customQuestionPromise = questionHandler(
  { agent: { id: 'unmapped-agent-9' }, questions: [{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }] },
  async () => ({ answers: [] }),
)
await delay(120)
globalThis.fetch = realFetch
check(posted.length === postedBefore + 1, 'second question is posted')
const customAnswer = await fetch(url + '/answer', {
  method: 'POST',
  headers: auth,
  body: JSON.stringify({ id: posted[posted.length - 1].id, custom: '我要第三个' }),
}).then(r => r.json())
check(customAnswer?.ok === true, 'bridge accepts the custom answer')
const customResult = await customQuestionPromise
check(customResult?.answers?.[0]?.custom === '我要第三个', 'custom text is carried through')
check(Array.isArray(customResult?.answers?.[0]?.selected) && customResult.answers[0].selected.length === 0, 'custom answer leaves selected empty')

// 多题：一题一问按序投递、逐题作答，最后按题序一起返回（修复"只解析第一个提问"）
const postedMulti = []
globalThis.fetch = async (input, init) => {
  const target = String(input)
  if (target.includes(':39062/api/question')) {
    postedMulti.push(JSON.parse(String(init?.body ?? '{}')))
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  return realFetch(input, init)
}
const waitUntil = async (cond) => { for (let i = 0; i < 40 && !cond(); i += 1) await delay(50) }
const multiPromise = questionHandler(
  {
    agent: { id: 'unmapped-agent-9' },
    questions: [
      { id: 'q1', question: '第一题', options: [{ label: 'A' }, { label: 'B' }] },
      { id: 'q2', question: '第二题', options: [{ label: 'C' }, { label: 'D' }] },
    ],
  },
  async () => ({ answers: [] }),
)
await waitUntil(() => postedMulti.length >= 1)
check(postedMulti.length === 1, '先只投递第一题（一题一问，不是全丢出去）')
await fetch(url + '/answer', { method: 'POST', headers: auth, body: JSON.stringify({ id: postedMulti[0].id, index: 0 }) }).then(r => r.json())
await waitUntil(() => postedMulti.length >= 2)
check(postedMulti.length === 2, '第一题答完后才投递第二题')
await fetch(url + '/answer', { method: 'POST', headers: auth, body: JSON.stringify({ id: postedMulti[1].id, custom: '第二题的答案' }) }).then(r => r.json())
const multiResult = await multiPromise
globalThis.fetch = realFetch
check(multiResult?.answers?.length === 2, '两题答案一起返回')
check(multiResult?.answers?.[0]?.id === 'q1' && multiResult?.answers?.[0]?.selected?.[0] === 'A', '第一题答案对到 q1')
check(multiResult?.answers?.[1]?.id === 'q2' && multiResult?.answers?.[1]?.custom === '第二题的答案', '第二题答案是 custom')

if (failures.length > 0) {
  console.error('\n' + failures.length + ' failure(s)')
  process.exit(1)
}
console.log('\nALL PASS (takeover)')
process.exit(0)
