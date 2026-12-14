"""控制台：快照、设置读写、插件热操作、事件历史、页面注册。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from framework.app import FapApp
from framework.events import EventBus
from framework.gui.console import Console

ROOT = Path(__file__).resolve().parents[1]


class ConsoleSnapshotTest(unittest.TestCase):
    def _app(self, folder: str) -> FapApp:
        app = FapApp(root=Path(folder), log_to_file=False)
        app.plugins.plugins_dir = ROOT / "plugins"
        app.attach_gui()                 # 页面注册表就位（不启动 HTTP）

        async def boot():
            await app.start(connect=False)

        asyncio.run(boot())
        return app

    def test_status_and_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            status = app.status()
            for key in ("version", "uptime_s", "transport", "counters", "plugins", "commands", "issues"):
                self.assertIn(key, status)
            ids = {row["id"] for row in status["plugins"]}
            self.assertIn("pet_game", ids)
            self.assertIn("owner_guard", ids)

    def test_settings_snapshot_masks_secret(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            app.config.update({"appsecret": "top-secret"})
            rows = {row["key"]: row for row in Console(app).snapshot_settings("")}
            self.assertIn("appid", rows)
            self.assertEqual(rows["appsecret"]["kind"], "secret")
            self.assertEqual(rows["appsecret"]["value"], "***")

    def test_plugin_settings_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            rows = {row["key"]: row for row in Console(app).snapshot_settings("pet_game")}
            self.assertIn("feed_cooldown_s", rows)
            self.assertEqual(rows["feed_cooldown_s"]["kind"], "int")

    def test_plugin_detail(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            detail = app.plugins.detail("dsh_bridge")
            self.assertEqual(detail["id"], "dsh_bridge")
            self.assertGreaterEqual(len(detail["commands"]), 16)
            self.assertGreaterEqual(len(detail["settings"]), 4)
            self.assertIsNone(app.plugins.detail("nope"))

    def test_plugin_pages_registered(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            keys = {row["key"] for row in app.gui.pages_snapshot()}
            self.assertIn("dsh", keys)          # dsh_bridge 注册的页面
            self.assertIn("pets", keys)         # pet_game 注册的页面

    def test_plugin_actions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            # 本用例只验证插件装卸，不需要控制台服务，避免跨事件循环停服务
            app = FapApp(root=Path(folder), log_to_file=False)
            app.plugins.plugins_dir = ROOT / "plugins"
            asyncio.run(app.start(connect=False))

            async def scenario():
                await app.plugins.unload("pet_game")
                after_unload = any(c.plugin == "pet_game" for c in app.commands.unique())
                await app.plugins.load("pet_game")
                after_load = any(c.plugin == "pet_game" for c in app.commands.unique())
                return after_unload, after_load

            after_unload, after_load = asyncio.run(scenario())
            self.assertFalse(after_unload)
            self.assertTrue(after_load)

    def test_issues_report_missing_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            issues = app.issues()
            self.assertTrue(any("AppID" in item["text"] for item in issues))

    def test_metrics_series(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = self._app(folder)
            app.metrics.bump("messages_in")
            app.metrics.bump("messages_out")
            data = app.metrics.series(5)
            self.assertEqual(len(data["buckets"]), 5)
            self.assertEqual(sum(bucket["messages_in"] for bucket in data["buckets"]), 1)
            self.assertEqual(sum(bucket["messages_out"] for bucket in data["buckets"]), 1)

    def test_index_has_no_cache(self) -> None:
        html = (ROOT / "framework" / "gui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/api/status", html)
        source = (ROOT / "framework" / "gui" / "console.py").read_text(encoding="utf-8")
        self.assertIn("no-store", source)
        self.assertIn("access_log=None", source)


class EventHistoryTest(unittest.TestCase):
    def test_history_ring(self) -> None:
        bus = EventBus(history=5)

        async def handler(event="", **payload):
            return None

        bus.on("tick", handler)

        async def scenario():
            for index in range(8):
                await bus.emit("tick", index=index)

        asyncio.run(scenario())
        rows = bus.history()
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[-1]["index"], 7)
        self.assertEqual(bus.history(since=rows[-1]["seq"]), [])


if __name__ == "__main__":
    unittest.main()
