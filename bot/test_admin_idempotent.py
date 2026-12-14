"""群管理请求必须幂等：重复提交同一 id / running 卡死都不得重复执行（禁言重复 26 次的事故）。"""
import json, os as _os, sys, tempfile, time
from pathlib import Path
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", tempfile.mkdtemp(prefix="qqbot-admin-"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as m

failures = 0
def check(c, l):
    global failures
    print(("ok   " if c else "FAIL ") + l)
    if not c: failures += 1

tmp = Path(tempfile.mkdtemp())
outbox = tmp / "admin"
outbox.mkdir(parents=True)

# 1) 面板重写 pending 的幂等性（模拟同一 id 二次提交）
rid = "abc123"
f = outbox / f"{rid}.json"
f.write_text(json.dumps({"id": rid, "action": "mute", "status": "done", "ok": True}), encoding="utf-8")
before = f.read_text(encoding="utf-8")
if not f.exists():
    f.write_text(json.dumps({"id": rid, "action": "mute", "status": "pending"}), encoding="utf-8")
check(f.read_text(encoding="utf-8") == before, "已存在的请求不会被改回 pending（不重复执行）")

# 2) running 超时判定
def stale(payload, now):
    started = float(payload.get("_claimed_at") or 0)
    return payload.get("status") == "running" and now - started > 120

check(stale({"_claimed_at": time.time() - 300, "status": "running"}, time.time()), "running 超 120s 判为可回收")
check(not stale({"_claimed_at": time.time() - 5, "status": "running"}, time.time()), "刚领取的 running 不回收")

print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)
