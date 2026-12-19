/**
 * Chat-history image attribution/numbering in the plugin:
 *   - per-message markers match actually delivered image parts
 *   - history stores unnumbered markers and renders them continuously (1,2,3...)
 *   - invalid media types never consume a number
 *   - foreign-owned (quoted) images keep the owner suffix
 */
import { mkdtemp } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label, extra = '') {
  if (condition) console.log(`ok   ${label}`)
  else {
    failures.push(label)
    console.log(`FAIL ${label}${extra ? ' ' + extra : ''}`)
  }
}

const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-image-'))
const port = 39127
const token = 'image-token'
const calls = { create: 0, prompt: [] }
const controller = {
  async create(request) {
    calls.create += 1
    if (typeof request.cwd !== 'string' || request.cwd === '') throw new Error('cwd missing')
    return { sessionId: `session-${calls.create}` }
  },
  async prompt(request) {
    calls.prompt.push(request)
    return { accepted: true }
  },
}

let qqHistory
const listeners = new Map()
const disposers = []
const ctx = {
  effect(fn, label) {
    const dispose = fn()
    if (typeof dispose === 'function') disposers.push({ dispose, label })
  },
  on(event, handler) { listeners.set(event, handler) },
  inject(services, callback) {
    const scope = { sessionController: controller, effect: ctx.effect }
    if (Array.isArray(services) && services.includes('tools')) {
      scope.tools = {
        register(definition) {
          if (definition?.name === 'qq_history') qqHistory = definition
        },
        get() { return undefined },
      }
    }
    callback(scope)
  },
}

process.env.DSH_HOME = dataDir
apply(ctx, {
  port,
  token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'state.json'),
  approvalTimeoutMs: 5000,
})

const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const auth = { 'x-bridge-token': token, 'content-type': 'application/json' }
const url = `http://127.0.0.1:${port}`
const post = (path, body) => fetch(url + path, { method: 'POST', headers: auth, body: JSON.stringify(body) })

let health
for (let attempt = 0; attempt < 40; attempt += 1) {
  try {
    health = await fetch(url + '/health', { headers: auth }).then(r => r.json())
    break
  } catch {
    await delay(50)
  }
}
check(health?.ok === true, 'health answers')

const convKey = 'group:image'
const inbound = async (body) => (await post('/inbound', body)).json()
const historyLines = async () => {
  if (qqHistory === undefined) return []
  const result = await qqHistory.execute({ convKey, limit: 100 })
  return Array.isArray(result?.lines) ? result.lines : []
}
const lastPromptText = () => calls.prompt[calls.prompt.length - 1]?.content?.[0]?.text ?? ''
const lastImageParts = () => (calls.prompt[calls.prompt.length - 1]?.content ?? []).filter(part => part.type === 'image')

// 1) 单条纯图片消息：两条图片按实际顺序编号，history 用紧贴冒号格式
const imgA = { mediaType: 'image/png', data: 'AAA' }
const imgB = { mediaType: 'image/png', data: 'BBB' }
let response = await inbound({ convKey, text: '', senderName: '主人（𝒟𝒶𝒾𝓈𝒾）', images: [imgA, imgB] })
check(response.ok === true && response.accepted === true, 'image-only inbound accepted', JSON.stringify(response))
check(lastImageParts().map(part => part.data).join(',') === 'AAA,BBB', 'two image parts delivered in order')
check(lastPromptText().includes('[图片1] [图片2]'), 'current message shows [图片1] [图片2]', lastPromptText().slice(-200))
let lines = await historyLines()
check(lines.some(line => line.includes('主人（𝒟𝒶𝒾𝓈𝒾）:[图片1] [图片2]')),
  'history row keeps sender and tight multi-image colon', JSON.stringify(lines.slice(-2)))

// 2) 下一条文字+图片：历史记录连续编号，当前消息仍按本条实际图片
const imgC = { mediaType: 'image/png', data: 'CCC' }
response = await inbound({ convKey, text: '看这个', senderName: '群友B', images: [imgC] })
check(response.ok === true, 'text+image inbound accepted')
check(lastPromptText().includes('看这个 [图片1]'), 'current message numbers its own single image', lastPromptText().slice(-220))
check(lastPromptText().includes('最近的群聊记录') && lastPromptText().includes('主人（𝒟𝒶𝒾𝓈𝒾）:[图片1] [图片2]'),
  'prompt context keeps the previous numbered row', lastPromptText().slice(-400))
lines = await historyLines()
check(lines.some(line => line.includes('群友B: 看这个 [图片3]')),
  'history numbering continues across messages (3)', JSON.stringify(lines.slice(-2)))

// 3) 非法/空图片被跳过后，编号仍与真正送达的图片严格对齐
response = await inbound({
  convKey,
  text: '',
  senderName: '群友C',
  images: [
    { mediaType: 'image/png', data: '' },
    { mediaType: 'text/plain', data: 'nope' },
    { mediaType: 'image/png', data: 'DDD' },
  ],
})
check(response.ok === true, 'invalid images skipped, valid image accepted')
check(lastImageParts().map(part => part.data).join(',') === 'DDD', 'only the valid image is delivered')
const currentBody = lastPromptText().split('最近的群聊记录')[0]
check(currentBody.includes('[图片1]') && !currentBody.includes('[图片3]'),
  'numbering counts only delivered images', currentBody.slice(-120))
lines = await historyLines()
check(lines.some(line => line.includes('群友C: [图片4]')),
  'history numbering still strictly follows delivered order (4)', JSON.stringify(lines.slice(-2)))

// 4) 引用图片的归属不能被算成当前发送者
response = await inbound({
  convKey,
  text: '看',
  senderName: '群友A',
  images: [{ mediaType: 'image/png', data: 'QUOTE', owner: '主人' }],
  quote: { resolved: true, kind: 'image', author: '主人' },
})
check(response.ok === true, 'quoted-image inbound accepted')
check(lastPromptText().includes('看 [图片1（主人发）]') && lastPromptText().includes('【引用了主人发的一张图片】'),
  'quoted image keeps its real owner in the prompt', lastPromptText().slice(-260))
lines = await historyLines()
check(lines.some(line => line.includes('群友A: 看 [图片5（主人发）]')),
  'quoted image keeps owner in continuous history numbering', JSON.stringify(lines.slice(-2)))

// 5) 合并消息由 bot 提供的 historyLines 逐行记账，历史行不能叠成一行
response = await inbound({
  convKey,
  text: '群友D: 图一 [图片1]\n群友E:[图片2] [图片3]',
  senderName: '群友E',
  images: [
    { mediaType: 'image/png', data: 'E1' },
    { mediaType: 'image/png', data: 'E2' },
    { mediaType: 'image/png', data: 'E3' },
  ],
  historyLines: ['群友D: 图一 [图片1]', '群友E:[图片2] [图片3]'],
})
check(response.ok === true, 'merged historyLines inbound accepted')
lines = await historyLines()
check(lines.some(line => line.includes('群友D: 图一 [图片6]'))
  && lines.some(line => line.includes('群友E:[图片7] [图片8]')),
  'merged rows keep per-message sender and continue numbering', JSON.stringify(lines.slice(-3)))

// 6) contextOnly 只记账、不新建回合
const beforePrompts = calls.prompt.length
response = await inbound({
  convKey,
  text: '',
  contextOnly: true,
  historyLines: ['群友F: [图片1]', '群友G:[图片2] [图片3]'],
})
check(response.ok === true && response.buffered === true && calls.prompt.length === beforePrompts,
  'contextOnly only buffers context', JSON.stringify(response))
lines = await historyLines()
check(lines.some(line => line.includes('群友F: [图片9]'))
  && lines.some(line => line.includes('群友G:[图片10] [图片11]')),
  'contextOnly rows are numbered continuously too', JSON.stringify(lines.slice(-3)))

// 7) 长文本截断时不能把尾部图片编号截掉
const longText = '长'.repeat(260)
response = await inbound({
  convKey,
  text: longText,
  senderName: '群友H',
  images: [
    { mediaType: 'image/png', data: 'L1' },
    { mediaType: 'image/png', data: 'L2' },
  ],
})
check(response.ok === true, 'long text+images accepted')
lines = await historyLines()
const longLine = lines.find(line => line.includes('群友H:')) ?? ''
check(longLine.includes('[图片12]') && longLine.includes('[图片13]'),
  'long text keeps both trailing image markers', longLine.slice(-120))

// 8) plan-B 提示词本体不许进历史
response = await inbound({
  convKey,
  text: '【群里最近的原文】\n[12:00] 群友X: [图片1]',
  senderName: '群友I',
})
check(response.ok === true, 'plan-B prompt inbound accepted')
lines = await historyLines()
check(!lines.some(line => line.includes('【群里最近的原文】')),
  'plan-B prompt itself is not remembered', JSON.stringify(lines.slice(-2)))

for (const { dispose } of disposers.reverse()) if (typeof dispose === 'function') dispose()
await delay(50)
console.log(failures.length === 0 ? 'ALL PASS' : `${failures.length} FAILED`)
process.exit(failures.length === 0 ? 0 : 1)
