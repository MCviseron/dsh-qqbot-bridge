"""Runtime settings shared by the supervisor, the bot and the settings page.

Stored as bot/config.json and re-read when its mtime changes, so the panel can
flip switches without restarting anything. Keys here are behaviour-level: secrets
may be overridden too, but those only take effect when the bot process restarts.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

DEFAULTS: Dict[str, Any] = {
    # 总开关与分渠道开关
    "enabled": True,
    "c2c_enabled": True,
    "group_enabled": True,
    # 群聊行为
    "group_full_mode": True,
    "chatter_batch": 8,
    "chatter_max_s": 120,
    "chatter_cooldown_s": 45,
    "interject_hook_only": True,
    "interject_cold_s": 1200,
    "judge_join_threshold": 2,
    "judge_score_output": True,
    "judge_target_ratio": 0.3,
    "judge_silent_streak": 3,
    "judge_force_per_hour": 1,
    "send_file_timeout_s": 60,
    "metrics_keep_days": 30,
    "admin_owner_window_s": 300,
    "bot_say_memory_s": 300,
    "stuck_turn_s": 180,
    # 表情包：正文之后按语境自动补一张（选图在本地打分，不联网、不花 token）
    "sticker_auto": True,
    # 每条都配图会很吵：默认 35% 概率、至少隔 1 条回复才补一张
    "sticker_probability": 0.35,
    "sticker_min_gap": 2,
    "sticker_recent": 5,
    "sticker_blacklist": "",
    # 人设：只在新会话的第一条消息里发一次（关掉则跟以前一样）
    "persona_enabled": False,
    "persona_group": "",
    "persona_c2c": "",
    # 发送行为
    "md_auto": True,
    "ack_delay_s": 5,
    "debounce_ms": 700,
    "debounce_max_ms": 3000,
    "max_chars": 1600,
    # 群聊过滤与插话边界
    "group_allowlist": "",
    "c2c_allowlist": "",
    "bot_aliases": "蓝色大肥鱼,大肥鱼,机器人,DSH,dsh",
    "quiet_hours": "",
    # 「还在处理，请稍等…」这种占位提示：默认关闭（会打断流式、影响观感）
    "ack_enabled": False,
    # 群聊主动消息策略：A=主会话内判断（现状），B=独立判断 AI 先筛（测试）
    "group_mode": "A",
    # 群聊获取范围：true = 本端只处理 @/点名/命令，其余群消息丢弃
    "group_at_only": False,
    # 只接收「@ 了的指令」：true = 未 @ 的斜杠指令一律忽略（None = 没配过，按 group_at_only 迁移）
    "group_at_cmd_only": None,
    # 静默时段（晚间闲聊不回）：开关 + 时间段
    "quiet_enabled": True,
    # 审批决定后重发“已处理”卡片（关掉则只发一行文字确认）
    "approval_inline_redraw": True,
    "kick_confirm": True,
    "stream_retry_s": 120,
    # 自动分组：每个 QQ 会话一个独立工作区
    "auto_group": True,
    # 留空：插件会用 <插件数据目录>/auto-group。写死某个盘符在别的机器上会 mkdir 失败
    "auto_group_root": "",
    # 消息池（引用解析 + /撤回 + 插话判断的上下文窗口）
    "pool_ttl_s": 1800,
    "pool_max": 100,
    # 引用消息：识别开关、随提示词带给模型的原文上限、排查日志
    "quote_enabled": True,
    "quote_context_chars": 300,
    "quote_probe": False,
    # 流式（平台只支持单聊）
    "stream_enabled": False,
    "stream_mode": "api",
    "stream_interval_ms": 500,
    "stream_min_chars": 14,
    "stream_max_chunks": 6,
    # 图片与文件
    "image_max_mb": 8,
    # 兼容保留：图片不再跨消息复用（避免把上一位发送者的图算到下一条消息上）
    "image_cache_s": 120,
    "capture_enabled": True,
    # 频率限制：每个会话每小时最多回多少条，0=不限
    "rate_limit_per_hour": 0,
    # 桥接（改完需重启机器人）
    "bridge_url": "http://127.0.0.1:39061",
    "bridge_token": "",
    # 设置页
    "panel_host": "127.0.0.1",
    "panel_port": 39062,
    # 进程守护
    "desired_running": True,
    # 凭据覆盖（留空则用 .env）
    "appid": "",
    "appsecret": "",
}

SECRET_KEYS = {"appsecret", "bridge_token"}


class RuntimeConfig:
    """Small mtime-watched JSON config with defaults."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._data: Dict[str, Any] = dict(DEFAULTS)
        self._mtime = 0.0
        self.reload(force=True)

    def reload(self, *, force: bool = False) -> bool:
        """Reload when the file changed; returns True when values were refreshed."""
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return False
        if not force and mtime == self._mtime:
            return False
        try:
            parsed = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(parsed, dict):
            return False
        data = dict(DEFAULTS)
        data.update({key: value for key, value in parsed.items() if key in DEFAULTS})
        # 迁移：老配置只有 group_at_only，新键没写过（None）→ 沿用旧值，
        # 这样面板读回来就是真实生效的开关，而不是"看起来关着其实开着"。
        if data.get("group_at_cmd_only") is None:
            data["group_at_cmd_only"] = bool(data.get("group_at_only"))
        self._data = data
        self._mtime = mtime
        return True

    # -- typed access ------------------------------------------------------- #
    def get(self, key: str) -> Any:
        self.reload()
        return self._data.get(key, DEFAULTS.get(key))

    def get_bool(self, key: str) -> bool:
        value = self.get(key)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def get_int(self, key: str) -> int:
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            try:
                return int(DEFAULTS[key])
            except KeyError:
                return 0  # 未登记的新键不该把调用方炸掉

    def get_float(self, key: str) -> float:
        try:
            return float(self.get(key))
        except (TypeError, ValueError):
            try:
                return float(DEFAULTS[key])
            except KeyError:
                return 0.0

    def snapshot(self, *, mask_secrets: bool = True) -> Dict[str, Any]:
        self.reload()
        data = dict(self._data)
        if mask_secrets:
            for key in SECRET_KEYS:
                value = str(data.get(key) or "")
                data[key] = (value[:4] + "****" + value[-2:]) if len(value) > 6 else ("****" if value else "")
        return data


    def force_update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """把「本进程 DEFAULTS 还不认识」的新键也写进 config.json。

        守护进程（面板所在进程）比 bot 代码旧时，新版本才加的开关会落在 unknown 里；
        直接丢掉会表现成「保存不成功、开关还跟着别的开关」。写进去等重启后生效才符合直觉。
        只写文件，不改 DEFAULTS，所以对当前进程没有任何副作用。
        """
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        merged = dict(DEFAULTS)
        if isinstance(raw, dict):
            merged.update(raw)
        for key, value in (patch or {}).items():
            if key in SECRET_KEYS and isinstance(value, str) and value.strip() == "":
                continue
            merged[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
        self.reload(force=True)
        return merged

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Persist a partial update; unknown keys and blank secrets are ignored."""
        current = self.snapshot(mask_secrets=False)
        for key, value in (patch or {}).items():
            if key not in DEFAULTS:
                continue
            if key in SECRET_KEYS and isinstance(value, str) and value.strip() == "":
                continue
            current[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
        self.reload(force=True)
        return self.snapshot()
