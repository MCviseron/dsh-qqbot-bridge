"""框架策略：权限角色、入站去重、Markdown 判定、限流、配置过滤。"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from framework.app import FapApp
from framework.permissions import PermissionRegistry
from framework.transport import looks_like_markdown
from framework.types import Message, Sender, Target

ROOT = Path(__file__).resolve().parents[1]


def make_message(openid: str = "U1", text: str = "/x") -> Message:
    return Message(
        id="M1",
        target=Target(kind="group", openid="G1", conv_key="group:G1"),
        sender=Sender(openid=openid),
        text=text,
    )


class PermissionTest(unittest.TestCase):
    def test_registry_defaults_to_deny(self) -> None:
        registry = PermissionRegistry()
        message = make_message()
        self.assertTrue(registry.has(message, ""))            # 不要求角色
        self.assertFalse(registry.has(message, "owner"))      # 没人声明就拒绝

    def test_plugin_registered_role(self) -> None:
        registry = PermissionRegistry()
        registry.register(lambda message, role: role == "owner" and message.sender.openid == "U1",
                          owner="p", role="owner")
        self.assertTrue(registry.has(make_message("U1"), "owner"))
        self.assertFalse(registry.has(make_message("U2"), "owner"))
        self.assertFalse(registry.has(make_message("U1"), "admin"))
        self.assertEqual(registry.roles(), ["owner"])
        self.assertEqual(registry.unregister_owner("p"), 1)
        self.assertFalse(registry.has(make_message("U1"), "owner"))

    def test_checker_exception_is_denied(self) -> None:
        registry = PermissionRegistry()

        def boom(message, role):
            raise RuntimeError("坏了")

        registry.register(boom, owner="p", role="owner")
        self.assertFalse(registry.has(make_message(), "owner"))


class AppPolicyTest(unittest.TestCase):
    def _app(self, folder: str) -> FapApp:
        app = FapApp(root=Path(folder), log_to_file=False)
        app.plugins.plugins_dir = ROOT / "plugins"
        return app

    def test_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            self.assertFalse(app._duplicate("M1"))
            self.assertTrue(app._duplicate("M1"))
            self.assertFalse(app._duplicate("M2"))
            app._seen["OLD"] = time.time() - 10**6
            self.assertFalse(app._duplicate("OLD"))            # 过期条目被清理后放行

    def test_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            app.config.update({"rate_limit_per_hour": 2})
            self.assertFalse(app._rate_limited("group:A"))
            self.assertFalse(app._rate_limited("group:A"))
            self.assertTrue(app._rate_limited("group:A"))
            self.assertFalse(app._rate_limited("group:B"))     # 会话之间独立

    def test_access_filter(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            group_msg = make_message()
            self.assertTrue(app._accepted(group_msg))
            app.config.update({"group_enabled": False})
            self.assertFalse(app._accepted(group_msg))
            app.config.update({"group_enabled": True, "allowlist_groups": ["OTHER"]})
            self.assertFalse(app._accepted(group_msg))
            app.config.update({"allowlist_groups": ["G1"]})
            self.assertTrue(app._accepted(group_msg))

    def test_framework_owns_no_business_keys(self) -> None:
        """框架配置里不允许出现业务键（主人、昵称、静默时段…）。"""
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            for key in ("botname", "aliases", "quiet_hours", "debounce_ms", "connect_qq", "owners"):
                self.assertIsNone(app.config.get(key), "业务键不该在框架配置里：" + key)
            # 设置声明里同样不该有
            keys = {spec.key for spec in app.settings.specs("")}
            self.assertFalse(keys & {"botname", "aliases", "quiet_hours", "owners"})
            self.assertIn("appid", keys)
            self.assertIn("appsecret", keys)


class MarkdownTest(unittest.TestCase):
    def test_detection(self) -> None:
        self.assertTrue(looks_like_markdown("## 标题"))
        self.assertTrue(looks_like_markdown("- 一\n- 二"))
        self.assertTrue(looks_like_markdown("| a | b |"))
        self.assertTrue(looks_like_markdown("**粗体**"))
        self.assertTrue(looks_like_markdown("1. 第一步"))
        self.assertFalse(looks_like_markdown("普通一句话"))


if __name__ == "__main__":
    unittest.main()
