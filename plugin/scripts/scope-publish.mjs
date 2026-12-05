#!/usr/bin/env node
// 发布时把 bundle patch 的条目名与浏览器半身的注册 id 改成 scoped 包名。
// 仓库里保持裸名 dsh-qq-bridge：本机 link 安装用裸名；npm 上装的是
// @mcviseron/dsh-qq-bridge，两者的 profile node_modules 里能解析的名字不同，
// 名字对不上时 DSH 会让该条目的配置静默落空（插件用默认配置跑）。
import { readFileSync, writeFileSync } from 'node:fs'

const SCOPED = '@mcviseron/dsh-qq-bridge'
const BARE = 'dsh-qq-bridge'

const edits = [
  { file: 'cordis.patch.yml', from: `name: '${BARE}'`, to: `name: '${SCOPED}'` },
  { file: 'lib/client.js', from: `id: "${BARE}",`, to: `id: "${SCOPED}",` },
]

for (const edit of edits) {
  const before = readFileSync(edit.file, 'utf8')
  if (before.includes(edit.to)) {
    console.log(`${edit.file}: already scoped`)
    continue
  }
  if (!before.includes(edit.from)) {
    console.error(`${edit.file}: expected ${edit.from} not found`)
    process.exit(1)
  }
  writeFileSync(edit.file, before.replace(edit.from, edit.to))
  console.log(`${edit.file}: ${edit.from} -> ${edit.to}`)
}
