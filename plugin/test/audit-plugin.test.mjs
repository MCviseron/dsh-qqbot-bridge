/**
 * Regression tests for the audited bugs:
 * H-10 judge collection reachable without a store binding,
 * H-13 switchTo leaves no double binding,
 * H-12 unmapped agent streams are skipped, identity-mapped deltas stay in their own session,
 * plus M-21 (approvalDefault timeout / cancelled-before-card) and
 * L-02 (selectModel/persona retry after failure).
 */
import { mkdtemp } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply } from '../lib/index.js'
import { ConversationStore } from '../lib/store.js'

const failures = []
function check(condition, label) {
  if (condition) console.log(`ok   ${label}`)
  else {
    failures.push(label)
    console.log(`FAIL ${label}`)
  }
}
const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))

// ── H-13: store.switchTo must not leave the session bound to two conversations ──
{
  const dir = await mkdtemp(join(tmpdir(), 'qq-bridge-audit-store-'))
  const path = join(dir, 'state.json')
  const store = await new ConversationStore(path).load()
  await store.bind('group:A', 'S1')
  await store.bind('group:B', 'S2')
  await store.switchTo('group:B', 'S1')
  check(store.sessionOf('group:A') === undefined, 'H-13: old conversation entry removed on switchTo')
  check(store.convOf('S1') === 'group:B', 'H-13: session reverse map points at the new conversation only')
  check(store.sessionOf('group:B') === 'S1', 'H-13: switchTo lands on the target session')
  check(store.returnOf('group:B') === 'S2', 'H-13: return target still remembered')
  const reloaded = await new ConversationStore(path).load()
  check(reloaded.sessionOf('group:A') === undefined && reloaded.convOf('S1') === 'group:B', 'H-13: no double binding after reload')
}

// ── Fake host harness (same shape as plugin.test.mjs) ──
const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-audit-'))
const port = 39199
const token = 'audit-token'
const calls = { create: 0, prompt: [], selectModel: 0 }
let failNextPrompt = false
let selectModelFails = true
const listeners = new Map()
const disposers = []

const controller = {
  async create(request) {
    calls.create += 1
    if (typeof request.cwd !== 'string' || request.cwd === '') throw new Error('cwd missing')
    return { sessionId: `s${calls.create}` }
  },
  async selectModel() {
    calls.selectModel += 1
    if (selectModelFails) {
      selectModelFails = false
      throw new Error('model backend down')
    }
    return { ok: true }
  },
  async prompt(request) {
    calls.prompt.push(request)
    if (request.content?.[0]?.text?.includes('群聊插话判断器')) {
      const sessionId = request.sessionId
      setTimeout(() => {
        const onEvent = listeners.get('session/event')
        onEvent({ id: sessionId }, { type: 'assistant/message', data: { message: { content: [{ type: 'text', text: '[[join: 2]]\n这个话题值得接一句' }] } } })
        onEvent({ id: sessionId }, { type: 'turn/end', data: { reason: 'success' } })
      }, 10)
      return { accepted: true }
    }
    if (failNextPrompt) {
      failNextPrompt = false
      throw new Error('prompt backend down')
    }
    return { accepted: true }
  },
}

const ctx = {
  effect(fn, label) {
    const dispose = fn()
    disposers.push({ dispose, label })
  },
  on(event, handler) {
    listeners.set(event, handler)
  },
  inject(_services, callback) {
    callback({ sessionController: controller, effect: ctx.effect })
  },
}

process.env.DSH_HOME = dataDir
apply(ctx, {
  port, token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'state.json'),
  approvalTimeoutMs: 400,
  approvalDefault: 'allow',
  modelProvider: 'prov',
  model: 'mod',
})

const auth = { 'x-bridge-token': token, 'content-type': 'application/json' }
const url = `http://127.0.0.1:${port}`
const get = (path, init) => fetch(url + path, { ...init, headers: auth })
const post = (path, body) => get(path, { method: 'POST', body: JSON.stringify(body) }).then(async r => ({ status: r.status, body: await r.json() }))

let health
for (let attempt = 0; attempt < 40; attempt += 1) {
  try {
    health = await get('/health').then(r => r.json())
    break
  } catch {
    await delay(50)
  }
}
check(health?.ok === true, 'health answers')

// ── L-02: selectModel / persona failures are retried, not marked as done ──
failNextPrompt = true
const failedInbound = await post('/inbound', { convKey: 'group:ga', text: '第一条', persona: '人设X' })
check(failedInbound.body?.ok !== true, 'L-02: failing prompt surfaces as a failed inbound')
const retryInbound = await post('/inbound', { convKey: 'group:ga', text: '第二条', persona: '人设X' })
check(retryInbound.body?.ok === true, 'L-02: retry inbound succeeds')
check(calls.selectModel === 2, 'L-02: selectModel retried after failure')
const retryPrompt = calls.prompt.at(-1)
check(retryPrompt.content[0].text.includes('人设X'), 'L-02: persona retried after the failed prompt')
await post('/inbound', { convKey: 'group:ga', text: '第三条', persona: '人设X' })
check(!calls.prompt.at(-1).content[0].text.includes('人设X'), 'L-02: persona not repeated once delivered')
check(calls.selectModel === 2, 'L-02: selectModel not repeated once pinned')

// ── H-12: an unmapped agent must never borrow another session's stream ──
const onEvent = listeners.get('session/event')
const onStream = listeners.get('agent/assistant-stream')
check(typeof onStream === 'function', 'agent/assistant-stream listener registered')
const sessionA = retryInbound.body.sessionId
onEvent({ id: sessionA }, { type: 'turn/start', data: { turn: 1 } })
const inboundB = await post('/inbound', { convKey: 'group:gb', text: '另一个群' })
const sessionB = inboundB.body.sessionId
onEvent({ id: sessionB }, { type: 'turn/start', data: { turn: 1 } })
const beforeLeak = await get('/pull?since=0&wait=100').then(r => r.json())
onStream({ agent: { id: 'unknown-agent' }, frame: { type: 'chunk', chunk: { type: 'text-delta', text: 'LEAK' } } })
const afterLeak = await get(`/pull?since=${beforeLeak.cursor}&wait=300`).then(r => r.json())
check(!afterLeak.events.some(event => event.type === 'stream' && String(event.text ?? '').includes('LEAK')), 'H-12: unmapped agent stream is skipped, not guessed onto the newest session')
check(afterLeak.events.filter(event => event.type === 'stream').length === 0, 'H-12: no stream event at all for an unmapped agent')
// Identity-mapped deltas (agent.id == session.id) route to their own conversation only.
const delta = (id, text) => onStream({ agent: { id }, frame: { type: 'chunk', chunk: { type: 'text-delta', text } } })
delta(sessionA, 'A增量')
delta(sessionB, 'B增量一')
delta(sessionB, 'B增量二')
const afterMapped = await get(`/pull?since=${afterLeak.cursor}&wait=500`).then(r => r.json())
const mappedStreams = afterMapped.events.filter(event => event.type === 'stream')
check(mappedStreams.length === 3 && mappedStreams.every(event => event.final === false), 'H-12: identity-mapped deltas are relayed')
const aStreams = mappedStreams.filter(event => event.text.includes('A增量'))
const bStreams = mappedStreams.filter(event => event.text.includes('B增量'))
check(aStreams.length === 1 && aStreams[0].convKey === 'group:ga', 'H-12: session A delta stays in group:ga')
check(bStreams.length === 2 && bStreams.every(event => event.convKey === 'group:gb'), 'H-12: concurrent session B deltas stay in group:gb, no cross-talk')
// Same-session deltas accumulate and flush once when the turn ends without a message.
onEvent({ id: sessionB }, { type: 'turn/end', data: { reason: 'success' } })
const afterFlush = await get(`/pull?since=${afterMapped.cursor}&wait=500`).then(r => r.json())
check(afterFlush.events.some(event => event.type === 'stream' && event.final === true && event.convKey === 'group:gb' && event.text === 'B增量一B增量二'), 'H-12: same-session deltas accumulate and seal into one segment')
// Final assistant text still travels the normal turn-capture path.
onEvent({ id: sessionA }, { type: 'assistant/message', data: { message: { content: [{ type: 'text', text: '正常回复' }] } } })
onEvent({ id: sessionA }, { type: 'turn/end', data: { reason: 'success' } })
const afterFinal = await get(`/pull?since=${afterFlush.cursor}&wait=1000`).then(r => r.json())
check(afterFinal.events.some(event => event.type === 'reply' && event.convKey === 'group:ga' && event.text === '正常回复'), 'turn capture still delivers the final reply')

// ── H-10: judge session has no store binding; collection must still resolve ──
const judgeStart = Date.now()
const judge = await post('/judge', { convKey: 'group:ga', transcript: '群友A: 今天天气不错\n群友B: 是啊' })
const judgeElapsed = Date.now() - judgeStart
check(judge.body?.ok === true, 'H-10: judge reaches a decision (no 90s timeout)')
check(judge.body?.score === 2 && judge.body?.needReply === true, 'H-10: judge text collected from the unbound session')
check(judgeElapsed < 5000, `H-10: judge resolved fast (${judgeElapsed}ms)`)

// ── M-21: timeout follows approvalDefault; cancelled approvals push no card ──
await get('/pull?since=0&wait=100').then(r => r.json()) // keep botIsListening fresh
const approvalHandler = listeners.get('approval/request')
const beforeTimeout = await get('/pull?since=0&wait=100').then(r => r.json())
const timeoutDecision = await approvalHandler({ agent: { session: { id: sessionA } }, toolName: 'bash', reason: 'test' }, async () => 'delegated')
check(timeoutDecision === 'allowed-once', 'M-21: timeout honours approvalDefault=allow')
const afterTimeout = await get(`/pull?since=${beforeTimeout.cursor}&wait=500`).then(r => r.json())
check(afterTimeout.events.some(event => event.type === 'notice' && event.text.includes('放行')), 'M-21: timeout notice says allowed')

const aborted = new AbortController()
aborted.abort()
const beforeCancel = await get(`/pull?since=${afterTimeout.cursor}&wait=100`).then(r => r.json())
const cancelled = await approvalHandler({ agent: { session: { id: sessionA } }, toolName: 'bash', reason: 'pre-aborted', signal: aborted.signal }, async () => 'delegated')
check(cancelled === 'cancelled', 'M-21: pre-aborted approval resolves cancelled')
const afterCancel = await get(`/pull?since=${beforeCancel.cursor}&wait=300`).then(r => r.json())
check(!afterCancel.events.some(event => event.type === 'approval'), 'M-21: cancelled approval pushes no card')

for (const { dispose } of disposers.reverse()) if (typeof dispose === 'function') dispose()
await delay(100)
console.log(failures.length === 0 ? '\nALL PASS' : `\n${failures.length} FAILED`)
process.exit(failures.length === 0 ? 0 : 1)
