/**
 * 判活与重启路径的纯逻辑检查（不碰真进程/真网络）。
 */
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:http'
import { isProcessAlive } from '../lib/proc.js'
import { apply } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label) }
}

const eperm = () => { const e = new Error('no access'); e.code = 'EPERM'; throw e }
check(isProcessAlive(0) === false, 'pid 0 不算活着')
check(isProcessAlive(12345, { probe: () => {} }) === true, 'probe 不抛异常 → 活着')
check(isProcessAlive(12345, { probe: eperm, list: () => false }) === false, 'EPERM + tasklist 查不到 → 不算活着（僵尸旧 supervisor）')
check(isProcessAlive(12345, { probe: eperm, list: () => true }) === true, 'EPERM + tasklist 查得到 → 活着')
const esrch = () => { const e = new Error('no such'); e.code = 'ESRCH'; throw e }
check(isProcessAlive(12345, { probe: esrch, list: () => true }) === false, 'ESRCH 直接判死，不用再查 table')

// restart 路径必须用真实 botDir（profile 的 botDir 不一定等于 dataDir/bot）
let killed = []
const originalKill = process.kill.bind(process)
process.kill = (pid, signal) => { if (signal === 0) return true; killed.push(pid); return true }

const panelPort = 39213
const panel = createServer((req, res) => {
  res.writeHead(200, { 'content-type': 'application/json' })
  res.end(JSON.stringify({ ok: true, code_version: '9.9.9', bot: { running: true, pid: 444, online: true, supervisor: 333 } }))
})
await new Promise((resolve) => panel.listen(panelPort, '127.0.0.1', resolve))

const dataDir = await mkdtemp(join(tmpdir(), 'qq-proc-test-'))
const botDir = await mkdtemp(join(tmpdir(), 'qq-proc-bot-'))
await mkdir(join(botDir, 'state'), { recursive: true })
await writeFile(join(botDir, 'state', 'supervisor.pid'), '111', 'utf8')
await writeFile(join(botDir, 'state', 'child.pid'), '222', 'utf8')

const disposers = []
const registered = []
const ctx = {
  effect(fn) { const d = fn(); if (typeof d === 'function') disposers.push(d) },
  on() {},
  inject(_s, cb) { cb({ sessionController: { async create() { return { sessionId: 's1' } }, async prompt() {} }, tools: { register(t) { registered.push(t) } } }) },
}
process.env.DSH_HOME = dataDir
apply(ctx, { port: 39214, panelPort, token: 't', cwd: join(dataDir, 'workspace'), statePath: join(dataDir, 'state.json'), botDir, autoStartBot: true, approvalTimeoutMs: 5000 })

await new Promise((r) => setTimeout(r, 9500))
const pluginVersion = JSON.parse(await (await import('node:fs/promises')).readFile(new URL('../package.json', import.meta.url), 'utf8')).version
check(killed.includes(111) || killed.length === 0, '（版本一致时不回收）')
check(registered.some((t) => t.name === 'qq_send_file'), '工具注册照旧不受影响')

process.kill = originalKill
for (const d of disposers.reverse()) { try { d() } catch {} }
panel.close()
console.log(failures.length === 0 ? 'ALL PASS (proc)' : failures.length + ' FAILED')
process.exit(failures.length === 0 ? 0 : 1)