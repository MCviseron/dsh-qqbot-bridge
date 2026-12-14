"""插件管理器：发现、加载、命令归属、热重载与清理。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from framework.app import FapApp
from framework.plugin import Manifest, PluginManager

ROOT = Path(__file__).resolve().parents[1]


class PluginManagerTest(unittest.TestCase):
    def test_discover_builtin_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = FapApp(root=Path(folder), log_to_file=False)
            found = PluginManager(app, ROOT / "plugins").discover()
            self.assertIn("dsh_bridge", found)
            self.assertIn("owner_guard", found)
            self.assertIn("pet_game", found)
            self.assertEqual(found["pet_game"].version, "1.0.0")

    def test_manifest_alias(self) -> None:
        self.assertIs(Manifest, __import__("framework.plugin", fromlist=["PluginManifest"]).PluginManifest)

    def test_load_all_registers_commands_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = FapApp(root=Path(folder), log_to_file=False)
            app.plugins.plugins_dir = ROOT / "plugins"

            async def scenario():
                loaded = await app.plugins.load_all()
                names = {command.name for command in app.commands.unique()}
                self.assertIn("dsh", names)
                self.assertIn("领养", names)
                bridge = {c.name for c in app.commands.unique() if c.owner == "dsh_bridge"}
                for expected in ("桥接状态", "日志", "面板", "分组", "截图", "撤回", "消息池", "绑定"):
                    self.assertIn(expected, bridge)
                self.assertGreaterEqual(len(bridge), 16)
                await app.plugins.unload_all()
                return loaded, {command.name for command in app.commands.unique()}

            loaded, remaining = asyncio.run(scenario())
            self.assertIn("pet_game", loaded)
            self.assertIn("dsh_bridge", loaded)
            self.assertFalse(any(name in remaining for name in ("dsh", "领养", "喂食")))

    def test_settings_and_roles_declared(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            app = FapApp(root=Path(folder), log_to_file=False)
            app.plugins.plugins_dir = ROOT / "plugins"

            async def scenario():
                await app.plugins.load_all()

            asyncio.run(scenario())
            self.assertTrue(app.settings.specs("pet_game"))
            self.assertTrue(app.settings.specs("owner_guard"))
            self.assertIn("owner", app.permissions.roles())
            asyncio.run(app.stop())

    def test_broken_plugin_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            plugins = Path(folder) / "plugins"
            broken = plugins / "broken"
            broken.mkdir(parents=True)
            (broken / "manifest.json").write_text('{"id": "broken", "name": "坏的"}', encoding="utf-8")
            (broken / "plugin.py").write_text(
                "from framework.plugin import Plugin\n\nclass Broken(Plugin):\n"
                "    async def setup(self, ctx):\n        raise RuntimeError('故意失败')\n",
                encoding="utf-8",
            )
            app = FapApp(root=Path(folder), log_to_file=False)
            app.plugins.plugins_dir = plugins

            async def scenario():
                await app.plugins.load_all()
                return {row["id"]: row for row in app.plugins.status()}

            rows = asyncio.run(scenario())
            self.assertFalse(rows["broken"]["loaded"])
            self.assertIn("故意失败", rows["broken"]["error"])


class PetGameLogicTest(unittest.TestCase):
    def test_level_formula(self) -> None:
        from importlib import util as importlib_util

        spec = importlib_util.spec_from_file_location(
            "pet_plugin_for_test", ROOT / "plugins" / "pet_game" / "plugin.py"
        )
        module = importlib_util.module_from_spec(spec)
        spec.loader.exec_module(module)
        plugin = module.PetGamePlugin()
        self.assertEqual(plugin.level_of(0), 1)
        self.assertEqual(plugin.level_of(49), 1)
        self.assertEqual(plugin.level_of(50), 2)
        self.assertEqual(plugin.level_of(260), 6)

        pet = plugin.new_pet("小肥鱼", "测试")
        pet["exp"] = 120
        self.assertTrue(plugin.level_up(pet))
        self.assertEqual(pet["level"], 3)
        self.assertFalse(plugin.level_up(pet))


if __name__ == "__main__":
    unittest.main()
