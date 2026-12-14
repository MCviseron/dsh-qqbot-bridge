"""传输层：框架只认这个接口，不认具体 SDK。

实现一个 Transport 就能接入任意平台（QQ 官方 SDK、WebSocket 网关、测试假实现）。
SDK 只在 connect() 时才 import，所以没装 SDK 也能导入框架、跑自测。

    app = FapApp(root, transport=QQTransport(config))
    await app.start()
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from framework.errors import NotConnected, TransportError
from framework.logging import get
from framework.types import Attachment, Message, Outgoing, Sender, Target

log = get("transport")

InboundHandler = Callable[[Message], Awaitable[None]]
ReadyHandler = Callable[[], Awaitable[None]]
InteractionHandler = Callable[[Dict[str, Any]], Awaitable[None]]

MENTION_RE = re.compile(r"<@!?([0-9A-Za-z_-]{8,})>")
QAT_USER_RE = re.compile(r"<qqbot-at-user[^>]*?\bid=\"([^\"]+)\"[^>]*>", re.IGNORECASE)
INLINE_TAG_RE = re.compile(r"<(?:faceType|img|qqbot-cmd-enter|qqbot-at-user|emoji)[^>]*>", re.IGNORECASE)
FENCE = chr(96) * 3


def clean_text(raw: Optional[str]) -> str:
    """把平台标签文本变成可读文本：@ 保留成 @群友XXXX，其它内联标签删掉。"""
    text = MENTION_RE.sub(lambda hit: "@群友" + hit.group(1)[-6:].upper(), str(raw or "").strip())
    text = QAT_USER_RE.sub(lambda hit: "@群友" + hit.group(1)[-6:].upper(), text)
    text = INLINE_TAG_RE.sub("", text)
    return " ".join(text.split()).strip()


def looks_like_markdown(text: str) -> bool:
    """粗略判断要不要按 Markdown 发送（标题/列表/表格/代码块/粗体）。"""
    body = str(text or "")
    if FENCE in body:
        return True
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("# ", "## ", "### ", "- ", "* ", "|")):
            return True
        head = stripped.split(" ", 1)[0]
        if head.endswith(".") and head[:-1].isdigit():
            return True
    return "**" in body or "](" in body


class Transport:
    """传输层基类：子类实现 connect / disconnect / send。"""

    name = "transport"

    def __init__(self) -> None:
        self.on_message: Optional[InboundHandler] = None
        self.on_ready: Optional[ReadyHandler] = None
        self.on_interaction: Optional[InteractionHandler] = None
        self.connected = False

    async def connect(self) -> None:
        raise NotImplementedError

    async def disconnect(self) -> None:
        raise NotImplementedError

    async def send(self, target: Target, outgoing: Outgoing) -> Any:
        raise NotImplementedError

    # ---- 供子类回调 ----
    async def deliver(self, message: Message) -> None:
        if self.on_message is not None:
            await self.on_message(message)

    async def deliver_interaction(self, payload: Dict[str, Any]) -> None:
        if self.on_interaction is not None:
            await self.on_interaction(payload)

    def snapshot(self) -> Dict[str, Any]:
        return {"name": self.name, "connected": bool(self.connected)}


class NullTransport(Transport):
    """什么都不做的传输层：只跑框架/控制台，或单元测试用。"""

    name = "null"

    async def connect(self) -> None:
        self.connected = True
        log.info("null transport connected (no platform)")
        if self.on_ready is not None:
            await self.on_ready()

    async def disconnect(self) -> None:
        self.connected = False

    async def send(self, target: Target, outgoing: Outgoing) -> Any:
        log.info("[null] -> %s: %r", target.conv_key, outgoing.text[:60])
        return {"id": "null", "dry_run": True}


class QQTransport(Transport):
    """QQ 官方 SDK（viseron_qqbotpy）适配器：只做归一化与收发。"""

    name = "qq"

    def __init__(self, config: Any) -> None:
        super().__init__()
        self.config = config
        self._client: Any = None
        self._task: Optional[asyncio.Task] = None
        self._ready = asyncio.Event()
        self._msg_seq = 0

    # ---- 连接 ----
    def _build(self) -> Any:
        try:
            from viseron_qqbotpy import Client, Intents
        except Exception as error:  # noqa: BLE001 - 没装 SDK
            raise TransportError("QQ SDK 不可用：" + str(error)) from error

        transport = self

        class _Client(Client):
            def __init__(self) -> None:
                super().__init__(Intents.default())

            async def on_ready(client_self) -> None:  # noqa: N805
                transport.connected = True
                transport._ready.set()
                if transport.on_ready is not None:
                    await transport.on_ready()

            async def on_group_message_create(client_self, message) -> None:  # noqa: N805
                await transport._inbound(message, kind="group")

            async def on_c2c_message_create(client_self, message) -> None:  # noqa: N805
                await transport._inbound(message, kind="c2c")

            async def on_interaction_create(client_self, interaction) -> None:  # noqa: N805
                try:
                    api = getattr(client_self, "api", None)
                    if api is not None:
                        await api.on_interaction_result(interaction_id=interaction.id, code=0)
                except Exception as error:  # noqa: BLE001 - 回执失败不影响业务
                    log.warning("interaction ack failed: %s", error)
                await transport.deliver_interaction(
                    {"id": str(getattr(interaction, "id", "")), "data": getattr(interaction, "data", None)}
                )

        return _Client()

    async def connect(self) -> None:
        appid = str(self.config.get("appid") or "")
        secret = str(self.config.get("appsecret") or "")
        if not appid or not secret:
            raise TransportError("缺少 appid / appsecret")
        self._client = self._build()
        loop = asyncio.get_running_loop()
        self._task = loop.create_task(asyncio.to_thread(self._run_blocking, appid, secret))
        timeout = float(self.config.get("connect_timeout_s", 20.0) or 20.0)
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=timeout)
        except asyncio.TimeoutError as error:
            raise TransportError("连接超时（" + str(timeout) + "s）") from error

    def _run_blocking(self, appid: str, secret: str) -> None:
        try:
            self._client.run(appid=appid, secret=secret)
        except Exception as error:  # noqa: BLE001 - 网关断开只记日志
            log.error("gateway stopped: %s", error)
        finally:
            self.connected = False

    async def disconnect(self) -> None:
        self.connected = False
        client = self._client
        if client is not None:
            closer = getattr(client, "close", None)
            if closer is not None:
                try:
                    outcome = closer()
                    if asyncio.iscoroutine(outcome):
                        await outcome
                except Exception as error:  # noqa: BLE001
                    log.warning("disconnect failed: %s", error)
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    # ---- 入站 ----
    async def _inbound(self, message: Any, *, kind: str) -> None:
        try:
            normalized = normalize(message, kind=kind)
        except Exception as error:  # noqa: BLE001 - 归一化失败不能断网关
            log.exception("normalize failed (%s): %s", kind, error)
            return
        if normalized is None:
            return
        await self.deliver(normalized)

    # ---- 出站 ----
    async def send(self, target: Target, outgoing: Outgoing) -> Any:
        if not self.connected or self._client is None:
            raise NotConnected("未连接平台")
        api = getattr(self._client, "api", None)
        if api is None:
            raise NotConnected("SDK api 尚未就绪")
        text = str(outgoing.text or "")
        limit = max(1, int(self.config.get("max_chars", 1500) or 1500))
        chunks = [text[index:index + limit] for index in range(0, len(text), limit)] or [""]
        auto = bool(self.config.get("markdown_auto", True))
        results: List[Any] = []
        for index, chunk in enumerate(chunks):
            self._msg_seq += 1
            payload: Dict[str, Any] = {"msg_seq": self._msg_seq}
            use_markdown = outgoing.markdown if outgoing.markdown is not None else (auto and looks_like_markdown(chunk))
            if use_markdown:
                payload["msg_type"] = 2
                payload["markdown"] = {"content": chunk}
            else:
                payload["msg_type"] = 0
                payload["content"] = chunk
            if outgoing.reply_to:
                payload["msg_id"] = outgoing.reply_to
            if outgoing.keyboard is not None and index == len(chunks) - 1:
                payload["keyboard"] = outgoing.keyboard
            if target.kind == "group":
                results.append(await api.post_group_message(group_openid=target.openid, **payload))
            else:
                results.append(await api.post_c2c_message(openid=target.openid, **payload))
        return results[-1] if results else None


# ---------------------------------------------------------------- 归一化
def normalize(message: Any, *, kind: str) -> Optional[Message]:
    """把 SDK 消息对象变成框架的 Message（唯一允许碰 SDK 字段的地方）。"""
    message_id = str(getattr(message, "id", "") or "")
    if not message_id:
        return None
    author = getattr(message, "author", None)
    if kind == "group":
        openid = ""
        if author is not None:
            openid = getattr(author, "member_openid", "") or getattr(author, "user_openid", "") or ""
        conv_openid = str(getattr(message, "group_openid", "") or "")
    else:
        openid = str(getattr(author, "user_openid", "") or "") if author is not None else ""
        conv_openid = openid
    if not conv_openid:
        return None
    nickname = ""
    for attr in ("username", "member_nickname", "nickname"):
        value = getattr(author, attr, None) if author is not None else None
        if isinstance(value, str) and value.strip():
            nickname = value.strip()
            break
    attachments: List[Attachment] = []
    for item in getattr(message, "attachments", None) or []:
        url = str(getattr(item, "url", "") or "")
        if not url:
            continue
        attachments.append(
            Attachment(
                url=url,
                content_type=str(getattr(item, "content_type", "") or ""),
                filename=str(getattr(item, "filename", "") or ""),
                size=int(getattr(item, "size", 0) or 0),
            )
        )
    mentions: List[str] = []
    for item in getattr(message, "mentions", None) or []:
        for attr in ("member_openid", "user_openid", "id"):
            value = getattr(item, attr, None)
            if isinstance(value, str) and value:
                mentions.append(value)
                break
    return Message(
        id=message_id,
        target=Target(kind=kind, openid=conv_openid, conv_key=kind + ":" + conv_openid),
        sender=Sender(openid=openid, nickname=nickname),
        text=clean_text(getattr(message, "content", "")),
        raw_text=str(getattr(message, "content", "") or ""),
        attachments=attachments,
        at_bot=bool(mentions) if kind == "group" else True,
        mentions=mentions,
        received_at=time.time(),
        meta={"kind": kind},
    )
