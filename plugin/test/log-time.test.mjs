/** Local-time log timestamp with offset. */
import { formatLocalTimestamp } from '../lib/index.js'

let failures = 0
const check = (c, l) => { if (c) console.log('ok   ' + l); else { failures += 1; console.log('FAIL ' + l) } }
const now = new Date()
const stamp = formatLocalTimestamp(now)
check(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}$/.test(stamp), 'timestamp has local offset and no Z: ' + stamp)
check(!stamp.endsWith('Z'), 'not UTC Z suffix')
check(Date.parse(stamp) === now.getTime(), 'same instant as Date')
check(formatLocalTimestamp(new Date(0)).endsWith(stamp.slice(-6)), 'same local offset on another date')
console.log(failures === 0 ? 'ALL PASS' : failures + ' FAILED')
process.exit(failures === 0 ? 0 : 1)
