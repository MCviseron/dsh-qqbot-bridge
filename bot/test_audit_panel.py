"""安全审计回归：id 净化（H-02）、open-folder 拒文件（H-03）、bridge_token 脱敏与
stickers 鉴权（H-01）、桥接错误统一包装（M-09）、图片流式限长（M-08）。

与其他 test_*.py 同风格：python bot/test_audit_panel.py 直接跑，全绿打印 ALL PASS。
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import bridge
import panel
from runtime_config import RuntimeConfig

TOKEN = "panel-token"
RAW_BRIDGE_TOKEN = "supersecrettoken123"


class Control:
    def status(self):
        return {"running": False}

    def bridge_state(self):
        return {}

    async def perform(self, action):
        return "noop"

    def logs(self, limit):
        return []


def make_runtime(tmp: Path) -> RuntimeConfig:
    root = tmp / "workspace"
    root.mkdir()
    config = tmp / "config.json"
    config.write_text(json.dumps({
        "bridge_token": RAW_BRIDGE_TOKEN,
        "appsecret": "appsecret-value-99",
        "auto_group_root": str(root),
    }), encoding="utf-8")
    return RuntimeConfig(config)


async def panel_checks():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        runtime = make_runtime(tmp)
        old_cwd = os.getcwd()
        os.chdir(tmp)  # question/admin 队列写相对路径 state/，别污染仓库
        try:
            app = panel.build_app(Control(), runtime, TOKEN)
            async with TestClient(TestServer(app)) as client:
                good = {"x-panel-token": TOKEN}
                bad = {"x-panel-token": "wrong"}

                # H-02 question_id 净化
                for evil in ("../../evil", "a/b", "..\\evil", "x y", "q.json"):
                    resp = await client.post("/api/question", headers=good, json={
                        "convKey": "group:1", "id": evil, "question": "q", "options": []})
                    assert resp.status == 400, (evil, resp.status)
                resp = await client.post("/api/question", headers=good, json={
                    "convKey": "group:1", "id": "req-1_A", "question": "q", "options": []})
                assert resp.status == 200, await resp.text()
                assert (tmp / "state" / "questions" / "req-1_A.json").is_file()
                queued = sorted(p.name for p in (tmp / "state" / "questions").iterdir())
                assert queued == ["req-1_A.json"], queued
                print("ok   H-02 question_id 白名单净化，穿越 id 一律 400")

                # H-02 admin id 净化
                resp = await client.post("/api/admin", headers=good,
                                         json={"action": "mute", "id": "../evil"})
                assert resp.status == 400, resp.status
                assert not (tmp / "state" / "admin").exists() or not list(
                    (tmp / "state" / "admin").glob("*.json"))
                print("ok   H-02 admin id 白名单净化")

                # H-03 open-folder 拒绝文件，目录走 explorer.exe
                victim = tmp / "workspace" / "payload.exe"
                victim.write_bytes(b"MZ")
                resp = await client.post("/api/open-folder", headers=good,
                                         json={"path": str(victim)})
                assert resp.status == 400, resp.status
                folder = tmp / "workspace" / "sub"
                folder.mkdir()
                with patch.object(panel.subprocess, "Popen") as popen:
                    resp = await client.post("/api/open-folder", headers=good,
                                             json={"path": str(folder)})
                    assert resp.status == 200, await resp.text()
                    args = popen.call_args[0][0]
                    if os.name == "nt":
                        assert args[0] == "explorer.exe", args
                    assert args[1] == str(folder), args
                print("ok   H-03 open-folder 只开目录，文件 400，nt 用 explorer.exe")

                # H-01 /api/state 脱敏 bridge_token（appsecret 保持脱敏）
                resp = await client.get("/api/state", headers=good)
                text = await resp.text()
                assert resp.status == 200
                assert RAW_BRIDGE_TOKEN not in text, "bridge_token 明文泄露"
                cfg = json.loads(text)["config"]
                assert "****" in cfg["bridge_token"], cfg["bridge_token"]
                assert "****" in cfg["appsecret"], cfg["appsecret"]
                print("ok   H-01 bridge_token/appsecret 在 /api/state 中被脱敏")

                # H-01 stickers 鉴权：错 token 401；回环免 token 设计保留
                resp = await client.get("/api/stickers", headers=bad)
                assert resp.status == 401, resp.status
                resp = await client.post("/api/stickers", headers=bad,
                                         json={"action": "delete", "name": "x"})
                assert resp.status == 401, resp.status
                resp = await client.get("/api/stickers")
                assert resp.status == 200, resp.status
                print("ok   H-01 stickers 错 token 401，回环免 token 保留")
        finally:
            os.chdir(old_cwd)


async def bridge_checks():
    async def bad_json(request):
        return web.Response(text="this is not json", status=200)

    async def slow(request):
        await asyncio.sleep(5)
        return web.json_response({})

    async def big(request):
        return web.Response(body=b"\x89PNG\r\n\x1a\n" + b"0" * 200_000,
                            content_type="image/png")

    async def chunked(request):
        resp = web.StreamResponse()
        await resp.prepare(request)
        try:
            for _ in range(20):
                await resp.write(b"0" * 64 * 1024)
        except (ConnectionResetError, ConnectionAbortedError):
            pass
        return resp

    async def small_png(request):
        return web.Response(body=b"\x89PNG\r\n\x1a\n" + b"0" * 64,
                            content_type="image/png")

    app = web.Application()
    app.router.add_get("/health", bad_json)
    app.router.add_get("/slow", slow)
    app.router.add_get("/big", big)
    app.router.add_get("/chunked", chunked)
    app.router.add_get("/small.png", small_png)
    async with TestClient(TestServer(app)) as client:
        base = str(client.make_url("")).rstrip("/")

        # M-09 200 非法 JSON -> BridgeError
        c = bridge.BridgeClient(base, "")
        try:
            try:
                await c.health()
            except bridge.BridgeError as error:
                assert "invalid JSON" in str(error), str(error)
            else:
                raise AssertionError("非法 JSON 未抛 BridgeError")
        finally:
            await c.close()
        print("ok   M-09 200 非法 JSON 包装为 BridgeError")

        # M-09 超时（非 ClientError）-> BridgeError
        c = bridge.BridgeClient(base, "", timeout=0.5)
        try:
            try:
                await c.status()  # /status 未注册 -> 404 也应是 BridgeError；先测慢路由
            except bridge.BridgeError:
                pass
            try:
                await c._request("GET", "/slow")
            except bridge.BridgeError:
                # 旧版 aiohttp 会把 start 阶段超时转成 ClientOSError，
                # 两条路径都必须落在 BridgeError，不纠结具体措辞
                pass
            else:
                raise AssertionError("超时未抛 BridgeError")
        finally:
            await c.close()
        print("ok   M-09 超时包装为 BridgeError")

        # M-08 Content-Length 超限直接拒绝；无长度流式累计超限中止
        assert await bridge.download_image(base + "/big", max_bytes=1024) is None
        assert await bridge.download_image(base + "/chunked", max_bytes=1024) is None
        ok = await bridge.download_image(base + "/small.png", max_bytes=1024 * 1024)
        assert ok is not None and ok["mediaType"] == "image/png", ok
        print("ok   M-08 超限图片流式中止，正常小图仍可下载")


asyncio.run(panel_checks())
asyncio.run(bridge_checks())
print("ALL PASS")
