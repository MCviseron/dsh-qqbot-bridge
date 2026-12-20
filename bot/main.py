"""DSH QQ bot: the QQ face of DeepSeek Harness.

Every QQ message is forwarded to the local dsh-qq-bridge DSH plugin, which owns
one DSH Session per conversation; the agent's answer comes back through the same
channel. Tool approvals are relayed to the bot owner's private chat, and only
that owner may answer them.

The viseron_qqbotpy SDK is used read-only: nothing in this file modifies it.
"""
from __future__ import annotations

import aiohttp
import argparse
import asyncio
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from viseron_qqbotpy import C2CMessage, Client, GroupMessage, Intents, Interaction
from viseron_qqbotpy import configure_logging, load_env, get_logger, load_panels

import stickers as sticker_index

from bridge import BridgeClient, BridgeError, download_image


def _ensure_std_streams() -> None:
    """pythonw 启动时没有控制台，sys.stdout/stderr 是 None，print 会直接抛错。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_dir = Path(__file__).resolve().parent / "state"
        log_dir.mkdir(parents=True, exist_ok=True)
        stream = open(log_dir / "stdout.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


_ensure_std_streams()
ROOT = Path(__file__).resolve().parent
# 机器人本身是无窗运行的；它再拉 tasklist / taskkill 时如果没带这个标志，Windows 会
# 给它分配一个新控制台（Win11 上就是弹出的 Windows Terminal 窗口），所以统一带上。
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
SG_GROUP_BASE_URL = "https://api.sgroup.qq.com"
STATE_FILE = ROOT / "state.json"
CURSOR_FILE = ROOT / "state" / "cursor.txt"

# One QQ passive reply slot expires after 5 minutes, and one user message may be
# answered at most 5 times; both limits are enforced locally before the API call.
PASSIVE_WINDOW_S = 240.0
MAX_PASSIVE_PER_MESSAGE = 5

# 消息池：缓存最近 10 分钟的收发消息，供 /撤回 挑一条撤销
MSG_POOL_TTL_S = 1800.0
MSG_POOL_MAX = 100

ALLOW_WORDS = {"允许", "同意", "可以", "批准", "y", "yes", "ok", "allow", "approve"}
DENY_WORDS = {"拒绝", "不行", "不允许", "驳回", "n", "no", "deny", "reject"}
RESET_COMMANDS = {"/reset", "reset", "/新会话", "新会话", "/重置", "重置", "清空上下文", "/清空"}
HELP_COMMANDS = {"/help", "help", "/帮助", "帮助", "/dsh"}
BIND_COMMANDS = {"/绑定", "/绑定主人", "绑定主人"}
STATE_COMMANDS = {"/状态", "/status", "状态"}
LINK_COMMANDS = {"/链接", "/邀请", "/invite", "邀请链接"}
SHOT_COMMANDS = {"/截图", "/screenshot", "/shot", "截图"}
WINDOW_COMMANDS = {"/窗口", "/windows", "窗口"}
SESSION_COMMANDS = {"/会话", "/sessions", "会话", "/当前会话"}
SWITCH_COMMANDS = {"/切会话", "/切换", "/switch", "切会话"}
BACK_COMMANDS = {"/切回", "/返回", "/back", "切回"}
USAGE_COMMANDS = {"/花费", "/用量", "/token", "/usage", "/cost", "花费", "用量"}
# /指令 与 /commands 归 DSH 指令列表（下面 handle_extra_command 里那条分支），不再和菜单混用
MENU_COMMANDS = {"/菜单", "/面板", "/menu", "菜单"}
RECALL_COMMANDS = {"/撤回", "/recall", "撤回"}
POOL_COMMANDS = {"/消息池", "/池", "/pool", "消息池"}
URGENT_EVENTS = {"approval", "notice"}
# Commands that touch the host machine, cost accounting, or a Session binding:
# non-owners may not run them (checked inside handle_extra_command).
OWNER_ONLY_COMMANDS = (
    SHOT_COMMANDS | WINDOW_COMMANDS | USAGE_COMMANDS | SESSION_COMMANDS
    | SWITCH_COMMANDS | BACK_COMMANDS | STATE_COMMANDS | LINK_COMMANDS | POOL_COMMANDS
)

CAPTURE_SCRIPT = ROOT.parent / "tools" / "window-capture.ps1"
SHOT_DIR = ROOT.parent / "shots"
# 表情包目录：随包版本在 bot/assets/stickers（npm 包里只带 bot/），
# 开发仓库里也有 assets/stickers，两个位置都认。
STICKER_DIR = ROOT / "assets" / "stickers"
if not STICKER_DIR.exists():
    STICKER_DIR = ROOT.parent / "assets" / "stickers"
# 模型想发表情包时写 [[sticker: 名字]]，机器人从 assets/stickers 里取图发出去
STICKER_MARK = re.compile(r"\[\[sticker\s*[:：]\s*([^\]]+?)\]\]", re.IGNORECASE)
NO_REPLY_MARK = "[NO_REPLY]"
# 模型偶尔会把收尾写成 "[[join:2)]]" / "[[join:2)]" / 中文括号：
# 判分与清洗共用这一条容错规则，宁可吞掉合法标记的一部分，也不能让标记漏到 QQ。
JOIN_MARK_RE = re.compile(r"\[\[\s*join\s*[:：]?\s*([0-3])\s*(?:[)）]\s*)*\]{1,2}", re.IGNORECASE)
# 连 JOIN_MARK_RE 都无法识别的残缺标记（如 "[[join:2"）：只在行首兜底整行隐藏。
JOIN_LEAK_LINE_RE = re.compile(r"(?im)^[ \t]*\[\[\s*join\b[^\n\r]*")
C2C_SUGGEST_LIMIT = 3
C2C_SUGGEST_CHARS = 20


def normalize_suggestions(value: Any) -> List[Dict[str, str]]:
    """SDK suggest_prompt: at most 3 non-empty {text} items, each <=20 chars."""
    raw = value if isinstance(value, list) else ([value] if isinstance(value, (str, dict)) else [])
    out: List[Dict[str, str]] = []
    seen = set()
    for item in raw:
        if len(out) >= C2C_SUGGEST_LIMIT:
            break
        text_value = item.get("text") if isinstance(item, dict) else item
        text = " ".join(str(text_value or "").split())
        if not text:
            continue
        text = text[:C2C_SUGGEST_CHARS].strip()
        if text and text not in seen:
            seen.add(text)
            out.append({"text": text})
    return out

# 模型用这个标记把本地文件交回 QQ：[[send_file: D:\path\pic.png]]
SEND_FILE_MARK = re.compile(r"\[\[(?:send_file|send_image|发送文件|发图)\s*[:：]\s*([^\]]+?)\]\]", re.IGNORECASE)
# 模型用这些标记控制行为；**任何发给 QQ 的正文都必须先去掉**，否则标记会原样出现在气泡里。
# 末尾不完整的标记（流式还没流完，如 "[[join:"）也要先藏起来，等它写完整。
STREAM_HOLD_RE = re.compile(r"\[\[[^\]]*$")


def effective_cmd_only(rt, at_only: bool) -> bool:
    """「仅接收@指令」的生效值。

    新键从没写过（None / 缺失）时按旧的 group_at_only 迁移：
    老版本里 at-only 同时挡住普通发言和未 @ 的指令，升级后要保持一致，不能静默放行。
    """
    if rt is None:
        return at_only
    try:
        raw = rt.get("group_at_cmd_only")
    except Exception:  # noqa: BLE001 - 老桩没有 get() 时按迁移值走
        return at_only
    if raw is None:
        return at_only
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}

def group_filter_decision(mentioned: bool, named: bool, commanded: bool, at_only: bool, cmd_only: bool) -> str:
    """群聊消息该走哪条分支。

    mentioned: 真的 @ 了机器人；named: 文本里点名/命中别名；commanded: 以 / 开头的指令。
    at_only : 「仅接收 @ 消息」—— 只管普通发言，不管指令。
    cmd_only: 「仅接收 @ 指令」—— 只管指令，不管普通发言。
    返回 'command'（走指令路径）、'addressed'（被叫到）、'chatter'（走插话判断）、'drop'（丢弃）。
    """
    if commanded:
        # 指令只看 cmd_only：没 @ 就忽略（@ 的指令照常识别）
        if cmd_only and not mentioned:
            return "drop"
        return "command"
    # 普通发言只看 at_only：没 @ 就丢弃（@ 的消息照常进入后续处理）
    if at_only and not mentioned:
        return "drop"
    if mentioned or named:
        return "addressed"
    return "chatter"

def clean_marks(text: str) -> str:
    """去掉控制标记（[[join:N]] / [NO_REPLY] / [[send_file:…]] / [[sticker:…]]）与末尾未完成的标记。"""
    out = str(text or "")
    for pattern in (JOIN_MARK_RE, SEND_FILE_MARK, STICKER_MARK):
        out = pattern.sub("", out)
    out = JOIN_LEAK_LINE_RE.sub("", out)
    if NO_REPLY_MARK in out:
        out = out.replace(NO_REPLY_MARK, "")
    out = STREAM_HOLD_RE.sub("", out)
    return out

# 扩展名 → QQ 富媒体 file_type（1 图片 2 视频 3 语音 4 文件）
FILE_TYPES = {
    ".png": 1, ".jpg": 1, ".jpeg": 1, ".gif": 1, ".webp": 1, ".bmp": 1,
    ".mp4": 2, ".mov": 2,
    ".silk": 3, ".amr": 3, ".mp3": 3, ".wav": 3,
}

CODE_FENCE = "\x60\x60\x60"
MD_LINE = re.compile(r"(^|\n)\s*(#{1,6} |[-*+] |\d+\. |\|\s*\S)")
MD_INLINE = re.compile(r"\*\*[^*\n]+\*\*")

log = get_logger()


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Config:
    """Everything the transport needs; secrets come from .env only."""

    appid: str
    secret: str
    botname: str
    bridge_url: str
    bridge_token: str
    owner_openid: str
    sandbox: bool
    http_timeout: float
    groups_enabled: bool
    group_full_mode: bool
    owner_role_check: bool
    max_chars: int
    pull_wait_ms: int
    ack_delay_s: float
    ack_text: str
    debounce_s: float
    debounce_max_s: float
    chime_min: int
    chime_cooldown_s: float
    md_auto: bool
    image_max_mb: float
    send_file_roots: Tuple[str, ...]
    bot_aliases: Tuple[str, ...]
    stale_prompt_s: float
    owner_window_s: float
    group_chat_window_s: float
    chatter_batch: int
    chatter_max_s: float
    chatter_cooldown_s: float
    bot_say_memory_s: float
    stuck_turn_s: float


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def _env_flag(name: str, default: bool) -> bool:
    raw = _env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


def load_config() -> Config:
    """Read .env + environment; fail fast with an actionable message."""
    load_env(ROOT / ".env")
    appid = _env("APPID")
    secret = _env("APPSECRET") or _env("APPSECERT")
    if not appid or not secret:
        raise SystemExit("APPID / APPSECRET missing: copy .env.example to .env and fill them in.")
    return Config(
        appid=appid,
        secret=secret,
        botname=_env("BOTNAME", "DSH"),
        bridge_url=_env("BRIDGE_URL", "http://127.0.0.1:39061"),
        bridge_token=_env("BRIDGE_TOKEN"),
        owner_openid=_env("OWNER_OPENID"),
        sandbox=_env_flag("QQ_SANDBOX", False),
        http_timeout=float(_env("HTTP_TIMEOUT", "60")),
        groups_enabled=_env_flag("GROUP_ENABLED", True),
        group_full_mode=_env_flag("GROUP_FULL_MODE", False),
        owner_role_check=_env_flag("OWNER_ROLE_CHECK", True),
        max_chars=int(_env("MAX_CHARS", "1600")),
        pull_wait_ms=int(_env("PULL_WAIT_MS", "25000")),
        ack_delay_s=float(_env("ACK_DELAY_S", "12")),
        ack_text=_env("ACK_TEXT", "（还在处理，请稍等…）"),
        debounce_s=float(_env("DEBOUNCE_MS", "1800")) / 1000.0,
        debounce_max_s=float(_env("DEBOUNCE_MAX_MS", "6000")) / 1000.0,
        chime_min=int(_env("GROUP_CHIME_MIN", "8")),
        chime_cooldown_s=float(_env("GROUP_CHIME_COOLDOWN", "240")),
        md_auto=_env_flag("MD_AUTO", True),
        image_max_mb=float(_env("IMAGE_MAX_MB", "8")),
        send_file_roots=tuple(
            part.strip() for part in _env("SEND_FILE_ROOTS", str(ROOT.parent)).split(";") if part.strip()
        ),
        bot_aliases=tuple(
            part.strip()
            for part in _env("BOT_ALIASES", "蓝色大肥鱼,大肥鱼,机器人,DSH,dsh").split(",")
            if part.strip()
        ),
        stale_prompt_s=float(_env("STALE_PROMPT_S", "90")),
        owner_window_s=float(_env("OWNER_WINDOW_S", "180")),
        group_chat_window_s=float(_env("GROUP_CHAT_WINDOW_S", "300")),
        chatter_batch=int(_env("GROUP_CHATTER_BATCH", "8")),
        chatter_max_s=float(_env("GROUP_CHATTER_MAX_S", "120")),
        chatter_cooldown_s=float(_env("GROUP_CHATTER_COOLDOWN_S", "45")),
        bot_say_memory_s=float(_env("BOT_SAY_MEMORY_S", "300")),
        stuck_turn_s=float(_env("STUCK_TURN_S", "180")),
    )


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
# QQ 把表情/图片/按钮等编码成这种内联标签，喂给模型前先清掉
MENTION_RE = re.compile(r"<@!?([0-9A-Za-z_-]{8,})>")
QAT_USER_RE = re.compile(r"<qqbot-at-user[^>]*?\bid=\"([^\"]+)\"[^>]*>", re.IGNORECASE)
INLINE_TAG = re.compile(r"<(?:faceType|img|qqbot-cmd-enter|qqbot-at-user|emoji)[^>]*>", re.IGNORECASE)


def _author_nick(message: Any) -> str:
    """The sender's nickname as the platform reports it (username, else group card)."""
    author = getattr(message, "author", None)
    for value in (
        getattr(author, "username", "") if author is not None else "",
        getattr(author, "member_nickname", "") if author is not None else "",
        getattr(message, "member_nickname", "") or "",
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def clean_content(content: Optional[str]) -> str:
    """Normalise inbound text: keep WHO was @-ed, drop only the noisy tags."""
    text = (content or "").strip()
    text = MENTION_RE.sub(lambda hit: "@群友" + short_id(hit.group(1)).upper(), text)
    text = QAT_USER_RE.sub(lambda hit: "@群友" + short_id(hit.group(1)).upper(), text)
    text = INLINE_TAG.sub("", text)
    return " ".join(text.split()).strip()


# Unnumbered image placeholders stored in history lines. They become [图片N]
# (or [图片N（owner发）] for a foreign-owned quoted image) when a transcript is rendered.
IMG_TOKEN = "\x1eIMG\x1e"
IMG_TOKEN_RE = re.compile("\x1eIMG(?:\x1f([^\x1e\n]+))?\x1e")


def _img_token(owner: str = "") -> str:
    return f"\x1eIMG\x1f{owner}\x1e" if owner else IMG_TOKEN


def _image_attachment_count(message: Any) -> int:
    """How many image attachments one QQ message carries (same cap as the downloader)."""
    attachments = getattr(message, "attachments", None)
    if not isinstance(attachments, list):
        return 0
    count = 0
    for attachment in attachments[:4]:
        if not isinstance(attachment, dict):
            continue
        kind = str(attachment.get("content_type") or "")
        if kind and not kind.lower().startswith("image/"):
            continue
        count += 1
    return count


def _image_owners(images: List[Dict[str, str]], sender_name: str) -> List[str]:
    """Per-image owner tag; empty means 'sent by the line's sender'."""
    owners: List[str] = []
    for image in images:
        owner = str(image.get("owner") or "").strip() if isinstance(image, dict) else ""
        owners.append("" if owner in ("", sender_name) else owner)
    return owners


def _body_with_image_marks(text: str, owners: List[str]) -> str:
    """Append one unnumbered placeholder per image, in delivery order."""
    body = str(text or "").strip()
    tokens = " ".join(_img_token(owner) for owner in owners)
    if not tokens:
        return body
    return f"{body} {tokens}" if body else tokens


def _speaker_row(sender: str, body: str) -> str:
    """'sender: body' with the tight colon used for image-only multi-image rows."""
    count = len(IMG_TOKEN_RE.findall(body))
    only_images = count > 0 and IMG_TOKEN_RE.sub("", body).strip() == ""
    if only_images and count > 1:
        return f"{sender}:{body}"
    if body:
        return f"{sender}: {body}"
    return f"{sender}:"


def _history_row(ts: str, sender: str, body: str) -> str:
    return f"[{ts}] {_speaker_row(sender, body)}"


def _history_line(ts: str, sender: str, text: str, owners: Optional[List[str]] = None) -> str:
    return _history_row(ts, sender, _body_with_image_marks(text, list(owners or [])))


def _number_image_lines(lines: List[str], limit: Optional[int] = None) -> List[str]:
    """Render [图片N] markers across a transcript in order of appearance.

    When limit is given, only the first limit images get numbers (matching the
    images actually attached to the model call); the rest stay plain [图片].
    """
    counter = [1]

    def swap(hit: "re.Match[str]") -> str:
        owner = (hit.group(1) or "").strip()
        if limit is not None and counter[0] > limit:
            return f"[图片（{owner}发）]" if owner else "[图片]"
        index = counter[0]
        counter[0] += 1
        return f"[图片{index}（{owner}发）]" if owner else f"[图片{index}]"

    return [IMG_TOKEN_RE.sub(swap, str(line)) for line in lines]


def _strip_stamp(line: str) -> str:
    """Drop a leading '[HH:MM] ' timestamp from a rendered transcript row."""
    text = str(line)
    if text.startswith("[") and "] " in text:
        return text.split("] ", 1)[1].strip()
    return text


def _render_image_text(text: str) -> str:
    return _number_image_lines([text])[0]


def _plain_image_marks(text: str) -> str:
    """Replace stored placeholders with plain [图片] for display text."""
    return IMG_TOKEN_RE.sub("[图片]", str(text))


def _split_history_line(line: str) -> Tuple[str, str]:
    """'[HH:MM] 名字: 内容' -> (名字, 内容); supports the tight multi-image form."""
    body = str(line)
    if body.startswith("[") and "]" in body:
        body = body.split("]", 1)[1].strip()
    name, _, rest = body.partition(":")
    return name.strip(), rest.strip()


def _allocate_entries(items: List[Dict[str, Any]], available: int, max_images: int = 4) -> List[Dict[str, Any]]:
    """Trim per-message image counts to the images actually delivered (order kept)."""
    entries: List[Dict[str, Any]] = []
    remaining = max(0, min(available, max_images))
    for item in items:
        text = str(item.get("text") or "")
        sender = str(item.get("sender") or "群友")
        want = max(0, int(item.get("count") or 0))
        take = min(want, remaining)
        owners = [str(owner or "") for owner in (item.get("owners") or [])]
        owners = (owners + [""] * take)[:take]
        if not text.strip() and take <= 0:
            continue
        entries.append({"sender": sender, "text": text, "images": take, "owners": owners})
        remaining -= take
    return entries


def _entries_text(entries: List[Dict[str, Any]]) -> str:
    """Render per-message entries with senders and numbered image markers."""
    lines = [
        _speaker_row(entry["sender"], _body_with_image_marks(entry["text"], list(entry.get("owners") or [])))
        for entry in entries
    ]
    return chr(10).join(_number_image_lines(lines))


def _merged_payload(
    parts: List[str],
    items: List[Dict[str, Any]],
    images: List[Dict[str, str]],
    sender_name: str,
    max_images: int = 4,
) -> Tuple[str, str, List[Dict[str, str]], List[Dict[str, Any]]]:
    """Resolve debounced/queued messages into (text, sender, images, entries).

    A single message keeps its raw text and lets the plugin label its images.
    A merged batch carries per-message entries so every image keeps its sender.
    """
    if not items:
        text = chr(10).join(part for part in parts if part.strip())
        return text, sender_name, list(images or [])[:max_images], []
    if len(items) == 1:
        item = items[0]
        return (
            str(item.get("text") or ""),
            str(item.get("sender") or sender_name),
            list(images or [])[:max_images],
            [],
        )
    expected = sum(max(0, int(item.get("count") or 0)) for item in items)
    delivered = list(images or [])[: max(0, min(max_images, expected))]
    entries = _allocate_entries(items, len(delivered), max_images)
    return _entries_text(entries), sender_name, delivered, entries


def _entry_item(text: str, sender: str, images: Optional[List[Dict[str, str]]]) -> Dict[str, Any]:
    imgs = list(images or [])
    return {
        "sender": str(sender or "群友"),
        "text": str(text or ""),
        "count": len(imgs),
        "owners": _image_owners(imgs, str(sender or "群友")),
    }


def _entries_from_history_lines(lines: List[str]) -> List[Dict[str, Any]]:
    """Turn rendered chatter lines back into attributed bridge entries."""
    entries: List[Dict[str, Any]] = []
    for line in lines:
        sender, body = _split_history_line(line)
        owners = [group or "" for group in IMG_TOKEN_RE.findall(body)]
        text = IMG_TOKEN_RE.sub("", body).strip()
        if not text and not owners:
            continue
        entries.append({"sender": sender or "群友", "text": text, "images": len(owners), "owners": owners})
    return entries


def looks_like_openid(value: str) -> bool:
    """Guard against answering synthetic ids such as the CLI smoke tests."""
    return len(value) >= 16 and "-" not in value and value.isalnum()


def short_id(value: str) -> str:
    """Stable short tag for an openid, so a name stays readable in chat."""
    return value[-6:] if len(value) > 6 else value


def looks_like_markdown(text: str) -> bool:
    """Whether a reply should go out as a QQ Markdown message (msg_type=2)."""
    if CODE_FENCE in text:
        return True
    if MD_LINE.search(text) is not None:
        return True
    return MD_INLINE.search(text) is not None


def chunk_text(text: str, limit: int) -> List[str]:
    """Split long answers on paragraph/line boundaries, then hard-cut."""
    if limit <= 0 or len(text) <= limit:
        return [text]
    chunks: List[str] = []
    buffer = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(buffer) + len(line) > limit:
            chunks.append(buffer)
            buffer = line
        else:
            buffer += line
    if buffer:
        chunks.append(buffer)
    return [chunk for chunk in (part.strip("\n") for part in chunks) if chunk != ""]


def parse_kick_confirm(text: str) -> Optional[Tuple[str, bool]]:
    """'踢人确认 <id> yes|no' as sent by the confirmation buttons."""
    match = re.search(r"踢人确认\s+(\S+)\s+(yes|no)", text or "", re.IGNORECASE)
    if not match:
        return None
    return match.group(1), match.group(2).lower() == "yes"


def parse_decision(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Recognise an approval answer, optionally carrying the approval id."""
    tokens = text.strip().split()
    if not tokens:
        return None, None
    head = tokens[0].strip("：:，,。.!！~～").lower()
    approval_id = tokens[1] if len(tokens) > 1 else None
    if head in ALLOW_WORDS:
        return "allow", approval_id
    if head in DENY_WORDS:
        return "reject", approval_id
    return None, None


# 命令的唯一来源：显示名 / 别名 / 说明 / 是否仅主人。
# 按钮键盘、QQ 指令面板（panels.json）和 /帮助 全部由它生成，避免三处各写一份走样。
COMMAND_SPECS: Tuple[Tuple[str, Tuple[str, ...], str, bool], ...] = (
    ("帮助", ("/帮助", "/help", "/dsh", "帮助", "help"), "用法与全部指令", False),
    ("菜单", ("/菜单", "/面板", "/menu", "菜单"), "消息内按钮面板", False),
    ("状态", ("/状态", "/status", "状态"), "授权、会话、桥接状态", True),
    ("会话", ("/会话", "/sessions", "/当前会话", "会话"), "当前绑定与可切会话", True),
    ("新会话", ("/新会话", "/reset", "/重置", "/清空", "新会话", "reset", "重置", "清空上下文"), "清空上下文重开", True),
    ("花费", ("/花费", "/用量", "/token", "/usage", "/cost", "花费", "用量"), "本会话 token 用量", True),
    ("花费 全部", ("/花费 全部",), "最近所有会话用量", True),
    ("切会话", ("/切会话", "/切换", "/switch", "切会话"), "切到指定会话（带 session id）", True),
    ("切回", ("/切回", "/返回", "/back", "切回"), "回到原来的会话", True),
    ("截图", ("/截图", "/screenshot", "/shot", "截图"), "截本机窗口发给你", True),
    ("窗口", ("/窗口", "/windows", "窗口"), "列出可截图窗口", True),
    ("消息池", ("/消息池", "/池", "/pool", "消息池"), "最近 10 分钟收发", True),
    ("撤回", ("/撤回", "/recall", "撤回"), "撤回我发的或指定那条", False),
    ("链接", ("/链接", "/邀请", "/invite", "邀请链接"), "取 DSH 邀请链接", True),
    ("绑定", ("/绑定", "/绑定主人", "绑定主人"), "把自己绑成本会话主人", False),
    ("分组", ("/分组", "/workspace", "/ws"), "迁移到独立工作区", True),
    ("指令", ("/指令", "/commands"), "DSH 侧指令列表", False),
)


def command_panel_rows(per_row: int = 3) -> List[List[Tuple[str, str]]]:
    """按钮键盘的分行结果：每行 per_row 个（data=发出去的指令，label=按钮文字）。"""
    items = [(name, alias) for name, aliases, _desc, _owner in COMMAND_SPECS for alias in (aliases[0],) if not name.startswith("花费 ")]
    rows: List[List[Tuple[str, str]]] = []
    for index in range(0, len(items), per_row):
        rows.append([(data, label) for data, label in items[index:index + per_row]])
    return rows


# 平台限制：**单个面板最多 20 条**。命令表目前 17 条，一个面板就能全挂，
# 不需要分页；留 20 作为上限，将来命令变多时再按它切分。
PANEL_LIMIT_C2C = 20
PANEL_LIMIT_GROUP = 20
PANEL_MAX_ITEMS = PANEL_LIMIT_C2C + PANEL_LIMIT_GROUP


# 官方限制（/v2/panels，2026-12 文档）：items 最多 20 个；name 最多 14 字符；
# desc 最多 30 字符；remark 最多 255 字符。超了平台直接拒绝整次同步（面板就停在旧版本）。
PANEL_NAME_MAX = 14
PANEL_DESC_MAX = 30
PANEL_REMARK_MAX = 255


def _clip(text: str, limit: int) -> str:
    """按字符数截断（平台按字符算，不是按字节）。"""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_panels_doc(page_size: int = PANEL_LIMIT_C2C) -> Dict[str, Any]:
    """QQ 指令面板：**全部命令都挂上去**，单面板上限 20 条。

    17 条命令一个面板放得下（不再分页）。**条目一律 only_admin=False**：
    群里也有别人在用同一套插件，不能被"管理员项"挡住看不到；
    权限由执行处的 owner gate 兜底（非主人发主人命令会回「该指令只能由主人使用」）。
    """
    def entries() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for _name, aliases, desc, owner_only in COMMAND_SPECS:
            out.append({
                "type": "command",
                # name 是点击后填进输入框的内容，所以用首个别名（带斜杠）
                "name": _clip(aliases[0], PANEL_NAME_MAX),
                "desc": _clip(desc, PANEL_DESC_MAX),
                # 不做管理员项：群成员的机器人也要看见全套命令，权限由 owner gate 兜底
                "only_admin": False,
            })
        return out

    def pages(prefix: str, remark: str) -> List[Dict[str, Any]]:
        items = entries()
        size = max(1, page_size)
        chunks = [items[index:index + size] for index in range(0, len(items), size)] or [[]]
        pages_out: List[Dict[str, Any]] = []
        for index, chunk in enumerate(chunks):
            pages_out.append({
                "key": f"{prefix}-{index + 1}",
                "target_type": "all",
                "remark": remark if len(chunks) == 1 else f"{remark}（{index + 1}/{len(chunks)}）",
                "items": chunk,
            })
        return pages_out

    return {"c2c": pages("c2c", "DSH 指令面板"), "group": pages("group", "DSH 群聊指令面板")}


def write_panels_doc(path: Optional[Path] = None) -> bool:
    """把命令表渲染成 panels.json；内容没变就不落盘（返回是否写过）。"""
    target = path or (ROOT / "panels" / "panels.json")
    text = json.dumps(build_panels_doc(), ensure_ascii=False, indent=2) + chr(10)
    try:
        if target.exists() and target.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return True
    except OSError:
        return False


def command_keyboard() -> Dict[str, Any]:
    """Command panel: every button sends its command as a normal message."""
    rows = []
    for row in command_panel_rows():
        buttons = []
        for data, label in row:
            buttons.append(
                {
                    "id": data,
                    "render_data": {"label": label, "visited_label": label, "style": 1},
                    "action": {
                        "type": 2,
                        "permission": {"type": 2},
                        "data": data,
                        "unsupport_tips": f"请升级 QQ 后使用按钮，或直接回复「{data}」",
                        "enter": True,
                    },
                }
            )
        rows.append({"buttons": buttons})
    return {"content": {"rows": rows}}


def card_block(title: str, quotes: List[str], options: Optional[List[str]] = None, footer: str = "") -> str:
    """QQ 卡片统一排版：粗体标题 + 引用块 + 编号选项 + 底部提示。

    机器人发的是「文本 + 按钮键盘」，不是真卡片，能用的 markdown 有限：
    粗体、引用、编号列表可靠；标题语法(##)和代码块(```)在部分客户端不渲染，不用。
    """
    lines = [f"**{title}**", ""]
    for item in quotes:
        text = str(item or "").strip()
        if text:
            lines.append("> " + text)
    if options:
        lines.append("")
        lines.extend(f"{index + 1}. {str(label)}" for index, label in enumerate(options))
    if footer.strip():
        lines.append("")
        lines.append(footer.strip())
    return chr(10).join(lines)

def question_keyboard(question_id: str, options: list) -> Dict[str, Any]:
    """One button per option; clicking answers the pending dsh question.

    QQ 的按钮宽度有限：两列排布时长文案会被截成「到了，按钮可点（…」。
    所以有长选项时改成一列一行（整行宽度），并把上限放到 20 字。
    """
    buttons = []
    labels = [str(item) for item in options[:8]]
    per_row = 1 if labels and max(len(text) for text in labels) > 8 else 2
    for index, text in enumerate(labels):
        buttons.append({
            "id": f"{question_id}:{index}",
            "render_data": {"label": text[:20], "visited_label": "✓ 已选", "style": 1},
            "action": {
                "type": 1,
                "permission": {"type": 2},
                "click_limit": 1,
                "data": f"选择 {question_id} {index}",
                "unsupport_tips": "请升级 QQ 后使用按钮，或直接回复选项序号",
            },
        })
    rows = [{"buttons": buttons[i:i + per_row]} for i in range(0, len(buttons), per_row)]
    return {"content": {"rows": rows}}


def kick_confirm_keyboard(request_id: str) -> Dict[str, Any]:
    """Owner-only second confirmation for an irreversible kick."""
    def button(label: str, style: int, data: str, visited: str) -> Dict[str, Any]:
        return {
            "id": data,
            "render_data": {"label": label, "visited_label": visited, "style": style},
            "action": {
                "type": 1,
                "permission": {"type": 2},
                "data": data,
                "unsupport_tips": "请升级 QQ 后使用按钮，或直接回复「确认踢人」/「取消踢人」",
            },
        }

    return {
        "content": {
            "rows": [
                {
                    "buttons": [
                        button("确认踢出", 3, f"踢人确认 {request_id} yes", "✓ 已踢出"),
                        button("取消", 0, f"踢人确认 {request_id} no", "✓ 已取消"),
                    ]
                }
            ]
        }
    }


def decided_keyboard(approval_id: str, label: str) -> Dict[str, Any]:
    """Keyboard for an already-decided approval: one dead button that only toasts."""
    return {
        "content": {
            "rows": [
                {
                    "buttons": [
                        {
                            "id": "1",
                            "render_data": {"label": "已处理 ✅", "visited_label": "已处理 ✅", "style": 0},
                            "action": {
                                "type": 1,
                                "permission": {"type": 0},
                                "data": f"已处理 {approval_id}"[:40],
                                "unsupport_tips": "已处理",
                            },
                        }
                    ]
                }
            ]
        }
    }


def approval_keyboard(approval_id: str) -> Dict[str, Any]:
    """Two-button keyboard: 允许 / 拒绝, clicked value carries the approval id."""

    def button(label: str, style: int, data: str, visited: str) -> Dict[str, Any]:
        return {
            "id": data,
            # visited_label：点完之后客户端把按钮就地改成这个文案（官方同款做法）
            "render_data": {"label": label, "visited_label": visited, "style": style},
            "action": {
                # 官方 dsh-qqbot 的审批键盘用的就是 action.type=1 + permission.type=2
                # （permission.type: 0 会被平台直接判成"无权限操作"）
                "type": 1,
                "permission": {"type": 2},
                "data": data,
                "unsupport_tips": "请升级 QQ 后使用按钮，或直接回复「允许」/「拒绝」",
            },
        }

    return {
        "content": {
            "rows": [
                {
                    "buttons": [
                        button("允许", 1, f"允许 {approval_id}", "✓ 已允许"),
                        button("拒绝", 0, f"拒绝 {approval_id}", "✓ 已拒绝"),
                    ]
                }
            ]
        }
    }


# --------------------------------------------------------------------------- #
# local state (owner identity + bound group owners)
# --------------------------------------------------------------------------- #
class LocalState:
    """Owner identity per bot appid, plus per-group owner bindings."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.owner_openid = ""
        self.group_owners: Dict[str, str] = {}

    def load(self) -> "LocalState":
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return self
        if isinstance(data, dict):
            owner = data.get("owner_openid")
            if isinstance(owner, str):
                self.owner_openid = owner
            bound = data.get("group_owners")
            if isinstance(bound, dict):
                self.group_owners = {str(k): str(v) for k, v in bound.items()}
        return self

    def save(self) -> None:
        payload = {"owner_openid": self.owner_openid, "group_owners": self.group_owners}
        try:
            self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as error:  # pragma: no cover - best effort
            log.warning("could not persist %s: %s", self.path, error)


# --------------------------------------------------------------------------- #
# reply target bookkeeping
# --------------------------------------------------------------------------- #
@dataclass
class Target:
    """Where latest messages of one conversation go, and the passive window."""

    conv_key: str
    kind: str
    openid: str
    last_msg_id: Optional[str] = None
    last_msg_at: float = 0.0
    passive_used: int = 0

    def remember(self, message_id: Optional[str]) -> None:
        if message_id:
            self.last_msg_id = message_id
            self.last_msg_at = time.time()
            self.passive_used = 0

    def passive_slot(self) -> Optional[str]:
        """A msg_id we may still answer passively, if one is available."""
        if not self.last_msg_id:
            return None
        if time.time() - self.last_msg_at > PASSIVE_WINDOW_S:
            return None
        if self.passive_used >= MAX_PASSIVE_PER_MESSAGE:
            return None
        self.passive_used += 1
        return self.last_msg_id


@dataclass
class PooledMessage:
    """One recent message (in or out) kept so /撤回 can reach it by index."""

    message_id: str
    conv_key: str
    kind: str
    openid: str
    author: str
    text: str
    outbound: bool
    at: float
    idx: str = ""


@dataclass
class Chatter:
    """Chatter buffered between judgments for one group."""

    lines: List[str] = field(default_factory=list)
    images: List[List[Dict[str, str]]] = field(default_factory=list)
    first_at: float = 0.0
    last_judge_at: float = 0.0
    timer: Optional[asyncio.Task] = None


@dataclass
class QueuedPrompt:
    """Messages that piled up while a turn was still running for this chat."""

    parts: List[str] = field(default_factory=list)
    items: List[Dict[str, Any]] = field(default_factory=list)
    history_lines: List[str] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)
    sender_name: str = ""
    is_owner: bool = False
    chime: bool = False
    chat: bool = False
    first_at: float = field(default_factory=time.time)


@dataclass
class Pending:
    """Messages being debounced into one prompt for a conversation."""

    parts: List[str] = field(default_factory=list)
    items: List[Dict[str, Any]] = field(default_factory=list)
    history_lines: List[str] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)
    sender_name: str = ""
    is_owner: bool = False
    chat: bool = False
    started: float = field(default_factory=time.time)
    job: Optional[asyncio.Task] = None


# --------------------------------------------------------------------------- #
# the bot
# --------------------------------------------------------------------------- #
class DSHBot(Client):
    """QQ transport in front of the dsh-qq-bridge plugin."""

    def __init__(self, intents: Intents, *, config: Config) -> None:
        super().__init__(intents, timeout=config.http_timeout, is_sandbox=config.sandbox)
        self.config = config
        self.bridge = BridgeClient(config.bridge_url, config.bridge_token)
        self.state = LocalState(STATE_FILE).load()
        self.owner_openid = config.owner_openid or self.state.owner_openid
        if config.owner_openid and config.owner_openid != self.state.owner_openid:
            self.state.owner_openid = config.owner_openid
            self.state.save()
        self.targets: Dict[str, Target] = {}
        self.pending_approvals: Dict[str, Dict[str, Any]] = {}
        self._decided: Dict[str, str] = {}
        self._streams: Dict[str, Dict[str, Any]] = {}
        self._suppress_reply: set = set()
        self._streamed_turns: Dict[str, float] = {}

        self.pending: Dict[str, Pending] = {}
        self.queued: Dict[str, QueuedPrompt] = {}
        self.chatter: Dict[str, Chatter] = {}
        self.recent_images: Dict[str, Tuple[List[Dict[str, str]], float]] = {}
        self._addressed_at: Dict[str, float] = {}
        self._bot_spoke_at: Dict[str, float] = {}
        self._last_sent: Dict[str, Tuple[str, float]] = {}
        self._last_bot_say: Dict[str, Tuple[str, float]] = {}
        self._rate: Dict[str, Tuple[int, float]] = {}
        self.rt = None  # type: ignore[assignment]
        self.group_state: Dict[str, Dict[str, Any]] = {}
        self._role_probe_failed_at = 0.0
        self._seen_ids: Dict[str, float] = {}
        self._submitted_at: Dict[str, float] = {}
        self._pending_questions: Dict[str, str] = {}  # question_id -> 投递会话，待答的提问
        self._urgent_tasks: set = set()
        self._inflight: Dict[str, int] = {}
        self._inflight_at: Dict[str, float] = {}
        self.chime: Dict[str, Dict[str, float]] = {}
        self._msg_seq = 0
        self._pull_task: Optional[asyncio.Task] = None
        self._watchdog_task: Optional[asyncio.Task] = None
        self._acks: Dict[str, asyncio.Task] = {}
        self.pool: Dict[str, PooledMessage] = {}
        self.pool_idx: Dict[str, str] = {}
        self._pending_quotes: Dict[str, Dict[str, Any]] = {}
        self._started_at = time.time()
        self._chat_turns: Dict[str, bool] = {}
        self._judge_silent_streak: Dict[str, int] = {}
        self._judge_force_at: Dict[str, float] = {}
        self._judge_threshold_used: Dict[str, int] = {}
        self._bg_tasks: set = set()
        self._owner_recent: Dict[str, float] = {}
        self._last_group_at: Dict[str, float] = {}
        self._stream_locks: Dict[str, asyncio.Lock] = {}
        self._stream_holdoff: Dict[str, float] = {}
        self._admin_confirm: Dict[str, Dict[str, Any]] = {}
        self.member_index: Dict[str, Dict[str, str]] = {}
        self._member_names: Dict[str, Dict[str, str]] = {}
        self._token: Tuple[str, float] = ("", 0.0)

    # -- lifecycle ---------------------------------------------------------- #
    async def on_ready(self) -> None:
        log.info("[%s] bot online (owner=%s)", self.config.botname, self.owner_openid or "unclaimed")
        try:
            health = await self.bridge.health()
            log.info("[%s] bridge %s (%s)", self.config.botname, health.get("service"), self.config.bridge_url)
        except BridgeError as error:
            log.warning("[%s] bridge unreachable: %s", self.config.botname, error)
        self._seed_members()  # 成员索引跨重启保留：谁发过言就一直在
        self._seed_metrics()  # 计数跨重启累计，只有「运行时长」归零
        self._bump("c2c_msgs", 0)  # 初始化并落盘计数器，仪表盘开局就有数据
        self._prune_metrics(time.time())  # 启动时清一次超过保留期的归档
        await self._prefetch_group_profiles()
        # 面板由命令表生成（有什么命令就有什么按钮），再推给 QQ
        if write_panels_doc():
            log.info("panels.json regenerated from the command table")
        await self._sync_panels()
        # 严格闭合：重启后先把上个进程遗留的流式会话关掉，再开始新回合
        try:
            await self._close_stale_streams()
        except Exception as error:  # noqa: BLE001 - must never block startup
            log.warning("stale stream cleanup failed: %s", error)
        _heartbeat()
        if self._pull_task is None or self._pull_task.done():
            self._pull_task = asyncio.create_task(self._pull_loop())
        if getattr(self, "_watchdog_task", None) is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._pull_watchdog())
        self._question_task = asyncio.create_task(self._question_loop())
        self._admin_task = asyncio.create_task(self._admin_loop())

    async def _sync_panels(self) -> None:
        """Push bot/panels/panels.json to the QQ instruction panel."""
        write_panels_doc()  # 命令表变了就先重写，避免推到旧面板
        try:
            store = await load_panels(self.api, root_dir=str(ROOT / "panels"))
            await store.sync_from_config()
            log.info("[%s] instruction panels synced", self.config.botname)
        except Exception as error:  # noqa: BLE001 - panel sync must never block startup
            log.warning("[%s] panel sync failed: %s", self.config.botname, error)

    # -- runtime settings (panel-editable, hot-reloaded) -------------------- #
    def rt_bool(self, key: str, default: bool = True) -> bool:
        return self.rt.get_bool(key) if self.rt is not None else default

    def rt_int(self, key: str, default: int = 0) -> int:
        return self.rt.get_int(key) if self.rt is not None else default

    def rt_float(self, key: str, default: float = 0.0) -> float:
        return self.rt.get_float(key) if self.rt is not None else default

    def rt_str(self, key: str, default: str = "") -> str:
        if self.rt is None:
            return default
        value = self.rt.get(key)
        return default if value is None else str(value)

    def _allowlisted(self, key: str, ident: str) -> bool:
        raw = self.rt_str(key, "")
        if raw.strip() == "":
            return True
        return any(part.strip() == ident for part in raw.split(",") if part.strip())

    def _in_quiet_hours(self) -> bool:
        if not self.rt_bool("quiet_enabled", True):
            return False
        raw = self.rt_str("quiet_hours", "").strip()
        if not raw or "-" not in raw:
            return False
        try:
            start_text, end_text = raw.split("-", 1)
            now = time.strftime("%H:%M")
            start, end = start_text.strip(), end_text.strip()
            return (start <= now < end) if start <= end else (now >= start or now < end)
        except Exception:
            return False

    def _rate_limited(self, conv_key: str) -> bool:
        limit = self.rt_int("rate_limit_per_hour", 0)
        if limit <= 0:
            return False
        count, window = self._rate.get(conv_key, (0, time.time()))
        if time.time() - window > 3600:
            count, window = 0, time.time()
        self._rate[conv_key] = (count, window)
        if count >= limit:
            log.warning("rate limited %s (%d/h)", conv_key, limit)
            return True
        return False

    def _count_send(self, conv_key: str) -> None:
        count, window = self._rate.get(conv_key, (0, time.time()))
        if time.time() - window > 3600:
            count, window = 0, time.time()
        self._rate[conv_key] = (count + 1, window)

    # -- helpers ------------------------------------------------------------ #
    @staticmethod
    def _target_from_key(conv_key: str) -> Optional[Target]:
        kind, _, openid = conv_key.partition(":")
        if not openid or kind not in {"group", "c2c"}:
            return None
        return Target(conv_key=conv_key, kind=kind, openid=openid)

    def _register(self, conv_key: str, kind: str, openid: str, message_id: Optional[str]) -> Target:
        target = self.targets.get(conv_key)
        if target is None:
            target = Target(conv_key=conv_key, kind=kind, openid=openid)
            self.targets[conv_key] = target
        target.openid = openid or target.openid
        target.remember(message_id)
        return target

    @staticmethod
    def conv_label(conv_key: str) -> str:
        """Human-facing name for a conversation key (approval cards, logs)."""
        kind, _, openid = conv_key.partition(":")
        if kind == "group":
            return f"QQ 群 …{short_id(openid)}"
        if kind == "c2c":
            return f"QQ 私聊 …{short_id(openid)}"
        return conv_key

    def source_label(self, conv_key: Any) -> str:
        """卡片上的"来源"：GUI 会话显示成「GUI 会话 <短 id>」，QQ 会话用 conv_label 的写法。"""
        text = str(conv_key or "").strip()
        if text.startswith("gui:"):
            tail = text[4:].strip()
            return ("GUI 会话 " + tail) if tail else "GUI 会话"
        if text == "":
            return "未知来源"
        return self.conv_label(text)

    def _owner_conv(self) -> str:
        return f"c2c:{self.owner_openid}" if self.owner_openid else ""

    def _is_owner_group(self, group_openid: str, member_openid: str) -> bool:
        if member_openid == "":
            return False
        # The bot owner is the owner everywhere, even in a group nobody bound.
        if self.owner_openid and member_openid == self.owner_openid:
            return True
        return self.state.group_owners.get(group_openid, "") == member_openid

    async def _bind_group_owner_by_role(self, group_openid: str, member_openid: str) -> bool:
        """Ask the platform whether this member owns the group, then remember it."""
        if not self.config.owner_role_check or not member_openid:
            return False
        if self._is_owner_group(group_openid, member_openid):
            return True
        try:
            if time.time() - self._role_probe_failed_at < 900:
                return False
            info = await self.api.get_group_member(group_openid=group_openid, member_openid=member_openid)
        except Exception as error:  # noqa: BLE001 - 11253 = capability not opened yet
            self._role_probe_failed_at = time.time()
            log.info("group member lookup unavailable (will retry in 15 min): %s", error)
            return False
        payload = info.get("member") if isinstance(info, dict) and isinstance(info.get("member"), dict) else info
        role = str(payload.get("member_role") or "") if isinstance(payload, dict) else ""
        if role != "owner":
            return False
        self.state.group_owners[group_openid] = member_openid
        self.state.save()
        log.info("group owner detected: %s -> %s", group_openid, short_id(member_openid))
        return True

    def _remember_id(self, message_id: Optional[str]) -> None:
        """Track recently handled message ids so one message is answered once."""
        if not message_id:
            return
        self._seen_ids[message_id] = time.time()
        if len(self._seen_ids) > 500:
            for key in sorted(self._seen_ids, key=self._seen_ids.get)[:250]:
                self._seen_ids.pop(key, None)

    # -- recent message pool (for /撤回) ------------------------------------ #
    def _pool_ttl(self) -> float:
        return max(60.0, self.rt_float("pool_ttl_s", MSG_POOL_TTL_S))

    def _pool_limit(self) -> int:
        return max(10, self.rt_int("pool_max", MSG_POOL_MAX))

    def _pool_add(self, item: PooledMessage) -> None:
        """Keep the last 10 minutes of traffic, oldest evicted first."""
        self.pool[item.message_id] = item
        if item.idx:
            self.pool_idx[item.idx] = item.message_id
        cutoff = time.time() - self._pool_ttl()
        for key in [key for key, value in self.pool.items() if value.at < cutoff]:
            self.pool.pop(key, None)
        while len(self.pool) > self._pool_limit():
            self.pool.pop(next(iter(self.pool)), None)
        if self.pool_idx:
            live = {item.message_id for item in self.pool.values()}
            for idx, message_id in list(self.pool_idx.items()):
                if message_id not in live:
                    self.pool_idx.pop(idx, None)

    def _strip_self_mention(self, conv_key: str, text: str) -> str:
        """群聊里 @ 自己那一次不进正文：'@蓝色大肥鱼 现在？' → '现在？'。"""
        kind, _, group_openid = conv_key.partition(":")
        if kind != "group":
            return text
        own_tail = short_id((getattr(self, "_bot_openids", {}) or {}).get(group_openid, "")).upper()
        name = str(getattr(self.config, "botname", "") or "")
        body = str(text or "").lstrip()
        prefixes = []
        if name:
            prefixes.append("@" + name)
        if own_tail:
            prefixes.append("@群友" + own_tail)
        for prefix in prefixes:
            if body.startswith(prefix):
                return body[len(prefix):].lstrip()
        return body

    def _roster_line(self, conv_key: str, limit: int = 12) -> str:
        """短号 → 昵称对照，让转录里的 @群友XXXX 能被认出来。"""
        index = getattr(self, "member_index", {}).get(conv_key) or {}
        names = (getattr(self, "_member_names", {}) or {}).get(conv_key) or {}
        rows = []
        for tail, openid in list(index.items())[:limit]:
            name = names.get(tail) or ""
            if name:
                rows.append(str(tail).upper() + "=" + name)
            else:
                rows.append(str(tail).upper() + "=" + self._display_name(conv_key, openid))
        if not rows:
            return ""
        return "群友对照（短号=昵称）：" + "、".join(rows)

    def _humanize_mentions(self, conv_key: str, text: str) -> str:
        """@群友622C23 → @真实昵称，让判断/转录看得出来这次在跟谁说话。"""
        if "@群友" not in text:
            return text
        index = getattr(self, "member_index", {}).get(conv_key) or {}
        by_tail = {str(tail).upper(): openid for tail, openid in index.items()}

        kind, _, group_openid = conv_key.partition(":")
        own_tail = short_id((getattr(self, "_bot_openids", {}) or {}).get(group_openid, "")).upper()
        own_name = str(getattr(self.config, "botname", "") or "我")

        def swap(hit: "re.Match[str]") -> str:
            tail = hit.group(1).upper()
            if own_tail and tail == own_tail:
                # @ 的是机器人自己：写名字，别写成陌生群友
                return "@" + own_name
            openid = by_tail.get(tail, "")
            if not openid:
                return hit.group(0)
            return "@" + self._display_name(conv_key, openid)

        return re.sub(r"@群友([0-9A-F]{6})", swap, text)

    def _pool_incoming(self, message: Any, kind: str, openid: str, conv_key: str, author: str) -> None:
        message_id = str(getattr(message, "id", "") or "")
        if not message_id:
            return
        raw = clean_content(getattr(message, "content", ""))
        # 防御：任何时候都不要把我们自己的提示词当成群聊发言记进上下文
        if raw.lstrip().startswith(("【闲聊模式】", "【群聊插话判断】")):
            log.warning("dropped prompt-shaped text from the pool (%s)", kind)
            return
        count = _image_attachment_count(message)
        body = self._humanize_mentions(conv_key, clean_content(getattr(message, "content", "")))
        owners = [""] * count
        self._pool_add(
            PooledMessage(
                message_id=message_id,
                conv_key=conv_key,
                kind=kind,
                openid=openid,
                author=author or "群友",
                text=_body_with_image_marks(body[:60], owners),
                outbound=False,
                at=time.time(),
                idx=self._message_idx(message),
            )
        )

    def _note_bot_say(self, conv_key: str, text: str) -> None:
        """记住机器人在这个会话里最后一次真正说出去的话（插话判断要用）。"""
        body = str(text or "").strip()
        if not body:
            return
        said = getattr(self, "_last_bot_say", None)
        if said is None:
            said = self._last_bot_say = {}
        said[conv_key] = (body[:160], time.time())

    def _last_bot_say_of(self, conv_key: str) -> Tuple[str, float]:
        """最近说过什么：优先内存记录，其次回看消息池里自己发的那几条。"""
        said = getattr(self, "_last_bot_say", {}) or {}
        text, at = said.get(conv_key, ("", 0.0))
        if text:
            return text, at
        try:
            items = [item for item in self._pool_items(conv_key) if item.outbound]
        except Exception:  # noqa: BLE001 - 池不可用就当没说过
            items = []
        if not items:
            return "", 0.0
        last = items[-1]
        return str(last.text or ""), float(last.at)

    def _pool_sent(self, target: Target, result: Any, text: str) -> None:
        if isinstance(result, dict):
            message_id = str(result.get("id") or "")
        else:
            message_id = str(getattr(result, "id", "") or "")
        if not message_id:
            return
        self._pool_add(
            PooledMessage(
                message_id=message_id,
                conv_key=target.conv_key,
                kind=target.kind,
                openid=target.openid,
                author=self.config.botname,
                text=text[:60],
                outbound=True,
                idx=_sent_idx(result),
                at=time.time(),
            )
        )

    def _pool_items(self, conv_key: str) -> List[PooledMessage]:
        cutoff = time.time() - self._pool_ttl()
        items = [item for item in self.pool.values() if item.conv_key == conv_key and item.at >= cutoff]
        return sorted(items, key=lambda item: item.at)

    def _pool_text(self, conv_key: str) -> str:
        items = self._pool_items(conv_key)
        if not items:
            return "消息池是空的（只缓存最近 10 分钟）。"
        rows = [
            f"{index}. [{int(time.time() - item.at)}s] {'我' if item.outbound else item.author}："
            f"{item.text.replace(chr(10), ' ')[:28] or '(图片/空)'}"
            for index, item in enumerate(items, 1)
        ]
        head = f"最近 10 分钟 {len(items)} 条（/撤回 <序号> 撤指定，/撤回 n 撤我最近 n 条）："
        return "\n".join([head, *rows[-20:]])

    async def _access_token(self) -> str:
        """App access token for raw platform calls (the SDK caches its own copy)."""
        stored = self._token
        # The SDK hands over a TokenManager until our own cache is primed.
        token, expires_at = stored if isinstance(stored, tuple) else ("", 0.0)
        if token and time.time() < expires_at - 60:
            return token
        appid = self.rt_str("appid", self.config.appid)
        secret = self.rt_str("appsecret", self.config.secret)
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://bots.qq.com/app/getAppAccessToken",
                json={"appId": appid, "clientSecret": secret},
            ) as response:
                data = await response.json(content_type=None)
        token = str((data or {}).get("access_token") or "")
        if not token:
            raise RuntimeError(f"取 token 失败：{data}")
        self._token = (token, time.time() + float((data or {}).get("expires_in") or 7200))
        return token

    async def recall_message(self, item: PooledMessage) -> Tuple[bool, str]:
        """DELETE one message: a bot admin may recall its own and members' messages."""
        try:
            token = await self._access_token()
        except Exception as error:  # noqa: BLE001 - surfaced to the caller as text
            return False, f"鉴权失败：{error}"
        appid = self.rt_str("appid", self.config.appid)
        if item.kind == "group":
            url = f"{SG_GROUP_BASE_URL}/v2/groups/{item.openid}/messages/{item.message_id}"
        else:
            url = f"{SG_GROUP_BASE_URL}/v2/users/{item.openid}/messages/{item.message_id}"
        headers = {"Authorization": f"QQBot {token}", "X-Union-Appid": appid}
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.delete(url, headers=headers) as response:
                    body = await response.text()
                    ok = response.status == 200
                    log.info(
                        "recall %s/%s status=%s body=%s",
                        item.kind,
                        item.message_id[-8:],
                        response.status,
                        body[:160].replace("\n", " "),
                    )
        except aiohttp.ClientError as error:
            return False, f"请求失败：{error}"
        if ok:
            self.pool.pop(item.message_id, None)
            return True, ""
        hints = {
            "40062003": "没权限（我还是群管理员吗？）",
            "40064004": "已超撤回时限",
            "40061001": "消息 id 无效",
            "50065001": "平台撤回失败，稍后重试",
        }
        try:
            code = str(json.loads(body).get("code") or "")
        except (json.JSONDecodeError, AttributeError):
            code = ""
        return False, hints.get(code, body[:120] or "未知错误")

    async def _recall_command(self, conv_key: str, text: str) -> None:
        parts = text.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        items = self._pool_items(conv_key)
        if not items:
            await self.send_text(conv_key, "消息池是空的（只缓存最近 10 分钟）。")
            return
        outbound = [item for item in items if item.outbound]
        if not arg:
            targets = outbound[-1:]
        elif arg.startswith("#") and arg[1:].isdigit():
            index = int(arg[1:])
            targets = [items[index - 1]] if 1 <= index <= len(items) else []
        elif arg.isdigit():
            targets = outbound[-max(1, min(int(arg), 10)):]
        else:
            targets = [item for item in items if item.message_id.startswith(arg)]
        if not targets:
            await self.send_text(conv_key, f"没找到要撤的消息（{arg or '我最近没发过'}）。")
            return
        done = 0
        failures: List[str] = []
        for item in targets:
            ok, detail = await self.recall_message(item)
            if ok:
                done += 1
            else:
                failures.append(detail)
        message = f"已撤回 {done} 条。" if done else "一条都没撤成。"
        if failures:
            message += "\n失败：" + "；".join(sorted(set(failures))[:3])
        await self.send_text(conv_key, message)

    def _alias_list(self):
        raw = self.rt_str("bot_aliases", ",".join(self.config.bot_aliases))
        return ", ".join(part.strip() for part in raw.split(",") if part.strip())

    def addresses_bot(self, text: str) -> bool:
        """Whether the text names the bot without an explicit @ mention."""
        lowered = text.lower()
        raw = self.rt_str("bot_aliases", ",".join(self.config.bot_aliases))
        aliases = [part.strip() for part in raw.split(",") if part.strip()]
        return any(alias.lower() in lowered for alias in aliases)

    async def _mentions_bot(self, message: GroupMessage) -> bool:
        """Whether this message actually @s the bot (never "any mention")."""
        mentions = getattr(message, "mentions", None) or []
        if not mentions:
            return False

        # Collect every string the platform gave us for each mention.
        candidates: List[str] = []
        flag_bot = False
        for mention in mentions:
            raw = getattr(mention, "raw", None) or {}
            for value in raw.values():
                if isinstance(value, str) and value:
                    candidates.append(value)
            for attr in ("id", "member_openid", "user_openid", "union_openid", "username"):
                value = getattr(mention, attr, None)
                if isinstance(value, str) and value:
                    candidates.append(value)
            if getattr(mention, "bot", False):
                flag_bot = True

        state = await self.group_bot_state(message.group_openid or "")
        bot_ids = {str(state.get("member_openid") or "")} | {str(v) for v in (state.get("_bot_ids") or [])}
        bot_ids = {value for value in bot_ids if value != ""}

        if bot_ids & set(candidates):
            return True
        if not bot_ids and flag_bot:
            # no id to compare against, but the mention is flagged as a bot
            return True
        log.info(
            "mention not for me (bot=%s seen=%s flags=%s)",
            ",".join(short_id(v) for v in list(bot_ids)[:3]) or "-",
            ",".join(short_id(v) for v in candidates[:5]) or "-",
            flag_bot,
        )
        return False

    async def group_bot_state(self, group_openid: str, *, force: bool = False) -> Dict[str, Any]:
        """機器人在该群的状态：消息范围、是否允许主动发言（缓存 60s）。"""
        cached = self.group_state.get(group_openid)
        if cached is not None and not force and time.time() - float(cached.get("_at", 0.0)) < 60.0:
            return cached
        try:
            state = await self.api.get_group_bot_state(group_openid)
        except Exception as error:  # noqa: BLE001 - capability may be gated
            log.info("group bot state unavailable: %s", error)
            return {}
        if not isinstance(state, dict):
            return {}
        state = dict(state)
        state["_at"] = time.time()
        self.group_state[group_openid] = state
        member = str(state.get("member_openid") or "")
        if member:
            bots = getattr(self, "_bot_openids", None)
            if bots is None:
                bots = self._bot_openids = {}
            bots[group_openid] = member
        return state

    async def status_text(self, conv_key: str) -> str:
        """Human-facing summary of what the bot may do in this conversation."""
        kind, _, openid = conv_key.partition(":")
        lines = [f"**会话**：{self.conv_label(conv_key)}"]
        if kind == "group":
            state = await self.group_bot_state(openid)
            scope = str(state.get("recv_msg_setting") or "unknown")
            scope_text = {"all": "全量消息 ✅", "mention": "仅 @ 我", "unknown": "未知"}.get(scope, scope)
            proactive = state.get("allow_proactive_msg")
            proactive_text = "允许 ✅" if proactive is True else ("未开启" if proactive is False else "未知")
            lines.append(f"**消息范围**：{scope_text}")
            lines.append(f"**主动发言**：{proactive_text}")
            if state.get("joined_at"):
                lines.append(f"**入群时间**：{state['joined_at']}")
            bound = openid in self.state.group_owners
            lines.append(f"**群主绑定**：{'已绑定' if bound else '未绑定（群主可发 /绑定）'}")
        else:
            lines.append(f"**主人**：{'是' if openid == self.owner_openid else '不是'}")
        lines.append(f"**会话已绑定 DSH**：{'是' if conv_key in self.targets else '本次进程内未活动'}")
        return "\n".join(lines)

    async def _session_usage(self, session_id: str) -> Dict[str, Any]:
        """Run the Node usage reader; the Session log is multi-frame zstd."""
        node = shutil.which("node") or "node"
        script = ROOT / "usage.mjs"
        try:
            process = await asyncio.create_subprocess_exec(
                node,
                str(script),
                session_id,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
        except (OSError, asyncio.TimeoutError) as error:
            return {"ok": False, "error": str(error)}
        text = stdout.decode("utf-8", "replace").strip()
        try:
            return json.loads(text or "{}")
        except json.JSONDecodeError:
            detail = stderr.decode("utf-8", "replace").strip() or text
            return {"ok": False, "error": detail[:120]}

    @staticmethod
    def menu_text(help_body: str) -> str:
        """Short header for the command panel message."""
        return "**指令面板**\n点下面的按钮，或直接发指令。\n\n" + help_body

    @staticmethod
    def _usage_cost(stats: Dict[str, Any]) -> float:
        """Rough CNY estimate from the token mix (¥2/¥0.2/¥3 per 1M)."""
        return (
            int(stats.get("inputTokens") or 0) / 1e6 * 2
            + int(stats.get("cacheReadTokens") or 0) / 1e6 * 0.2
            + int(stats.get("outputTokens") or 0) / 1e6 * 3
        )

    async def usage_all_text(self, conv_key: str, bindings: Dict[str, Any]) -> str:
        """Recent Sessions, most expensive first, with the bound ones labelled."""
        stats = await self._session_usage("--all")
        if not stats.get("ok"):
            return f"读不到用量：{stats.get('error')}"
        sessions = stats.get("sessions") or []
        if not sessions:
            return "没有找到可统计的会话。"
        owners: Dict[str, str] = {}
        for key, value in bindings.get("bound") or []:
            owners[str(value)] = key
        sessions.sort(key=lambda row: int(row.get("totalTokens") or 0), reverse=True)
        lines = ["**最近会话 token 用量**", "| 会话 | 消息 | 合计 | 约¥ |", "|---|---|---|---|"]
        total_tokens = 0.0
        total_cost = 0.0
        for row in sessions[:10]:
            session_id = str(row.get("sessionId") or "")
            title = str(row.get("title") or session_id[:12]).strip() or session_id[:12]
            if len(title) > 14:
                title = title[:14] + "…"
            mark = "◆" if owners.get(session_id) == conv_key else ("·" if session_id in owners else " ")
            tokens = int(row.get("totalTokens") or 0)
            cost = self._usage_cost(row)
            total_tokens += tokens
            total_cost += cost
            lines.append(f"| {mark}{title} | {int(row.get('messages') or 0)} | {tokens:,} | {cost:.2f} |")
        lines.append(f"◆=本会话 · 共 {len(sessions)} 个会话，前 10 个合计 {int(total_tokens):,} token，约 ¥{total_cost:.2f}。")
        return "\n".join(lines)

    async def usage_text(self, conv_key: str, scope: str = "") -> str:
        """Token usage of the DSH Session bound to this conversation."""
        try:
            bindings = await self.bridge.sessions()
        except BridgeError as error:
            return f"拿不到会话绑定：{error}"
        if scope in {"全部", "所有", "all", "-a", "全", "all-sessions"}:
            return await self.usage_all_text(conv_key, bindings)
        session_id = ""
        for key, value in bindings.get("bound") or []:
            if key == conv_key:
                session_id = str(value)
                break
        if session_id == "":
            return "这个会话还没绑定 DSH，说句话让我建一个再看用量。"
        stats = await self._session_usage(session_id)
        if not stats.get("ok"):
            return f"读不到用量：{stats.get('error')}"
        input_tokens = int(stats.get("inputTokens") or 0)
        cache_read = int(stats.get("cacheReadTokens") or 0)
        output_tokens = int(stats.get("outputTokens") or 0)
        rows = [
            ("消息数", f"{int(stats.get('messages') or 0)}"),
            ("输入（未命中）", f"{input_tokens:,}"),
            ("缓存命中输入", f"{cache_read:,}"),
            ("输出", f"{output_tokens:,}"),
            ("合计", f"{int(stats.get('totalTokens') or 0):,}"),
        ]
        lines = ["**本会话 token 用量**", "| 项 | 值 |", "|---|---|"]
        lines += [f"| {name} | {value} |" for name, value in rows]
        prompt = input_tokens + cache_read
        hit_rate = (cache_read / prompt * 100) if prompt > 0 else 0.0
        cost = self._usage_cost(stats)
        model = ",".join(stats.get("models") or []) or "unknown"
        span = 0.0
        if stats.get("firstAt") and stats.get("lastAt"):
            span = (int(stats["lastAt"]) - int(stats["firstAt"])) / 60000
        lines.append(
            f"缓存命中 {hit_rate:.1f}%，约 ¥{cost:.2f}（¥2/M 未命中 · ¥0.2/M 命中 · ¥3/M 输出）；"
            f"模型 {model}，跨度 {span:.0f} 分钟。"
        )
        return "\n".join(lines)

    async def sessions_text(self, conv_key: str) -> str:
        """Human-readable view of the current binding and the switchable Sessions."""
        try:
            data = await self.bridge.sessions()
        except BridgeError as error:
            return f"取会话列表失败：{error}"
        lines: List[str] = ["**当前 QQ 会话绑定**"]
        for key, session_id in data.get("bound") or []:
            mark = "（本会话）" if key == conv_key else ""
            lines.append(f"· `{session_id}` ← {self.conv_label(key)}{mark}")
        for key, session_id in data.get("returns") or []:
            if key == conv_key:
                lines.append(f"**可切回**：`{session_id}`（发 /切回）")
        host = data.get("host") or {}
        rows = host.get("sessions") or []
        if rows:
            lines.append(f"**DSH 会话**（来源 {host.get('source')}）")
            for row in rows[:12]:
                title = (row.get("title") or "").strip()
                lines.append(f"· `{row.get('id')}` {title}".rstrip())
        elif host.get("source") == "unavailable":
            lines.append("（该 DSH 版本未暴露会话列表 API，可直接 /切会话 <session-id> 指定）")
        if host.get("error"):
            lines.append(f"（列表接口报错：{host['error']}）")
        lines.append("用法：/切会话 <session-id> 切过去，/切回 回到原来的会话。")
        return "\n".join(lines)

    async def handle_extra_command(self, conv_key: str, text: str, lowered: str, *, is_owner: bool = False) -> bool:
        """Shared /状态 /链接 /窗口 /撤回 handling; True when the message was a command."""
        head = lowered.split(" ", 1)[0]
        if not is_owner and (lowered in OWNER_ONLY_COMMANDS or head in OWNER_ONLY_COMMANDS):
            await self.send_text(conv_key, "这条指令只有主人能用。")
            return True
        if lowered in STATE_COMMANDS:
            await self.send_text(conv_key, await self.status_text(conv_key))
            return True
        if lowered in LINK_COMMANDS:
            await self.send_text(conv_key, f"机器人邀请链接：{await self.share_link()}")
            return True
        if lowered in WINDOW_COMMANDS and self.rt_bool("capture_enabled", True):
            rows: List[str] = []
            for title in await self._list_windows():
                if len(title) > 34:
                    title = title[:34] + "…"
                rows.append(f"{len(rows) + 1}. {title}")
                if len(rows) >= 20:
                    break
            if rows:
                await self.send_text(conv_key, "当前可见窗口：\n" + "\n".join(rows))
            else:
                await self.send_text(conv_key, "没取到窗口列表")
            return True
        if lowered in MENU_COMMANDS:
            await self.send_text(conv_key, self.menu_text(self.help_text()), keyboard=command_keyboard())
            return True
        if lowered.split(" ", 1)[0] in USAGE_COMMANDS:
            parts = text.split(maxsplit=1)
            scope = parts[1].strip().lower() if len(parts) > 1 else ""
            await self.send_text(conv_key, await self.usage_text(conv_key, scope))
            return True
        if lowered in SESSION_COMMANDS:
            await self.send_text(conv_key, await self.sessions_text(conv_key))
            return True
        if lowered in BACK_COMMANDS:
            try:
                result = await self.bridge.switch_session(conv_key, "")
            except BridgeError as error:
                await self.send_text(conv_key, f"切回失败：{error}")
                return True
            await self.send_text(conv_key, f"已切回 `{result.get('sessionId')}`，消息重新进原会话。")
            return True
        if lowered.split(" ", 1)[0] in SWITCH_COMMANDS:
            parts = text.split(maxsplit=1)
            target = parts[1].strip() if len(parts) > 1 else ""
            if not target:
                await self.send_text(conv_key, "用法：/切会话 <session-id>\n先发 /会话 看有哪些可选。")
                return True
            try:
                result = await self.bridge.switch_session(conv_key, target)
            except BridgeError as error:
                await self.send_text(conv_key, f"切换失败：{error}")
                return True
            await self.send_text(
                conv_key,
                f"已切到 `{result.get('sessionId')}`；从现在起消息都进这个会话，\n要继续原来的工作发 /切回。",
            )
            return True
        if lowered.split(" ", 1)[0] in RECALL_COMMANDS:
            if not is_owner:
                await self.send_text(conv_key, "撤回只有主人能用。")
                return True
            await self._recall_command(conv_key, text)
            return True
        if lowered.split(" ", 1)[0] in POOL_COMMANDS:
            await self.send_text(conv_key, self._pool_text(conv_key))
            return True
        if (lowered in SHOT_COMMANDS or lowered.split(" ", 1)[0] in SHOT_COMMANDS) and self.rt_bool("capture_enabled", True):
            parts = text.split(maxsplit=1)
            wanted = parts[1].strip() if len(parts) > 1 else ""
            ok, detail = await self.capture_shot(wanted)
            if ok:
                await self.send_shot(conv_key, detail, f"📸 {wanted or '全屏'} · {Path(detail).name}")
            else:
                await self.send_text(conv_key, f"截图失败：{detail}")
            return True
        return False

    async def _capture_run(self, args: List[str], out: Optional[str] = None) -> Tuple[bool, str, str]:
        """Run tools/window-capture.ps1; return (ran, full stdout, stderr). No truncation."""
        command = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(CAPTURE_SCRIPT), *args,
        ]
        if out is not None:
            command += ["-Out", out]
        try:
            # 不加 CREATE_NO_WINDOW 会弹一个 pwsh 控制台，全屏截图会把它自己拍进去
            process = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=_NO_WINDOW,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=45)
        except (OSError, asyncio.TimeoutError) as error:
            return False, "", f"截屏失败：{error}"
        text = (stdout or b"").decode("utf-8", "replace")
        detail = (stderr or b"").decode("utf-8", "replace").strip()
        return process.returncode == 0, text, detail

    async def _run_capture(self, args: List[str], out: Optional[str] = None) -> Tuple[bool, str]:
        """Capture path: success is a `CAPTURED <path>` line; failure text is bounded."""
        _ran, text, detail = await self._capture_run(args, out)
        for line in text.splitlines():
            if line.startswith("CAPTURED "):
                return True, line[len("CAPTURED "):].strip()
        return False, (detail or text).strip()[:300] or "截屏失败（没有输出）"

    async def _list_windows(self) -> List[str]:
        """Full window titles from -List.

        -List prints `pid<TAB>title` and never emits a CAPTURED line, so it must
        NOT go through _run_capture's CAPTURED contract (that always returned
        ok=False, which is why /截图 <序号> always said "没有第 N 个窗口").
        Parse raw stdout, untruncated.
        """
        _ran, text, _detail = await self._capture_run(["-List"])
        titles: List[str] = []
        for raw in text.splitlines():
            parts = raw.split("\t")
            if len(parts) >= 2 and parts[1].strip():
                titles.append(parts[1].strip())
        return titles

    async def capture_shot(self, target: str) -> Tuple[bool, str]:
        """Capture the screen (or a window matching `target`) into shots/."""
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"shot-{time.strftime('%Y%m%d-%H%M%S')}.png"
        out = str(SHOT_DIR / name)
        wanted = target.strip()
        if wanted in {"", "全屏", "screen", "桌面"}:
            return await self._run_capture(["-FullScreen"], out)
        if wanted in {"前台", "foreground"}:
            return await self._run_capture(["-Foreground"], out)
        if wanted.isdigit():
            # /截图 9 = /窗口 列表里的第 9 个（用完整标题，不用展示用的截断标题）
            full = await self._window_title_by_index(int(wanted))
            if full is None:
                return False, f"没有第 {wanted} 个窗口（先发 /窗口 看列表）"
            wanted = full
        return await self._run_capture(["-Title", wanted], out)

    async def _window_title_by_index(self, index: int) -> Optional[str]:
        """Full title of the index-th visible window (1-based), as listed by -List."""
        titles = await self._list_windows()
        if index < 1 or index > len(titles):
            return None
        return titles[index - 1]

    async def send_shot(self, conv_key: str, path: str, caption: str = "") -> bool:
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            return False
        self.targets.setdefault(conv_key, target)
        if caption:
            await self.send_text(conv_key, caption)
        return await self._send_file(target, path)

    async def share_link(self) -> str:
        """平台生成的机器人分享/邀请链接（群主用它把机器人加进群）。"""
        try:
            payload = await self.api.create_url_link("qqbridge")
        except Exception as error:  # noqa: BLE001
            log.warning("create_url_link failed: %s", error)
            return f"取链接失败：{error}"
        url = ""
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                url = str(data.get("url") or "")
            url = url or str(payload.get("url") or "")
        return url or f"平台没返回链接：{json.dumps(payload, ensure_ascii=False)[:200]}"

    async def _collect_images(
        self, attachments: Optional[List[Dict[str, Any]]]
    ) -> Tuple[List[Dict[str, str]], int]:
        """Download up to four QQ image attachments; returns (images, skipped)."""
        images: List[Dict[str, str]] = []
        skipped = 0
        for attachment in list(attachments or [])[:4]:
            url = attachment.get("url")
            if not url:
                skipped += 1
                continue
            image = await download_image(
                str(url),
                max_bytes=int(self.rt_float("image_max_mb", self.config.image_max_mb) * 1024 * 1024),
                dump_dir=str(SHOT_DIR / "incoming"),
            )
            if image is None:
                skipped += 1
                log.warning("image skipped (unreadable): %s", attachment.get("content_type"))
                continue
            images.append(image)
        return images, skipped

    # -- sending ------------------------------------------------------------ #
    async def send_text(self, conv_key: str, text: str, *, keyboard: Optional[Dict[str, Any]] = None, suggest: Optional[List[Dict[str, str]]] = None) -> None:
        """Send text to one conversation, chunked and within QQ's reply limits."""
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            log.warning("cannot answer unknown conversation %r", conv_key)
            return
        if not looks_like_openid(target.openid):
            log.warning("skipping synthetic conversation %r", conv_key)
            return
        self.targets.setdefault(conv_key, target)
        if not self.rt_bool("enabled", True):
            log.info("master switch off; dropping reply to %s", conv_key)
            return
        if target.kind == "group" and not self.rt_bool("group_enabled", True):
            return
        if target.kind == "c2c" and not self.rt_bool("c2c_enabled", True):
            return
        if self._rate_limited(conv_key):
            return
        self._count_send(conv_key)
        now = time.time()
        last = self._last_sent.get(conv_key)
        if last is not None and last[0] == text and now - last[1] < 15:
            log.warning("skip duplicate send to %s (same text within %.0fs)", conv_key, now - last[1])
            return
        self._last_sent[conv_key] = (text, now)
        chunks = chunk_text(text, self.rt_int("max_chars", self.config.max_chars))
        for index, chunk in enumerate(chunks):
            await self._send_chunk(
                target,
                chunk,
                keyboard=keyboard if index == 0 else None,
                suggest=suggest if index == len(chunks) - 1 else None,
            )

    async def _post(
        self,
        target: Target,
        chunk: str,
        *,
        keyboard: Optional[Dict[str, Any]],
        msg_id: Optional[str],
        markdown: bool,
        suggest_prompt: Optional[List[Dict[str, str]]] = None,
    ) -> Any:
        self._msg_seq += 1
        payload: Dict[str, Any] = {"msg_seq": self._msg_seq}
        if msg_id:
            payload["msg_id"] = msg_id
        if keyboard is not None:
            payload["keyboard"] = keyboard
        if target.kind == "c2c" and suggest_prompt:
            payload["suggest_prompt"] = suggest_prompt
        if markdown:
            payload["msg_type"] = 2
            payload["markdown"] = {"content": chunk}
        else:
            payload["msg_type"] = 0
            payload["content"] = chunk
        if target.kind == "group":
            result = await self.api.post_group_message(group_openid=target.openid, **payload)
        else:
            result = await self.api.post_c2c_message(openid=target.openid, **payload)
        self._pool_sent(target, result, chunk)
        self._note_bot_say(target.conv_key, chunk)
        return result

    def _display_name(self, conv_key: str, member_openid: str) -> str:
        """How the model should see a group member: nickname when known, else 群友+短号."""
        tail = short_id(member_openid).upper()
        name = getattr(self, "_member_names", {}).get(conv_key, {}).get(tail, "")
        if name:
            return name
        try:
            saved = json.loads(MEMBERS_FILE.read_text(encoding="utf-8"))
            name = str(((saved.get(conv_key) or {}).get(tail) or {}).get("name") or "")
        except (OSError, ValueError):
            name = ""
        return name or ("群友" + tail)

    def _seed_members(self) -> None:
        """Restore the member index from disk so a restart never forgets who spoke."""
        try:
            saved = json.loads(MEMBERS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        names = getattr(self, "_member_names", None) or {}
        restored = 0
        for conv_key, items in saved.items():
            if not isinstance(items, dict):
                continue
            bucket = self.member_index.setdefault(str(conv_key), {})
            for tail, info in items.items():
                if not isinstance(info, dict):
                    continue
                openid = str(info.get("openid") or "")
                if not re.fullmatch(r"[0-9A-Fa-f]{32}", openid):
                    continue
                key = str(tail).upper()
                bucket[key] = openid
                name = str(info.get("name") or "")
                if name:
                    names.setdefault(str(conv_key), {})[key] = name
                restored += 1
        self._member_names = names
        log.info("member index restored: %d members in %d conversation(s)", restored, len(self.member_index))

    def _persist_members(self) -> None:
        """Merge the in-memory index into state/members.json — every conversation, never just one."""
        try:
            saved = json.loads(MEMBERS_FILE.read_text(encoding="utf-8")) if MEMBERS_FILE.exists() else {}
        except (OSError, ValueError):
            saved = {}
        payload: Dict[str, Dict[str, Any]] = {}
        if isinstance(saved, dict):
            for conv_key, items in saved.items():
                if isinstance(items, dict):
                    payload[str(conv_key)] = {
                        str(tail).upper(): dict(info)
                        for tail, info in items.items()
                        if isinstance(info, dict)
                    }
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        appid = getattr(self.config, "appid", "")
        for conv_key, items in self.member_index.items():
            bucket = payload.setdefault(conv_key, {})
            for tail, openid in items.items():
                old = bucket.get(tail) or {}
                name = (getattr(self, "_member_names", {}).get(conv_key, {}) or {}).get(tail) or old.get("name") or ""
                bucket[tail] = {
                    "openid": openid,
                    "name": name,
                    "avatar": old.get("avatar")
                    or (f"https://q.qlogo.cn/qqapp/{appid}/{openid}/640" if appid else ""),
                    "last_seen": stamp,
                }
        try:
            MEMBERS_FILE.parent.mkdir(parents=True, exist_ok=True)
            MEMBERS_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            log.warning("member index persist failed: %s", error)

    def _remember_member(self, conv_key: str, member_openid: str, nickname: str = "") -> None:
        """Index speakers (tail6 -> openid + nickname) and mirror the whole index to disk."""
        if not member_openid:
            return
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", str(member_openid)):
            # 只认真实的 openid：测试桩/脏数据不允许污染 state/members.json
            return
        tail = short_id(member_openid).upper()
        self.member_index.setdefault(conv_key, {})[tail] = member_openid
        names = getattr(self, "_member_names", None)
        if names is None:
            names = self._member_names = {}
        bucket = names.setdefault(conv_key, {})
        if nickname:
            bucket[tail] = str(nickname)[:40]
        elif tail not in bucket:
            bucket[tail] = ""
        self._persist_members()

    def _readable_at(self, text: str, target: Optional[Target] = None) -> str:
        """Per QQ docs: 群聊 @人用 <qqbot-at-user id="member_openid"/>，仅 markdown 消息支持。"""
        if not text:
            return text
        text = text.replace("@全体", AT_EVERYONE_TOKEN).replace("@everyone", AT_EVERYONE_TOKEN)

        def alias(text_in: str) -> str:
            return OPENID_RE.sub(lambda match: "@群友" + match.group(1)[-6:].upper(), text_in)

        if target is None or target.kind != "group":
            return alias(text)
        known = self.member_index.get(target.conv_key) or {}
        if not known:
            return alias(text)

        def replace_guard(match: "_re.Match[str]") -> str:
            key = match.group(1).upper()
            openid = known.get(key)
            return f'<qqbot-at-user id="{openid}" />' if openid else match.group(0)

        return _AT_ALIAS_RE.sub(replace_guard, alias(text))

    async def _send_chunk(self, target: Target, chunk: str, *, keyboard: Optional[Dict[str, Any]], suggest: Optional[List[Dict[str, str]]] = None) -> None:
        # QQ renders 按钮 only under a Markdown message (msg_type=2) for group/
        # C2C chats, so a keyboard forces the markdown path.
        chunk = self._readable_at(chunk, target)
        md_auto = self.rt_bool("md_auto", self.config.md_auto)
        # Suggest prompts only ride on plain text / markdown, never keyboard messages.
        suggest_prompt = normalize_suggestions(suggest) if target.kind == "c2c" and keyboard is None else []
        # @ 标签只有 markdown 消息支持（QQ 文档：文本交互 → 使用 @ 能力）
        wants_at = "<qqbot-at-" in chunk
        use_markdown = keyboard is not None or wants_at or (md_auto and looks_like_markdown(chunk))
        msg_id = target.passive_slot()
        try:
            await self._post(target, chunk, keyboard=keyboard, msg_id=msg_id, markdown=use_markdown,
                             suggest_prompt=suggest_prompt or None)
            log.info(
                "sent %s (%d chars, %s) to %s",
                "markdown" if use_markdown else "text",
                len(chunk),
                "passive" if msg_id else "proactive",
                target.conv_key,
            )
            return
        except Exception as error:  # noqa: BLE001 - platform rejects many optional fields
            log.warning("send failed (%s): %s", type(error).__name__, error)
        if target.kind == "group":
            state = self.group_state.get(target.openid) or {}
            if state.get("allow_proactive_msg") is False:
                log.warning("skip proactive message: group %s does not allow it", target.conv_key)
                return
        try:
            await self._post(target, chunk, keyboard=None, msg_id=None, markdown=False,
                             suggest_prompt=suggest_prompt or None)
        except Exception as error:  # noqa: BLE001 - nothing left to try
            log.error("proactive plain send failed (%s): %s", type(error).__name__, error)

    # -- outbound files ----------------------------------------------------- #
    def _allowed_file(self, path: str) -> Optional[str]:
        """Absolute path when it exists inside an allowed root, else None."""
        try:
            resolved = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_file():
            # 目录被当成文件上传时会抛 Errno 13（Permission denied），这里提前挡住
            return None
        name = resolved.name.lower()
        if name == ".env" or name.startswith(".env.") or name in ("config.json", "state.json") or name.endswith(".pid"):
            # 敏感文件即使在允许的根目录里也绝不外发
            return None
        roots = list(self.config.send_file_roots)
        # 自动分区工作区默认在别的盘（如 D:\dsh-qqbot-temp），必须一并放行，
        # 否则模型写在那里的图/文件会被"outside SEND_FILE_ROOTS"挡掉。
        extra = self.rt_str("auto_group_root", "").strip()
        if extra:
            roots.append(extra)
        for root in roots:
            try:
                resolved.relative_to(Path(root).resolve())
            except (OSError, ValueError):
                continue
            return str(resolved)
        return None

    def sticker_items(self) -> List[Dict[str, Any]]:
        """表情清单（懒加载一次）。"""
        cached = getattr(self, "_sticker_items", None)
        if cached is None:
            try:
                cached = sticker_index.load_index(STICKER_DIR)
            except Exception as error:  # noqa: BLE001 - 表情只是装饰
                log.warning("sticker index unavailable: %s", error)
                cached = []
            self._sticker_items = cached
        return cached

    def sticker_names(self) -> List[str]:
        """清单里的名字（也兼容目录里多出来的文件）。"""
        names = [item["name"] for item in self.sticker_items()]
        if names:
            return sorted(set(names))
        try:
            return sorted(
                path.stem
                for path in STICKER_DIR.iterdir()
                if path.suffix.lower() in {".png", ".gif", ".jpg", ".jpeg", ".webp"}
            )
        except OSError:
            return []

    def resolve_sticker(self, name: str) -> Optional[str]:
        wanted = name.strip().lower()
        for suffix in (".png", ".gif", ".jpg", ".jpeg", ".webp"):
            if wanted.endswith(suffix):
                wanted = wanted[: -len(suffix)]
                break
        for stem in self.sticker_names():
            if stem.lower() == wanted:
                for suffix in (".png", ".gif", ".jpg", ".jpeg", ".webp"):
                    candidate = STICKER_DIR / f"{stem}{suffix}"
                    if candidate.exists():
                        return str(candidate)
        return None

    def _sticker_state(self) -> Dict[str, Any]:
        """表情去重记忆：落盘到 state/sticker_recent.json，重启不清空。"""
        state = getattr(self, "_sticker_runtime", None)
        if state is None:
            path = STATE_DIR / "sticker_recent.json"
            recent: Dict[str, List[str]] = {}
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    for key, value in saved.items():
                        if isinstance(value, list):
                            recent[str(key)] = [str(name) for name in value][-20:]
            except (OSError, ValueError):
                recent = {}
            state = {"since": {}, "recent": recent, "path": path}
            self._sticker_runtime = state
        return state

    def _save_sticker_state(self) -> None:
        state = getattr(self, "_sticker_runtime", None)
        if not isinstance(state, dict) or "path" not in state:
            return
        try:
            payload = {key: value[-20:] for key, value in state["recent"].items() if value}
            state["path"].write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            log.debug("sticker state save failed: %s", error)

    async def _maybe_decorate(self, conv_key: str) -> None:
        """正文发完之后补一张表情（这一轮已经发过图就不补）。

        礼仪照参照插件：最小间隔、概率、最近用过的不重复、黑名单会话不配。
        """
        if not self.rt_bool("sticker_auto", True):
            return
        blacklist = self.rt_str("sticker_blacklist", "")
        if blacklist:
            blocked = [part.strip() for part in blacklist.replace("，", ",").split(",") if part.strip()]
            if any(conv_key == item or conv_key.endswith(item) for item in blocked):
                return
        state = self._sticker_state()
        gap = max(1, self.rt_int("sticker_min_gap", 1))
        spoken = state["since"].get(conv_key, 0) + 1
        if spoken < gap:
            state["since"][conv_key] = spoken
            return
        chance = self.rt_float("sticker_probability", 1.0)
        if chance < 1.0 and random.random() > chance:
            state["since"][conv_key] = spoken
            return
        reply_text = (getattr(self, "_reply_texts", {}) or {}).get(conv_key, "")
        user_text = (getattr(self, "_user_texts", {}) or {}).get(conv_key, "")
        window = max(1, self.rt_int("sticker_recent", 5))
        recent = state["recent"].get(conv_key, [])[-window:]
        item = sticker_index.pick(self.sticker_items(), reply_text, user_text, recent=recent)
        if item is None:
            state["since"][conv_key] = spoken
            return
        # 连续发同一张很难看：命中"上一张"就换一张；换不出来（该情绪只有这一张）宁可这轮不发
        if recent and item["name"] == recent[-1]:
            others = [entry for entry in self.sticker_items() if entry["name"] != item["name"]]
            alternative = sticker_index.pick(others, reply_text, user_text, recent=recent) if others else None
            if alternative is None:
                state["since"][conv_key] = spoken
                log.info("sticker skipped in %s: only candidate was just used", conv_key)
                return
            item = alternative
        path = STICKER_DIR / (item.get("file") or f"{item['name']}.png")
        if not path.exists():
            for suffix in (".png", ".gif", ".jpg", ".jpeg", ".webp"):
                candidate = STICKER_DIR / f"{item['name']}{suffix}"
                if candidate.exists():
                    path = candidate
                    break
        if not path.exists():
            state["since"][conv_key] = spoken
            return
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            state["since"][conv_key] = spoken
            return
        state["since"][conv_key] = 0
        state["recent"][conv_key] = (state["recent"].get(conv_key, []) + [item["name"]])[-window:]
        try:
            await self._send_file(target, str(path))
            self._save_sticker_state()
            self._bump("sticker_sent")
            log.info("sticker %s -> %s (emotion=%s)", item["name"], conv_key, item.get("emotion") or "-")
        except Exception as error:  # noqa: BLE001 - 表情失败不能影响聊天
            log.warning("sticker send failed: %s", error)

    def _persist_streams(self) -> None:
        """Remember open streams across restarts so a new process can close them."""
        try:
            payload = {
                conv: {k: s.get(k) for k in ("index", "msg_seq", "event_id", "stream_msg_id", "text")}
                for conv, s in self._streams.items()
                if s.get("stream_msg_id")
            }
            STREAMS_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            log.debug("stream state persist failed: %s", error)

    async def _close_stale_streams(self) -> None:
        """严格闭合：上个进程留下的流必须先关掉，否则新流会撞上“其它流式消息发送中”。"""
        try:
            stale = json.loads(STREAMS_FILE.read_text(encoding="utf-8")) if STREAMS_FILE.exists() else {}
        except (OSError, ValueError):
            stale = {}
        for conv_key, saved in list(stale.items()):
            if conv_key in self._streams or not saved.get("stream_msg_id"):
                continue
            self._streams[conv_key] = {**saved, "sent_text": saved.get("text", ""), "sent": 0, "last": 0.0, "turn_id": ""}
            log.info("closing stale stream left by a previous process (%s)", conv_key)
            await self._finish_stream(conv_key)
        if STREAMS_FILE.exists():
            try:
                STREAMS_FILE.unlink()
            except OSError:
                pass

    async def _finish_stream(self, conv_key: str) -> None:
        """Close an open streaming message so media never truncates it mid-frame."""
        state = self._streams.pop(conv_key, None)
        self._persist_streams()
        if state is None or int(state.get("index", 0)) == 0:
            return
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None or not state.get("stream_msg_id"):
            return
        payload = {
            "input_mode": "replace",
            "input_state": 10,
            "content_type": "markdown",
            # 空内容收尾会被客户端显示成"该消息类型暂不支持查看"，给个占位
            "content_raw": clean_marks(str(state.get("text") or "")).strip() or "📎 文件在下面",
            "event_id": state.get("event_id") or target.last_msg_id or "",
            "msg_seq": state.get("msg_seq", 1),
            "index": int(state.get("index", 0)),
            "stream_msg_id": state["stream_msg_id"],
        }
        http = getattr(self.api, "_http", None)
        previous = getattr(http, "base_url", None)
        try:
            if previous:
                http.base_url = SG_GROUP_BASE_URL
            await self.api.post_c2c_stream_message(openid=target.openid, **payload)
        except Exception as error:  # noqa: BLE001 - never block media on a stream hiccup
            log.warning("stream finish failed (%s): %s", type(error).__name__, error)
        finally:
            if previous:
                http.base_url = previous
            self._persist_streams()

    async def _send_file_report(self, target: Target, path: str) -> Dict[str, Any]:
        """Upload one local file and report what the platform said (id on success, error details on failure).

        模型通过 qq_send_file 工具拿到这份结果；老的 [[send_file: …]] 标记路径只看 ok。
        """
        name = Path(path).name
        file_type = FILE_TYPES.get(Path(path).suffix.lower(), 4)
        try:
            if target.kind == "group":
                result = await self.api.upload_group_media(
                    group_openid=target.openid, file_path=path, file_type=file_type, srv_send_msg=True
                )
            else:
                result = await self.api.upload_c2c_media(
                    user_openid=target.openid, file_path=path, file_type=file_type, srv_send_msg=True
                )
            self._pool_sent(target, result, f"[文件] {name}")
        except Exception as error:  # noqa: BLE001 - platform rejects unsupported media
            log.warning("file send failed (%s, type=%s): %s", name, file_type, error)
            report: Dict[str, Any] = {
                "ok": False,
                "file": name,
                "file_type": file_type,
                "convKey": target.conv_key,
                "error": str(error) or type(error).__name__,
            }
            # SDK 的 APIError 带 status / code(err_code) / trace_id，原样交给模型，
            # 别再只剩一句 str(error) —— 平台拒绝时这几个字段才是能查的线索。
            for field in ("code", "status", "trace_id"):
                value = getattr(error, field, None)
                if value not in (None, ""):
                    report[field] = value
            return report
        self._bump("files_sent")
        self._bump("files_image" if file_type == 1 else "files_doc")
        self._timeline("file", name)
        log.info("sent file %s (type=%s) to %s", name, file_type, target.conv_key)
        if isinstance(result, dict):
            message_id = str(result.get("id") or "")
        else:
            message_id = str(getattr(result, "id", "") or "")
        return {
            "ok": True,
            "file": name,
            "file_type": file_type,
            "convKey": target.conv_key,
            "message_id": message_id,
        }

    async def _send_file(self, target: Target, path: str) -> bool:
        """Upload one local file into the conversation as a QQ media message."""
        report = await self._send_file_report(target, path)
        return bool(report.get("ok"))

    async def _seal_stream_before_send(self, conv_key: str) -> None:
        """Close an open stream first: a media/approval message interrupts it."""
        if conv_key not in self._streams:
            return
        try:
            await self._close_stream(conv_key)
        except Exception as error:  # noqa: BLE001 - sealing is best effort
            log.warning("stream seal before send failed: %s", error)

    def _spawn_files(self, conv_key: str, text: str) -> None:
        """Send media off the pull loop.

        The pull loop is the single reader of the bridge feed: a slow platform
        upload inside it froze every later event (DSH looked finished while QQ
        showed nothing). Uploads therefore run as background tasks.
        """
        if not (SEND_FILE_MARK.search(text) or STICKER_MARK.search(text)):
            return

        async def runner() -> None:
            try:
                # 平台同一用户只允许一个开放流：媒体消息会打断正在流的帧，
                # 表现为流停在旧内容上。所以发送前先把本会话的流闭合。
                await self._seal_stream_before_send(conv_key)
                await self._dispatch_files(conv_key, text)
            except Exception as error:  # noqa: BLE001 - never kill the loop
                log.exception("file dispatch failed: %s", error)

        task = asyncio.create_task(runner())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _dispatch_files(self, conv_key: str, text: str) -> str:
        """Send [[send_file: path]] / [[sticker: name]] payloads, return the rest."""
        problems: List[str] = []
        stickers = [match.strip() for match in STICKER_MARK.findall(text)]
        if stickers:
            target = self.targets.get(conv_key) or self._target_from_key(conv_key)
            for name in stickers:
                resolved = self.resolve_sticker(name)
                if resolved is None:
                    log.warning("unknown sticker %r (have %s)", name, ",".join(self.sticker_names()))
                    problems.append(f"表情包「{name}」不存在")
                    continue
                if target is not None:
                    await self._send_file(target, resolved)
            text = STICKER_MARK.sub("", text).strip()
            if not text:
                return ""
        paths = [match.strip() for match in SEND_FILE_MARK.findall(text)]
        if not paths:
            return text
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            return SEND_FILE_MARK.sub("", text).strip()
        for path in paths:
            allowed = self._allowed_file(path)
            if allowed is None:
                # 不再静默：路径不存在或不在允许目录，都要让对话里的人知道
                log.warning("refusing to send %s (outside SEND_FILE_ROOTS)", path)
                candidate = Path(path).expanduser()
                if not candidate.exists():
                    reason = "文件不存在"
                elif candidate.is_dir():
                    reason = "这是个目录，不是文件"
                else:
                    reason = "路径不在允许目录内"
                problems.append(f"{candidate.name}：{reason}")
                continue
            sent = await self._send_file(target, allowed)
            if not sent:
                problems.append(f"{Path(allowed).name}：平台拒绝发送")
        if problems:
            await self.send_text(conv_key, "⚠ 有文件没发出去：" + "；".join(problems[:4]))
        return SEND_FILE_MARK.sub("", text).strip()

    # -- ack watchdog ------------------------------------------------------- #
    def _arm_ack(self, conv_key: str) -> None:
        if not self.rt_bool("ack_enabled", False):
            return
        self._cancel_ack(conv_key)
        ack_delay = self.rt_float("ack_delay_s", self.config.ack_delay_s)
        if ack_delay <= 0 or not self.config.ack_text:
            return

        async def later() -> None:
            try:
                await asyncio.sleep(ack_delay)
            except asyncio.CancelledError:
                return
            await self.send_text(conv_key, self.config.ack_text)

        self._acks[conv_key] = asyncio.create_task(later())

    def _cancel_ack(self, conv_key: str) -> None:
        task = self._acks.pop(conv_key, None)
        if task is not None and not task.done():
            task.cancel()

    # -- DSH ---------------------------------------------------------------- #
    def _release_if_stuck(self, conv_key: str, *, force: bool = False) -> None:
        """A turn that never returns must not silence the conversation forever.

        Note: this must NOT depend on ack_enabled — the "还在处理" placeholder is
        optional, but the dead-man release is the only thing that unblocks a
        conversation whose turn/end event was lost (e.g. the bridge dropped).
        """
        if self._inflight.get(conv_key, 0) <= 0:
            return
        started = self._inflight_at.get(conv_key, 0.0)
        waited = time.time() - started if started > 0 else 0.0
        if not force and waited < self.rt_float("stuck_turn_s", self.config.stuck_turn_s):
            return
        log.warning("turn in %s stuck for %.0fs; releasing the queue", conv_key, waited)
        self._inflight[conv_key] = 0
        self._inflight_at.pop(conv_key, None)
        if conv_key in self.queued:
            asyncio.create_task(self._drain_queued(conv_key))

    def _message_idx(self, message):
        """The msg_idx QQ assigned to this very message (needed to resolve quotes)."""
        raw = getattr(message, "raw", None) or {}
        scene = raw.get("message_scene") if isinstance(raw, dict) else None
        return _scene_ext(scene).get("msg_idx", "")

    def _quote_owner_label(self, conv_key: str, quote: Dict[str, Any]) -> str:
        """Readable display name for the quoted image's author."""
        author = str(quote.get("author") or "").strip()
        if not author:
            return "引用"
        tail = author.upper().replace("群友", "")
        openid = self.member_index.get(conv_key, {}).get(tail, "")
        if openid:
            return self._display_name(conv_key, openid)
        return author

    async def _quote_images(self, quote: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
        """Download the quoted image(s) so the model can actually see them."""
        if not quote or quote.get("kind") != "image":
            return []
        urls = [url for url in (quote.get("urls") or []) if isinstance(url, str) and url]
        if not urls:
            return []
        images, _skipped = await self._collect_images([{"url": url} for url in urls])
        return list(images)

    def _quote_author(self, ref_idx):
        """Who wrote the quoted message: the bot itself, the owner, or a group member."""
        message_id = self.pool_idx.get(ref_idx, "")
        item = self.pool.get(message_id) if message_id else None
        if item is None or item.at < time.time() - self._pool_ttl():
            return "", False
        if item.outbound:
            return "你自己（机器人）", True
        return item.author or "群友", False

    def _quote_of(self, message):
        """Body + author + kind of the quoted message.

        QQ ships the quoted element in raw["msg_elements"] ({"content": ...,
        "message_type": 103, "msg_idx": ...}); the author is resolved from the
        recent pool by that msg_idx. Text is the only kind QQ always fills in,
        so media quotes degrade to a labelled placeholder instead of fiction.
        """
        if not self.rt_bool("quote_enabled", True):
            return None
        raw = getattr(message, "raw", None) or {}
        if not isinstance(raw, dict):
            return None

        kind = "text"
        text = ""
        ref_idx = ""
        quote_urls = []
        elements = raw.get("msg_elements")
        if isinstance(elements, list):
            for element in elements:
                if not isinstance(element, dict):
                    continue
                ref_idx = str(element.get("msg_idx") or "")
                content = element.get("content")
                if isinstance(content, str) and content.strip():
                    text = content.strip()
                    kind = "text"
                    break
                name = element.get("file_name") or element.get("filename") or ""
                attachments = element.get("attachments")
                if isinstance(name, str) and name.strip():
                    text = name.strip()
                    kind = "file"
                    break
                if isinstance(attachments, list) and attachments:
                    text = ""
                    kind = "image"
                    urls = [_attachment_url(item) for item in attachments]
                    quote_urls = [url for url in urls if url][:4]
                    break
                single = _attachment_url(element)
                if single:  # 有的版本把图片地址直接放在元素上
                    text = ""
                    kind = "image"
                    quote_urls = [single]
                    break
                if ref_idx:
                    kind = "other"
                    break

        if self.rt_bool("quote_probe", False) and not text:
            reference = raw.get("message_reference")
            log.info("quote probe (c2c): keys=%s reference=%r",
                     ",".join(sorted(raw.keys())) if isinstance(raw, dict) else "-",
                     reference)

        # Private chats carry the quote as message_reference instead of msg_elements.
        if kind == "text" and not text:
            reference = raw.get("message_reference")
            if isinstance(reference, dict):
                content = reference.get("content")
                ref_id = str(reference.get("message_id") or reference.get("id") or "")
                if isinstance(content, str) and content.strip():
                    text = content.strip()
                if ref_id:
                    item = self.pool.get(ref_id)
                    if item is not None and item.at >= time.time() - self._pool_ttl():
                        return {
                            "ref_id": ref_id,
                            "resolved": True,
                            "author": "你自己（机器人）" if item.outbound else (item.author or "对方"),
                            "text": text or item.text,
                            "outbound": bool(item.outbound),
                            "kind": "text",
                        }
                    if text:
                        return {
                            "ref_id": ref_id,
                            "resolved": True,
                            "author": "",
                            "text": text,
                            "outbound": False,
                            "kind": "text",
                        }
                elif text:
                    return {"ref_id": "", "resolved": True, "author": "", "text": text, "outbound": False, "kind": "text"}

        if kind == "text" and not text:
            flat = _scene_ext(raw.get("message_scene"))
            ref_idx = flat.get("ref_msg_idx", "") or ref_idx
            if not ref_idx:
                return None
            author, outbound = self._quote_author(ref_idx)
            message_id = self.pool_idx.get(ref_idx, "")
            item = self.pool.get(message_id) if message_id else None
            if item is None or item.at < time.time() - self._pool_ttl():
                return {"ref_id": ref_idx, "resolved": False, "author": author, "text": "", "kind": "text"}
            return {
                "ref_id": ref_idx,
                "resolved": True,
                "author": author,
                "text": item.text,
                "outbound": outbound,
                "kind": "text",
            }

        if not ref_idx and kind == "text" and not text:
            return None
        if not ref_idx:
            return None

        if self.rt_bool("quote_probe", False):
            log.info("quote element: kind=%s len=%d ref=%s", kind, len(text), short_id(ref_idx))
        author, outbound = self._quote_author(ref_idx)
        return {
            "ref_id": ref_idx,
            "resolved": True,
            "author": author,
            "text": text,
            "outbound": outbound,
            "kind": kind,
            "urls": list(quote_urls),
        }

    def _merge_queued(
        self,
        conv_key: str,
        text: str,
        images: List[Dict[str, str]],
        sender_name: str,
        is_owner: bool,
        chime: bool,
        chat: bool = False,
        *,
        items: Optional[List[Dict[str, Any]]] = None,
        history_lines: Optional[List[str]] = None,
    ) -> None:
        """One conversation runs one turn at a time; later messages wait here."""
        entry = self.queued.get(conv_key)
        if entry is None:
            entry = QueuedPrompt()
            self.queued[conv_key] = entry
        img_list = list(images or [])
        if items:
            entry.items.extend(items)
        elif text.strip() or img_list:
            entry.items.append(_entry_item(text, sender_name, img_list))
        if text.strip():
            entry.parts.append(text)
        entry.images.extend(img_list)
        if history_lines:
            entry.history_lines.extend(history_lines)
        entry.sender_name = sender_name
        entry.is_owner = is_owner or entry.is_owner
        entry.chime = entry.chime and chime
        entry.chat = entry.chat and chat if entry.parts[:-1] else chat
        log.info("queued behind running turn in %s (%d part(s))", conv_key, len(entry.parts))

    async def _drain_queued(self, conv_key: str) -> None:
        """Send the merged backlog once the running turn has finished."""
        entry = self.queued.pop(conv_key, None)
        if entry is None:
            return
        age = time.time() - entry.first_at
        if age > self.config.stale_prompt_s:
            log.info("dropping %.0fs-old backlog in %s to avoid a stale answer", age, conv_key)
            return
        text = "\n".join(part for part in entry.parts if part.strip())
        items = list(getattr(entry, "items", None) or [])
        hist = list(getattr(entry, "history_lines", None) or [])
        images = list(entry.images or [])
        if not text and not items and not images:
            return
        extra: Dict[str, Any] = {}
        if items:
            extra["items"] = items
        if hist:
            extra["history_lines"] = hist
        await self._submit(
            conv_key, text, entry.sender_name, entry.is_owner, images,
            chime=entry.chime, chat=entry.chat, **extra,
        )

    async def _submit(
        self,
        conv_key: str,
        text: str,
        sender_name: str,
        is_owner: bool,
        images: Optional[List[Dict[str, str]]] = None,
        *,
        chime: bool = False,
        chat: bool = False,
        items: Optional[List[Dict[str, Any]]] = None,
        history_lines: Optional[List[str]] = None,
    ) -> None:
        self._release_if_stuck(conv_key)
        if self._inflight.get(conv_key, 0) > 0 or conv_key in self.queued:
            self._merge_queued(
                conv_key, text, images or [], sender_name, is_owner, chime, chat,
                items=items, history_lines=history_lines,
            )
            return
        quote = self._pending_quotes.pop(conv_key, None)
        # Never reuse an earlier sender's images here: a later text message would
        # otherwise be delivered with pictures attributed to the wrong person.
        self.recent_images.pop(conv_key, None)
        img_list = list(images or [])[:4]
        rendered_history: Optional[List[str]] = list(history_lines or []) or None
        if items:
            text, sender_name, img_list, entries = _merged_payload(
                [text], items, img_list, sender_name
            )
            if entries and not rendered_history:
                rendered_history = _entries_text(entries).split(chr(10))
        text = _render_image_text(text)
        # 表情由机器人按语义自动配（0.4.0 起），模型不用再记住几十个文件名；
        # 只想指定某一张时才写 [[sticker: 名字]]。
        stickers = self.sticker_names()
        if stickers and text.strip():
            text = text + "\n（表情会由机器人按语境自己补一张；确实要指定就单独一行写 [[sticker: 名字]]）"
        if chat and text.strip():
            # 长度与"别复述过程"由插件侧的群聊指令负责，这里只补一条不重复的话
            text = "【闲聊模式】不要调用工具。" + chr(10) + text
        # 人设只在新会话的第一条消息里带一次，由插件按会话判断
        persona = ""
        if self.rt_bool("persona_enabled", False):
            slot = "persona_group" if conv_key.startswith("group:") else "persona_c2c"
            persona = self.rt_str(slot, "").strip()
        self._chat_turns[conv_key] = bool(chat)
        if not hasattr(self, "_user_texts"):
            self._user_texts = {}
        self._user_texts[conv_key] = text
        extra: Dict[str, Any] = {}
        if rendered_history:
            extra["history_lines"] = rendered_history
        try:
            await self.bridge.inbound(
                conv_key=conv_key,
                text=text,
                sender_name=sender_name,
                is_owner=is_owner,
                approval_target=self._owner_conv(),
                images=img_list,
                chime=chime,
                quote=quote,
                auto_group=self.rt_bool("auto_group", True),
                auto_group_root=self.rt_str("auto_group_root", ""),
                persona=persona,
                **extra,
            )
        except BridgeError as error:
            # 详细报错只进日志，给用户的是人设口吻的软提示，不暴露内部错误
            log.error("inbound failed: %s", error)
            await self.send_text(conv_key, "哎呀，本鱼似乎出了一点问题。")
            return
        self._submitted_at[conv_key] = time.time()
        self._inflight[conv_key] = self._inflight.get(conv_key, 0) + 1
        self._inflight_at[conv_key] = time.time()
        if not chime:
            self._arm_ack(conv_key)

    async def _buffer_context(self, conv_key: str, text: str, sender_name: str) -> None:
        """Disabled on purpose: replaying chatter into every prompt bloated the
        Session history until the model call 400'd. The judge batch carries the
        context instead, so nothing is forwarded here."""
        return

    # -- debounce: several consecutive messages become one prompt ----------- #
    async def _queue_message(
        self,
        conv_key: str,
        text: str,
        sender_name: str,
        is_owner: bool,
        images: List[Dict[str, str]],
        *,
        chat: bool = False,
        quote: Optional[Dict[str, Any]] = None,
        history_lines: Optional[List[str]] = None,
    ) -> None:
        if quote:
            self._pending_quotes[conv_key] = quote
        entry = self.pending.get(conv_key)
        if entry is None:
            entry = Pending()
            self.pending[conv_key] = entry
        img_list = list(images or [])[:4]
        if text.strip() or img_list:
            entry.items.append(_entry_item(text, sender_name, img_list))
        if text.strip():
            entry.parts.append(text)
        entry.images.extend(img_list)
        if history_lines:
            entry.history_lines.extend(history_lines)
        entry.sender_name = sender_name
        entry.is_owner = is_owner
        entry.chat = entry.chat and chat if entry.parts[:-1] else chat
        if entry.job is not None and not entry.job.done():
            entry.job.cancel()
        entry.job = asyncio.create_task(self._flush(conv_key))

    async def _flush(self, conv_key: str) -> None:
        entry = self.pending.get(conv_key)
        if entry is None:
            return
        debounce_s = self.rt_int("debounce_ms", int(self.config.debounce_s * 1000)) / 1000.0
        debounce_max_s = self.rt_int("debounce_max_ms", int(self.config.debounce_max_s * 1000)) / 1000.0
        wait = min(debounce_s, max(0.05, debounce_max_s - (time.time() - entry.started)))
        try:
            await asyncio.sleep(wait)
        except asyncio.CancelledError:
            return
        entry = self.pending.pop(conv_key, None)
        if entry is None:
            return
        text = "\n".join(part for part in entry.parts if part.strip())
        items = list(getattr(entry, "items", None) or [])
        hist = list(getattr(entry, "history_lines", None) or [])
        images = list(entry.images or [])
        if not text and not items and not images:
            return
        extra: Dict[str, Any] = {}
        if items:
            extra["items"] = items
        if hist:
            extra["history_lines"] = hist
        await self._submit(conv_key, text, entry.sender_name, entry.is_owner, images, chat=entry.chat, **extra)

    # -- event feed --------------------------------------------------------- #
    def _load_cursor(self) -> Optional[int]:
        """Resume the bridge event feed where the previous process stopped.

        Replies produced while the bot was restarting stay in the plugin's ring
        buffer, so reloading the cursor delivers them instead of dropping them.
        """
        try:
            return int(CURSOR_FILE.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def _save_cursor(self, cursor: Optional[int]) -> None:
        if cursor is None:
            return
        try:
            CURSOR_FILE.parent.mkdir(parents=True, exist_ok=True)
            CURSOR_FILE.write_text(str(cursor), encoding="utf-8")
        except OSError:
            pass

    METRIC_KEYS = (
        "c2c_msgs", "group_msgs", "group_at", "group_images", "quotes",
        "judge_calls", "judge_spoke", "judge_silent", "hook_skips",
        "judge_score0", "judge_score1", "judge_score2", "judge_score3",
        "streams", "stream_fallbacks", "files_image", "files_doc", "files_sent",
        "approvals", "approvals_allow", "approvals_deny",
        "questions", "questions_answered", "question_timeouts",
        "mutes", "unmutes", "kicks", "errors",
    )

    def _bump(self, name: str, n: int = 1) -> None:
        """Cheap counters for the dashboard; never allowed to break a handler."""
        if not hasattr(self, "_metrics"):
            self._metrics = {key: 0 for key in self.METRIC_KEYS}
            self._metrics_at = 0.0
        self._metrics[name] = int(self._metrics.get(name, 0)) + n
        now = time.time()
        if n:
            bucket = int(now // 60) * 60
            series = getattr(self, "_series", None)
            if series is None:
                series = self._series = {}
            cell = series.setdefault(bucket, {})
            cell[name] = int(cell.get(name, 0)) + n
            cutoff = now - 180 * 60
            for stale in [key for key in series if key < cutoff]:
                series.pop(stale, None)
        self._archive_complete_minutes(now)
        if now - float(getattr(self, "_metrics_at", 0.0)) < 3.0:
            return
        self._metrics_at = now
        self._write_metrics()

    def _write_metrics(self) -> None:
        """Persist counters/series/timeline; the file's started_at always tracks the live process."""
        try:
            METRICS_FILE.write_text(
                json.dumps(
                    {
                        "started_at": getattr(self, "_started_at", 0.0),
                        **self._metrics,
                        "series": getattr(self, "_series", {}),
                        "events": getattr(self, "_events", []),
                        "runtime": {
                            "inflight": sum(int(v) for v in getattr(self, "_inflight", {}).values()),
                            "queued": len(getattr(self, "queued", {}) or {}),
                            "chatter": sum(len(getattr(entry, "lines", [])) for entry in (getattr(self, "chatter", {}) or {}).values()),
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _read_recent_archive(self, now: float, window_s: float = 180 * 60) -> Dict[int, Dict[str, int]]:
        """Finished minutes from the per-day JSONL files inside the window."""
        rows: Dict[int, Dict[str, int]] = {}
        for offset in (0, 1):  # 跨零点时补上前一天
            day = time.strftime("%Y-%m-%d", time.localtime(now - offset * 86400))
            path = METRICS_DIR / f"{day}.jsonl"
            if not path.exists():
                continue
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    bucket = int(row.pop("minute"))
                    if now - bucket > window_s:
                        continue
                    rows[bucket] = {key: int(value) for key, value in row.items()}
            except (OSError, ValueError) as error:
                log.debug("metrics archive read failed (%s): %s", day, error)
        return rows

    def _seed_metrics(self) -> None:
        """Everything except uptime is time-based: counters, per-minute series and the timeline all survive a restart."""
        try:
            saved = json.loads(METRICS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        now = time.time()
        archived = self._read_recent_archive(now)
        totals: Dict[str, int] = {key: 0 for key in self.METRIC_KEYS}
        for cell in archived.values():
            for key, value in cell.items():
                if key in totals:
                    totals[key] += value
        # metrics.json 是绝对总数，JSONL 是逐分钟明细；取较大值，免得被节流丢掉的最后几秒把总数拉低
        self._metrics = {
            key: max(int(saved.get(key, 0) or 0), totals.get(key, 0)) for key in self.METRIC_KEYS
        }
        self._metrics_at = 0.0
        series: Dict[int, Dict[str, int]] = dict(archived)
        saved_series = saved.get("series")
        if isinstance(saved_series, dict):
            for bucket, cell in saved_series.items():
                try:
                    key = int(bucket)
                except (TypeError, ValueError):
                    continue
                if now - key > 180 * 60 or not isinstance(cell, dict):
                    continue
                series.setdefault(key, {name: int(value) for name, value in cell.items()})
        self._series = series
        self._archived = set(archived)
        events = saved.get("events")
        if isinstance(events, list):
            self._events = events[-20:]
        if saved.get("scale"):
            self._lifecycle = str(saved.get("scale"))
        self._write_metrics()  # 启动即刷新 started_at，面板的运行时长不必等第一条消息

    def _archive_complete_minutes(self, now: float) -> None:
        """Append each finished minute to a per-day JSONL so history outlives a restart."""
        series = getattr(self, "_series", None)
        if not series:
            return
        written = getattr(self, "_archived", None)
        if written is None:
            written = self._archived = set()
        current = int(now // 60) * 60
        try:
            METRICS_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        for bucket in sorted(series):
            if bucket >= current or bucket in written:
                continue
            cell = series[bucket]
            day = time.strftime("%Y-%m-%d", time.localtime(bucket))
            line = json.dumps({"minute": int(bucket), **{k: int(v) for k, v in cell.items()}}, ensure_ascii=False)
            try:
                with (METRICS_DIR / f"{day}.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(line + chr(10))
            except OSError as error:
                log.debug("metrics archive failed: %s", error)
                continue
            written.add(bucket)
        if len(written) > 2000:
            self._archived = set(sorted(written)[-500:])
        self._prune_metrics(now)

    def _prune_metrics(self, now: float) -> None:
        """Keep at most metrics_keep_days of archive; prune once per day."""
        keep_days = max(1, self.rt_int("metrics_keep_days", 30))
        last = float(getattr(self, "_pruned_at", 0.0))
        if now - last < 3600:
            return
        self._pruned_at = now
        cutoff = now - keep_days * 86400
        removed = 0
        try:
            for path in METRICS_DIR.glob("*.jsonl"):
                try:
                    day_start = time.mktime(time.strptime(path.stem, "%Y-%m-%d"))
                except ValueError:
                    continue
                if day_start < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            for path in JUDGE_SERIES_DIR.glob("*.jsonl"):
                try:
                    day_start = time.mktime(time.strptime(path.stem, "%Y-%m-%d"))
                except ValueError:
                    continue
                if day_start < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            for path in LOG_DIR.glob("*.log.*"):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    continue
        except OSError as error:
            log.debug("metrics prune failed: %s", error)
            return
        if removed:
            log.info("pruned %d old metric/log file(s) (keep %d days)", removed, keep_days)

    def _timeline(self, kind: str, text: str) -> None:
        """Last few interesting things, for the dashboard timeline."""
        if not hasattr(self, "_events"):
            self._events = []
        self._events.append({"at": time.time(), "kind": kind, "text": str(text)[:120]})
        if len(self._events) > 20:
            self._events = self._events[-20:]

    def _note_owner_activity(self, conv_key: str, is_owner: bool) -> None:
        """Group-admin tools are owner-only: remember who spoke last in this conversation."""
        if not hasattr(self, "_owner_recent"):
            self._owner_recent = {}
        self._owner_recent[conv_key] = time.time() if is_owner else 0.0

    def _admin_allowed(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        """A tool call may act only when the owner is the one who just asked."""
        conv_key = str(payload.get("convKey") or "")
        group = str(payload.get("group") or "")
        if conv_key.startswith("c2c:"):
            return (conv_key == self._owner_conv(), "只有主人能使用群管理功能")
        if conv_key and conv_key != f"group:{group}":
            return (False, "会话与目标群不一致")
        last = getattr(self, "_owner_recent", {}).get(conv_key, 0.0)
        if last <= 0 or time.time() - last > self.rt_float("admin_owner_window_s", 300):
            return (False, "只有主人能使用群管理功能（最近没有主人的指令）")
        return (True, "")

    async def _tool_send_file(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """qq_send_file 工具的执行体：路径校验 → 平台上传 → 原样回报结果。"""
        conv_key = str(payload.get("convKey") or "")
        raw_path = str(payload.get("path") or "").strip()
        if not conv_key.startswith(("group:", "c2c:")):
            return {"status": "done", "ok": False, "error": "convKey 必须是 group:… 或 c2c:…"}
        if not raw_path:
            return {"status": "done", "ok": False, "error": "path 不能为空"}
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            return {"status": "done", "ok": False, "error": "找不到该会话"}
        allowed = self._allowed_file(raw_path)
        if allowed is None:
            candidate = Path(raw_path).expanduser()
            if not candidate.exists():
                reason = "文件不存在"
            elif candidate.is_dir():
                reason = "这是个目录，不是文件"
            else:
                reason = "路径不在允许目录内，或是被禁止外发的文件"
            log.warning("qq_send_file refused %s: %s", raw_path, reason)
            return {"status": "done", "ok": False, "error": reason, "file": candidate.name}
        # 平台同一会话只允许一个开放流：媒体消息会打断进行中的流。
        # 工具调用通常正好落在两段正文之间（流已封口），但万一还有流开着，先封口再发。
        await self._seal_stream_before_send(conv_key)
        report = await self._send_file_report(target, allowed)
        return {"status": "done", **report}

    async def _admin_loop(self) -> None:
        """Execute group-admin requests queued by the panel/tools (mute / kick / members)."""
        outbox = STATE_DIR / "admin"
        while True:
            try:
                if outbox.is_dir():
                    for path in sorted(outbox.glob("*.json")):
                        payload = {}
                        try:
                            payload = json.loads(path.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            path.unlink(missing_ok=True)
                            continue
                        status_now = payload.get("status")
                        if status_now not in (None, "pending"):
                            # 上次执行到一半进程崩了：running 超时才回收，避免无限重复禁言
                            if status_now == "running":
                                started = float(payload.get("_claimed_at") or 0)
                                stale_after = 300 if payload.get("action") == "send_file" else 120
                                if time.time() - started > stale_after:
                                    log.warning("admin job %s stuck in running; dropping", path.name)
                                    try:
                                        path.write_text(
                                            json.dumps({**payload, "status": "done", "ok": False,
                                                        "error": "stale running job dropped"}, ensure_ascii=False),
                                            encoding="utf-8",
                                        )
                                    except OSError:
                                        pass
                            continue
                        # 先原子地标记为 running，避免同一文件在同一轮/下一轮被重复执行
                        try:
                            path.write_text(
                                json.dumps({**payload, "status": "running", "_claimed_at": time.time()},
                                           ensure_ascii=False),
                                encoding="utf-8",
                            )
                        except OSError:
                            continue
                        result = {"status": "done", "ok": False, "error": "unknown action"}
                        try:
                            action = str(payload.get("action") or "")
                            if action in ("group", "muted", "member", "stats"):
                                result = await self._info_action(action, payload)
                                path.write_text(json.dumps({**payload, **result}, ensure_ascii=False), encoding="utf-8")
                                continue
                            if action == "send_file":
                                # 模型发起的发文件（qq_send_file 工具）：不看"主人最近说过话"，
                                # 那是群管动作的门槛；这里看的是路径白名单 + 会话合法。
                                # 上传可能要几十秒：丢到后台任务，别把同一队列里的禁言/踢人卡住。
                                queued = dict(payload)

                                async def _finish_send(job_path=path, job_payload=queued):
                                    try:
                                        outcome = await self._tool_send_file(job_payload)
                                    except Exception as error:  # noqa: BLE001 - report, never kill the loop
                                        log.exception("send_file failed: %s", error)
                                        outcome = {"status": "done", "ok": False, "error": str(error) or type(error).__name__}
                                    try:
                                        job_path.write_text(json.dumps({**job_payload, **outcome}, ensure_ascii=False), encoding="utf-8")
                                    except OSError:
                                        pass
                                    log.info("send_file -> %s", "ok" if outcome.get("ok") else outcome.get("error"))

                                task = asyncio.create_task(_finish_send())
                                self._bg_tasks.add(task)
                                task.add_done_callback(self._bg_tasks.discard)
                                continue
                            allowed, why = self._admin_allowed(payload)
                            if not allowed:
                                log.warning("admin %s refused: %s", action, why)
                                path.write_text(
                                    json.dumps({**payload, "status": "done", "ok": False, "error": why}, ensure_ascii=False),
                                    encoding="utf-8",
                                )
                                continue
                            if (
                                action == "kick"
                                and not payload.get("confirmed")
                                and self.rt_bool("kick_confirm", True)
                            ):
                                if not payload.get("id"):
                                    payload["id"] = uuid.uuid4().hex[:12]
                                # 踢人不可逆：先到主人私聊要一次二次确认
                                request_id = str(payload.get("id") or "")
                                payload["_path"] = str(path)
                                self._admin_confirm[request_id] = dict(payload)
                                target_group = str(payload.get("group") or "")
                                target_member = str(payload.get("member") or "")
                                who = self._display_name(f"group:{target_group}", target_member)
                                group_label = await self._group_name(target_group) or ("…" + target_group[-6:])
                                await self.send_text(
                                    self._owner_conv(),
                                    "⚠ 请求踢人" + chr(10)
                                    + "群：" + group_label + chr(10)
                                    + "成员：" + who
                                    + ("" if not who.startswith("群友") else "（昵称未知，这是短号）") + chr(10)
                                    + "点下面的按钮确认，取消则不动。",
                                    keyboard=kick_confirm_keyboard(request_id),
                                )
                                path.write_text(
                                    json.dumps({**payload, "status": "waiting"}, ensure_ascii=False),
                                    encoding="utf-8",
                                )
                                continue
                            group = str(payload.get("group") or "")
                            member = str(payload.get("member") or "")
                            if action == "mute" and group and member:
                                raw_seconds = payload.get("seconds")
                                # 注意：0 是「解禁」，不能被 or 600 吞成 10 分钟
                                seconds = 600 if raw_seconds is None else int(raw_seconds)
                                # 官方字段：op=add/del + mute_expire_at（RFC3339，带时区）
                                entry: Dict[str, Any] = {"op": "add" if seconds > 0 else "del", "member_openid": member}
                                if seconds > 0:
                                    expire = time.time() + seconds
                                    entry["mute_expire_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(expire)) + "+08:00"
                                await self.api.set_group_restrict_chat_setting(group_openid=group, members=[entry])
                                still_muted = None
                                try:
                                    state_now = await self.api.get_group_restrict_chat_setting(group_openid=group)
                                    still_muted = any(
                                        str(item.get("member_openid")) == member
                                        for item in (state_now.get("members") or [])
                                    )
                                except Exception as error:  # noqa: BLE001 - state re-read is best effort
                                    log.warning("mute state re-read failed: %s", error)
                                result = {
                                    "status": "done",
                                    "ok": True,
                                    "group_name": await self._group_name(group),
                                    "member_name": self._display_name(f"group:{group}", member),
                                    "seconds": seconds,
                                    "op": entry["op"],
                                    "still_muted": still_muted,
                                }
                                self._bump("unmutes" if entry["op"] == "del" else "mutes")
                                self._timeline("admin", f'mute {entry["op"]} {seconds}s')
                            elif action == "kick" and group and member:
                                await self.api.batch_remove_group_members(
                                    group_openid=group,
                                    member_openids=[member],
                                    add_to_member_blacklist=bool(payload.get("blacklist")),
                                )
                                result = {"status": "done", "ok": True}
                                self._bump("kicks")
                                self._timeline("admin", "kick")
                            elif action == "mute_state" and group:
                                state = await self.api.get_group_restrict_chat_setting(group_openid=group)
                                result = {"status": "done", "ok": True, "state": state}
                            elif action == "members":
                                result = {"status": "done", "ok": True, "members": payload.get("known") or {}}
                        except Exception as error:  # noqa: BLE001 - report the platform message verbatim
                            self._bump("errors")
                            result = {"status": "done", "ok": False, "error": str(error)}
                        try:
                            path.write_text(json.dumps({**payload, **result}, ensure_ascii=False), encoding="utf-8")
                        except OSError:
                            pass
                        log.info("admin %s -> %s", payload.get("action"), "ok" if result.get("ok") else result.get("error"))
            except Exception as error:  # noqa: BLE001
                log.warning("admin loop error: %s", error)
            await asyncio.sleep(0.8)

    async def _question_loop(self) -> None:
        """Poll the file outbox the panel writes; render each dsh question as a keyboard."""
        outbox = STATE_DIR / "questions"
        while True:
            try:
                if outbox.is_dir():
                    for path in sorted(outbox.glob("*.json")):
                        try:
                            payload = json.loads(path.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            path.unlink(missing_ok=True)
                            continue
                        conv_key = str(payload.get("convKey") or "")
                        # 未映射会话（gui:xxx）没有真实会话：优先用 payload 给的 target，
                        # 其次回落到主人私聊（老插件不带 target 时也能弹卡片）
                        deliver_to = str(payload.get("target") or "") or conv_key
                        # convKey 现在可能是会话标题或 gui: 标签（都不是真实会话）；
                        # 只要不是 c2c:/group: 就一律回落到主人私聊，别往标题串上发。
                        if not deliver_to.startswith(("c2c:", "group:")):
                            deliver_to = self._owner_conv() or deliver_to
                        question_id = str(payload.get("id") or "")
                        text = str(payload.get("question") or "")
                        options = [str(item) for item in (payload.get("options") or [])]
                        if deliver_to and question_id:
                            if options:
                                body = card_block(
                                    "需要你确认",
                                    [text, "来源：" + self.source_label(payload.get("convKey") or "")],
                                    options,
                                    "点下面的按钮，或直接回复序号。",
                                )
                                keyboard = question_keyboard(question_id, options)
                            else:
                                # 自由问答：没有选项，只提示用户直接回复答案
                                body = card_block(
                                    "需要你回答",
                                    [text, "来源：" + self.source_label(payload.get("convKey") or "")],
                                    None,
                                    "直接回复你的答案即可。",
                                )
                                keyboard = None
                            self._bump("questions")
                            self._timeline("question", question_id[:8])
                            # 记录待答提问：该会话里后续发来的文本会被当成「其他」自定义答案
                            self._pending_questions = {k: v for k, v in self._pending_questions.items() if v != deliver_to}
                            self._pending_questions[question_id] = deliver_to
                            await self.send_text(deliver_to, body, keyboard=keyboard)
                            log.info("question %s delivered to %s", short_id(question_id), conv_key)
                        path.unlink(missing_ok=True)
            except Exception as error:  # noqa: BLE001 - never let the watcher die
                log.warning("question loop error: %s", error)
            await asyncio.sleep(1.0)

    async def _pull_loop(self) -> None:
        cursor = self._load_cursor()
        if cursor is not None:
            log.info("resuming bridge feed from cursor %s", cursor)
        while True:
            _heartbeat()
            # 定期把已完成的分钟落盘（全局+分群判断），不依赖是否有新的 bump，
            # 否则安静时段 judge 归档不刷新，仪表盘开口率会一直是 0
            self._archive_complete_minutes(time.time())
            self._archive_judge(time.time())
            self._write_metrics()  # 刷新 live series，仪表盘 today/各范围不漏最近分钟
            try:
                result = await asyncio.wait_for(
                    self.bridge.pull(cursor, self.config.pull_wait_ms),
                    timeout=(self.config.pull_wait_ms / 1000.0) + 20,
                )
                head = result.get("cursor", cursor)
                events = result.get("events") or []
                if isinstance(head, int) and isinstance(cursor, int) and head < cursor:
                    # 插件重载后序号重置：本次响应里的事件仍要处理完，
                    # 处理完再把游标跳到新 head，不能直接丢弃整批。
                    log.warning("bridge sequence reset (%s -> %s); adopting new head", cursor, head)
                _heartbeat()
                for event in events:
                    if event.get("type") in URGENT_EVENTS:
                        # Approvals must never queue behind a slow reply send: a
                        # stuck turn used to swallow the whole approval card.
                        task = asyncio.create_task(self._handle_urgent(event))
                        self._urgent_tasks.add(task)
                        task.add_done_callback(self._urgent_tasks.discard)
                        continue
                    self._pull_failures = 0
                    await self._handle_event(event)
                # 整批处理完才推进游标：中途异常时下次从旧游标重拉，不丢同批后续
                cursor = head
                self._save_cursor(cursor)
            except asyncio.CancelledError:
                log.warning("pull loop cancelled; watchdog will restart it")
                return
            except BridgeError as error:
                self._pull_failures = getattr(self, "_pull_failures", 0) + 1
                log.warning("bridge pull failed (%d in a row): %s", self._pull_failures, error)
                if self._pull_failures >= 3:
                    # 桥接掉线期间丢掉的 turn/end 会让会话永远"忙"，这里强制解锁
                    for key in list(self._inflight):
                        self._release_if_stuck(key, force=True)
                    self._pull_failures = 0
                await asyncio.sleep(3)
            except Exception as error:  # noqa: BLE001 - keep the feed alive
                self._bump("errors")
                log.exception("pull loop error: %s", error)
                await asyncio.sleep(3)

    async def _pull_watchdog(self) -> None:
        """Keep the event feed alive: restart it whenever the task dies."""
        while True:
            await asyncio.sleep(10)
            task = getattr(self, "_pull_task", None)
            if task is None or task.done():
                reason = "missing" if task is None else ("cancelled" if task.cancelled() else str(task.exception()))
                log.warning("pull loop down (%s); restarting", reason)
                self._pull_task = asyncio.create_task(self._pull_loop())

    async def _handle_urgent(self, event: Dict[str, Any]) -> None:
        """Deliver an approval/notice out of band; one failure must not kill the feed."""
        try:
            await self._handle_event(event)
        except Exception as error:  # noqa: BLE001 - keep the pull loop alive
            log.exception("urgent event failed (%s): %s", event.get("type"), error)

    async def _handle_event(self, event: Dict[str, Any]) -> None:
        kind = event.get("type")
        conv_key = str(event.get("convKey") or "")
        if kind == "reply":
            self._cancel_ack(conv_key)
            text = str(event.get("text") or "").strip()
            tools = event.get("tools") or []
            reason = reason_text(event.get("reason"))
            # Turn bookkeeping happens on every path: a suppressed reply used to
            # leak the in-flight counter, so later messages queued forever.
            self._inflight[conv_key] = max(0, self._inflight.get(conv_key, 1) - 1)
            if conv_key in self._streams:
                # 回合结束了但流还开着（final 事件丢失/异常路径）：这里必须闭合，
                # 否则下一个回合会撞上"其它流式消息发送中"。
                try:
                    await self._close_stream(conv_key)
                except Exception as error:  # noqa: BLE001 - sealing is best effort
                    log.warning("stream seal on turn end failed: %s", error)
            started = self._submitted_at.pop(conv_key, None)
            turn_id = str(event.get("turnId") or "")
            duplicated = False
            if turn_id:
                duplicated = self._streamed_turns.pop(turn_id, None) is not None
            else:
                duplicated = conv_key in self._suppress_reply
                self._suppress_reply.discard(conv_key)
            if duplicated:
                log.info("turn %s already streamed; dropping durable duplicate for %s", turn_id or "-", conv_key)
                await self._drain_queued(conv_key)
                return
            join_match = JOIN_MARK_RE.search(text)
            join_score = int(join_match.group(1)) if join_match else None
            if join_match:
                text = JOIN_MARK_RE.sub("", text).strip()
                self._bump("judge_score%d" % join_score)
                threshold = self._judge_thresholds().get(conv_key, self.rt_int("judge_join_threshold", 2))
                if self._chat_turns.get(conv_key) and join_score < threshold:
                    self._judge_thresholds().pop(conv_key, None)
                    self._chat_turns.pop(conv_key, None)
                    self._judge_streaks()[conv_key] = self._judge_streaks().get(conv_key, 0) + 1
                    self._bump("judge_silent")
                    log.info(
                        "chatter judge scored %d < threshold %d in %s; staying silent",
                        join_score, threshold, conv_key,
                    )
                    await self._drain_queued(conv_key)
                    return
                if self._chat_turns.get(conv_key) and not text.strip():
                    self._chat_turns.pop(conv_key, None)
                    self._judge_streaks()[conv_key] = self._judge_streaks().get(conv_key, 0) + 1
                    self._bump("judge_silent")
                    await self._drain_queued(conv_key)
                    return
            elif JOIN_LEAK_LINE_RE.search(text):
                # 兜底：解析失败但明显是残缺 join 标记，也不能把 "[[join:2" 发到 QQ。
                log.warning("malformed join marker stripped in %s", conv_key)
                text = JOIN_LEAK_LINE_RE.sub("", text).strip()
            if NO_REPLY_MARK in text:
                if self._chat_turns.pop(conv_key, False):
                    self._judge_streaks()[conv_key] = self._judge_streaks().get(conv_key, 0) + 1
                    self._bump("judge_silent")
                    log.info("agent stayed silent in %s (chatter judge)", conv_key)
                    await self._drain_queued(conv_key)
                    return
                # A real question (@ or private chat) must never be answered with silence.
                log.warning("model tried to stay silent on a directed message in %s; answering instead", conv_key)
                text = text.replace(NO_REPLY_MARK, "").strip() or "在的，你说。"
            if self._chat_turns.pop(conv_key, False):
                self._judge_streaks()[conv_key] = 0
                self._bump("judge_spoke")
                self._bump_judge_daily(conv_key, "spoke")
            had_media = bool(SEND_FILE_MARK.search(text) or STICKER_MARK.search(text))
            self._spawn_files(conv_key, text)
            text = STICKER_MARK.sub("", SEND_FILE_MARK.sub("", text)).strip()
            if had_media and not text:
                # 文件本身就是这轮的全部内容，不必再说"没有文字输出"
                await self._drain_queued(conv_key)
                return
            if not text:
                used = f"（调用了 {len(tools)} 个工具：{'、'.join(tools[:8])}）" if tools else ""
                text = f"（本轮结束 {reason or 'done'}，没有文字输出）{used}"
            if started is not None:
                log.info(
                    "reply latency %.2fs for %s (tools=%d, reason=%s)",
                    time.time() - started,
                    conv_key,
                    len(tools),
                    reason or "-",
                )
            if not hasattr(self, "_reply_texts"):
                self._reply_texts = {}
            self._reply_texts[conv_key] = text
            reply_suggest = normalize_suggestions(event.get("suggest"))
            await self.send_text(conv_key, text, suggest=reply_suggest or None)
            self._bot_spoke_at[conv_key] = time.time()
            if not had_media:
                await self._maybe_decorate(conv_key)
            await self._drain_queued(conv_key)

        if kind == "stream":
            await self._handle_stream(event)
            return
        if kind == "approval":
            # 审批卡片会打断流式帧：先闭合本会话的流再发
            await self._seal_stream_before_send(str(event.get("convKey") or ""))
            await self._deliver_approval(event)
            return
        if kind == "notice":
            await self.send_text(str(event.get("target") or conv_key), str(event.get("text") or ""))
            return

    def _stream_degraded(self, conv_key: str) -> bool:
        until = getattr(self, "_stream_holdoff", {}).get(conv_key, 0.0)
        return until > time.time()

    def _hold_stream(self, conv_key: str, why: str) -> None:
        if not hasattr(self, "_stream_holdoff"):
            self._stream_holdoff = {}
        hold = self.rt_float("stream_retry_s", 120)
        self._stream_holdoff[conv_key] = time.time() + hold
        log.warning("streaming suspended in %s for %.0fs: %s", conv_key, hold, why)

    def _new_stream_state(self, conv_key: str, target: Target, turn_id: str) -> Dict[str, Any]:
        self._msg_seq += 1
        return {
            "index": 0,
            "text": "",
            "sent_text": "",
            "last": 0.0,
            "msg_seq": self._msg_seq,
            "event_id": target.last_msg_id or "",
            "stream_msg_id": "",
            "turn_id": turn_id,
        }

    async def _stream_post(self, target: Target, state: Dict[str, Any], done: bool) -> bool:
        """One frame. index is allocated strictly increasing, only after a success.

        Normal replies keep the exact original replace/state-10 protocol. Replies carrying
        suggest_prompt use the SDK's official append protocol for every frame (state=1
        deltas, then empty state=20 with suggest_prompt); mixing append after replace
        is rejected by the platform.
        """
        full_text = str(state.get("text") or "")
        body = clean_marks(full_text).strip()
        if not body:
            return True
        suggestions = normalize_suggestions(state.get("suggest")) if done else []
        sent_body = str(state.get("sent_body") or "").strip()

        async def send(input_state: int, content: str, input_mode: str, suggest_prompt: Optional[List[Dict[str, str]]] = None) -> bool:
            payload: Dict[str, Any] = {
                "input_mode": input_mode,
                "input_state": input_state,
                "content_type": "markdown",
                "content_raw": content,
                "event_id": state["event_id"],
                "msg_seq": int(state["msg_seq"]),
                "index": int(state["index"]),
            }
            if target.last_msg_id:
                payload["msg_id"] = target.last_msg_id
            if state.get("stream_msg_id"):
                payload["stream_msg_id"] = state["stream_msg_id"]
            if suggest_prompt:
                payload["suggest_prompt"] = suggest_prompt
            http = getattr(self.api, "_http", None)
            previous = getattr(http, "base_url", None)
            try:
                if previous:
                    # stream_messages lives on the sgroup host; the SDK default
                    # (api.bot.qq.com) answers 50015001 "系统繁忙" for it.
                    http.base_url = SG_GROUP_BASE_URL
                response = await self.api.post_c2c_stream_message(openid=target.openid, **payload)
            except Exception as error:  # noqa: BLE001 - a refused frame must never lose the answer
                message = str(error)
                log.warning("stream frame failed (%s): %s", type(error).__name__, message)
                if "其它流式消息发送中" in message or "引导已经结束" in message:
                    self._hold_stream(target.conv_key, "platform reports another open stream")
                return False
            finally:
                if previous:
                    http.base_url = previous
            if isinstance(response, dict) and response.get("id") and not state.get("stream_msg_id"):
                state["stream_msg_id"] = response["id"]
            state["index"] = int(state["index"]) + 1
            state["sent_text"] = state["text"]
            state["sent_body"] = clean_marks(full_text).strip() if input_mode == "append" else clean_marks(content).strip()
            if input_mode == "append":
                # 官方自动建议示例：append 分片的 msg_seq 逐帧递增（replace 示例固定不变）。
                state["msg_seq"] = int(state["msg_seq"]) + 1
            state["last"] = time.time()
            self._persist_streams()
            return True

        if state.get("append_mode"):
            # 官方自动建议示例：全部 append，正文只发未下发后缀，最后空正文 state=20 带建议。
            if not sent_body:
                suffix = body
            elif body.startswith(sent_body):
                suffix = body[len(sent_body):]
            else:
                log.warning("stream append prefix changed in %s; closing with streamed content", target.conv_key)
                suffix = ""
            if suffix:
                if not await send(1, suffix, "append"):
                    log.warning("stream append frame failed in %s; closing normally", target.conv_key)
                    return await send(10, body, "replace")
            if done:
                if suggestions:
                    # 给平台/客户端留出应用最后一帧正文的时间；紧跟着空 state=20 收尾会丢掉最后一帧。
                    wait = 0.5 - (time.time() - float(state.get("last", 0.0)))
                    if wait > 0:
                        await asyncio.sleep(wait)
                    if await send(20, "", "append", suggestions):
                        return True
                    log.warning("stream suggest close failed in %s; closing normally without suggestions", target.conv_key)
                close_body = sent_body if sent_body and not body.startswith(sent_body) else body
                return await send(10, close_body, "replace")
            return True

        # 无建议的原版 replace 流式（含 state=10 收尾）完全不变。
        if done and suggestions:
            # 兜底：工具在流已经用 replace 开始后才给建议（无法切协议）时，沿用原版
            # replace 收尾；state=20 失败则退回 state=10（不丢正文）。
            if sent_body != body:
                if not sent_body or body.startswith(sent_body):
                    if not await send(1, body, "replace"):
                        return await send(10, body, "replace")
                else:
                    log.warning("stream final differs from sent prefix in %s; closing with streamed content", target.conv_key)
                    if await send(20, "", "append", suggestions):
                        return True
                    return await send(10, sent_body or body, "replace")
            if await send(20, body, "replace", suggestions):
                return True
            log.warning("stream suggest close failed in %s; closing normally without suggestions", target.conv_key)
            return await send(10, body, "replace")
        return await send(10 if done else 1, body, "replace")

    def _mark_streamed(self, conv_key: str, state: Dict[str, Any]) -> None:
        """把这回合记成「已经流式送出」，好让 turn/end 的耐久回复被抑制。"""
        if state.get("turn_id"):
            # 分段 id 形如 <turnId>#<n>：按基准 turnId 记账，
            # 这样 turn/end 的耐久回复会被判定为"已经流式送出"而不再重发。
            base_turn = str(state["turn_id"]).split("#", 1)[0]
            self._streamed_turns[base_turn] = time.time()
            if len(self._streamed_turns) > 50:
                for stale in sorted(self._streamed_turns, key=self._streamed_turns.get)[:10]:
                    self._streamed_turns.pop(stale, None)
        else:
            self._suppress_reply.add(conv_key)

    async def _close_stream(self, conv_key: str) -> bool:
        """Strictly seal the open stream: exactly one final frame, then forget it."""
        state = self._streams.pop(conv_key, None)
        self._persist_streams()
        if state is None or not state.get("stream_msg_id"):
            return True
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None:
            return True
        return await self._stream_post(target, state, True)

    async def _handle_stream(self, event: Dict[str, Any]) -> None:
        """Progressive C2C delivery with a strict one-open-stream contract.

        The platform allows a single open stream per user, requires index to
        increase per frame, and refuses anything after input_state 10. So: one
        session per turn, frames serialised per conversation, a guaranteed seal
        on the final event, and a plain-message fallback when the platform
        refuses - never a silently lost answer.
        """
        conv_key = str(event.get("convKey") or "")
        target = self.targets.get(conv_key) or self._target_from_key(conv_key)
        if target is None or target.kind != "c2c":
            return
        if not self.rt_bool("stream_enabled", False):
            return
        final = bool(event.get("final"))
        delta = str(event.get("text") or "")
        turn_id = str(event.get("turnId") or "")
        if final and turn_id and turn_id in self._streamed_turns:
            # 同一回合的收尾事件重投：这条回答已经流式送出去了，别再开一个新气泡
            log.info("duplicate final stream event for turn %s ignored", turn_id)
            self._streams.pop(conv_key, None)
            self._persist_streams()
            return
        if not hasattr(self, "_stream_locks"):
            self._stream_locks = {}
        lock = self._stream_locks.setdefault(conv_key, asyncio.Lock())
        async with lock:
            if self._stream_degraded(conv_key):
                if final and delta.strip():
                    await self.send_text(conv_key, clean_marks(delta).strip())
                    self._spawn_files(conv_key, delta)
                return
            state = self._streams.get(conv_key)
            if state is None:
                self._bump("streams")
                state = self._new_stream_state(conv_key, target, str(event.get("turnId") or ""))
                state["append_mode"] = bool(event.get("append"))
                self._streams[conv_key] = state
            if final:
                state["suggest"] = normalize_suggestions(event.get("suggest"))
            if delta:
                if final:
                    # 最终事件可能是「整段文本」（deltas 已经逐段流过），也可能只是最后一片。
                    # 整段时必须以它替换，叠加会让同一段话在气泡里重复两三遍。
                    streamed = str(state["text"]).rstrip()
                    incoming = delta.rstrip()
                    if not streamed or incoming.startswith(streamed) or streamed in incoming:
                        state["text"] = delta
                    elif streamed.endswith(incoming):
                        state["text"] = streamed
                    else:
                        state["text"] = streamed + delta
                else:
                    state["text"] += delta
            if not clean_marks(str(state["text"])).strip():
                if final:
                    was_delivered = int(state.get("index", 0)) > 0
                    self._streams.pop(conv_key, None)
                    self._persist_streams()
                    if was_delivered:
                        # 这段只发了 [[send_file:…]]（工具化之后老标记仍可能出现）：
                        # 别让回合末的耐久回复再来补一句，否则「⚠ 有文件没发出去」这类
                        # 提示会因为"文本被清空"被重复发一遍。
                        self._spawn_files(conv_key, str(state.get("text") or ""))
                        self._mark_streamed(conv_key, state)
                return
            if final:
                ok = await self._close_stream(conv_key)
                fallback_sent = False
                if not ok:
                    fallback = clean_marks(str(state.get("text") or "")).strip()
                    if fallback and int(state.get("index", 0)) > 0:
                        self._bump("stream_fallbacks")
                        log.warning("stream unusable for %s; falling back to a plain message", conv_key)
                        await self.send_text(conv_key, fallback)
                        fallback_sent = True
                # delivered 决定要不要抑制 durable 回复：什么都没送出去时必须让它照常发，
                # 否则这条回答就凭空消失了。
                delivered = int(state.get("index", 0)) > 0 or fallback_sent
                if delivered:
                    self._spawn_files(conv_key, str(state.get("text") or ""))
                    self._mark_streamed(conv_key, state)
                if ok:
                    log.info("stream finished (%d chars, %d frame(s)) for %s", len(state["text"]), state["index"], conv_key)
                return
            interval = self.rt_float("stream_interval_ms", 300) / 1000.0
            if time.time() - float(state["last"]) < interval:
                return
            if state["sent_text"] == state["text"]:
                return
            if not await self._stream_post(target, state, False):
                # A refused frame makes the session untrustworthy: drop it and let
                # the durable reply carry the answer as one plain message.
                self._streams.pop(conv_key, None)
                self._persist_streams()
    async def _deliver_approval(self, event: Dict[str, Any]) -> None:
        """Send the approval card (buttons + fallback text) to the owner chat."""
        approval_id = str(event.get("approvalId") or "")
        if not approval_id:
            return
        target_key = str(event.get("target") or event.get("convKey") or "")
        if target_key == "":
            return
        tool_name = str(event.get("toolName") or "unknown")
        reason = reason_text(event.get("reason")).strip()
        arguments = str(event.get("argumentPreview") or "").strip()
        self.pending_approvals[approval_id] = event
        self._cancel_ack(str(event.get("convKey") or ""))
        quotes = [f"工具：\u0060{tool_name}\u0060"]
        if arguments:
            quotes.append(f"参数：\u0060{arguments}\u0060")
        if reason:
            quotes.append(f"理由：{reason}")
        quotes.append("来源：" + self.source_label(event.get("convKey")))
        body = [card_block(
            "⚠️ 需要你授权一次操作",
            quotes,
            None,
            "点下面的 **允许 / 拒绝** 按钮，或直接回复「允许」/「拒绝」；超时按拒绝。",
        )]
        self._bump("approvals")
        log.info("delivering approval %s (%s) to %s", approval_id[:8], tool_name, target_key)
        await self.send_text(target_key, "\n".join(body), keyboard=approval_keyboard(approval_id))

    def _spawn_approval(self, conv_key: str, decision: str, approval_id: str) -> None:
        """Run the decision off the interaction handler, but never let it die silently."""
        async def runner() -> None:
            try:
                await self._resolve_approval(conv_key, decision, approval_id)
            except Exception as error:  # noqa: BLE001 - the click must still be acked
                log.exception("approval resolve failed (%s): %s", decision, error)

        task = asyncio.create_task(runner())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _resolve_kick_confirm(self, interaction: Interaction, request_id: str, approved: bool) -> None:
        """Owner-only second confirmation for an irreversible kick."""
        await self._interaction_result(interaction, 0)
        payload = self._admin_confirm.pop(request_id, None)
        if payload is None:
            await self.send_text(self._owner_conv(), "这条踢人请求已经处理过了")
            return
        group = str(payload.get("group") or "")
        member = str(payload.get("member") or "")
        who = self._display_name(f"group:{group}", member)
        result_path = str(payload.pop("_path", "") or "")
        ok, failure = False, None
        if not approved:
            await self.send_text(self._owner_conv(), "已取消：没有踢出 " + who)
            failure = "cancelled by owner"
        else:
            try:
                await self.api.batch_remove_group_members(
                    group_openid=group, member_openids=[member], add_to_member_blacklist=bool(payload.get("blacklist"))
                )
                ok = True
                await self.send_text(self._owner_conv(), "✅ 已踢出 " + who)
            except Exception as error:  # noqa: BLE001 - report platform refusal to the owner
                failure = str(error)
                await self.send_text(self._owner_conv(), f"❌ 踢人失败：{failure}")
        if result_path:
            try:
                Path(result_path).write_text(
                    json.dumps({**payload, "status": "done", "ok": ok, "error": failure}, ensure_ascii=False),
                    encoding="utf-8",
                )
            except OSError as error:
                log.warning("kick result write failed: %s", error)

    async def _resolve_approval(self, conv_key: str, decision: str, approval_id: Optional[str]) -> None:
        if not self.owner_openid:
            await self.send_text(conv_key, "还没认领主人，无法审批。")
            return
        if approval_id:
            # 显式指定了 ID 就必须精确匹配：回退到「最新待审批」会批错操作
            if approval_id not in self.pending_approvals:
                await self.send_text(conv_key, "该审批已失效或不存在。")
                return
            chosen = approval_id
        else:
            chosen = next(reversed(self.pending_approvals), None) if self.pending_approvals else None
            if chosen is None:
                await self.send_text(conv_key, "现在没有待审批的操作。")
                return
        outcome = self.pending_approvals.pop(chosen, None) or {}
        tool_name = str(outcome.get("toolName") or "")
        try:
            await self.bridge.approve(chosen, decision)
        except BridgeError as error:
            await self.send_text(conv_key, f"审批没能送达 DSH：{error}")
            return
        self._decided[chosen] = decision
        self._bump("approvals_allow" if decision == "allow" else "approvals_deny")
        self._timeline("approval", f"{tool_name or 'tool'} -> {decision}")
        while len(self._decided) > 100:
            self._decided.pop(next(iter(self._decided)), None)
        label = ("✅ 已允许" if decision == "allow" else "⛔ 已拒绝") + (f"（{tool_name}）" if tool_name else "")
        tail = "，继续执行。" if decision == "allow" else "，本轮操作不会执行。"
        if not self.rt_bool("approval_inline_redraw", True):
            # 旧行为：结论文字 + 重发的「已处理」卡片（按钮已失效，再点只回 toast）
            await self.send_text(
                conv_key,
                label + tail,
                keyboard=decided_keyboard(chosen, label),
            )
        # 关闭时什么都不发：按钮已被 visited_label 就地重绘成「✓ 已允许 / ✓ 已拒绝」

    async def _buffer_chatter(self, conv_key: str, sender: str, text: str, *, images: Optional[List[Dict[str, str]]] = None) -> None:
        """Collect group chatter; a judge run decides later whether to join in."""
        entry = self.chatter.get(conv_key)
        if entry is None:
            entry = Chatter()
            self.chatter[conv_key] = entry
        if text.lstrip().startswith(("【闲聊模式】", "【群聊插话判断】")):
            log.warning("dropped prompt-shaped chatter line")
            return
        img_list = list(images or [])
        line = _history_line(
            time.strftime('%H:%M'),
            sender,
            self._humanize_mentions(conv_key, text),
            [""] * len(img_list),
        )
        if not isinstance(getattr(entry, "images", None), list):
            entry.images = []
        while len(entry.images) < len(entry.lines):
            entry.images.append([])
        entry.lines.append(line)
        entry.images.append(img_list)
        if len(entry.lines) > 12:
            entry.lines = entry.lines[-12:]
            entry.images = entry.images[-12:]
        if entry.first_at == 0.0:
            entry.first_at = time.time()
        if entry.timer is None or entry.timer.done():
            entry.timer = asyncio.create_task(self._judge_later(conv_key))

    async def _judge_later(self, conv_key: str) -> None:
        """Fire the judgment when the buffered window tops out, even if quiet."""
        entry = self.chatter.get(conv_key)
        if entry is None:
            return
        deadline = max(0.5, self.rt_float("chatter_max_s", self.config.chatter_max_s) - (time.time() - entry.first_at))
        try:
            await asyncio.sleep(deadline)
        except asyncio.CancelledError:
            return
        await self._maybe_judge(conv_key, force_timer=True)

    async def _prefetch_group_profiles(self) -> None:
        """Warm the group profile cache so cards and the panel have names immediately."""
        known: set = set()
        try:
            saved = json.loads(GROUPS_FILE.read_text(encoding="utf-8")) if GROUPS_FILE.exists() else {}
            if isinstance(saved, dict):
                known.update(key for key in saved if len(key) >= 20)
        except (OSError, ValueError):
            pass
        try:
            members = json.loads(MEMBERS_FILE.read_text(encoding="utf-8"))
            if isinstance(members, dict):
                known.update(key[6:] for key in members if key.startswith("group:"))
        except (OSError, ValueError):
            pass
        for group_openid in list(known)[:10]:
            try:
                await self._group_name(group_openid)
            except Exception as error:  # noqa: BLE001 - cosmetics only
                log.debug("group profile prefetch failed: %s", error)

    async def _info_action(self, action: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Read-only lookups for the model's tools (no owner gate needed)."""
        group = str(payload.get("group") or "")
        if action == "group":
            info: Dict[str, Any] = {}
            try:
                info = await self.api.get_group_info(group_openid=group)
                self._save_group_profile(group, info or {})
            except Exception as error:  # noqa: BLE001 - fall back to the cached profile
                log.info("group info lookup failed: %s", error)
            mute_rule = {}
            try:
                mute_rule = await self.api.get_group_restrict_chat_setting(group_openid=group)
            except Exception as error:  # noqa: BLE001 - optional detail
                log.info("group mute rule lookup failed: %s", error)
            saved = {}
            try:
                all_groups = json.loads(GROUPS_FILE.read_text(encoding="utf-8")) if GROUPS_FILE.exists() else {}
                saved = all_groups.get(group, {}) if isinstance(all_groups, dict) else {}
            except (OSError, ValueError):
                saved = {}
            return {
                "status": "done",
                "ok": bool(info or saved),
                "group": {
                    "openid": group,
                    "name": (info or {}).get("group_name") or saved.get("name") or "",
                    "memo": (info or {}).get("group_finger_memo") or saved.get("memo") or "",
                    "class": (info or {}).get("group_class_text") or saved.get("class") or "",
                    "tags": (info or {}).get("group_tags") or saved.get("tags") or [],
                    "members": (info or {}).get("group_member_num") or saved.get("members") or 0,
                },
                "mute_rule": mute_rule,
                "known_members": len(self.member_index.get(f"group:{group}", {})),
            }
        if action == "muted":
            try:
                state = await self.api.get_group_restrict_chat_setting(group_openid=group)
            except Exception as error:  # noqa: BLE001 - report the platform message
                return {"status": "done", "ok": False, "error": str(error)}
            members = []
            for item in state.get("members") or []:
                openid = str(item.get("member_openid") or "")
                members.append({
                    "name": item.get("username") or self._display_name(f"group:{group}", openid),
                    "openid": openid,
                    "short": short_id(openid).upper(),
                    "expire_at": item.get("mute_expire_at") or "",
                })
            return {"status": "done", "ok": True, "muted": members, "count": len(members)}
        if action == "member":
            member = str(payload.get("member") or "")
            conv = f"group:{group}"
            name = self._display_name(conv, member)
            entry: Dict[str, Any] = {}
            try:
                known = json.loads(MEMBERS_FILE.read_text(encoding="utf-8")) if MEMBERS_FILE.exists() else {}
                entry = ((known or {}).get(conv) or {}).get(short_id(member).upper(), {})
            except (OSError, ValueError):
                entry = {}
            muted = None
            try:
                state = await self.api.get_group_restrict_chat_setting(group_openid=group)
                for item in state.get("members") or []:
                    if str(item.get("member_openid")) == member:
                        muted = item.get("mute_expire_at") or ""
            except Exception:  # noqa: BLE001 - optional
                muted = None
            return {
                "status": "done",
                "ok": True,
                "member": {
                    "name": name,
                    "openid": member,
                    "short": short_id(member).upper(),
                    "avatar": entry.get("avatar") or f"https://q.qlogo.cn/qqapp/{self.config.appid}/{member}/640",
                    "last_seen": entry.get("last_seen") or "",
                    "muted_until": muted,
                },
            }
        if action == "stats":
            metrics = {}
            try:
                metrics = json.loads(METRICS_FILE.read_text(encoding="utf-8")) if METRICS_FILE.exists() else {}
            except (OSError, ValueError):
                metrics = {}
            counters = {key: int(metrics.get(key, 0) or 0) for key in self.METRIC_KEYS}
            return {"status": "done", "ok": True, "counters": counters, "events": (metrics.get("events") or [])[-5:]}
        return {"status": "done", "ok": False, "error": f"unknown info action: {action}"}

    def _save_group_profile(self, group_openid: str, info: Dict[str, Any]) -> None:
        """Keep the last known profile per group so the panel needs no API call."""
        try:
            saved = json.loads(GROUPS_FILE.read_text(encoding="utf-8")) if GROUPS_FILE.exists() else {}
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        saved[group_openid] = {
            "name": str(info.get("group_name") or ""),
            "memo": str(info.get("group_finger_memo") or ""),
            "class": str(info.get("group_class_text") or ""),
            "tags": list(info.get("group_tags") or []),
            "members": int(info.get("group_member_num") or 0),
            "fetched_at": int(time.time()),
        }
        try:
            GROUPS_FILE.parent.mkdir(parents=True, exist_ok=True)
            GROUPS_FILE.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            log.debug("group profile save failed: %s", error)

    async def _group_name(self, group_openid: str) -> str:
        """Group display name, cached for 5 minutes and mirrored to state/groups.json."""
        if not group_openid:
            return ""
        cached = getattr(self, "_group_cache", None)
        if cached is None:
            cached = self._group_cache = {}
        entry = cached.get(group_openid)
        if entry and time.time() - entry[0] < 300:
            return entry[1]
        try:
            info = await self.api.get_group_info(group_openid=group_openid)
            name = str((info or {}).get("group_name") or "")
            cached[group_openid] = (time.time(), name)
            self._save_group_profile(group_openid, info or {})
            return name
        except Exception as error:  # noqa: BLE001 - naming is cosmetic
            log.debug("group info unavailable: %s", error)
            return entry[1] if entry else ""

    def _owner_label(self, conv_key: str, member_openid: str) -> str:
        """Owner tag with the nickname attached when we know it: 主人（𝒟𝒶𝒾𝓈𝓎）."""
        nick = self._display_name(conv_key, member_openid) if member_openid else ""
        if nick and not nick.startswith("群友"):
            return f"主人（{nick}）"
        return "主人"

    def _last_speaker_name(self, conv_key: str, lines: List[str]) -> str:
        """Resolve the newest buffered speaker ('[10:00] 名字: 内容') back to a nickname."""
        for line in reversed(lines or []):
            body = str(line)
            if "]" in body:
                body = body.split("]", 1)[1].strip()
            name = body.split(":", 1)[0].strip()
            if not name:
                continue
            tail = name.upper().replace("群友", "")
            openid = self.member_index.get(conv_key, {}).get(tail, "")
            return self._display_name(conv_key, openid) if openid else name
        return "群友"

    def _interject_hook(self, conv_key: str, lines: List[str]) -> bool:
        """Cheap pre-check: is this batch worth one model call at all?"""
        if not lines:
            return False
        text = chr(10).join(lines)
        if self.addresses_bot(text):
            return True
        if "?" in text or "？" in text:
            return True
        lowered = text.lower()
        for name in ("大肥鱼", "机器人", "dsh", "鱼"):
            if name in lowered:
                return True
        last = getattr(self, "_last_group_at", {}).get(conv_key, 0.0)
        cold = self.rt_float("interject_cold_s", 1200)
        if last and time.time() - last > cold:
            return True
        return False

    def _judge_streaks(self) -> Dict[str, int]:
        streak = getattr(self, "_judge_silent_streak", None)
        if streak is None:
            streak = self._judge_silent_streak = {}
        return streak

    def _judge_forces(self) -> Dict[str, float]:
        forced = getattr(self, "_judge_force_at", None)
        if forced is None:
            forced = self._judge_force_at = {}
        return forced

    def _judge_thresholds(self) -> Dict[str, int]:
        used = getattr(self, "_judge_threshold_used", None)
        if used is None:
            used = self._judge_threshold_used = {}
        return used

    def _judge_threshold(self, conv_key: str) -> int:
        """开口阈值：基础值可配，连续沉默或长时间未开口时临时降一档。"""
        if not self.rt_bool("judge_score_output", True):
            return 0
        base = max(0, min(3, self.rt_int("judge_join_threshold", 2)))
        lowered = base
        streak = self._judge_streaks().get(conv_key, 0)
        if streak >= max(1, self.rt_int("judge_silent_streak", 3)):
            lowered = max(0, base - 1)
        spoke_at = self._last_bot_say_of(conv_key)[1]
        quiet = time.time() - spoke_at if spoke_at else float("inf")
        hourly = max(0, self.rt_int("judge_force_per_hour", 1))
        forced = self._judge_forces()
        if hourly and quiet > 3600 and time.time() - forced.get(conv_key, 0.0) > 3600:
            lowered = min(lowered, max(0, base - 1))
            forced[conv_key] = time.time()
        return lowered

    def _judge_daily(self, conv_key: str) -> Dict[str, int]:
        """Per-group, per-day judge counters (prompt only; dashboard uses global metrics)."""
        today = time.strftime("%Y-%m-%d")
        store = getattr(self, "_judge_daily_store", None)
        if store is None or store.get("day") != today:
            try:
                saved = json.loads(JUDGE_DAILY_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
            store = saved if isinstance(saved, dict) and saved.get("day") == today else {"day": today, "convs": {}}
            store.setdefault("convs", {})
            self._judge_daily_store = store
        return store["convs"].setdefault(conv_key, {"calls": 0, "spoke": 0})

    def _bump_judge_daily(self, conv_key: str, kind: str) -> None:
        cell = self._judge_daily(conv_key)
        cell[kind] = int(cell.get(kind, 0)) + 1
        try:
            JUDGE_DAILY_FILE.write_text(json.dumps(self._judge_daily_store, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        # 按群按分钟明细（仪表盘分群/任意范围用）
        now = time.time()
        bucket = int(now // 60) * 60
        series = getattr(self, "_judge_series", None)
        if series is None:
            series = self._judge_series = {}
        convs = series.setdefault(bucket, {})
        jcell = convs.setdefault(conv_key, {"calls": 0, "spoke": 0})
        jcell[kind] = int(jcell.get(kind, 0)) + 1
        self._archive_judge(now)

    def _archive_judge(self, now: float) -> None:
        """Append finished per-group judge minutes to state/metrics/judge/<day>.jsonl."""
        series = getattr(self, "_judge_series", None)
        if not series:
            return
        written = getattr(self, "_judge_archived", None)
        if written is None:
            written = self._judge_archived = set()
        current = int(now // 60) * 60
        try:
            JUDGE_SERIES_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        for bucket in sorted(series):
            if bucket >= current or bucket in written:
                continue
            day = time.strftime("%Y-%m-%d", time.localtime(bucket))
            try:
                with (JUDGE_SERIES_DIR / f"{day}.jsonl").open("a", encoding="utf-8") as handle:
                    for conv, cell in series[bucket].items():
                        handle.write(json.dumps({"minute": int(bucket), "conv": conv, **cell}, ensure_ascii=False) + chr(10))
            except OSError:
                continue
            written.add(bucket)
        if len(written) > 2000:
            self._judge_archived = set(sorted(written)[-500:])

    def _judge_stats_line(self, conv_key: str) -> str:
        cell = self._judge_daily(conv_key)
        calls = int(cell.get("calls", 0) or 0)
        spoke = int(cell.get("spoke", 0) or 0)
        ratio = (spoke / calls) if calls else 0.0
        target = float(self.rt_float("judge_target_ratio", 0.3))
        return (
            f"今天你在这个群：判断 {calls} 次、开口 {spoke} 次（{ratio:.0%}）。"
            f"目标大概 {target:.0%}；低于它的时候更大胆一点，轻接一句也行。"
        )

    async def _maybe_judge(self, conv_key: str, *, force_timer: bool = False) -> None:
        """Ask the agent whether it wants to say something; it may stay silent."""
        entry = self.chatter.get(conv_key)
        if entry is None or not entry.lines:
            return
        if self._inflight.get(conv_key, 0) > 0 or conv_key in self.queued:
            return
        if self._in_quiet_hours():
            return
        now = time.time()
        if self.rt_bool("interject_hook_only", True) and not self._interject_hook(conv_key, entry.lines):
            # 没有钩子就不花一次模型调用；消息继续攒在缓冲里，等下一个钩子一起判
            entry.last_judge_at = now
            self._bump("hook_skips")
            log.info("chatter skipped (no hook) in %s", conv_key)
            return
        if now - entry.last_judge_at < self.rt_float("chatter_cooldown_s", self.config.chatter_cooldown_s):
            return
        if not force_timer and len(entry.lines) < self.rt_int("chatter_batch", self.config.chatter_batch):
            return
        lines = list(entry.lines)
        image_batches = list(getattr(entry, "images", []) or [])
        chatter_images: List[Dict[str, str]] = []
        for batch in image_batches:
            if isinstance(batch, list):
                chatter_images.extend(batch)
        chatter_images = chatter_images[:4]
        rendered = _number_image_lines(lines, limit=len(chatter_images))

        # Someone naming the bot inside plain chatter must get a real answer:
        # the judge prompt offers [NO_REPLY], and a called bot must not take it.
        if any(self.addresses_bot(line) for line in rendered):
            self.chatter.pop(conv_key, None)
            history_lines = [_strip_stamp(line) for line in rendered]
            joined = chr(10).join(history_lines)
            log.info("chatter named the bot; answering instead of judging (%d line(s))", len(lines))
            await self._submit(
                conv_key,
                joined,
                self._last_speaker_name(conv_key, lines),
                False,
                chatter_images or None,
                chat=False,
                history_lines=history_lines,
            )
            return

        entry.lines.clear()
        entry.images = []
        entry.first_at = 0.0
        entry.last_judge_at = now
        spoke_text, spoke_at = self._last_bot_say_of(conv_key)
        since = time.time() - spoke_at if spoke_text else float("inf")
        if spoke_text and since < self.rt_float("bot_say_memory_s", self.config.bot_say_memory_s):
            situation = (
                f"你在群里最近说过（{max(0, int(since))} 秒前）：\u201c{spoke_text[:160]}\u201d"
                f"（可参考的记录：最近 {int(self._pool_ttl() // 60)} 分钟 / 最近 {self._pool_limit()} 条）"
            )
        elif spoke_text:
            situation = (
                f"你在这群里已经安静了 {int(since // 60)} 分钟，最近没说话"
                f"（更早之前说过：\u201c{spoke_text[:80]}\u201d，只作背景，别重复它）。"
            )
        else:
            situation = (
                f"在最近 {int(self._pool_ttl() // 60)} 分钟 / 最近 {self._pool_limit()} 条消息的记录里，"
                "没看到你在群里说过话（不代表你从没说过，只是这些记录里没有）。"
            )
        parsed = [_split_history_line(line) for line in rendered]
        speakers = [name for name, _body in parsed if name]
        last_speaker = speakers[-1] if speakers else "群友"
        last_text = parsed[-1][1] if parsed else ""
        called = self.addresses_bot(last_text)
        speakers = []
        for name, _body in parsed:
            if name and name not in speakers:
                speakers.append(name)
        recent = "、".join(speakers[:6]) or last_speaker
        if called:
            audience = f"最后一句来自 {last_speaker}，里面叫了你的名字（别名：{self._alias_list()}），是在跟你说话。"
        else:
            audience = (
                f"最近 {len(lines)} 条里发言的人：{recent}。最后一句来自 {last_speaker}。"
                "（谁在跟谁说话、是不是在问你，你自己按上下文判断，不要只看最后两条。）"
            )

        if self.rt_bool("judge_score_output", True):
            format_rules = [
                "输出格式：",
                "第一行只能是下面四行之一，原样复制（结尾是两个 ]，不要加括号）：",
                "[[join:0]]",
                "[[join:1]]",
                "[[join:2]]",
                "[[join:3]]",
                "（含义：3=必须接，2=想接，1=可接可不接，0=不说）",
                "第二行起写你想说的话；不想说时整条只留 [[join:0]]。",
            ]
        else:
            format_rules = ["不想说话时整条只回 [NO_REPLY]，其余情况直接写你想说的话。"]
        self._judge_thresholds()[conv_key] = self._judge_threshold(conv_key)

        roster = self._roster_line(conv_key)
        prompt = chr(10).join(
            [
                "【群聊插话判断】",
                situation,
                audience,
                *([roster] if roster else []),
                "",
                "这之后群里在聊：",
                *rendered,
                "",
                self._judge_stats_line(conv_key),
                "",
                "像群里的一员那样：默认接一句（1~2 句口语），别总结、别复述、别客套、别写成报告。",
                "只有这三种情况才沉默：",
                "① 明显是两个人一对一搭话，既没提到你也没什么可加；",
                "② 你 2 分钟内刚说过同类的话；",
                "③ 这条只是表情/图片/链接/单字，没有可回应的内容。",
                "其余情况（抛观点、吐槽、聊到你熟的东西、问问题、接梗）都可以接一句；",
                "话题不熟也可以轻接一句（提问、帮腔、吐槽），不必等到“感兴趣”才开口。",
                "",
                *format_rules,
            ]
        )
        self._bump("judge_calls")
        self._bump_judge_daily(conv_key, "calls")
        self._timeline("judge", f"{len(lines)} 行")
        log.info("judging %d line(s) of chatter in %s", len(lines), conv_key)
        await self._submit(conv_key, prompt, "群友", False, chatter_images or None, chat=True)

    def _pool_rows(self, conv_key: str, limit: int = 12) -> List[Tuple[str, str, str]]:
        cutoff = time.time() - self._pool_ttl()
        items = [
            item
            for item in self.pool.values()
            if item.conv_key == conv_key and item.at >= cutoff
        ]
        items.sort(key=lambda item: item.at)
        rows: List[Tuple[str, str, str]] = []
        for item in items[-limit:]:
            body = str(item.text)
            # 双保险：无论污染从哪条路径进来，提示词形状的文本都不许出现在聊天记录里
            if "【闲聊模式】" in body or "【群聊插话判断】" in body:
                continue
            if item.outbound:
                who = "你（机器人）"
            else:
                # 池里存的是短号，提示词里换成昵称（群友不知道自己的短号）
                tail = str(item.author or "").upper()
                openid = self.member_index.get(conv_key, {}).get(tail, "")
                who = self._display_name(conv_key, openid) if openid else item.author
            rows.append((time.strftime('%H:%M', time.localtime(item.at)), str(who), body))
        return rows

    def _pool_transcript(self, conv_key: str, limit: int = 12) -> str:
        """Recent messages of this conversation, verbatim, oldest first, images numbered."""
        lines = [_history_row(ts, who, body) for ts, who, body in self._pool_rows(conv_key, limit)]
        return chr(10).join(_number_image_lines(lines))

    def _pool_history_lines(self, conv_key: str, limit: int = 12) -> List[str]:
        """Pool transcript rows without timestamps, numbered, for plugin history."""
        lines = [_history_row(ts, who, body) for ts, who, body in self._pool_rows(conv_key, limit)]
        return [_strip_stamp(line) for line in _number_image_lines(lines)]

    async def _plan_b(self, conv_key: str, message: Any, member_openid: str) -> None:
        """Plan B: an independent judge decides, then the main model gets the verbatim pool."""
        # 只有"未被点名"的闲聊才会走到这里（被 @ 的走 _handle_group_at），
        # 所以静默时段在这里拦，@ 与私聊不受影响。
        if self._in_quiet_hours():
            log.info("plan B skipped: quiet hours (%s)", self.rt_str("quiet_hours", ""))
            return
        transcript = self._pool_transcript(conv_key)
        if transcript.strip() == "":
            fallback_line = _history_line(
                time.strftime('%H:%M'),
                self._display_name(conv_key, member_openid),
                clean_content(getattr(message, "content", "")),
                [""] * _image_attachment_count(message),
            )
            transcript = chr(10).join(_number_image_lines([fallback_line]))
        try:
            verdict = await self.bridge.judge(
                conv_key,
                transcript,
                threshold=self._judge_threshold(conv_key),
                hint=self._judge_stats_line(conv_key),
            )
        except BridgeError as error:
            log.warning("plan B judge unavailable (%s); fallback to plain chatter", error)
            fb_images: List[Dict[str, str]] = []
            if getattr(message, "attachments", None):
                fb_images, _ = await self._collect_images(message.attachments)
            await self._buffer_chatter(
                conv_key,
                self._display_name(conv_key, member_openid),
                clean_content(getattr(message, "content", "")),
                images=fb_images,
            )
            await self._maybe_judge(conv_key)
            return
        need_reply = bool(verdict.get("needReply"))
        score = verdict.get("score")
        self._bump("judge_calls")
        self._bump_judge_daily(conv_key, "calls")
        if isinstance(score, int) and 0 <= score <= 3:
            self._bump("judge_score%d" % score)
        self._bump("judge_spoke" if need_reply else "judge_silent")
        if need_reply:
            self._bump_judge_daily(conv_key, "spoke")
        self._judge_streaks()[conv_key] = 0 if need_reply else self._judge_streaks().get(conv_key, 0) + 1
        note = str(verdict.get("note") or "").strip()
        if not need_reply:
            log.info("plan B: judge stayed silent%s", f" ({note[:60]})" if note else "")
            history_lines = self._pool_history_lines(conv_key)
            extra = {"history_lines": history_lines} if history_lines else {}
            try:
                await self.bridge.inbound(conv_key=conv_key, text=transcript, context_only=True, **extra)
            except BridgeError as error:
                log.debug("plan B context push failed: %s", error)
            return
        log.info("plan B: judge wants a reply%s", f" ({note[:60]})" if note else "")
        prompt = "【群里最近的原文】" + chr(10) + transcript
        if note:
            prompt += chr(10) + chr(10) + "【判断参考】" + note
        current_line = _history_line(
            time.strftime('%H:%M'),
            self._display_name(conv_key, member_openid),
            clean_content(getattr(message, "content", "")),
            [""] * _image_attachment_count(message),
        )
        history_lines = [_strip_stamp(_number_image_lines([current_line])[0])]
        await self._queue_message(
            conv_key,
            prompt,
            self._display_name(conv_key, member_openid),
            False,
            [],
            chat=False,
            history_lines=history_lines,
        )

    def _warm_group_profile(self, group_openid: str) -> None:
        """群资料卡片读 state/groups.json；冷缓存时后台拉一次，别阻塞消息处理。"""
        if not group_openid:
            return
        cache = getattr(self, "_group_cache", None)
        if cache and group_openid in cache:
            return
        try:
            asyncio.create_task(self._group_name(group_openid))
        except Exception as error:  # noqa: BLE001 - 名字只是展示用
            log.debug("group profile warm failed: %s", error)
    async def _handle_group_at(self, message: GroupMessage, *, chat: bool = False) -> None:
        self._remember_id(message.id)
        self._warm_group_profile(message.group_openid or "")
        log.info(
            "group @ from %s: %r",
            short_id(((message.author.member_openid if message.author else "") or "")),
            clean_content(message.content)[:120],
        )
        if not self.config.groups_enabled or not self.rt_bool("group_enabled", True) or not self.rt_bool("enabled", True):
            return
        group_openid = message.group_openid or ""
        conv_key = f"group:{group_openid}"
        member_openid = ""
        if message.author is not None:
            member_openid = message.author.member_openid or message.author.user_openid or ""
        text = clean_content(message.content)
        self._bump("group_at")
        if member_openid:
            self._remember_member(conv_key, member_openid, _author_nick(message))
        # 先补名字，再去掉开头那次「@我」——闲聊转录里保留全部 @，这里只处理点名的这条
        text = self._strip_self_mention(conv_key, self._humanize_mentions(conv_key, text))
        if getattr(message, "attachments", None):
            self._bump("group_images")
        self._pool_incoming(message, "group", group_openid, conv_key, short_id(member_openid))
        if member_openid:
            self.member_index.setdefault(conv_key, {})[short_id(member_openid).upper()] = member_openid
        is_owner = self._is_owner_group(group_openid, member_openid)
        self._note_owner_activity(conv_key, is_owner)
        if not hasattr(self, "_last_group_at"):
            self._last_group_at = {}
        self._last_group_at[conv_key] = time.time()
        if not is_owner and member_openid:
            is_owner = await self._bind_group_owner_by_role(group_openid, member_openid)
        lowered = text.lower()

        if text in BIND_COMMANDS:
            if not is_owner:
                await self.send_text(conv_key, "只有机器人主人才能绑定群主。")
                return
            self.state.group_owners[group_openid] = member_openid
            self.state.save()
            log.info("group owner bound: %s -> %s", group_openid, short_id(member_openid))
            await self.send_text(conv_key, "已把当前群里的你绑定为主人。")
            return
        if lowered in RESET_COMMANDS:
            if not is_owner:
                await self.send_text(conv_key, "这条指令只有主人能用。")
                return
            try:
                await self.bridge.reset(conv_key)
            except BridgeError as error:
                await self.send_text(conv_key, f"重置失败：{error}")
                return
            await self.send_text(conv_key, "已开新会话，上下文清空。")
            return
        if lowered in HELP_COMMANDS:
            await self.send_text(conv_key, self.help_text())
            return
        if lowered in ("/分组", "/workspace", "/ws"):
            if not is_owner:
                await self.send_text(conv_key, "这条指令只有主人能用。")
                return
            try:
                result = await self.bridge.rebind(conv_key, self.rt_bool("auto_group", True), self.rt_str("auto_group_root", ""))
            except BridgeError as error:
                await self.send_text(conv_key, "创建分组失败：" + str(error))
                return
            if result.get("ok") and result.get("moved"):
                sandbox = result.get("sandbox")
                granted = ""
                if isinstance(sandbox, dict) and str(sandbox.get("granted") or "") == "failed":
                    granted = chr(10) + "⚠ 沙箱预授权失败：" + str(sandbox.get("reason") or "未知原因")
                await self.send_text(conv_key, "已迁移到工作区（上下文保留）：" + str(result.get("cwd")) + granted)
            elif result.get("ok"):
                reason = str(result.get("fallbackReason") or "")
                await self.send_text(conv_key, "已切到独立工作区：" + str(result.get("cwd")) + chr(10) + "方式：新建会话（上下文不继承）" + (("，原因：" + reason) if reason else ""))
            else:
                await self.send_text(conv_key, "创建分组失败：" + str(result.get("error")))
            return
        if lowered in ("/指令", "/commands"):
            try:
                result = await self.bridge.commands(conv_key)
            except BridgeError as error:
                await self.send_text(conv_key, "查询指令失败：" + str(error))
                return
            if not result.get("ok"):
                await self.send_text(conv_key, str(result.get("error") or "不可用"))
                return
            items = result.get("commands") or []
            lines = ["DSH 指令（实时，" + str(len(items)) + " 条）："]
            for item in items[:40]:
                desc = str(item.get("description") or "")
                lines.append("- /" + str(item.get("name")) + ((" — " + desc) if desc else ""))
            if len(items) > 40:
                lines.append("… 还有 " + str(len(items) - 40) + " 条")
            lines.append("")
            lines.append("直接用 /<名字> 就能执行（转给 DSH 官方命令通道）")
            await self.send_text(conv_key, chr(10).join(lines))
            return
        if lowered.startswith("/") and lowered not in ("/pr", "/分组"):
            try:
                result = await self.bridge.run_command(conv_key, text.strip())
            except Exception:  # noqa: BLE001 - unknown command must fall through, never crash
                result = {}
            if result.get("ok") and result.get("handled"):
                return
        if lowered == "/pr" or lowered.startswith("/pr "):
            if not is_owner:
                await self.send_text(conv_key, "这条指令只有主人能用。")
                return
            preset = text[3:].strip()
            try:
                result = await self.bridge.permission(conv_key, preset or None)
            except BridgeError as error:
                await self.send_text(conv_key, "权限查询失败：" + str(error))
                return
            names = result.get("names") or []
            if preset:
                if result.get("ok"):
                    await self.send_text(conv_key, "已切换权限：" + preset + "（以 DSH 的提示为准）")
                else:
                    await self.send_text(conv_key, "切换失败：" + str(result.get("error")) + "；可用：" + ", ".join(names))
                return
            if not names:
                await self.send_text(conv_key, str(result.get("note") or result.get("error") or "权限预设不可用"))
                return
            current = str(result.get("current") or "")
            lines = ["当前权限：" + (current or "未知（会话未加载）")]
            lines.append("")
            lines.append("可选预设（实时，来自 DSH）：")
            for name in names:
                lines.append("- " + name + ("（默认）" if name == result.get("current") else ""))
            lines.append("")
            lines.append("切换：/pr <名字>（转发官方 /permission，不扩大权限）")
            await self.send_text(conv_key, chr(10).join(lines))
            return
        if await self.handle_extra_command(conv_key, text, lowered, is_owner=is_owner):
            return

        images, skipped = await self._collect_images(message.attachments)
        if skipped and not images:
            text = (text + "\n（对方发来图片，但我这边解不开：只支持 png/jpg/webp/gif，可能是 HEIF 或下载失败）").strip()
        if not text and not images:
            await self.send_text(conv_key, "在的，@我并说出你的问题就行。")
            return

        self.chime[conv_key] = {"count": 0.0, "last": time.time()}
        quote = self._quote_of(message)
        if quote is not None:
            self._bump("quotes")
            quoted_images = await self._quote_images(quote)
            if quoted_images:
                owner_label = self._quote_owner_label(conv_key, quote)
                for quoted in quoted_images:
                    quoted["owner"] = owner_label
                images = (list(images) + quoted_images)[:4]
        await self._queue_message(
            conv_key,
            text,
            self._owner_label(conv_key, member_openid) if is_owner else self._display_name(conv_key, member_openid),
            is_owner,
            images,
            chat=chat,
            quote=quote,
        )

    async def on_group_at_message_create(self, message: GroupMessage) -> None:
        # QQ 网关会重投同一个事件：@ 专用入口也要按消息 ID 去重
        if message.id and message.id in self._seen_ids:
            log.info("duplicate group @ event ignored: %s", message.id)
            return
        try:
            await self._handle_group_at(message)
        except Exception as error:  # noqa: BLE001 - one bad message must not kill dispatch
            log.exception("group @ handler failed: %s", error)

    async def on_group_message_create(self, message: GroupMessage) -> None:
        """Full mode: @ commands work, plain chatter goes through the judge."""
        try:
            if (
                not self.config.group_full_mode
                or not self.config.groups_enabled
                or not self.rt_bool("group_enabled", True)
                or not self.rt_bool("enabled", True)
            ):
                return
            group_openid = message.group_openid or ""
            if not group_openid:
                return
            conv_key = f"group:{group_openid}"
            self._bump("group_msgs")
            self._warm_group_profile(group_openid)
            member_openid = ""
            if message.author is not None:
                member_openid = message.author.member_openid or message.author.user_openid or ""
            text = clean_content(message.content)
            if message.id and message.id in self._seen_ids:
                return
            self._remember_id(message.id)
            self._pool_incoming(message, "group", group_openid, conv_key, short_id(member_openid))
            if member_openid:
                self._remember_member(conv_key, member_openid, _author_nick(message))
            log.info(
                "group message from %s: %r (keys=%s, mentions=%d)",
                short_id(member_openid),
                text[:80],
                ",".join(sorted((message.raw or {}).keys()))[:160],
                len(getattr(message, "mentions", None) or []),
            )
            mentioned = await self._mentions_bot(message)
            named = self.addresses_bot(text)
            commanded = text.startswith("/")
            at_only = self.rt_bool("group_at_only", False)
            # 新键没配过（None）时按旧配置迁移：老的「仅@」同时管消息和指令，语义不变。
            cmd_only = effective_cmd_only(self.rt, at_only)
            decision = group_filter_decision(mentioned, named, commanded, at_only, cmd_only)
            if decision == "drop":
                log.info(
                    "group message dropped (at_only=%s cmd_only=%s mention=%s name=%s cmd=%s)",
                    at_only, cmd_only, mentioned, named, commanded,
                )
                return
            if decision in ("command", "addressed"):
                self._addressed_at[conv_key] = time.time()
                stale = self.chatter.pop(conv_key, None)
                if stale is not None and stale.timer is not None:
                    stale.timer.cancel()
                log.info("treat as addressed (mention=%s name=%s cmd=%s)", mentioned, named, commanded)
                await self._handle_group_at(message, chat=False)
                return
            if self.rt_str("group_mode", "A").strip().upper() == "B":
                await self._plan_b(conv_key, message, member_openid)
                return

            images, _skipped = await self._collect_images(message.attachments) if message.attachments else ([], 0)
            if text or images:
                await self._buffer_chatter(conv_key, self._display_name(conv_key, member_openid), text, images=images)
                await self._maybe_judge(conv_key)
        except Exception as error:  # noqa: BLE001
            self._bump("errors")
            log.exception("group handler failed: %s", error)

    async def on_c2c_message_create(self, message: C2CMessage) -> None:
        try:
            await self._handle_c2c(message)
        except Exception as error:  # noqa: BLE001
            log.exception("c2c handler failed: %s", error)

    async def _handle_c2c(self, message: C2CMessage) -> None:
        # QQ 网关会在 ack 慢或重连时重投同一个事件；私聊必须先去重，否则一轮对话会被跑两次、回两条
        if message.id and message.id in self._seen_ids:
            log.info("duplicate c2c event ignored: %s", message.id)
            return
        self._remember_id(message.id)
        log.info(
            "c2c from %s: %r",
            short_id(((message.author.user_openid if message.author else "") or "")),
            clean_content(message.content)[:120],
        )
        if not self.rt_bool("enabled", True) or not self.rt_bool("c2c_enabled", True):
            return
        self._bump("c2c_msgs")
        user_openid = message.author.user_openid if message.author is not None else ""
        if not user_openid:
            return
        conv_key = f"c2c:{user_openid}"
        self._register(conv_key, "c2c", user_openid, message.id)

        if not self.owner_openid:
            self.owner_openid = user_openid
            self.state.owner_openid = user_openid
            self.state.save()
            log.info("owner claimed by first private message: %s", short_id(user_openid))
        is_owner = user_openid == self.owner_openid

        text = clean_content(message.content)
        self._pool_incoming(message, "c2c", user_openid, conv_key, f"用户{short_id(user_openid)}")
        # 提问待答时，这个会话里发来的文本就是「其他」自定义答案，不再走普通对话
        pending_qid = next((qid for qid, conv in self._pending_questions.items() if conv == conv_key), None)
        if pending_qid is not None and text.strip():
            try:
                result = await self.bridge.answer_question_custom(pending_qid, text)
                if result.get("ok"):
                    self._pending_questions.pop(pending_qid, None)
                    self._bump("questions_answered")
                    await self.send_text(conv_key, "已作为「其他」提交：" + text)
                    log.info("question %s answered with custom text", short_id(pending_qid))
                    return
                self._pending_questions.pop(pending_qid, None)  # 已失效，清掉后走普通流程
            except Exception as error:  # noqa: BLE001
                log.warning("custom answer delivery failed: %s", error)
                self._pending_questions.pop(pending_qid, None)
        lowered = text.lower()
        decision, approval_id = parse_decision(text)
        if decision is not None:
            if not is_owner:
                await self.send_text(conv_key, "只有主人可以审批。")
                return
            await self._resolve_approval(conv_key, decision, approval_id)
            return
        if lowered in RESET_COMMANDS:
            try:
                await self.bridge.reset(conv_key)
            except BridgeError as error:
                await self.send_text(conv_key, f"重置失败：{error}")
                return
            await self.send_text(conv_key, "已开新会话，上下文清空。")
            return
        if lowered in HELP_COMMANDS:
            await self.send_text(conv_key, self.help_text())
            return
        if lowered in ("/分组", "/workspace", "/ws"):
            try:
                result = await self.bridge.rebind(conv_key, self.rt_bool("auto_group", True), self.rt_str("auto_group_root", ""))
            except BridgeError as error:
                await self.send_text(conv_key, "创建分组失败：" + str(error))
                return
            if result.get("ok") and result.get("moved"):
                sandbox = result.get("sandbox")
                granted = ""
                if isinstance(sandbox, dict) and str(sandbox.get("granted") or "") == "failed":
                    granted = chr(10) + "⚠ 沙箱预授权失败：" + str(sandbox.get("reason") or "未知原因")
                await self.send_text(conv_key, "已迁移到工作区（上下文保留）：" + str(result.get("cwd")) + granted)
            elif result.get("ok"):
                reason = str(result.get("fallbackReason") or "")
                await self.send_text(conv_key, "已切到独立工作区：" + str(result.get("cwd")) + chr(10) + "方式：新建会话（上下文不继承）" + (("，原因：" + reason) if reason else ""))
            else:
                await self.send_text(conv_key, "创建分组失败：" + str(result.get("error")))
            return
        if lowered in ("/指令", "/commands"):
            try:
                result = await self.bridge.commands(conv_key)
            except BridgeError as error:
                await self.send_text(conv_key, "查询指令失败：" + str(error))
                return
            if not result.get("ok"):
                await self.send_text(conv_key, str(result.get("error") or "不可用"))
                return
            items = result.get("commands") or []
            lines = ["DSH 指令（实时，" + str(len(items)) + " 条）："]
            for item in items[:40]:
                desc = str(item.get("description") or "")
                lines.append("- /" + str(item.get("name")) + ((" — " + desc) if desc else ""))
            if len(items) > 40:
                lines.append("… 还有 " + str(len(items) - 40) + " 条")
            lines.append("")
            lines.append("直接用 /<名字> 就能执行（转给 DSH 官方命令通道）")
            await self.send_text(conv_key, chr(10).join(lines))
            return
        if lowered.startswith("/") and lowered not in ("/pr", "/分组"):
            try:
                result = await self.bridge.run_command(conv_key, text.strip())
            except Exception:  # noqa: BLE001 - unknown command must fall through, never crash
                result = {}
            if result.get("ok") and result.get("handled"):
                return
        if lowered == "/pr" or lowered.startswith("/pr "):
            preset = text[3:].strip()
            try:
                result = await self.bridge.permission(conv_key, preset or None)
            except BridgeError as error:
                await self.send_text(conv_key, "权限查询失败：" + str(error))
                return
            names = result.get("names") or []
            if preset:
                if result.get("ok"):
                    await self.send_text(conv_key, "已切换权限：" + preset + "（以 DSH 的提示为准）")
                else:
                    await self.send_text(conv_key, "切换失败：" + str(result.get("error")) + "；可用：" + ", ".join(names))
                return
            if not names:
                await self.send_text(conv_key, str(result.get("note") or result.get("error") or "权限预设不可用"))
                return
            current = str(result.get("current") or "")
            lines = ["当前权限：" + (current or "未知（会话未加载）")]
            lines.append("")
            lines.append("可选预设（实时，来自 DSH）：")
            for name in names:
                lines.append("- " + name + ("（默认）" if name == result.get("current") else ""))
            lines.append("")
            lines.append("切换：/pr <名字>（转发官方 /permission，不扩大权限）")
            await self.send_text(conv_key, chr(10).join(lines))
            return
        if await self.handle_extra_command(conv_key, text, lowered, is_owner=is_owner):
            return

        images, skipped = await self._collect_images(message.attachments)
        if skipped and not images:
            text = (text + "\n（对方发来图片，但我这边解不开：只支持 png/jpg/webp/gif，可能是 HEIF 或下载失败）").strip()
        if not text and not images:
            await self.send_text(conv_key, "说点什么，我转给 DSH。")
            return

        quote = self._quote_of(message)
        if quote is not None:
            self._bump("quotes")
            quoted_images = await self._quote_images(quote)
            if quoted_images:
                owner_label = self._quote_owner_label(conv_key, quote)
                for quoted in quoted_images:
                    quoted["owner"] = owner_label
                images = (list(images) + quoted_images)[:4]
        await self._queue_message(
            conv_key,
            text,
            self._owner_label(conv_key, user_openid) if is_owner else f"用户{short_id(user_openid)}",
            is_owner,
            images,
            quote=quote,
        )

    async def on_interaction_create(self, interaction: Interaction) -> None:
        """Handle 允许 / 拒绝 button clicks (only the owner may decide)."""
        data = interaction.data or {}
        resolved = data.get("resolved") or {}
        button_data = resolved.get("button_data") or data.get("button_data") or ""
        clicker = (interaction.user_openid or interaction.group_member_openid or "").strip()
        owner = (self.owner_openid or "").strip()
        # 提问按钮先于主人校验处理：群成员也能点选项，且它的 data 不是「允许/拒绝 <id>」
        picked = str(button_data).strip().split()
        if len(picked) == 3 and picked[0] == "选择":
            question_id, raw_index = picked[1], picked[2]
            conv_for_answer = f"c2c:{clicker}" if clicker else self._owner_conv()
            await self._interaction_result(interaction, 0)
            try:
                self._bump("questions_answered")
                await self.bridge.answer_question(question_id, int(raw_index))
                self._pending_questions.pop(question_id, None)
                log.info("question %s answered with option %s", short_id(question_id), raw_index)
            except Exception as error:  # noqa: BLE001 - the question may have expired
                log.warning("answer delivery failed: %s", error)
                await self.send_text(conv_for_answer, "这个提问已经失效了（或插件还没重启加载 /answer）。")
            return
        if not clicker or (owner and clicker.upper() != owner.upper()):
            # 审批/踢人必须能识别点击者且是主人本人；clicker 为空不再放行
            log.warning(
                "approval click rejected: clicker=%s owner=%s",
                short_id(clicker),
                short_id(owner),
            )
            await self._interaction_result(interaction, 4)
            return
        # 踢人二次确认：data 形如「踢人确认 <id> yes」/「踢人确认 <id> no」
        kick_hit = parse_kick_confirm(str(button_data))
        if kick_hit is not None:
            await self._resolve_kick_confirm(interaction, *kick_hit)
            return
        decision, approval_id = parse_decision(str(button_data))
        if decision is None:
            await self._interaction_result(interaction, 1)
            return
        if approval_id and approval_id in self._decided:
            log.info("approval %s already decided (%s); ignoring repeat click", short_id(approval_id), self._decided[approval_id])
            await self._interaction_result(interaction, 1)
            return
        conv_key = f"c2c:{clicker}" if clicker else self._owner_conv()
        # 先回执再干活：QQ 的交互回调有硬超时，超时后客户端会把按钮 data 当文本消息发出来
        # （表现就是群里多出一条「允许 <uuid>」）。
        await self._interaction_result(interaction, 0)
        self._spawn_approval(conv_key, decision, approval_id)

    async def _interaction_result(self, interaction: Interaction, code: int) -> None:
        try:
            await self.api.on_interaction_result(interaction_id=interaction.id, code=code)
        except Exception as error:  # noqa: BLE001 - best effort acknowledgement
            log.warning("interaction result failed: %s", error)

    async def on_group_add_robot(self, event: Any) -> None:
        group_openid = getattr(event, "group_openid", "") or ""
        log.info("bot added to group %s", short_id(group_openid))
        self.group_state.pop(group_openid, None)

    async def on_group_del_robot(self, event: Any) -> None:
        group_openid = getattr(event, "group_openid", "") or ""
        log.info("bot removed from group %s", short_id(group_openid))
        self.group_state.pop(group_openid, None)
        self.targets.pop(f"group:{group_openid}", None)

    async def on_group_msg_receive(self, event: Any) -> None:
        group_openid = getattr(event, "group_openid", "") or ""
        log.info("group %s enabled proactive messages", short_id(group_openid))
        self.group_state.pop(group_openid, None)

    async def on_group_msg_reject(self, event: Any) -> None:
        group_openid = getattr(event, "group_openid", "") or ""
        log.warning("group %s disabled proactive messages", short_id(group_openid))
        self.group_state.pop(group_openid, None)

    def help_text(self) -> str:
        """按命令表生成，面板 / 键盘 / 帮助三处不会再各说一套。"""
        lines = [f"我是 {self.config.botname}：DeepSeek Harness 的 QQ 入口。"]
        for name, _aliases, desc, owner_only in COMMAND_SPECS:
            lines.append(f"· /{name} {desc}" + ("（主人）" if owner_only else ""))
        lines += [
            "——",
            "连续发几条会合并成一条再处理；发图我能看图。",
            "群里 @ 我才干活，其它时候像群友一样听着、偶尔插一句。",
            "需要授权时审批发到主人单聊：点按钮或回「允许」/「拒绝」。",
        ]
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# process control: run / supervise (auto-restart + panel) / stop
# --------------------------------------------------------------------------- #
STATE_DIR = Path(os.environ.get("DSH_QQBOT_STATE_DIR") or (ROOT / "state"))
LOG_DIR = ROOT / "logs"
MEMBERS_FILE = STATE_DIR / "members.json"
STREAMS_FILE = STATE_DIR / "streams.json"
METRICS_FILE = STATE_DIR / "metrics.json"
METRICS_DIR = STATE_DIR / "metrics"
# 提示词专用的"按群按天"判断计数，独立于 metrics.json，仪表盘不受影响
JUDGE_DAILY_FILE = STATE_DIR / "judge_daily.json"
# 按群按分钟的判断明细，供仪表盘任意时间范围/分群查看；独立子目录，不影响全局 history
JUDGE_SERIES_DIR = METRICS_DIR / "judge"
GROUPS_FILE = STATE_DIR / "groups.json"
STOP_FLAG = STATE_DIR / "stop.flag"
SUPERVISOR_PID = STATE_DIR / "supervisor.pid"
CHILD_PID = STATE_DIR / "child.pid"
# 单实例互斥端口：bot 子进程 / supervisor 各占一个回环端口（不对外、不进设置页）
BOT_SINGLETON_PORT = 39063
SUPERVISOR_SINGLETON_PORT = 39064
CURSOR_FILE = ROOT / "state" / "cursor.txt"
RESTART_DELAYS = (2, 5, 15, 30)


def _write_pid(path: Path, pid: int) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(str(pid), encoding="utf-8")


def _read_pid(path: Path) -> Optional[int]:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _alive(pid: int) -> bool:
    """Whether the process is still running. A zombie (exited but handle not
    reaped yet) counts as dead: OpenProcess alone would say it exists."""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except OSError:
        return False



def _python_is_venv_stub(exe: str) -> bool:
    """Windows venv 的 Scripts/python(w).exe 是启动器存根（还会再起一个真实解释器）。"""
    if os.name != "nt":
        return False
    try:
        root = Path(exe).resolve().parent.parent
    except OSError:
        return False
    return (root / "pyvenv.cfg").exists()


def _launcher_child_pid(launcher_pid: int, exe: Optional[str] = None, timeout_s: float = 3.0) -> int:
    """Popen 返回的 pid 若是「启动器存根」，返回它拉起的那个真实子进程 pid。"""
    # Windows 的 venv 把 Scripts/python(w).exe 做成一个启动器：它再起一个真正的
    # 解释器（命令行相同，父进程是存根）。supervisor 用 sys.executable 启动 --run
    # 时，Popen().pid 就是存根的 pid；如果把它写进 child.pid，真正的 child 启动时
    # 读到「父存根还活着」→ 误判已有实例 → already running → exiting 循环。
    # 实测（2026-12-19）在 venv 上每次都这样。这里取存根唯一的子进程作为真实 pid。
    if os.name != "nt" or launcher_pid <= 0:
        return 0
    if not _python_is_venv_stub(exe or sys.executable):
        return 0
    deadline = time.time() + timeout_s
    while True:
        probe = 'Get-CimInstance Win32_Process -Filter "ParentProcessId=' + str(launcher_pid) + '" | ForEach-Object { $_.ProcessId }'
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", probe],
                capture_output=True, text=True, creationflags=_NO_WINDOW, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return 0
        children: List[int] = []
        for line in (result.stdout or "").splitlines():
            text = line.strip()
            if text.isdigit():
                children.append(int(text))
        if len(children) == 1:
            return children[0]
        if len(children) > 1 or time.time() >= deadline:
            return 0
        time.sleep(0.2)


def _is_foreign_instance(existing: Optional[int], self_pid: Optional[int] = None, parent_pid: Optional[int] = None) -> bool:
    """child.pid 里的 pid 是不是「别的」还在跑的 bot（不是自己、也不是自己的父进程）。"""
    # 启动器存根场景下 child.pid 可能正好是本进程的父进程（存根），那不是另一个实例。
    me = os.getpid() if self_pid is None else self_pid
    parent = os.getppid() if parent_pid is None else parent_pid
    if not existing or existing == me or existing == parent:
        return False
    return _alive(existing)


def _kill_tree(pid: int) -> bool:
    """Terminate one process and its children (Windows taskkill, else SIGKILL).

    Returns True when the process is gone afterwards. A kill can fail with access
    denied (process started with higher privileges); callers must NOT drop their
    bookkeeping (pid files) when that happens - that is how the orphan became
    untraceable once.
    """
    if pid <= 0:
        return True
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                creationflags=_NO_WINDOW,
            )
        else:
            os.kill(pid, signal.SIGKILL)
    except OSError as error:
        log.warning("could not stop pid %s: %s", pid, error)
    gone = not _alive(pid)
    if not gone:
        log.warning("pid %s is still alive after kill (access denied?)", pid)
    return gone




# 端口互斥单实例：pid 文件在权限不足（tasklist 看不到别人的进程）时会误判"已经死了"，
# 于是又拉起一个，两个进程同时连 AppID，一条消息回两遍。绑一个回环端口最可靠。
_SINGLETON_SOCKET = None



def _stray_bot_processes(bot_dir: Path) -> List[int]:
    """列出「同一个 bot 目录里跑着、但不是我自己」的 main.py 进程。

    场景：supervisor 被强杀后，它的 child 变成孤儿继续连 AppID —— 一条消息被回两遍。
    pid 文件只记得最后一个 child，孤儿不在里面，所以这里按命令行扫一遍。
    """
    if os.name != "nt":
        return []
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | "
        "ForEach-Object { $_.ProcessId.ToString() + [char]9 + $_.CommandLine }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    wanted = str(bot_dir).lower()
    stray: List[int] = []
    for line in (result.stdout or "").splitlines():
        pid_text, _, command = line.partition(chr(9))
        try:
            pid = int(pid_text.strip())
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        lowered = (command or "").lower()
        if "main.py" not in lowered or "--run" not in lowered:
            continue
        # 绝对路径命中本目录；相对路径（cwd 就是 bot 目录，如手工 pythonw -u main.py --run）
        # 也要算 —— 之前正是这种孤儿扫不到。
        if wanted in lowered or "main.py" in lowered and (" -u main.py" in lowered or lowered.startswith("main.py") or "-m main.py" in lowered):
            stray.append(pid)
    # 再按单实例端口兜底：占着 39063 的进程一定是机器人 child，不管命令行长什么样。
    owner = _port_owner(BOT_SINGLETON_PORT)
    if owner and owner != os.getpid() and owner not in stray:
        stray.append(owner)
    return stray


def _port_owner(port: int) -> int:
    """PID listening on 127.0.0.1:<port> (Windows netstat), 0 when none."""
    if os.name != "nt":
        return 0
    try:
        result = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    needle = "127.0.0.1:%d " % port
    for line in (result.stdout or "").splitlines():
        if needle in line and "LISTENING" in line:
            parts = line.split()
            try:
                return int(parts[-1])
            except (ValueError, IndexError):
                continue
    return 0


def _claim_singleton(port: int, tag: str, wait_s: float = 10.0) -> bool:
    """独占绑定 127.0.0.1:<port>；抢不到说明已有实例在跑，调用方应直接退出。

    "重启守护进程"时新 supervisor 在旧进程退出前几十毫秒就起来了，所以这里
    多等几秒（最多 wait_s）轮询，避免自己人把自己人挡在门外。
    """
    global _SINGLETON_SOCKET
    if _SINGLETON_SOCKET is not None:
        return True
    import socket
    deadline = time.time() + max(0.0, wait_s)
    while True:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
        except OSError as error:
            sock.close()
            if time.time() >= deadline:
                print(f"[{tag}] another instance holds 127.0.0.1:{port} ({error}); exiting", flush=True)
                return False
            time.sleep(0.25)
            continue
        _SINGLETON_SOCKET = sock  # 进程活多久就握多久
        return True


def reason_text(value: Any) -> str:
    """Turn-end reason as a readable string (the host sends an object)."""
    if isinstance(value, str):
        # the host stringifies its turn-end object; treat that as "unknown"
        return '' if value.strip() in ('[object Object]', 'undefined', 'null') else value
    if isinstance(value, dict):
        for key in ('kind', 'type', 'reason', 'message'):
            if isinstance(value.get(key), str):
                return value[key]
        return ''
    return ''


def _attachment_url(attachment):
    """Best-effort URL out of one quoted-media attachment."""
    if isinstance(attachment, str):
        return attachment.strip() or None
    if isinstance(attachment, dict):
        for key in ("url", "file_url", "remote_url", "src", "thumb_url"):
            value = attachment.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _sent_idx(result):
    """msg_idx of a message we just sent: QQ returns it as ext_info.ref_idx."""
    if isinstance(result, dict):
        ext = result.get("ext_info")
        if isinstance(ext, dict) and isinstance(ext.get("ref_idx"), str):
            return ext["ref_idx"]
        for key in ("msg_idx", "idx", "ref_idx"):
            if isinstance(result.get(key), str):
                return result[key]
        return ""
    for attr in ("msg_idx", "idx"):
        value = getattr(result, attr, "")
        if isinstance(value, str):
            return value
    return ""


def _scene_ext(scene):
    """Flatten message_scene.ext into a dict of key -> value.

    Real payloads carry a list like ["ref_msg_idx=REFIDX_...", "msg_idx=REFIDX_...",
    "auth_token=..."], so only explicit keys are trusted; anything else is noise.
    """
    if not isinstance(scene, dict):
        return {}
    flat = {}
    ext = scene.get("ext")
    if isinstance(ext, dict):
        flat.update({k: v for k, v in ext.items() if isinstance(v, str)})
    elif isinstance(ext, list):
        for entry in ext:
            if isinstance(entry, str) and "=" in entry:
                key, value = entry.split("=", 1)
                flat[key.strip()] = value.strip()
            elif isinstance(entry, dict):
                for key, value in entry.items():
                    if isinstance(value, str):
                        flat[str(key)] = value
    for key in ("ref_msg_idx", "msg_idx"):
        value = scene.get(key)
        if isinstance(value, str) and value.strip():
            flat.setdefault(key, value.strip())
    return flat


AT_EVERYONE_TOKEN = "<qqbot-at-everyone />"
# 只洗真正的 openid（32 位十六进制）。别把 6~15 位的短 id 也当成 openid：
# 早先写成 {6,32}，结果插件传来的 gui:dbaf58 被改成了「@群友DBAF58」。
OPENID_RE = re.compile(r"@?(?<!群友)(?<![0-9A-Za-z])([0-9A-Fa-f]{16,32})(?![0-9A-Za-z])")
_AT_ALIAS_RE = re.compile(r"@群友([0-9A-Fa-f]{4,8})")


def _decode_line(raw: bytes) -> str:
    """Child stdout may be UTF-8 or the legacy GBK console encoding."""
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _heartbeat() -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "alive.txt").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def run_bot() -> int:
    """One bot process, no supervision."""
    # 单实例：两个 bot 同时连同一个 AppID，QQ 的每条消息会被它们各自回一遍
    # （实测一条消息回 6 条就是这么来的）。pid 文件里那个还活着就直接退出。
    existing = _read_pid(CHILD_PID)
    if _is_foreign_instance(existing):
        print(f"[bot] already running as pid={existing}; exiting", flush=True)
        return 0
    # pid 文件可能因为权限看不到孤儿进程：再用端口互斥兜一层
    if not _claim_singleton(BOT_SINGLETON_PORT, "bot"):
        return 0
    _write_pid(CHILD_PID, os.getpid())

    def _orphan_watchdog() -> None:
        """自己已经不被登记（supervisor 被换掉、pid 文件指向别人）就退出，别变成幽灵实例。"""
        while True:
            time.sleep(15)
            owner = _read_pid(CHILD_PID)
            if owner is None or owner == os.getpid():
                continue
            print(f"[bot] pid file now points at {owner}; this instance (pid {os.getpid()}) exits", flush=True)
            os._exit(0)

    threading.Thread(target=_orphan_watchdog, daemon=True).start()

    from dataclasses import replace as dataclass_replace

    from runtime_config import RuntimeConfig

    configure_logging(log_file=str(LOG_DIR / "viseron_qqbotpy.log"))
    config = load_config()
    runtime = RuntimeConfig()
    overrides = {}
    if runtime.get("appid"):
        overrides["appid"] = str(runtime.get("appid"))
    if runtime.get("appsecret"):
        overrides["secret"] = str(runtime.get("appsecret"))
    if runtime.get("bridge_url"):
        overrides["bridge_url"] = str(runtime.get("bridge_url"))
    if runtime.get("bridge_token"):
        overrides["bridge_token"] = str(runtime.get("bridge_token"))
    # dataclass 的这些开关来自 .env，而设置面板把它们写进 config.json（RuntimeConfig）。
    # 不回填的话面板开关等于无效：group_full_mode 默认 False，普通群消息会在入口处被
    # 静默丢弃（连日志都不打），表现就是"群里怎么都不回"。
    if isinstance(runtime.get("group_full_mode"), bool):
        overrides["group_full_mode"] = bool(runtime.get("group_full_mode"))
    if isinstance(runtime.get("group_enabled"), bool):
        overrides["groups_enabled"] = bool(runtime.get("group_enabled"))
    if overrides:
        config = dataclass_replace(config, **overrides)
    bot = DSHBot(intents=Intents.default(), config=config)
    bot.rt = runtime
    log.info("[%s] starting appid=%s bridge=%s", config.botname, config.appid, config.bridge_url)
    bot.run(appid=config.appid, secret=config.secret)
    return 0


def _shown_child_pid(
    child: Any,
    running: bool,
    recorded: int,
    fallback_pid: int,
    python_is_stub: bool,
) -> int:
    """Resolve the bot pid shown to the panel; safe when no child is attached."""
    if not fallback_pid and running and child is not None and not python_is_stub:
        fallback_pid = int(getattr(child, "pid", 0) or 0)
    shown_pid = recorded if running and recorded and _alive(recorded) else fallback_pid
    return shown_pid if running else 0


def supervise() -> int:
    """Own the bot process and the settings page (面板 + 日志 + 进程管理)."""
    from panel import start_panel
    from runtime_config import RuntimeConfig
    from viseron_qqbotpy import load_env

    # 守护进程写自己的日志文件：两个进程同写一个文件会让轮转报 WinError 32，
    # 日志永远切不开（旧日志会一直涨并淹没真实错误）。
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        configure_logging(log_file=str(LOG_DIR / "supervisor.log"))
    except Exception as error:  # noqa: BLE001 - logging must never block startup
        print(f"[supervisor] logging setup failed: {error}", flush=True)

    load_env(ROOT / ".env")
    runtime = RuntimeConfig()
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    # Single instance only: two supervisors share config.json and would fight
    # over desired_running (visible as a bot that starts and stops by itself).
    existing = _read_pid(SUPERVISOR_PID)
    if existing and existing != os.getpid() and _alive(existing):
        # 有人要重启守护进程（stop 自己再起）时这里会短暂地看到旧 pid 还活着，等它退出。
        for _ in range(80):
            time.sleep(0.1)
            if not _alive(existing):
                break
        else:
            print(f"[supervisor] already running as pid={existing}; exiting", flush=True)
            return 0
    if not _claim_singleton(SUPERVISOR_SINGLETON_PORT, "supervisor"):
        return 0
    # 上一个 supervisor 被强杀时，它的 child 会变成孤儿继续连 AppID（一条消息回两遍）。
    # 新 supervisor 起来先清掉登记在案的旧 child。
    stale_child = _read_pid(CHILD_PID)
    if stale_child and stale_child != os.getpid() and _alive(stale_child):
        print(f"[supervisor] killing orphan bot pid={stale_child}", flush=True)
        if _kill_tree(stale_child):
            CHILD_PID.unlink(missing_ok=True)
        else:
            # 杀不掉（权限不足）时保留 pid 文件，别把唯一的线索删了。
            print(f"[supervisor] could not kill orphan {stale_child}; keeping child.pid", flush=True)
    # pid 文件之外的幽灵实例（旧 supervisor 被强杀留下的 child）也一起清掉：
    # 它们同样连着 AppID，会让同一条消息被回多遍。
    for stray in _stray_bot_processes(ROOT):
        if stray == stale_child and _alive(stray):
            continue  # 上面已经处理过，且杀不掉
        print(f"[supervisor] killing stray bot pid={stray}", flush=True)
        _kill_tree(stray)

    STOP_FLAG.unlink(missing_ok=True)
    _write_pid(SUPERVISOR_PID, os.getpid())

    state: Dict[str, Any] = {"child": None, "child_pid": 0, "started_at": 0.0, "attempt": 0, "next_at": 0.0, "note": "starting", "log": []}
    lock = threading.Lock()
    log_path = STATE_DIR / "bot-output.log"
    no_window = _NO_WINDOW

    def pump(stream: Any) -> None:
        """Mirror the child's console output into a ring buffer and a file."""
        try:
            handle = open(log_path, "ab", buffering=0)
        except OSError:
            handle = None
        try:
            for raw in iter(stream.readline, b""):
                line = _decode_line(raw).rstrip("\r\n")
                line = re.sub(r"\x1b\[[0-9;]*m", "", line)
                if line.strip() == "":
                    continue
                with lock:
                    ring = state["log"]
                    ring.append(line)
                    if len(ring) > 600:
                        del ring[: len(ring) - 600]
                if handle is not None:
                    try:
                        handle.write((line + "\n").encode("utf-8", "replace"))
                    except OSError:
                        pass
        finally:
            if handle is not None:
                handle.close()

    def online() -> bool:
        try:
            return (time.time() - (STATE_DIR / "alive.txt").stat().st_mtime) < 45
        except OSError:
            return False

    def bridge_state() -> str:
        import json as _json
        import urllib.request
        url = str(runtime.get("bridge_url") or "")
        token = str(runtime.get("bridge_token") or os.getenv("BRIDGE_TOKEN", ""))
        if not url:
            return "unset"
        try:
            request = urllib.request.Request(url.rstrip("/") + "/health", headers={"x-bridge-token": token})
            with urllib.request.urlopen(request, timeout=2) as response:
                payload = _json.loads(response.read().decode("utf-8"))
            return str(payload.get("service") or "unknown")
        except Exception:
            return "down"

    def spawn() -> None:
        with lock:
            child = state["child"]
            if child is not None and child.poll() is None:
                return
            child_env = dict(os.environ)
            child_env["PYTHONIOENCODING"] = "utf-8"
            child_env["PYTHONUTF8"] = "1"
            process = subprocess.Popen(
                [sys.executable, "-u", str(Path(__file__).resolve()), "--run"],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=no_window,
                env=child_env,
            )
            state["child"] = process
            state["started_at"] = time.time()
            # venv 的 python(w).exe 是启动器存根：Popen 拿到的是存根的 pid，真正跑 --run 的
            # 是它的子进程。child.pid 必须写真实那个 —— 否则 child 自己的单实例闸门
            # 和孤儿 watchdog 都会把父存根当成“别人”。解析不出来时宁可不写（child 通过
            # 端口互斥后会自己写真实 pid），绝不把存根 pid 记进去。
            real_pid = _launcher_child_pid(process.pid)
            if not real_pid and not _python_is_venv_stub(sys.executable):
                real_pid = process.pid
            state["child_pid"] = real_pid
            if real_pid:
                _write_pid(CHILD_PID, real_pid)
                state["note"] = f"bot pid={real_pid} up"
                print(f"[supervisor] bot pid={real_pid} up", flush=True)
            else:
                state["note"] = "bot starting (launcher stub)"
                print("[supervisor] bot starting (launcher stub; pid from child)", flush=True)
            threading.Thread(target=pump, args=(process.stdout,), daemon=True).start()

    def kill_child() -> None:
        with lock:
            child = state["child"]
            if child is None:
                return
            if child.poll() is None:
                # 先杀真实解释器（存根场景下 child.pid 是它），再兜底杀 Popen 本身
                real_pid = int(state.get("child_pid") or 0)
                if real_pid and real_pid != child.pid:
                    _kill_tree(real_pid)
                _kill_tree(child.pid)
            state["child"] = None
            state["child_pid"] = 0
            CHILD_PID.unlink(missing_ok=True)
            print("[supervisor] bot stopped", flush=True)

    async def perform(action: str) -> str:
        if action == "start":
            runtime.update({"desired_running": True})
            STOP_FLAG.unlink(missing_ok=True)
            state["attempt"] = 0
            state["next_at"] = 0.0
            spawn()
            state["note"] = "已启动"
            return "已启动"
        if action == "stop":
            runtime.update({"desired_running": False})
            kill_child()
            state["note"] = "已停止（不会自动拉起）"
            return "已停止（不会自动拉起）"
        if action == "restart_supervisor":
            # 真正换掉本进程（panel.py 是启动时加载的；只重启 child 不会换它）。
            runtime.update({"desired_running": True})
            STOP_FLAG.unlink(missing_ok=True)
            kill_child()
            try:
                import subprocess as _sp

                flags = _NO_WINDOW
                if os.name == "nt":
                    flags = _sp.DETACHED_PROCESS | _sp.CREATE_NEW_PROCESS_GROUP | _NO_WINDOW
                # stdout/stderr 指到文件：supervisor 的 print 要落到日志里，
                # DEVNULL 会把 [supervisor] 开头的启动/退出行全丢掉。
                log_path = LOG_DIR / "supervisor.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(log_path, "ab") as handle:
                    _sp.Popen(
                        [sys.executable, "-u", str(Path(__file__).resolve()), "--supervise"],
                        cwd=str(ROOT),
                        stdout=handle,
                        stderr=handle,
                        stdin=_sp.DEVNULL,
                        creationflags=flags,
                        close_fds=True,
                    )
            except Exception as error:  # noqa: BLE001 - 起来失败至少别把当前进程弄死
                state["note"] = f"守护进程重启失败：{error}"
                return f"守护进程重启失败：{error}"

            def _retire() -> None:
                time.sleep(1.5)  # 先把 HTTP 回执发出去
                os._exit(0)  # 不清理 pid 文件：新 supervisor 正在接管

            threading.Thread(target=_retire, daemon=True).start()
            state["note"] = "已请求重启守护进程（面板与版本随之更新）"
            return "已请求重启守护进程（面板与版本随之更新）"
        runtime.update({"desired_running": True})
        STOP_FLAG.unlink(missing_ok=True)
        kill_child()
        state["attempt"] = 0
        state["next_at"] = 0.0
        time.sleep(0.6)
        spawn()
        state["note"] = "已重启（凭据等改动已生效）"
        return "已重启（凭据等改动已生效）"

    def status() -> Dict[str, Any]:
        child = state["child"]
        running = child is not None and child.poll() is None
        note = state.get("note", "")
        if runtime.get_bool("desired_running") is False:
            note = "已停止（不会自动拉起）"
        # child 启动后会自己把真实 pid 写回 child.pid；优先用它，存根 pid 不作为对外状态。
        recorded = _read_pid(CHILD_PID)
        fallback_pid = int(state.get("child_pid") or 0)
        shown_pid = _shown_child_pid(
            child,
            running,
            recorded,
            fallback_pid,
            _python_is_venv_stub(sys.executable),
        )
        return {
            "running": running,
            "pid": shown_pid,
            "online": running and online(),
            "desired": runtime.get_bool("desired_running"),
            "supervisor": os.getpid(),
            "uptime_s": int(time.time() - state["started_at"]) if running else 0,
            "note": note,
        }

    def logs(limit: int = 300) -> List[str]:
        with lock:
            return list(state["log"])[-max(1, min(limit, 600)):]

    control = type("Control", (), {
        "status": staticmethod(status),
        "perform": staticmethod(perform),
        "bridge_state": staticmethod(bridge_state),
        "logs": staticmethod(logs),
    })

    host = str(runtime.get("panel_host") or "127.0.0.1")
    port = runtime.get_int("panel_port")
    token = str(runtime.get("bridge_token") or os.getenv("PANEL_TOKEN") or os.getenv("BRIDGE_TOKEN", ""))
    start_panel(control, runtime, host, port, token)

    print(f"[supervisor] pid={os.getpid()} supervising (panel http://{host}:{port}/)", flush=True)
    try:
        while True:
            if STOP_FLAG.exists():
                print("[supervisor] stop flag seen; shutting down", flush=True)
                kill_child()
                return 0
            desired = runtime.get_bool("desired_running")
            child = state["child"]
            running = child is not None and child.poll() is None

            if running and not desired:
                kill_child()
            elif desired and not running:
                if child is not None:
                    code = child.returncode
                    print(f"[supervisor] bot exited code={code}", flush=True)
                    state["child"] = None
                    state["child_pid"] = 0
                    CHILD_PID.unlink(missing_ok=True)
                    uptime = time.time() - state["started_at"]
                    state["attempt"] = 0 if uptime > 300 else state["attempt"] + 1
                    delay = RESTART_DELAYS[min(state["attempt"] - 1, len(RESTART_DELAYS) - 1)] if state["attempt"] else 2
                    state["next_at"] = time.time() + delay
                    state["note"] = f"崩溃退出（code={code}），{delay}s 后重启"
                    print(f"[supervisor] restarting in {delay}s", flush=True)
                if time.time() >= state["next_at"]:
                    spawn()

            time.sleep(1.0)
    except KeyboardInterrupt:
        print("[supervisor] interrupted", flush=True)
        kill_child()
        return 0
    finally:
        STOP_FLAG.unlink(missing_ok=True)
        for path in (CHILD_PID, SUPERVISOR_PID):
            path.unlink(missing_ok=True)


def request_start() -> int:
    """DSH startup hook: force desired_running on, then own the supervisor."""
    from runtime_config import RuntimeConfig

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    RuntimeConfig().update({"desired_running": True})
    STOP_FLAG.unlink(missing_ok=True)
    return supervise()


def request_stop() -> int:
    """Stop everything: park the bot and end the supervisor process."""
    from runtime_config import RuntimeConfig

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    RuntimeConfig().update({"desired_running": False})
    STOP_FLAG.write_text("stop", encoding="utf-8")
    supervisor = _read_pid(SUPERVISOR_PID)
    child = _read_pid(CHILD_PID)
    print(f"[stop] flag written (supervisor={supervisor}, bot={child})", flush=True)
    if child:
        _kill_tree(child)
    if supervisor:
        for _ in range(60):
            time.sleep(0.1)
            if not _alive(supervisor):
                break
        else:
            _kill_tree(supervisor)
    for path in (CHILD_PID, SUPERVISOR_PID):
        path.unlink(missing_ok=True)
    print("[stop] stopped; panel and auto-restart are off until the next start", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="DeepSeek Harness QQ bot")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run", action="store_true", help="run the bot only (used by --supervise)")
    group.add_argument("--supervise", action="store_true", help="run with auto-restart and the settings panel")
    group.add_argument("--start", action="store_true", help="start the supervisor and force desired_running on")
    group.add_argument("--stop", action="store_true", help="stop a supervised bot and keep it stopped")
    args = parser.parse_args()
    if args.stop:
        return request_stop()
    if args.start:
        return request_start()
    if args.supervise:
        return supervise()
    return run_bot()


if __name__ == "__main__":
    sys.exit(main())
