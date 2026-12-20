"""C2C auto-suggest delivery: SDK suggest_prompt on text/markdown and state=20 stream closure."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
import main as botmod
from main import DSHBot

FAILURES = 0
def check(cond, label, extra=""):
    global FAILURES
    print(('ok   ' if cond else 'FAIL ') + label + ((" " + extra) if extra and not cond else ""))
    if not cond: FAILURES += 1

class FakeAPI:
    def __init__(self, fail_states=None):
        self.posts = []
        self.streams = []
        self.fail_states = set(fail_states or ())
    async def post_c2c_message(self, **kw):
        self.posts.append(kw)
        return {'id': 'm1'}
    async def post_group_message(self, **kw):
        self.posts.append({'group': True, **kw})
        return {'id': 'g1'}
    async def post_c2c_stream_message(self, openid, **kw):
        if kw.get('input_state') in self.fail_states:
            raise RuntimeError(f"rejected state {kw.get('input_state')}")
        self.streams.append({'openid': openid, **kw})
        return {'id': 's1'}

OPENID = 'A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4'
CONV = 'c2c:' + OPENID

def make_target(kind='c2c', openid=OPENID):
    t = type('T', (), {})()
    t.kind = kind
    t.openid = openid
    t.conv_key = ('c2c:' if kind == 'c2c' else 'group:') + openid
    t.last_msg_id = 'M1'
    t.passive_slot = lambda: 'M1'
    return t

def make_bot(api=None):
    bot = DSHBot.__new__(DSHBot)
    bot.config = type('C', (), {'max_chars': 10, 'md_auto': False})()
    bot.api = api if api is not None else FakeAPI()
    bot.targets = {CONV: make_target()}
    bot._msg_seq = 0
    bot._streams = {}
    bot._streamed_turns = {}
    bot._suppress_reply = set()
    bot._stream_locks = {}
    bot._stream_holdoff = {}
    bot.sent = []
    bot._persist_streams = lambda: None
    bot._spawn_files = lambda *a: None
    bot._bump = lambda *a: None
    bot._readable_at = lambda chunk, target: chunk
    bot._pool_sent = lambda *a: None
    bot._note_bot_say = lambda *a: None
    bot.rt_bool = lambda k, d=False: True if k in ('stream_enabled', 'enabled', 'c2c_enabled') else d
    bot.rt_float = lambda k, d=0.0: 0.0
    bot.rt_int = lambda k, d=0: d
    async def fake_send_text(conv, text, **kw):
        bot.sent.append((text, kw))
    bot.send_text = fake_send_text
    return bot

async def main():
    # normalize
    check(botmod.normalize_suggestions(None) == [], '空建议 -> []')
    long = '字' * 25
    norm = botmod.normalize_suggestions([' 继续 ', '继续', '', long, '4', '5'])
    check(norm == [{'text': '继续'}, {'text': '字' * 20}, {'text': '4'}], '最多3条/去重/去空/每条20字截断', repr(norm))

    # _post direct
    bot = make_bot()
    t = bot.targets[CONV]
    await bot._post(t, '你好', keyboard=None, msg_id='M1', markdown=False, suggest_prompt=[{'text': '继续'}] )
    check(bot.api.posts[-1].get('suggest_prompt') == [{'text': '继续'}], 'C2C 文本消息附带 suggest_prompt')
    await bot._post(t, '**你好**', keyboard=None, msg_id='M1', markdown=True, suggest_prompt=[{'text': '展开'}])
    check(bot.api.posts[-1].get('suggest_prompt') == [{'text': '展开'}] and bot.api.posts[-1].get('msg_type') == 2, 'C2C Markdown 消息附带 suggest_prompt')
    group = make_target('group', 'B1B2C3D4E5F6B1B2C3D4E5F6B1B2C3D4')
    await bot._post(group, '你好', keyboard=None, msg_id='M1', markdown=False, suggest_prompt=[{'text': '继续'}])
    check('suggest_prompt' not in bot.api.posts[-1], '群聊消息不带 suggest_prompt')

    # send_text: only the last chunk carries suggest
    bot = make_bot()
    chunks = []
    async def fake_chunk(target, chunk, *, keyboard, suggest=None):
        chunks.append((chunk, suggest))
    bot._send_chunk = fake_chunk
    bot._rate_limited = lambda k: False
    bot._count_send = lambda k: None
    bot._last_sent = {}
    async def send_text_test():
        bot.rt_int = lambda k, d=0: 10
        await botmod.DSHBot.send_text(bot, CONV, 'abcdefghijklmnopqrstuvwxyz', suggest=[{'text': '继续'}])
    await send_text_test()
    check(len(chunks) >= 2 and chunks[-1][1] == [{'text': '继续'}] and all(c[1] is None for c in chunks[:-1]), '多片发送只在最后一片带 suggest', repr(chunks))

    # append-mode stream (suggestion turn): state=1 append deltas, then empty state=20 append + suggest
    bot = make_bot()
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': False, 'turnId': 't1', 'append': True})
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': True, 'turnId': 't1', 'append': True, 'suggest': [{'text': '继续'}]})
    frames = bot.api.streams
    check([f.get('input_state') for f in frames] == [1, 20], 'append 流式：state=1 正文 + state=20 空收尾', repr([f.get('input_state') for f in frames]))
    check(all(f.get('input_mode') == 'append' for f in frames), '有建议时全程 append（不混用 replace）')
    check(frames[0].get('content_raw') == '完整回答' and frames[-1].get('content_raw') == '', '正文由 state=1 下发，state=20 为空正文')
    check(frames[-1].get('suggest_prompt') == [{'text': '继续'}] and 'suggest_prompt' not in frames[0], 'suggest_prompt 只在 state=20 帧')
    check(not bot.sent, '流式正常收尾不发降级普通消息')
    check(frames[-1].get('msg_seq') == frames[0].get('msg_seq') + 1, 'append 模式 msg_seq 逐帧递增（对齐官方示例）', repr([f.get('msg_seq') for f in frames]))

    # final state=20 waits for platform/client to apply the last content frame
    bot = make_bot()
    waits = []
    original_sleep = botmod.asyncio.sleep
    async def record_sleep(seconds):
        waits.append(seconds)
    botmod.asyncio.sleep = record_sleep
    try:
        await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': False, 'turnId': 'w1', 'append': True})
        await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': True, 'turnId': 'w1', 'append': True, 'suggest': [{'text': '继续'}]})
    finally:
        botmod.asyncio.sleep = original_sleep
    check(any(0 < w <= 0.5 for w in waits), 'state=20 收尾前等待平台应用最后一帧', repr(waits))

    # append stream where final text grows: append only missing suffix, then empty state=20
    bot = make_bot()
    await bot._handle_stream({'convKey': CONV, 'text': '第一段', 'final': False, 'turnId': 'p1', 'append': True})
    await bot._handle_stream({'convKey': CONV, 'text': '第一段第二段', 'final': True, 'turnId': 'p1', 'append': True, 'suggest': [{'text': '继续'}]})
    frames = bot.api.streams
    check([f.get('input_state') for f in frames] == [1, 1, 20], 'append 文本变长：补后缀 state=1 后 state=20', repr([(f.get('input_state'), f.get('input_mode'), f.get('content_raw')) for f in frames]))
    check(frames[0].get('content_raw') == '第一段' and frames[1].get('content_raw') == '第二段' and frames[2].get('content_raw') == '', 'append 只发未下发后缀（不丢字、不重复）')
    check(frames[-1].get('suggest_prompt') == [{'text': '继续'}] and not bot.sent, '空 state=20 带建议且不降级')
    check([f.get('msg_seq') for f in frames] == [frames[0]['msg_seq'], frames[0]['msg_seq']+1, frames[0]['msg_seq']+2], 'append 多帧 msg_seq 连续递增')

    # stream without suggestions unchanged: replace + state 10, no suggest_prompt
    bot = make_bot()
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': False, 'turnId': 't2'})
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': True, 'turnId': 't2'})
    check([f.get('input_state') for f in bot.api.streams] == [1, 10] and all(f.get('input_mode') == 'replace' for f in bot.api.streams) and all('suggest_prompt' not in f for f in bot.api.streams), '无建议流式保持原版 replace/state=10')
    check(len({f.get('msg_seq') for f in bot.api.streams}) == 1, 'replace 模式 msg_seq 保持固定')

    # state=20 rejected -> fallback original state=10 close without suggestions
    bot = make_bot(FakeAPI(fail_states={20}))
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': False, 'turnId': 'p4', 'append': True})
    await bot._handle_stream({'convKey': CONV, 'text': '完整回答', 'final': True, 'turnId': 'p4', 'append': True, 'suggest': [{'text': '继续'}]})
    frames = bot.api.streams
    check([f.get('input_state') for f in frames] == [1, 10], 'state=20 被拒时退回 state=10 关闭', repr([f.get('input_state') for f in frames]))
    check(all('suggest_prompt' not in f for f in frames) and not bot.sent, '回退不中断流且不补发重复消息')

    print('ALL PASS' if FAILURES == 0 else f'{FAILURES} FAILED')
    return 0 if FAILURES == 0 else 1

sys.exit(asyncio.run(main()))
