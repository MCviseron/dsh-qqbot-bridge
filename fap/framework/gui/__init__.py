"""GUI 版本：给框架加一个本地面板（应用窗口 + Web 控制台）。

非 GUI 版本不会 import 这个包，因此不装 aiohttp 也能跑机器人。
"""

from framework.gui.console import Console

__all__ = ["Console"]
