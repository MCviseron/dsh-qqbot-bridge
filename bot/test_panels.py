"""指令面板必须满足官方 /v2/panels 的字段限制，否则整次同步会被平台拒绝（面板停在旧版本）。

官方限制（2026-12 文档）：items ≤ 20；name ≤ 14 字符；desc ≤ 30 字符；remark ≤ 255 字符。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import main as bot_main


def test_limits():
    doc = bot_main.build_panels_doc()
    for scope in ("c2c", "group"):
        panels = doc[scope]
        assert isinstance(panels, list) and panels, scope
        total = 0
        for panel in panels:
            items = panel["items"]
            total += len(items)
            assert len(items) <= 20, (scope, "items", len(items))
            assert len(panel["remark"]) <= 255, (scope, "remark", len(panel["remark"]))
            for item in items:
                assert item["type"] == "command"
                assert len(item["name"]) <= 14, (scope, "name", item["name"], len(item["name"]))
                assert len(item["desc"]) <= 30, (scope, "desc", item["desc"], len(item["desc"]))
        assert total == len(bot_main.COMMAND_SPECS), (scope, total, len(bot_main.COMMAND_SPECS))
    print("ok   panel limits", len(bot_main.COMMAND_SPECS), "commands in one panel per scope")


def test_no_admin_items():
    doc = bot_main.build_panels_doc()
    for scope in ("c2c", "group"):
        for panel in doc[scope]:
            for item in panel["items"]:
                assert item["only_admin"] is False, (scope, item["name"], "不该是管理员项")
    print("ok   no admin-only items (群成员的机器人也要看见全套)")


def test_names_are_commands():
    doc = bot_main.build_panels_doc()
    for item in doc["c2c"][0]["items"]:
        assert item["name"].startswith("/"), item["name"]
    print("ok   names are slash commands")


test_limits()
test_no_admin_items()
test_names_are_commands()
print("ALL PASS")
