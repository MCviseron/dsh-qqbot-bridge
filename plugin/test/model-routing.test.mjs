/**
 * Per-channel model routing (modelGroup / modelC2c):
 *  - unset channel inherits the profile's modelProvider/model/reasoningEffort
 *  - each channel pins its own selection once per Session
 *  - changing a channel re-pins only that channel's sessions on their next message
 *  - clearing back to profile restores the profile selection
 *  - /settings action=catalog proxies the host modelController.catalog()
 */
import { mkdtemp, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label) }
}

const dataDir = await mkdtemp(join(tmpdir(), 'qq-bridge-model-'))
const port = 39103
const token = 'model-token'
const listeners = new Map()
const disposers = []
const pins = []
let pinsCreated = 0
let catalogCalls = 0
const catalog = {
  default: { provider: 'deepseek-account', model: 'deepseek-flash', reasoningEffort: 'low' },
  routableProviders: ['deepseek-account'],
  groups: [{ id: 'deepseek-account', name: 'DeepSeek', models: [
    { id: 'deepseek-flash', name: 'Flash', reasoning: { efforts: [{ id: 'low', name: 'Low' }, { id: 'high', name: 'High' }], defaultEffort: 'low' } },
  ] }],
  failures: [],
}
const controller = {
  async create() { pinsCreated += 1; return { sessionId: 'session-' + pinsCreated } },
  async prompt() { return { accepted: true } },
  async selectModel(request) { pins.push(request); return { ok: true } },
}
const modelController = { async catalog() { catalogCalls += 1; return catalog } }
const ctx = {
  effect(fn) { const dispose = fn(); disposers.push(dispose); return dispose },
  on(event, handler) { listeners.set(event, handler) },
  inject(services, callback) {
    const scope = { controller, sessionController: controller, effect: ctx.effect }
    if (services.includes('modelController')) scope.modelController = modelController
    callback(scope)
  },
}

process.env.DSH_HOME = dataDir
apply(ctx, {
  port, token,
  cwd: join(dataDir, 'workspace'),
  statePath: join(dataDir, 'qq-bridge', 'state.json'),
  approvalTimeoutMs: 4000,
  autoGroup: false,
  modelProvider: 'deepseek-account',
  model: 'deepseek-flash',
  reasoningEffort: 'low',
})

const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const url = 'http://127.0.0.1:' + port
const headers = { 'x-bridge-token': token, 'content-type': 'application/json' }
for (let attempt = 0; attempt < 40; attempt += 1) {
  try { await fetch(url + '/health', { headers }); break } catch { await delay(50) }
}
const post = (path, body, extra) => fetch(url + path, {
  method: 'POST',
  headers: extra ? Object.assign({}, extra, { 'content-type': 'application/json' }) : headers,
  body: JSON.stringify(body),
}).then(async r => ({ status: r.status, body: await r.json() }))
const settingsRead = () => post('/settings', { action: 'read' }, { 'x-qqbridge-settings': '1' }).then(r => r.body)
const settingsWrite = (patch) => post('/settings', { action: 'write', patch }, { 'x-qqbridge-settings': '1' }).then(r => r.body)
const inbound = (convKey, text) => post('/inbound', { convKey, text }).then(r => r.body)

// ── 1. Unset channels inherit the profile selection ──
const first = await settingsRead()
check(first.settings?.modelGroup === undefined && first.settings?.modelC2c === undefined, 'unset channels stay absent so the panel shows follow-profile')
check(first.settings?.modelProfile?.provider === 'deepseek-account' && first.settings?.modelProfile?.model === 'deepseek-flash' && first.settings?.modelProfile?.reasoningEffort === 'low', 'settings expose the read-only profile fallback')
check((await inbound('group:g1', 'hi')).ok === true, 'group inbound ok')
check(pins.length === 1 && pins[0].provider === 'deepseek-account' && pins[0].model === 'deepseek-flash' && pins[0].reasoningEffort === 'low', 'first group message pins profile selection')
await inbound('group:g1', 'again')
check(pins.length === 1, 'unchanged selection is not pinned twice')

// ── 2. Per-channel override ──
const wroteGroup = await settingsWrite({ modelGroup: { provider: 'deepseek-account', model: 'deepseek-pro', reasoningEffort: 'high' } })
check(wroteGroup.ok === true && wroteGroup.settings.modelGroup.model === 'deepseek-pro', 'settings write accepts modelGroup')
check(wroteGroup.settings.modelC2c === undefined, 'writing modelGroup leaves modelC2c unset (follows profile)')
await inbound('group:g1', 'after group change')
check(pins.length === 2 && pins[1].model === 'deepseek-pro' && pins[1].reasoningEffort === 'high', 'group change re-pins the same session on its next message')
await inbound('c2c:u1', 'hello')
check(pins.length === 3 && pins[2].model === 'deepseek-flash' && pins[2].reasoningEffort === 'low', 'c2c session still gets the profile selection')
await settingsWrite({ modelC2c: { provider: 'deepseek-account', model: 'deepseek-lite', reasoningEffort: '' } })
await inbound('c2c:u1', 'after c2c change')
check(pins.length === 4 && pins[3].model === 'deepseek-lite' && !('reasoningEffort' in pins[3]), 'c2c change re-pins only the c2c session (empty effort omitted)')
await inbound('group:g1', 'group untouched')
check(pins.length === 4, 'changing c2c does not re-pin group sessions')

// ── 3. Clearing falls back to profile and re-pins ──
await settingsWrite({ modelGroup: { provider: '', model: '', reasoningEffort: '' } })
await inbound('group:g1', 'back to profile')
check(pins.length === 5 && pins[4].model === 'deepseek-flash' && pins[4].reasoningEffort === 'low', 'clearing modelGroup falls back to the profile selection')

// ── 4. Partial selection (provider chosen, model not yet) must not pin a broken route ──
await settingsWrite({ modelGroup: { provider: 'deepseek-account', model: '', reasoningEffort: '' } })
await inbound('group:g1', 'partial')
check(pins.length === 5, 'provider-only selection is not sent to selectModel')
const partialRead = await settingsRead()
check(partialRead.settings?.modelGroup?.provider === 'deepseek-account', 'provider-only selection is kept for the UI to finish')

// ── 4b. Saving an unrelated switch must not freeze the profile into settings.json ──
await settingsWrite({ modelGroup: { provider: '', model: '', reasoningEffort: '' } })
await settingsWrite({ approvalTimeoutMs: 25000 })
const rawAfterSwitch = JSON.parse(await (await import('node:fs/promises')).readFile(join(dataDir, 'qq-bridge', 'settings.json'), 'utf8'))
check(rawAfterSwitch.modelGroup?.provider === '', 'unset channel stays unset after saving another switch')
check(rawAfterSwitch.modelC2c?.model === 'deepseek-lite', 'unrelated save keeps explicit channel value')

// ── 5. Catalog proxy ──
const cat = await post('/settings', { action: 'catalog' }, { 'x-qqbridge-settings': '1' })
check(cat.body.ok === true && cat.body.catalog?.groups?.[0]?.id === 'deepseek-account' && catalogCalls === 1, 'catalog action proxies modelController.catalog')

// ── 6. Invalid patch is ignored, values persisted to settings.json ──
await settingsWrite({ modelC2c: 'nonsense' })
const afterJunk = await settingsRead()
check(afterJunk.settings?.modelC2c?.model === 'deepseek-lite', 'non-object model patch is ignored')
const saved = JSON.parse(await (await import('node:fs/promises')).readFile(join(dataDir, 'qq-bridge', 'settings.json'), 'utf8'))
check(saved.modelGroup?.provider === '' && saved.modelC2c?.model === 'deepseek-lite', 'model routing persists in settings.json')

for (const dispose of disposers.reverse()) if (typeof dispose === 'function') dispose()
await delay(100)
console.log(failures.length === 0 ? '\nALL PASS' : `\n${failures.length} FAILED`)
process.exit(failures.length === 0 ? 0 : 1)
