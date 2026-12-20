/**
 * dsh-qq-bridge — Host half.
 *
 * One QQ conversation (a group or a private chat) owns one DSH Session. This
 * plugin keeps that mapping, turns every inbound QQ message into a Session
 * prompt, captures the assistant text of each finished turn, keeps a rolling
 * transcript of group chatter, and asks the bot owner before a tool needs
 * approval.
 */
import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { appendFile, mkdir } from 'node:fs/promises'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Installer, readInstall, resolveSourceDir } from './install.js'
import { isProcessAlive } from './proc.js'
import { HttpBridge } from './server.js'
import { ConversationStore } from './store.js'

export const name = 'dsh-qq-bridge'

/** Local-time ISO timestamp with numeric offset (e.g. 2026-12-21T03:00:40.123+08:00). */
export function formatLocalTimestamp(date = new Date()) {
  const pad = (value, length = 2) => String(value).padStart(length, '0')
  const offset = -date.getTimezoneOffset()
  const sign = offset >= 0 ? '+' : '-'
  const minutes = Math.abs(offset)
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}${sign}${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`
}

/** Fields a profile patch may override; everything else is fixed policy. */
export const DEFAULT_CONFIG = {
  enabled: true,
  host: '127.0.0.1',
  port: 39061,
  panelPort: 39062,
  token: '',
  cwd: '',
  statePath: '',
  approvalTimeoutMs: 150000,
  // 关（默认）= 只接管 QQ 会话，其它会话的审批/提问回落 GUI；开 = 全部会话都投到主人私聊
  takeoverAllSessions: false,
  c2cAutoSuggest: false,
  approvalDefault: 'reject',
  contextLines: 30,
  argumentPreviewChars: 600,
  quoteContextChars: 300,
  historyMax: 200,
  autoGroup: true,
  // 这些路径不能写死某台机器：留空则用插件数据目录，或由「一键安装」写下的 install.json 提供
  autoGroupRoot: '',
  streamEnabled: true,
  streamIntervalMs: 250,
  autoStartBot: true,
  botDir: '',
  pythonPath: '',
  modelProvider: '',
  model: '',
  reasoningEffort: '',
}

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
const JOIN_MARK_SOURCE = '\\[\\[\\s*join\\s*[:：]?\\s*([0-3])\\s*(?:[)）]\\s*)*\\]{1,2}'
const JOIN_MARK_RE = new RegExp(JOIN_MARK_SOURCE, 'i')
const JOIN_MARK_GLOBAL_RE = new RegExp(JOIN_MARK_SOURCE, 'gi')

/** Tolerant parse for model-written join markers (e.g. [[join:2]], [[join:2)]]). */
export function parseJoinMark(text) {
  const raw = String(text ?? '')
  const match = raw.match(JOIN_MARK_RE)
  if (match === null) return { score: null, text: raw }
  return { score: Number(match[1]), text: raw.replace(JOIN_MARK_GLOBAL_RE, '').trim() }
}

/** Supervisor argv for a DSH-owned start (force desired_running on) or a manual restart. */
export function supervisorArgs(forceStart = false) {
  return ['-u', 'main.py', forceStart ? '--start' : '--supervise']
}

/** The panel says the bot is parked or missing: DSH startup must bring it up. */
export function botNeedsStart(statusDoc) {
  const bot = statusDoc?.bot ?? statusDoc
  return bot?.running !== true || bot?.desired === false
}

/** Park the bot and leave a stop flag; the supervisor exits by itself on its next tick. */
export function writeStopMarker(botDir) {
  try {
    const configPath = join(botDir, 'config.json')
    const doc = JSON.parse(readFileSync(configPath, 'utf8'))
    doc.desired_running = false
    writeFileSync(configPath, JSON.stringify(doc, null, 2) + '\n', 'utf8')
  } catch (error) { /* config missing */ }
  try {
    mkdirSync(join(botDir, 'state'), { recursive: true })
    writeFileSync(join(botDir, 'state', 'stop.flag'), 'stop', 'utf8')
    return true
  } catch (error) {
    return false
  }
}

/** SDK suggest_prompt rules: 1~3 non-empty items, each truncated to 20 chars. */
export function normalizeSuggestions(input) {
  const raw = Array.isArray(input) ? input : (typeof input === 'string' ? [input] : [])
  const out = []
  const seen = new Set()
  for (const item of raw) {
    if (out.length >= 3) break
    const value = item !== null && typeof item === 'object' ? item.text : item
    const text = String(value ?? '').replace(/\s+/g, ' ').trim()
    if (text === '') continue
    const clipped = Array.from(text).slice(0, 20).join('').trim()
    if (clipped === '' || seen.has(clipped)) continue
    seen.add(clipped)
    out.push({ text: clipped })
  }
  return out
}

/** Profile config → absolute, defaulted runtime configuration. */
function resolveConfig(raw) {
  const config = { ...DEFAULT_CONFIG, ...(raw ?? {}) }
  const home = typeof process.env.DSH_HOME === 'string' && process.env.DSH_HOME !== ''
    ? process.env.DSH_HOME
    : join(process.cwd(), '.dsh')
  const dataDir = join(home, 'qq-bridge')
  return {
    ...config,
    port: Number(config.port ?? DEFAULT_CONFIG.port),
    approvalTimeoutMs: Number(config.approvalTimeoutMs ?? DEFAULT_CONFIG.approvalTimeoutMs),
    contextLines: Number(config.contextLines ?? DEFAULT_CONFIG.contextLines),
    dataDir,
    cwd: resolve(config.cwd !== '' ? config.cwd : join(dataDir, 'workspace')),
    statePath: config.statePath !== '' ? resolve(config.statePath) : join(dataDir, 'state.json'),
  }
}

/** Text parts of one assistant message, ignoring reasoning and tool calls. */
function textOf(message) {
  const content = message?.content
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  const parts = []
  for (const part of content) {
    if (part === null || typeof part !== 'object') continue
    if (part.type === 'text' && typeof part.text === 'string') parts.push(part.text)
  }
  return parts.join('')
}

/** One-line, length-bounded preview of a text or JSON blob. */
function preview(value, limit) {
  const text = typeof value === 'string' ? value : JSON.stringify(value ?? '')
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > limit ? `${flat.slice(0, limit)}…` : flat
}

const IMG_MARK_RE = /\[图片(?:\d+)?(?:（([^）]*)发）)?\]/g
const IMG_MARK_TEST = /\[图片(?:\d+)?(?:（[^）]*发）)?\]/

/** Numbered markers for the images actually delivered with this model call. */
function imageMarksFor(delivered, senderName) {
  return delivered.map((image, index) => {
    const owner = typeof image?.owner === 'string' ? image.owner.trim() : ''
    return owner !== '' && owner !== senderName
      ? `[图片${index + 1}（${owner}发）]`
      : `[图片${index + 1}]`
  }).join(' ')
}

/** 'sender: body', with a tight colon for an image-only multi-image row. */
function formatSpeakerLine(sender, body) {
  const who = sender || '群友'
  const text = String(body ?? '').trim()
  const marks = text.match(IMG_MARK_RE) ?? []
  const onlyMarks = marks.length > 0 && text.replace(IMG_MARK_RE, '').trim() === ''
  if (onlyMarks && marks.length > 1) return `${who}:${text}`
  return text === '' ? `${who}:` : `${who}: ${text}`
}

/** Keep image markers ahead of the bot's sticker hint. */
function placeImageMarks(text, marks) {
  if (marks === '') return text
  const hints = ['（想发个表情包时', '（表情会由机器人按语境自己补一张']
    .map(hint => text.indexOf(hint))
    .filter(pos => pos >= 0)
  if (hints.length === 0) return text.trim() === '' ? marks : `${text} ${marks}`
  const at = Math.min(...hints)
  const head = text.slice(0, at).trimEnd()
  const tail = text.slice(at)
  return head === '' ? `${marks}\n${tail}` : `${head} ${marks}\n${tail}`
}

/** History stores image presence without an index; the transcript numbers it later. */
function unnumberImageMarks(text) {
  return String(text ?? '').replace(IMG_MARK_RE, (_hit, owner) => {
    const who = typeof owner === 'string' ? owner.trim() : ''
    return who === '' ? '[图片]' : `[图片（${who}发）]`
  })
}

/** Number markers across a rendered transcript, continuing across lines. */
function numberImageLines(lines) {
  let index = 0
  return (lines ?? []).map(line => String(line ?? '').replace(/\[图片(?:（([^）]*)发）)?\]/g, (_hit, owner) => {
    index += 1
    const who = typeof owner === 'string' ? owner.trim() : ''
    return who === '' ? `[图片${index}]` : `[图片${index}（${who}发）]`
  }))
}

export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)
  const logPath = join(dirname(config.statePath), 'bridge.log')

  const log = (message) => {
    console.log(`[dsh-qq-bridge] ${message}`)
    void appendFile(logPath, `${formatLocalTimestamp()} ${message}\n`, 'utf8').catch(() => {})
  }

  if (config.enabled === false) {
    log('disabled by config')
    return
  }

  const store = new ConversationStore(config.statePath)
  const bridge = new HttpBridge({ host: config.host, port: config.port, token: config.token, log })
  /** @type {{ sessionController?: any, modelController?: any }} */
  const host = {}
  /** Live per-session turn capture: sessionId → { texts, tools }. */
  const turns = new Map()
  /** Recent group chatter per conversation, so a mention carries context. */
  const contexts = new Map()
  /** Truncated tool arguments per "sessionId:callId", shown in approvals. */
  const callArguments = new Map()
  /** Pending approval questions: approvalId → finish(outcome). */
  const approvals = new Map()
  /** Sessions this process applied a model selection to: sessionId → pinned selection signature. */
  const selected = new Map()
  // 每个 Session 只塞一次人设：新会话、以及 /新会话|/分组 这类由 rebind 建出来的会话
  // 都算「没收到过」，否则 rebind 建完再发消息时 freshSession 已是 false，人设永远不生效。
  const personaSent = new Set()

  // 拉起机器人 supervisor。Windows 上必须完全没有控制台窗口：
  // python.exe 是控制台程序，detached 时 CREATE_NO_WINDOW 会被忽略，用户就会看到黑窗、
  // 关掉窗等于把机器人杀了。所以优先用 pythonw.exe（GUI 子系统，没有控制台可弹）；
  // pythonw 下 sys.stdout 是 None 会让 print 抛错，因此用 pipe 接管输出写进这里。
  // 机器人进程是旧代码时，/api/config 里没有新加的键（面板就会显示"关闭 + 空白"）。
  // 所以代码一更新就重启一次机器人，让新代码与新配置键生效。
  // 真正跑着的机器人目录：profile 里配的 botDir 优先，其次 install.json 的安装目录，
  // 最后才是 dataDir/bot（一键安装的默认）。之前只认 dataDir/bot：独立构建的机器
  // （botDir 指向仓库）读不到 pid，recycling 就永远空转。
  const resolveBotDir = async () => {
    try {
      const installed = await readInstall(config.dataDir)
      if (typeof installed?.botDir === 'string' && installed.botDir !== '') return installed.botDir
    } catch (error) { /* 读不到 install.json 就回落 config.botDir */ }
    if (typeof config.botDir === 'string' && config.botDir !== '') return config.botDir
    return join(config.dataDir, 'bot')
  }

  // Only processes this plugin instance started or adopted are killed on DSH dispose.
  const managedPids = new Set()
  let startupUpgradeChecked = false

  const resolveBotDirSync = () => {
    const fsSync = requireFsSync()
    try {
      const installed = JSON.parse(fsSync.readFileSync(join(config.dataDir, 'install.json'), 'utf8'))
      if (typeof installed?.botDir === 'string' && installed.botDir !== '') return installed.botDir
    } catch (error) { /* no install.json */ }
    return typeof config.botDir === 'string' && config.botDir !== '' ? config.botDir : join(config.dataDir, 'bot')
  }

  const requireFsSync = () => {
    // node:fs named exports are static; this indirection keeps the old call sites tidy.
    return { readFileSync }
  }

  const stopFlagSync = () => {
    if (managedPids.size === 0) return
    writeStopMarker(resolveBotDirSync())
  }

  const killBotPidsSync = () => {
    if (managedPids.size === 0) return
    const fsSync = requireFsSync()
    const botDir = resolveBotDirSync()
    const pids = new Set(managedPids)
    try {
      const pid = Number.parseInt(fsSync.readFileSync(join(botDir, 'state', 'child.pid'), 'utf8').trim(), 10)
      if (Number.isInteger(pid) && pid > 0) pids.add(pid)
    } catch (error) { /* absent */ }
    for (const pid of pids) {
      try {
        process.kill(pid)
        log(`DSH disposed: stopped bot pid ${pid}`)
      } catch (error) {
        if (error !== null && typeof error === 'object' && error.code !== 'EPERM') continue
        log(`DSH disposed: bot pid ${pid} could not be signalled (${error && error.code})`)
      }
    }
  }

  const waitForExit = async (pid, timeoutMs = 8000) => {
    const deadline = Date.now() + timeoutMs
    while (Date.now() < deadline) {
      if (!isProcessAlive(pid)) return true
      await new Promise(resolve => setTimeout(resolve, 150))
    }
    return !isProcessAlive(pid)
  }

  const restartBot = async () => {
    // 必须连 supervisor 一起结束：panel.py 跑在 supervisor 里，/api/manage restart
    // 只重启 child，supervisor 不重启就永远加载旧 panel（表现为只有 today/7d 有数据）。
    // 结束 supervisor+child 后，下一轮 ensureBot 会用新代码重新拉起。
    const fsSync = await import('node:fs')
    const botDir = await resolveBotDir()
    const pids = new Set()
    for (const name of ['supervisor.pid', 'child.pid']) {
      try {
        const pid = Number.parseInt(fsSync.readFileSync(join(botDir, 'state', name), 'utf8').trim(), 10)
        if (Number.isInteger(pid) && pid > 0) pids.add(pid)
      } catch (error) { /* 文件不存在 */ }
    }
    // 面板 /health 自报的 pid 最权威（覆盖 pid 文件过期/换了目录的情况）
    try {
      const response = await fetch(`http://127.0.0.1:${config.panelPort ?? 39062}/health`, { signal: AbortSignal.timeout(3000) })
      if (response.ok) {
        const doc = await response.json()
        for (const pid of [doc?.bot?.supervisor, doc?.bot?.pid]) {
          if (Number.isInteger(pid) && pid > 0) pids.add(pid)
        }
      }
    } catch (error) { /* 面板不可达就按 pid 文件来 */ }
    if (pids.size === 0) log(`bot restart: no pid found under ${botDir}/state (panel unreachable)`)
    for (const pid of pids) {
      try {
        process.kill(pid)
        log(`bot pid ${pid} stopped so the refreshed code can start`)
      } catch (error) {
        if (error !== null && typeof error === 'object' && error.code === 'EPERM') {
          log(`bot pid ${pid} cannot be signalled (EPERM); the orphan guard will retire it`)
        }
        // 其它情况：已经退出
      }
    }
    for (const pid of pids) await waitForExit(pid)
    return false
  }

  // 机器人自己会写 <botDir>/state/{supervisor,child}.pid；这两个还活着就不要再拉一个，
  // 否则两个进程同时连同一个 AppID，一条消息会被回多遍（实测回过 6 条）。
  const botAlreadyRunning = async (botDir) => {
    const fs = await import('node:fs')
    const { join } = await import('node:path')
    const readPid = (name) => {
      try {
        return Number.parseInt(fs.readFileSync(join(botDir, 'state', name), 'utf8').trim(), 10)
      } catch (error) {
        return 0
      }
    }
    const alive = (pid) => isProcessAlive(pid)
    const supervisor = readPid('supervisor.pid')
    if (alive(supervisor)) return supervisor
    // 只有 child 活着说明 supervisor 已经没了：它是孤儿，同样连着 AppID。
    // 此时若也返回它就会"永不重启"（面板没了、新代码也上不来）。先杀掉，让下面重新拉起。
    const orphan = readPid('child.pid')
    if (alive(orphan)) {
      try {
        process.kill(orphan)
        log(`killing orphan bot child pid ${orphan} (no supervisor)`)
      } catch (error) {
        log(`orphan bot child pid ${orphan} cannot be signalled (${error && error.code}); its own guard will retire it`)
      }
    }
    return 0
  }

  const spawnSupervisor = async (pythonPath, botDir, forceStart = false) => {
    const { spawn } = await import('node:child_process')
    const fs = await import('node:fs')
    const { join } = await import('node:path')
    const running = await botAlreadyRunning(botDir)
    if (running !== 0) {
      managedPids.add(running)
      log(`bot already running (pid ${running}); skip spawn`)
      return { pid: running, reused: true }
    }
    let exe = pythonPath
    if (/python\.exe$/i.test(pythonPath)) {
      const pyw = pythonPath.replace(/python\.exe$/i, 'pythonw.exe')
      if (fs.existsSync(pyw)) exe = pyw
    }
    // 子进程的 stdout/stderr 指到一个日志文件句柄：句柄有效（pythonw 下 print 不会因
    // sys.stdout 为 None 崩），父进程退出不会留下断掉的管道，而且 pythonw 没有控制台可弹。
    let fd = -1
    try {
      fs.mkdirSync(config.dataDir, { recursive: true })
      fd = fs.openSync(join(config.dataDir, 'supervisor.log'), 'a')
    } catch (error) {
      fd = -1
    }
    const child = spawn(exe, supervisorArgs(forceStart), {
      cwd: botDir,
      detached: true,
      windowsHide: true,
      stdio: fd >= 0 ? ['ignore', fd, fd] : 'ignore',
    })
    if (fd >= 0) {
      try { fs.closeSync(fd) } catch (error) { /* child 已继承句柄 */ }
    }
    child.on('error', (error) => log(`bot supervisor spawn failed: ${error.message}`))
    if (Number.isInteger(child.pid) && child.pid > 0) managedPids.add(child.pid)
    child.unref()
    return child
  }
  /** Last time the bot long-polled us; approvals go to QQ only while this is fresh. */
  let lastPullAt = 0

  const ready = Promise.all([store.load(), mkdir(config.cwd, { recursive: true }), mkdir(dirname(logPath), { recursive: true })]).catch(error => {
    log(`state init failed: ${error instanceof Error ? error.message : String(error)}`)
  })

  // 一键装机器人环境：找 Python → 建 venv → 装依赖 → 复制随包代码 → 写配置 → 拉起
  const pluginRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
  const pluginVersion = (() => {
    try { return String(JSON.parse(readFileSync(join(pluginRoot, 'package.json'), 'utf8')).version || '') }
    catch (error) { return '' }
  })()
  const installer = new Installer({
    dataDir: config.dataDir,
    version: pluginVersion,
    sourceDir: join(pluginRoot, 'bot'),
    log,
    launch: async (pythonPath, botDir) => {
      const child = await spawnSupervisor(pythonPath, botDir, true)
      log(`bot supervisor spawned after install (pid ${child.pid})`)
      return child.pid
    },
  })
  void installer.load()

  const stripHints = (line) => {
    // the bot appends a sticker hint to the prompt; keep it out of the transcript
    const hints = ['（想发个表情包时', '（表情会由机器人按语境自己补一张']
      .map(hint => line.indexOf(hint))
      .filter(pos => pos >= 0)
    if (hints.length === 0) return line
    return line.slice(0, Math.min(...hints)).trimEnd()
  }

  // Longer per-conversation history (with timestamps) the model can search.
  const history = new Map()
  const stamp = () => {
    const now = new Date()
    return `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`
  }
  const pushHistory = (convKey, line) => {
    const list = history.get(convKey) ?? []
    list.push(`[${stamp()}] ${stripHints(line)}`)
    const cap = Number.isFinite(config.historyMax) ? config.historyMax : 200
    if (list.length > cap) list.splice(0, list.length - cap)
    history.set(convKey, list)
  }

  // One workspace per QQ conversation when auto-grouping is on; falls back to cwd.
  const workspaceFor = async (convKey, overrides) => {
    const enabled = overrides?.autoGroup === undefined ? config.autoGroup === true : overrides.autoGroup === true
    if (!enabled) return config.cwd
    const root = String(overrides?.autoGroupRoot ?? config.autoGroupRoot ?? '').trim()
    // 开关开但未填根分组目录 → 落默认目录；填了才按会话建子目录
    if (root === '') return config.cwd
    const name = convKey.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'qq'
    // 配置的根建不出来（盘符不存在、无权限）就退到数据目录，再不行才回落 cwd：
    // 一路退回 cwd 会让所有会话挤进仓库根，且 auto_group_root 写死盘符时必然踩到。
    for (const candidate of [root, join(config.dataDir, 'auto-group')]) {
      const dir = join(candidate, name)
      try {
        await mkdir(dir, { recursive: true })
        if (candidate !== root) log(`workspace root unusable (${root}); using ${candidate}`)
        return dir
      } catch (error) {
        log(`workspace mkdir failed (${dir}): ${error instanceof Error ? error.message : String(error)}`)
      }
    }
    return config.cwd
  }

  // 会话搬家：优先调用 dsh-edit-file-workspace 的 /move 路由（保留上下文），
  // 失败才退化成"新建会话"（丢上下文）。该路由要求请求来自回环，我们的桥就在本机。
  const moveSessionTo = async (sessionId, targetPath) => {
    let webServer
    try {
      webServer = typeof ctx.get === 'function' ? ctx.get('webServer') : undefined
    } catch (error) {
      webServer = undefined
    }
    const port = webServer && typeof webServer.port === 'number' ? webServer.port : 0
    if (port === 0) return { ok: false, reason: 'webServer 不可用' }
    try {
      const response = await fetch(`http://127.0.0.1:${port}/api/dsh-edit-file-workspace/move`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ sessionId, path: targetPath }),
      })
      const payload = await response.json().catch(() => ({}))
      if (response.ok) return { ok: true, sandbox: payload?.sandbox }
      return { ok: false, reason: payload?.error || ('HTTP ' + response.status) }
    } catch (error) {
      return { ok: false, reason: error instanceof Error ? error.message : String(error) }
    }
  }
  // 把会话挂进目标目录对应的 workspace —— 进程内直调 workspaceRegistry。
  // DSH 0.3.0-rc1 起回环 HTTP 上的插件路由要鉴权（/api/dsh-edit-file-workspace/move → 401），
  // 走 HTTP 的 attach 会静默失败，侧栏就永远显示「未分组」。宿主内能拿到的服务不要绕 HTTP。
  const attachWorkspace = async (sessionId, targetPath) => {
    let registry
    try {
      registry = typeof ctx.get === 'function' ? ctx.get('workspaceRegistry') : undefined
    } catch (error) {
      registry = undefined
    }
    if (registry === undefined || typeof registry.list !== 'function') return { ok: false, reason: 'workspaceRegistry 不可用' }
    try {
      let workspace = typeof registry.resolveByPath === 'function' ? await registry.resolveByPath(targetPath) : undefined
      if (workspace === undefined) workspace = await registry.create(targetPath, basename(targetPath))
      if (workspace === undefined || typeof workspace.attachSession !== 'function') return { ok: false, reason: 'workspace 不支持 attachSession' }
      await workspace.attachSession(sessionId)
      // 一个会话只属于一个 workspace：把还列着它的其它 workspace 摘掉
      for (const other of registry.list()) {
        if (String(other.id) === String(workspace.id)) continue
        const ids = Array.isArray(other.sessionIds) ? [...other.sessionIds].map(String) : []
        if (!ids.includes(String(sessionId)) || typeof other.detachSession !== 'function') continue
        try { await other.detachSession(sessionId) } catch (error) { /* 摘不掉不影响挂载 */ }
      }
      return { ok: true, workspaceId: String(workspace.id) }
    } catch (error) {
      return { ok: false, reason: error instanceof Error ? error.message : String(error) }
    }
  }

  const serviceOf = (name) => {
    try {
      return typeof ctx.get === 'function' ? ctx.get(name) : undefined
    } catch (error) {
      return undefined
    }
  }

  // 绑定的会话是否还真的存在（cold 会话也算）。存储读不到就不下结论——
  // 宁可保留，也不要因为一次读失败就误建新会话。
  const sessionAlive = async (sessionId) => {
    const persistence = serviceOf('sessionPersistence')
    if (persistence === undefined) return true
    const sameId = (value) => {
      const header = value !== null && typeof value === 'object' ? (value.header ?? value) : undefined
      return header !== null && typeof header === 'object' && String(header.id ?? '') === String(sessionId)
    }
    try {
      if (typeof persistence.stat === 'function') return sameId(await persistence.stat(sessionId))
      if (typeof persistence.list === 'function') return (await persistence.list()).some(sameId)
      return true
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      // stat 报「不存在」就当真的没了；其它错误（IO 抖动等）不判死。
      return !/not found|no such|不存在|unknown/i.test(message)
    }
  }

  const samePath = (left, right) => {
    if (left === undefined || right === undefined || left === '' || right === '') return false
    return process.platform === 'win32' ? left.toLowerCase() === right.toLowerCase() : left === right
  }

  // 这个会话当前挂在哪个 workspace（返回其目录）；读不到就当未分组。
  const workspacePathOfSession = (sessionId) => {
    const registry = serviceOf('workspaceRegistry')
    if (registry === undefined || typeof registry.list !== 'function') return undefined
    try {
      for (const workspace of registry.list()) {
        const ids = Array.isArray(workspace.sessionIds) ? [...workspace.sessionIds].map(String) : []
        if (ids.includes(String(sessionId))) return typeof workspace.path === 'string' ? workspace.path : undefined
      }
    } catch (error) { /* 读不到就当未分组 */ }
    return undefined
  }
  // 提问通道：pending 表 + QQ 卡片投递（单题单选；多题/多选下一步）
  const questionPending = new Map()
  const sessionToConv = new Map()
  const askOnQq = async (convKey, id, question, options, target) => {
    const port = Number(config.panelPort) || 39062
    const response = await fetch(`http://127.0.0.1:${port}/api/question`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      // target 是投递目标（gui:xxx 这类标签没有真实会话，需要主人私聊）
      body: JSON.stringify({ convKey, target: target || '', id, question, options }),
    })
    if (!response.ok) throw new Error(`bot question endpoint HTTP ${response.status}`)
  }

  // 问一道题并等 QQ 回执：返回 { id, selected, custom? }。
  // 超时 / abort / 投递失败都会 reject（与旧单题行为一致），由调用方决定整题失败。
  // options 为空 = 自由问答：卡片只提示"直接回复答案"，用户发来的文本走 custom。
  const askOneQuestion = (question, target, convKey, signal) => new Promise((resolveOne, rejectOne) => {
    const pendingId = randomUUID()
    const answerId = String(question?.id ?? question?.questionId ?? '') || '0'
    const options = Array.isArray(question?.options) ? question.options : []
    const labels = options.map((item) => String(item.label ?? item))
    const timeoutMs = Number(config.approvalTimeoutMs) || 150000
    const deadline = setTimeout(() => {
      if (!questionPending.has(pendingId)) return
      questionPending.delete(pendingId)
      const error = new Error("ask_user_question timed out waiting for a QQ answer")
      error.code = "ASK_ABORTED"
      rejectOne(error)
    }, timeoutMs)
    questionPending.set(pendingId, {
      deadline,
      resolve: (answer) => {
        questionPending.delete(pendingId)
        clearTimeout(deadline)
        // 契约：UserQuestionResult = { answers: [{ id, selected: string[], custom? }] }
        // 「其他」：用户直接发消息过来，custom 填消息内容，selected 留空
        const custom = typeof answer?.custom === 'string' ? answer.custom.trim() : ''
        if (custom !== '') {
          resolveOne({ id: answerId, selected: [], custom })
          return
        }
        const index = Number(answer?.index)
        const picked = labels[index]
        resolveOne({ id: answerId, selected: picked === undefined ? [] : [picked] })
      },
    })
    if (signal !== undefined && typeof signal.addEventListener === "function") {
      signal.addEventListener("abort", () => {
        if (!questionPending.has(pendingId)) return
        questionPending.delete(pendingId)
        clearTimeout(deadline)
        const error = new Error("ask_user_question was aborted before the user answered")
        error.code = "ASK_ABORTED"
        rejectOne(error)
      }, { once: true })
    }
    void askOnQq(convKey, pendingId, String(question?.question ?? ''), labels, target).catch((error) => {
      if (!questionPending.has(pendingId)) return
      questionPending.delete(pendingId)
      clearTimeout(deadline)
      rejectOne(error instanceof Error ? error : new Error(String(error)))
    })
  })

  const installQuestionChannel = () => {
    if (typeof ctx.on !== 'function') return () => {}
    const sessionToConv = new Map()
    const refreshMap = async () => {
      try {
        const listed = await bridge.listConversations?.()
        if (Array.isArray(listed?.conversations)) {
          for (const item of listed.conversations) {
            const convKey = String(item.convKey ?? item.key ?? "")
            const sessionId = store.sessionOf(convKey)
            if (sessionId !== undefined) sessionToConv.set(String(sessionId), convKey)
          }
        }
      } catch (error) { /* map stays as-is */ }
    }
    void refreshMap()
    // 官方契约：waterfall answerer 要 { global: true, prepend: true }，
    // 回调返回 Promise<UserQuestionResult>；不是 QQ 会话就 return next()。
    return ctx.on('user-questions/request', async (request, next) => {
      const agentId = String(request?.agent?.id ?? "")
      // store.convOf 是持久化的反查（sessionId → convKey），插件重启也不会丢
      let convKey = sessionToConv.get(agentId) ?? store.convOf(agentId)
      log(`question request: agent=${agentId} conv=${convKey ?? '-'}`)
      const questions = Array.isArray(request?.questions) ? request.questions : []
      if (questions.length === 0) return next()
      log(`question request: ${questions.length} question(s)`)
      // 未映射会话：只有开了"接管所有会话"才接，投到主人私聊
      let target = convKey
      if (convKey === undefined) {
        if (config.takeoverAllSessions !== true) return next()
        target = store.ownerC2c()
        if (target === undefined) {
          log('question takeover skipped: no owner c2c bound yet')
          return next()
        }
        convKey = await sourceLabel(agentId)
      }
      // 一题一问：每题各自 pending + 卡片，全部答完按题序一起返回。
      // 任一题超时 / abort / 投递失败，整体失败（与旧单题行为一致）。
      const answers = []
      for (const question of questions) {
        answers.push(await askOneQuestion(question, target ?? convKey, convKey, request?.signal))
      }
      return { answers }
    }, { global: true, prepend: true })
  }
  // 提示词形状的文本（机器人自己拼的判断/闲聊提示）不许进历史，否则会被当成群友发言回灌给模型
  const looksLikePrompt = (value) => {
    const text = String(value ?? '')
    return text.includes('【闲聊模式】') || text.includes('【群聊插话判断】') || text.includes('【群里最近的原文】')
  }

  const remember = (convKey, line) => {
    if (looksLikePrompt(line)) return
    const list = contexts.get(convKey) ?? []
    const stamped = `[${stamp()}] ${stripHints(line)}`
    list.push(stamped)
    if (list.length > config.contextLines) list.splice(0, list.length - config.contextLines)
    contexts.set(convKey, list)
    pushHistory(convKey, line)
  }

  /** Model-facing preamble: where the message came from and who is speaking. */
  const composePrompt = ({ text, convKey, senderName, isOwner, chime, quote, persona, autoSuggest }) => {
    const isGroup = convKey.startsWith('group:')
    const header = isGroup ? 'QQ 群聊' : 'QQ 单聊'
    const who = isOwner
      ? `${senderName || '主人'}（机器人主人本人：可以远程办公，直接读写工作目录、执行命令、查资料，做完再回答）`
      : `${senderName || '群友'}（普通群友：自然聊天为主；要改文件或跑命令时先说明理由，主人批准后才继续）`
    const recent = numberImageLines(contexts.get(convKey) ?? [])
    const parts = [`[${header}] ${who}：`]
    if (quote !== undefined) {
      // Structured by the bot: text / image / file / other, plus the author when known.
      const who = quote.author || '一条更早的消息'
      const kind = typeof quote.kind === 'string' ? quote.kind : 'text'
      if (quote.resolved === true && kind === 'image') {
        parts.push(`【引用了${who}发的一张图片】`, '')
      } else if (quote.resolved === true && kind === 'file') {
        parts.push(`【引用了${who}发的文件：${String(quote.text ?? '') || '（未命名）'}】`, '')
      } else if (quote.resolved === true && kind === 'other') {
        parts.push(`【引用了${who}发的一条非文本消息】`, '')
      } else if (quote.resolved === true) {
        const limit = Number.isFinite(config.quoteContextChars) ? config.quoteContextChars : 300
        const full = String(quote.text ?? '')
        const cut = full.length > limit
        const quoted = cut ? `${full.slice(0, limit)}…` : full
        parts.push(`【引用了${who}的消息】`, `“${quoted || '（空）'}”`, '')
      } else {
        const hint = quote.author ? `（可能来自${quote.author}）` : ''
        parts.push(`【对方引用了一条我这边看不到内容的消息${hint}】`, '')
      }
    }
    parts.push(text)
    if (isGroup && recent.length > 0) {
      parts.push('', '最近的群聊记录（只作上下文，不必逐条回应）：', ...recent)
    }
    if (chime) {
      parts.push('', '这条不是点名问你，是你自己决定要不要插话：觉得没必要就只回 [NO_REPLY]。')
    }
    parts.push('', isGroup && !isOwner
      ? '（这是群聊：像真人一样回 1~3 句口语。想清楚再说完，不要复述工具过程。）'
      : '（先直接回答，别铺垫；默认简短，需要细节时再用 Markdown 展开。）')
    parts.push('', '（QQ 侧支持 Markdown 渲染：标题/列表/代码块/表格都能用，表情符号可以直接用。要把本地图片或文件发给对方，先把文件写到工作目录里，然后调用 qq_send_file 工具发送（path 传绝对路径）；这样能立刻知道发成功没有。老写法 [[send_file: 绝对路径]] 仍然可用，但拿不到结果。）')
    if (autoSuggest) {
      parts.push('', '（私聊自动建议已开启：在写最终回答前，先调用 qq_suggest 工具提供 1~3 条用户可能继续追问的短句，每条不超过 20 字；工具返回后再写正文，正文里不要提这些建议。）')
    }
    // 人设只在会话的第一条消息里出现一次，之后靠会话历史记住
    if (typeof persona === 'string' && persona.trim() !== '') parts.push('', '人设：', persona.trim())
    return parts.join('\n')
  }

  /** Ask the bot owner, then translate the answer into an approval outcome. */
  const requestDecision = ({ approvalId, convKey, approvalTarget, toolName, reason, argumentPreview, signal }) => new Promise((resolveDecision) => {
    // 已取消的审批不再发卡片
    if (signal?.aborted === true) {
      resolveDecision('cancelled')
      return
    }
    const settle = (outcome) => {
      clearTimeout(timer)
      signal?.removeEventListener?.('abort', onAbort)
      approvals.delete(approvalId)
      resolveDecision(outcome)
    }
    const finish = (outcome) => {
      if (!approvals.has(approvalId)) return
      settle(outcome)
    }
    const timer = setTimeout(() => {
      if (!approvals.has(approvalId)) return
      const outcome = config.approvalDefault === 'allow' ? 'allowed-once' : 'rejected'
      bridge.push({ type: 'notice', convKey, target: approvalTarget, text: `审批超时（${toolName}），已按${outcome === 'allowed-once' ? '放行' : '拒绝'}处理。` })
      log(`approval timeout: ${toolName} → ${outcome}`)
      settle(outcome)
    }, config.approvalTimeoutMs)
    const onAbort = () => finish('cancelled')
    approvals.set(approvalId, finish)
    signal?.addEventListener?.('abort', onAbort, { once: true })
    bridge.push({
      type: 'approval',
      convKey,
      target: approvalTarget,
      approvalId,
      toolName,
      reason,
      argumentPreview,
      expiresAt: Date.now() + config.approvalTimeoutMs,
    })
    log(`approval asked: ${toolName} (${convKey})`)
  })

  /** Ask the Host for its Session list, tolerating builds without a list API. */
  const listSessions = async () => {
    const controller = host.sessionController
    if (controller === undefined) return { source: 'none', sessions: [] }
    for (const method of ['list', 'listSessions', 'listAll', 'all', 'sessions', 'query']) {
      const fn = controller[method]
      if (typeof fn !== 'function') continue
      try {
        const value = await fn.call(controller, {})
        const rows = Array.isArray(value) ? value : (Array.isArray(value?.sessions) ? value.sessions : [])
        return {
          source: method,
          sessions: rows
            .map(row => ({
              id: String(row?.sessionId ?? row?.id ?? ''),
              title: String(row?.title ?? row?.name ?? ''),
              cwd: String(row?.cwd ?? ''),
            }))
            .filter(row => row.id !== ''),
        }
      } catch (error) {
        return { source: method, sessions: [], error: error instanceof Error ? error.message : String(error) }
      }
    }
    return { source: 'unavailable', sessions: [] }
  }

  const markPull = () => { lastPullAt = Date.now() }
  const botIsListening = () => lastPullAt !== 0 && Date.now() - lastPullAt < 45000

  // 审批/提问卡片上的来源：优先用 DSH 会话标题（人读得懂），取不到再回落短 id。
  // 审批/提问卡片上的来源：官方服务 ctx.sessionTitle.get(session) 返回会话标题快照
  // （{ title, seq, ... }）；取不到再回落短 id。
  const titleMissLogged = new Set()
  const titleOf = (sessionId) => {
    const key = String(sessionId || '')
    if (key === '') return ''
    let service
    let store
    try { service = typeof ctx.get === 'function' ? ctx.get('sessionTitle') : undefined } catch (error) { service = undefined }
    try { store = typeof ctx.get === 'function' ? ctx.get('sessions') : undefined } catch (error) { store = undefined }
    const session = store && typeof store.get === 'function' ? store.get(key) : undefined
    if (service !== undefined && session !== undefined && typeof service.get === 'function') {
      try {
        const snapshot = service.get(session)
        const title = String(snapshot?.title ?? snapshot?.value ?? '').trim()
        if (title !== '') return title.slice(0, 24)
      } catch (error) {
        // 服务在、这一条没标题：走回落
      }
    }
    if (!titleMissLogged.has(key)) {
      titleMissLogged.add(key)
      log('session title unavailable for ' + key.slice(0, 12) + ' (sessions=' + (session !== undefined) + ', sessionTitle=' + (service !== undefined) + ')')
    }
    return ''
  }
  const sourceLabel = async (sessionId) => {
    const title = titleOf(sessionId)
    if (title !== '') return title
    return 'gui:' + (String(sessionId || '').replace(/^session-/, '').slice(0, 6) || 'unknown')
  }

  bridge.setOnPull(markPull)

  // 插件自己的开关（接管所有会话 / 提问通道 / 审批超时 / 按通道模型路由）存在 <dataDir>/settings.json，
  // 面板经 /settings 读写。它们不属于机器人配置：写进 bot/config.json 只会得到 unknown，不会生效。
  const SETTINGS_KEYS = new Set(['takeoverAllSessions', 'questionChannel', 'approvalTimeoutMs', 'c2cAutoSuggest'])
  // Per-channel model routing (group / c2c) owned by the settings panel.
  const MODEL_KEYS = new Set(['modelGroup', 'modelC2c'])
  const cleanModelSelection = (value) => {
    if (value === null || typeof value !== 'object') return undefined
    const provider = typeof value.provider === 'string' ? value.provider.trim() : ''
    const model = typeof value.model === 'string' ? value.model.trim() : ''
    const reasoningEffort = typeof value.reasoningEffort === 'string' ? value.reasoningEffort.trim() : ''
    if (provider === '') return { provider: '', model: '', reasoningEffort: '' }
    return { provider, model, reasoningEffort }
  }
  const profileModelSelection = () => {
    const provider = typeof config.modelProvider === 'string' ? config.modelProvider.trim() : ''
    const model = typeof config.model === 'string' ? config.model.trim() : ''
    if (provider === '' || model === '') return undefined
    const reasoningEffort = typeof config.reasoningEffort === 'string' ? config.reasoningEffort.trim() : ''
    return { provider, model, reasoningEffort }
  }
  const EMPTY_MODEL_SELECTION = { provider: '', model: '', reasoningEffort: '' }
  /** Effective model routing for one QQ conversation: panel value first, profile value second. */
  const modelForConv = (convKey) => {
    const explicit = cleanModelSelection(config[convKey.startsWith('group:') ? 'modelGroup' : 'modelC2c'])
    if (explicit !== undefined && explicit.provider !== '' && explicit.model !== '') return explicit
    return profileModelSelection() ?? EMPTY_MODEL_SELECTION
  }
  const settingsFile = () => join(config.dataDir, 'settings.json')
  const readSettingsFromDisk = async () => {
    try {
      const fs = await import('node:fs/promises')
      const saved = JSON.parse(await fs.readFile(settingsFile(), 'utf8'))
      const out = {}
      for (const [key, value] of Object.entries(saved || {})) {
        if (MODEL_KEYS.has(key)) {
          const cleaned = cleanModelSelection(value)
          if (cleaned !== undefined) out[key] = cleaned
          continue
        }
        if (!SETTINGS_KEYS.has(key)) continue
        if (key === 'approvalTimeoutMs') {
          const number = Number(value)
          if (Number.isFinite(number) && number >= 10000) out[key] = number
        } else if (typeof value === 'boolean') {
          out[key] = value
        }
      }
      return out
    } catch (error) {
      return {}
    }
  }
  // Only explicit values live in settings.json: an unset channel must stay unset so
  // it keeps following the profile, and saving an unrelated switch must not freeze
  // the profile's model selection into the file.
  const currentSettings = () => {
    const out = {}
    for (const key of SETTINGS_KEYS) out[key] = config[key]
    for (const key of MODEL_KEYS) {
      const explicit = cleanModelSelection(config[key])
      if (explicit !== undefined) out[key] = explicit
    }
    return out
  }
  // Response view: explicit channel choices as stored (an unset channel stays
  // absent so the panel shows "follow profile"), plus the read-only profile
  // fallback it follows. Never written to disk.
  const effectiveSettings = (values) => {
    const out = Object.assign({}, values)
    out.modelProfile = profileModelSelection() ?? EMPTY_MODEL_SELECTION
    return out
  }
  const saveSettings = async (patch) => {
    const fs = await import('node:fs/promises')
    const merged = Object.assign(currentSettings(), await readSettingsFromDisk())
    for (const [key, value] of Object.entries(patch && typeof patch === 'object' ? patch : {})) {
      if (MODEL_KEYS.has(key)) {
        const cleaned = cleanModelSelection(value)
        if (cleaned !== undefined) merged[key] = cleaned
        continue
      }
      if (!SETTINGS_KEYS.has(key)) continue
      if (key === 'approvalTimeoutMs') {
        const number = Number(value)
        if (!Number.isFinite(number) || number < 10000) continue
        merged[key] = Math.round(number)
      } else if (typeof value === 'boolean') {
        merged[key] = value
      }
    }
    await fs.mkdir(config.dataDir, { recursive: true })
    await fs.writeFile(settingsFile(), JSON.stringify(merged, null, 2), 'utf8')
    for (const [key, value] of Object.entries(merged)) config[key] = value
    log(`plugin settings saved: ${JSON.stringify(merged)}`)
    // The receipt always carries the effective view (unset channel = profile value),
    // while settings.json above keeps only explicit choices.
    return effectiveSettings(merged)
  }
  const settingsLoaded = (async () => {
    const saved = await readSettingsFromDisk()
    for (const [key, value] of Object.entries(saved)) config[key] = value
    if (Object.keys(saved).length > 0) log(`plugin settings loaded: ${JSON.stringify(saved)}`)
  })()

  bridge.setHandlers({
    health: () => ({
      ok: true,
      plugin: 'dsh-qq-bridge',
      service: host.sessionController === undefined ? 'waiting' : 'ready',
      conversations: store.size(),
      pendingApprovals: approvals.size,
    }),
    // 设置面板的「下载 / 配置机器人」：status 查进度，start 开装
    install: async (body) => {
      const action = typeof body?.action === 'string' && body.action !== '' ? body.action : 'status'
      if (action === 'status') return { ok: true, ...installer.state() }
      if (action !== 'start') return { ok: false, error: `unknown install action: ${action}` }
      installer.sourceDir = await resolveSourceDir(pluginRoot)
      const started = installer.start({
        appid: typeof body.appid === 'string' ? body.appid : '',
        appsecret: typeof body.appsecret === 'string' ? body.appsecret : '',
        autoGroupRoot: typeof body.autoGroupRoot === 'string' ? body.autoGroupRoot : '',
        // 新装的机器人要连的就是这个插件，地址与令牌直接给它带上
        bridgeUrl: `http://${config.host}:${config.port}`,
        bridgeToken: config.token,
      })
      log(`install started: source=${installer.sourceDir} target=${installer.botDir}`)
      return { ok: true, ...started }
    },
    status: () => ({
      ok: true,
      cwd: config.cwd,
      statePath: config.statePath,
      service: host.sessionController === undefined ? 'waiting' : 'ready',
      conversations: store.entries(),
      bufferedContexts: [...contexts.entries()].map(([key, lines]) => [key, lines.length]),
      pendingApprovals: [...approvals.keys()],
      cursor: bridge.cursor,
    }),
    reset: async (body) => {
      const convKey = typeof body?.convKey === 'string' ? body.convKey : ''
      if (convKey === '') return { ok: false, error: 'convKey required' }
      await store.unbind(convKey)
      contexts.delete(convKey)
      log(`conversation reset: ${convKey}`)
      return { ok: true, convKey }
    },
    /** Move one QQ conversation onto another existing Session ('' = go back). */
    switch: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const sessionId = typeof body?.sessionId === 'string' ? body.sessionId.trim() : ''
      if (convKey === '') return { ok: false, error: 'convKey required' }
      if (sessionId === '') {
        const restored = await store.switchBack(convKey)
        if (restored === undefined) return { ok: false, error: '没有可切回的会话' }
        contexts.delete(convKey)
        log(`switched back: ${convKey} → ${restored}`)
        return { ok: true, convKey, sessionId: restored }
      }
      const previous = store.sessionOf(convKey)
      await store.switchTo(convKey, sessionId)
      contexts.delete(convKey)
      log(`switched: ${convKey} → ${sessionId} (was ${previous ?? 'none'})`)
      return { ok: true, convKey, sessionId, previous: previous ?? '' }
    },
    sessions: async () => {
      await ready
      return { ok: true, bound: store.entries(), returns: store.returnEntries(), host: await listSessions() }
    },
    inbound: async (body) => {
      await ready
      await settingsLoaded
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const text = typeof body?.text === 'string' ? body.text : ''
      const images = Array.isArray(body?.images) ? body.images : []
      const historyLines = Array.isArray(body?.historyLines)
        ? body.historyLines.map(line => (typeof line === 'string' ? line.trim() : '')).filter(line => line !== '')
        : []
      if (convKey === '') return { ok: false, error: 'convKey required' }
      if (text.trim() === '' && images.length === 0 && historyLines.length === 0) return { ok: false, error: 'text or images required' }

      const senderName = typeof body?.senderName === 'string' ? body.senderName : ''
      // quoted message resolved by the bot (see bot/main.py _resolve_quote)
      const quote = body?.quote !== null && typeof body?.quote === 'object' ? body.quote : undefined
      const quoteMark = quote !== undefined && quote.resolved === true
        ? ` ↩[${quote.author || '引用'}]`
        : ''
      const deliveredImages = []
      for (const image of images.slice(0, 4)) {
        const mediaType = typeof image?.mediaType === 'string' ? image.mediaType : ''
        const data = typeof image?.data === 'string' ? image.data : ''
        if (!IMAGE_TYPES.has(mediaType) || data === '') continue
        deliveredImages.push({ mediaType, data, owner: typeof image?.owner === 'string' ? image.owner : '' })
      }
      const hasMarks = IMG_MARK_TEST.test(text)
      const imageMarks = hasMarks ? '' : imageMarksFor(deliveredImages, senderName)
      const rememberMarks = hasMarks
        ? ''
        : deliveredImages.map(image => {
          const owner = typeof image.owner === 'string' ? image.owner.trim() : ''
          return owner !== '' && owner !== senderName ? `[图片（${owner}发）]` : '[图片]'
        }).join(' ')
      const labelBody = [preview(stripHints(text), 200), rememberMarks].filter(part => part !== '').join(' ')
      const singleLine = formatSpeakerLine(senderName || '群友', (labelBody || '[图片]') + quoteMark)
      const promptText = hasMarks ? text : placeImageMarks(text, imageMarks)
      const rememberInbound = () => {
        if (historyLines.length > 0) {
          historyLines.forEach((line, index) => {
            const marked = index === historyLines.length - 1 ? `${line}${quoteMark}` : line
            if (!looksLikePrompt(marked)) remember(convKey, unnumberImageMarks(marked))
          })
          return
        }
        if (!looksLikePrompt(text) && !looksLikePrompt(singleLine)) remember(convKey, unnumberImageMarks(singleLine))
      }

      // Background group chatter: keep it as context, never start a turn for it.
      if (body?.contextOnly === true) {
        rememberInbound()
        return { ok: true, buffered: true }
      }

      const sessionController = host.sessionController
      if (sessionController === undefined) return { ok: false, error: 'sessionController unavailable' }

      const wsOverrides = { autoGroup: body?.autoGroup ?? body?.auto_group, autoGroupRoot: body?.autoGroupRoot ?? body?.auto_group_root }
      const targetDir = await workspaceFor(convKey, wsOverrides)
      let sessionId = store.sessionOf(convKey)
      let freshSession = false
      if (sessionId !== undefined && !(await sessionAlive(sessionId))) {
        // 原来的会话确实没了（在 DSH 里被删/归档）：**这时才该新建**。
        log(`bound session ${sessionId} is gone (${convKey}); starting a fresh one`)
        await store.unbind(convKey)
        sessionId = undefined
        workspaceEnsured.delete(convKey)
      }
      if (sessionId !== undefined && !workspaceEnsured.has(convKey)) {
        // 自动分组对"已绑定的旧会话"同样生效：复用 /分组 的搬家逻辑（moveSessionTo）
        if (targetDir === config.cwd) {
          workspaceEnsured.add(convKey)
        } else if (samePath(workspacePathOfSession(sessionId), targetDir)) {
          // 已经在这个分组目录里（例如上次就是直接在该目录建的会话）：只补一次挂载，绝不重建。
          workspaceEnsured.add(convKey)
          const attached = await attachWorkspace(sessionId, targetDir)
          if (attached.ok) log(`auto-group already in workspace ${targetDir} (${convKey})`)
          else log(`auto-group attach failed (${convKey}): ${attached.reason}`)
        } else {
          const moved = await moveSessionTo(sessionId, targetDir)
          if (moved.ok) {
            workspaceEnsured.add(convKey)
            log(`auto-group moved ${convKey} → ${targetDir}`)
          } else {
            // 搬家在 0.3.0-rc.1 上必然失败（回环路由 401）。**绝不为分组而重建会话**：
            // 那会静默丢掉这个会话的全部上下文，表现就是「时不时自己冒出一个新会话」。
            workspaceEnsured.add(convKey)
            log(`auto-group move skipped (${convKey}): ${moved.reason}; keeping ${sessionId} (context preserved)`)
          }
        }
      }
      if (sessionId === undefined) {
        const created = await sessionController.create({ cwd: targetDir })
        sessionId = String(created.sessionId)
        freshSession = true
        workspaceEnsured.add(convKey)
        log(`session created: ${convKey} → ${sessionId}`)
        // create({cwd}) 只设了工作目录，不会把会话挂进 workspace（侧栏仍显示未分组）；
        // 进程内 attach（不要绕 HTTP：0.3.0-rc1 起回环路由 401）。
        if (targetDir !== config.cwd) {
          const attached = await attachWorkspace(sessionId, targetDir)
          if (attached.ok) log(`auto-group attached ${convKey} to workspace ${targetDir}`)
          else log(`auto-group attach failed (${convKey}): ${attached.reason}`)
        }
      }
      await store.bind(convKey, sessionId, typeof body?.approvalTarget === 'string' ? body.approvalTarget : undefined)
        sessionToConv.set(String(sessionId), convKey)

      // Casual chat is latency-bound: pin each Session to the model routed for
      // its channel (group / c2c). Re-pin when the routing changed; a failure is
      // not remembered so the next message retries.
      const routedModel = modelForConv(convKey)
      const routedSignature = routedModel.provider !== '' && routedModel.model !== ''
        ? `${routedModel.provider}/${routedModel.model}/${routedModel.reasoningEffort}`
        : ''
      if (routedSignature !== '' && selected.get(sessionId) !== routedSignature) {
        try {
          await sessionController.selectModel({
            sessionId,
            provider: routedModel.provider,
            model: routedModel.model,
            ...(routedModel.reasoningEffort !== '' ? { reasoningEffort: routedModel.reasoningEffort } : {}),
          })
          log(`model pinned for ${sessionId} (${routedModel.provider}/${routedModel.model} effort=${routedModel.reasoningEffort || 'default'})`)
          selected.set(sessionId, routedSignature)
        } catch (error) {
          log(`selectModel failed for ${sessionId}: ${error instanceof Error ? error.message : String(error)}`)
        }
      }

      // 人设随请求带过来；这个 Session 还没收到过就塞进提示词，之后不再重复
      const wantsPersona = typeof body?.persona === 'string' && body.persona.trim() !== '' && !personaSent.has(sessionId)
      const persona = wantsPersona ? body.persona : ''
      const content = [{ type: 'text', text: composePrompt({ text: promptText, convKey, senderName, isOwner: body?.isOwner === true, chime: body?.chime === true, quote, persona, autoSuggest: !convKey.startsWith('group:') && config.c2cAutoSuggest === true }) }]
      for (const image of deliveredImages) {
        content.push({ type: 'image', mediaType: image.mediaType, data: image.data })
      }

      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 120000)
      const sendPrompt = (targetId) => sessionController.prompt({
        requestId: randomUUID(),
        sessionId: targetId,
        mode: 'queue',
        content,
        clientTimeZone: 'Asia/Shanghai',
      }, controller.signal)
      try {
        try {
          await sendPrompt(sessionId)
        } catch (error) {
          const message = error instanceof Error ? error.message : String(error)
          // 兜底：会话在投递这一刻消失（存储里查得到但宿主已不认）→ 换一个新会话重投一次。
          if (!/unknown (agent|session)|no such session|not found|不存在/i.test(message)) throw error
          log(`prompt failed for ${sessionId} (${message}); recreating a session for ${convKey}`)
          await store.unbind(convKey)
          const recreated = await sessionController.create({ cwd: targetDir })
          sessionId = String(recreated.sessionId)
          await store.bind(convKey, sessionId, typeof body?.approvalTarget === 'string' ? body.approvalTarget : undefined)
          sessionToConv.set(String(sessionId), convKey)
          workspaceEnsured.add(convKey)
          log(`session recreated after a stale binding: ${convKey} → ${sessionId}`)
          if (targetDir !== config.cwd) {
            const attached = await attachWorkspace(sessionId, targetDir)
            if (!attached.ok) log(`auto-group attach failed (${convKey}): ${attached.reason}`)
          }
          await sendPrompt(sessionId)
        }
      } finally {
        clearTimeout(timer)
      }
      // 提示词没送出去就不算已发：失败时下次重试人设
      if (wantsPersona) personaSent.add(sessionId)
      rememberInbound()
      return { ok: true, sessionId, accepted: true }
    },
    rebind: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      if (convKey === '') return { ok: false, error: 'convKey required' }
      const sessionController = host.sessionController
      if (sessionController === undefined) return { ok: false, error: 'sessionController unavailable' }
      const dir = await workspaceFor(convKey, { autoGroup: body?.autoGroup ?? body?.auto_group, autoGroupRoot: body?.autoGroupRoot ?? body?.auto_group_root })
      const existing = store.sessionOf(convKey)
      let fallbackReason = ""
      if (existing !== undefined && samePath(workspacePathOfSession(existing), dir)) {
        const attached = await attachWorkspace(existing, dir)
        workspaceEnsured.add(convKey)
        if (!attached.ok) log(`rebind attach failed (${convKey}): ${attached.reason}`)
        return { ok: true, sessionId: existing, cwd: dir, moved: true, already: true }
      }
      if (existing !== undefined) {
        const moved = await moveSessionTo(existing, dir)
        if (moved.ok) {
          workspaceEnsured.add(convKey)
          return { ok: true, sessionId: existing, cwd: dir, moved: true, sandbox: moved.sandbox }
        }
        fallbackReason = String(moved.reason || 'move failed')
        log(`session move failed (${convKey}): ${fallbackReason}; falling back to a new session`)
      }
      try {
        const created = await sessionController.create({ cwd: dir })
        const sessionId = String(created.sessionId)
        await store.bind(convKey, sessionId, typeof body?.approvalTarget === 'string' ? body.approvalTarget : undefined)
        sessionToConv.set(String(sessionId), convKey)
        workspaceEnsured.add(convKey)
        // create 只设 cwd，不会挂进 workspace；进程内 attach 一次，侧栏才显示为已分组
        if (dir !== config.cwd) {
          const attached = await attachWorkspace(sessionId, dir)
          if (!attached.ok) log(`rebind attach failed (${convKey}): ${attached.reason}`)
        }
        return { ok: true, sessionId, cwd: dir, moved: false, fallbackReason, previous: body?.previous || null }
      } catch (error) {
        return { ok: false, error: 'create failed: ' + (error instanceof Error ? error.message : String(error)) }
      }
    },

    answer: async (body) => {
      await ready
      const id = typeof body?.id === 'string' ? body.id : ''
      if (id === '') return { ok: false, error: 'id required' }
      const pending = questionPending.get(id)
      if (pending?.deadline) clearTimeout(pending.deadline)
      if (pending === undefined) return { ok: false, error: 'this question is no longer pending' }
      questionPending.delete(id)
      try { pending.resolve(body) } catch (error) { /* already settled */ }
      return { ok: true }
    },
    commands: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const ctxOf = (name) => { try { return typeof ctx.get === 'function' ? ctx.get(name) : undefined } catch (error) { return undefined } }
      const agents = ctxOf('agents')
      const runtime = ctxOf('commands')
      if (agents === undefined || runtime === undefined) return { ok: false, error: 'agents/commands 服务不可用' }
      const sessionId = store.sessionOf(convKey)
      if (sessionId === undefined) return { ok: false, error: '这个会话还没有 DSH 会话' }
      const agent = typeof agents.get === 'function' ? agents.get(sessionId) : undefined
      if (agent === undefined) return { ok: false, error: '会话未加载（先聊一句）' }
      let list = []
      try {
        list = runtime.list(agent).map((item) => ({
          name: item.name,
          description: item.description || item.summary || '',
          source: item.source || '',
        }))
      } catch (error) {
        return { ok: false, error: 'list failed: ' + (error instanceof Error ? error.message : String(error)) }
      }
      return { ok: true, count: list.length, commands: list }
    },

    command: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const line = typeof body?.line === 'string' ? body.line.trim() : ''
      if (line === '') return { ok: false, error: 'line required' }
      const ctxOf = (name) => { try { return typeof ctx.get === 'function' ? ctx.get(name) : undefined } catch (error) { return undefined } }
      const agents = ctxOf('agents')
      const runtime = ctxOf('commands')
      if (agents === undefined || runtime === undefined) return { ok: false, error: 'agents/commands 服务不可用' }
      const sessionId = store.sessionOf(convKey)
      if (sessionId === undefined) return { ok: false, error: '这个会话还没有 DSH 会话' }
      const agent = typeof agents.get === 'function' ? agents.get(sessionId) : undefined
      if (agent === undefined) return { ok: false, error: '会话未加载（先聊一句）' }
      try {
        const result = await runtime.execute(agent, line, [], new AbortController().signal)
        return { ok: true, handled: result !== undefined, line }
      } catch (error) {
        return { ok: false, error: 'execute failed: ' + (error instanceof Error ? error.message : String(error)) }
      }
    },
    permission: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const preset = typeof body?.preset === 'string' ? body.preset.trim() : ''
      let service = host.permissionPresets
      if (service === undefined && typeof ctx.get === 'function') service = ctx.get('permissionPresets')
      const names = service && Array.isArray(service.names) ? service.names.slice() : []
      // 该会话"当下生效"的权限值（会话投影），读不到就退回默认值
      const liveCurrent = () => {
        try {
          const sid = store.sessionOf(convKey)
          if (sid === undefined) return ''
          const pick = (name) => { try { return typeof ctx.get === 'function' ? ctx.get(name) : undefined } catch (error) { return undefined } }
          const sessions = pick('sessions')
          let session = sessions && typeof sessions.get === 'function' ? sessions.get(sid) : undefined
          if (session === undefined) {
            const agents = pick('agents')
            session = agents && typeof agents.get === 'function' ? agents.get(sid) : undefined
          }
          if (session !== undefined && service && typeof service.current === 'function') return service.current(session)
        } catch (error) {
          return ''
        }
        return ''
      }
      if (preset === '') {
        return {
          ok: names.length > 0,
          names,
          current: liveCurrent() || (service && typeof service.defaultPreset === 'string' ? service.defaultPreset : ''),
          note: names.length > 0 ? '' : 'permissionPresets 服务不可用（这条 DSH 没启用权限预设）',
        }
      }
      if (names.length > 0 && !names.includes(preset)) {
        return { ok: false, error: 'unknown preset: ' + preset, names }
      }
      const sessionController = host.sessionController
      let sessionId = store.sessionOf(convKey)
      if (sessionController === undefined && sessionId === undefined) {
        return { ok: false, error: 'sessionController unavailable' }
      }
      if (sessionId === undefined) {
        // 还没聊过：先给这个 QQ 会话建 DSH 会话（自动工作区开启时自带独立目录），
        // 否则 /pr 没法把命令投递进去。
        try {
          const created = await sessionController.create({
            cwd: await workspaceFor(convKey, { autoGroup: body?.autoGroup ?? body?.auto_group, autoGroupRoot: body?.autoGroupRoot ?? body?.auto_group_root }),
          })
          sessionId = String(created.sessionId)
          await store.bind(convKey, sessionId, typeof body?.approvalTarget === 'string' ? body.approvalTarget : undefined)
        sessionToConv.set(String(sessionId), convKey)
        } catch (error) {
          return { ok: false, error: 'create session failed: ' + (error instanceof Error ? error.message : String(error)) }
        }
      }
      // 官方写入口：permissionPresets.set(session, name)（/permission 命令内部走的就是它）。
      // 之前用 sessionController.prompt 发文本，斜杠命令不会被解释，只会变成一条用户消息。
      let sessions = undefined
      try { sessions = typeof ctx.get === 'function' ? ctx.get('sessions') : undefined } catch (error) { sessions = undefined }
      const session = sessions && typeof sessions.get === 'function' ? sessions.get(sessionId) : undefined
      if (session === undefined) return { ok: false, error: '会话还没加载，先聊一句再试' }
      if (service === undefined || typeof service.set !== 'function') {
        return { ok: false, error: 'permissionPresets 服务不可用' }
      }
      try {
        service.set(session, preset)
      } catch (error) {
        return { ok: false, error: 'set failed: ' + (error instanceof Error ? error.message : String(error)) }
      }
      let landed = ''
      try { landed = typeof service.current === 'function' ? service.current(session) : '' } catch (error) { landed = '' }
      return { ok: true, switched: preset, current: landed, names }
    },

    judge: async (body) => {
      await ready
      const convKey = typeof body?.convKey === 'string' ? body.convKey.trim() : ''
      const transcript = typeof body?.transcript === 'string' ? body.transcript.trim() : ''
      if (convKey === '' || transcript === '') return { ok: false, error: 'convKey/transcript required' }
      const sessionController = host.sessionController
      if (sessionController === undefined) return { ok: false, error: 'sessionController unavailable' }

      let sessionId = judgeSessions.get(convKey)
      try {
        if (sessionId === undefined) {
          const created = await sessionController.create({ cwd: config.cwd })
          sessionId = String(created.sessionId)
          judgeSessions.set(convKey, sessionId)
          log(`judge session for ${convKey}: ${sessionId}`)
        }
      } catch (error) {
        return { ok: false, error: `judge session failed: ${error instanceof Error ? error.message : String(error)}` }
      }

      judgeTexts.set(sessionId, [])
      const verdict = new Promise(resolve => {
        judgeWaiters.set(sessionId, resolve)
        setTimeout(() => {
          if (judgeWaiters.get(sessionId) === resolve) {
            judgeWaiters.delete(sessionId)
            resolve('')
          }
        }, 90000)
      })

      const threshold = Number.isFinite(Number(body?.threshold)) ? Number(body.threshold) : 2
      const hint = typeof body?.hint === 'string' ? body.hint.trim() : ''
      const instruction = [
        '【群聊插话判断器】你就是这个群里的一员，只做决定：接一句，还是不说。',
        '默认接一句（口语、1~2 句）。只有这三种情况才不说：',
        '① 明显是两个人一对一搭话，既没提到你也没什么可加；',
        '② 你刚说过同类的话；',
        '③ 这条只是表情/图片/链接/单字，没有可回应的内容。',
        '其余情况（抛观点、吐槽、问问题、接梗）都可以接；话题不熟也可以轻接。',
        hint,
        '',
        '群里的原文（每行 发言人: 内容）：',
        transcript,
        '',
        '输出格式（严格两行）：',
        '第一行只能是下面四行之一，原样复制（结尾是两个 ]，不要加括号）：',
        '[[join:0]]',
        '[[join:1]]',
        '[[join:2]]',
        '[[join:3]]',
        '（含义：3=必须接，2=想接，1=可接可不接，0=不说）',
        '第二行：一句话理由（不超过 40 字）',
      ].filter(line => line !== '').join('\n')

      try {
        await sessionController.prompt({
          requestId: randomUUID(),
          sessionId,
          mode: 'queue',
          content: [{ type: 'text', text: instruction }],
          clientTimeZone: 'Asia/Shanghai',
        }, new AbortController().signal)
      } catch (error) {
        judgeWaiters.delete(sessionId)
        return { ok: false, error: `judge prompt failed: ${error instanceof Error ? error.message : String(error)}` }
      }

      const answer = String(await verdict)
      const lines = answer.split('\n').map(line => line.trim()).filter(line => line !== '')
      const head = (lines[0] ?? '').toUpperCase()
      const parsedJoin = parseJoinMark(answer)
      const score = parsedJoin.score
      const legacyReply = head.startsWith('REPLY')
      const legacySkip = head.startsWith('SKIP')
      const needReply = score !== null ? score >= threshold : legacyReply
      const decisive = score !== null || legacyReply || legacySkip
      const noteSource = score !== null ? parsedJoin.text : lines.slice(1).join(' ')
      return {
        ok: decisive,
        needReply,
        score,
        threshold,
        note: noteSource.trim().split('\n').map(line => line.trim()).filter(line => line !== '').join(' ').slice(0, 200),
        raw: answer.slice(0, 200),
      }
    },
    settings: async (body) => {
      const action = String(body?.action || 'read')
      if (action === 'write') {
        const merged = await saveSettings(body?.patch)
        return { ok: true, settings: merged, version: pluginVersion }
      }
      if (action === 'catalog') {
        const controller = host.modelController
        if (controller === undefined || typeof controller.catalog !== 'function') {
          return { ok: false, error: '模型目录不可用（宿主没有 modelController）' }
        }
        try {
          return { ok: true, catalog: await controller.catalog() }
        } catch (error) {
          return { ok: false, error: error instanceof Error ? error.message : String(error) }
        }
      }
      return { ok: true, settings: effectiveSettings(Object.assign(currentSettings(), await readSettingsFromDisk())), version: pluginVersion }
    },
    approval: async (body) => {
      const approvalId = typeof body?.approvalId === 'string' ? body.approvalId : ''
      const decision = body?.decision === 'allow' ? 'allowed-once' : body?.decision === 'cancel' ? 'cancelled' : 'rejected'
      const finish = approvals.get(approvalId)
      if (finish === undefined) return { ok: false, error: 'unknown or expired approval' }
      finish(decision)
      log(`approval ${approvalId} → ${decision}`)
      return { ok: true, approvalId, decision }
    },
  })

  const panelManage = async (action) => {
    try {
      const headers = { 'content-type': 'application/json' }
      if (config.token !== '') headers['x-panel-token'] = config.token
      const response = await fetch(`http://127.0.0.1:${config.panelPort ?? 39062}/api/manage`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ action }),
        signal: AbortSignal.timeout(5000),
      })
      if (!response.ok) return { ok: false, error: `HTTP ${response.status}` }
      return await response.json().catch(() => ({ ok: true }))
    } catch (error) {
      return { ok: false, error: error instanceof Error ? error.message : String(error) }
    }
  }

  // Keep the QQ bot alive across DSH restarts: DSH owns its own lifecycle, so
  // the host half re-spawns the supervised bot whenever the panel is missing.
  const ensureBot = async () => {
    if (config.autoStartBot !== true) return
    // 一键装过就按 install.json 里的 venv 解释器和安装目录启动；独立构建按 profile 的
    // botDir/pythonPath。路径不全时直接跳过（spawn 的 ENOENT 是异步 error，会崩宿主）。
    const installed = await readInstall(config.dataDir).catch(() => undefined)
    const pythonPath = typeof installed?.pythonPath === 'string' && installed.pythonPath !== '' ? installed.pythonPath : config.pythonPath
    const botDir = typeof installed?.botDir === 'string' && installed.botDir !== '' ? installed.botDir : config.botDir
    if (pythonPath === '' || botDir === '') {
      log('bot autostart skipped: pythonPath/botDir 未配置（用设置页的「下载 / 配置机器人」装一次）')
      return
    }
    // DSH 启动自检（只跑一次）：一键安装副本的版本或代码落后于当前随包源码时，
    // 走完整的一键安装流程（含 requirements 升级 venv SDK），然后重启守护进程。
    // 已是最新版（或副本版本比当前高）跳过，避免重复安装和版本回退。
    if (installed !== undefined && !startupUpgradeChecked) {
      startupUpgradeChecked = true
      try {
        installer.sourceDir = await resolveSourceDir(pluginRoot)
        const result = await installer.upgradeIfStale({
          bridgeUrl: `http://${config.host}:${config.port}`,
          bridgeToken: config.token,
        })
        if (result.updated === true) {
          log(`one-click copy auto-upgraded: ${result.previous} → ${result.version}; restarting supervisor`)
          const nextInstalled = await readInstall(config.dataDir).catch(() => undefined)
          const nextPython = typeof nextInstalled?.pythonPath === 'string' && nextInstalled.pythonPath !== '' ? nextInstalled.pythonPath : pythonPath
          const nextBot = typeof nextInstalled?.botDir === 'string' && nextInstalled.botDir !== '' ? nextInstalled.botDir : botDir
          await restartBot()
          try {
            const child = await spawnSupervisor(nextPython, nextBot, true)
            log(`bot supervisor respawned after auto-upgrade (pid ${child.pid})`)
          } catch (error) {
            log(`bot supervisor respawn after auto-upgrade failed: ${error instanceof Error ? error.message : String(error)}`)
          }
          return
        }
        if (typeof result.error === 'string') {
          log(`one-click auto-upgrade failed: ${result.error}; keeping current copy (manual one-click install remains available)`)
        } else if (result.reason === 'installed-newer') {
          log(`one-click copy is newer than plugin (${result.version || '?'}); skipping auto-upgrade`)
        } else if (result.reason === 'busy') {
          log('one-click auto-upgrade skipped: an install is already running')
        } else {
          log(`one-click copy is up to date (${result.version || '?'})`)
        }
      } catch (error) {
        log(`one-click auto-upgrade failed: ${error instanceof Error ? error.message : String(error)}; keeping current copy (manual one-click install remains available)`)
      }
    }
    if (!existsSync(join(botDir, 'main.py'))) {
      log(`bot autostart skipped: 找不到 ${join(botDir, 'main.py')}`)
      return
    }
    if (!existsSync(pythonPath)) {
      log(`bot autostart skipped: 解释器不存在 ${pythonPath}`)
      return
    }
    let panelDoc
    try {
      const response = await fetch(`http://127.0.0.1:${config.panelPort ?? 39062}/health`, { signal: AbortSignal.timeout(4000) })
      if (response.ok) panelDoc = await response.json().catch(() => ({}))
    } catch {
      // panel unreachable -> stale or missing supervisor below
    }
    if (panelDoc !== undefined) {
      if (managedPids.size === 0) {
        // First tick of this DSH session: take ownership and restart once so the
        // supervisor runs the code in the configured botDir (a manually started
        // process may be stale or parked). Later ticks must not recycle by version:
        // .bridge-version can lag behind the plugin on independent builds.
        log('taking over the bot lifecycle for this DSH session; restarting the supervisor once')
        await restartBot()
      } else if (botNeedsStart(panelDoc)) {
        const started = await panelManage('start')
        if (started.ok === true) {
          for (const pid of [panelDoc?.bot?.supervisor, started?.bot?.supervisor]) {
            if (Number.isInteger(pid) && pid > 0) managedPids.add(pid)
          }
          log('bot was parked/missing: panel start requested')
          return
        }
        log(`panel start failed (${started.error ?? 'unknown'}); recycling supervisor`)
        await restartBot()
      } else {
        return
      }
    } else {
      // Panel unreachable: the supervisor may still be alive with old code or a parked
      // child. DSH owns the process: kill stale pids, then start fresh with --start.
      log('bot panel unreachable: recycling the supervisor for DSH startup')
      await restartBot()
    }
    try {
      const child = await spawnSupervisor(pythonPath, botDir, true)
      log(`bot supervisor spawned (pid ${child.pid})`)
    } catch (error) {
      log(`bot autostart failed: ${error instanceof Error ? error.message : String(error)}`)
    }
  }
  ctx.effect(() => {
    const first = setTimeout(() => { void ensureBot() }, 1500)
    const ticker = setInterval(() => { void ensureBot() }, 60000)
    return () => {
      clearTimeout(first)
      clearInterval(ticker)
      // DSH 关闭/卸载插件时连带结束 supervisor 与 child；下次 DSH 启动再由 ensureBot(--start) 拉起。
      // 先写 stop.flag：即使当前进程权限不足以 kill supervisor，它也会在 1s 内自己退出并带走 child。
      try { stopFlagSync(); killBotPidsSync() } catch (error) {
        log(`lifecycle stop failed: ${error instanceof Error ? error.message : String(error)}`)
      }
    }
  }, 'dsh-qq-bridge: own the bot process lifecycle')

  // Serve the loopback port for as long as this plugin entry stays loaded.
  ctx.effect(() => {
    // 提问通道默认关闭：DSH 的 user-questions/request 是瀑布事件，
    // 处理不当会让宿主 abort 并崩溃（crash-…-host.log）。稳定性验证通过后再打开。
    // 接管所有会话时提问也一起走 QQ；否则仍由 questionChannel 单独控制（默认关）
    if (config.questionChannel === false && config.takeoverAllSessions !== true) return () => {}
    const dispose = installQuestionChannel()
    return () => { try { dispose() } catch (error) { /* already gone */ } }
  }, 'dsh-qq-bridge: question channel')

  ctx.effect(() => {
    void bridge.start()
      .then(() => log(`listening on http://${config.host}:${bridge.port} (cwd: ${config.cwd})`))
      .catch(error => log(`listen failed: ${error instanceof Error ? error.message : String(error)}`))
    return () => { void bridge.stop() }
  }, 'dsh-qq-bridge: local http bridge')

  // Live token stream: the official plugin listens to the transient
  // 'agent/assistant-stream' event and reads frame.chunk.text, so do the same
  // instead of sessionController.follow() (which only yields step snapshots).
  const streams = new Map()          // sessionId -> convKey
  const agentSessions = new Map()    // agentId -> sessionId
  // 已确认工作区的会话：自动分组对旧会话也要生效，但只搬家一次
  const workspaceEnsured = new Set()
  // 段落分段：一段正文说完就立刻封口成一条消息，后面的正文另起一个气泡。
  // { n: 已封段数, delta: 本段累计的流式增量 }
  const streamSegs = new Map()       // sessionId -> { n, delta }
  const pendingSuggest = new Map()   // sessionId -> [{ text }] from qq_suggest

  const startStream = (sessionId, convKey) => {
    if (config.streamEnabled !== true) return
    streams.set(sessionId, convKey)
  }

  const stopStream = (sessionId) => {
    streams.delete(sessionId)
    for (const [agentId, mapped] of agentSessions) {
      if (mapped === sessionId) agentSessions.delete(agentId)
    }
  }

  ctx.on('agent/assistant-stream', (payload) => {
    if (config.streamEnabled !== true || streams.size === 0) return
    const agentId = payload?.agent?.id
    const frame = payload?.frame
    if (typeof agentId !== 'string' || agentId === '' || frame == null) return

    // 既有约定 agent.id==session.id（同 user-questions 路由）：只接受"该 agent 本身就是
    // 活跃流会话"的增量，其余直接跳过，绝不跨会话猜测。
    const sessionId = agentSessions.get(agentId) ?? (streams.has(agentId) ? agentId : undefined)
    if (sessionId === undefined) return
    agentSessions.set(agentId, sessionId)
    const convKey = streams.get(sessionId)
    if (convKey === undefined) return
    if (frame.type !== 'chunk') return
    const chunk = frame.chunk
    if (chunk?.type !== 'text-delta' || typeof chunk.text !== 'string' || chunk.text === '') return
    const seg = streamSegs.get(sessionId)
    if (seg !== undefined) seg.delta += chunk.text
    const append = normalizeSuggestions(pendingSuggest.get(sessionId)).length > 0
    bridge.push({
      type: 'stream',
      convKey,
      turnId: turns.get(sessionId)?.turnId ?? '',
      text: chunk.text,
      final: false,
      ...(append ? { append: true } : {}),
    })
  })

  // Independent judge sessions (Plan B): one per conversation, no shared history.
  const judgeTexts = new Map()     // sessionId -> collected assistant text
  const judgeWaiters = new Map()   // sessionId -> resolve(text)
  const judgeSessions = new Map()  // convKey  -> sessionId

  // Capture each finished turn so the bot can answer the QQ message.
  ctx.on('session/event', (session, event) => {
    const sessionId = String(session?.id ?? '')
    if (sessionId === '') return
    const data = event?.data ?? {}
    // judge 会话不绑 store：收集必须在 convOf 早退之前，否则方案B永远超时
    if (judgeTexts.has(sessionId)) {
      if (event.type === 'assistant/message') {
        const t = textOf(data.message)
        if (t.trim() !== '') judgeTexts.get(sessionId).push(t)
      }
      if (event.type === 'turn/end') {
        const done = judgeWaiters.get(sessionId)
        if (done !== undefined) {
          judgeWaiters.delete(sessionId)
          done(judgeTexts.get(sessionId).join('\n').trim())
        }
      }
      return
    }
    const convKey = store.convOf(sessionId)
    if (convKey === undefined) return
    if (event.type === 'turn/start') {
      turns.set(sessionId, { texts: [], tools: [], turnId: `${Date.now().toString(36)}-${sessionId.slice(-6)}`, suggestInStream: false })
      pendingSuggest.delete(sessionId)
      streamSegs.set(sessionId, { n: 0, delta: '' })
      startStream(sessionId, convKey)
      return
    }
    if (event.type === 'assistant/message') {
      const state = turns.get(sessionId)
      if (state === undefined) return
      const text = textOf(data.message)
      if (text.trim() === '') return
      state.texts.push(text)
      // 一条 assistant 消息 = 一段完整正文：立刻封口单独成一条，
      // 不等 turn/end（回合里可能还有很长的工具执行，用户会以为卡住）。
      const seg = streamSegs.get(sessionId) ?? { n: 0, delta: '' }
      const index = seg.n
      const hadDelta = String(seg.delta).trim() !== ''
      seg.n = index + 1
      seg.delta = ''
      streamSegs.set(sessionId, seg)
      const pending = normalizeSuggestions(pendingSuggest.get(sessionId))
      log(`assistant message session=${sessionId} index=${index} len=${text.length} hadDelta=${hadDelta} pending=${pending.length} tail=${text.slice(-24).replace(/\n/g, ' ')}`)
      // 没有任何流式增量的分段（典型：工具调用之后的最终回答）直接发 final 会因为没有
      // stream_msg_id 被原版流式忽略，而 durable 回复又被前面分段抑制 → 丢字。
      // 插件先补一个非 final 流式事件让 bot 创建流，再发 final（正文不会重复）。
      if (!hadDelta && (pending.length > 0 || index > 0)) {
        bridge.push({
          type: 'stream',
          convKey,
          turnId: state.turnId ?? '',
          text,
          final: false,
          ...(pending.length > 0 ? { append: true } : {}),
        })
      }
      const streamEvent = {
        type: 'stream',
        convKey,
        turnId: `${state.turnId ?? ''}#${index}`,
        text,
        final: true,
        ...(pending.length > 0 ? { append: true } : {}),
      }
      if (pending.length > 0 && state.suggestInStream !== true) {
        streamEvent.suggest = pending
        state.suggestInStream = true
      }
      bridge.push(streamEvent)
      return
    }
    if (event.type === 'tool/call') {
      const state = turns.get(sessionId)
      if (state === undefined) return
      if (typeof data.name === 'string') state.tools.push(data.name)
      if (typeof data.callId === 'string') {
        callArguments.set(`${sessionId}:${data.callId}`, preview(data.arguments, config.argumentPreviewChars))
        if (callArguments.size > 200) callArguments.delete(callArguments.keys().next().value)
      }
      return
    }
    if (event.type === 'turn/end') {
      const state = turns.get(sessionId) ?? { texts: [], tools: [] }
      const seg = streamSegs.get(sessionId)
      const pending = normalizeSuggestions(pendingSuggest.get(sessionId))
      log(`turn end session=${sessionId} texts=${(state.texts || []).length} total=${(state.texts || []).join('\n\n').length} pending=${pending.length}`)
      pendingSuggest.delete(sessionId)
      turns.delete(sessionId)
      streamSegs.delete(sessionId)
      stopStream(sessionId)
      // 兜底：还有没封口的增量（assistant/message 缺失的异常路径）就在收尾时封掉。
      // 已经按段封过的内容不再整体重发，否则同一段话会重复出现。
      if (seg !== undefined && String(seg.delta).trim() !== '') {
        const tailEvent = {
          type: 'stream',
          convKey,
          turnId: `${state.turnId ?? ''}#${seg.n}`,
          text: seg.delta,
          final: true,
        }
        if (pending.length > 0 && state.suggestInStream !== true) tailEvent.suggest = pending
        bridge.push(tailEvent)
      }
      // data.reason is an object on this host generation; never ship "[object Object]"
      const rawReason = data.reason
      const reason = typeof rawReason === 'string'
        ? rawReason
        : (rawReason && typeof rawReason === 'object' ? String(rawReason.kind ?? rawReason.type ?? '') : '')
      const replyEvent = {
        type: 'reply',
        convKey,
        turnId: state.turnId ?? '',
        text: state.texts.join('\n\n').trim(),
        tools: state.tools,
        reason,
      }
      if (pending.length > 0) replyEvent.suggest = pending
      bridge.push(replyEvent)
    }
  })

  // Route approvals of bridged Sessions to their owner FIRST: the Web GUI also
  // answers approvals, and only a prepended listener wins that waterfall.
  // Sessions this plugin does not own fall through with next().
  ctx.on('approval/request', async (request, next) => {
    const sessionId = String(request?.agent?.session?.id ?? '')
    const convKey = sessionId === '' ? undefined : store.convOf(sessionId)
    // 未映射会话（GUI 会话、子代理…）：只有开了"接管所有会话"才接，否则照旧让给 GUI
    let target = convKey === undefined ? undefined : (store.approvalTargetOf(convKey) ?? convKey)
    let label = convKey
    if (target === undefined) {
      if (config.takeoverAllSessions !== true) return next()
      target = store.ownerC2c()
      if (target === undefined) {
        log('takeover skipped: no owner c2c bound yet')
        return next()
      }
      // 来源用会话标题（人读得懂），取不到才回落短 id
      label = await sourceLabel(sessionId)
    }
    if (!botIsListening()) {
      // Nobody is polling the bridge: never swallow the approval, let the GUI ask.
      log(`approval for ${label} handed to the GUI (bot not polling)`)
      return next()
    }
    const approvalTarget = target
    const callId = typeof request?.callId === 'string' ? request.callId : ''
    try {
      return await requestDecision({
        approvalId: randomUUID(),
        convKey: label,
        approvalTarget,
        toolName: String(request?.toolName ?? 'unknown'),
        reason: String(request?.reason ?? ''),
        argumentPreview: callId === '' ? '' : (callArguments.get(`${sessionId}:${callId}`) ?? ''),
        signal: request?.signal,
      })
    } catch (error) {
      log(`approval relay failed: ${error instanceof Error ? error.message : String(error)}`)
      return 'rejected'
    }
  }, { prepend: true })

  // The Session service may arrive after this entry; wait for it instead of
  // failing the whole profile boot when it is absent.
  // Model-facing retrieval over the timestamped history buffer.
  ctx.inject(['tools'], (scope) => {
    const tools = scope.tools ?? (typeof scope.get === 'function' ? scope.get('tools') : undefined)
    if (tools === undefined || typeof tools.register !== 'function') {
      log('qq_history tool unavailable (tools service missing)')
      return
    }
    const definition = {
      name: 'qq_history',
      description:
        '搜索 QQ 群聊/私聊最近的历史消息（每行带 [HH:MM] 时间戳）。' +
        '当对方提到你没见过的内容、或需要确认「谁在什么时候说过什么」时调用。',
      parameters: {
        type: 'object',
        additionalProperties: false,
        properties: {
          convKey: { type: 'string', description: '会话键，如 group:XXXX 或 c2c:XXXX；留空表示所有会话' },
          query: { type: 'string', description: '关键词，留空返回最近若干条' },
          limit: { type: 'number', description: '返回条数上限，默认 30，最大 100' },
        },
      },
      output: {
        schema: { type: 'object' },
        render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
      },
      async execute(args) {
        const limit = Math.max(1, Math.min(Number(args?.limit ?? 30) || 30, 100))
        const needle = typeof args?.query === 'string' ? args.query.trim() : ''
        const convFilter = typeof args?.convKey === 'string' ? args.convKey.trim() : ''
        const keys = convFilter !== '' ? [convFilter] : [...history.keys()]
        const lines = []
        for (const key of keys) {
          const selected = (history.get(key) ?? [])
            .filter(line => needle === '' || unnumberImageMarks(line).includes(needle))
            .slice(-limit)
          for (const line of numberImageLines(selected)) lines.push(`${key} ${line}`)
        }
        return { ok: true, count: lines.slice(-limit).length, lines: lines.slice(-limit) }
      },
    }
    try {
      tools.register(definition)
      log('qq_history tool registered')
    } catch (error) {
      log(`qq_history registration failed: ${error instanceof Error ? error.message : String(error)}`)
    }

    // ── 群管理工具（禁言 / 踢人 / 成员索引） ──
    const adminCall = async (payload) => {
      const port = Number(config.panelPort) || 39062
      const response = await fetch(`http://127.0.0.1:${port}/api/admin`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload),
      })
      return await response.json().catch(() => ({}))
    }

    const readMembers = () => {
      try {
        const file = join(String(config.botDir || join(config.dataDir, 'bot')), "state", "members.json")
        const raw = readFileSync(file, "utf8")
        return JSON.parse(raw)
      } catch (error) {
        return {}
      }
    }

    const resolveMember = (convKey, member) => {
      const known = readMembers()[convKey] || {}
      const raw = String(member || "").trim().replace(/^@/, "").replace(/^群友/i, "").toUpperCase()
      if (raw === "") return undefined
      for (const [tail, info] of Object.entries(known)) {
        if (tail.toUpperCase() === raw) return info?.openid ?? info
      }
      for (const [tail, info] of Object.entries(known)) {
        if (raw.length >= 4 && tail.toUpperCase().includes(raw)) return info?.openid ?? info
      }
      // 按昵称找人：群里 @ 出来的名字或自己记得的名字都能用
      const wanted = String(member || "").trim().replace(/^@/, "").replace(/^群友/i, "")
      if (wanted) {
        for (const [tail, info] of Object.entries(known)) {
          const name = String((info && typeof info === "object" && info.name) || "").trim()
          if (name && name.toLowerCase() === wanted.toLowerCase()) return info?.openid ?? info
        }
        for (const [tail, info] of Object.entries(known)) {
          const name = String((info && typeof info === "object" && info.name) || "").trim()
          if (name && wanted.length >= 2 && name.toLowerCase().includes(wanted.toLowerCase())) return info?.openid ?? info
        }
      }
      if (/^[0-9A-F]{32}$/.test(raw)) return raw
      return undefined
    }

    const adminTools = [
      {
        name: "qq_members",
        description: "列出本群/本会话里发过言的成员（短号 → openid）。禁言/踢人前先查这个拿短号。",
        parameters: { type: "object", additionalProperties: false, properties: { convKey: { type: "string", description: "会话键，如 group:XXXX" } } },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const all = readMembers()
          const people = convKey !== "" ? { [convKey]: all[convKey] || {} } : all
          const lines = []
          for (const [key, members] of Object.entries(people)) {
            for (const [tail, info] of Object.entries(members || {})) {
              lines.push({
                convKey: key,
                tail,
                name: (info && typeof info === "object" && info.name) || "",
                openid: (info && typeof info === "object" ? info.openid : info) || "",
                avatar: (info && typeof info === "object" && info.avatar) || "",
              })
            }
          }
          return { ok: true, count: lines.length, members: lines }
        },
      },
      {
        name: "qq_mute",
        description: "禁言群里某个成员（需要机器人是群管理员且有接口权限）。member 可以是短号（如 1B6CBB）或 @群友XXXX。",
        parameters: {
          type: "object", additionalProperties: false,
          required: ["convKey", "member", "minutes"],
          properties: {
            convKey: { type: "string", description: "会话键，如 group:XXXX" },
            member: { type: "string", description: "被禁言的成员：短号或 @群友XXXX" },
            minutes: { type: "number", description: "禁言分钟数（720=12 小时）；传 0 表示解除禁言" },
          },
        },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const openid = resolveMember(convKey, args?.member)
          if (openid === undefined) return { ok: false, error: "找不到这个成员，先调用 qq_members 看短号" }
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          // minutes <= 0 表示解除禁言（op=del）；注意不能用 `|| 10`，否则 0 会被吞成 10
          const raw = Number(args?.minutes)
          const minutes = Number.isFinite(raw) ? raw : 10
          const seconds = minutes <= 0 ? 0 : Math.min(Math.round(minutes * 60), 60 * 60 * 24 * 30)
          const result = await adminCall({ action: "mute", convKey, group, member: openid, seconds })
          return {
            ok: result.ok === true,
            member: args?.member,
            op: seconds > 0 ? "add" : "del",
            minutes: seconds / 60,
            error: result.error,
          }
        },
      },
      {
        name: "qq_unmute",
        description: "解除某个成员的禁言（等价 op=del）。语义独立，避免把 0 分钟误当禁言时长。",
        parameters: {
          type: "object", additionalProperties: false,
          required: ["convKey", "member"],
          properties: {
            convKey: { type: "string", description: "会话键，如 group:XXXX" },
            member: { type: "string", description: "成员：短号或 @群友XXXX" },
          },
        },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const openid = resolveMember(convKey, args?.member)
          if (openid === undefined) return { ok: false, error: "找不到这个成员，先调用 qq_members 看短号" }
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "mute", convKey, group, member: openid, seconds: 0 })
          return { ok: result.ok === true, member: args?.member, op: "del", error: result.error }
        },
      },
      {
        name: "qq_mute_state",
        description: "查询本群当前的禁言设置（平台原样返回），用于确认禁言/解禁是否真的生效。",
        parameters: {
          type: "object", additionalProperties: false,
          required: ["convKey"],
          properties: { convKey: { type: "string", description: "会话键，如 group:XXXX" } },
        },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "mute_state", convKey, group })
          return { ok: result.ok === true, state: result.state, error: result.error }
        },
      },
      {
        name: "qq_kick",
        description: "把某个成员移出群（需要机器人是群管理员且有接口权限）。member 可以是短号或 @群友XXXX。",
        parameters: {
          type: "object", additionalProperties: false,
          required: ["convKey", "member"],
          properties: {
            convKey: { type: "string", description: "会话键，如 group:XXXX" },
            member: { type: "string", description: "被移出的成员：短号或 @群友XXXX" },
            blacklist: { type: "boolean", description: "是否同时拉黑，默认否" },
          },
        },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const openid = resolveMember(convKey, args?.member)
          if (openid === undefined) return { ok: false, error: "找不到这个成员，先调用 qq_members 看短号" }
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "kick", convKey, group, member: openid, blacklist: args?.blacklist === true })
          if (result.pending === true) {
            // 还没执行：明确告诉模型"等待确认"，不要说已经踢了
            return {
              ok: false,
              pending: true,
              member: args?.member,
              error: null,
              hint: result.hint || "已发送私聊二次确认，等主人点头后才执行；现在还没有踢人",
            }
          }
          return { ok: result.ok === true, member: args?.member, error: result.error }
        },
      },
      {
        name: "qq_send_file",
        description: "把本地图片或文件发到当前 QQ 会话（或指定会话）。发成功返回 message_id；失败返回 error/code/trace_id。",
        parameters: {
          type: "object", additionalProperties: false,
          required: ["path"],
          properties: {
            path: { type: "string", description: "本地文件的绝对路径（必须在机器人允许发送的目录内）" },
            convKey: { type: "string", description: "可选。目标会话，如 group:XXXX 或 c2c:XXXX；留空表示当前会话" },
          },
        },
        async execute(args, exec) {
          const sessionId = String(exec?.agent?.session?.id ?? exec?.agent?.id ?? "")
          const fromSession = sessionId === "" ? undefined : store.convOf(sessionId)
          const convKey = String(args?.convKey || fromSession || "")
          if (convKey === "") {
            return { ok: false, error: "拿不到当前会话，请显式传 convKey（如 group:XXXX）" }
          }
          const result = await adminCall({
            action: "send_file",
            convKey,
            path: String(args?.path || ""),
          })
          return {
            ok: result.ok === true,
            file: result.file,
            file_type: result.file_type,
            message_id: result.message_id,
            convKey: result.convKey || convKey,
            error: result.ok === true ? undefined : result.error,
            code: result.code,
            status: result.status,
            trace_id: result.trace_id,
          }
        },
      },
      {
        name: "qq_suggest",
        description:
          "为当前私聊回复设置自动建议文本（1~3 条，每条不超过 20 个汉字）。仅在「私聊自动建议」开关打开时生效；请在写最终回答前调用，工具返回后再写正文。",
        parameters: {
          type: "object", additionalProperties: false, required: ["suggestions"],
          properties: {
            suggestions: {
              type: "array", minItems: 1, maxItems: 3,
              items: { type: "string" },
              description: "用户可能想继续追问的短句，1~3 条，每条不超过 20 字",
            },
          },
        },
        async execute(args, exec) {
          const sessionId = String(exec?.agent?.session?.id ?? exec?.agent?.id ?? "")
          if (sessionId === "") return { ok: false, error: "拿不到当前会话" }
          const convKey = store.convOf(sessionId)
          if (convKey === undefined || !convKey.startsWith("c2c:")) {
            return { ok: false, error: "私聊自动建议只适用于私聊会话" }
          }
          if (config.c2cAutoSuggest !== true) return { ok: false, error: "私聊自动建议已关闭" }
          const suggestions = normalizeSuggestions(args?.suggestions ?? args?.texts)
          if (suggestions.length === 0) return { ok: false, error: "至少提供一条非空建议（最多 3 条，每条不超过 20 字）" }
          pendingSuggest.set(sessionId, suggestions)
          log(`qq_suggest session=${sessionId} conv=${convKey} count=${suggestions.length}`)
          return { ok: true, count: suggestions.length, suggestions }
        },
      },
    ]

    const infoTools = [
      {
        name: "qq_group",
        description: "查看当前群资料：群名、群简介、分类、标签、成员数，以及全群禁言规则。",
        parameters: { type: "object", properties: { convKey: { type: "string", description: "会话键，如 group:XXXX" } } },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "group", convKey, group })
          return { ok: result.ok === true, group: result.group, mute_rule: result.mute_rule, known_members: result.known_members, error: result.error }
        },
      },
      {
        name: "qq_muted",
        description: "列出本群当前被禁言的成员（名字、openid、短号、到期时间）。",
        parameters: { type: "object", properties: { convKey: { type: "string", description: "会话键，如 group:XXXX" } } },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "muted", convKey, group })
          return { ok: result.ok === true, count: result.count || 0, muted: result.muted || [], error: result.error }
        },
      },
      {
        name: "qq_member",
        description: "查看某个群成员的资料：昵称、头像地址、openid、短号、最后发言时间、是否被禁言。member 可传短号/昵称/openid。",
        parameters: {
          type: "object",
          properties: {
            convKey: { type: "string", description: "会话键，如 group:XXXX" },
            member: { type: "string", description: "短号、昵称或 openid" },
          },
        },
        async execute(args) {
          const convKey = String(args?.convKey || "")
          const openid = resolveMember(convKey, args?.member)
          if (openid === undefined) return { ok: false, error: "找不到这个成员，先调用 qq_members 看短号" }
          const group = convKey.startsWith("group:") ? convKey.slice(6) : convKey
          const result = await adminCall({ action: "member", convKey, group, member: openid })
          return { ok: result.ok === true, member: result.member, error: result.error }
        },
      },
      {
        name: "qq_stats",
        description: "查看机器人统计：私聊/群聊消息数、插话判断与开口次数、流式次数、文件发送、审批、提问、禁言踢人次数、最近事件。",
        parameters: { type: "object", properties: {} },
        async execute() {
          const result = await adminCall({ action: "stats" })
          return { ok: result.ok === true, counters: result.counters, events: result.events, error: result.error }
        },
      },
    ]

    // DSH 拒收非无损 JSON（undefined / NaN / Infinity），工具返回值先过一遍
    const jsonSafe = (value) => {
      if (value === null) return null
      const kind = typeof value
      if (kind === "undefined" || kind === "function" || kind === "symbol") return undefined
      if (kind === "number") return Number.isFinite(value) ? value : null
      if (kind === "bigint") return String(value)
      if (kind !== "object") return value
      if (Array.isArray(value)) return value.map((item) => {
        const clean = jsonSafe(item)
        return clean === undefined ? null : clean
      })
      const out = {}
      for (const [key, item] of Object.entries(value)) {
        const clean = jsonSafe(item)
        if (clean !== undefined) out[key] = clean
      }
      return out
    }

    for (const tool of [...infoTools, ...adminTools]) {
      try {
        tools.register({
          ...tool,
          execute: async (...args) => jsonSafe(await tool.execute(...args)),
          output: { schema: { type: "object" }, render: (_a, value) => [{ type: "text", text: JSON.stringify(value) }] },
        })
        log(`${tool.name} tool registered`)
      } catch (error) {
        log(`${tool.name} registration failed: ${error instanceof Error ? error.message : String(error)}`)
      }
    }
  })

  ctx.inject(['sessionController'], (sctx) => {
    host.sessionController = sctx.sessionController
    log('sessionController attached')
  })

  // Model catalog service: optional (older hosts lack it); the panel falls back
  // to manual provider/model input when it is missing.
  ctx.inject(['modelController'], (mctx) => {
    try {
      host.modelController = mctx.modelController ?? (typeof mctx.get === 'function' ? mctx.get('modelController') : undefined)
    } catch (error) {
      host.modelController = undefined
    }
    if (host.modelController !== undefined) log('modelController attached')
  })
}
