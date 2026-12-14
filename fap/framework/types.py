"""框架层的数据结构：与具体平台 SDK 解耦。

插件与命令只处理这些类型，不直接碰 SDK 对象。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class Sender:
    """发消息的人。openid 在群聊里是 member_openid，私聊里是 user_openid。"""

    openid: str
    nickname: str = ""
    avatar: str = ""

    @property
    def short(self) -> str:
        key = self.openid or ""
        return key[-6:].upper() if len(key) > 6 else key.upper()

    @property
    def display(self) -> str:
        return self.nickname or ("用户" + self.short)


@dataclass(frozen=True)
class Target:
    """一段会话（群或私聊）。"""

    kind: str            # group | c2c
    openid: str          # group_openid | user_openid
    conv_key: str        # group:<id> / c2c:<id>

    @staticmethod
    def make(kind: str, openid: str) -> "Target":
        return Target(kind=kind, openid=openid, conv_key=kind + ":" + openid)

    @staticmethod
    def from_key(conv_key: str) -> "Target":
        kind, _, openid = str(conv_key).partition(":")
        return Target(kind=kind or "c2c", openid=openid, conv_key=str(conv_key))

    @property
    def is_group(self) -> bool:
        return self.kind == "group"


@dataclass
class Attachment:
    """附件（图片/文件）。"""

    url: str = ""
    content_type: str = ""
    filename: str = ""
    size: int = 0

    @property
    def is_image(self) -> bool:
        return self.content_type.startswith("image")


@dataclass
class Message:
    """一条入站消息（已归一化）。"""

    id: str
    target: Target
    sender: Sender
    text: str = ""
    raw_text: str = ""
    attachments: List[Attachment] = field(default_factory=list)
    at_bot: bool = False
    reply_to: Optional[str] = None
    mentions: List[str] = field(default_factory=list)
    received_at: float = 0.0
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return self.target.kind

    @property
    def conv_key(self) -> str:
        return self.target.conv_key

    @property
    def is_group(self) -> bool:
        return self.target.is_group

    @property
    def images(self) -> List[Attachment]:
        return [item for item in self.attachments if item.is_image]


@dataclass
class Outgoing:
    """一条出站内容。"""

    text: str = ""
    attachments: List[Attachment] = field(default_factory=list)
    keyboard: Optional[Dict[str, Any]] = None
    markdown: Optional[bool] = None
    reply_to: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, text: str, **kwargs: Any) -> "Outgoing":
        return cls(text=str(text), **kwargs)
