import { mkdir, mkdtemp, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { apply } from "../lib/index.js"

const failures = []
const check = (c, l) => { if (c) console.log("ok   " + l); else { failures.push(l); console.log("FAIL " + l) } }

const realFetch = globalThis.fetch
globalThis.fetch = async (input, init) => {
  if (String(input).includes("/api/dsh-edit-file-workspace/move")) {
    return new Response(JSON.stringify({ ok: false, error: "unauthorized" }), { status: 401, headers: { "content-type": "application/json" } })
  }
  return realFetch(input, init)
}

async function boot({ port, conversations, persistence, promptImpl }) {
  const root = await mkdtemp(join(tmpdir(), "qq-recover-"))
  const dataDir = join(root, "data")
  await mkdir(dataDir, { recursive: true })
  const statePath = join(dataDir, "state.json")
  const sessions = {}
  const returns = {}
  for (const [conv, session] of Object.entries(conversations)) { sessions[session] = conv }
  await writeFile(statePath, JSON.stringify({ version: 1, conversations, sessions, approvalTargets: {}, returns }))
  const created = []
  const prompts = []
  const controller = {
    async create() { const id = "fresh-" + (created.length + 1); created.push(id); return { sessionId: id } },
    async prompt(req) { prompts.push(req.sessionId); return promptImpl(req.sessionId, prompts.length) },
  }
  const registry = {
    list() { return [] },
    async resolveByPath() { return undefined },
    async create(p) { return { id: "ws:" + p, path: p, sessionIds: [], async attachSession() {}, async detachSession() {} } },
    async indexHeader() {},
  }
  const ctx = {
    effect(fn) { return fn() },
    on() {},
    inject(_s, cb) { cb({ sessionController: controller, effect: ctx.effect }) },
    get(name) {
      if (name === "workspaceRegistry") return registry
      if (name === "sessionPersistence") return persistence
      if (name === "webServer") return { port: port + 1000 }
      return undefined
    },
  }
  apply(ctx, { port, token: "t", cwd: join(root, "workspace"), statePath, approvalTimeoutMs: 3000, autoGroup: true, autoGroupRoot: join(root, "group-root") })
  const auth = { "x-bridge-token": "t", "content-type": "application/json" }
  const url = "http://127.0.0.1:" + port
  for (let i = 0; i < 40; i++) { try { await realFetch(url + "/health", { headers: auth }); break } catch { await new Promise(r => setTimeout(r, 50)) } }
  return { root, created, prompts, send: (conv) => realFetch(url + "/inbound", { method: "POST", headers: auth, body: JSON.stringify({ convKey: conv, text: "hi", auto_group: true, auto_group_root: join(root, "group-root") }) }).then(r => r.json()) }
}

// 1) 绑定的会话真的没了 → 这时才新建，且建在分组目录
const gonePersistence = {
  async stat(id) { return id === "sess-live" ? { header: { id } } : undefined },
  async list() { return [] },
}
const a = await boot({ port: 39097, conversations: { "group:L": "sess-gone" }, persistence: gonePersistence, promptImpl: async () => ({ accepted: true }) })
const ra = await a.send("group:L")
check(ra.ok === true && ra.sessionId === "fresh-1", "a vanished session is replaced by a new one")
check(a.created.length === 1, "exactly one session is created for the vanished binding")

// 2) 存储说它还在，但投递时会话已不认 → 换新会话重投一次
const livePersistence = { async stat(id) { return { header: { id } } }, async list() { return [] } }
const b = await boot({
  port: 39098,
  conversations: { "group:M": "sess-live" },
  persistence: livePersistence,
  promptImpl: async (id, n) => { if (id === "sess-live") throw new Error("Unknown agent session sess-live"); return { accepted: true } },
})
const rb = await b.send("group:M")
check(rb.ok === true && rb.sessionId === "fresh-1", "stale binding is replaced and the message is re-delivered")
check(b.prompts.length === 2 && b.prompts[0] === "sess-live" && b.prompts[1] === "fresh-1", "the retry goes to the new session")

// 3) 存储正常且会话在 → 不新建（回归保护）
const c = await boot({ port: 39099, conversations: { "group:N": "sess-live" }, persistence: livePersistence, promptImpl: async () => ({ accepted: true }) })
const rc = await c.send("group:N")
check(rc.ok === true && rc.sessionId === "sess-live", "a healthy session is reused")
check(c.created.length === 0, "no session is created when the bound one is alive")

globalThis.fetch = realFetch
if (failures.length) { console.error(failures.length + " failure(s)"); process.exit(1) }
console.log("ALL PASS (autogroup-recover)")
process.exit(0)