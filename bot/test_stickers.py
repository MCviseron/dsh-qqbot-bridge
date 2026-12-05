"""表情选图的最小回归：情绪命中、防重复、兜底。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stickers


def items():
    return [
        {"name": "摸鱼中", "file": "摸鱼中.jpg", "emotion": "疲惫", "tags": ["摸鱼", "累"], "use": "偷懒休息", "meme": ""},
        {"name": "好耶", "file": "好耶.jpg", "emotion": "开心", "tags": ["好", "棒"], "use": "成了", "meme": ""},
        {"name": "疑惑企鹅", "file": "疑惑企鹅.jpg", "emotion": "疑惑", "tags": ["疑惑", "为什么"], "use": "没看懂", "meme": ""},
        {"name": "达咩", "file": "达咩.jpg", "emotion": "拒绝", "tags": ["不行", "拒绝"], "use": "拒绝", "meme": ""},
    ]


def test_emotion_pick():
    pool = items()
    assert stickers.pick(pool, "那先歇会儿吧", "今天好累")["name"] == "摸鱼中"
    assert stickers.pick(pool, "成了", "我们赢了")["name"] == "好耶"
    assert stickers.pick(pool, "没看懂", "这是什么意思")["name"] == "疑惑企鹅"
    assert stickers.pick(pool, "达咩", "不行不行")["name"] == "达咩"
    print("ok   emotion -> sticker")


def test_recent_excluded():
    pool = items() + [
        {"name": "寿来", "file": "寿来.jpg", "emotion": "开心", "tags": ["生日", "祝福"], "use": "生日", "meme": ""},
    ]
    first = stickers.pick(pool, "成了", "我们赢了")
    assert first is not None
    for _ in range(6):
        second = stickers.pick(pool, "成了", "我们赢了", recent=[first["name"]])
        assert second is not None and second["name"] != first["name"], "最近用过的不该立刻重复"
    print("ok   recent excluded")

    # 该情绪下只剩一张时必须允许重复（否则永远发不出表情）
    single = [item for item in items() if item["emotion"] == "疑惑"]
    assert stickers.pick(single, "没看懂", "这是什么意思", recent=["疑惑企鹅"]) is not None
    print("ok   single-item emotion falls back")


def test_fallback_without_emotion():
    pool = [{"name": "omg", "file": "omg.png", "emotion": "", "tags": [], "use": "", "meme": ""}]
    assert stickers.pick(pool, "随便说点", "")["name"] == "omg"
    print("ok   fallback without emotion")


def test_empty_pool():
    assert stickers.pick([], "嗨", "") is None
    print("ok   empty pool")


def test_manifest_loads():
    here = Path(__file__).resolve().parent / "assets" / "stickers"
    loaded = stickers.load_index(here)
    assert len(loaded) >= 15, loaded
    assert all(item["name"] for item in loaded)
    print("ok   manifest loads", len(loaded), "items")


test_emotion_pick()
test_recent_excluded()
test_fallback_without_emotion()
test_empty_pool()
test_manifest_loads()
print("ALL PASS")
