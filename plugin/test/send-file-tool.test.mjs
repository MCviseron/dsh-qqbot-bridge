/**
 * qq_send_file 工具：注册、会话归属解析、参数透传、回执/错误传递。
 * 面板（/api/admin）用一个本地假 HTTP 服务顶替，不碰真机器人。
 */
import { mkdtemp } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:http'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log(`ok   ${label}`)
  else { failures.push(label); console.log(`FAIL ${label}`) }
}

const panelCalls = []
const panel = createServer((req, res) => {
  let body = ''
  req.on('data', (chunk) => { body += chunk })
  req.on('end', () => {
    const payload = body === '' ? {} : JSON.parse(body)
    panelCalls.push(payload)
    const reply = payload.path && String(payload.path).includes('rejected')
      ? { ok: false, error: 'platform rejected', code: 400, status: 400, trace_id: 'T-9', file: 'x.png' }
      : { ok: true, message_id: 'MSGID-1', file: 'chart.png', file_type: 1, convKey: payload.convKey }
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify(reply))
  })
})
await new Promise((resolve) => panel.listen(0, '127.0.0.1', resolve))
const panelPort = panel.address().port

const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-sendfile-'))
const port = 39101
const token = 'test-token'

const controller = {
  async create() { return { sessionId: 'session-1' } },
  async prompt() { return { accepted: true } },
}
const registered = []
const toolsService = {
  register(definition) { registered.push(definition); return () => {} },
}
const listeners = new Map()
const disposers = []
const ctx = {
  effect(fn) { const dispose = fn(); disposers.push({ dispose }); },
  on(event, handler) { listeners.set(event, handler) },
  inject(_services, callback) {
    callback({ sessionController: controller, tools: toolsService })
  },
}

process.env.DSH_HOME = dataDir
apply(ctx, {
  port, panelPort, token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'state.json'),
  approvalTimeoutMs: 5000,
})

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const auth = { 'x-bridge-token': token, 'content-type': 'application/json' }
const url = `http://127.0.0.1:${port}`
const get = (path, init) => fetch(url + path, { ...init, headers: auth })

// 等 bridge 起来
for (let attempt = 0; attempt < 40; attempt += 1) {
  try { await get('/health'); break } catch { await delay(50) }
}

const tool = registered.find((item) => item.name === 'qq_send_file')
check(tool !== undefined, 'qq_send_file 已注册')
check(tool !== undefined && Array.isArray(tool.parameters?.required) && tool.parameters.required.includes('path'), '参数声明要求 path')

if (tool !== undefined) {
  // 先绑一个会话：group:g1 -> session-1
  await get('/inbound', { method: 'POST', body: JSON.stringify({ convKey: 'group:g1', text: '在吗' }) }).then((r) => r.json())

  // 1) 不传 convKey：按 exec.agent.session.id 反查会话
  const r1 = await tool.execute({ path: 'D:\\tmp\\chart.png' }, { agent: { session: { id: 'session-1' } } })
  check(r1.ok === true && r1.message_id === 'MSGID-1', '成功回执带回 message_id')
  check(panelCalls.length === 1 && panelCalls[0].action === 'send_file', '面板收到 action=send_file')
  check(panelCalls[0].convKey === 'group:g1', '默认发到 agent 会话对应的 QQ 会话')
  check(panelCalls[0].path === 'D:\\tmp\\chart.png', 'path 原样透传')

  // 2) 显式 convKey 覆盖
  await tool.execute({ path: 'D:\\tmp\\a.png', convKey: 'c2c:u1' }, { agent: { session: { id: 'session-1' } } })
  check(panelCalls[1].convKey === 'c2c:u1', '显式 convKey 可以覆盖当前会话')

  // 3) 平台拒绝：ok=false 且 code/status/trace_id 原样带回
  const r3 = await tool.execute({ path: 'D:\\tmp\\rejected.png' }, { agent: { session: { id: 'session-1' } } })
  check(r3.ok === false, '失败回执 ok=false')
  check(r3.code === 400 && r3.status === 400 && r3.trace_id === 'T-9', '失败回执带 code/status/trace_id')
  check(String(r3.error).includes('platform rejected'), '失败回执保留平台消息')

  // 4) 没有会话上下文也没给 convKey：明确报错而不是瞎发
  const r4 = await tool.execute({ path: 'D:\\tmp\\a.png' }, {})
  check(r4.ok === false && String(r4.error).includes('convKey'), '拿不到会话时明确报错')
  check(panelCalls.length === 3, '拿不到会话时不调用面板')
}

const health = await get('/health').then((r) => r.json())
check(health?.ok === true, 'bridge 仍健康')

for (const { dispose } of disposers.reverse()) if (typeof dispose === 'function') dispose()
await delay(100)
panel.close()
console.log(failures.length === 0 ? '\nALL PASS (send-file tool)' : `\n${failures.length} FAILED`)
process.exit(failures.length === 0 ? 0 : 1)
