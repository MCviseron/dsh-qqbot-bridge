/**
 * 判活：一个进程还活着吗？
 *
 * Windows 上 process.kill(pid, 0) 对「已退出但句柄还没回收」的僵尸进程会抛 EPERM；
 * 早先把 EPERM 当成「一定活着」，结果旧 supervisor 早就退出，插件还每分钟 skip spawn。
 * 所以 EPERM 时再用 tasklist 确认一次（僵尸进程在 tasklist 里是查不到的）。
 */
import { spawnSync } from 'node:child_process'

/** tasklist 里有没有这个 pid（僵尸进程 / 不存在的 pid 都是 false）。 */
export function pidListedByTasklist(pid) {
  try {
    const result = spawnSync('tasklist', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], { encoding: 'utf8', windowsHide: true })
    const out = result.stdout || ''
    return out.includes(`"${pid}"`)
  } catch (error) {
    return false
  }
}

/** 进程是否存在。probe/list 可注入，方便离线测试。 */
export function isProcessAlive(pid, { probe = (p) => process.kill(p, 0), list = pidListedByTasklist } = {}) {
  if (!Number.isInteger(pid) || pid <= 0) return false
  try {
    probe(pid)
    return true
  } catch (error) {
    if (error === null || typeof error !== 'object' || error.code !== 'EPERM') return false
  }
  try {
    return list(pid) === true
  } catch (error) {
    return false
  }
}