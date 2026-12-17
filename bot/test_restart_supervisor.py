"""`restart_supervisor` 动作的服务端接线：面板放行 + 转交 control.perform；按钮文案/action 在 client.js 里成对出现。"""
import asyncio, json, sys, tempfile
from pathlib import Path
from unittest.mock import patch
import os

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aiohttp.test_utils import TestClient, TestServer
import panel
from runtime_config import RuntimeConfig

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "panel-token"


class Control:
    def __init__(self): self.calls = []
    def status(self): return {"running": False}
    def bridge_state(self): return {}
    async def perform(self, action):
        self.calls.append(action)
        return f"did {action}"
    def logs(self, limit): return []


failures = 0
def check(cond, label):
    global failures
    print(("ok   " if cond else "FAIL ") + label)
    failures += 0 if cond else 1


async def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        (tmp / "workspace").mkdir()
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps({"bridge_token": "tok"}), encoding="utf-8")
        runtime = RuntimeConfig(cfg)
        control = Control()
        app = panel.build_app(control, runtime, TOKEN)
        async with TestClient(TestServer(app)) as client:
            good = {"x-panel-token": TOKEN}
            resp = await client.post("/api/manage", headers=good, json={"action": "restart_supervisor"})
            body = await resp.json()
            check(resp.status == 200 and body.get("ok") is True, "面板放行 restart_supervisor（200）")
            check(control.calls == ["restart_supervisor"], "action 原样转交 control.perform")
            resp = await client.post("/api/manage", headers=good, json={"action": "restart"})
            check(resp.status == 200 and control.calls[-1] == "restart", "老的 restart（重启机器人）保持可用")
            resp = await client.post("/api/manage", headers=good, json={"action": "nope"})
            check(resp.status == 400, "未知 action 仍然 400")
    check("restart_supervisor" in (ROOT / "bot" / "main.py").read_text(encoding="utf-8"), "main.py 的 perform 有 restart_supervisor 分支")
    client_js = (ROOT / "plugin" / "lib" / "client.js").read_text(encoding="utf-8")
    check("重启守护进程" in client_js and "restart_supervisor" in client_js, "设置页有「重启守护进程」按钮")
    check("重启机器人" in client_js, "原「重启」按钮改名为「重启机器人」")
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


sys.exit(asyncio.run(main()))