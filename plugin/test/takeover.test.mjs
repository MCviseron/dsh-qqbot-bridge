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

if (failures.length > 0) {
  console.error('\n' + failures.length + ' failure(s)')
  process.exit(1)
}
console.log('\nALL PASS (takeover)')
process.exit(0)
