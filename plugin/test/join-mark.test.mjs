/** Tolerant join marker parser used by the Plan-B judge. */
import { parseJoinMark } from '../lib/index.js'

const failures = []
function check(condition, label) {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label) }
}

const variants = ['[[join:2]]', '[[join: 2)]]', '[[join:2)]', '[[join：2）]]', '[[join 2]]', '[[join:2]', '[[join:2))]]']
for (const raw of variants) {
  const parsed = parseJoinMark(raw + '\n想接一句')
  check(parsed.score === 2 && parsed.text === '想接一句', raw + ' -> score 2')
}
check(parseJoinMark('[[join:0]]\n太像私聊').score === 0, 'score 0 stays silent')
check(parseJoinMark('REPLY\n理由').score === null, 'legacy REPLY still unscored')
const normal = '正常聊天提到 join 不是标记'
const parsedNormal = parseJoinMark(normal)
check(parsedNormal.score === null && parsedNormal.text === normal, 'normal text untouched')
check(parseJoinMark('[[join:5]]').score === null, 'out-of-range score is not accepted')

console.log(failures.length === 0 ? 'ALL PASS' : failures.length + ' FAILED')
process.exit(failures.length === 0 ? 0 : 1)