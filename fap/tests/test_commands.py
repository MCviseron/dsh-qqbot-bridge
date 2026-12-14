"""命令表：解析、别名、权限角色、帮助、按 owner 整批摘除。"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from framework.commands import Command, CommandError, CommandTable
from framework.permissions import PermissionRegistry
from framework.types import Message, Sender, Target


def make_message(text: str, *, group: bool = True, openid: str = "U1") -> Message:
    kind = "group" if group else "c2c"
    conv = kind + ":CONV"
    return Message(
        id="M1",
        target=Target(kind=kind, openid="CONV", conv_key=conv),
        sender=Sender(openid=openid, nickname="测试"),
        text=text,
    )


class FakeApp:
    def __init__(self) -> None:
        self.sent = []
        self.logger = SimpleNamespace(exception=lambda *a, **k: None, info=lambda *a, **k: None)
        self.config = SimpleNamespace(section=lambda name: {})
        self.permissions = PermissionRegistry()

    async def send(self, target, text, **kwargs):
        self.sent.append(text)


class CommandTableTest(unittest.TestCase):
    def setUp(self) -> None:
        self.table = CommandTable(prefix="/")
        self.app = FakeApp()

    def test_register_and_dispatch(self) -> None:
        calls = []

        @self.table.command("ping", summary="测活")
        async def _ping(ctx):
            calls.append(ctx.raw_args)
            await ctx.say("pong")

        handled = asyncio.run(self.table.dispatch(self.app, make_message("/ping")))
        self.assertTrue(handled)
        self.assertEqual(calls, [""])
        self.assertEqual(self.app.sent, ["pong"])

    def test_alias_and_args(self) -> None:
        seen = []

        @self.table.command("喂食", aliases=("feed",))
        async def _feed(ctx):
            seen.append(ctx.args)

        asyncio.run(self.table.dispatch(self.app, make_message("/feed 一点点 加餐")))
        self.assertEqual(seen, [["一点点", "加餐"]])

    def test_command_after_at_mention(self) -> None:
        seen = []

        @self.table.command("ping")
        async def _ping(ctx):
            seen.append(ctx.raw_args or "no-args")

        asyncio.run(self.table.dispatch(self.app, make_message("@群友ABCDEF /ping")))
        asyncio.run(self.table.dispatch(self.app, make_message("@蓝色大肥鱼 @群友ABCDEF /ping 加餐")))
        self.assertEqual(seen, ["no-args", "加餐"])

    def test_unknown_command_returns_false(self) -> None:
        self.assertIsNone(self.table.resolve("/nope"))
        self.assertIsNone(self.table.resolve("没有斜杠"))
        self.assertFalse(asyncio.run(self.table.dispatch(self.app, make_message("/nope"))))

    def test_role_requirement(self) -> None:
        self.app.permissions.register(
            lambda message, role: role == "owner" and message.sender.openid == "U1",
            owner="test",
            role="owner",
        )

        @self.table.command("危险", requires="owner")
        async def _danger(ctx):
            await ctx.say("执行")

        asyncio.run(self.table.dispatch(self.app, make_message("/危险")))
        self.assertEqual(self.app.sent, ["执行"])

        self.app.sent.clear()
        asyncio.run(self.table.dispatch(self.app, make_message("/危险", openid="U2")))
        self.assertEqual(self.app.sent, ["这条命令需要「owner」权限。"])

    def test_role_denied_by_default(self) -> None:
        """没有插件声明角色时一律拒绝。"""
        self.app.permissions = PermissionRegistry()

        @self.table.command("危险", requires="owner")
        async def _danger(ctx):
            await ctx.say("执行")

        asyncio.run(self.table.dispatch(self.app, make_message("/危险")))
        self.assertEqual(self.app.sent, ["这条命令需要「owner」权限。"])

    def test_scope_guard(self) -> None:
        @self.table.command("私聊专用", scope="c2c")
        async def _c2c(ctx):
            await ctx.say("ok")

        asyncio.run(self.table.dispatch(self.app, make_message("/私聊专用", group=True)))
        self.assertEqual(self.app.sent, ["这条命令只能在私聊用。"])

    def test_command_error_is_user_facing(self) -> None:
        @self.table.command("炸")
        async def _boom(ctx):
            raise CommandError("参数不对")

        asyncio.run(self.table.dispatch(self.app, make_message("/炸")))
        self.assertEqual(self.app.sent, ["参数不对"])

    def test_unexpected_error_does_not_crash(self) -> None:
        @self.table.command("崩")
        async def _boom(ctx):
            raise RuntimeError("内部错误")

        handled = asyncio.run(self.table.dispatch(self.app, make_message("/崩")))
        self.assertTrue(handled)
        self.assertEqual(self.app.sent, ["命令执行出错：RuntimeError"])

    def test_unregister_owner(self) -> None:
        @self.table.command("a", owner="p1")
        async def _a(ctx):
            return None

        @self.table.command("b", owner="p1")
        async def _b(ctx):
            return None

        @self.table.command("c", owner="p2")
        async def _c(ctx):
            return None

        self.assertEqual(len(self.table.unique()), 3)
        self.assertEqual(self.table.unregister_owner("p1"), 2)
        self.assertEqual([c.name for c in self.table.unique()], ["c"])

    def test_help_text_filters_by_role(self) -> None:
        @self.table.command("user-cmd", summary="用户")
        async def _u(ctx):
            return None

        @self.table.command("owner-cmd", summary="主人", requires="owner")
        async def _o(ctx):
            return None

        plain = self.table.help_text(scope="both", roles=[])
        self.assertIn("user-cmd", plain)
        self.assertNotIn("owner-cmd", plain)

        admin = self.table.help_text(scope="both", roles=["owner"])
        self.assertIn("owner-cmd", admin)

    def test_duplicate_rejected(self) -> None:
        self.table.register(Command(name="x", handler=lambda ctx: None))
        with self.assertRaises(ValueError):
            self.table.register(Command(name="x", handler=lambda ctx: None))

    def test_alias_collision_rejected(self) -> None:
        self.table.register(Command(name="x", handler=lambda ctx: None, aliases=("y",)))
        with self.assertRaises(ValueError):
            self.table.register(Command(name="y", handler=lambda ctx: None))


if __name__ == "__main__":
    unittest.main()
