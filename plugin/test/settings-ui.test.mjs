/**
 * 设置页的防复发守卫（静态检查 client.js 源码）。
 * 背景：同一个坑踩过三次——把「启用人设」「自动配表情」这类带输入框的开关塞进
 * SWITCHES，导致开关和它的输入框被别的开关拆开；以及表情分区被排到保存按钮之后。
 * 这些断言让 CI 直接红，而不是靠记得。规则说明见 plugin/docs/settings-ui-rules.md
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const source = readFileSync(join(here, '..', 'lib', 'client.js'), 'utf8')
const hostSource = readFileSync(join(here, '..', 'lib', 'index.js'), 'utf8')

const failures = []
function check(condition, label) {
  if (condition) console.log('ok   ' + label)
  else { failures.push(label); console.log('FAIL ' + label) }
}

const switches = (source.match(/const SWITCHES = \[([\s\S]*?)\]/) || [])[1] || ''
check(!switches.includes('persona_enabled'), 'SWITCHES 不含 persona_enabled（否则开关会离开人设输入框）')
check(!switches.includes('sticker_auto'), 'SWITCHES 不含 sticker_auto（表情开关必须在表情包里）')
check(source.includes('key: "persona-enabled"'), '人设分区自带启用人设开关')

const fallback = (source.match(/const FALLBACK = \{([\s\S]*?)\n      \}/) || [])[1] || ''
for (const key of ['sticker_auto', 'sticker_probability', 'sticker_min_gap', 'sticker_recent', 'sticker_blacklist']) {
  check(fallback.includes(key), 'FALLBACK 覆盖 ' + key + '（旧机器人进程下也不会显示空白/关闭）')
}

// 群聊的两个过滤开关：都要能独立切换、都要能读回（旧进程下也不能显示成关着）
check(switches.includes('group_at_only'), 'SWITCHES 含 group_at_only（仅接收@消息）')
check(switches.includes('group_at_cmd_only'), 'SWITCHES 含 group_at_cmd_only（仅接收@指令）')
check(fallback.includes('group_at_cmd_only'), 'FALLBACK 覆盖 group_at_cmd_only')

check(!switches.includes('takeoverAllSessions'), 'SWITCHES 不含 takeoverAllSessions（接管开关必须在自己分区）')
check(fallback.includes('takeoverAllSessions'), 'FALLBACK 覆盖 takeoverAllSessions')
check(fallback.includes('questionChannel'), 'FALLBACK 覆盖 questionChannel')
check(fallback.includes('approvalTimeoutMs'), 'FALLBACK 覆盖 approvalTimeoutMs')

const filterAt = source.indexOf('过滤与目录')
const takeoverAt = source.indexOf('审批与提问')
const stickerAt = source.indexOf('表情包（正文发完再补一张')
const saveAt = source.indexOf('"保存设置"')
const logAt = source.indexOf('运行日志（最近 200 行）')
check(takeoverAt > 0, '存在审批与提问分区')
check(filterAt < takeoverAt && takeoverAt < stickerAt, '分区顺序：过滤与目录 → 审批与提问 → 表情包')
check(stickerAt > 0, '存在表情包分区')
check(stickerAt < saveAt, '表情包分区在保存按钮之前（用户指定）')
check(saveAt < logAt, '运行日志排在保存按钮之后')

// 模型路由：按通道可配，键必须在 FALLBACK 里（宿主旧版本时也不显示空白）
for (const key of ['modelGroup', 'modelC2c']) {
  check(fallback.includes(key), 'FALLBACK 覆盖 ' + key)
}
check(source.includes('modelRow("modelGroup"'), '存在群聊模型控件')
check(source.includes('modelRow("modelC2c"'), '存在私聊模型控件')
const modelAt = source.indexOf('模型路由（按群聊 / 私聊分别指定')
const approvalAt = source.indexOf('审批与提问')
check(modelAt > 0, '存在模型路由分区')
check(modelAt < approvalAt, '分区顺序：模型路由 → 审批与提问')
check(source.includes('action: "catalog"'), '面板向宿主请求模型目录')
check(source.includes('插件 v') && source.includes('setPluginVersion(result.version)'), '设置页右上角显示当前加载的插件版本')
check(hostSource.includes('version: pluginVersion'), '宿主 /settings 回传当前加载的插件版本')
check(fallback.includes('c2cAutoSuggest'), 'FALLBACK 覆盖 c2cAutoSuggest')
check(source.includes('私聊自动建议') && source.includes('savePluginSetting("c2cAutoSuggest"'), '设置页存在私聊自动建议开关')
check(hostSource.includes("'c2cAutoSuggest'") && hostSource.includes('name: "qq_suggest"'), '宿主持久化开关并注册 qq_suggest 工具')

if (failures.length > 0) {
  console.error('\n' + failures.length + ' 项设置页规则被违反，见 plugin/docs/settings-ui-rules.md')
  process.exit(1)
}
console.log('\nALL PASS (settings-ui guards)')
