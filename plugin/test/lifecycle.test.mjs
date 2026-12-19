/** DSH lifecycle helpers: parked bots must be started; --start forces desired_running. */
import { mkdtemp, mkdir, readFile, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { botNeedsStart, supervisorArgs, writeStopMarker, DEFAULT_CONFIG } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log(`ok   ${label}`)
  else {
    failures.push(label)
    console.log(`FAIL ${label}`)
  }
}

check(DEFAULT_CONFIG.autoStartBot === true, 'DSH owns the bot process by default')
check(botNeedsStart({ bot: { running: false, desired: true } }), 'parked bot needs a start')
check(botNeedsStart({ bot: { running: true, desired: false } }), 'desired=false needs a forced start')
check(!botNeedsStart({ bot: { running: true, desired: true } }), 'healthy running bot is left alone')
check(supervisorArgs(true).includes('--start'), 'DSH startup uses --start')
check(!supervisorArgs(true).includes('--supervise'), '--start and --supervise are mutually exclusive')
check(supervisorArgs(false).includes('--supervise'), 'manual restart keeps --supervise')

const botDir = await mkdtemp(join(tmpdir(), 'qq-lifecycle-'))
await mkdir(join(botDir, 'state'), { recursive: true })
await writeFile(join(botDir, 'config.json'), JSON.stringify({ desired_running: true, other: 1 }), 'utf8')
check(writeStopMarker(botDir) === true, 'writeStopMarker creates stop.flag')
const parked = JSON.parse(await readFile(join(botDir, 'config.json'), 'utf8'))
check(parked.desired_running === false && parked.other === 1, 'writeStopMarker parks the bot without dropping other keys')
check((await readFile(join(botDir, 'state', 'stop.flag'), 'utf8')).trim() === 'stop', 'stop.flag carries the park signal')

console.log(failures.length === 0 ? 'ALL PASS' : `${failures.length} FAILED`)
process.exit(failures.length === 0 ? 0 : 1)
