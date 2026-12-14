"""运行统计：计数、按分钟序列、事件流。

框架只统计「自己的动作」（收了几条、发了几条、几条命令、几次失败），
不掺任何业务含义；业务统计由插件自己维护。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

DEFAULT_KEYS = (
    "messages_in",
    "messages_out",
    "commands",
    "errors",
    "dedup_hits",
    "rate_limited",
    "send_failures",
    "plugin_errors",
    "interactions",
)


class Metrics:
    """进程内统计：计数 + 最近 N 分钟的分钟级序列 + 环形事件流。"""

    def __init__(self, minutes: int = 60, events: int = 200) -> None:
        self.started_at = time.time()
        self._counters: Dict[str, int] = {key: 0 for key in DEFAULT_KEYS}
        self._series: Dict[int, Dict[str, int]] = {}
        self._minutes = max(5, int(minutes))
        self._events: List[Dict[str, Any]] = []
        self._events_limit = max(0, int(events))

    # ---- 计数 ----
    def bump(self, key: str, amount: int = 1) -> None:
        key = str(key)
        value = int(amount)
        self._counters[key] = int(self._counters.get(key, 0)) + value
        minute = int(time.time() // 60) * 60
        bucket = self._series.setdefault(minute, {})
        bucket[key] = int(bucket.get(key, 0)) + value
        self._prune()

    def counters(self) -> Dict[str, int]:
        return dict(self._counters)

    def get(self, key: str) -> int:
        return int(self._counters.get(str(key), 0))

    # ---- 序列 ----
    def _prune(self) -> None:
        cutoff = int(time.time() // 60) * 60 - self._minutes * 60
        for minute in [stamp for stamp in self._series if stamp < cutoff]:
            self._series.pop(minute, None)

    def series(self, minutes: int = 30, keys: Optional[List[str]] = None) -> Dict[str, Any]:
        """最近 N 分钟按分钟分桶（缺失的分钟补 0），给图表用。"""
        span = max(1, int(minutes))
        now_minute = int(time.time() // 60) * 60
        picked = list(keys or ["messages_in", "messages_out"])
        buckets: List[Dict[str, Any]] = []
        for index in range(span):
            stamp = now_minute - (span - 1 - index) * 60
            row = self._series.get(stamp, {})
            buckets.append({"at": stamp, **{key: int(row.get(key, 0)) for key in picked}})
        return {"minutes": span, "keys": picked, "buckets": buckets}

    # ---- 事件 ----
    def event(self, kind: str, text: str = "", **extra: Any) -> None:
        if self._events_limit <= 0:
            return
        self._events.append({"at": time.time(), "kind": str(kind), "text": str(text)[:200], **extra})
        if len(self._events) > self._events_limit:
            del self._events[: len(self._events) - self._events_limit]

    def events(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self._events[-max(1, int(limit)):]

    # ---- 快照 ----
    def uptime_s(self) -> int:
        return int(time.time() - self.started_at)

    def snapshot(self) -> Dict[str, Any]:
        return {"uptime_s": self.uptime_s(), "counters": self.counters()}
