/** Startup auto-upgrade of the one-click installed bot copy. */
import { readFileSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Installer, compareVersions, venvPython } from '../lib/install.js'

const currentVersion = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
let failures = 0
function check(cond, label, extra = '') {
  console.log((cond ? 'ok   ' : 'FAIL ') + label + (!cond && extra ? ' ' + extra : ''))
  if (!cond) failures += 1
}

async function makeSource() {
  const dir = join(await mkdtemp(join(tmpdir(), 'qq-auto-src-')), 'bot')
  await mkdir(join(dir, 'panels'), { recursive: true })
  await writeFile(join(dir, 'main.py'), 'print("new code")\n')
  await writeFile(join(dir, 'panel.py'), 'print("new panel")\n')
  await writeFile(join(dir, 'panels', 'p.txt'), 'asset\n')
  await writeFile(join(dir, '.env'), 'APPSECRET=dev-only\n')
  await writeFile(join(dir, 'config.json'), '{"appid":"dev-only"}')
  await writeFile(join(dir, '.env.example'), 'APPID=\n')
  return dir
}

const calls = []
async function fakeRun(command, args, options = {}) {
  calls.push([command, ...args].join(' '))
  if (args.includes('-c') && args.some((a) => a.includes('sys.version_info'))) return '3.12\n'
  if (args.includes('venv')) {
    const venvDir = args[args.indexOf('venv') + 1]
    const py = venvPython(venvDir)
    await mkdir(dirname(py), { recursive: true })
    await writeFile(py, '', 'utf8')
    return ''
  }
  options.onText?.('pip output\n')
  return ''
}

async function prepare({ marker, main }) {
  const dataDir = await mkdtemp(join(tmpdir(), 'qq-auto-home-'))
  const botDir = join(dataDir, 'bot')
  await mkdir(botDir, { recursive: true })
  await writeFile(join(botDir, 'main.py'), main)
  await writeFile(join(botDir, '.bridge-version'), marker + '\n')
  await writeFile(join(dataDir, 'install.json'), JSON.stringify({ botDir, pythonPath: venvPython(join(dataDir, 'venv')) }))
  return { dataDir, botDir }
}

// 1) older installed copy -> full upgrade, including deps + launch
const source = await makeSource()
let launched = 0
let { dataDir, botDir } = await prepare({ marker: '0.7.4', main: 'old code\n' })
let inst = new Installer({ dataDir, sourceDir: source, version: currentVersion, run: fakeRun, log: () => {}, launch: async () => { launched += 1; return 1 } })
let res = await inst.upgradeIfStale({ bridgeToken: 't' })
check(res.updated === true && res.previous === '0.7.4' && res.version === currentVersion, '旧版副本触发升级', JSON.stringify(res))
check((await readFile(join(botDir, 'main.py'), 'utf8')).includes('new code'), '升级后代码为新版')
check((await readFile(join(botDir, '.bridge-version'), 'utf8')).trim() === currentVersion, '版本标记更新')
check(calls.some((c) => c.includes('pip install') && c.includes('viseron-qqbotpy>=0.5.0')), '升级时按 requirements 执行 pip install')
check(launched === 1, '升级后调用 launch')
const callsAfterUpgrade = calls.length
res = await inst.upgradeIfStale({ bridgeToken: 't' })
check(res.updated === false && res.current === true && res.reason === 'current', '最新版再次检查跳过', JSON.stringify(res))
check(calls.length === callsAfterUpgrade && launched === 1, '跳过时不重复 pip/launch')

// 2) same version but different code -> upgrade
;({ dataDir, botDir } = await prepare({ marker: currentVersion, main: 'old same-version code\n' }))
let launched2 = 0
inst = new Installer({ dataDir, sourceDir: source, version: currentVersion, run: fakeRun, log: () => {}, launch: async () => { launched2 += 1; return 2 } })
res = await inst.upgradeIfStale({})
check(res.updated === true && res.previous === currentVersion, '同版本但代码不一致也触发升级', JSON.stringify(res))
check((await readFile(join(botDir, 'main.py'), 'utf8')).includes('new code') && launched2 === 1, '代码被覆盖并 launch')

// 3) installed newer -> never downgrade
;({ dataDir, botDir } = await prepare({ marker: '9.9.9', main: 'future code\n' }))
let launched3 = 0
const before = calls.length
inst = new Installer({ dataDir, sourceDir: source, version: currentVersion, run: fakeRun, log: () => {}, launch: async () => { launched3 += 1; return 3 } })
res = await inst.upgradeIfStale({})
check(res.updated === false && res.reason === 'installed-newer', '副本版本更高时不回退', JSON.stringify(res))
check((await readFile(join(botDir, 'main.py'), 'utf8')).includes('future code') && calls.length === before && launched3 === 0, ' newer 副本不被覆盖/不重装')

// 4) not one-click installed -> skip
const noInstall = await mkdtemp(join(tmpdir(), 'qq-auto-noinstall-'))
inst = new Installer({ dataDir: noInstall, sourceDir: source, version: currentVersion, run: fakeRun, log: () => {}, launch: async () => { launched += 1; return 4 } })
res = await inst.upgradeIfStale({})
check(res.updated === false && res.reason === 'not installed', '未一键安装不自动安装', JSON.stringify(res))

// 5) manual start() still runs full install even when current
;({ dataDir, botDir } = await prepare({ marker: currentVersion, main: 'old same-version code\n' }))
let launched5 = 0
const before5 = calls.length
inst = new Installer({ dataDir, sourceDir: source, version: currentVersion, run: fakeRun, log: () => {}, launch: async () => { launched5 += 1; return 5 } })
await inst.upgradeIfStale({})
const callsAfterAuto = calls.length
const started = inst.start({})
check(started.started === true, '手动 start 仍启动')
for (let i = 0; i < 100 && !inst.state().done; i += 1) await new Promise((r) => setTimeout(r, 20))
check(inst.state().succeeded === true, '手动安装完成')
check(launched5 === 2 && calls.length > callsAfterAuto && calls.some((c) => c.includes('pip install')), '手动入口仍重跑 pip/launch（即使已是最新）')

check(compareVersions('0.7.4', '0.7.4') === 0 && compareVersions('0.7.3', '0.7.4') < 0 && compareVersions('0.8.0', '0.7.4') > 0, '版本比较正确')
const hostSource = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'lib', 'index.js'), 'utf8')
check(hostSource.includes('startupUpgradeChecked') && hostSource.includes('installer.upgradeIfStale('), 'DSH 启动 ensureBot 心跳调用自动升级')
check(hostSource.includes('restarting supervisor') && hostSource.includes('spawnSupervisor(nextPython, nextBot, true)'), '升级后自动重启守护进程')
check(hostSource.includes('installer.start({'), '手动 /install 接口仍走 start 完整安装')

console.log(failures === 0 ? 'ALL PASS' : failures + ' FAILED')
process.exit(failures === 0 ? 0 : 1)
