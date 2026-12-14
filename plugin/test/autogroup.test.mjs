import { mkdtemp } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { apply } from "../lib/index.js"

const failures = []
const check = (c, l) => { if (c) console.log("ok   " + l); else { failures.push(l); console.log("FAIL " + l) } }
const dataDir = await mkdtemp(join(tmpdir(), "qq-autogroup-"))
const root = await mkdtemp(join(tmpdir(), "qq-grouproot-"))
const defaultCwd = join(dataDir, "workspace")
const created = [];
const moves = [];
const controller = {
  async create(req) { created.push(req.cwd); return { sessionId: "s" + created.length } },
  async prompt() { return { accepted: true } },
}
const listeners = new Map()
// 0.3.0-rc1 起回环 HTTP 上的 move 路由要鉴权（401），attach 改走进程内 workspaceRegistry
const attaches = [];
const registry = {
  list() { return [] },
  async resolveByPath() { return undefined },
  async create(path, title) {
    return {
      id: "ws:" + path,
      path,
      title,
      sessionIds: [],
      async attachSession(id) { attaches.push({ id, path }) },
      async detachSession() {},
    }
  },
}
const ctx = {
  effect(fn) { return fn() },
  on(e, h) { listeners.set(e, h) },
  inject(_s, cb) { cb({ sessionController: controller, effect: ctx.effect }) },
  get(name) {
    if (name === "webServer") return { port: 43210 }
    if (name === "workspaceRegistry") return registry
    return undefined
  },
}
const realFetch = globalThis.fetch
globalThis.fetch = async (input, init) => {
  const u = String(input)
  if (u.includes("/api/dsh-edit-file-workspace/move")) {
    moves.push(JSON.parse(String(init?.body ?? "{}")))
    return new Response(JSON.stringify({ ok: true, value: { workspaces: [] } }), { status: 200, headers: { "content-type": "application/json" } })
  }
  return realFetch(input, init)
}
process.env.DSH_HOME = dataDir
const port = 39094
apply(ctx, { port, token: "t", cwd: defaultCwd, statePath: join(dataDir, "state.json"), approvalTimeoutMs: 3000 })
const auth = { "x-bridge-token": "t", "content-type": "application/json" }
const url = "http://127.0.0.1:" + port
for (let i = 0; i < 40; i++) { try { await fetch(url + "/health", { headers: auth }); break } catch { await new Promise(r => setTimeout(r, 50)) } }
const send = (conv, extra) => fetch(url + "/inbound", { method: "POST", headers: auth, body: JSON.stringify({ convKey: conv, text: "hi", ...extra }) }).then(r => r.json())

await send("group:A", { auto_group: true, auto_group_root: root })
check(created[0] && created[0].startsWith(root), "ON + filled root -> per-conv dir under configured root")
check(attaches.some(a => a.id === "s1" && a.path.startsWith(root)), "new session is attached in-process to its workspace")
check(moves.length === 0, "attach does not go through the authenticated loopback route")
await send("group:B", { auto_group: true, auto_group_root: "" })
check(created[1] === defaultCwd, "ON + empty root -> default cwd")
const attachesBefore = attaches.length
await send("group:C", { auto_group: false, auto_group_root: root })
check(created[2] === defaultCwd, "OFF -> default cwd (no grouping)")
check(attaches.length === attachesBefore, "OFF issues no workspace attach")

globalThis.fetch = realFetch
if (failures.length) { console.error(failures.length + " failure(s)"); process.exit(1) }
console.log("ALL PASS (autogroup)")
process.exit(0)