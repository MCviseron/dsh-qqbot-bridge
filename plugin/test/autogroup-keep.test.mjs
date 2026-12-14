import { mkdir, mkdtemp, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { apply } from "../lib/index.js"

const failures = []
const check = (c, l) => { if (c) console.log("ok   " + l); else { failures.push(l); console.log("FAIL " + l) } }

const root = await mkdtemp(join(tmpdir(), "qq-keep-"))
const groupRoot = join(root, "group-root")
const targetDir = join(groupRoot, "group-K")
const dataDir = join(root, "data")
await mkdir(dataDir, { recursive: true })
const statePath = join(dataDir, "state.json")
await writeFile(statePath, JSON.stringify({
  version: 1,
  conversations: { "group:K": "sess-old" },
  sessions: { "sess-old": "group:K" },
  approvalTargets: {},
  returns: {},
}))

// 会话当前挂在一个 workspace 里；path 由 state.grouped 决定（模拟"已在分组目录"与"还在别处"）
const state = { groupedPath: targetDir, grouped: true, attaches: [] }
const registry = {
  list() {
    return state.grouped ? [{ id: "ws1", path: state.groupedPath, sessionIds: ["sess-old"] }] : []
  },
  async resolveByPath() { return undefined },
  async create(p) { return { id: "ws:" + p, path: p, sessionIds: [], async attachSession() {}, async detachSession() {} } },
  async indexHeader() {},
}

let created = 0
const controller = {
  async create() { created += 1; return { sessionId: "brand-new-" + created } },
  async prompt() { return { accepted: true } },
}
const listeners = new Map()
const ctx = {
  effect(fn) { return fn() },
  on(e, h) { listeners.set(e, h) },
  inject(_s, cb) { cb({ sessionController: controller, effect: ctx.effect }) },
  get(name) {
    if (name === "workspaceRegistry") return registry
    if (name === "webServer") return { port: 43212 }
    return undefined
  },
}

// 0.3.0-rc.1 的行为：搬家路由一律 401
const realFetch = globalThis.fetch
globalThis.fetch = async (input, init) => {
  if (String(input).includes("/api/dsh-edit-file-workspace/move")) {
    return new Response(JSON.stringify({ ok: false, error: "unauthorized" }), { status: 401, headers: { "content-type": "application/json" } })
  }
  return realFetch(input, init)
}

process.env.DSH_HOME = dataDir
const port = 39096
apply(ctx, { port, token: "t", cwd: join(root, "workspace"), statePath, approvalTimeoutMs: 3000, modelProvider: "", model: "", autoGroup: true, autoGroupRoot: groupRoot })
const auth = { "x-bridge-token": "t", "content-type": "application/json" }
const url = "http://127.0.0.1:" + port
for (let i = 0; i < 40; i++) { try { await fetch(url + "/health", { headers: auth }); break } catch { await new Promise(r => setTimeout(r, 50)) } }
const inbound = (body) => fetch(url + "/inbound", { method: "POST", headers: auth, body: JSON.stringify({ convKey: "group:K", text: "hi", ...body }) }).then(r => r.json())

// 1) 已在这个分组目录里：只补挂载，不新建
const r1 = await inbound({ auto_group: true, auto_group_root: groupRoot })
check(r1.ok === true && r1.sessionId === "sess-old", "existing grouped session keeps its id")
check(created === 0, "no new session is created when it is already in the group dir")

// 2) 在别的目录、搬家 401：保留原会话，绝不重建
state.grouped = false
const r2 = await inbound({ auto_group: true, auto_group_root: groupRoot })
check(r2.ok === true && r2.sessionId === "sess-old", "move failure keeps the original session (context preserved)")
check(created === 0, "a failed move never spawns a replacement session")

// 3) /rebind 对已在目标目录的会话只是补挂载
state.grouped = true
const r3 = await fetch(url + "/rebind", { method: "POST", headers: auth, body: JSON.stringify({ convKey: "group:K", auto_group: true, auto_group_root: groupRoot }) }).then(r => r.json())
check(r3.ok === true && r3.sessionId === "sess-old" && r3.already === true, "rebind reports already-in-group instead of recreating")
check(created === 0, "rebind does not create a new session for an already grouped conversation")

globalThis.fetch = realFetch
if (failures.length) { console.error(failures.length + " failure(s)"); process.exit(1) }
console.log("ALL PASS (autogroup-keep)")
process.exit(0)