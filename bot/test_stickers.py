"""表情选图回归：情绪排序、全局去重、无情绪退化、清单加载。

历史教训（都已修）：先按情绪筛池会把「赞同」压成 1 张 → 同一张连发；
候选池内去重会在只剩 1 张时空转；无情绪时只在前 6 张里打转。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stickers


def items():
    return [
        {"name": "摸鱼中", "file": "摸鱼中.jpg", "emotion": "疲惫", "tags": ["摸鱼", "累"], "use": "偷懒休息", "meme": ""},
        {"name": "好耶", "file": "好耶.jpg", "emotion": "开心", "tags": ["好", "棒"], "use": "成了", "meme": ""},
        {"name": "疑惑企鹅", "file": "疑惑企鹅.jpg", "emotion": "疑惑", "tags": ["疑惑", "为什么"], "use": "没看懂", "meme": ""},
        {"name": "达咩", "file": "达咩.jpg", "emotion": "拒绝", "tags": ["不行", "拒绝"], "use": "拒绝", "meme": ""},
        {"name": "对的对的", "file": "对的对的.jpg", "emotion": "赞同", "tags": ["对", "没错"], "use": "附和", "meme": ""},
        {"name": "收到", "file": "收到.jpg", "emotion": "赞同", "tags": ["收到", "明白"], "use": "答应", "meme": ""},
    ]


def test_emotion_ranks_first():
    pool = items()
    for reply, user, expected in [
        ("那先歇会儿吧", "今天好累", "摸鱼中"),
        ("没看懂", "这是什么意思", "疑惑企鹅"),
        ("达咩", "不行不行", "达咩"),
    ]:
        ranked = stickers.rank(pool, reply, user)
        assert ranked[0][1]["name"] == expected, (reply, ranked[0][1]["name"], expected)
    print("ok   emotion ranks first")


def test_no_immediate_repeat():
    pool = items()
    for _ in range(30):
        picked = stickers.pick(pool, "确实是这样", "对的对的", recent=["对的对的"])
        assert picked is not None and picked["name"] != "对的对的", picked["name"]
    print("ok   never repeats the most recent sticker")


def test_global_fallback_when_all_recent():
    pool = items()
    picked = stickers.pick(pool, "收到", "", recent=[item["name"] for item in pool])
    assert picked is not None, "全部都在 recent 里也必须还一张，不能空转"
    print("ok   global fallback when everything is recent")


def test_recent_excluded_prefers_fresh():
    pool = items()
    seen = set()
    for _ in range(40):
        seen.add(stickers.pick(pool, "今天好累", "", recent=["摸鱼中"])["name"])
    assert "摸鱼中" not in seen, "recent 里的不该再出现"
    print("ok   recent excluded")


def test_without_emotion_uses_whole_list():
    manifest = stickers.load_index(Path(__file__).resolve().parent / "assets" / "stickers")
    seen = set()
    for _ in range(60):
        picked = stickers.pick(manifest, "嗯嗯", "")
        seen.add(picked["name"])
    assert len(seen) >= 8, ("无情绪时不该只在前几张里打转", sorted(seen))
    print("ok   no-emotion picks spread over", len(seen), "stickers")


def test_empty_pool():
    assert stickers.pick([], "嗨", "") is None
    print("ok   empty pool")


def test_manifest_loads():
    here = Path(__file__).resolve().parent / "assets" / "stickers"
    loaded = stickers.load_index(here)
    assert len(loaded) >= 15, loaded
    assert all(item["name"] for item in loaded)
    print("ok   manifest loads", len(loaded), "items")


test_emotion_ranks_first()
test_no_immediate_repeat()
test_global_fallback_when_all_recent()
test_recent_excluded_prefers_fresh()
test_without_emotion_uses_whole_list()
test_empty_pool()
test_manifest_loads()
print("ALL PASS")
