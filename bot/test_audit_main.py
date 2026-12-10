"""Offline audit regression tests for main.py (H-11 / H-05 / H-07 / H-08, plus M-01/M-04/M-10/L-01)."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-audit-"))
import asyncio
import dataclasses
import sys
import time
import types
from pathlib import Path

from viseron_qqbotpy import GroupMessage, User

sys.path.insert(0, str(Path(__file__).resolve().parent))
import main  # noqa: E402
from main import DSHBot, load_config  # noqa: E402

GROUP = "CCE96DDF6F462E1010E5721BBA1B6CBB"
OWNER_MEMBER = "35AD3A2431B0901EDD915A29F1AFF7F1"
MEMBER = "67BC6C00000000000000000000000099"


class StubAPI:
    def __init__(self):
        self.posts = []
        self.interaction_results = []

    async def get_group_bot_state(self, group_openid):
        return {"member_openid": "BOTMEMBER", "recv_msg_setting": "all", "allow_proactive_msg": True}

    async def get_group_member(self, group_openid, member_openid):
        raise RuntimeError("11253 capability not opened")

    async def post_group_message(self, **payload):
        self.posts.append(payload)
        return {"id": "m1"}

    async def on_interaction_result(self, interaction_id=None, code=None):
        self.interaction_results.append(code)


class StubBridge:
    def __init__(self):
        self.rebind_calls = []
        self.permission_calls = []
        self.approve_calls = []
        self.answer_calls = []

    async def rebind(self, conv_key, auto_group, root):
        self.rebind_calls.append(conv_key)
        return {"ok": True, "moved": True, "cwd": "D:/tmp/ws"}

    async def permission(self, conv_key, preset):
        self.permission_calls.append((conv_key, preset))
        return {"ok": True, "names": ["default"], "current": "default"}

    async def approve(self, approval_id, decision):
        self.approve_calls.append((approval_id, decision))
        return {"ok": True}

    async def answer_question(self, question_id, index):
        self.answer_calls.append((question_id, index))
        return {"ok": True}

    async def run_command(self, conv_key, text):
        return {}

    async def pull(self, cursor, wait_ms):
        return {"cursor": 0, "events": []}


class RT:
    def __init__(self):
        self.int_keys = []

    def get_bool(self, key, default=True):
        return False if key == "group_at_only" else default

    def get_int(self, key, default=0):
        self.int_keys.append(key)
        return 0 if key in ("debounce_ms", "debounce_max_ms") else default

    def get_float(self, key, default=0.0):
        return default

    def get_str(self, key, default=""):
        return default

    def get(self, key, default=None):
        return default


def make_bot(config=None):
    config = config or dataclasses.replace(load_config(), debounce_s=0.02, debounce_max_s=0.05, ack_delay_s=0)
    bot = DSHBot.__new__(DSHBot)
    bot.config = config
    bot.api = StubAPI()
    bot.bridge = StubBridge()
    bot.rt = RT()
    bot.pool = {}
    bot._chat_turns = {}
    bot.member_index = {}
    bot.pool_idx = {}
    bot._pending_quotes = {}
    bot.state = types.SimpleNamespace(
        owner_openid="OWNER",
        group_owners={GROUP: OWNER_MEMBER},
        save=lambda: None,
    )
    bot.owner_openid = OWNER_MEMBER
    bot.targets = {}
    bot.pending_approvals = {}
    bot.pending = {}
    bot.queued = {}
    bot.group_state = {}
    bot.chime = {}
    bot._seen_ids = {}
    bot._submitted_at = {}
    bot._inflight = {}
    bot._addressed_at = {}
    bot._bot_spoke_at = {}
    bot._last_sent = {}
    bot._last_bot_say = {}
    bot.chatter = {}
    bot.recent_images = {}
    bot._inflight_at = {}
    bot._rate = {}
    bot._decided = {}
    bot._pending_questions = {}
    bot._streams = {}
    bot._role_probe_failed_at = 0.0
    bot._msg_seq = 0
    bot._acks = {}
    bot._pull_task = None
    bot._in_quiet_hours = lambda: False
    # 离线路径：掐掉网络/落盘副作用，保留被测逻辑本身
    bot._warm_group_profile = lambda group_openid: None
    bot._bump = lambda name, n=1: None
    bot._timeline = lambda kind, text: None
    bot._pool_incoming = lambda *a, **k: None
    bot._remember_member = lambda *a, **k: None
    bot._strip_self_mention = lambda conv_key, text: text
    bot._humanize_mentions = lambda conv_key, text: text
    return bot


def group_msg(text, member=MEMBER, msg_id=None):
    return GroupMessage(
        id=msg_id or f"id-{time.time_ns()}",
        group_openid=GROUP,
        content=text,
        author=User(member_openid=member, user_openid="U1"),
        mentions=[],
        attachments=[],
    )


def post_bodies(bot):
    return [p.get("content") or (p.get("markdown") or {}).get("content", "") for p in bot.api.posts]


def interaction(button_data, user_openid="", group_member_openid=""):
    return types.SimpleNamespace(
        id="i1",
        data={"resolved": {"button_data": button_data}},
        user_openid=user_openid,
        group_member_openid=group_member_openid,
    )


async def run_cases():
    failures = []

    def check(label, ok, detail=""):
        print(("ok   " if ok else "FAIL ") + label)
        if not ok:
            failures.append(label)
            if detail:
                print("   " + str(detail)[:300])

    # H-11: import random 必须存在（~1931 行 random.random() 依赖它）
    check("H-11 main 模块带有 random", getattr(main, "random", None) is not None
          and main.random.__name__ == "random" and callable(main.random.random))

    # H-05: 显式无效 approval_id 不回退到最新待审批
    bot = make_bot()
    bot.pending_approvals = {"APR1": {"toolName": "t1"}, "APR2": {"toolName": "t2"}}
    sent = []
    async def fake_send(conv_key, text, *, keyboard=None):
        sent.append(text)
    bot.send_text = fake_send
    await bot._resolve_approval("c2c:OWNER", "allow", "BOGUS")
    check("H-05 显式无效ID被拒且不批任何操作",
          any("该审批已失效或不存在" in t for t in sent)
          and not bot.bridge.approve_calls and len(bot.pending_approvals) == 2,
          (sent, bot.bridge.approve_calls, bot.pending_approvals))
    await bot._resolve_approval("c2c:OWNER", "allow", None)
    check("H-05 空ID仍回退最新待审批", bot.bridge.approve_calls == [("APR2", "allow")], bot.bridge.approve_calls)
    await bot._resolve_approval("c2c:OWNER", "reject", "APR1")
    check("H-05 显式有效ID精确命中", bot.bridge.approve_calls[-1] == ("APR1", "reject"), bot.bridge.approve_calls)

    # H-07: 群里非主人 /分组 与 /pr 被拒
    bot = make_bot()
    await bot.on_group_at_message_create(group_msg("/分组"))
    check("H-07 非主人/分组被拒",
          any("只有主人能用" in b for b in post_bodies(bot)) and not bot.bridge.rebind_calls,
          (post_bodies(bot), bot.bridge.rebind_calls))
    bot = make_bot()
    await bot.on_group_at_message_create(group_msg("/pr"))
    check("H-07 非主人/pr被拒",
          any("只有主人能用" in b for b in post_bodies(bot)) and not bot.bridge.permission_calls,
          (post_bodies(bot), bot.bridge.permission_calls))
    bot = make_bot()
    await bot.on_group_at_message_create(group_msg("/分组", member=OWNER_MEMBER))
    check("H-07 主人/分组仍可用", bot.bridge.rebind_calls == [f"group:{GROUP}"], bot.bridge.rebind_calls)
    bot = make_bot()
    await bot.on_group_at_message_create(group_msg("/pr", member=OWNER_MEMBER))
    check("H-07 主人/pr仍可用", len(bot.bridge.permission_calls) == 1, bot.bridge.permission_calls)

    # H-08: 允许根目录内的敏感文件仍被拒
    tmp = Path(_tempfile.mkdtemp(prefix="qqbot-audit-files-"))
    for name in (".env", ".env.local", "config.json", "state.json", "bot.pid", "ok.txt"):
        (tmp / name).write_text("x", encoding="utf-8")
    bot = make_bot(dataclasses.replace(load_config(), send_file_roots=(str(tmp),)))
    denied = [n for n in (".env", ".env.local", "config.json", "state.json", "bot.pid")
              if bot._allowed_file(str(tmp / n)) is not None]
    check("H-08 敏感文件全部被拒", not denied, denied)
    check("H-08 普通文件仍放行", bot._allowed_file(str(tmp / "ok.txt")) is not None)

    # M-10: 群@专用入口按消息ID去重
    bot = make_bot()
    await bot.on_group_at_message_create(group_msg("/帮助", msg_id="dup-1"))
    await bot.on_group_at_message_create(group_msg("/帮助", msg_id="dup-1"))
    check("M-10 重投的群@消息只处理一次", len(bot.api.posts) == 1, len(bot.api.posts))

    # M-01: clicker 为空不再放行审批按钮
    bot = make_bot()
    spawns = []
    bot._spawn_approval = lambda conv_key, decision, approval_id: spawns.append((conv_key, decision, approval_id))
    await bot.on_interaction_create(interaction("允许 APR1"))
    check("M-01 空clicker审批被拒(code 4)", bot.api.interaction_results == [4] and not spawns,
          (bot.api.interaction_results, spawns))
    # 非主人 clicker 同样被拒
    bot = make_bot()
    bot._spawn_approval = lambda *a: spawns.append(a)
    await bot.on_interaction_create(interaction("允许 APR1", group_member_openid=MEMBER))
    check("M-01 非主人审批被拒(code 4)", bot.api.interaction_results == [4], bot.api.interaction_results)
    # 主人本人正常放行
    bot = make_bot()
    mine = []
    bot._spawn_approval = lambda conv_key, decision, approval_id: mine.append((decision, approval_id))
    await bot.on_interaction_create(interaction("允许 APR1", user_openid=OWNER_MEMBER))
    check("M-01 主人审批正常放行", bot.api.interaction_results == [0] and mine == [("allow", "APR1")],
          (bot.api.interaction_results, mine))

    # M-04: 提问(选择)按钮不受审批主人校验拦截
    bot = make_bot()
    bot._pending_questions = {"Q1": f"c2c:{MEMBER}"}
    await bot.on_interaction_create(interaction("选择 Q1 2", group_member_openid=MEMBER))
    check("M-04 非主人也能点提问选项", bot.api.interaction_results == [0]
          and bot.bridge.answer_calls == [("Q1", 2)] and "Q1" not in bot._pending_questions,
          (bot.api.interaction_results, bot.bridge.answer_calls))

    # L-01: _flush 去抖读运行时配置而不是只读启动 env
    bot = make_bot()
    submitted = []
    async def fake_submit(conv_key, text, sender_name, is_owner, images, chat=False):
        submitted.append(text)
    bot._submit = fake_submit
    bot.pending["c2c:X"] = types.SimpleNamespace(
        parts=["hi"], images=[], started=time.time(), sender_name="n", is_owner=True, chat=False, job=None)
    await bot._flush("c2c:X")
    check("L-01 去抖读取rt debounce_ms/debounce_max_ms",
          "debounce_ms" in bot.rt.int_keys and "debounce_max_ms" in bot.rt.int_keys and submitted == ["hi"],
          (bot.rt.int_keys, submitted))


    # 流式闭合后再发媒体/审批：平台同一用户只允许一个开放流，媒体消息会打断帧
    bot = make_bot()
    closed = []
    bot._streams["c2c:X"] = {"text": "t", "index": 1, "stream_msg_id": "m"}
    async def fake_close(conv_key):
        closed.append(conv_key)
        bot._streams.pop(conv_key, None)
        return True
    bot._close_stream = fake_close
    await bot._seal_stream_before_send("c2c:X")
    check("媒体发送前先闭合开放流", closed == ["c2c:X"] and "c2c:X" not in bot._streams, closed)

    bot = make_bot()
    closed = []
    bot._streams["c2c:Y"] = {"text": "t", "index": 1, "stream_msg_id": "m"}
    async def fake_close2(conv_key):
        closed.append(conv_key)
        bot._streams.pop(conv_key, None)
        return True
    bot._close_stream = fake_close2
    await bot._seal_stream_before_send("c2c:Y")
    check("审批卡片发送前先闭合开放流", closed == ["c2c:Y"], closed)

    bot = make_bot()
    closed = []
    async def fake_close3(conv_key):
        closed.append(conv_key)
        return True
    bot._close_stream = fake_close3
    await bot._seal_stream_before_send("c2c:NONE")
    check("没有开放流时不空调用闭合", closed == [], closed)

    print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
    return 0 if not failures else 1


sys.exit(asyncio.run(run_cases()))
