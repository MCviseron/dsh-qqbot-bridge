"""权限（角色）注册表：框架只认「角色名」，谁给角色由插件决定。

框架本身不认识「主人」——那是业务。插件向本表声明某人是否拥有某个角色
（owner / admin / vip…），命令用 requires="owner" 引用角色。

没有任何插件声明某角色时，该角色一律拒绝（默认安全）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Dict, List

if TYPE_CHECKING:  # pragma: no cover
    from framework.types import Message

Checker = Callable[["Message", str], Any]


class PermissionRegistry:
    def __init__(self) -> None:
        self._checkers: List[Dict[str, Any]] = []

    # ---- 注册 ----
    def register(self, checker: Checker, *, owner: str = "", role: str = "", plugin: str = "", name: str = "") -> None:
        """owner/plugin 与 name/role 互为别名，两种叫法都接受。"""
        provider = owner or plugin
        role_name = role or name or provider
        self._checkers.append({"checker": checker, "owner": provider, "role": role_name})

    # ---- 注销 ----
    def unregister_owner(self, owner: str) -> int:
        before = len(self._checkers)
        self._checkers = [row for row in self._checkers if row["owner"] != owner]
        return before - len(self._checkers)

    unregister_plugin = unregister_owner

    # ---- 查询 ----
    def roles(self) -> List[str]:
        seen: List[str] = []
        for row in self._checkers:
            role = str(row["role"])
            if role and role not in seen:
                seen.append(role)
        return seen

    def providers(self) -> List[Dict[str, str]]:
        return [{"owner": str(row["owner"]), "role": str(row["role"])} for row in self._checkers]

    def has(self, message: "Message", role: str) -> bool:
        if not role:
            return True
        sender = getattr(message, "sender", None)
        if sender is None:
            return False
        for row in list(self._checkers):
            try:
                if row["checker"](message, role) is True:
                    return True
            except Exception:  # noqa: BLE001 - 判定失败按无权限处理
                continue
        return False
