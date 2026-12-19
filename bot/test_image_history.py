"""Chat-history image numbering and sender attribution (bot side)."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import asyncio
import dataclasses
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path('.').resolve()))
from main import (  # noqa: E402
    DSHBot, Chatter, PooledMessage, IMG_TOKEN,
    _history_line, _number_image_lines, _body_with_image_marks,
    _image_owners, _merged_payload, _entry_item, load_config,
)

GROUP = "CCE96DDF6F462E1010E5721BBA1B6CBB"
CONV = f"group:{GROUP}"


class StubAPI:
    def __init__(self):
        self.posts = []

    async def post_group_message(self, **kw):
        self.posts.append(kw)
        return {"id": "g"}

    async def post_c2c_message(self, **kw):
        self.posts.append(kw)
        return {"id": "m"}


class StubBridge:
    def __init__(self):
        self.calls = []

    async def inbound(self, **kw):
        self.calls.append(kw)
        return {"ok": True}

    async def judge(self, conv_key, transcript, *, threshold=2, hint=""):
        return {"ok": True, "needReply": False, "note": ""}

    async def pull(self, cursor, wait):
        return {"cursor": 0, "events": []}


class RT:
    def __init__(self, **values):
        self.values = values

    def get_bool(self, key, default=True):
        return self.values.get(key, default)

    def get_int(self, key, default=0):
        return self.values.get(key, default)

    def get_float(self, key, default=0.0):
        return self.values.get(key, default)

    def get_str(self, key, default=""):
        return self.values.get(key, default)

    def get(self, key, default=None):
        return self.values.get(key, default)


def make_bot(**rt_values):
    config = dataclasses.replace(load_config(), ack_delay_s=0, debounce_s=0.0, debounce_max_s=0.0)
    bot = DSHBot.__new__(DSHBot)
    bot.config = config
    bot.api = StubAPI()
    bot.bridge = StubBridge()
    bot.state = type("S", (), {"owner_openid": "OWNER", "group_owners": {}, "save": lambda self: None})()
    bot.owner_openid = "OWNER"
    bot.rt = RT(**rt_values)
    for name in (
        "targets", "pending_approvals", "pending", "queued", "recent_images", "group_state", "chime",
        "_seen_ids", "_submitted_at", "_inflight", "_inflight_at", "_rate", "_addressed_at",
        "_bot_spoke_at", "_last_sent", "_last_bot_say", "_streams", "_acks", "_pending_quotes",
        "pool", "_judge_silent_streak", "_judge_force_at", "_judge_threshold_used",
    ):
        setattr(bot, name, {})
    bot.pool_idx = {}
    bot._streamed_turns = {}
    bot._chat_turns = {}
    bot.member_index = {}
    bot._suppress_reply = set()
    bot._urgent_tasks = set()
    bot._pull_task = None
    bot._watchdog_task = None
    bot.chatter = {}
    bot._msg_seq = 0
    bot._in_quiet_hours = lambda: False
    bot._register(CONV, "group", GROUP, "M1")
    return bot


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (f" {extra}" if extra else ""))
    return 0 if ok else 1


async def main():
    failures = 0

    # --- 纯文本渲染规则 ---
    one = _history_line("17:06", "主人（𝒟𝒶𝒾𝓈𝒾）", "", [""])
    two = _history_line("17:06", "主人（𝒟𝒶𝒾𝓈𝒾）", "", [""])
    rendered = _number_image_lines([one, two])
    failures += check(
        "两条单图消息跨行连续编号 1、2",
        rendered == ["[17:06] 主人（𝒟𝒶𝒾𝓈𝒾）: [图片1]", "[17:06] 主人（𝒟𝒶𝒾𝓈𝒾）: [图片2]"],
        str(rendered),
    )
    multi = _history_line("17:06", "主人（𝒟𝒶𝒾𝓈𝒾）", "", ["", ""])
    failures += check(
        "同一条多图紧贴冒号编号 [图片1] [图片2]",
        _number_image_lines([multi])[0] == "[17:06] 主人（𝒟𝒶𝒾𝓈𝒾）:[图片1] [图片2]",
        _number_image_lines([multi])[0],
    )
    with_owner = _history_line("17:06", "群友A", "看这个", ["", "主人"])
    failures += check(
        "文字+图且引用图标注原发送者",
        _number_image_lines([with_owner])[0] == "[17:06] 群友A: 看这个 [图片1] [图片2（主人发）]",
        _number_image_lines([with_owner])[0],
    )
    five = _body_with_image_marks("", [""] * 5)
    limited = _number_image_lines([five], limit=4)[0]
    failures += check(
        "超过实际传递数量的图不编号（顺序仍对齐实际图）",
        limited.endswith("[图片]") and limited.count("[图片") == 5 and "[图片5]" not in limited,
        limited,
    )
    failures += check("渲染后不残留内部占位符", IMG_TOKEN not in "".join(rendered))

    # --- pool transcript ---
    bot = make_bot()
    now = time.time()
    bot.pool["p1"] = PooledMessage(
        message_id="p1", conv_key=CONV, kind="group", openid=GROUP, author="群友AAAAAA",
        text=_body_with_image_marks("", [""]), outbound=False, at=now,
    )
    bot.pool["p2"] = PooledMessage(
        message_id="p2", conv_key=CONV, kind="group", openid=GROUP, author="群友BBBBBB",
        text=_body_with_image_marks("看图", ["", "主人"]), outbound=False, at=now + 0.1,
    )
    transcript = bot._pool_transcript(CONV)
    failures += check(
        "pool transcript 给每张图编号并保留发送者",
        "群友AAAAAA: [图片1]" in transcript
        and "群友BBBBBB: 看图 [图片2] [图片3（主人发）]" in transcript
        and IMG_TOKEN not in transcript,
        transcript.replace(chr(10), " | ")[:160],
    )
    hist = bot._pool_history_lines(CONV)
    failures += check(
        "pool history 行不带时间戳、可给插件逐行记账",
        len(hist) == 2 and all(not line.startswith("[") for line in hist)
        and hist[0] == "群友AAAAAA: [图片1]",
        str(hist)[:120],
    )

    # --- chatter: 纯图片消息保留发送者 ---
    bot = make_bot()
    img_a = {"mediaType": "image/png", "data": "AAA"}
    img_b = {"mediaType": "image/png", "data": "BBB"}
    await bot._buffer_chatter(CONV, "群友A", "", images=[img_a, img_b])
    entry = bot.chatter[CONV]
    if entry.timer is not None:
        entry.timer.cancel()
    shown = _number_image_lines(entry.lines)
    failures += check(
        "chatter 缓冲纯图片消息不漏发送者并编号",
        len(entry.lines) == 1 and len(entry.images[0]) == 2
        and shown[0].endswith("群友A:[图片1] [图片2]") and IMG_TOKEN not in shown[0],
        shown[0],
    )

    # --- chatter -> judge prompt ---
    bot = make_bot(interject_hook_only=False)
    bot.chatter[CONV] = Chatter(
        lines=[_history_line("17:06", "群友A", "", [""]), _history_line("17:07", "群友B", "这图？", [""])],
        images=[[img_a], [img_b]],
        first_at=time.time(), last_judge_at=0.0,
    )
    await bot._maybe_judge(CONV, force_timer=True)
    call = bot.bridge.calls[-1] if bot.bridge.calls else {}
    prompt = call.get("text", "")
    failures += check(
        "judge 提示词里的聊天历史按出现顺序编号",
        "群友A: [图片1]" in prompt and "群友B: 这图？ [图片2]" in prompt and IMG_TOKEN not in prompt,
        prompt[prompt.find("这之后群里在聊"):][:120] if prompt else "",
    )
    failures += check(
        "judge 调用附带的图片与编号顺序一致",
        [img["data"] for img in (call.get("images") or [])] == ["AAA", "BBB"],
        str(call.get("images")),
    )

    # --- chatter 中有人叫名字 -> 直接作答且保留发送者/图片 ---
    bot = make_bot()
    bot.chatter[CONV] = Chatter(
        lines=[_history_line("17:06", "群友A", "大肥鱼 看看", [""])],
        images=[[img_a]],
        first_at=time.time(), last_judge_at=0.0,
    )
    await bot._maybe_judge(CONV, force_timer=True)
    call = bot.bridge.calls[-1] if bot.bridge.calls else {}
    failures += check(
        "chatter 里被叫名字时保留发送者与图片编号",
        "【群聊插话判断】" not in call.get("text", "")
        and "群友A: 大肥鱼 看看 [图片1]" in call.get("text", "")
        and call.get("history_lines") == ["群友A: 大肥鱼 看看 [图片1]"]
        and [img["data"] for img in (call.get("images") or [])] == ["AAA"],
        str({k: call.get(k) for k in ("text", "history_lines", "images")})[:200],
    )

    # --- 合并多发送者消息的编号分配 ---
    imgs = [{"mediaType": "image/png", "data": str(i)} for i in range(5)]
    items = [
        _entry_item("图一", "群友A", imgs[0:2]),
        _entry_item("", "群友B", imgs[2:5]),
    ]
    text, sender, delivered, entries = _merged_payload([], items, imgs, "群友B")
    failures += check(
        "合并消息按实际传递顺序给图片编号并逐条归属发送者",
        delivered == imgs[:4]
        and entries[0]["images"] == 2 and entries[1]["images"] == 2
        and text == "群友A: 图一 [图片1] [图片2]\n群友B:[图片3] [图片4]",
        text.replace(chr(10), " | "),
    )
    failures += check(
        "多图发送者各自 owners 与图片顺序对齐",
        _image_owners(imgs[:2], "群友A") == ["", ""]
        and _image_owners([imgs[0], dict(imgs[1], owner="主人")], "群友A") == ["", "主人"],
    )

    # --- debounce 队列端到端 ---
    bot = make_bot(debounce_ms=0, debounce_max_ms=0)
    await bot._queue_message(CONV, "图一", "群友A", False, [img_a])
    await bot._queue_message(CONV, "", "群友B", False, [img_b, img_b])
    pending = bot.pending[CONV]
    if pending.job is not None and not pending.job.done():
        pending.job.cancel()
    await bot._flush(CONV)
    call = bot.bridge.calls[-1] if bot.bridge.calls else {}
    failures += check(
        "debounce 合并后逐条保留发送者与图片顺序",
        call.get("text", "").startswith("群友A: 图一 [图片1]\n群友B:[图片2] [图片3]")
        and [img["data"] for img in (call.get("images") or [])] == ["AAA", "BBB", "BBB"]
        and call.get("history_lines") == ["群友A: 图一 [图片1]", "群友B:[图片2] [图片3]"]
        and call.get("sender_name") == "群友B",
        str({k: call.get(k) for k in ("text", "images", "sender_name")})[:200],
    )

    # --- 回合进行中排队再合并 ---
    bot = make_bot(debounce_ms=0, debounce_max_ms=0, stuck_turn_s=3600.0)
    bot._inflight[CONV] = 1
    bot._inflight_at[CONV] = time.time()
    await bot._queue_message(CONV, "图一", "群友A", False, [img_a])
    await bot._queue_message(CONV, "", "群友B", False, [img_b])
    pending = bot.pending[CONV]
    if pending.job is not None and not pending.job.done():
        pending.job.cancel()
    await bot._flush(CONV)
    queued_entry = bot.queued.get(CONV)
    failures += check("进行中时先进入 queued 且保留逐条元数据",
                      queued_entry is not None and len(queued_entry.items) == 2,
                      str(queued_entry.items if queued_entry else None)[:160])
    bot._inflight[CONV] = 0
    await bot._drain_queued(CONV)
    call = bot.bridge.calls[-1] if bot.bridge.calls else {}
    failures += check(
        "queued 合并后仍按发送者编号且图片一一对应",
        call.get("text", "").startswith("群友A: 图一 [图片1]\n群友B: [图片2]")
        and [img["data"] for img in (call.get("images") or [])] == ["AAA", "BBB"]
        and call.get("history_lines") == ["群友A: 图一 [图片1]", "群友B: [图片2]"],
        str({k: call.get(k) for k in ("text", "images")})[:200],
    )

    # --- 单条消息仍交由插件按实际图片编号，bot 侧只传原文本 ---
    bot = make_bot()
    await bot._submit(CONV, "看看", "主人（𝒟𝒶𝒾𝓈𝒾）", True, [img_a, img_b])
    call = bot.bridge.calls[-1] if bot.bridge.calls else {}
    failures += check(
        "单条消息文本保持原文、图片原样透传",
        call.get("text", "").startswith("看看")
        and [img["data"] for img in (call.get("images") or [])] == ["AAA", "BBB"]
        and "history_lines" not in call,
        str({k: call.get(k) for k in ("text", "images")})[:160],
    )

    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
