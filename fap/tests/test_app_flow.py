"""端到端（离线）：从 handle_message 到命令执行、插件存储与事件流。

不连平台：用 NullTransport 或替换 app.send，直接喂 Message。
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from framework.app import FapApp
from framework.types import Message, Sender, Target

ROOT = Path(__file__).resolve().parents[1]


_SEQ = {"n": 0}


def message(text: str, *, openid: str = "USER1", group: bool = True) -> Message:
    """每条消息给一个唯一 id，避免被框架的入站去重挡掉。"""
    kind = "group" if group else "c2c"
    conv = kind + ":GROUP1"
    _SEQ["n"] += 1
    return Message(
        id="M-" + str(_SEQ["n"]),
        target=Target(kind=kind, openid="GROUP1", conv_key=conv),
        sender=Sender(openid=openid, nickname="测试员"),
        text=text,
    )


class AppFlowTest(unittest.TestCase):
    def _app(self, folder: str) -> FapApp:
        app = FapApp(root=Path(folder), log_to_file=False)
        app.plugins.plugins_dir = ROOT / "plugins"
        sent = []

        async def fake_send(target, text, **kwargs):
            sent.append(text)
            return None

        app.send = fake_send          # 出站全部进内存
        app.sent = sent
        return app

    def test_pet_game_flow(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                await app.handle_message(message("/领养 小肥鱼"))
                await app.handle_message(message("/宠物"))
                await app.handle_message(message("/喂食"))
                await app.handle_message(message("/喂食"))          # 冷却内，应被拒
                await app.handle_message(message("今天天气不错"))    # 闲聊 -> 被动成长
                await app.handle_message(message("/排行"))
                data = app.plugins.loaded["pet_game"].pets()
                await app.stop()
                return data

            data = asyncio.run(scenario())
            conv = "group:GROUP1"
            self.assertIn(conv, data)
            pet = data[conv]["USER1"]
            self.assertEqual(pet["name"], "小肥鱼")
            self.assertEqual(pet["feeds"], 1)                  # 第二次喂食被冷却挡住
            self.assertGreaterEqual(pet["coins"], 1)           # 闲聊赚到金币
            self.assertGreaterEqual(pet["exp"], 9)             # 喂食 8 + 聊天 1
            joined = "\n".join(app.sent)
            self.assertIn("领养成功", joined)
            self.assertIn("小肥鱼", joined)
            self.assertIn("秒后再喂", joined)
            self.assertIn("养成排行", joined)

    def test_framework_commands(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                await app.handle_message(message("/ping"))
                await app.handle_message(message("/plugins"))
                await app.handle_message(message("/help"))
                await app.handle_message(message("/不存在"))
                await app.stop()

            asyncio.run(scenario())
            joined = "\n".join(app.sent)
            self.assertIn("pong", joined)
            self.assertIn("pet_game", joined)
            self.assertIn("/领养", joined)

    def test_role_gate(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                await app.handle_message(message("/reload pet_game"))
                await app.stop()

            asyncio.run(scenario())
            self.assertIn("这条命令需要「owner」权限。", app.sent)

    def test_metrics_counters(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                await app.handle_message(message("/ping"))
                await app.handle_message(message("随便说一句"))
                counters = app.metrics.counters()
                await app.stop()
                return counters

            counters = asyncio.run(scenario())
            self.assertEqual(counters.get("messages_in"), 2)
            self.assertEqual(counters.get("commands"), 1)

    def test_dedup_drops_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                msg = message("/ping")
                await app.handle_message(msg)
                await app.handle_message(msg)          # 同一对象/同一 id，应被去重
                counters = app.metrics.counters()
                await app.stop()
                return counters

            counters = asyncio.run(scenario())
            self.assertEqual(counters.get("messages_in"), 1)
            self.assertEqual(counters.get("dedup_hits"), 1)

    def test_event_stream_records(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)

            async def scenario():
                await app.start(connect=False)
                await app.handle_message(message("/ping"))
                rows = app.events.history()
                await app.stop()
                return rows

            rows = asyncio.run(scenario())
            names = [row["event"] for row in rows]
            self.assertIn("message", names)
            self.assertIn("message.done", names)


if __name__ == "__main__":
    unittest.main()
