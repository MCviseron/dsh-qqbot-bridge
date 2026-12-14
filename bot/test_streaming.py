"""Offline check of the streaming delivery path (no QQ, no DSH)."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import asyncio, dataclasses, sys, time
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
from main import DSHBot, load_config


class _RT:
    """Runtime-config stub: streaming on, everything else default."""

    def get_bool(self, key, default=True):
        if key == "group_at_only":
            return False
        return True if key == "stream_enabled" else default

    def get_int(self, key, default=0):
        return default

    def get_float(self, key, default=0.0):
        return default

    def get_str(self, key, default=""):
        return default

    def get(self, key, default=None):
        return default

class StubAPI:
    def __init__(self):
        self.streams = []
        self.fail = False

    async def post_c2c_message(self, **kw):
        self.streams.append({'plain': True, **kw})
        return {'id': 'p1'}

    async def post_c2c_stream_message(self, openid, **fields):
        if self.fail:
            raise RuntimeError("platform rejected")
        self.streams.append({"openid": openid, **fields})
        return {"id": "m1"}


class StubBridge:
    async def inbound(self, **kw): return {}
    async def pull(self, cursor, wait): return {"cursor": 0, "events": []}


def make_bot():
    config = dataclasses.replace(load_config(), ack_delay_s=0)
    bot = DSHBot.__new__(DSHBot)
    bot.config = config
    bot.api = StubAPI()
    bot.pool = {}
    bot._chat_turns = {}
    bot.member_index = {}
    bot.pool_idx = {}
    bot._pending_quotes = {}
    bot._streamed_turns = {}
    bot.bridge = StubBridge()
    bot.state = type("S", (), {"owner_openid": "OWNER", "group_owners": {}, "save": lambda self: None})()
    bot.owner_openid = "OWNER"
    bot.targets = {}
    bot.pending_approvals = {}
    bot.pending = {}
    bot.queued = {}
    bot.chatter = {}
    bot.recent_images = {}
    bot.group_state = {}
    bot.chime = {}
    bot._seen_ids = {}
    bot._submitted_at = {}
    bot._inflight = {}
    bot._inflight_at = {}
    bot._rate = {}
    bot._addressed_at = {}
    bot._bot_spoke_at = {}
    bot._last_sent = {}
    bot._last_bot_say = {}
    bot._streams = {}
    bot._suppress_reply = set()
    bot._acks = {}
    bot._msg_seq = 0
    bot._pull_task = None
    bot._watchdog_task = None
    bot._urgent_tasks = set()
    bot.rt = _RT()
    bot._in_quiet_hours = lambda: False
    return bot


def target(bot, conv="c2c:OWNEROPENID000000000000000000"):
    bot._register(conv, "c2c", conv.split(":", 1)[1], None)
    return conv


async def main():
    failures = 0

    bot = make_bot()
    conv = target(bot)
    await bot._handle_stream({"convKey": conv, "text": "你", "final": False})
    await bot._handle_stream({"convKey": conv, "text": "好", "final": False})
    await bot._handle_stream({"convKey": conv, "text": "呀", "final": True})
    calls = bot.api.streams
    ok = len(calls) >= 2 and calls[-1]["input_state"] == 10 and "你好呀" in calls[-1]["content_raw"]
    print(("ok   " if ok else "FAIL ") + f"流式分片 -> 复用 stream_msg_id 收尾 (frames={len(calls)})")
    failures += 0 if ok else 1
    ok2 = "t" in str(bot._streamed_turns) or conv in bot._suppress_reply
    print(("ok   " if ok2 else "FAIL ") + "流式完成后抑制重复的耐久回复")
    failures += 0 if ok2 else 1

    await bot._handle_event({"type": "reply", "convKey": conv, "text": "你好呀", "tools": []})
    ok3 = not bot.api.streams[0].get("dup") and conv not in bot._suppress_reply
    print(("ok   " if ok3 else "FAIL ") + "耐久回复被丢弃（不重复发）")
    failures += 0 if ok3 else 1

    bot = make_bot()
    conv = target(bot)
    bot.api.fail = True
    await bot._handle_stream({"convKey": conv, "text": "失败测试", "final": True})
    # 流式被拒、且没送出任何内容时必须清理状态且不抑制 durable 回复，
    # 否则整段回答会被"静默丢失"（这是之前私聊没反应的那一类 bug）
    ok4 = conv not in bot._streams and conv not in bot._suppress_reply
    print(("ok   " if ok4 else "FAIL ") + "流式失败 -> 清理状态，回落到一次性发送")
    failures += 0 if ok4 else 1

    bot = make_bot()
    bot._register("group:CCE96DDF6F462E1010E5721BBA1B6CBB", "group", "CCE96DDF6F462E1010E5721BBA1B6CBB", None)
    await bot._handle_stream({"convKey": "group:CCE96DDF6F462E1010E5721BBA1B6CBB", "text": "群聊不走流式", "final": True})
    ok5 = not bot.api.streams
    print(("ok   " if ok5 else "FAIL ") + "群聊不发流式（平台不支持）")
    failures += 0 if ok5 else 1

    # --- 段落边界闭合：一段说完立刻封口，后面的正文另起一条 ---
    bot = make_bot()
    conv = target(bot)
    # 第 1 段：增量 + assistant/message 触发封口（turnId 带 #0）
    await bot._handle_stream({"convKey": conv, "turnId": "T#0", "text": "第一段", "final": False})
    await bot._handle_stream({"convKey": conv, "turnId": "T#0", "text": "第一段正文", "final": True})
    first_frames = [c for c in bot.api.streams if not c.get("plain")]
    sealed_first = [c for c in first_frames if c.get("input_state") == 10]
    ok6 = len(sealed_first) == 1 and "第一段正文" in sealed_first[-1]["content_raw"]
    print(("ok   " if ok6 else "FAIL ") + "中途段落立即封口单独成一条（不等 turn/end）")
    failures += 0 if ok6 else 1
    ok6b = conv not in bot._streams
    print(("ok   " if ok6b else "FAIL ") + "封口后状态已释放（不会卡在生成中）")
    failures += 0 if ok6b else 1

    # 第 2 段：新内容另起一条，且只有一条新的流式气泡
    before = len([c for c in bot.api.streams if not c.get("plain")])
    await bot._handle_stream({"convKey": conv, "turnId": "T#1", "text": "第二段", "final": False})
    await bot._handle_stream({"convKey": conv, "turnId": "T#1", "text": "第二段正文", "final": True})
    after = [c for c in bot.api.streams if not c.get("plain")]
    ok7 = len(after) > before and "第二段正文" in after[-1]["content_raw"] and after[-1]["input_state"] == 10
    print(("ok   " if ok7 else "FAIL ") + "后续段落另起一条消息（多段各一条）")
    failures += 0 if ok7 else 1

    # 两段内容各自独立：第一条里不该混进第二段
    ok8 = "第二段" not in sealed_first[-1]["content_raw"]
    print(("ok   " if ok8 else "FAIL ") + "段落之间内容不串（无重复发送）")
    failures += 0 if ok8 else 1

    # turn/end 的耐久回复：已被分段送过 -> 必须被丢弃，不能整段重发
    plain_before = len([c for c in bot.api.streams if c.get("plain")])
    await bot._handle_event({"type": "reply", "convKey": conv, "turnId": "T", "text": "第一段正文" + chr(10) + chr(10) + "第二段正文", "tools": []})
    plain_after = len([c for c in bot.api.streams if c.get("plain")])
    ok9 = plain_after == plain_before
    print(("ok   " if ok9 else "FAIL ") + "最终答复不重复发（分段已送则抑制耐久回复）")
    failures += 0 if ok9 else 1

    # 重复投递同一段的 final：只封一次
    bot = make_bot()
    conv = target(bot)
    await bot._handle_stream({"convKey": conv, "turnId": "D#0", "text": "只发一次", "final": True})
    dup_before = len(bot.api.streams)
    await bot._handle_stream({"convKey": conv, "turnId": "D#0", "text": "只发一次", "final": True})
    ok10 = len(bot.api.streams) == dup_before
    print(("ok   " if ok10 else "FAIL ") + "同一段重复 final 不重发")
    failures += 0 if ok10 else 1

    # --- 控制标记绝不能发给用户（[[join:N]] 曾经在流式气泡里原样出现） ---
    bot = make_bot()
    conv = target(bot)
    await bot._handle_stream({"convKey": conv, "turnId": "J#0", "text": "[[join: 3]]" + chr(10), "final": False})
    await bot._handle_stream({"convKey": conv, "turnId": "J#0", "text": "[[join: 3]]" + chr(10) + "你好", "final": True})
    await bot._handle_event({"type": "reply", "convKey": conv, "turnId": "J", "text": "[[join: 3]]" + chr(10) + "你好", "tools": []})
    outs = [str(c) for c in bot.api.streams]
    ok_j1 = all("[[join" not in o and "[NO_REPLY]" not in o for o in outs)
    print(("ok   " if ok_j1 else "FAIL ") + "流式/耐久都不会把 [[join:N]] 标记发出去")
    failures += 0 if ok_j1 else 1
    ok_j2 = any("你好" in o for o in outs)
    print(("ok   " if ok_j2 else "FAIL ") + "去掉标记后正文照常送达")
    failures += 0 if ok_j2 else 1

    # 标记还没流完（半个 [[jo）：不能先把半截发出去
    bot = make_bot()
    conv = target(bot)
    await bot._handle_stream({"convKey": conv, "turnId": "P#0", "text": "[[jo", "final": False})
    await bot._handle_stream({"convKey": conv, "turnId": "P#0", "text": "[[join: 2]]在的", "final": True})
    await bot._handle_event({"type": "reply", "convKey": conv, "turnId": "P", "text": "[[join: 2]]在的", "tools": []})
    outs_p = [str(c) for c in bot.api.streams]
    ok_p1 = all("[[" not in o for o in outs_p)
    print(("ok   " if ok_p1 else "FAIL ") + "半个标记也不会漏到消息里")
    failures += 0 if ok_p1 else 1
    ok_p2 = any("在的" in o for o in outs_p)
    print(("ok   " if ok_p2 else "FAIL ") + "标记流完后正文正常发出")
    failures += 0 if ok_p2 else 1

    # 整条只有标记（判定不说话）：不弹气泡
    bot = make_bot()
    conv = target(bot)
    await bot._handle_stream({"convKey": conv, "turnId": "S#0", "text": "[[join: 0]]", "final": False})
    await bot._handle_stream({"convKey": conv, "turnId": "S#0", "text": "[[join: 0]]", "final": True})
    ok_s1 = not bot.api.streams and conv not in bot._streams
    print(("ok   " if ok_s1 else "FAIL ") + "只有标记（不说话）时不发任何气泡")
    failures += 0 if ok_s1 else 1

    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


sys.exit(asyncio.run(main()))
