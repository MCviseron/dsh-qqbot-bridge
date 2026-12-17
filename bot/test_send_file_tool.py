"""qq_send_file 工具的执行体：成功回执 / 失败带回码 / 路径白名单 / 群与私聊分流。"""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-sendfile-"))
import asyncio, dataclasses, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from main import DSHBot, load_config

failures = 0
def check(cond, label):
    global failures
    print(("ok   " if cond else "FAIL ") + label)
    failures += 0 if cond else 1


class FakeAPIError(Exception):
    def __init__(self, message, code=None, status=None, trace_id=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.trace_id = trace_id


class StubAPI:
    def __init__(self):
        self.calls = []
        self.fail = None

    async def upload_group_media(self, **kw):
        self.calls.append(("group", kw))
        if self.fail is not None: raise self.fail
        return {"id": "GMID"}

    async def upload_c2c_media(self, **kw):
        self.calls.append(("c2c", kw))
        if self.fail is not None: raise self.fail
        return {"id": "CMID"}


class RT:
    def __init__(self, data=None): self.data = data or {}
    def get_bool(self, key, default=True):
        return self.data.get(key, default)
    def get_int(self, key, default=0): return self.data.get(key, default)
    def get_float(self, key, default=0.0): return self.data.get(key, default)
    def get_str(self, key, default=""): return self.data.get(key, default)
    def get(self, key, default=None): return self.data.get(key, default)


def make_bot(root):
    config = dataclasses.replace(load_config(), send_file_roots=(str(root),))
    bot = DSHBot.__new__(DSHBot)
    bot.config = config
    bot.api = StubAPI()
    bot.targets = {}
    bot.pool = {}
    bot.pool_idx = {}
    bot._streams = {}
    bot.rt = RT()
    return bot


async def main():
    root = Path(_tempfile.mkdtemp(prefix="qqbot-sendfile-root-"))
    pic = root / "chart.png"
    pic.write_bytes(b"\x89PNG fake")
    doc = root / "report.pdf"
    doc.write_bytes(b"%PDF fake")
    sub = root / "folder"
    sub.mkdir()
    secret = root / ".env"
    secret.write_text("APPID=1", encoding="utf-8")
    outside = Path(_tempfile.mkdtemp(prefix="qqbot-outside-")) / "nope.png"
    outside.write_bytes(b"x")

    bot = make_bot(root)

    # 1) 成功：返回 message_id + 文件类型；群聊走 upload_group_media
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(pic)})
    check(r.get("ok") is True and r.get("message_id") == "GMID", "成功回执带 message_id")
    check(r.get("file") == "chart.png" and r.get("file_type") == 1, "回执带文件名与 file_type（png=1）")
    check(bot.api.calls and bot.api.calls[-1][0] == "group" and bot.api.calls[-1][1]["group_openid"] == "GROUP1", "群聊走 upload_group_media + group_openid")

    # 2) 私聊：走 upload_c2c_media + user_openid
    r = await bot._tool_send_file({"convKey": "c2c:USER1", "path": str(doc)})
    check(r.get("ok") is True and r.get("message_id") == "CMID", "私聊成功回执")
    check(bot.api.calls[-1][0] == "c2c" and bot.api.calls[-1][1]["user_openid"] == "USER1", "私聊走 upload_c2c_media + user_openid")
    check(r.get("file_type") == 4, "pdf 归为 file_type=4（文件）")

    # 3) 平台拒绝：ok=false，并把 SDK 的 code/status/trace_id 带回来
    bot.api.fail = FakeAPIError("鉴权失败，机器人非群成员", code=40011026, status=400, trace_id="T-123")
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(pic)})
    check(r.get("ok") is False, "平台抛错 -> ok=false（不再吞成 bool）")
    check(r.get("code") == 40011026 and r.get("status") == 400 and r.get("trace_id") == "T-123", "失败回执带上 code/status/trace_id")
    check("鉴权失败" in str(r.get("error")), "失败回执保留平台原始消息")
    bot.api.fail = None

    # 4) 路径校验
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(root / "missing.png")})
    check(r.get("ok") is False and r.get("error") == "文件不存在", "文件不存在 -> 明确报错")
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(sub)})
    check(r.get("ok") is False and "目录" in str(r.get("error")), "目录 -> 明确报错")
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(outside)})
    check(r.get("ok") is False and "允许" in str(r.get("error")), "白名单外 -> 拒绝")
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": str(secret)})
    check(r.get("ok") is False, ".env 即使在同一目录也拒绝外发")
    r = await bot._tool_send_file({"convKey": "bad-key", "path": str(pic)})
    check(r.get("ok") is False, "非法 convKey -> 拒绝")
    r = await bot._tool_send_file({"convKey": "group:GROUP1", "path": ""})
    check(r.get("ok") is False, "空 path -> 拒绝")

    # 5) 邮件路径回归：_send_file 仍返回 bool
    ok = await bot._send_file(bot._target_from_key("group:GROUP1"), str(pic))
    check(ok is True, "老 [[send_file]] 路径（_send_file 返回 bool）不受影响")

    # 6) 失败时 _send_file 返回 False
    bot.api.fail = FakeAPIError("rejected", code=1, status=400)
    ok = await bot._send_file(bot._target_from_key("group:GROUP1"), str(pic))
    check(ok is False, "老路径失败仍返回 False")

    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


sys.exit(asyncio.run(main()))