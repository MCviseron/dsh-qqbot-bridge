"""表情包索引与选图：情绪 → 标签打分 → 防重复挑一张。

设计照着 astrbot_plugin_nekowhale_stickers 的思路，但只做本地清单：
每张表情在 stickers.json 里带 emotion / tags / use / meme，选图全靠本地打分，
不联网、不花 token。
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 口语别名：命中即给该情绪记分。最长命中优先，避免「开心/不开心」互相污染。
EMOTION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "开心": ("哈哈", "嘿嘿", "开心", "好耶", "太好了", "笑死", "笑", "棒", "妙", "爽", "成了", "赢了", "赢"),
    "得意": ("得瑟", "得意", "牛", "稳", "拿下", "小意思", "拿下", "就这", "略"),
    "无语": ("无语", "服了", "离谱", "绷不住", "emmm", "啊这", "算了", "绝了", "看戏"),
    "疑惑": ("疑惑", "为什么", "为啥", "什么意思", "啊？", "咋回事", "不懂", "嗯？"),
    "疲惫": ("累", "困", "摆烂", "摸鱼", "忙", "加班", "上班", "打工", "歇"),
    "难过": ("难过", "呜呜", "委屈", "想哭", "emo", "心痛", "难受", "叹气"),
    "求饶": ("求求", "拜托", "球球", "救命", "帮帮我", "求你了", "please"),
    "鼓励": ("加油", "冲", "顶", "你可以", "别放弃", "支持你", "安排"),
    "赞同": ("对对", "是的", "赞同", "有道理", "没错", "确实", "同意", "收到"),
    "拒绝": ("不行", "达咩", "拒绝", "不要", "别", "算了", "打住", "nonono"),
    "亲昵": ("贴贴", "抱抱", "亲亲", "喜欢", "爱你", "摸摸", "rua", "可爱"),
    "激动": ("激动", "刺激", "撕衣", "啊啊", "冲啊", "起飞", "燃"),
}

W_NAME = 6.0
W_TAG = 2.0
W_TAG_SHORT = 1.0
W_MEME = 3.0
W_USE = 2.0
USER_ALIAS_WEIGHT = 1.3
REPLY_ALIAS_WEIGHT = 1.0


def load_index(sticker_dir: Path) -> List[Dict[str, Any]]:
    """读 stickers.json；没有清单时按文件名兜底成 emotion=无语 的条目。"""
    manifest = sticker_dir / "stickers.json"
    items: List[Dict[str, Any]] = []
    if manifest.exists():
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8"))
            for entry in raw.get("stickers") or []:
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                items.append({
                    "name": name,
                    "file": str(entry.get("file") or ""),
                    "emotion": str(entry.get("emotion") or "").strip(),
                    "tags": [str(tag).strip() for tag in (entry.get("tags") or []) if str(tag).strip()],
                    "use": str(entry.get("use") or "").strip(),
                    "meme": str(entry.get("meme") or "").strip(),
                })
        except (OSError, ValueError):
            items = []
    if items:
        return items
    for path in sorted(sticker_dir.glob("*")):
        if path.suffix.lower() not in {".png", ".gif", ".jpg", ".jpeg", ".webp"}:
            continue
        items.append({"name": path.stem, "file": path.name, "emotion": "", "tags": [], "use": "", "meme": ""})
    return items


def emotion_scores(reply_text: str, user_text: str = "") -> Dict[str, float]:
    """按口语别名给每个情绪打分；用户那句权重更高，因为表情是用来回应对方的。"""
    scores: Dict[str, float] = {}
    for emotion, aliases in EMOTION_ALIASES.items():
        user_best = 0.0
        reply_best = 0.0
        for alias in aliases:
            weight = 1.0 if len(alias) >= 2 else 0.5
            if user_text and alias in user_text:
                user_best = max(user_best, weight)
            if alias in reply_text:
                reply_best = max(reply_best, weight)
        total = user_best * USER_ALIAS_WEIGHT + reply_best * REPLY_ALIAS_WEIGHT
        if total > 0:
            scores[emotion] = total
    return scores


def score_item(item: Dict[str, Any], text: str) -> float:
    score = 0.0
    name = str(item.get("name") or "")
    if len(name) >= 2 and name in text:
        score += W_NAME
    for tag in item.get("tags") or []:
        if not tag:
            continue
        if len(tag) == 1:
            if tag in text:
                score += W_TAG_SHORT
        elif tag in text:
            score += W_TAG
    for field, weight in (("meme", W_MEME), ("use", W_USE)):
        keyword = str(item.get(field) or "")
        if len(keyword) >= 4 and keyword in text:
            score += weight
    return score


def rank(items: Iterable[Dict[str, Any]], reply_text: str, user_text: str = "") -> List[Tuple[float, Dict[str, Any]]]:
    """先定情绪（取分数最高的那个），再在该情绪里按标签贴合度排序。"""
    pool = list(items)
    if not pool:
        return []
    scores = emotion_scores(reply_text, user_text)
    text = reply_text + "\n" + user_text
    if scores:
        best = max(scores.items(), key=lambda kv: kv[1])[0]
        scoped = [item for item in pool if item.get("emotion") == best]
        if scoped:
            pool = scoped
    ranked = [(score_item(item, text), item) for item in pool]
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return ranked


def pick(
    items: List[Dict[str, Any]],
    reply_text: str,
    user_text: str = "",
    recent: Optional[List[str]] = None,
    top_n: int = 6,
    rng: Optional[random.Random] = None,
) -> Optional[Dict[str, Any]]:
    """挑一张：情绪内 top_n 短名单里排除最近用过的，再随机取。"""
    if not items:
        return None
    randomizer = rng or random
    recent_set = set(recent or [])

    def not_recent(pool: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        kept = [item for item in pool if item.get("name") not in recent_set]
        return kept or pool

    ranked = rank(items, reply_text, user_text)
    head = [item for score, item in ranked[: max(1, int(top_n))] if score > 0]
    if not head:
        head = [item for _score, item in ranked[: max(1, int(top_n))]]
    candidates = not_recent(head)
    if not candidates:
        return None
    return randomizer.choice(candidates)
