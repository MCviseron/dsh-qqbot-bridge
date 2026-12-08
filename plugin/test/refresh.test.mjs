import { mkdtemp, mkdir, writeFile, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { Installer } from "../lib/install.js"

const failures = []
const check = (c, l) => { if (c) console.log("ok   " + l); else { failures.push(l); console.log("FAIL " + l) } }

const dataDir = await mkdtemp(join(tmpdir(), "qq-refresh-"))
const sourceDir = await mkdtemp(join(tmpdir(), "qq-src-"))
await writeFile(join(sourceDir, "main.py"), "# new code\n")
await writeFile(join(dataDir, "install.json"), "{}")
const botDir = join(dataDir, "bot")
await mkdir(botDir, { recursive: true })
await writeFile(join(botDir, ".bridge-version"), "1.0.0\n")
await writeFile(join(botDir, "main.py"), "# old code\n")

const inst = new Installer({ dataDir, sourceDir, version: "9.9.9" })
const first = await inst.ensureFresh()
check(first.updated === true && first.previous === "1.0.0", "version mismatch triggers refresh")
check((await readFile(join(botDir, ".bridge-version"), "utf8")).trim() === "9.9.9", "marker rewritten to new version")
check((await readFile(join(botDir, "main.py"), "utf8")).includes("new code"), "sources copied")
const second = await inst.ensureFresh()
check(second.updated === false, "equal marker does not refresh")

const dataDir2 = await mkdtemp(join(tmpdir(), "qq-noinstall-"))
const inst2 = new Installer({ dataDir: dataDir2, sourceDir, version: "9.9.9" })
const ni = await inst2.ensureFresh()
check(ni.updated === false && ni.reason === "not installed", "not installed -> no refresh")

if (failures.length) { console.error(failures.length + " failure(s)"); process.exit(1) }
console.log("ALL PASS (refresh)")