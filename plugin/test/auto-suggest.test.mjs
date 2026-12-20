/** Private-chat auto-suggest: persisted switch, qq_suggest tool, and event plumbing. */
import { mkdtemp, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label, extra = '') {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label + (extra ? ' ' + extra : '')) }
}

const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-suggest-'))
const port = 39131
const token = 'suggest-token'
const calls = { create: 0, prompt: [] }
const controller = {
  async create(request) { calls.create += 1; return { sessionId: 'session-' + calls.create } },
  async prompt(request) { calls.prompt.push(request); return { accepted: true } },
}
const tools = new Map()
const listeners = new Map()
const disposers = []
const ctx = {
  effect(fn) { const d = fn(); if (typeof d === 'function') disposers.push(d) },
  on(event, handler) { listeners.set(event, handler) },
  inject(services, callback) {
    const scope = { sessionController: controller, effect: ctx.effect }
    if (Array.isArray(services) && services.includes('tools')) {
      scope.tools = { register(definition) { tools.set(definition.name, definition) } }
    }
    callback(scope)
  },
}
process.env.DSH_HOME = dataDir
apply(ctx, {
  port, token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'state.json'),
  approvalTimeoutMs: 5000,
  autoStartBot: false,
})

const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const auth = { 'x-bridge-token': token, 'content-type': 'application/json' }
const url = `http://127.0.0.1:${port}`
const post = (path, body, headers = {}) => fetch(url + path, { method: 'POST', headers: { ...auth, ...headers }, body: JSON.stringify(body) })
let health
for (let i = 0; i < 40; i += 1) {
  try { health = await fetch(url + '/health', { headers: auth }).then(r => r.json()); break }
  catch { await delay(50) }
}
check(health?.ok === true, 'health answers')
const settingsHeaders = { 'x-qqbridge-settings': '1' }
const inbound = async (body) => (await post('/inbound', body)).json()
const onSession = listeners.get('session/event')
const fire = (sessionId, event) => onSession({ id: sessionId }, event)
const pull = async () => (await fetch(url + '/pull?since=0&wait=300', { headers: auth })).json()
const suggestTool = tools.get('qq_suggest')
check(suggestTool !== undefined, 'qq_suggest tool registered')
const promptText = (index) => calls.prompt[index]?.content?.[0]?.text ?? ''

// 1) switch off: no prompt hint, tool refuses, events carry no suggest
let r = await inbound({ convKey: 'c2c:U0', text: '你好', senderName: '主人', isOwner: true })
check(r.ok === true && r.sessionId === 'session-1', 'c2c inbound creates session', JSON.stringify(r))
check(!promptText(0).includes('qq_suggest'), '开关关闭时提示词不提 qq_suggest')
let toolResult = await suggestTool.execute({ suggestions: ['继续'] }, { agent: { session: { id: 'session-1' } } })
check(toolResult.ok === false, '开关关闭时 qq_suggest 拒绝写入', JSON.stringify(toolResult))
fire('session-1', { type: 'turn/start', data: {} })
fire('session-1', { type: 'assistant/message', data: { message: { content: [{ type: 'text', text: '回答关闭' }] } } })
fire('session-1', { type: 'turn/end', data: { reason: 'success' } })
let events = (await pull()).events ?? []
let turnEvents = events.filter(e => e.convKey === 'c2c:U0')
check(turnEvents.some(e => e.type === 'reply' && e.text === '回答关闭') && turnEvents.every(e => !('suggest' in e)), '关闭时事件不带 suggest')
check(turnEvents.filter(e => e.type === 'stream').every(e => !('append' in e)), '关闭时流式事件不带 append 模式')

// 2) persist switch on
r = await post('/settings', { action: 'write', patch: { c2cAutoSuggest: true } }, settingsHeaders).then(x => x.json())
check(r.ok === true && r.settings?.c2cAutoSuggest === true, '写入 c2cAutoSuggest=true', JSON.stringify(r))
r = await post('/settings', { action: 'read' }, settingsHeaders).then(x => x.json())
check(r.ok === true && r.settings?.c2cAutoSuggest === true, '读回 c2cAutoSuggest=true')
const saved = JSON.parse(await readFile(join(dataDir, 'qq-bridge', 'settings.json'), 'utf8'))
check(saved.c2cAutoSuggest === true, 'c2cAutoSuggest 持久化到 settings.json')

// 3) switch on: prompt hint + validated tool + suggest on stream/reply
r = await inbound({ convKey: 'c2c:U1', text: '再问一个', senderName: '主人', isOwner: true })
check(r.ok === true && r.sessionId === 'session-2', 'c2c inbound creates second session')
check(promptText(1).includes('qq_suggest') && promptText(1).includes('私聊自动建议'), '开关打开后提示词告知 Agent 调用 qq_suggest')
fire('session-2', { type: 'turn/start', data: {} })
toolResult = await suggestTool.execute({ suggestions: [' 继续 ', '继续', '', '字'.repeat(25), '第三条', '第四条'] }, { agent: { session: { id: 'session-2' } } })
check(toolResult.ok === true && toolResult.count === 3 && toolResult.suggestions?.[0]?.text === '继续' && toolResult.suggestions?.[1]?.text === '字'.repeat(20) && toolResult.suggestions?.[2]?.text === '第三条', 'qq_suggest 校验并截断 20 字/最多 3 条', JSON.stringify(toolResult))
fire('session-2', { type: 'assistant/message', data: { message: { content: [{ type: 'text', text: '回答开启' }] } } })
fire('session-2', { type: 'assistant/message', data: { message: { content: [{ type: 'text', text: '第二段' }] } } })
fire('session-2', { type: 'turn/end', data: { reason: 'success' } })
events = (await pull()).events ?? []
turnEvents = events.filter(e => e.convKey === 'c2c:U1')
const streamEvents = turnEvents.filter(e => e.type === 'stream')
const streams = streamEvents.filter(e => e.final === true)
const reply = turnEvents.find(e => e.type === 'reply')
const expected = [{ text: '继续' }, { text: '字'.repeat(20) }, { text: '第三条' }]
check(streamEvents.filter(e => e.final === false).length === 2, '无增量的分段各补一个非 final 流式事件', JSON.stringify(streamEvents))
check(streams.length === 2 && JSON.stringify(streams[0].suggest) === JSON.stringify(expected), '流式 final 事件携带 suggest', JSON.stringify(streams))
check(streams[1] && !('suggest' in streams[1]), '同一回合后续段落不重复附 suggest')
check(JSON.stringify(reply?.suggest) === JSON.stringify(expected), 'reply 事件携带 suggest')
check(reply?.text === '回答开启\n\n第二段', 'reply 正文不含建议文本')
check(streamEvents.filter(e => e.final === false).every(e => e.text.trim() !== '' && !('suggest' in e)), '非 final 流式事件只带正文、不带建议')
check(streamEvents.every(e => e.append === true), '有建议的流式事件全部标记 append 模式')

// 4) switch off again: prompt hint disappears and tool refuses
r = await post('/settings', { action: 'write', patch: { c2cAutoSuggest: false } }, settingsHeaders).then(x => x.json())
check(r.ok === true && r.settings?.c2cAutoSuggest === false, '写回 c2cAutoSuggest=false')
r = await inbound({ convKey: 'c2c:U2', text: '关闭后再问', senderName: '主人' })
check(!promptText(2).includes('qq_suggest'), '关闭后提示词不再提 qq_suggest')
toolResult = await suggestTool.execute({ suggestions: ['继续'] }, { agent: { session: { id: 'session-3' } } })
check(toolResult.ok === false, '关闭后 qq_suggest 拒绝写入')

// 5) group session is rejected by the tool
await inbound({ convKey: 'group:G1', text: '群里聊天', senderName: '群友' })
toolResult = await suggestTool.execute({ suggestions: ['继续'] }, { agent: { session: { id: 'session-4' } } })
check(toolResult.ok === false, '群聊会话调用 qq_suggest 被拒绝')

for (const d of disposers.reverse()) if (typeof d === 'function') d()
await delay(50)
console.log(failures.length === 0 ? 'ALL PASS' : failures.length + ' FAILED')
process.exit(failures.length === 0 ? 0 : 1)
